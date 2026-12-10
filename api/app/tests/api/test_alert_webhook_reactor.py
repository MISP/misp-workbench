"""Reactor scripts triggered by alerts an alert webhook receives (#487)."""

import shutil
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.auth import auth
from app.models import alert_receiver as alert_receiver_models
from app.models import reactor as reactor_models
from app.repositories import alert_receivers as receivers
from app.repositories import reactor as reactor_repository
from app.schemas import reactor as reactor_schemas
from app.services.opensearch import get_opensearch_client
from app.services.tech_lab.reactor import triggers
from app.tests.api_tester import ApiTester

EVENT = "a1e40000-0000-4000-8000-000000000002"
C2 = "185.220.101.42"
INTERNAL = "10.1.2.3"
WAZUH = receivers.PRESETS["wazuh"]
SOURCE = "def handle(ctx, payload, trigger):\n    ctx.log(payload['known'])\n"
TRIGGER = {"resource_type": "alert_webhook", "action": "received"}


def _wazuh(srcip=INTERNAL, dstip=C2):
    sample = {**WAZUH["sample"]}
    sample["all_fields"] = {
        **sample["all_fields"],
        "data": {"srcip": srcip, "dstip": dstip},
    }
    return sample


def _receiver(**values):
    return SimpleNamespace(
        **{
            "id": 5,
            "name": "Wazuh",
            "preset": "wazuh",
            "mapping": WAZUH["mapping"],
            "only_known": True,
            **values,
        }
    )


class TestAlerts:
    """What receive hands reactor scripts, a record at a time."""

    @pytest.fixture(autouse=True)
    def _lookups(self, monkeypatch):
        from app.repositories import sightings

        monkeypatch.setattr(
            sightings,
            "find_sighted_attributes",
            lambda values: {
                v: [
                    {
                        "_source": {
                            "uuid": f"a1e40000-1000-4000-8000-00000000000{i}",
                            "type": "ip-dst",
                            "value": v,
                            "event_uuid": EVENT,
                        }
                    }
                    for i in range(2)
                ]
                for v in values
                if v == C2
            },
        )
        self.reported = []
        monkeypatch.setattr(
            sightings,
            "create_sightings",
            lambda user, docs: self.reported.extend(docs),
        )

    def test_a_wazuh_alert_hitting_two_values(self):
        result, alerts = receivers.receive(
            MagicMock(), _receiver(), _wazuh(), "192.0.2.7"
        )
        # The sender learns nothing more than before.
        assert result == {"records": 1}
        [alert] = alerts
        assert alert["receiver"] == {"id": 5, "name": "Wazuh", "preset": "wazuh"}
        assert alert["record"]["all_fields"]["rule"]["description"] == (
            "Connection to a known C2 address"
        )
        assert alert["mapped"]["source"] == "Connection to a known C2 address"
        assert alert["mapped"]["type"] == "positive"
        assert alert["mapped"]["values"] == [INTERNAL, C2]
        # Only known values became sightings; scripts hear of both.
        assert alert["known"] == [C2]
        assert alert["unknown"] == [INTERNAL]
        assert [a["event_uuid"] for a in alert["attributes"]] == [EVENT, EVENT]
        assert [s["value"] for s in alert["sightings"]] == [C2]
        assert [d["value"] for d in self.reported] == [C2]
        assert alert["remote_addr"] == "192.0.2.7"
        assert alert["received_at"]

    def test_an_alert_with_no_known_value_still_reaches_scripts(self):
        _, [alert] = receivers.receive(
            MagicMock(), _receiver(), _wazuh(dstip="10.9.9.9"), None
        )
        assert alert["known"] == []
        assert alert["unknown"] == [INTERNAL, "10.9.9.9"]
        assert alert["sightings"] == []
        assert self.reported == []

    def test_every_value_reported_when_not_only_known(self):
        _, [alert] = receivers.receive(
            MagicMock(), _receiver(only_known=False), _wazuh(), None
        )
        assert [s["value"] for s in alert["sightings"]] == [INTERNAL, C2]
        assert alert["unknown"] == [INTERNAL]

    def test_one_alert_a_record(self):
        receiver = _receiver(
            preset="generic",
            mapping={"records": "alerts", "values": "ip", "source": "rule"},
        )
        body = {
            "alerts": [
                {"ip": C2, "rule": "first"},
                {"ip": INTERNAL, "rule": "second"},
                {"rule": "third, with no value"},
            ]
        }
        result, alerts = receivers.receive(MagicMock(), receiver, body, None)
        assert result == {"records": 3}
        assert [(a["mapped"]["source"], a["known"], a["unknown"]) for a in alerts] == [
            ("first", [C2], []),
            ("second", [], [INTERNAL]),
            ("third, with no value", [], []),
        ]

    def test_samples(self):
        samples = receivers.sample_alerts()
        assert {s["preset"] for s in samples} == set(receivers.PRESETS)
        for sample in samples:
            payload = sample["payload"]
            assert payload["receiver"]["preset"] == sample["preset"]
            # A private address never stands for a known value.
            assert payload["known"] == [C2], sample["preset"]
            assert [a["value"] for a in payload["attributes"]] == [C2]
            assert [s["value"] for s in payload["sightings"]] == [C2]


class TestFilters:
    ALERT = {
        "receiver": {"id": 5, "preset": "wazuh"},
        "mapped": {"type": "false-positive"},
        "known": [],
    }

    @pytest.mark.parametrize(
        "filters, fires",
        [
            ({}, True),
            ({"receivers": [5]}, True),
            ({"receivers": ["5"]}, True),
            ({"receivers": [6]}, False),
            ({"presets": ["wazuh", "splunk"]}, True),
            ({"presets": ["splunk"]}, False),
            ({"sighting_types": ["false-positive"]}, True),
            ({"sighting_types": ["positive"]}, False),
            ({"only_known": True}, False),
            ({"only_known": False}, True),
            ({"receivers": [5], "presets": ["splunk"]}, False),
        ],
    )
    def test_filters(self, filters, fires):
        assert (
            triggers.matches_filters(
                [{**TRIGGER, "filters": filters}],
                "alert_webhook",
                "received",
                self.ALERT,
            )
            is fires
        )

    def test_only_known(self):
        alert = {**self.ALERT, "known": [C2]}
        assert triggers.matches_filters(
            [{**TRIGGER, "filters": {"only_known": True}}],
            "alert_webhook",
            "received",
            alert,
        )

    def test_triggers_are_received_alerts_alone(self):
        reactor_schemas.ReactorTrigger(**TRIGGER)
        with pytest.raises(ValidationError):
            reactor_schemas.ReactorTrigger(
                resource_type="alert_webhook", action="created"
            )
        with pytest.raises(ValidationError):
            reactor_schemas.ReactorTrigger(resource_type="sighting", action="received")


class FakeRedis:
    def __init__(self):
        self.values = {}

    def incrby(self, key, count):
        self.values[key] = self.values.get(key, 0) + count
        return self.values[key]

    def expire(self, key, seconds):
        pass


class TestNotify:
    NOW = 1_792_000_000.0

    @pytest.fixture(autouse=True)
    def _wiring(self, monkeypatch):
        from app.services import redis
        from app.worker import tasks

        self.redis = FakeRedis()
        monkeypatch.setattr(redis, "get_redis_client", lambda: self.redis)
        self.subscribed = True
        monkeypatch.setattr(
            reactor_repository,
            "has_active_subscriber",
            lambda resource, action: self.subscribed,
        )
        self.delay = MagicMock()
        monkeypatch.setattr(tasks.reactor_dispatch, "delay", self.delay)

    def test_capped_a_minute_per_webhook(self):
        alerts = [{"n": i} for i in range(receivers.REACTOR_ALERTS_PER_MINUTE + 10)]
        assert receivers.notify_reactor(5, alerts, now=self.NOW) == 60
        assert self.delay.call_count == 60
        assert self.delay.call_args.args[:2] == ("alert_webhook", "received")
        # The minute is spent for this webhook, not for another...
        assert receivers.notify_reactor(5, alerts[:1], now=self.NOW + 1) == 0
        assert receivers.notify_reactor(6, alerts[:1], now=self.NOW + 1) == 1
        # ...and the next minute starts afresh.
        assert receivers.notify_reactor(5, alerts[:1], now=self.NOW + 60) == 1

    def test_nothing_queued_without_a_subscriber(self):
        self.subscribed = False
        assert receivers.notify_reactor(5, [{"n": 1}], now=self.NOW) == 0
        assert self.delay.call_count == 0
        assert self.redis.values == {}

    def test_redis_down_queues_them_all(self, monkeypatch):
        from app.services import redis

        def down():
            raise ConnectionError("down")

        monkeypatch.setattr(redis, "get_redis_client", down)
        assert receivers.notify_reactor(5, [{"n": 1}, {"n": 2}], now=self.NOW) == 2


def _owner(scopes, org_id=1, disabled=False):
    return SimpleNamespace(
        org_id=org_id, disabled=disabled, role=SimpleNamespace(scopes=scopes)
    )


class TestWhoHears:
    RECEIVER = SimpleNamespace(id=5, org_id=1)

    @pytest.mark.parametrize(
        "owner, hears",
        [
            (_owner(["alert_receivers:read"]), True),
            (_owner(["alert_receivers:*"]), True),
            (_owner(["reactor:create"]), False),
            (_owner(["alert_receivers:read"], org_id=2), False),
            (_owner(["*"], org_id=2), True),
            (_owner(["alert_receivers:read"], disabled=True), False),
            (None, False),
        ],
    )
    def test_may_receive(self, owner, hears):
        assert receivers.may_receive(owner, self.RECEIVER) is hears

    def test_dispatch_skips_scripts_whose_owner_may_not_read_the_webhook(self):
        def script(id, user_id):
            s = MagicMock(spec=reactor_models.ReactorScript)
            s.id, s.user_id, s.status, s.triggers = id, user_id, "active", [TRIGGER]
            return s

        owners = {
            10: _owner(["alert_receivers:read"]),
            11: _owner(["alert_receivers:read"], org_id=2),
        }
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [
            script(1, 10),
            script(2, 11),
        ]
        db.get.side_effect = lambda model, id: (
            self.RECEIVER
            if model is alert_receiver_models.AlertReceiver and id == 5
            else owners.get(id)
        )
        queued = []
        db.add.side_effect = lambda run: (
            setattr(run, "id", 100 + run.script_id),
            queued.append(run.script_id),
        )
        with patch("app.worker.tasks.run_reactor_script") as task:
            ids = reactor_repository.dispatch_triggered_scripts(
                db, "alert_webhook", "received", {"receiver": {"id": 5}}
            )
            assert task.apply_async.call_count == 1
        assert queued == [1]
        assert ids == [101]

        # A webhook deleted since: nobody hears of it.
        with patch("app.worker.tasks.run_reactor_script") as task:
            assert (
                reactor_repository.dispatch_triggered_scripts(
                    db, "alert_webhook", "received", {"receiver": {"id": 9}}
                )
                == []
            )


@pytest.fixture
def _local_storage(monkeypatch):
    from app.settings import get_settings

    monkeypatch.setattr(get_settings().Storage, "engine", "local")
    yield
    shutil.rmtree("/tmp/reactor", ignore_errors=True)


MANAGE = [
    "alert_receivers:read",
    "alert_receivers:manage",
    "sightings:create",
    "reactor:create",
    "reactor:read",
    "reactor:update",
]


@pytest.mark.usefixtures("_local_storage")
class TestAlertWebhookTrigger(ApiTester):
    @pytest.fixture(scope="class", autouse=True)
    def dataset(self, cleanup, db: Session, api_tester_user):
        # The script's owner reads webhooks through their role, as the
        # dispatch checks; the test user's role (User) doesn't.
        from app.models import role as role_models

        role = role_models.Role(id=43, name="alert script writer", scopes=MANAGE)
        db.add(role)
        db.commit()
        original_role = api_tester_user.role_id
        api_tester_user.role_id = role.id
        db.commit()

        client = get_opensearch_client()
        client.index(
            index="misp-attributes",
            id="a1e40000-1000-4000-8000-0000000000aa",
            body={
                "uuid": "a1e40000-1000-4000-8000-0000000000aa",
                "event_uuid": EVENT,
                "type": "ip-dst",
                "category": "Network activity",
                "value": C2,
                "to_ids": True,
                "deleted": False,
                "comment": "",
                "timestamp": int(time.time()),
                "tags": [],
            },
        )
        client.indices.refresh(index="misp-attributes")
        yield
        api_tester_user.role_id = original_role
        db.commit()
        db.delete(role)
        db.commit()

    @pytest.fixture(autouse=True)
    def _clean(self, db: Session):
        def clean():
            db.query(reactor_models.ReactorRun).delete()
            db.query(reactor_models.ReactorScript).delete()
            db.query(alert_receiver_models.AlertReceiver).delete()
            db.commit()
            # The alerts' sightings, searchable first so none is left over.
            client = get_opensearch_client()
            client.indices.refresh(index="misp-sightings", ignore=[404])
            client.delete_by_query(
                index="misp-sightings",
                body={"query": {"match_all": {}}},
                refresh=True,
                ignore=[404],
            )

        clean()
        yield
        clean()

    def _script(self, client, headers, filters=None):
        return client.post(
            "/tech-lab/reactor/scripts/",
            json={
                "name": f"triage {filters}",
                "triggers": [{**TRIGGER, "filters": filters}],
                "source": SOURCE,
            },
            headers=headers,
        )

    @pytest.mark.parametrize("scopes", [["reactor:create", "reactor:update"]])
    def test_subscribing_takes_reading_webhooks(
        self, client: TestClient, auth_token: auth.Token
    ):
        headers = {"Authorization": "Bearer " + auth_token}
        refused = self._script(client, headers)
        assert refused.status_code == status.HTTP_403_FORBIDDEN
        assert "alert_receivers:read" in refused.json()["detail"]
        other = client.post(
            "/tech-lab/reactor/scripts/",
            json={
                "name": "on sightings",
                "triggers": [{"resource_type": "sighting", "action": "created"}],
                "source": SOURCE,
            },
            headers=headers,
        )
        assert other.status_code == status.HTTP_201_CREATED, other.text
        patched = client.patch(
            f"/tech-lab/reactor/scripts/{other.json()['id']}",
            json={"triggers": [TRIGGER]},
            headers=headers,
        )
        assert patched.status_code == status.HTTP_403_FORBIDDEN

    @pytest.mark.parametrize("scopes", [MANAGE])
    def test_a_wazuh_alert_runs_the_script_once(
        self, client: TestClient, auth_token: auth.Token, db: Session
    ):
        from app.worker import tasks

        headers = {"Authorization": "Bearer " + auth_token}
        created = client.post(
            "/alert-receivers",
            json={"name": "Wazuh", "preset": "wazuh"},
            headers=headers,
        ).json()
        other = client.post(
            "/alert-receivers",
            json={"name": "Elsewhere", "preset": "wazuh"},
            headers=headers,
        ).json()
        script = self._script(client, headers, {"receivers": [created["id"]]})
        assert script.status_code == status.HTTP_201_CREATED, script.text

        # The dispatch runs where the worker would; the script's run is
        # queued, not executed.
        with patch.object(
            tasks.reactor_dispatch,
            "delay",
            side_effect=lambda *args: tasks.reactor_dispatch(*args),
        ), patch.object(
            tasks.run_reactor_script,
            "apply_async",
            return_value=MagicMock(id="celery-task"),
        ) as run:
            posted = client.post(created["path"], json=_wazuh())
            assert posted.status_code == status.HTTP_202_ACCEPTED, posted.text
            assert posted.json() == {"records": 1}
            assert run.call_count == 1

            # All its values unknown: no sighting, but the script runs.
            client.post(created["path"], json=_wazuh(dstip="10.9.9.9"))
            assert run.call_count == 2

            # The webhook it isn't filtered on.
            client.post(other["path"], json=_wazuh())
            assert run.call_count == 2

        runs = (
            db.query(reactor_models.ReactorRun)
            .order_by(reactor_models.ReactorRun.id)
            .all()
        )
        assert [r.script_id for r in runs] == [script.json()["id"]] * 2
        first, second = (r.triggered_by for r in runs)
        assert (first["resource_type"], first["action"]) == (
            "alert_webhook",
            "received",
        )
        alert = first["payload"]
        assert alert["receiver"]["id"] == created["id"]
        assert alert["mapped"]["source"] == "Connection to a known C2 address"
        assert alert["known"] == [C2]
        assert alert["unknown"] == [INTERNAL]
        assert [s["value"] for s in alert["sightings"]] == [C2]
        assert [a["event_uuid"] for a in alert["attributes"]] == [EVENT]
        assert second["payload"]["known"] == []
        assert second["payload"]["sightings"] == []

    @pytest.mark.parametrize("scopes", [["reactor:read"]])
    def test_samples(self, client: TestClient, auth_token: auth.Token):
        response = client.get(
            "/tech-lab/reactor/samples/alert_webhook",
            headers={"Authorization": "Bearer " + auth_token},
        )
        assert response.status_code == status.HTTP_200_OK
        assert {s["preset"] for s in response.json()} == set(receivers.PRESETS)
