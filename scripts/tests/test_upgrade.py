"""scripts/upgrade.sh on real git repositories, with the programs it calls
replaced by ones that write down how they were called."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "upgrade.sh"
UNITS = SCRIPT.parents[1] / "deploy" / "systemd"

STUB = """#!/bin/bash
echo "$(basename "$0") $*" >>"$CALLS"
case "$(basename "$0") $*" in
{cases}
esac
"""
PLAN_PENDING = '*"app.upgrade plan --brief"*) echo "pending: $PENDING" ;;'

STUBS = {
    "poetry": "*--version*) echo 'Poetry (version 2.4.1)' ;;\n"
    "*platform*) echo 3.11.9 ;;\n"
    "*'env info'*) exit 1 ;;\n"
    + PLAN_PENDING
    + '\n*"$FAIL_ON"*) [ -z "$FAIL_ON" ] || exit 1 ;;',
    "node": '*) echo "${NODE_VERSION:-v22.12.0}" ;;',
    "npm": "",
    "pg_dump": "*) echo dump ;;",
    "sudo": '*) [ "$1" != -n ] || shift; "$@" ;;',
    "systemctl": "*list-unit-files*) for u in $UNITS; do echo $u enabled; done ;;\n"
    "*' cat '*) for u in $UNITS; do cat \"$UNITS_DIR/$u\"; done ;;",
}


def git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class Install:
    def __init__(self, tmp_path):
        self.origin = tmp_path / "origin"
        self.repo = tmp_path / "install"
        self.calls_file = tmp_path / "calls"
        self.backups = tmp_path / "backups"
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        for name, cases in STUBS.items():
            stub = self.bin / name
            stub.write_text(STUB.format(cases=cases))
            stub.chmod(0o755)
        self.units = sorted(unit.name for unit in UNITS.glob("*.service"))
        self.env = {}

        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        self.release(
            {
                ".env.dist": "POSTGRES_HOSTNAME=localhost\nPOSTGRES_PORT=1\n",
                "api/pyproject.toml": 'python = "^3.11"\n',
                "api/Dockerfile": "ENV POETRY_VERSION=2.4.1\n",
                "frontend/.env.dist": "VITE_API_URL=x\n",
                "frontend/package-lock.json": '{"packages": {"node_modules/vite": '
                '{"engines": {"node": "^20.19.0 || >=22.12.0"}}}}',
                "conf.toml": "a = 1\n",
                "scripts/upgrade.sh": SCRIPT.read_text(),
                **{
                    f"deploy/systemd/{unit.name}": unit.read_text()
                    for unit in UNITS.glob("*.service")
                },
            }
        )
        git(tmp_path, "clone", "-q", str(self.origin), str(self.repo))
        (self.repo / "frontend/.env").write_text("VITE_API_URL=x\n")
        self.write_env("PASSWORD_LIKE=';p$(touch pwned)&5%'\n")

    def write_env(self, extra=""):
        # Something that listens on neither port is caught by the preflight, so
        # the tests that go on give it one that does.
        (self.repo / ".env").write_text(
            f"POSTGRES_HOSTNAME=127.0.0.1\nPOSTGRES_PORT={self.port()}\n"
            f"OPENSEARCH_HOSTNAME=127.0.0.1\nOPENSEARCH_PORT={self.port()}\n{extra}"
        )

    def port(self):
        import socket

        if not hasattr(self, "server"):
            self.server = socket.create_server(("127.0.0.1", 0), backlog=50)
        return self.server.getsockname()[1]

    def release(self, files):
        for name, content in files.items():
            file = self.origin / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content)
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "-m", "release")

    def run(self, *args, mode="--systemd"):
        self.calls_file.write_text("")
        return subprocess.run(
            ["bash", str(self.repo / "scripts/upgrade.sh"), mode, *args]
            + ["--backup-dir", str(self.backups)],
            env={
                **os.environ,
                "PATH": f"{self.bin}:{os.environ['PATH']}",
                "CALLS": str(self.calls_file),
                "UNITS": " ".join(self.units),
                "UNITS_DIR": str(UNITS),
                "PENDING": "",
                "FAIL_ON": "",
                **self.env,
            },
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def calls(self, *wanted):
        """The calls that contain one of ``wanted``, in order, as that."""
        return [
            word
            for line in self.calls_file.read_text().splitlines()
            for word in wanted
            if word in line
        ]

    def head(self):
        return git(self.repo, "rev-parse", "HEAD")


STEPS = (
    "pg_dump",
    "poetry sync",
    "npm run build",
    "systemctl stop",
    "alembic upgrade head",
    "app.upgrade opensearch",
    "systemctl start",
    "app.upgrade backfill",
    "app.upgrade check",
)


@pytest.fixture
def install(tmp_path):
    return Install(tmp_path)


def test_upgrades_in_order_and_then_has_nothing_to_do(install):
    install.release({"new.txt": "new"})
    result = install.run("--yes")
    assert result.returncode == 0, result.stderr
    assert "Upgraded to" in result.stdout
    assert install.head() == git(install.origin, "rev-parse", "HEAD")
    stub_calls = [c for c in install.calls(*STEPS)]
    # sudo and systemctl both note a call
    assert list(dict.fromkeys(stub_calls)) == list(STEPS)
    assert [f.stat().st_mode & 0o077 for f in install.backups.iterdir()] == [0]
    assert not (install.repo / "api/pwned").exists()

    result = install.run("--yes")
    assert result.returncode == 0, result.stderr
    assert "Already up to date" in result.stdout
    assert install.calls(*STEPS) == ["app.upgrade check"]


def test_dry_run_changes_nothing(install):
    install.release({"new.txt": "new"})
    before = install.head()
    result = install.run("--dry-run")
    assert result.returncode == 0, result.stderr
    assert "1 commits" in result.stdout
    assert install.head() == before
    assert install.calls(*STEPS) == []


def test_needs_a_yes(install):
    install.release({"new.txt": "new"})
    result = install.run()
    assert result.returncode == 1
    assert install.calls(*STEPS) == []


def test_reports_every_blocker_before_changing_anything(install):
    before = install.head()
    install.release(
        {
            "conf.toml": "a = 2\n",
            "api/migration.py": "upstream",
            "ignored.log": "upstream",
            ".env.dist": "POSTGRES_HOSTNAME=localhost\nNEW_SETTING=7\n",
        }
    )
    (install.repo / "conf.toml").write_text("a = 3\n")
    (install.repo / "api/migration.py").write_text("copied by hand")
    (install.repo / ".git/info/exclude").write_text("*.log\n")
    (install.repo / "ignored.log").write_text("mine")
    install.env["NODE_VERSION"] = "v18.19.1"
    install.server.close()

    result = install.run("--yes")

    assert result.returncode == 1
    for expected in (
        "    conf.toml",
        "    api/migration.py",
        "    ignored.log",
        "Node.js is v18.19.1, and this version needs ^20.19.0 || >=22.12.0",
        "The database doesn't answer",
        "OpenSearch doesn't answer",
        "NEW_SETTING=7",
        "Nothing was changed",
    ):
        assert expected in result.stderr
    assert install.head() == before
    assert install.calls(*STEPS) == []


def test_local_changes_elsewhere_are_kept(install):
    install.release({"new.txt": "new"})
    (install.repo / "conf.toml").write_text("a = 3\n")
    result = install.run("--yes")
    assert result.returncode == 0, result.stderr
    assert (install.repo / "conf.toml").read_text() == "a = 3\n"


def test_local_commits_block(install):
    install.release({"new.txt": "new"})
    (install.repo / "conf.toml").write_text("a = 3\n")
    git(install.repo, "commit", "-qam", "mine")
    result = install.run("--yes")
    assert result.returncode == 1
    assert "can't be fast-forwarded" in result.stderr


@pytest.mark.parametrize("have,ok", [("v20.19.0", 1), ("v20.18.9", 0), ("v21.5.0", 0)])
def test_node_ranges(install, have, ok):
    install.env["NODE_VERSION"] = have
    assert (install.run("--dry-run").returncode == 0) == bool(ok)


def test_failed_backup_stops_it(install):
    install.release({"new.txt": "new"})
    before = install.head()
    result = install.run("--yes", "--backup-hook", "exit 3")
    assert result.returncode == 1
    assert install.head() == before
    assert install.calls(*STEPS) == ["pg_dump"]


def test_goes_on_after_a_failure(install):
    install.release({"new.txt": "new"})
    install.env["FAIL_ON"] = "alembic"
    result = install.run("--yes")
    assert result.returncode != 0
    assert "the services are stopped" in result.stderr
    assert "systemctl start" not in install.calls(*STEPS)

    # The code is the latest by now, but the rest isn't.
    install.env["FAIL_ON"] = ""
    result = install.run("--yes")
    assert result.returncode == 0, result.stderr
    assert "alembic upgrade head" in install.calls(*STEPS)
    assert "systemctl start" in install.calls(*STEPS)


def test_failed_backfills_are_retried_alone(install):
    install.env["FAIL_ON"] = "app.upgrade backfill"
    result = install.run("--yes")
    assert result.returncode == 1
    assert "Run this again" in result.stderr

    install.env.update(FAIL_ON="", PENDING="backfills")
    result = install.run("--yes")
    assert result.returncode == 0, result.stderr
    assert "app.upgrade backfill" in install.calls(*STEPS)
    assert not install.calls("systemctl stop", "poetry sync", "alembic upgrade head")


def test_a_queue_without_a_unit(install):
    install.units.remove("misp-workbench-sinks-worker.service")
    result = install.run("--dry-run")
    assert "No service consumes the queue sinks" in result.stderr
    assert result.stderr.count("No service consumes") == 1


def test_lab_dependencies_only_with_a_lab_worker(install):
    install.run("--yes")
    assert install.calls("--only main,lab")
    install.units.remove("misp-workbench-lab-worker.service")
    install.release({"new.txt": "new"})
    install.run("--yes")
    assert not install.calls("--only main,lab")


def test_write_units(install, tmp_path):
    result = install.run("--write-units", str(tmp_path / "units"))
    assert result.returncode == 0, result.stderr
    unit = (tmp_path / "units/misp-workbench-reactor-worker.service").read_text()
    assert f"WorkingDirectory={install.repo}/api\n" in unit
    assert f"EnvironmentFile={install.repo}/.env\n" in unit
    assert f"ExecStart={install.bin}/poetry run celery" in unit
    assert "/opt/misp-workbench" not in unit and "reactor@%%h" in unit
