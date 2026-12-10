"""The Flowintel sink against an in-memory Flowintel: cases out, verdicts back."""

import itertools
from unittest.mock import patch

import pytest
from fastapi import status
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.auth import auth
from app.models import flowintel as flowintel_models
from app.models import sink as sink_models
from app.repositories import flowintel as flowintel_repository
from app.repositories import sinks as sinks_repository
from app.schemas import sink as sink_schemas
from app.services.opensearch import get_opensearch_client
from app.services.sinks import flowintel as fi
from app.tests.api_tester import ApiTester

EVENT = "f1f1f1f1-0000-4000-8000-000000000001"
OBJECT = "f1f1f1f1-0000-4000-8000-0000000000a1"
TEMPLATE = "43b3b146-77eb-4931-b4cc-b66c60f28734"
IP = "f1f1f1f1-0000-4000-8000-000000000011"
DOMAIN = "f1f1f1f1-0000-4000-8000-000000000012"
OBJ_DOMAIN = "f1f1f1f1-0000-4000-8000-000000000013"
OBJ_IP = "f1f1f1f1-0000-4000-8000-000000000014"
LATER = "f1f1f1f1-0000-4000-8000-000000000015"


def _attribute(uuid, value, type_="ip-dst", object_uuid=None, relation=None):
    return {
        "uuid": uuid,
        "event_uuid": EVENT,
        "object_uuid": object_uuid,
        "object_relation": relation,
        "type": type_,
        "category": "Network activity",
        "value": value,
        "to_ids": True,
        "timestamp": 1700000000,
        "comment": "",
        "deleted": False,
        "tags": [],
    }


class FakeFlowintel:
    """What the sink uses of Flowintel's case API, in memory."""

    ids = itertools.count(1)

    def __init__(self):
        self.cases = {}
        self.calls = []

    def client(self, config):
        fake = self

        class Client:
            def __getattr__(self, name):
                return getattr(fake, name)

            def close(self):
                pass

        return Client()

    def call(self, method, path, ok=(200, 201), **kwargs):
        if path == "/case/completed":
            return {
                "cases": [
                    {"id": cid, "finish_date": c["finish_date"]}
                    for cid, c in self.cases.items()
                    if c["completed"]
                ]
            }
        if path == "/case/list_status":
            return {"status": []}
        raise AssertionError(path)

    def case(self, case_id):
        case = self.cases.get(case_id)
        return dict(case, id=case_id) if case else None

    def case_by_title(self, title):
        for cid, case in self.cases.items():
            if case["title"] == title:
                return dict(case, id=cid)
        return None

    def create_case(self, payload):
        if self.case_by_title(payload["title"]):
            raise fi.FlowintelError("dup", 400, "Title already exist")
        case_id = next(self.ids)
        self.cases[case_id] = {
            **payload,
            "tasks": [],
            "attributes": [],
            "objects": [],
            "completed": False,
            "finish_date": None,
        }
        return case_id

    def create_task(self, case_id, title):
        self.cases[case_id]["tasks"].append(title)

    def attributes(self, case_id):
        return self.cases[case_id]["attributes"]

    def objects(self, case_id):
        return self.cases[case_id]["objects"]

    def create_attribute(self, case_id, attribute):
        self.calls.append(("attribute", attribute["value"]))
        self.cases[case_id]["attributes"].append(dict(attribute))

    def create_object(self, case_id, name, template_uuid, attributes):
        self.calls.append(("object", name))
        objects = self.cases[case_id]["objects"]
        objects.append(
            {
                "object_id": 100 + len(objects),
                "object_name": name,
                "object_uuid": template_uuid,
                "attributes": [dict(a) for a in attributes],
            }
        )

    def add_object_attributes(self, case_id, object_id, attributes):
        self.calls.append(("object attributes", object_id))
        for obj in self.cases[case_id]["objects"]:
            if obj["object_id"] == object_id:
                obj["attributes"].extend(dict(a) for a in attributes)

    def complete(self, case_id, when="2026-12-10 12:00"):
        self.cases[case_id]["completed"] = True
        self.cases[case_id]["finish_date"] = when


class TestFlowintel(ApiTester):
    @pytest.fixture(scope="class", autouse=True)
    def dataset(self, cleanup):
        client = get_opensearch_client()
        client.index(
            index="misp-events",
            id=EVENT,
            body={
                "uuid": EVENT,
                "info": "Flowintel case test",
                "published": True,
                "deleted": False,
                "threat_level": 1,
                "tags": [
                    {"name": "tlp:amber"},
                    {"name": 'misp-galaxy:threat-actor="APT28"'},
                ],
            },
        )
        client.index(
            index="misp-objects",
            id=OBJECT,
            body={
                "uuid": OBJECT,
                "event_uuid": EVENT,
                "name": "domain-ip",
                "template_uuid": TEMPLATE,
                "deleted": False,
            },
        )
        for doc in (
            _attribute(IP, "198.51.100.10"),
            _attribute(DOMAIN, "evil.example", "domain"),
            _attribute(OBJ_DOMAIN, "c2.example", "domain", OBJECT, "domain"),
            _attribute(OBJ_IP, "203.0.113.10", "ip-dst", OBJECT, "ip"),
        ):
            client.index(index="misp-attributes", id=doc["uuid"], body=doc)
        for index in ("misp-events", "misp-objects", "misp-attributes"):
            client.indices.refresh(index=index)
        self._clear_sightings()
        yield
        self._clear_sightings()

    @staticmethod
    def _clear_sightings():
        client = get_opensearch_client()
        if client.indices.exists(index="misp-sightings"):
            client.delete_by_query(
                index="misp-sightings",
                body={"query": {"term": {"event_uuid": EVENT}}},
                refresh=True,
                conflicts="proceed",
            )

    @pytest.fixture(autouse=True)
    def _no_sinks(self, db: Session):
        db.query(flowintel_models.FlowintelCase).delete()
        db.query(sink_models.Sink).delete()
        db.commit()
        yield
        db.query(flowintel_models.FlowintelCase).delete()
        db.query(sink_models.Sink).delete()
        db.commit()

    @pytest.fixture
    def flowintel(self):
        fake = FakeFlowintel()
        with patch.object(fi, "FlowintelClient", side_effect=fake.client):
            yield fake

    def _sink(self, db: Session, **config) -> sink_models.Sink:
        return sinks_repository.create_sink(
            db,
            sink_schemas.SinkCreate(
                name="flowintel",
                type="flowintel",
                config={
                    "url": "https://flowintel.test",
                    "api_key": "k",
                    "workbench_url": "https://wb.test",
                    "tasks": ["Triage", "Block"],
                    **config,
                },
                filters={"exclude_warninglisted": False},
            ),
        )

    def _headers(self, token):
        return {"Authorization": "Bearer " + token}

    @pytest.mark.parametrize("scopes", [["sinks:read", "sinks:create"]])
    def test_api_key_is_masked_and_case_only_filters(
        self, client: TestClient, auth_token: auth.Token
    ):
        created = client.post(
            "/sinks/",
            json={
                "name": "fi",
                "type": "flowintel",
                "config": {"url": "https://flowintel.test", "api_key": "s3cret"},
            },
            headers=self._headers(auth_token),
        )
        assert created.status_code == status.HTTP_201_CREATED, created.text
        assert created.json()["config"]["api_key"] == sink_schemas.SECRET_MASK

        for filters in ({"indicator_mode": True}, {"sync_membership": True}):
            refused = client.post(
                "/sinks/",
                json={
                    "name": "fi2",
                    "type": "flowintel",
                    "config": {"url": "https://flowintel.test", "api_key": "k"},
                    "filters": filters,
                },
                headers=self._headers(auth_token),
            )
            assert refused.status_code == status.HTTP_400_BAD_REQUEST, filters

    def test_one_case_per_event_and_nothing_twice(self, db: Session, flowintel):
        sink = self._sink(db)
        assert sinks_repository.deliver_event(sink, EVENT) == 4

        assert len(flowintel.cases) == 1
        case_id, case = next(iter(flowintel.cases.items()))
        assert case["title"] == f"Flowintel case test [{EVENT}]"
        assert case["ticket_id"] == EVENT
        assert f"https://wb.test/events/{EVENT}" in case["description"]
        assert case["tags"] == ["tlp:amber"]
        assert case["clusters"] == ["APT28"]
        assert case["tasks"] == ["Triage", "Block"]
        assert sorted(a["value"] for a in case["attributes"]) == [
            "198.51.100.10",
            "evil.example",
        ]
        [obj] = case["objects"]
        assert obj["object_name"] == "domain-ip"
        assert obj["object_uuid"] == TEMPLATE
        assert {(a["object_relation"], a["value"]) for a in obj["attributes"]} == {
            ("domain", "c2.example"),
            ("ip", "203.0.113.10"),
        }

        # Published again with one more object attribute: same case, only
        # the new attribute is added.
        later = _attribute(LATER, "203.0.113.11", "ip-dst", OBJECT, "ip")
        client = get_opensearch_client()
        client.index(index="misp-attributes", id=LATER, body=later, refresh=True)
        try:
            flowintel.calls.clear()
            sinks_repository.deliver_event(sink, EVENT)
        finally:
            client.delete(index="misp-attributes", id=LATER, refresh=True)
        assert len(flowintel.cases) == 1
        assert flowintel.calls == [("object attributes", obj["object_id"])]
        assert len(case["objects"][0]["attributes"]) == 3
        assert case["tasks"] == ["Triage", "Block"]

        db.expire_all()
        link = flowintel_repository.get_link(db, sink.id, EVENT)
        assert link.case_id == case_id
        assert len(link.sent["attributes"]) == 5
        assert link.sent["objects"] == {OBJECT: obj["object_id"]}

    def test_lost_link_finds_the_case_by_title(self, db: Session, flowintel):
        sink = self._sink(db)
        sinks_repository.deliver_event(sink, EVENT)
        db.query(flowintel_models.FlowintelCase).delete()
        db.commit()
        sinks_repository.deliver_event(sink, EVENT)
        assert len(flowintel.cases) == 1

    def test_never_another_events_case(self, db: Session, flowintel):
        sink = self._sink(db)
        flowintel.create_case(
            {"title": f"Flowintel case test [{EVENT}]", "ticket_id": "someone else"}
        )
        with pytest.raises(fi.FlowintelError):
            sinks_repository.deliver_event(sink, EVENT)
        [case] = flowintel.cases.values()
        assert case["attributes"] == []
        db.expire_all()
        assert flowintel_repository.get_link(db, sink.id, EVENT) is None

    def test_deleted_case_is_opened_again(self, db: Session, flowintel):
        sink = self._sink(db)
        sinks_repository.deliver_event(sink, EVENT)
        flowintel.cases.clear()
        sinks_repository.deliver_event(sink, EVENT)
        assert len(flowintel.cases) == 1
        db.expire_all()
        link = flowintel_repository.get_link(db, sink.id, EVENT)
        assert link.case_id in flowintel.cases

    @pytest.mark.parametrize("scopes", [["sinks:read"]])
    def test_completed_case_verdicts_become_sightings(
        self,
        db: Session,
        flowintel,
        client: TestClient,
        auth_token: auth.Token,
    ):
        sink = self._sink(db)
        sinks_repository.deliver_event(sink, EVENT)
        case_id = next(iter(flowintel.cases))
        case = flowintel.cases[case_id]

        # Not completed yet: nothing comes back.
        assert flowintel_repository.poll_sink(db, sink) == 0

        for attribute in case["attributes"]:
            if attribute["value"] == "198.51.100.10":
                attribute["ids_flag"] = False
            if attribute["value"] == "evil.example":
                attribute["comment"] = "verdict:malicious"
        case["objects"][0]["attributes"][0]["comment"] = "verdict:benign"
        flowintel.complete(case_id)

        with patch(
            "app.repositories.sightings.tasks.handle_created_sightings"
        ) as queued:
            assert flowintel_repository.poll_sink(db, sink) == 3
            # Read once per completion.
            assert flowintel_repository.poll_sink(db, sink) == 0
        assert queued.delay.called or queued.apply_async.called

        client_os = get_opensearch_client()
        client_os.indices.refresh(index="misp-sightings")
        hits = client_os.search(
            index="misp-sightings",
            body={"query": {"term": {"observer.source": f"Flowintel case {case_id}"}}},
        )["hits"]["hits"]
        assert sorted((h["_source"]["value"], h["_source"]["type"]) for h in hits) == [
            ("198.51.100.10", "false-positive"),
            ("c2.example", "false-positive"),
            ("evil.example", "positive"),
        ]

        links = client.get(
            f"/events/{EVENT}/flowintel-cases", headers=self._headers(auth_token)
        )
        assert links.status_code == status.HTTP_200_OK, links.text
        [link] = links.json()
        assert link["case_id"] == case_id
        assert link["url"] == f"https://flowintel.test/case/{case_id}"
        assert link["completed"] is True
        assert link["outcome"]["domain|evil.example"] == "positive"
