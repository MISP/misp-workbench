"""Bring an OpenSearch cluster in line with the definitions in ``opensearch/``.

The one implementation for every install: the ``setup-opensearch`` compose
service and ``scripts/upgrade.sh`` both run it. It writes only what differs, so
running it again changes nothing.
"""

import json
import os
import time
from fnmatch import fnmatch
from pathlib import Path
from typing import Callable, Optional

from opensearchpy import OpenSearch
from opensearchpy.exceptions import (
    AuthenticationException,
    AuthorizationException,
    NotFoundError,
    RequestError,
    TransportError,
)

# The repository's opensearch/ directory, mounted at /opensearch in containers.
DEFINITIONS_DIR = Path(
    os.environ.get("OPENSEARCH_DEFINITIONS_DIR")
    or Path(__file__).resolve().parents[3] / "opensearch"
)

# The API writes these from its settings and servos, each time it starts and
# whenever those change. The files are what a new cluster starts with: putting
# them back would switch every servo off until the API restarts.
API_MANAGED_PIPELINES = ("misp-attributes_servos", "misp-attributes_normalise")

# Template settings that can change on an index that exists.
DYNAMIC_SETTINGS = ("index.default_pipeline", "index.final_pipeline")


def production() -> bool:
    return os.environ.get("ENVIRONMENT", "prod") == "prod"


def _credentials() -> list[tuple[str, str]]:
    """The API's own user first. It may not exist yet on a new cluster, and the
    initial admin password may have been changed since on an old one."""
    env = os.environ.get
    admin_password = env("OPENSEARCH_INITIAL_ADMIN_PASSWORD") or ""
    found = []
    if env("OPENSEARCH_USERNAME"):
        found.append(
            (env("OPENSEARCH_USERNAME"), env("OPENSEARCH_PASSWORD") or admin_password)
        )
    if admin_password and ("admin", admin_password) not in found:
        found.append(("admin", admin_password))
    return found


def connect(wait: int = 0) -> OpenSearch:
    """A client that got an answer, waiting up to ``wait`` seconds for one."""
    deadline = time.monotonic() + wait
    while True:
        for auth in _credentials() or [None]:
            client = OpenSearch(
                hosts=[
                    {
                        "host": os.environ.get("OPENSEARCH_HOSTNAME", "opensearch"),
                        "port": int(os.environ.get("OPENSEARCH_PORT") or 9200),
                    }
                ],
                http_auth=auth,
                use_ssl=production(),
                verify_certs=False,
                ssl_show_warn=False,
                timeout=60,
            )
            try:
                client.info()
                return client
            except TransportError as e:
                error = e
                # Only a refused login is worth trying the next one for.
                if not isinstance(e, (AuthenticationException, AuthorizationException)):
                    break
        if time.monotonic() >= deadline:
            raise error
        time.sleep(2)


def _definitions(kind: str) -> dict[str, dict]:
    files = sorted((DEFINITIONS_DIR / kind).glob("*.json"))
    if not files:
        raise FileNotFoundError(f"No definitions in {DEFINITIONS_DIR / kind}")
    return {f.stem: json.loads(f.read_text()) for f in files}


def _flat(value: dict, prefix: str = "") -> dict[str, str]:
    """``{"index": {"a": 1}}`` and ``{"index.a": "1"}`` both as the latter."""
    found = {}
    for key, item in value.items():
        if isinstance(item, dict):
            found.update(_flat(item, f"{prefix}{key}."))
        else:
            found[prefix + key] = str(item)
    return found


def _same(wanted, live) -> bool:
    """Whether ``live`` has all of ``wanted``, however OpenSearch spells it."""
    if isinstance(wanted, dict):
        return isinstance(live, dict) and all(
            k in live and _same(v, live[k]) for k, v in wanted.items()
        )
    if isinstance(wanted, list):
        return wanted == live
    return str(wanted).lower() == str(live).lower()


def _type(field: dict) -> str:
    return field.get("type", "object")


def compare_fields(wanted: dict, live: dict, path: tuple = ()):
    """Yield ``(kind, path, definition, detail)`` for the fields of ``wanted``
    that ``live`` doesn't have like that: ``add``, ``change`` (which OpenSearch
    may refuse) or ``conflict`` (another type, which needs a reindex)."""
    for name, field in wanted.items():
        here = (*path, name)
        if name not in live:
            yield "add", here, field, _type(field)
            continue
        have = live[name]
        if _type(field) != _type(have):
            yield "conflict", here, field, f"{_type(have)}, should be {_type(field)}"
            continue
        yield from compare_fields(
            field.get("properties", {}), have.get("properties", {}), here
        )
        settings = {k: v for k, v in field.items() if k not in ("type", "properties")}
        if not _same(settings, have):
            definition = {k: v for k, v in field.items() if k != "properties"}
            yield "change", here, definition, "settings"


def _mapping_for(path: tuple, definition: dict, live: dict) -> dict:
    """A mapping of only the field at ``path``. OpenSearch wants the type of
    the nested fields on the way there repeated."""
    name, *rest = path
    if not rest:
        return {"properties": {name: definition}}
    parent = live[name]
    inner = _mapping_for(tuple(rest), definition, parent.get("properties", {}))
    if "type" in parent:
        inner["type"] = parent["type"]
    return {"properties": {name: inner}}


class Setup:
    """One pass over the definitions. With ``dry_run`` it only looks."""

    def __init__(
        self,
        client: OpenSearch,
        dry_run: bool = False,
        report: Callable[[str], None] = lambda _: None,
    ):
        self.client = client
        self.dry_run = dry_run
        self.report = report
        # What was (or, with dry_run, would be) written.
        self.changes: list[str] = []
        # What only a reindex can bring in line. Left alone.
        self.conflicts: list[str] = []

    def run(self) -> "Setup":
        for name, body in _definitions("pipelines").items():
            self._pipeline(name, body)
        templates = _definitions("index-templates")
        for name, body in templates.items():
            self._template(name, body)
        for name, body in _definitions("mappings").items():
            self._index(name, body, templates.values())
        return self

    def _change(self, what: str, write: Callable[[], object]) -> None:
        if not self.dry_run:
            write()
        self.changes.append(what)
        self.report(what)

    def _conflict(self, what: str) -> None:
        self.conflicts.append(what)
        self.report(f"NEEDS A REINDEX, left as it is: {what}")

    def _pipeline(self, name: str, body: dict) -> None:
        try:
            live = self.client.ingest.get_pipeline(id=name).get(name)
        except NotFoundError:
            live = None
        if live is None:
            what = f"create pipeline {name}"
        elif name in API_MANAGED_PIPELINES or live == body:
            return
        else:
            what = f"update pipeline {name}"
        self._change(what, lambda: self.client.ingest.put_pipeline(id=name, body=body))

    def _template(self, name: str, body: dict) -> None:
        try:
            found = self.client.indices.get_index_template(name=name)
            live = found["index_templates"][0]["index_template"]
        except NotFoundError:
            live = None
        if live is not None:
            settings = live.get("template", {}).get("settings", {})
            if (
                live.get("index_patterns") == body["index_patterns"]
                and live.get("priority") == body.get("priority")
                and _flat(settings) == _flat(body["template"].get("settings", {}))
            ):
                return
        self._change(
            f"{'create' if live is None else 'update'} index template {name}",
            lambda: self.client.indices.put_index_template(name=name, body=body),
        )

    def _index(self, name: str, body: dict, templates) -> None:
        indices = self.client.indices
        if not indices.exists(index=name):
            self._change(
                f"create index {name}", lambda: indices.create(index=name, body=body)
            )
            return
        self._index_settings(name, templates)

        live = next(iter(indices.get_mapping(index=name).values()))["mappings"]
        wanted = body["mappings"]
        dynamic = {k: v for k, v in wanted.items() if k != "properties"}
        if dynamic and not _same(dynamic, live):
            self._change(
                f"{name}: set {', '.join(dynamic)} of the mapping",
                lambda: indices.put_mapping(index=name, body=dynamic),
            )
        # One field at a time: OpenSearch refuses a whole mapping, new fields
        # included, for a single field it can't change.
        fields = live.get("properties", {})
        for kind, path, definition, detail in compare_fields(
            wanted["properties"], fields
        ):
            what = f"{name}: {kind} field {'.'.join(path)} ({detail})"
            if kind == "conflict":
                self._conflict(f"{name}: field {'.'.join(path)} is {detail}")
                continue
            mapping = _mapping_for(path, definition, fields)
            try:
                self._change(
                    what, lambda: indices.put_mapping(index=name, body=mapping)
                )
            except RequestError as error:
                self._conflict(f"{what}: {error.info['error']['reason']}")

    def _index_settings(self, name: str, templates) -> None:
        """A template is for indices created after it, so an older index can lack
        the pipelines its documents should go through."""
        live = _flat(next(iter(self.client.indices.get_settings(index=name).values())))
        for template in templates:
            if not any(fnmatch(name, p) for p in template["index_patterns"]):
                continue
            wanted = _flat(template["template"].get("settings", {}))
            changed = {
                key: wanted[key]
                for key in DYNAMIC_SETTINGS
                if key in wanted and live.get(f"settings.{key}") != wanted[key]
            }
            if changed:
                self._change(
                    f"{name}: set {', '.join(changed)}",
                    lambda: self.client.indices.put_settings(index=name, body=changed),
                )


def set_dashboards_password(client: OpenSearch) -> None:
    """Create or reset the user OpenSearch Dashboards logs in as."""
    client.transport.perform_request(
        "PUT",
        "/_plugins/_security/api/internalusers/dashboards_system",
        body={
            "password": os.environ["OPENSEARCH_DASHBOARDS_PASSWORD"],
            "backend_roles": ["dashboards_system"],
            "description": "OpenSearch Dashboards service user",
        },
    )


def import_saved_objects(report: Callable[[str], None]) -> None:
    """Import the index patterns, visualizations and dashboards, replacing those
    there. Dashboards is optional, so a failure is only reported."""
    import requests

    env = os.environ.get
    scheme = env("DASHBOARDS_SCHEME") or ("https" if production() else "http")
    host = env("DASHBOARD_HOSTNAME") or "dashboards"
    url = f"{scheme}://{host}:{env('OPENSEARCH_DASHBOARDS_PORT') or 5601}"
    password: Optional[str] = env("OPENSEARCH_DASHBOARDS_PASSWORD")
    auth = ("dashboards_system", password) if production() and password else None

    for kind in ("index-patterns", "visualizations", "dashboards"):
        for file in sorted((DEFINITIONS_DIR / kind).glob("*.ndjson")):
            try:
                with file.open("rb") as content:
                    response = requests.post(
                        f"{url}/api/saved_objects/_import?overwrite=true",
                        headers={"osd-xsrf": "true"},
                        files={"file": (file.name, content)},
                        auth=auth,
                        verify=False,  # nosec: as every connection to the cluster
                        timeout=30,
                    )
                response.raise_for_status()
                report(f"imported {file.name} into Dashboards")
            except requests.RequestException as error:
                report(f"WARNING: could not import {file.name}: {error}")
