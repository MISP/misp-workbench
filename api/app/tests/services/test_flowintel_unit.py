"""Unit tests for the Flowintel sink (no database, no network)."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from app.repositories import flowintel as flowintel_repository
from app.schemas import sink as sink_schemas
from app.services.sinks import flowintel as fi

EVENT = {
    "uuid": "0b2a4c6e-1111-4222-8333-444455556666",
    "info": "Phishing wave",
    "date": "2026-12-01",
    "org": "CIRCL",
    "threat_level_id": 1,
    "tags": [
        "tlp:amber",
        'misp-galaxy:threat-actor="APT28"',
        "misp-galaxy:broken",
        "tlp:amber",
    ],
}


def response(status, body):
    import json

    return SimpleNamespace(
        status_code=status,
        content=json.dumps(body).encode(),
        json=lambda: body,
    )


def client():
    return fi.FlowintelClient({"url": "https://flowintel.test/", "api_key": "k"})


class TestCase:
    def test_title_is_unique_per_event_and_bounded(self):
        assert fi.case_title(EVENT) == f"Phishing wave [{EVENT['uuid']}]"
        long = fi.case_title({**EVENT, "info": "x" * 400})
        assert len(long) == fi.TITLE_LENGTH and long.endswith(f"[{EVENT['uuid']}]")

    @pytest.mark.parametrize(
        "comment",
        [
            "verdict:benign",
            "seen before. Verdict = False-Positive",
            "verdict:verdict:fpfp",
            "VERDICT: tp and verdict:malicious",
        ],
    )
    def test_source_verdicts_never_reach_the_case(self, comment):
        sent = fi.attribute({"type": "ip-dst", "value": "x", "comment": comment})
        assert not fi.VERDICT.search(sent["comment"])

    def test_description_links_back(self):
        text = fi.case_description(EVENT, "https://wb.test/")
        assert f"https://wb.test/events/{EVENT['uuid']}" in text
        assert "CIRCL" in text
        assert "events/" not in fi.case_description(EVENT, None)

    def test_labels_split_tags_and_clusters(self):
        assert fi.labels(EVENT) == (["tlp:amber"], ["APT28"])

    def test_attribute(self):
        assert fi.attribute(
            {
                "type": "ip-dst",
                "value": "198.51.100.1",
                "to_ids": True,
                "comment": None,
                "first_seen": "2026-12-01T10:30:00+00:00",
                "last_seen": "not a date",
            },
            "ip",
        ) == {
            "value": "198.51.100.1",
            "type": "ip-dst",
            "comment": "",
            "ids_flag": True,
            "object_relation": "ip",
            "first_seen": "2026-12-01 10:30",
        }


class TestClient:
    def test_error_never_echoes_the_body(self):
        with patch(
            "app.services.sinks.vendors.request",
            return_value=response(400, {"message": "secret page content"}),
        ):
            with pytest.raises(fi.FlowintelError) as error:
                client().call("POST", "/case/create", json={})
        assert "secret" not in str(error.value)
        assert error.value.detail == "secret page content"
        assert error.value.status == 400

    def test_not_json_is_refused(self):
        bad = SimpleNamespace(status_code=200, content=b"<html>", json=None)

        def not_json():
            raise ValueError

        bad.json = not_json
        with patch("app.services.sinks.vendors.request", return_value=bad):
            with pytest.raises(fi.FlowintelError, match="other than JSON"):
                client().call("GET", "/case/list_status")

    def test_unknown_tags_and_clusters_are_dropped(self):
        sent = []
        answers = [
            response(400, {"message": "Tag 'tlp:clear' doesn't exist"}),
            response(400, {"message": "Cluster 'Nobody' doesn't exist"}),
            response(201, {"message": "Case created, id: 7", "case_id": 7}),
        ]

        def request(method, url, what, verify, ok, json=None, **kwargs):
            sent.append(json)
            return answers.pop(0)

        with patch("app.services.sinks.vendors.request", side_effect=request):
            case_id = client().create_case(
                {
                    "title": "t",
                    "tags": ["tlp:clear", "tlp:amber"],
                    "clusters": ["Nobody", "APT28"],
                }
            )
        assert case_id == 7
        assert sent[-1]["tags"] == ["tlp:amber"]
        assert sent[-1]["clusters"] == ["APT28"]

    def test_other_refusals_are_raised(self):
        with patch(
            "app.services.sinks.vendors.request",
            return_value=response(400, {"message": "Title already exist"}),
        ):
            with pytest.raises(fi.FlowintelError):
                client().create_case({"title": "t", "tags": ["tlp:amber"]})


class TestVerdicts:
    def link(self, outcome=None):
        return SimpleNamespace(
            sent={
                "attributes": {
                    "ip-dst|198.51.100.1": True,
                    "ip-dst|198.51.100.2": True,
                    "domain|ok.example": False,
                    "domain|bad.example": True,
                }
            },
            outcome=outcome,
        )

    def attributes(self):
        return [
            # The IDS flag cleared: benign.
            {"type": "ip-dst", "value": "198.51.100.1", "ids_flag": False},
            # Still flagged, no verdict.
            {"type": "ip-dst", "value": "198.51.100.2", "ids_flag": True},
            {
                "type": "domain",
                "value": "ok.example",
                "ids_flag": False,
                "comment": "checked: Verdict: Benign",
            },
            {
                "type": "domain",
                "value": "bad.example",
                "ids_flag": True,
                "comment": "verdict:malicious",
            },
            # Not the sink's.
            {"type": "domain", "value": "other.example", "comment": "verdict:fp"},
        ]

    def test_verdicts(self):
        assert flowintel_repository.verdicts(
            self.link(), self.attributes(), confirm_flagged=False
        ) == {
            "ip-dst|198.51.100.1": "false-positive",
            "domain|ok.example": "false-positive",
            "domain|bad.example": "positive",
        }

    def test_confirm_flagged(self):
        found = flowintel_repository.verdicts(
            self.link(), self.attributes(), confirm_flagged=True
        )
        assert found["ip-dst|198.51.100.2"] == "positive"

    def test_reported_once(self):
        found = flowintel_repository.verdicts(
            self.link({"domain|bad.example": "positive"}),
            self.attributes(),
            confirm_flagged=False,
        )
        assert "domain|bad.example" not in found
        assert "ip-dst|198.51.100.1" in found

    def test_false_positive_wins_within_a_case(self):
        attributes = [
            {"type": "ip-dst", "value": "198.51.100.1", "comment": "verdict:tp"},
            {"type": "ip-dst", "value": "198.51.100.1", "comment": "verdict:fp"},
            {"type": "ip-dst", "value": "198.51.100.1", "comment": "verdict:tp"},
        ]
        assert flowintel_repository.verdicts(self.link(), attributes, False) == {
            "ip-dst|198.51.100.1": "false-positive"
        }


class TestConfig:
    def test_defaults_and_tasks(self):
        config = sink_schemas.FlowintelConfig(
            url="https://flowintel.test",
            api_key="k",
            tasks=[" Triage ", "", "Block", "Triage"],
        )
        assert config.tasks == ["Triage", "Block"]
        assert config.feedback is True and config.confirm_flagged is False

    def test_urls_are_checked(self):
        with pytest.raises(ValidationError):
            sink_schemas.FlowintelConfig(url="ftp://x", api_key="k")
        with pytest.raises(ValidationError):
            sink_schemas.FlowintelConfig(
                url="https://f.test", api_key="k", workbench_url="javascript:x"
            )

    def test_api_key_is_secret(self):
        assert sink_schemas.SECRET_FIELDS["flowintel"] == ("api_key",)
