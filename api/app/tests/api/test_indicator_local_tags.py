"""Tags on indicators themselves: value-level, kept through rebuilds (#483)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import auth
from app.models import audit_log as audit_log_models
from app.models import indicator_tag as tag_models
from app.repositories import detection_profiles
from app.repositories import indicator_tags
from app.repositories import indicators
from app.repositories import sinks as sinks_repository
from app.services.opensearch import get_opensearch_client
from app.services.sinks import formatters
from app.tests.api.test_indicators import (
    _attribute,
    _event,
    _indicator,
    _refresh,
    _reset_redis,
)
from app.tests.api_tester import ApiTester

C2 = "c2.example-cobalt.net"
OTHER = "other.example-cobalt.net"
FEED_EVENT = "cdcdcdcd-0000-4000-8000-000000000001"
LATER_EVENT = "cdcdcdcd-0000-4000-8000-000000000002"
C2_IN_FEED = "cdcdcdcd-1000-4000-8000-000000000001"
C2_LATER = "cdcdcdcd-1000-4000-8000-000000000002"
OTHER_IN_FEED = "cdcdcdcd-1000-4000-8000-000000000003"
TAG = ["indicators:tag"]


class TestNames:
    @pytest.mark.parametrize(
        "name", ["campaign:acme", "blocked-on:fw-edge", ' keep "alerting" ']
    )
    def test_taken(self, name):
        assert indicator_tags.check_name(name) == name.strip()

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "  ",
            "tlp:red",
            "TLP:AMBER+STRICT",
            "tlp:anything",
            'workbench:validation="private-ip"',
            "x" * 256,
        ],
    )
    def test_refused(self, name):
        with pytest.raises(indicator_tags.InvalidTag):
            indicator_tags.check_name(name)

    def test_indicator_refs(self):
        uuid = indicators.indicator_uuid("domain", C2)
        assert indicator_tags.indicator_ref(uuid) == uuid
        assert indicator_tags.indicator_ref({"type": "domain", "value": C2}) == uuid
        with pytest.raises(ValueError):
            indicator_tags.indicator_ref({"value": C2})
        with pytest.raises(ValueError):
            indicator_tags.indicator_ref("not a uuid")

    @pytest.mark.parametrize(
        "scopes, disabled, may",
        [
            (["indicators:tag"], False, True),
            (["indicators:*"], False, True),
            (["*"], False, True),
            (["indicators:review"], False, False),
            (["indicators:tag"], True, False),
        ],
    )
    def test_who_may_tag(self, scopes, disabled, may):
        user = SimpleNamespace(disabled=disabled, role=SimpleNamespace(scopes=scopes))
        assert indicator_tags.may_tag(user) is may
        assert indicator_tags.may_tag(None) is False


class TestBuild:
    EVENTS = {
        FEED_EVENT: {
            "source": {"type": "feed", "id": 1, "name": "Feed"},
            "org": None,
            "tags": ["tlp:green", "campaign:derived"],
        }
    }

    def _build(self, local_tags=None):
        return indicators.build_indicator(
            "domain",
            C2,
            [_attribute(C2_IN_FEED, FEED_EVENT, "domain", C2)],
            self.EVENTS,
            local_tags=local_tags,
        )

    def test_merged_with_the_derived_tags(self):
        doc = self._build(["campaign:acme", "campaign:derived"])
        assert doc["tags"] == ["campaign:acme", "campaign:derived", "tlp:green"]
        assert doc["local_tags"] == ["campaign:acme", "campaign:derived"]
        # campaign:derived is a source's too, so sinks still send it.
        assert doc["local_only_tags"] == ["campaign:acme"]
        assert doc["tlp"] == "tlp:green"

    def test_none_leaves_the_document_as_it_was(self):
        doc = self._build()
        assert "local_tags" not in doc
        # So no indicator is rewritten for having none.
        assert doc["checksum"] == self._build([])["checksum"]
        assert doc["checksum"] != self._build(["campaign:acme"])["checksum"]


class TestSinks:
    INDICATOR = {
        "uuid": "x",
        "tags": ["campaign:acme", "campaign:derived", "tlp:green"],
        "local_tags": ["campaign:acme", "campaign:derived"],
        "local_only_tags": ["campaign:acme"],
    }

    def _record(self):
        record = formatters.build_record({"type": "domain", "value": C2}, {})
        return formatters.with_indicator(record, self.INDICATOR)

    def test_a_tag_a_source_reports_too_is_sent(self):
        # campaign:derived comes from another attribute of the value as
        # well as from an analyst: the source's tag reaches the payload.
        assert "campaign:derived" in self._record()["tags"]

    def test_filters_see_them_payloads_dont(self):
        record = self._record()
        assert record["tags"] == ["campaign:derived", "tlp:green"]
        assert "campaign:acme" in formatters.filter_tags(record)
        assert "campaign:acme" not in formatters.all_tags(record)

    def test_never_sent(self, monkeypatch):
        sent = []
        transport = SimpleNamespace(send=sent.extend, close=lambda: None)
        monkeypatch.setattr(sinks_repository, "open_transport", lambda *args: transport)
        sinks_repository._send_in_batches(
            SimpleNamespace(id=1, type="webhook", config={}), iter([[self._record()]])
        )
        assert [r["tags"] for r in sent] == [["campaign:derived", "tlp:green"]]
        assert "local_tags" not in sent[0]


@pytest.fixture
def curator(db: Session, api_tester_user):
    """The test user with indicators:tag on their role, as scripts and
    notebooks check (they act without a token)."""
    from app.models import role as role_models

    role = role_models.Role(id=44, name="indicator curator", scopes=TAG)
    db.add(role)
    db.commit()
    original = api_tester_user.role_id
    api_tester_user.role_id = role.id
    db.commit()
    yield api_tester_user
    api_tester_user.role_id = original
    db.commit()
    db.delete(role)
    db.commit()


class TestLocalTags(ApiTester):
    @pytest.fixture(scope="class", autouse=True)
    def dataset(self, cleanup):
        client = get_opensearch_client()
        _reset_redis()
        client.index(
            index="misp-events",
            id=FEED_EVENT,
            body=_event(
                FEED_EVENT,
                source={"type": "feed", "id": 3, "name": "Feed"},
                organisation={"name": "Feed Org"},
                tags=["tlp:green"],
            ),
        )
        for doc in (
            _attribute(C2_IN_FEED, FEED_EVENT, "domain", C2),
            _attribute(OTHER_IN_FEED, FEED_EVENT, "domain", OTHER),
        ):
            client.index(index="misp-attributes", id=doc["uuid"], body=doc)
        _refresh("misp-events", "misp-attributes")
        indicators.rebuild()
        yield
        _reset_redis()

    @pytest.fixture(autouse=True)
    def _clean(self, db: Session):
        def clean():
            db.query(tag_models.IndicatorTag).delete()
            db.commit()

        clean()
        yield
        clean()

    def _headers(self, token):
        return {"Authorization": "Bearer " + token}

    def _selected(self, rules) -> set:
        """What a profile selects, through its query on the index."""
        ctx = detection_profiles.context()
        _refresh(indicators.INDEX)
        hits = get_opensearch_client().search(
            index=indicators.INDEX,
            body={"query": detection_profiles.to_query(rules, ctx), "size": 100},
        )["hits"]["hits"]
        return {h["_source"]["value"] for h in hits}

    @pytest.mark.parametrize("scopes", [TAG + ["attributes:read"]])
    def test_a_tag_on_the_value(
        self, client: TestClient, auth_token: auth.Token, db: Session
    ):
        from app.schemas import detection_profile as profile_schemas

        uuid = indicators.indicator_uuid("domain", C2)
        campaign = profile_schemas.ProfileRules(tags=["campaign:*"])
        assert C2 not in self._selected(campaign)

        added = client.post(
            f"/indicators/{uuid}/tags",
            json={"tags": ["campaign:acme-treasury"]},
            headers=self._headers(auth_token),
        )
        assert added.status_code == status.HTTP_200_OK, added.text
        assert added.json() == {"indicators": 1}

        # On the indicator at once, without touching any attribute.
        doc = _indicator("domain", C2)
        assert doc["local_tags"] == ["campaign:acme-treasury"]
        assert "campaign:acme-treasury" in doc["tags"]
        assert doc["tlp"] == "tlp:green"
        attribute = get_opensearch_client().get(index="misp-attributes", id=C2_IN_FEED)
        assert attribute["_source"]["tags"] == []
        assert self._selected(campaign) == {C2}
        api = client.get(f"/indicators/{uuid}", headers=self._headers(auth_token))
        assert api.json()["local_tags"] == ["campaign:acme-treasury"]

        # Kept through a full rebuild, from scratch.
        get_opensearch_client().delete(index=indicators.INDEX, id=uuid, refresh=True)
        _reset_redis()
        indicators.rebuild()
        assert _indicator("domain", C2)["local_tags"] == ["campaign:acme-treasury"]

        # A source reporting the value later gets it too.
        client_ = get_opensearch_client()
        client_.index(
            index="misp-events",
            id=LATER_EVENT,
            body=_event(
                LATER_EVENT,
                source={"type": "local", "id": None, "name": None},
                organisation={"name": "Local Org"},
            ),
        )
        client_.index(
            index="misp-attributes",
            id=C2_LATER,
            body=_attribute(C2_LATER, LATER_EVENT, "domain", C2, timestamp=1700000500),
        )
        _refresh("misp-events", "misp-attributes")
        indicators.refresh_values([C2])
        later = _indicator("domain", C2)
        assert later["event_count"] == 2
        assert later["local_tags"] == ["campaign:acme-treasury"]

        # Removed: back to the derived tags alone.
        removed = client.delete(
            f"/indicators/{uuid}/tags",
            params={"tag": "campaign:acme-treasury"},
            headers=self._headers(auth_token),
        )
        assert removed.status_code == status.HTTP_200_OK, removed.text
        doc = _indicator("domain", C2)
        assert "local_tags" not in doc
        assert doc["tags"] == ["tlp:green"]
        assert C2 not in self._selected(campaign)

        actions = [
            (row.action, row.metadata_["tags"])
            for row in db.query(audit_log_models.AuditLog)
            .filter(audit_log_models.AuditLog.resource_type == "indicator")
            .order_by(audit_log_models.AuditLog.id)
        ]
        assert actions == [
            ("indicator_tag.added", ["campaign:acme-treasury"]),
            ("indicator_tag.removed", ["campaign:acme-treasury"]),
        ]

    @pytest.mark.parametrize("scopes", [TAG])
    def test_in_bulk(self, client: TestClient, auth_token: auth.Token):
        ids = [indicators.indicator_uuid("domain", v) for v in (C2, OTHER)]
        changed = client.post(
            "/indicators/tags",
            json={"indicators": ids, "add": ["blocked-on:fw-edge", "keep-alerting"]},
            headers=self._headers(auth_token),
        )
        assert changed.json() == {"indicators": 2}, changed.text
        assert _indicator("domain", OTHER)["local_tags"] == [
            "blocked-on:fw-edge",
            "keep-alerting",
        ]
        # Again: nothing changes.
        again = client.post(
            "/indicators/tags",
            json={"indicators": ids, "add": ["keep-alerting"]},
            headers=self._headers(auth_token),
        )
        assert again.json() == {"indicators": 0}
        client.post(
            "/indicators/tags",
            json={"indicators": ids, "remove": ["blocked-on:fw-edge"]},
            headers=self._headers(auth_token),
        )
        assert _indicator("domain", C2)["local_tags"] == ["keep-alerting"]

    @pytest.mark.parametrize("scopes", [TAG])
    def test_refusals(self, client: TestClient, auth_token: auth.Token):
        uuid = indicators.indicator_uuid("domain", C2)
        headers = self._headers(auth_token)
        tlp = client.post(
            f"/indicators/{uuid}/tags", json={"tags": ["tlp:clear"]}, headers=headers
        )
        assert tlp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
        assert "TLP" in tlp.json()["detail"]
        unknown = indicators.indicator_uuid("domain", "never.reported.example")
        missing = client.post(
            f"/indicators/{unknown}/tags", json={"tags": ["x"]}, headers=headers
        )
        assert missing.status_code == status.HTTP_404_NOT_FOUND
        not_uuid = client.post(
            "/indicators/tags",
            json={"indicators": ["nope"], "add": ["x"]},
            headers=headers,
        )
        assert not_uuid.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    @pytest.mark.parametrize("scopes", [["attributes:read", "indicators:review"]])
    def test_tagging_takes_its_scope(self, client: TestClient, auth_token: auth.Token):
        uuid = indicators.indicator_uuid("domain", C2)
        response = client.post(
            f"/indicators/{uuid}/tags",
            json={"tags": ["campaign:x"]},
            headers=self._headers(auth_token),
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED

    def test_reactor_scripts(self, db: Session, curator):
        from app.services.tech_lab.reactor.context import (
            ReactorContext,
            ReactorWriteQuotaExceeded,
        )

        script = MagicMock(id=9, user_id=curator.id, max_writes=2)
        script.name = "tagger"
        ctx = ReactorContext(db, script, MagicMock(id=1))
        ctx.tag_indicator({"type": "domain", "value": C2}, "campaign:acme")
        db.commit()
        assert _indicator("domain", C2)["local_tags"] == ["campaign:acme"]
        ctx.untag_indicator(indicators.indicator_uuid("domain", C2), "campaign:acme")
        db.commit()
        assert "local_tags" not in _indicator("domain", C2)
        # Counted against max_writes.
        with pytest.raises(ReactorWriteQuotaExceeded):
            ctx.tag_indicator({"type": "domain", "value": C2}, "campaign:acme")
        actions = [
            row.action
            for row in db.query(audit_log_models.AuditLog).filter(
                audit_log_models.AuditLog.actor_type == "reactor_script"
            )
        ]
        assert actions == [
            "reactor.write.indicator.tag",
            "reactor.write.indicator.untag",
        ]

    def test_scripts_need_the_scope_too(self, db: Session, api_tester_user):
        from app.services.tech_lab.reactor.context import ReactorContext

        script = MagicMock(id=9, user_id=api_tester_user.id, max_writes=5)
        ctx = ReactorContext(db, script, MagicMock(id=1))
        with pytest.raises(PermissionError):
            ctx.tag_indicator({"type": "domain", "value": C2}, "campaign:acme")
        assert db.query(tag_models.IndicatorTag).count() == 0

    def test_notebooks(self, db: Session, curator, monkeypatch):
        from contextlib import contextmanager

        import mwctipy.client

        @contextmanager
        def session():
            yield db

        monkeypatch.setattr(mwctipy.client, "_session", session)
        lab = mwctipy.client.MwLab(user_id=curator.id, notebook_id=12)
        assert lab.tag_indicator({"type": "domain", "value": C2}, "campaign:acme") == {
            "indicators": 1
        }
        assert _indicator("domain", C2)["local_tags"] == ["campaign:acme"]
        row = (
            db.query(audit_log_models.AuditLog)
            .filter(
                audit_log_models.AuditLog.action == "indicator_tag.added",
                audit_log_models.AuditLog.actor_type == "lab_notebook",
            )
            .one()
        )
        assert (row.actor_type, row.actor_credential_id) == ("lab_notebook", 12)
