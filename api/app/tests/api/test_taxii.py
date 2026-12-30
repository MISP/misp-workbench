import base64
import time
from datetime import timedelta

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import auth
from app.models import audit_log as audit_log_models
from app.models import detection_profile as profile_models
from app.models import organisation as organisation_models
from app.models import taxii as taxii_models
from app.models import user as user_models
from app.repositories import api_keys as api_keys_repository
from app.repositories import detection_profiles, indicators
from app.repositories import taxii as taxii_repository
from app.schemas import detection_profile as profile_schemas
from app.services.opensearch import get_opensearch_client
from app.tests.api.test_indicators import (
    _attribute,
    _event,
    _refresh,
    _reset_redis,
    _tags,
)
from app.tests.api_tester import ApiTester
from app.worker import tasks

EVENT = "7a11c0de-0000-4000-8000-000000000001"
MANAGE = ["taxii:read", "taxii:manage"]
READ = ["taxii:read"]
TAXII = "application/taxii+json;version=2.1"
ROOT = f"/taxii2/{taxii_repository.API_ROOT}"
REMOVED = "taxii-test:removed"
# Seen yesterday: valid_days after that.
SEEN = int(time.time()) - 86400

# value -> type
ATTRIBUTES = {
    "185.220.101.7": "ip-dst",
    "c2.taxii-test.example": "domain",
    "https://c2.taxii-test.example/gate.php": "url",
    "worse.taxii-test.example|185.220.101.8": "domain|ip",
    "44d88612fea8a8f36de82e1278abb02f": "md5",
}


def _uuid(i: int) -> str:
    return f"7a11c0de-1000-4000-8000-{i:012d}"


def _index(value: str, type_: str, i: int, tags=()) -> None:
    client = get_opensearch_client()
    doc = _attribute(_uuid(i), EVENT, type_, value, timestamp=SEEN, tags=_tags(*tags))
    client.index(index="misp-attributes", id=doc["uuid"], body=doc)
    _refresh("misp-attributes")
    indicators.refresh_values([value])
    _refresh(indicators.INDEX)


class TestTaxii(ApiTester):
    @pytest.fixture(scope="class", autouse=True)
    def dataset(self, cleanup):
        client = get_opensearch_client()
        _reset_redis()
        client.index(
            index="misp-events",
            id=EVENT,
            body=_event(
                EVENT,
                source={"type": "local", "id": None, "name": None},
                organisation={"id": 4242, "name": "CIRCL test"},
                tags=["tlp:green"],
            ),
        )
        for i, (value, type_) in enumerate(ATTRIBUTES.items()):
            doc = _attribute(_uuid(i), EVENT, type_, value, timestamp=SEEN)
            client.index(index="misp-attributes", id=doc["uuid"], body=doc)
        _refresh("misp-events", "misp-attributes")
        indicators.refresh_values(list(ATTRIBUTES))
        _refresh(indicators.INDEX)
        yield
        _reset_redis()

    @pytest.fixture(autouse=True)
    def _clean(self, db: Session, monkeypatch):
        # Synced here, not by a worker.
        monkeypatch.setattr(tasks.sync_taxii_collection, "delay", lambda *a: None)

        def clean():
            db.query(taxii_models.TaxiiCollection).delete()
            db.query(profile_models.DetectionProfile).delete()
            db.commit()

        clean()
        yield
        clean()

    @pytest.fixture
    def profile(self, db: Session):
        return detection_profiles.create_profile(
            db,
            profile_schemas.DetectionProfileCreate(
                name="TAXII test",
                rules={
                    "exclude_validation_issues": False,
                    "exclude_tags": [REMOVED],
                },
            ),
        )

    @pytest.fixture
    def api_key(self, db: Session, api_tester_user):
        _, raw = api_keys_repository.create_key(
            db, user_id=api_tester_user.id, name="sentinel", scopes=READ
        )
        return raw

    def _create(self, client, token, profile, **fields):
        response = client.post(
            "/taxii/collections",
            json={"title": "Block", "profile_id": profile.id, **fields},
            headers={"Authorization": "Bearer " + token},
        )
        assert response.status_code == status.HTTP_201_CREATED, response.text
        return response.json()

    def _sync(self, db: Session, collection_id: int):
        db.expire_all()
        collection = db.get(taxii_models.TaxiiCollection, collection_id)
        taxii_repository.sync(db, collection)
        db.refresh(collection)
        assert collection.sync_error is None, collection.sync_error
        return collection

    def _basic(self, key: str) -> dict:
        credentials = base64.b64encode(f"sentinel:{key}".encode()).decode()
        return {"Authorization": f"Basic {credentials}", "Accept": TAXII}

    def _objects(self, client, headers, uuid, **params):
        response = client.get(
            f"{ROOT}/collections/{uuid}/objects/", params=params, headers=headers
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        assert response.headers["content-type"] == TAXII
        return response

    @pytest.mark.parametrize("scopes", [MANAGE])
    def test_a_profile_served_over_taxii(
        self,
        client: TestClient,
        auth_token: auth.Token,
        db: Session,
        profile,
        api_key,
    ):
        created = self._create(client, auth_token, profile, valid_days=10)
        collection = self._sync(db, created["id"])
        assert collection.member_count == len(ATTRIBUTES)
        headers = self._basic(api_key)

        discovery = client.get("/taxii2/", headers=headers)
        assert discovery.status_code == status.HTTP_200_OK, discovery.text
        assert discovery.json()["api_roots"] == [f"http://testserver{ROOT}/"]
        root = client.get(f"{ROOT}/", headers=headers).json()
        assert root["versions"] == [TAXII]
        collections = client.get(f"{ROOT}/collections/", headers=headers).json()
        assert collections["collections"] == [
            {
                "id": created["uuid"],
                "title": "Block",
                "can_read": True,
                "can_write": False,
                "media_types": ["application/stix+json;version=2.1"],
            }
        ]

        body = self._objects(client, headers, created["uuid"]).json()
        assert body["more"] is False
        objects = body["objects"]
        stix = [o for o in objects if o["type"] == "indicator"]
        identities = [o for o in objects if o["type"] == "identity"]
        # domain|ip gives two.
        assert len(stix) == len(ATTRIBUTES) + 1
        assert [i["name"] for i in identities] == ["CIRCL test"]
        patterns = {o["pattern"] for o in stix}
        assert "[ipv4-addr:value = '185.220.101.7']" in patterns
        assert "[ipv4-addr:value = '185.220.101.8']" in patterns
        assert "[domain-name:value = 'worse.taxii-test.example']" in patterns
        assert "[file:hashes.'MD5' = '44d88612fea8a8f36de82e1278abb02f']" in patterns
        ip = next(o for o in stix if o["name"] == "185.220.101.7")
        assert ip["spec_version"] == "2.1"
        assert ip["created_by_ref"] == identities[0]["id"]
        assert ip["created"] == ip["modified"]
        assert "tlp:green" in ip["labels"]
        assert ip["object_marking_refs"] == [
            "marking-definition--34098fce-860f-48ae-8e50-ebd3cc5e41da"
        ]
        assert taxii_repository.parse_timestamp(
            ip["valid_until"]
        ) > taxii_repository.parse_timestamp(ip["valid_from"])

        # Every date_added is distinct: paging never skips one.
        page = self._objects(client, headers, created["uuid"], limit=2)
        assert page.json()["more"] is True and len(page.json()["objects"]) == 2
        seen = [o["id"] for o in page.json()["objects"]]
        while page.json()["more"]:
            page = self._objects(
                client, headers, created["uuid"], limit=2, next=page.json()["next"]
            )
            seen += [o["id"] for o in page.json()["objects"]]
        assert sorted(seen) == sorted(o["id"] for o in objects)
        last = page.headers["X-TAXII-Date-Added-Last"]

        # Nothing new: nothing after the last one, and a sync writes nothing.
        assert (
            "objects"
            not in self._objects(
                client, headers, created["uuid"], added_after=last
            ).json()
        )
        self._sync(db, created["id"])
        assert (
            "objects"
            not in self._objects(
                client, headers, created["uuid"], added_after=last
            ).json()
        )

        # A value the profile now excludes leaves: its object comes back as a
        # new version, expired.
        _index("185.220.101.7", "ip-dst", 0, tags=[REMOVED])
        try:
            collection = self._sync(db, created["id"])
            assert collection.member_count == len(ATTRIBUTES) - 1
            changed = self._objects(
                client, headers, created["uuid"], added_after=last
            ).json()["objects"]
            assert [o["id"] for o in changed] == [ip["id"]]
            expired = changed[0]
            assert expired["created"] == ip["created"]
            assert expired["modified"] > ip["modified"]
            assert (
                taxii_repository.parse_timestamp(expired["valid_until"])
                <= taxii_repository._now()
            )
            assert expired["description"].startswith("Removed: ")
            last = self._objects(
                client, headers, created["uuid"], added_after=last
            ).headers["X-TAXII-Date-Added-Last"]
        finally:
            _index("185.220.101.7", "ip-dst", 0)

        # Back: a new version, valid again.
        self._sync(db, created["id"])
        back = self._objects(client, headers, created["uuid"], added_after=last).json()
        assert [o["id"] for o in back["objects"]] == [ip["id"]]
        assert (
            taxii_repository.parse_timestamp(back["objects"][0]["valid_until"])
            > taxii_repository._now()
        )

        # One object, its versions, filters.
        one = client.get(
            f"{ROOT}/collections/{created['uuid']}/objects/{ip['id']}/", headers=headers
        ).json()
        assert [o["id"] for o in one["objects"]] == [ip["id"]]
        versions = client.get(
            f"{ROOT}/collections/{created['uuid']}/objects/{ip['id']}/versions/",
            headers=headers,
        ).json()
        assert versions["versions"] == [back["objects"][0]["modified"]]
        by_type = self._objects(
            client, headers, created["uuid"], **{"match[type]": "identity"}
        ).json()
        assert [o["type"] for o in by_type["objects"]] == ["identity"]
        manifest = client.get(
            f"{ROOT}/collections/{created['uuid']}/manifest/", headers=headers
        ).json()
        assert len(manifest["objects"]) == len(objects)
        assert set(manifest["objects"][0]) == {
            "id",
            "date_added",
            "version",
            "media_type",
        }

        # A profile in use can't be deleted.
        assert [
            (u["kind"], u["name"]) for u in detection_profiles.users_of(db, profile.id)
        ] == [("taxii", "Block")]

    @pytest.mark.parametrize("scopes", [MANAGE])
    def test_taxii_errors_and_access(
        self,
        client: TestClient,
        auth_token: auth.Token,
        db: Session,
        profile,
        api_key,
        api_tester_user,
    ):
        created = self._create(client, auth_token, profile)
        uuid = created["uuid"]
        headers = self._basic(api_key)

        anonymous = client.get("/taxii2/", headers={"Accept": TAXII})
        assert anonymous.status_code == status.HTTP_401_UNAUTHORIZED
        assert anonymous.headers["www-authenticate"].startswith("Basic ")
        assert anonymous.json()["http_status"] == "401"
        wrong = client.get("/taxii2/", headers=self._basic("0" * 40))
        assert wrong.status_code == status.HTTP_401_UNAUTHORIZED
        # Never a user's own password, nor a session token, over Basic.
        session = client.get("/taxii2/", headers=self._basic(auth_token))
        assert session.status_code == status.HTTP_401_UNAUTHORIZED
        # A key without the scope.
        _, other_key = api_keys_repository.create_key(
            db, user_id=api_tester_user.id, name="no taxii", scopes=["events:read"]
        )
        assert (
            client.get("/taxii2/", headers=self._basic(other_key)).status_code
            == status.HTTP_401_UNAUTHORIZED
        )
        # Bearer works too.
        bearer = client.get(
            f"{ROOT}/collections/", headers={"Authorization": "Bearer " + api_key}
        )
        assert bearer.status_code == status.HTTP_200_OK

        refused = client.get("/taxii2/", headers={**headers, "Accept": "text/html"})
        assert refused.status_code == status.HTTP_406_NOT_ACCEPTABLE
        assert client.get("/taxii2/nope/", headers=headers).status_code == 404
        missing = client.get(
            f"{ROOT}/collections/00000000-0000-4000-8000-000000000000/objects/",
            headers=headers,
        )
        assert missing.status_code == status.HTTP_404_NOT_FOUND
        assert missing.json()["title"] == "Collection not found"
        bad = client.get(
            f"{ROOT}/collections/{uuid}/objects/",
            params={"added_after": "yesterday"},
            headers=headers,
        )
        assert bad.status_code == status.HTTP_400_BAD_REQUEST
        written = client.post(
            f"{ROOT}/collections/{uuid}/objects/", json={}, headers=headers
        )
        assert written.status_code == status.HTTP_403_FORBIDDEN

        # A disabled collection isn't served.
        client.patch(
            f"/taxii/collections/{created['id']}",
            json={"enabled": False},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert (
            "collections"
            not in client.get(f"{ROOT}/collections/", headers=headers).json()
        )
        assert (
            client.get(f"{ROOT}/collections/{uuid}/", headers=headers).status_code
            == status.HTTP_404_NOT_FOUND
        )

    @pytest.mark.parametrize("scopes", [MANAGE])
    def test_other_organisations_collections_are_hidden(
        self, client: TestClient, auth_token: auth.Token, db: Session, profile
    ):
        created = self._create(client, auth_token, profile)
        org = organisation_models.Organisation(
            name="taxii other organisation",
            date_created="2020-01-01 01:01:01",
            date_modified="2020-01-01 01:01:01",
            type="test",
            sector="test",
            nationality="test",
            created_by=1,
            local=True,
            uuid="3c9d4e1f-5a6b-4c7d-8e9f-0a1b2c3d4e5f",
        )
        db.add(org)
        db.commit()
        user = user_models.User(
            org_id=org.id, role_id=3, email="taxii-other@org.test", hashed_password="x"
        )
        db.add(user)
        db.commit()
        try:
            _, key = api_keys_repository.create_key(
                db, user_id=user.id, name="other", scopes=READ
            )
            headers = self._basic(key)
            assert (
                "collections"
                not in client.get(f"{ROOT}/collections/", headers=headers).json()
            )
            assert (
                client.get(
                    f"{ROOT}/collections/{created['uuid']}/objects/", headers=headers
                ).status_code
                == status.HTTP_404_NOT_FOUND
            )
            token = auth.create_access_token(
                data={"sub": user.email, "scopes": MANAGE},
                expires_delta=timedelta(hours=1),
            )
            assert (
                client.get(
                    f"/taxii/collections/{created['id']}",
                    headers={"Authorization": "Bearer " + token},
                ).status_code
                == status.HTTP_404_NOT_FOUND
            )
        finally:
            db.query(user_models.User).filter_by(id=user.id).delete()
            db.delete(org)
            db.commit()

    @pytest.mark.parametrize("scopes", [MANAGE])
    def test_collections_are_managed_and_audited(
        self, client: TestClient, auth_token: auth.Token, db: Session, profile
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        created = self._create(client, auth_token, profile)
        duplicate = client.post(
            "/taxii/collections",
            json={"title": "Block", "profile_id": profile.id},
            headers=headers,
        )
        assert duplicate.status_code == status.HTTP_409_CONFLICT
        no_profile = client.post(
            "/taxii/collections",
            json={"title": "x", "profile_id": 999999},
            headers=headers,
        )
        assert no_profile.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

        self._sync(db, created["id"])
        # A setting that reshapes the objects: every member is looked at again.
        updated = client.patch(
            f"/taxii/collections/{created['id']}",
            json={"valid_days": 5},
            headers=headers,
        )
        assert updated.status_code == status.HTTP_200_OK, updated.text
        db.expire_all()
        collection = db.get(taxii_models.TaxiiCollection, created["id"])
        assert collection.changes_since is None
        before = {
            r.stix_id: r.version
            for r in db.query(taxii_models.TaxiiObject).filter_by(
                collection_id=created["id"], stix_type="indicator"
            )
        }
        self._sync(db, created["id"])
        db.expire_all()
        after = {
            r.stix_id: r.version
            for r in db.query(taxii_models.TaxiiObject).filter_by(
                collection_id=created["id"], stix_type="indicator"
            )
        }
        assert before.keys() == after.keys()
        assert all(after[k] > before[k] for k in before)

        endpoints = client.get("/taxii/endpoints", headers=headers).json()
        assert endpoints["api_root"].endswith(f"{ROOT}/")

        deleted = client.delete(f"/taxii/collections/{created['id']}", headers=headers)
        assert deleted.status_code == status.HTTP_204_NO_CONTENT
        assert (
            db.query(taxii_models.TaxiiObject)
            .filter_by(collection_id=created["id"])
            .count()
            == 0
        )
        actions = [
            a.action
            for a in db.query(audit_log_models.AuditLog)
            .filter(
                audit_log_models.AuditLog.resource_type == "taxii_collection",
                audit_log_models.AuditLog.resource_id == created["id"],
            )
            .order_by(audit_log_models.AuditLog.id)
        ]
        assert actions == [
            "taxii_collection.created",
            "taxii_collection.updated",
            "taxii_collection.deleted",
        ]

    @pytest.mark.parametrize("scopes", [READ])
    def test_reading_isnt_managing(
        self, client: TestClient, auth_token: auth.Token, profile
    ):
        response = client.post(
            "/taxii/collections",
            json={"title": "x", "profile_id": profile.id},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED


class TestValidity:
    def test_a_stale_value_stays_valid_until_the_next_day_s_end(self):
        from datetime import datetime, timezone

        now = datetime(2026, 3, 1, 10, 30, tzinfo=timezone.utc)
        stale = {"indicator": {"last_seen": 1700000000}}
        until = taxii_repository._valid_until(stale, 30, now)
        assert until == datetime(2026, 3, 3, tzinfo=timezone.utc)
        # The same all day: no new version for looking again.
        assert taxii_repository._valid_until(stale, 30, now.replace(hour=23)) == until
        recent = {"indicator": {"last_seen": int(now.timestamp()) - 86400}}
        assert taxii_repository._valid_until(recent, 30, now) == now + timedelta(
            days=29
        )


class TestTimestamps:
    def test_parse_any_precision(self):
        a = taxii_repository.parse_timestamp("2026-01-02T03:04:05Z")
        b = taxii_repository.parse_timestamp("2026-01-02T03:04:05.000Z")
        c = taxii_repository.parse_timestamp("2026-01-02T03:04:05.0000001Z")
        assert a == b == c
        assert taxii_repository.timestamp(a) == "2026-01-02T03:04:05.000000Z"
        token = taxii_repository.encode_next(a)
        assert taxii_repository.decode_next(token) == a
