"""The OpenSearch setup against a real cluster, on indices of its own."""

import json
from types import SimpleNamespace

import pytest
import requests
from app.tests.api_tester import require_test_environment
from app.upgrade import opensearch
from opensearchpy.exceptions import AuthenticationException
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
from opensearchpy.exceptions import NotFoundError

INDEX = "test-upgrade-setup"
PIPELINE = "test-upgrade-pipeline"
MANAGED = "test-upgrade-managed"
TEMPLATE = "test-upgrade-template"


@pytest.fixture
def client():
    require_test_environment()
    client = opensearch.connect()
    yield client
    client.indices.delete(index=INDEX, ignore=[404])
    client.indices.delete_index_template(name=TEMPLATE, ignore=[404])
    for name in (PIPELINE, MANAGED):
        client.ingest.delete_pipeline(id=name, ignore=[404])


@pytest.fixture
def define(tmp_path, monkeypatch):
    monkeypatch.setattr(opensearch, "DEFINITIONS_DIR", tmp_path)
    monkeypatch.setattr(opensearch, "API_MANAGED_PIPELINES", (MANAGED,))

    def write(properties, description="v1", **mapping):
        files = {
            f"pipelines/{PIPELINE}": {"description": description, "processors": []},
            f"pipelines/{MANAGED}": {"description": description, "processors": []},
            f"index-templates/{TEMPLATE}": {
                "index_patterns": [INDEX],
                "priority": 100,
                "template": {"settings": {"index.default_pipeline": PIPELINE}},
            },
            f"mappings/{INDEX}": {"mappings": {"properties": properties, **mapping}},
        }
        for name, body in files.items():
            file = tmp_path / f"{name}.json"
            file.parent.mkdir(exist_ok=True)
            file.write_text(json.dumps(body))

    return write


def _properties(client):
    return client.indices.get_mapping(index=INDEX)[INDEX]["mappings"]["properties"]


def test_creates_everything_once(client, define):
    define({"value": {"type": "keyword"}})

    planned = opensearch.Setup(client, dry_run=True).run().changes
    assert len(planned) == 4
    assert not client.indices.exists(index=INDEX)

    assert opensearch.Setup(client).run().changes == planned
    assert opensearch.Setup(client).run().changes == []


def test_adds_fields_next_to_one_it_cannot_change(client, define):
    define(
        {
            "value": {"type": "keyword"},
            "note": {"type": "text"},
            "items": {"type": "nested", "properties": {"a": {"type": "keyword"}}},
        },
        dynamic=False,
    )
    opensearch.Setup(client).run()
    define(
        {
            # needs a reindex, for the type and for the analyzer
            "value": {"type": "long"},
            "note": {"type": "text", "analyzer": "whitespace"},
            "items": {
                "type": "nested",
                "properties": {
                    "a": {"type": "keyword", "ignore_above": 64},
                    "b": {"properties": {"c": {"type": "ip"}}},
                },
            },
            "added": {"type": "date"},
        },
        dynamic="strict",
    )

    setup = opensearch.Setup(client).run()

    assert len(setup.conflicts) == 2
    assert "value is keyword, should be long" in setup.conflicts[0]
    assert "note" in setup.conflicts[1]
    live = _properties(client)
    assert live["value"] == {"type": "keyword"}
    assert live["added"] == {"type": "date"}
    assert live["items"]["type"] == "nested"
    assert live["items"]["properties"]["a"]["ignore_above"] == 64
    assert live["items"]["properties"]["b"]["properties"]["c"] == {"type": "ip"}

    # What can't be changed is reported again, but isn't a change to make.
    again = opensearch.Setup(client).run()
    assert again.changes == []
    assert len(again.conflicts) == 2


def test_updates_pipelines_but_those_of_the_api(client, define):
    define({"value": {"type": "keyword"}})
    opensearch.Setup(client).run()
    define({"value": {"type": "keyword"}}, description="v2")

    assert opensearch.Setup(client).run().changes == [f"update pipeline {PIPELINE}"]
    description = {
        name: client.ingest.get_pipeline(id=name)[name]["description"]
        for name in (PIPELINE, MANAGED)
    }
    assert description == {PIPELINE: "v2", MANAGED: "v1"}


def test_gives_an_older_index_its_pipelines(client, define):
    define({"value": {"type": "keyword"}})
    client.indices.create(index=INDEX)

    opensearch.Setup(client).run()

    settings = client.indices.get_settings(index=INDEX)[INDEX]["settings"]["index"]
    assert settings["default_pipeline"] == PIPELINE


def test_the_shipped_definitions_are_what_is_set_up(client):
    """The test cluster is set up from them, so nothing may be left to do: a
    definition OpenSearch spells differently would be written every time."""
    if not opensearch.DEFINITIONS_DIR.is_dir():
        pytest.skip("the opensearch/ directory is not mounted")
    setup = opensearch.Setup(client, dry_run=True).run()
    # Fields other tests' documents brought in don't matter, only missing ones.
    assert setup.changes == []


def test_missing_definitions_are_an_error(client, tmp_path, monkeypatch):
    monkeypatch.setattr(opensearch, "DEFINITIONS_DIR", tmp_path)
    with pytest.raises(FileNotFoundError):
        opensearch.Setup(client).run()
    with pytest.raises(NotFoundError):
        client.ingest.get_pipeline(id=PIPELINE)


class FakeCluster:
    """Stands in for the OpenSearch class: ``answers`` maps a login to the
    error it gets, if any."""

    def __init__(self, monkeypatch, answers, **env):
        self.answers, self.tried, self.slept = answers, [], []
        for name in ("USERNAME", "PASSWORD", "INITIAL_ADMIN_PASSWORD"):
            monkeypatch.delenv(f"OPENSEARCH_{name}", raising=False)
        for name, value in env.items():
            monkeypatch.setenv(f"OPENSEARCH_{name}", value)
        monkeypatch.setattr(opensearch, "OpenSearch", self.client)
        monkeypatch.setattr(
            opensearch,
            "time",
            SimpleNamespace(monotonic=lambda: sum(self.slept), sleep=self.slept.append),
        )

    def client(self, http_auth, **options):
        def info():
            self.tried.append(http_auth)
            answer = self.answers[http_auth]
            error = answer.pop(0) if answer else None
            if error:
                raise error

        return SimpleNamespace(info=info, auth=http_auth)


REFUSED = AuthenticationException(401, "Unauthorized")
DOWN = OpenSearchConnectionError("N/A", "refused", None)


def test_logs_in_as_admin_when_the_user_is_not_there_yet(monkeypatch):
    cluster = FakeCluster(
        monkeypatch,
        {("api", "a"): [REFUSED], ("admin", "b"): []},
        USERNAME="api",
        PASSWORD="a",
        INITIAL_ADMIN_PASSWORD="b",
    )
    assert opensearch.connect().auth == ("admin", "b")
    assert cluster.slept == []


def test_waits_for_the_cluster_to_be_up(monkeypatch):
    cluster = FakeCluster(monkeypatch, {None: [DOWN, DOWN]})
    assert opensearch.connect(60).auth is None
    assert len(cluster.slept) == 2


def test_gives_up_on_a_cluster_that_stays_down(monkeypatch):
    cluster = FakeCluster(monkeypatch, {None: [DOWN] * 9})
    with pytest.raises(OpenSearchConnectionError):
        opensearch.connect(4)
    assert sum(cluster.slept) == 4


def test_dashboards_password(monkeypatch):
    calls = []
    client = SimpleNamespace(
        transport=SimpleNamespace(perform_request=lambda *a, **k: calls.append((a, k)))
    )
    monkeypatch.setenv("OPENSEARCH_DASHBOARDS_PASSWORD", "secret")
    opensearch.set_dashboards_password(client)
    ((method, path), options) = calls[0]
    assert (method, path.rsplit("/", 1)[1]) == ("PUT", "dashboards_system")
    assert options["body"]["password"] == "secret"


@pytest.mark.parametrize("production", [True, False])
def test_saved_objects(tmp_path, monkeypatch, production):
    """One that can't be imported doesn't keep the others from it."""
    for kind in ("dashboards", "index-patterns"):
        (tmp_path / kind).mkdir()
        (tmp_path / kind / f"{kind}.ndjson").write_text("{}")
    monkeypatch.setattr(opensearch, "DEFINITIONS_DIR", tmp_path)
    monkeypatch.setattr(opensearch, "production", lambda: production)
    for name in ("DASHBOARDS_SCHEME", "DASHBOARD_HOSTNAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENSEARCH_DASHBOARDS_PORT", "5601")
    monkeypatch.setenv("OPENSEARCH_DASHBOARDS_PASSWORD", "secret")
    posted, reported = [], []

    def post(url, files, auth, **options):
        posted.append((url.split("/api/")[0], auth))
        if len(posted) == 1:
            raise requests.ConnectionError("refused")
        return SimpleNamespace(raise_for_status=lambda: None)

    monkeypatch.setattr(requests, "post", post)
    opensearch.import_saved_objects(reported.append)

    assert reported == [
        "WARNING: could not import index-patterns.ndjson: refused",
        "imported dashboards.ndjson into Dashboards",
    ]
    assert set(posted) == {
        (
            ("https://dashboards:5601", ("dashboards_system", "secret"))
            if production
            else ("http://dashboards:5601", None)
        )
    }
