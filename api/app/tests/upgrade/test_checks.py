import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest
from app.upgrade import checks
from app.worker.tasks import celery_app


@pytest.fixture
def slept(monkeypatch):
    """A clock that only moves when something sleeps."""
    slept = []
    monkeypatch.setattr(
        checks,
        "time",
        SimpleNamespace(monotonic=lambda: sum(slept), sleep=slept.append),
    )
    return slept


@pytest.fixture
def api():
    """An API that gives ``api.answers`` in turn, then the last one forever."""
    answers = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = answers.pop(0) if len(answers) > 1 else answers[0]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield SimpleNamespace(
        answers=answers, url=f"http://127.0.0.1:{server.server_port}/health"
    )
    server.shutdown()
    server.server_close()


OK = (200, b'{"status": "ok"}')


def test_api_that_comes_up(api, slept):
    api.answers += [(503, b""), (200, b"<html>"), OK]
    assert checks.api_problem(60, [api.url]) is None
    assert len(slept) == 2


@pytest.mark.parametrize(
    "answer, problem",
    [
        ((500, b""), "500"),
        ((200, b"<html>"), "Expecting value"),
        ((200, b'{"status": "starting"}'), "did not answer that it is ok"),
    ],
)
def test_api_that_stays_down(api, slept, answer, problem):
    api.answers.append(answer)
    assert problem in checks.api_problem(6, [api.url])
    assert sum(slept) == 6


def test_api_on_any_of_the_default_ports(api, slept, monkeypatch):
    api.answers.append(OK)
    monkeypatch.setattr(checks, "_api_urls", lambda: ["http://127.0.0.1:1/", api.url])
    assert checks.api_problem(0) is None


@pytest.mark.parametrize(
    "env, urls",
    [
        ({}, ["http://127.0.0.1:80/health", "http://127.0.0.1:8080/health"]),
        (
            {"API_LISTEN_HOST": "0.0.0.0", "API_LISTEN_PORT": "81"},
            ["http://127.0.0.1:81/health"],
        ),
        (
            {"API_LISTEN_HOST": "10.0.0.1", "API_LISTEN_PORT": "81"},
            ["http://10.0.0.1:81/health"],
        ),
        ({"API_HEALTH_URL": "https://x/h", "API_LISTEN_PORT": "81"}, ["https://x/h"]),
    ],
)
def test_where_the_api_is(monkeypatch, env, urls):
    for name in ("API_HEALTH_URL", "API_LISTEN_HOST", "API_LISTEN_PORT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert checks._api_urls() == urls


def _workers(monkeypatch, *answers):
    answers = list(answers)
    monkeypatch.setattr(
        celery_app.control,
        "inspect",
        lambda timeout: SimpleNamespace(
            active_queues=lambda: answers.pop(0) if len(answers) > 1 else answers[0]
        ),
    )


def _consuming(*queues):
    return {f"worker@{queue}": [{"name": queue}] for queue in queues}


def test_waits_for_the_workers(monkeypatch, slept):
    # No worker answers at first, which celery reports as None.
    _workers(monkeypatch, None, _consuming("bulk"), _consuming(*checks.QUEUE_SERVICES))
    assert checks.queues_without_consumer(60) == []
    assert len(slept) == 2


def test_queues_nothing_consumes(monkeypatch, slept):
    _workers(monkeypatch, _consuming(*(set(checks.QUEUE_SERVICES) - {"sinks"})))
    assert checks.queues_without_consumer(6) == ["sinks"]
    assert sum(slept) == 6
