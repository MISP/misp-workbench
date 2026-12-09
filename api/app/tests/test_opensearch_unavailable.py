"""OpenSearch being unreachable must come back as a recognisable 503, not a
500. No database or OpenSearch needed: the client is patched to fail."""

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
