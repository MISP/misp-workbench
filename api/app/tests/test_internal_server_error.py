"""Unhandled errors must come back as a JSON 500 that browsers can read and
that gives nothing away. No database or OpenSearch needed."""

import logging

import pytest
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from app.main import app
from app.middleware import INTERNAL_SERVER_ERROR

PREFIX = "/__test__/errors"


@pytest.fixture
def client():
    routes = list(app.router.routes)

    @app.get(f"{PREFIX}/unhandled")
    def _unhandled():
        raise RuntimeError("password=hunter2")

    @app.get(PREFIX + "/token/{token}")
    def _token(token: str):
        raise RuntimeError("boom")

    @app.get(f"{PREFIX}/http")
    def _http():
        raise HTTPException(status_code=500, detail="Remote not reachable")

    @app.get(f"{PREFIX}/stream")
    def _stream():
        def body():
            yield b"partial"
            raise RuntimeError("mid-stream")

        return StreamingResponse(body())

    try:
        yield TestClient(app)
    finally:
        app.router.routes[:] = routes


def test_unhandled_error_is_json(client, caplog):
    with caplog.at_level(logging.ERROR, logger="app.middleware"):
        response = client.get(f"{PREFIX}/unhandled")

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/json"
    assert response.json() == {
        "detail": "Internal server error",
        "code": INTERNAL_SERVER_ERROR,
    }
    # The cause is for the log only.
    assert "hunter2" not in response.text
    assert "hunter2" in caplog.text
    assert f"GET {PREFIX}/unhandled" in caplog.text


def test_token_in_the_path_is_not_logged(client, caplog):
    with caplog.at_level(logging.ERROR, logger="app.middleware"):
        response = client.get(f"{PREFIX}/token/s3cr3t")

    assert response.status_code == 500
    logged = [r for r in caplog.records if r.name == "app.middleware"]
    assert [r.getMessage() for r in logged] == [
        f"Unhandled error on GET {PREFIX}/token/{{token}}"
    ]
    assert "s3cr3t" not in logged[0].exc_text


def test_unhandled_error_has_cors_headers(client):
    origin = "http://localhost:3000"
    response = client.get(f"{PREFIX}/unhandled", headers={"Origin": origin})

    assert response.status_code == 500
    assert response.headers["access-control-allow-origin"] == origin


def test_http_exception_keeps_its_detail(client):
    response = client.get(f"{PREFIX}/http")

    assert response.status_code == 500
    assert response.json() == {"detail": "Remote not reachable"}


def test_error_after_the_response_started_is_not_swallowed(client):
    with pytest.raises(RuntimeError, match="mid-stream"):
        client.get(f"{PREFIX}/stream")
