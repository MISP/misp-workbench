"""Unit tests for ``app/services/tech_lab/reactor/runner.py``."""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
from app.models import reactor as reactor_models

# Import via the worker path first to fully resolve the runner ↔ context cycle
# before the direct runner import below.
from app.repositories import reactor as _reactor_repository  # noqa: F401
from app.services.tech_lab.reactor import runner
from app.services.tech_lab.reactor.sandbox import ScriptTimeout


@pytest.fixture(autouse=True)
def _clear_source_cache():
    """``_read_source`` is LRU-cached, so different patched sources for the
    same script URI would otherwise leak between tests in this module.
    """
    runner._read_source.cache_clear()
    yield
    runner._read_source.cache_clear()


# ──────────────────────────────────────────────────────────────────────────
# _format_log
# ──────────────────────────────────────────────────────────────────────────


class TestFormatLog:
    def test_empty_when_all_empty(self):
        assert runner._format_log("", "", None) == ""

    def test_stdout_only(self):
        assert runner._format_log("hi\n", "", None) == "=== stdout ===\nhi\n"

    def test_stderr_only(self):
        assert runner._format_log("", "warn\n", None) == "=== stderr ===\nwarn\n"

    def test_error_only(self):
        assert runner._format_log("", "", "boom") == "=== error ===\nboom"

    def test_all_sections_joined(self):
        out = runner._format_log("a\n", "b\n", "c")
        assert out == "=== stdout ===\na\n\n=== stderr ===\nb\n\n=== error ===\nc"

    def test_omits_empty_sections(self):
        # stdout + error, no stderr
        out = runner._format_log("a\n", "", "c")
        assert "stderr" not in out
        assert "stdout" in out and "error" in out


# ──────────────────────────────────────────────────────────────────────────
# Source / log helpers
# ──────────────────────────────────────────────────────────────────────────


class TestReadSource:
    def test_decodes_storage_bytes(self):
        with patch.object(
            runner.reactor_storage, "read_object", return_value=b"print('x')\n"
        ) as ro:
            assert runner._read_source("reactor/scripts/x.py") == "print('x')\n"
        ro.assert_called_once_with("reactor/scripts/x.py")

    def test_lru_caches_repeated_reads_for_same_uri(self):
        # Source URIs are immutable per script version, so the second hit
        # should serve from the cache without touching storage again.
        with patch.object(
            runner.reactor_storage, "read_object", return_value=b"print('hi')\n"
        ) as ro:
            assert runner._read_source("reactor/scripts/cached.py") == "print('hi')\n"
            assert runner._read_source("reactor/scripts/cached.py") == "print('hi')\n"
        ro.assert_called_once()

    def test_lru_keys_independently_per_uri(self):
        # Distinct URIs must not share cache entries.
        with patch.object(
            runner.reactor_storage,
            "read_object",
            side_effect=lambda key: f"# {key}\n".encode(),
        ) as ro:
            assert runner._read_source("reactor/scripts/a.py") == "# reactor/scripts/a.py\n"
            assert runner._read_source("reactor/scripts/b.py") == "# reactor/scripts/b.py\n"
        assert ro.call_count == 2


class TestWriteLog:
    def test_writes_canonical_key_and_returns_it(self):
        with patch.object(runner.reactor_storage, "write_object") as wo:
            uri = runner._write_log(123, "hello\n")
        assert uri == "reactor/runs/123.log"
        wo.assert_called_once_with("reactor/runs/123.log", b"hello\n")


class TestReadLog:
    def test_returns_empty_for_empty_uri(self):
        # Must short-circuit without consulting storage.
        with patch.object(runner.reactor_storage, "object_exists") as oe:
            assert runner.read_log("") == ""
            assert runner.read_log(None) == ""
        oe.assert_not_called()

    def test_returns_empty_when_object_missing(self):
        with patch.object(
            runner.reactor_storage, "object_exists", return_value=False
        ), patch.object(runner.reactor_storage, "read_object") as ro:
            assert runner.read_log("reactor/runs/9.log") == ""
        ro.assert_not_called()

    def test_returns_decoded_text_when_present(self):
        with patch.object(
            runner.reactor_storage, "object_exists", return_value=True
        ), patch.object(
            runner.reactor_storage, "read_object", return_value=b"line1\nline2\n"
        ):
            assert runner.read_log("reactor/runs/9.log") == "line1\nline2\n"

    def test_returns_empty_when_storage_raises_filenotfound(self):
        with patch.object(
            runner.reactor_storage, "object_exists", return_value=True
        ), patch.object(
            runner.reactor_storage, "read_object", side_effect=FileNotFoundError()
        ):
            assert runner.read_log("reactor/runs/9.log") == ""

    def test_replaces_invalid_utf8_bytes(self):
        with patch.object(
            runner.reactor_storage, "object_exists", return_value=True
        ), patch.object(
            runner.reactor_storage, "read_object", return_value=b"ok\xff"
        ):
            out = runner.read_log("reactor/runs/9.log")
        assert out.startswith("ok")
        # \xff is not valid UTF-8 — must not raise; replacement char appears.
        assert "�" in out


# ──────────────────────────────────────────────────────────────────────────
# run_script — full lifecycle
# ──────────────────────────────────────────────────────────────────────────


def _make_script(**overrides):
    """Build a stand-in ReactorScript with sensible defaults."""
    s = MagicMock(spec=reactor_models.ReactorScript)
    s.id = 1
    s.user_id = 99
    s.name = "demo"
    s.entrypoint = "handle"
    s.timeout_seconds = 5
    s.max_writes = 10
    s.source_uri = "reactor/scripts/demo.py"
    s.last_run_at = None
    s.last_run_status = None
    s.last_run_id = None
    s.updated_at = None
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _make_run(**overrides):
    r = MagicMock(spec=reactor_models.ReactorRun)
    r.id = 7
    r.script_id = 1
    r.status = "queued"
    r.started_at = None
    r.finished_at = None
    r.error = None
    r.log_uri = None
    r.writes_count = 0
    r.triggered_by = {}
    for k, v in overrides.items():
        setattr(r, k, v)
    return r


def _fake_db(*, run, script):
    """Build a MagicMock ``db`` whose ``scalars(select(model))`` returns the right row."""
    db = MagicMock()

    def scalars(statement):
        model = statement.column_descriptions[0]["entity"]
        result = MagicMock()
        if model is reactor_models.ReactorRun:
            result.first.return_value = run
        elif model is reactor_models.ReactorScript:
            result.first.return_value = script
        else:
            result.first.return_value = None
        return result

    db.scalars.side_effect = scalars
    return db


@contextmanager
def _patched_storage(source: str, captured_writes: dict | None = None):
    """Patch reactor_storage so reads return ``source`` and writes are captured."""
    captured = captured_writes if captured_writes is not None else {}

    def _write(key, body):
        captured[key] = body

    with patch.object(
        runner.reactor_storage, "read_object", return_value=source.encode()
    ), patch.object(
        runner.reactor_storage, "write_object", side_effect=_write
    ):
        yield captured


class TestRunScriptLifecycle:
    def test_returns_silently_when_run_not_found(self):
        db = _fake_db(run=None, script=None)
        with patch.object(runner.reactor_storage, "read_object") as ro:
            runner.run_script(db, 12345)
        ro.assert_not_called()
        db.commit.assert_not_called()

    def test_marks_failed_when_script_missing(self):
        run = _make_run()
        db = _fake_db(run=run, script=None)
        with patch.object(runner.reactor_storage, "read_object") as ro:
            runner.run_script(db, run.id)
        ro.assert_not_called()
        assert run.status == "failed"
        assert run.error == "script not found"
        assert run.finished_at is not None
        db.commit.assert_called_once()

    def test_happy_path_runs_handler_and_records_success(self):
        run = _make_run(triggered_by={"payload": {"hello": "world"}})
        script = _make_script()
        db = _fake_db(run=run, script=script)

        source = (
            "def handle(ctx, payload, trigger):\n"
            "    print('payload was', payload)\n"
        )
        with _patched_storage(source) as written:
            runner.run_script(db, run.id)

        assert run.status == "success"
        assert run.error is None
        assert run.started_at is not None
        assert run.finished_at is not None
        assert run.log_uri == f"reactor/runs/{run.id}.log"
        assert run.writes_count == 0  # handler made no writes via ctx

        # Log captured stdout from the handler.
        log_blob = written[run.log_uri].decode()
        assert "=== stdout ===" in log_blob
        assert "payload was {'hello': 'world'}" in log_blob

        # Script bookkeeping mirrors the run.
        assert script.last_run_at == run.finished_at
        assert script.last_run_status == "success"
        assert script.last_run_id == run.id
        assert script.updated_at == run.finished_at

    def test_three_arg_handler_receives_trigger_info(self):
        run = _make_run(
            triggered_by={
                "resource_type": "event",
                "action": "created",
                "payload": {"info": "phish"},
            }
        )
        script = _make_script()
        db = _fake_db(run=run, script=script)

        source = (
            "def handle(ctx, payload, trigger):\n"
            "    print('trigger', trigger)\n"
            "    print('payload', payload)\n"
        )
        with _patched_storage(source) as written:
            runner.run_script(db, run.id)

        assert run.status == "success"
        log_blob = written[run.log_uri].decode()
        assert "trigger {'resource_type': 'event', 'action': 'created'}" in log_blob
        assert "payload {'info': 'phish'}" in log_blob

    def test_storage_error_marks_failed_instead_of_escaping(self):
        # Regression: a missing source object used to bubble out of run_script
        # and crash the Celery task, leaving the row stuck in "running".
        run = _make_run()
        script = _make_script()
        db = _fake_db(run=run, script=script)

        with patch.object(
            runner.reactor_storage,
            "read_object",
            side_effect=RuntimeError("AccessDenied: No such key"),
        ), patch.object(runner.reactor_storage, "write_object"):
            runner.run_script(db, run.id)  # must not raise

        assert run.status == "failed"
        assert run.error is not None
        assert "AccessDenied" in run.error
        assert script.last_run_status == "failed"

    def test_handler_exception_marks_failed_with_type_and_message(self):
        run = _make_run()
        script = _make_script()
        db = _fake_db(run=run, script=script)

        source = (
            "def handle(ctx, payload, trigger):\n"
            "    raise ValueError('boom')\n"
        )
        with _patched_storage(source) as written:
            runner.run_script(db, run.id)

        assert run.status == "failed"
        assert run.error == "ValueError: boom"
        log_blob = written[run.log_uri].decode()
        assert "=== error ===" in log_blob
        assert "ValueError: boom" in log_blob
        assert script.last_run_status == "failed"

    def test_missing_entrypoint_marks_failed(self):
        run = _make_run()
        script = _make_script(entrypoint="handle")
        db = _fake_db(run=run, script=script)

        # Source defines no `handle` callable.
        source = "x = 1\n"
        with _patched_storage(source):
            runner.run_script(db, run.id)

        assert run.status == "failed"
        assert "handle" in (run.error or "")
        assert script.last_run_status == "failed"

    def test_timeout_marks_status_timed_out(self):
        run = _make_run()
        script = _make_script(timeout_seconds=1)
        db = _fake_db(run=run, script=script)

        @contextmanager
        def _instant_timeout(seconds):
            raise ScriptTimeout(f"script exceeded {seconds}s")
            yield  # noqa: unreachable, satisfies generator protocol

        source = (
            "def handle(ctx, payload, trigger):\n"
            "    pass\n"
        )
        with _patched_storage(source) as written, patch.object(
            runner, "time_limit", _instant_timeout
        ):
            runner.run_script(db, run.id)

        assert run.status == "timed_out"
        assert run.error == "script exceeded 1s"
        log_blob = written[run.log_uri].decode()
        assert "=== error ===" in log_blob
        assert "script exceeded 1s" in log_blob
        assert script.last_run_status == "timed_out"

    def test_profile_true_appends_profile_section_and_writes_flame_json(self):
        run = _make_run()
        script = _make_script()
        db = _fake_db(run=run, script=script)

        # Handler does a tiny amount of work so pyinstrument has at least one
        # sample to report; with no work the tree may be empty.
        source = (
            "def handle(ctx, payload, trigger):\n"
            "    for _ in range(10000):\n"
            "        sum(range(100))\n"
        )
        with _patched_storage(source) as written:
            runner.run_script(db, run.id, profile=True)

        assert run.status == "success"
        log_blob = written[run.log_uri].decode()
        assert "=== profile ===" in log_blob

        # The flame tree was persisted alongside the log.
        profile_key = f"reactor/runs/{run.id}.profile.json"
        assert profile_key in written
        import json as _json

        tree = _json.loads(written[profile_key].decode())
        assert "name" in tree and "value" in tree and "children" in tree
        assert isinstance(tree["children"], list)

    def test_profile_false_does_not_append_profile_section(self):
        run = _make_run()
        script = _make_script()
        db = _fake_db(run=run, script=script)

        source = (
            "def handle(ctx, payload, trigger):\n"
            "    pass\n"
        )
        with _patched_storage(source) as written:
            runner.run_script(db, run.id)  # default profile=False

        log_blob = written[run.log_uri].decode()
        assert "=== profile ===" not in log_blob
        # And no flame tree was persisted.
        assert not any(k.endswith(".profile.json") for k in written)

    def test_read_profile_returns_none_when_missing(self):
        with patch.object(
            runner.reactor_storage, "object_exists", return_value=False
        ):
            assert runner.read_profile(999) is None

    def test_read_profile_decodes_json_when_present(self):
        with patch.object(
            runner.reactor_storage, "object_exists", return_value=True
        ), patch.object(
            runner.reactor_storage,
            "read_object",
            return_value=b'{"name": "root", "value": 1.0, "children": []}',
        ):
            assert runner.read_profile(7) == {
                "name": "root",
                "value": 1.0,
                "children": [],
            }

    def test_writes_count_propagates_from_context(self):
        run = _make_run()
        script = _make_script()
        db = _fake_db(run=run, script=script)

        # Patch ReactorContext so handler.write quota tracking is observable
        # without going through the real repositories.
        fake_ctx = MagicMock()
        fake_ctx._writes_count = 4

        source = (
            "def handle(ctx, payload, trigger):\n"
            "    pass\n"
        )
        with _patched_storage(source), patch.object(
            runner, "ReactorContext", return_value=fake_ctx
        ):
            runner.run_script(db, run.id)

        assert run.writes_count == 4

    def test_run_marked_running_before_user_code_executes(self):
        run = _make_run()
        script = _make_script()
        db = _fake_db(run=run, script=script)

        # Snapshot run.status when the handler enters its time-limit context —
        # that's the moment immediately before the user code actually runs.
        observed_status = []

        @contextmanager
        def _spy_time_limit(seconds):
            observed_status.append(run.status)
            yield

        source = (
            "def handle(ctx, payload, trigger):\n"
            "    pass\n"
        )
        with _patched_storage(source), patch.object(
            runner, "time_limit", _spy_time_limit
        ):
            runner.run_script(db, run.id)

        assert observed_status == ["running"]
        assert run.status == "success"  # transitions to terminal at the end
