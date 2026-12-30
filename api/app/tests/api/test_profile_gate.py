import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.auth import auth, privileges
from app.models import detection_profile as profile_models
from app.models import edl as edl_models
from app.models import export as export_models
from app.models import notification as notification_models
from app.models import organisation as organisation_models
from app.models import profile_release as release_models
from app.models import sink as sink_models
from app.models import user as user_models
from app.repositories import (
    api_keys,
    detection_profiles,
    exports,
    indicators,
    profile_gate,
)
from app.schemas import detection_profile as profile_schemas
from app.schemas import export as export_schemas
from app.services.opensearch import get_opensearch_client
from app.services.redis import get_redis_client
from app.tests.api_tester import ApiTester

DAY = 86400
NOW = int(time.time())
EVENT = "9a7e0000-0000-4000-8000-000000000001"
FIRST = ["one.example", "two.example", "three.example"]
LATER = ["four.example", "five.example", "six.example"]
# Joins after a preview (test_api).
AFTER = ["seven.example"]


def _write(values, offset=0, **extra):
    client = get_opensearch_client()
    for i, value in enumerate(values):
        uuid = f"9a7e0000-1000-4000-8000-{offset + i:012d}"
        client.index(
            index="misp-attributes",
            id=uuid,
            body={
                "uuid": uuid,
                "event_uuid": EVENT,
                "type": "domain",
                "category": "Network activity",
                "value": value,
                "to_ids": True,
                "deleted": False,
                "comment": "",
                "timestamp": NOW - DAY,
                "tags": [],
                **extra,
            },
        )
    client.indices.refresh(index="misp-attributes")
    indicators.refresh_values(values)
    client.indices.refresh(index=indicators.INDEX)


def _reset_redis():
    redis = get_redis_client()
    redis.delete(
        indicators.LOCK_KEY,
        indicators.CURSOR_KEY,
        indicators.BUILT_AT_KEY,
        indicators.REBUILD_QUEUED_KEY,
        indicators.DIRTY_KEY,
        indicators.DIRTY_EVENTS_KEY,
    )
    keys = list(redis.scan_iter("profile_membership:*"))
    if keys:
        redis.delete(*keys)


class TestGateRules:
    gate = profile_schemas.ProfileGate(
        enabled=True,
        max_additions=10,
        max_removals=5,
        hold_on_risk=["new_source", "popular_domain"],
        spike_factor=3,
        low_score=40,
    )

    def summary(self, **changes):
        return {"first": False, "added": 0, "removed": 0, "risks": {}, **changes}

    def test_risk_flags(self):
        indicator = {
            "warninglist_hits": [
                "Top 1,000,000 most-used sites from Tranco",
                "List of known Amazon AWS IP address ranges",
                "List of known sinkholes",
            ],
            "source_keys": ["feed:9"],
            "score": 30,
        }
        flags = dict(profile_gate.risk_flags(indicator, self.gate, {"feed:9": "New"}))
        assert set(flags) == {
            "popular_domain",
            "shared_infrastructure",
            "warninglisted",
            "new_source",
            "low_score",
        }
        assert flags["warninglisted"] == "List of known sinkholes"
        # An established source reporting it too: not new to anyone.
        indicator["source_keys"] = ["feed:9", "server:1"]
        assert "new_source" not in dict(
            profile_gate.risk_flags(indicator, self.gate, {"feed:9": "New"})
        )

    def test_hold_reasons(self):
        assert profile_gate.hold_reasons(self.summary(added=10), self.gate, None) == []
        assert profile_gate.hold_reasons(self.summary(added=11), self.gate, None) == [
            "11 additions, more than 10"
        ]
        assert profile_gate.hold_reasons(self.summary(removed=6), self.gate, None) == [
            "6 removals, more than 5"
        ]
        risky = self.summary(added=1, risks={"new_source": {"count": 1}})
        assert profile_gate.hold_reasons(risky, self.gate, None) == [
            "1 addition flagged new source"
        ]
        # Low scores are flagged, but this gate doesn't hold on them.
        low = self.summary(added=1, risks={"low_score": {"count": 1}})
        assert profile_gate.hold_reasons(low, self.gate, None) == []

    def test_what_is_held(self):
        too_many = profile_gate.plan(self.summary(added=11), self.gate, None)
        assert (too_many["all_added"], too_many["removed"]) == (True, False)
        risky = profile_gate.plan(
            self.summary(added=1, risks={"new_source": {"count": 1}}), self.gate, None
        )
        # Only the flagged additions (collected by summarise), not all.
        assert risky["reasons"] and not risky["all_added"]
        removals = profile_gate.plan(self.summary(removed=6), self.gate, None)
        assert (removals["all_added"], removals["removed"]) == (False, True)

    def test_spikes(self):
        gate = self.gate.model_copy(update={"max_additions": None})
        assert profile_gate.hold_reasons(self.summary(added=31), gate, 10) == [
            "31 additions, 3.1× the usual 10"
        ]
        assert profile_gate.hold_reasons(self.summary(added=30), gate, 10) == []
        # Too few to be a spike, whatever the usual.
        assert profile_gate.hold_reasons(self.summary(added=19), gate, 1) == []
        # No history yet.
        assert profile_gate.hold_reasons(self.summary(added=500), gate, None) == []

    def test_first_runs_and_open_gates_never_hold(self):
        assert (
            profile_gate.hold_reasons(
                self.summary(first=True, added=1000), self.gate, None
            )
            == []
        )
        open_gate = self.gate.model_copy(update={"enabled": False})
        assert (
            profile_gate.hold_reasons(self.summary(added=1000), open_gate, None) == []
        )

    def test_gate_settings_are_checked(self):
        with pytest.raises(ValidationError):
            profile_schemas.ProfileGate(hold_on_risk=["nope"])
        with pytest.raises(ValidationError):
            profile_schemas.ProfileGate(spike_factor=1)


class TestProfileGate(ApiTester):
    @pytest.fixture(scope="class", autouse=True)
    def dataset(self, cleanup):
        _reset_redis()
        get_opensearch_client().index(
            index="misp-events",
            id=EVENT,
            body={
                "uuid": EVENT,
                "info": "gate",
                "deleted": False,
                "published": True,
                "organisation": {"id": 951, "name": "Org 951"},
                "source": {"type": "local", "id": None, "name": None},
                "tags": [],
            },
        )
        get_opensearch_client().indices.refresh(index="misp-events")
        _write(FIRST)
        yield
        _reset_redis()

    @pytest.fixture(autouse=True)
    def profile(self, db: Session):
        def clean():
            db.query(export_models.Export).delete()
            db.query(profile_models.DetectionProfile).delete()
            db.query(notification_models.Notification).delete()
            db.commit()
            client = get_opensearch_client()
            client.delete_by_query(
                index="misp-attributes",
                body={"query": {"terms": {"value.keyword": LATER + AFTER}}},
                refresh=True,
            )
            indicators.refresh_values(LATER + AFTER)
            client.indices.refresh(index=indicators.INDEX)

        clean()
        profile = detection_profiles.create_profile(
            db,
            profile_schemas.DetectionProfileCreate(
                name="Gated",
                rules=profile_schemas.ProfileRules(types=["domain"], min_score=0),
                gate=profile_schemas.ProfileGate(enabled=True, max_additions=2),
            ),
        )
        profile_gate.forget(profile.id)
        self.profile_id = profile.id
        yield profile
        profile_gate.forget(profile.id)
        clean()

    def _releases(self, db):
        return (
            db.query(release_models.ProfileRelease)
            .filter(release_models.ProfileRelease.profile_id == self.profile_id)
            .order_by(release_models.ProfileRelease.id)
            .all()
        )

    def test_holds_until_approved(self, db: Session, api_tester_user, organisation_1):
        reviewer = user_models.User(
            org_id=organisation_1.id,
            role_id=2,
            email="reviewer@gate.test",
            hashed_password="secret",
        )
        db.add(reviewer)
        db.commit()

        # The first run releases everything: the baseline.
        profile_gate.ready(self.profile_id)
        assert [(r.status, r.added) for r in self._releases(db)] == [("baseline", 3)]

        db_export = exports.create_export(
            db,
            export_schemas.ExportCreate(
                name="gated feed",
                query="*",
                format="ndjson",
                profile_id=self.profile_id,
            ),
            api_tester_user.id,
        )

        _write(LATER, offset=10)
        # Too many additions: all of them are held, and the run goes ahead
        # without them.
        exports.run_export(db, db_export.id)
        db.refresh(db_export)
        assert db_export.status == "completed", db_export.error
        assert db_export.record_count == 3
        db.expire_all()
        hold = self._releases(db)[-1]
        assert (hold.status, hold.added, hold.reasons) == (
            "held",
            3,
            ["3 additions, more than 2"],
        )
        assert (
            db.query(notification_models.Notification)
            .filter(notification_models.Notification.user_id == reviewer.id)
            .one()
            .payload["added"]
            == 3
        )
        # Held again: the same hold, not another one (nor another notification).
        profile_gate.ready(self.profile_id)
        db.expire_all()
        assert [r.status for r in self._releases(db)] == ["baseline", "held"]

        seen = profile_gate.preview(db, self.profile_id, reviewer, lambda scope: False)[
            "fingerprint"
        ]
        approved = profile_gate.approve(db, self.profile_id, reviewer.id, seen)
        assert approved["added"] == 3
        db.expire_all()
        assert [r.status for r in self._releases(db)] == [
            "baseline",
            "lifted",
            "approved",
        ]
        exports.run_export(db, db_export.id)
        db.refresh(db_export)
        assert db_export.status == "completed", db_export.error
        assert db_export.record_count == 6

    def test_only_flagged_additions_are_held(self, db: Session):
        db_profile = detection_profiles.get_profile(db, self.profile_id)
        detection_profiles.update_profile(
            db,
            db_profile,
            profile_schemas.DetectionProfileUpdate(
                rules=profile_schemas.ProfileRules(
                    types=["domain"], min_score=0, exclude_warninglisted=False
                ),
                gate=profile_schemas.ProfileGate(
                    enabled=True, hold_on_risk=["warninglisted"]
                ),
            ),
        )
        profile_gate.ready(self.profile_id)
        _write(LATER[:1], offset=10, warninglist_hits=["List of known sinkholes"])
        _write(LATER[1:], offset=11)
        profile_gate.ready(self.profile_id)

        released = {
            m.decode() if isinstance(m, bytes) else m
            for m in get_redis_client().smembers(
                profile_gate.baseline_key(self.profile_id)
            )
        }
        assert indicators.indicator_uuid("domain", LATER[0]) not in released
        assert {indicators.indicator_uuid("domain", v) for v in LATER[1:]} <= released
        db.expire_all()
        assert [(r.status, r.added) for r in self._releases(db)][-2:] == [
            ("released", 2),
            ("held", 1),
        ]

    def test_held_removals_stay_out(self, db: Session):
        db_profile = detection_profiles.get_profile(db, self.profile_id)
        detection_profiles.update_profile(
            db,
            db_profile,
            profile_schemas.DetectionProfileUpdate(
                gate=profile_schemas.ProfileGate(enabled=True, max_removals=0)
            ),
        )
        profile_gate.ready(self.profile_id)
        # Narrowing the profile would remove everything: those stay out there.
        detection_profiles.update_profile(
            db,
            db_profile,
            profile_schemas.DetectionProfileUpdate(
                rules=profile_schemas.ProfileRules(types=["url"], min_score=0)
            ),
        )
        profile_gate.ready(self.profile_id)
        released = get_redis_client().scard(profile_gate.baseline_key(self.profile_id))
        # The sentinel, and the three domains still released.
        assert released == 4
        db.expire_all()
        assert (self._releases(db)[-1].status, self._releases(db)[-1].removed) == (
            "held",
            3,
        )

    def test_check_looks_ahead_and_lifts(self, db: Session):
        profile_gate.ready(self.profile_id)
        _write(LATER, offset=10)
        assert profile_gate.check(self.profile_id) == ["3 additions, more than 2"]
        db.expire_all()
        assert self._releases(db)[-1].status == "held"

        # The gate opened up: the hold no longer applies.
        db_profile = detection_profiles.get_profile(db, self.profile_id)
        detection_profiles.update_profile(
            db,
            db_profile,
            profile_schemas.DetectionProfileUpdate(
                gate=profile_schemas.ProfileGate(enabled=True, max_additions=10)
            ),
        )
        assert profile_gate.check(self.profile_id) == []
        db.expire_all()
        assert self._releases(db)[-1].status == "lifted"
        # Looking ahead releases nothing: the next run still sees 3 additions.
        profile_gate.ready(self.profile_id)
        db.expire_all()
        assert (self._releases(db)[-1].status, self._releases(db)[-1].added) == (
            "released",
            3,
        )

    def test_exclusions_are_never_held(self, db: Session):
        db_profile = detection_profiles.get_profile(db, self.profile_id)
        detection_profiles.update_profile(
            db,
            db_profile,
            profile_schemas.DetectionProfileUpdate(
                rules=profile_schemas.ProfileRules(
                    types=["domain"], min_score=0, tlp_ceiling="tlp:amber"
                ),
                gate=profile_schemas.ProfileGate(enabled=True, max_removals=0),
            ),
        )
        profile_gate.ready(self.profile_id)
        # Tagged tlp:red: it must leave the controls, held removals or not.
        _write(FIRST[:1], offset=0, tags=[{"name": "tlp:red"}])
        profile_gate.ready(self.profile_id)
        released = get_redis_client().smembers(
            profile_gate.baseline_key(self.profile_id)
        )
        released = {m.decode() if isinstance(m, bytes) else m for m in released}
        assert indicators.indicator_uuid("domain", FIRST[0]) not in released
        _write(FIRST[:1], offset=0)

    def test_held_removals_still_honour_exclusions(self, db: Session):
        from app.repositories import stream_exports

        db_profile = detection_profiles.get_profile(db, self.profile_id)
        detection_profiles.update_profile(
            db,
            db_profile,
            profile_schemas.DetectionProfileUpdate(
                rules=profile_schemas.ProfileRules(
                    types=["domain"], min_score=0, tlp_ceiling="tlp:amber"
                ),
                gate=profile_schemas.ProfileGate(enabled=True, max_removals=0),
            ),
        )
        profile_gate.ready(self.profile_id)
        # Narrowed: every domain leaves, a soft removal the gate holds...
        detection_profiles.update_profile(
            db,
            db_profile,
            profile_schemas.DetectionProfileUpdate(
                rules=profile_schemas.ProfileRules(
                    types=["url"], min_score=0, tlp_ceiling="tlp:amber"
                )
            ),
        )
        profile_gate.ready(self.profile_id)
        # ...but one is tagged tlp:red since: that one leaves now, though its
        # first failing rule is still its type.
        _write(FIRST[:1], offset=0, tags=[{"name": "tlp:red"}])
        export = stream_exports.prepare_attribute_export(
            "*",
            "ndjson",
            index=stream_exports.INDICATORS_INDEX,
            profile=detection_profiles.load(self.profile_id),
        )
        values = [
            json.loads(line)["value"]
            for line in "".join(stream_exports.stream(export)).splitlines()
        ]
        assert sorted(values) == sorted(FIRST[1:])
        _write(FIRST[:1], offset=0)

    def test_streams_send_only_what_was_released(self, db: Session):
        from app.repositories import stream_exports

        profile_gate.ready(self.profile_id)
        since = int(time.time()) - 1
        _write(LATER, offset=10)
        profile = detection_profiles.load(self.profile_id)
        # Pulled over HTTP: released first, so the additions it holds stay out.
        full = stream_exports.prepare_attribute_export(
            "*", "ndjson", index=stream_exports.INDICATORS_INDEX, profile=profile
        )
        values = [
            json.loads(line)["value"]
            for line in "".join(stream_exports.stream(full)).splitlines()
        ]
        assert sorted(values) == sorted(FIRST)
        delta = stream_exports.prepare_attribute_export(
            "*",
            "ndjson",
            since=str(since),
            index=stream_exports.INDICATORS_INDEX,
            profile=profile,
        )
        records = [
            json.loads(line)
            for line in "".join(stream_exports.stream(delta)).splitlines()
        ]
        assert not [r for r in records if r.get("value") in LATER]

    @pytest.mark.parametrize(
        "scopes", [["detection_profiles:read", "indicators:review"]]
    )
    def test_api(self, client: TestClient, auth_token: auth.Token, db: Session):
        headers = {"Authorization": "Bearer " + auth_token}
        url = f"/detection-profiles/{self.profile_id}/changes"

        first = client.get(url, headers=headers).json()
        assert first["changes"]["first"] is True
        assert first["reasons"] == []
        profile_gate.ready(self.profile_id)

        _write(LATER, offset=10)
        preview = client.get(url, headers=headers)
        assert preview.status_code == status.HTTP_200_OK, preview.text
        body = preview.json()
        assert body["changes"]["added"] == 3
        assert body["changes"]["added_by_type"] == {"domain": 3}
        assert body["changes"]["added_by_source"][0]["key"] == "local"
        assert body["reasons"] == ["3 additions, more than 2"]
        assert body["held"] is False

        # A dry run of an edit: only URLs would leave every domain out.
        dry = client.post(url, json={"rules": {"types": ["url"]}}, headers=headers)
        assert dry.json()["changes"]["added"] == 0
        assert dry.json()["changes"]["removed"] == 3
        assert dry.json()["changes"]["removed_by_reason"] == {"type": 3}

        profile_gate.check(self.profile_id)
        listed = client.get("/detection-profiles", headers=headers).json()
        assert [p["held"] for p in listed] == [True]

        seen = client.get(url, headers=headers).json()["fingerprint"]
        # Something joined after the reviewer looked: not what they approve.
        _write(AFTER, offset=20)
        moved = client.post(
            f"{url}/approve", json={"fingerprint": seen}, headers=headers
        )
        assert moved.status_code == status.HTTP_409_CONFLICT
        seen = client.get(url, headers=headers).json()["fingerprint"]
        approved = client.post(
            f"{url}/approve", json={"fingerprint": seen}, headers=headers
        )
        assert approved.status_code == status.HTTP_200_OK, approved.text
        assert approved.json()["status"] == "approved"
        after = client.get(url, headers=headers).json()
        assert after["held"] is False
        assert after["changes"]["added"] == 0
        assert [r["status"] for r in after["releases"]][:2] == ["approved", "lifted"]

    # ── Who sees what of a preview ───────────────────────────────────────

    @staticmethod
    def _viewer(user, *scopes):
        """Someone with these scopes, and what their request may do."""
        viewer = SimpleNamespace(
            id=user.id, org_id=user.org_id, role=SimpleNamespace(scopes=list(scopes))
        )
        request = SimpleNamespace(state=SimpleNamespace(credential_scopes=list(scopes)))
        return viewer, lambda scope: privileges.may(request, viewer, scope)

    @pytest.fixture
    def people(self, db: Session, organisation_1):
        """Two of one organisation, and one of another."""
        now = datetime.now(timezone.utc)
        other_org = organisation_models.Organisation(
            name="Gate other",
            date_created=now,
            date_modified=now,
            created_by=1,
            local=True,
        )
        db.add(other_org)
        db.commit()
        users = [
            user_models.User(
                org_id=org_id, role_id=3, email=f"{name}@gate.test", hashed_password="x"
            )
            for name, org_id in (
                ("owner", organisation_1.id),
                ("colleague", organisation_1.id),
                ("outsider", other_org.id),
            )
        ]
        db.add_all(users)
        db.commit()
        yield SimpleNamespace(owner=users[0], colleague=users[1], outsider=users[2])
        db.rollback()
        db.query(edl_models.Edl).delete()
        db.query(sink_models.Sink).delete()
        db.query(export_models.Export).delete()
        db.query(release_models.ProfileRelease).delete()
        for user in users:
            db.delete(user)
        db.commit()
        db.query(organisation_models.Organisation).filter_by(id=other_org.id).delete()
        db.commit()

    def test_who_approved_is_audit_data(self, db: Session, people, organisation_1):
        db.add(
            release_models.ProfileRelease(
                profile_id=self.profile_id,
                status="approved",
                members=1,
                added=1,
                removed=0,
                user_id=people.owner.id,
                created_at=datetime.now(timezone.utc),
            )
        )
        db.commit()

        def approver(user, *scopes):
            viewer = self._viewer(user, "detection_profiles:read", *scopes)
            (release,) = profile_gate.releases(db, self.profile_id, *viewer)
            assert release["user_organisation"] == organisation_1.name
            return release["user_email"]

        assert approver(people.colleague) == "owner@gate.test"
        assert approver(people.outsider) is None
        assert approver(people.outsider, "audit_logs:admin") == "owner@gate.test"
        assert approver(people.outsider, "*") == "owner@gate.test"

    def test_outputs_of_others_are_only_counted(self, db: Session, people):
        now = datetime.now(timezone.utc)
        db.add_all(
            [
                export_models.Export(
                    user_id=people.owner.id,
                    name="Owner's export",
                    query="",
                    profile_id=self.profile_id,
                    created_at=now,
                ),
                edl_models.Edl(
                    org_id=people.owner.org_id,
                    name="Owner's EDL",
                    profile_id=self.profile_id,
                    list_type="domain",
                    vendor="generic",
                    created_at=now,
                ),
                sink_models.Sink(
                    name="Sink",
                    type="webhook",
                    filters={"profile_id": self.profile_id},
                    created_at=now,
                ),
            ]
        )
        db.commit()
        READ = ["exports:read", "edls:read", "sinks:read"]

        def seen(user, *scopes):
            shown, hidden = profile_gate.visible_consumers(
                db, self.profile_id, *self._viewer(user, *scopes)
            )
            return {c["kind"] for c in shown}, hidden

        everything = {"export", "edl", "sink"}
        assert seen(people.owner, *READ) == (everything, {})
        assert seen(people.colleague, *READ) == ({"edl", "sink"}, {"export": 1})
        assert seen(people.outsider, *READ) == ({"sink"}, {"export": 1, "edl": 1})
        assert seen(people.outsider, "*") == (everything, {})
        # Theirs, but without the scopes to open them.
        assert seen(people.owner, "detection_profiles:read") == (
            set(),
            {"export": 1, "edl": 1, "sink": 1},
        )
        # An approval still runs every output.
        assert {c["kind"] for c in profile_gate.consumers(db, self.profile_id)} == (
            everything
        )

        # The preview, as the API answers it, names none of the hidden ones.
        viewer = self._viewer(people.outsider, "detection_profiles:read", *READ)
        body = profile_schemas.ChangePreview.model_validate(
            profile_gate.preview(db, self.profile_id, *viewer)
        ).model_dump_json()
        assert "Owner's" not in body
        assert json.loads(body)["hidden_consumers"] == {"export": 1, "edl": 1}

    def test_whats_in_use_is_told_as_in_a_preview(
        self, client: TestClient, db: Session, people
    ):
        """Refusing to delete a profile counts others' outputs, unnamed."""
        now = datetime.now(timezone.utc)
        db.add_all(
            [
                export_models.Export(
                    user_id=people.owner.id,
                    name=name,
                    query="",
                    profile_id=self.profile_id,
                    created_at=now,
                )
                for name in ("Owner's export", "Owner's other export")
            ]
            + [
                sink_models.Sink(
                    name="Firewall",
                    type="webhook",
                    filters={"profile_id": self.profile_id},
                    created_at=now,
                )
            ]
        )
        # Full admins: what is told goes by the key's scopes.
        people.owner.role_id = people.outsider.role_id = 1
        db.commit()

        def refusal(user, *scopes):
            _, token = api_keys.create_key(
                db, user.id, "gate", ["detection_profiles:delete", *scopes]
            )
            response = client.delete(
                f"/detection-profiles/{self.profile_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert response.status_code == status.HTTP_409_CONFLICT, response.text
            return response.json()["detail"]

        named = refusal(people.owner, "exports:read", "sinks:read")
        assert "Owner's export" in named and "sink 'Firewall'" in named
        assert "can't open" not in named
        hidden = refusal(people.outsider, "sinks:read")
        assert hidden == (
            "Still used by sink 'Firewall', 2 exports you can't open; "
            "point them elsewhere first"
        )
        users = detection_profiles.users_of(db, self.profile_id)
        outsider = self._viewer(people.outsider, "exports:read", "sinks:read")
        assert detection_profiles.describe_users(users, *outsider) == (
            "sink 'Firewall', 2 exports you can't open"
        )

    def test_an_api_key_shows_no_more_than_its_scopes(
        self, client: TestClient, db: Session, people
    ):
        """Even a full admin's, whose role alone would show everything."""
        people.outsider.role_id = 1
        now = datetime.now(timezone.utc)
        db.add_all(
            [
                export_models.Export(
                    user_id=people.owner.id,
                    name="Owner's export",
                    query="",
                    profile_id=self.profile_id,
                    created_at=now,
                ),
                release_models.ProfileRelease(
                    profile_id=self.profile_id,
                    status="approved",
                    members=1,
                    added=1,
                    removed=0,
                    user_id=people.owner.id,
                    created_at=now,
                ),
            ]
        )
        db.commit()

        def preview(*scopes):
            _, token = api_keys.create_key(
                db, people.outsider.id, "gate", ["detection_profiles:read", *scopes]
            )
            url = f"/detection-profiles/{self.profile_id}/changes"
            headers = {"Authorization": f"Bearer {token}"}
            seen = []
            for answer in (
                client.get(url, headers=headers),
                client.post(url, json={"rules": {}}, headers=headers),
            ):
                assert answer.status_code == status.HTTP_200_OK, answer.text
                body = answer.json()
                seen.append(
                    (
                        body["releases"][0]["user_email"],
                        [c["name"] for c in body["consumers"]],
                        body["hidden_consumers"],
                    )
                )
            assert seen[0] == seen[1]
            return seen[0]

        assert preview() == (None, [], {"export": 1})
        assert preview("exports:read", "audit_logs:admin") == (
            "owner@gate.test",
            ["Owner's export"],
            {},
        )

    @pytest.mark.parametrize("scopes", [["detection_profiles:read"]])
    def test_approving_needs_the_scope(
        self, client: TestClient, auth_token: auth.Token
    ):
        response = client.post(
            f"/detection-profiles/{self.profile_id}/changes/approve",
            json={"fingerprint": "0" * 64},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_runs_send_only_what_was_released(self, db: Session):
        from app.repositories import stream_exports

        profile_gate.ready(self.profile_id)
        # Joins after the check, before the run reads the profile.
        _write(LATER, offset=10)
        export = stream_exports.prepare_attribute_export(
            "*",
            "ndjson",
            index=stream_exports.INDICATORS_INDEX,
            profile=detection_profiles.load(self.profile_id),
        )
        export.released = profile_gate.baseline_key(self.profile_id)
        lines = "".join(stream_exports.stream(export)).splitlines()
        assert sorted(json.loads(line)["value"] for line in lines) == sorted(FIRST)

    @pytest.mark.parametrize("scopes", [["detection_profiles:update"]])
    def test_review_settings_need_a_reviewer(
        self, client: TestClient, auth_token: auth.Token
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        url = f"/detection-profiles/{self.profile_id}"
        # Switching the gate off would let held changes out.
        off = client.patch(url, json={"gate": {"enabled": False}}, headers=headers)
        assert off.status_code == status.HTTP_403_FORBIDDEN
        assert "indicators:review" in off.json()["detail"]
        auto = client.patch(url, json={"auto_approve": True}, headers=headers)
        assert auto.status_code == status.HTTP_403_FORBIDDEN
        # Anything else is the editor's to change.
        renamed = client.patch(url, json={"name": "Renamed"}, headers=headers)
        assert renamed.status_code == status.HTTP_200_OK, renamed.text

    @pytest.mark.parametrize(
        "scopes", [["detection_profiles:update", "indicators:review"]]
    )
    def test_reviewers_change_review_settings(
        self, client: TestClient, auth_token: auth.Token
    ):
        response = client.patch(
            f"/detection-profiles/{self.profile_id}",
            json={"gate": {"enabled": False}},
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_200_OK, response.text
