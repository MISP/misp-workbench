"""OpenSearch being unreachable must come back as a recognisable 503, not a
500. No database or OpenSearch needed: the client is patched to fail."""

import logging
from unittest.mock import patch

from fastapi.testclient import TestClient
from opensearchpy.exceptions import ConnectionError, ConnectionTimeout

from app.main import OPENSEARCH_UNAVAILABLE, app


def _refused():
    return ConnectionError("N/A", "Connection refused", None)


def test_health_opensearch_ok():
    with patch("app.routers.diagnostics.OpenSearchClient") as client:
        client.cluster.health.return_value = {"status": "green"}
        response = TestClient(app).get("/health/opensearch")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_opensearch_down():
    with patch("app.routers.diagnostics.OpenSearchClient") as client:
        client.cluster.health.side_effect = _refused()
        response = TestClient(app).get("/health/opensearch")
    assert response.status_code == 503
    assert response.json() == {"status": "error"}


def test_unhandled_connection_error_becomes_503():
    @app.get("/__test__/opensearch-down")
    def _boom():
        raise _refused()

    @app.get("/__test__/opensearch-timeout")
    def _timeout():
        raise ConnectionTimeout("TIMEOUT", "Read timed out", None)

    paths = ("/__test__/opensearch-down", "/__test__/opensearch-timeout")
    try:
        client = TestClient(app, raise_server_exceptions=False)
        for path in paths:
            response = client.get(path)
            assert response.status_code == 503
            body = response.json()
            assert body["code"] == OPENSEARCH_UNAVAILABLE
            assert "OpenSearch" in body["detail"]
    finally:
        app.router.routes[:] = [
            r for r in app.router.routes if getattr(r, "path", None) not in paths
        ]


def test_token_in_the_path_is_not_logged(caplog):
    path = "/__test__/opensearch-down/{token}"

    @app.get(path)
    def _boom(token: str):
        raise _refused()

    try:
        with caplog.at_level(logging.ERROR, logger="app.main"):
            response = TestClient(app).get("/__test__/opensearch-down/s3cr3t")
    finally:
        app.router.routes[:] = [
            r for r in app.router.routes if getattr(r, "path", None) != path
        ]

    assert response.status_code == 503
    logged = [r.getMessage() for r in caplog.records if r.name == "app.main"]
    assert len(logged) == 1
    assert f"GET {path}" in logged[0]
    assert "s3cr3t" not in logged[0]
