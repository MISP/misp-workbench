"""The OpenSearch setup against a real cluster, on indices of its own."""

import json

import pytest
from app.tests.api_tester import require_test_environment
from app.upgrade import opensearch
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
