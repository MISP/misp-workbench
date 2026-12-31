"""Whether an upgraded instance is really up."""

import json
import os
import time
import urllib.error
import urllib.request
from typing import Optional

# What consumes each queue: a compose service, and the systemd unit
# deploy/systemd/misp-workbench-<service>.service.
QUEUE_SERVICES = {
    "celery": "worker",
    "maintenance": "worker",
    "bulk": "bulk-worker",
    "ingest": "ingest-worker",
    "sinks": "sinks-worker",
    "reactor_sandbox": "reactor-worker",
    "lab_kernel": "lab-worker",
}


def queues_without_consumer(wait: int) -> list[str]:
    """Workers take a while to start, so ask for up to ``wait`` seconds."""
    from app.worker.tasks import celery_app

    deadline = time.monotonic() + wait
    while True:
        workers = celery_app.control.inspect(timeout=3).active_queues() or {}
        consumed = {queue["name"] for queues in workers.values() for queue in queues}
        missing = [queue for queue in QUEUE_SERVICES if queue not in consumed]
        if not missing or time.monotonic() >= deadline:
            return missing
        time.sleep(3)


def _api_urls() -> list[str]:
    if os.environ.get("API_HEALTH_URL"):
        return [os.environ["API_HEALTH_URL"]]
    host = os.environ.get("API_LISTEN_HOST") or "127.0.0.1"
    host = "127.0.0.1" if host == "0.0.0.0" else host  # nosec: not a bind
    ports = (
        [os.environ.get("API_LISTEN_PORT")]
        if os.environ.get("API_LISTEN_PORT")
        else ["80", "8080"]
    )
    return [f"http://{host}:{port}/health" for port in ports]


def api_problem(wait: int, urls: Optional[list[str]] = None) -> Optional[str]:
    """What is wrong with the API, or None once it answers."""
    urls = urls or _api_urls()
    deadline = time.monotonic() + wait
    while True:
        for url in urls:
            try:
                with urllib.request.urlopen(url, timeout=5) as response:
                    if json.load(response).get("status") == "ok":
                        return None
                    problem = f"{url} did not answer that it is ok"
            except (OSError, ValueError) as error:
                problem = f"{url}: {error}"
        if time.monotonic() >= deadline:
            return problem
        time.sleep(3)
