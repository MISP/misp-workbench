import pytest
from app.auth import auth
from app.models import organisation as organisation_models
from app.models import role as role_models
from app.models import user as user_models
from app.repositories import api_keys as api_keys_repository
from app.tests.api_tester import ApiTester
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

ADMIN, ORG_ADMIN, USER, PUBLISHER, SYNC_USER, READ_ONLY = range(1, 7)


class TestPrivileges(ApiTester):
    """Nobody hands out, or takes over, more than they hold themselves, and
    only full admins act outside their own organisation."""

    @pytest.fixture
    def org_2(self, db: Session):
        org = organisation_models.Organisation(
            name="other organisation",
            date_created="2020-01-01 01:01:01",
            date_modified="2020-01-01 01:01:01",
            type="test",
            sector="test",
            nationality="test",
            created_by=1,
            local=True,
            uuid="0a7cbb3e-6dc5-4a0b-8a3e-3f8f6e8a7f11",
        )
        db.add(org)
        db.commit()
        yield org
        db.rollback()
        db.query(user_models.User).filter_by(org_id=org.id).delete()
        db.query(organisation_models.Organisation).filter_by(id=org.id).delete()
        db.commit()

    @pytest.fixture
    def make_user(self, db: Session, organisation_1: organisation_models.Organisation):
        made = []

        def make(role_id, org=organisation_1):
            user = user_models.User(
                org_id=org.id,
                role_id=role_id,
                email=f"privileges-{len(made)}@test.local",
                hashed_password="untouched",
            )
            db.add(user)
            db.commit()
            made.append(user.id)
            return user

        yield make
        db.rollback()
        db.query(user_models.User).filter(user_models.User.id.in_(made)).delete()
        db.commit()

    @pytest.fixture
    def custom_role(self, db: Session):
        role = role_models.Role(name="custom", scopes=["events:read"])
        # The built-in roles were inserted with explicit ids.
        role.id = 50
        db.add(role)
        db.commit()
        yield role
        db.rollback()
        db.query(role_models.Role).filter_by(id=50).delete()
        db.commit()

    @staticmethod
    def _headers(user, scopes=None):
        token = auth.create_access_token(
            {"sub": user.email, "scopes": scopes or auth.get_scopes_for_user(user)}
        )
        return {"Authorization": "Bearer " + token}

    def test_no_self_promotion(self, client: TestClient, db: Session, make_user):
        caller = make_user(ORG_ADMIN)
        response = client.patch(
            f"/users/{caller.id}",
            json={"role_id": ADMIN},
            headers=self._headers(caller),
        )
        assert response.status_code == 403
        db.refresh(caller)
        assert caller.role_id == ORG_ADMIN

    def test_admins_are_out_of_reach(
        self, client: TestClient, db: Session, make_user, org_2
    ):
        headers = self._headers(make_user(ORG_ADMIN))
        for target in (make_user(ADMIN), make_user(ADMIN, org_2)):
            path = f"/users/{target.id}"
            responses = [
                client.post(
                    f"{path}/reset-password", json={"password": "x"}, headers=headers
                ),
                client.post(f"{path}/reset-password", json={}, headers=headers),
                *(
                    client.patch(path, json=change, headers=headers)
                    for change in (
                        {"email": "mine@test.local"},
                        {"disabled": True},
                        {"role_id": READ_ONLY},
                    )
                ),
                client.delete(path, headers=headers),
            ]
            assert [r.status_code for r in responses] == [403] * 6
            db.refresh(target)
            assert target.role_id == ADMIN
            assert target.hashed_password == "untouched"
            assert not target.disabled

    def test_no_new_admins(self, client: TestClient, db: Session, make_user):
        caller = make_user(ORG_ADMIN)
        payload = {
            "org_id": caller.org_id,
            "email": "new-admin@test.local",
            "password": "x",
        }

        def create(role_id):
            return client.post(
                "/users/",
                json={**payload, "role_id": role_id},
                headers=self._headers(caller),
            ).status_code

        status_code = create(ADMIN)
        assert status_code == 403
        status_code = create(999999)
        assert status_code == 422
        assert db.query(user_models.User).filter_by(email=payload["email"]).count() == 0

    def test_no_stronger_roles(
        self, client: TestClient, db: Session, make_user, custom_role
    ):
        headers = self._headers(make_user(ORG_ADMIN))
        before = {
            i: list(db.get(role_models.Role, i).scopes) for i in (ADMIN, ORG_ADMIN)
        }

        def patch(role_id, payload):
            return client.patch(f"/roles/{role_id}", json=payload, headers=headers)

        for scopes in (["*"], ["reactor:run"], ["lab:*"], ["events:read", "*:*"]):
            for role_id in (ORG_ADMIN, custom_role.id):
                response = patch(role_id, {"scopes": scopes})
                assert response.status_code == 403
        # Nor weakening, renaming or deleting one that is stronger.
        response = patch(ADMIN, {"scopes": []})
        assert response.status_code == 403
        response = patch(ADMIN, {"name": "x"})
        assert response.status_code == 403
        response = client.delete(f"/roles/{ADMIN}", headers=headers)
        assert response.status_code == 403

        for role_id, scopes in before.items():
            role = db.get(role_models.Role, role_id)
            db.refresh(role)
            assert role.scopes == scopes
        db.refresh(custom_role)
        assert custom_role.scopes == ["events:read"]

        # Roles are shared: changing even a weaker one reaches the users of
        # every organisation.
        response = patch(custom_role.id, {"scopes": []})
        assert response.status_code == 403
        path = f"/roles/{custom_role.id}"
        response = client.delete(path, headers=headers)
        assert response.status_code == 403

        headers = self._headers(make_user(ADMIN))
        response = patch(custom_role.id, {"scopes": ["lab:*"]})
        assert response.status_code == 200
        response = client.delete(path, headers=headers)
        assert response.status_code == 204

    def test_a_limited_key_adds_no_other_scopes(
        self, client: TestClient, db: Session, make_user, custom_role
    ):
        _, raw = api_keys_repository.create_key(
            db,
            user_id=make_user(ADMIN).id,
            name="k",
            scopes=["roles:update", "events:read"],
        )
        for scopes, expected in ((["*"], 403), (["events:read"], 200)):
            response = client.patch(
                f"/roles/{custom_role.id}",
                json={"scopes": scopes},
                headers={"Authorization": raw},
            )
            assert response.status_code == expected, response.text

    @pytest.mark.parametrize("by_uuid", [False, True])
    def test_no_deleting_admins_with_their_organisation(
        self, client: TestClient, db: Session, make_user, org_2, by_uuid
    ):
        headers = self._headers(make_user(ORG_ADMIN, org_2))
        path = f"/organisations/{org_2.uuid if by_uuid else org_2.id}"
        admin = make_user(ADMIN, org_2)
        response = client.delete(path, headers=headers)
        assert response.status_code == 403
        db.refresh(admin)

        db.delete(admin)
        db.commit()
        make_user(READ_ONLY, org_2)
        db.expire_all()
        response = client.delete(path, headers=headers)
        assert response.status_code == 204

    @pytest.mark.parametrize(
        "role_id", [ORG_ADMIN, USER, PUBLISHER, SYNC_USER, READ_ONLY]
    )
    def test_org_admin_manages_the_other_roles(
        self, client: TestClient, db: Session, make_user, role_id
    ):
        """Their roles permit user_settings, which Org Admin does not."""
        caller = make_user(ORG_ADMIN)
        headers = self._headers(caller)
        created = client.post(
            "/users/",
            json={
                "org_id": caller.org_id,
                "role_id": role_id,
                "email": "managed@test.local",
                "password": "x",
            },
            headers=headers,
        )
        assert created.status_code == 201, created.text
        path = f"/users/{created.json()['id']}"
        for response in (
            client.patch(path, json={"role_id": READ_ONLY}, headers=headers),
            client.patch(path, json={"role_id": role_id}, headers=headers),
            client.post(
                f"{path}/reset-password", json={"password": "y"}, headers=headers
            ),
        ):
            assert response.status_code == 200, response.text
        response = client.delete(path, headers=headers)
        assert response.status_code == 204

    def test_admin_manages_admins(self, client: TestClient, make_user):
        headers = self._headers(make_user(ADMIN))
        target = make_user(ORG_ADMIN)
        response = client.patch(
            f"/users/{target.id}", json={"role_id": ADMIN}, headers=headers
        )
        assert response.status_code == 200, response.text
        response = client.post(
            f"/users/{target.id}/reset-password",
            json={"password": "x"},
            headers=headers,
        )
        assert response.status_code == 200, response.text

    def test_the_credential_limits_its_owner(
        self, client: TestClient, db: Session, make_user
    ):
        """An API key does not reach its owner's other permissions."""
        owner = make_user(ADMIN)
        target = make_user(ADMIN)
        path = f"/users/{target.id}/reset-password"
        for scopes, expected in ((["users:update"], 403), (["*"], 200)):
            _, raw = api_keys_repository.create_key(
                db, user_id=owner.id, name="k", scopes=scopes
            )
            response = client.post(
                path, json={"password": "x"}, headers={"Authorization": raw}
            )
            assert response.status_code == expected, response.text

    def test_a_demoted_admins_token(self, client: TestClient, make_user):
        """A token keeps the scopes of the role it was issued for."""
        demoted = make_user(ORG_ADMIN)
        response = client.patch(
            f"/users/{demoted.id}",
            json={"role_id": ADMIN},
            headers=self._headers(demoted, ["*"]),
        )
        assert response.status_code == 403

    def test_org_admin_stays_in_their_organisation(
        self, client: TestClient, db: Session, make_user, org_2
    ):
        caller = make_user(ORG_ADMIN)
        headers = self._headers(caller)
        colleague = make_user(READ_ONLY)
        outsider = make_user(READ_ONLY, org_2)

        listed = {u["id"] for u in client.get("/users/", headers=headers).json()}
        assert {caller.id, colleague.id} <= listed
        assert outsider.id not in listed
        assert client.get(f"/users/{colleague.id}", headers=headers).status_code == 200

        path = f"/users/{outsider.id}"
        new_user = {"role_id": READ_ONLY, "email": "x@test.local", "password": "x"}
        organisation = {"name": "new organisation", "local": True}
        refused = [
            client.get(path, headers=headers),
            client.patch(path, json={"disabled": True}, headers=headers),
            client.post(
                f"{path}/reset-password", json={"password": "x"}, headers=headers
            ),
            client.delete(path, headers=headers),
            client.post(
                "/users/", json={**new_user, "org_id": org_2.id}, headers=headers
            ),
            # Moving a colleague, or themselves, to another organisation.
            *(
                client.patch(
                    f"/users/{user.id}", json={"org_id": org_2.id}, headers=headers
                )
                for user in (colleague, caller)
            ),
            client.patch(
                f"/organisations/{org_2.id}", json={"name": "x"}, headers=headers
            ),
            client.delete(f"/organisations/{org_2.id}", headers=headers),
            client.delete(f"/organisations/{org_2.uuid}", headers=headers),
            client.post("/organisations/", json=organisation, headers=headers),
        ]
        assert [r.status_code for r in refused] == [403] * len(refused)
        db.refresh(outsider)
        assert outsider.hashed_password == "untouched"
        db.refresh(caller)
        assert caller.org_id != org_2.id

        response = client.patch(
            f"/organisations/{caller.org_id}",
            json={"description": "ours"},
            headers=headers,
        )
        assert response.status_code == 200, response.text

    def test_full_admin_works_across_organisations(
        self, client: TestClient, make_user, org_2
    ):
        headers = self._headers(make_user(ADMIN))
        outsider = make_user(READ_ONLY, org_2)
        listed = {u["id"] for u in client.get("/users/", headers=headers).json()}
        assert outsider.id in listed
        response = client.patch(
            f"/users/{outsider.id}", json={"role_id": USER}, headers=headers
        )
        assert response.status_code == 200, response.text
