"""The data backfills that upgrades need, and which ones an instance has run.

To add one, append it to ``JOBS``: every instance then runs it once, at its next
upgrade. To have it run again everywhere, change its ``version``. Jobs must be
safe to run twice, since one that is interrupted starts over.
"""

import hashlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.models.upgrade_job import UpgradeJob

SUBMODULES_DIR = Path(__file__).resolve().parents[1] / "submodules"


class JobFailed(Exception):
    pass


@dataclass(frozen=True)
class Job:
    name: str
    description: str
    # The month it was added, to tell what an old instance is missing.
    introduced: str
    run: Callable[[], None]
    version: str = "1"
    # Bundled lists it loads: it runs whenever these change.
    source: Optional[str] = None
    # Jobs whose failure holds this one back.
    after: tuple[str, ...] = ()
    # Jobs that make what this one built out of date.
    redo_after: tuple[str, ...] = field(default=())

    def current_version(self) -> Optional[str]:
        """None when the lists aren't there to tell."""
        if self.source is None:
            return self.version
        files = sorted((SUBMODULES_DIR / self.source).rglob("*.json"))
        if not files:
            return None
        digest = hashlib.sha256(self.version.encode())
        for file in files:
            digest.update(str(file.relative_to(SUBMODULES_DIR)).encode())
            digest.update(hashlib.sha256(file.read_bytes()).digest())
        return digest.hexdigest()


# The commands are imported when run: showing a plan must not need all they do.


def _load_taxonomies():
    from app.worker import tasks

    if not tasks.load_taxonomies():
        raise JobFailed("see the error above")


def _load_galaxies():
    from app.database import SessionLocal
    from app.repositories import users as users_repository
    from app.worker import tasks

    with SessionLocal() as db:
        if not users_repository.get_users(db, skip=0, limit=1):
            raise JobFailed(
                "galaxies need a user to belong to; create one with "
                "`python -m app.cli create-user` and run the upgrade again"
            )
    if not tasks.load_galaxies(None):
        raise JobFailed("see the error above")


def _normalise_attributes():
    from app.cli.__main__ import normalise_attributes

    normalise_attributes(wait=True)


def _backfill_ja4():
    from app.cli.__main__ import backfill_ja4

    backfill_ja4(dry_run=False, skip_correlations=False)


def _load_warninglists():
    from app.cli.__main__ import load_warninglists

    load_warninglists(evaluate=True)


def _backfill_deleted_events():
    from app.cli.__main__ import backfill_deleted_events

    backfill_deleted_events(dry_run=False)


def _sync_event_counts():
    from app.cli.__main__ import sync_event_counts

    sync_event_counts(event_uuid=None, dry_run=False)


def _rebuild_lookup_cache():
    from app.repositories import lookup as lookup_repository

    # One that is already running may have started before the jobs above ended.
    for _ in range(60):
        if lookup_repository.rebuild_cache() is not None:
            return
        time.sleep(10)
    raise JobFailed("another rebuild is still running")


def _rebuild_indicators():
    from app.cli.__main__ import rebuild_indicators

    rebuild_indicators(wait=1800)


_CHANGE_ATTRIBUTES = (
    "normalise-attributes",
    "backfill-ja4",
    "load-warninglists",
    "backfill-deleted-events",
)

# In the order they run.
JOBS = (
    Job(
        "load-taxonomies",
        "Load the bundled taxonomies",
        "2026-01",
        _load_taxonomies,
        source="misp-taxonomies",
    ),
    Job(
        "load-galaxies",
        "Load the bundled galaxies",
        "2026-01",
        _load_galaxies,
        source="misp-galaxy",
    ),
    Job(
        "normalise-attributes",
        "Apply the normalisation rules to stored attributes",
        "2026-10",
        _normalise_attributes,
    ),
    Job(
        "backfill-ja4",
        "Recognise JA4+ fingerprints among stored attributes",
        "2026-10",
        _backfill_ja4,
        after=("normalise-attributes",),
    ),
    Job(
        "load-warninglists",
        "Load the bundled warninglists and flag attributes",
        "2026-10",
        _load_warninglists,
        source="misp-warninglists/lists",
        after=("normalise-attributes",),
    ),
    Job(
        "backfill-deleted-events",
        "Mark the contents of deleted events deleted",
        "2026-10",
        _backfill_deleted_events,
    ),
    Job(
        "sync-event-counts",
        "Recount the attributes and objects of events",
        "2026-08",
        _sync_event_counts,
        after=("backfill-deleted-events",),
    ),
    Job(
        "rebuild-lookup-cache",
        "Rebuild the lookup cache",
        "2026-10",
        _rebuild_lookup_cache,
        after=_CHANGE_ATTRIBUTES,
        redo_after=_CHANGE_ATTRIBUTES,
    ),
    Job(
        "rebuild-indicators",
        "Rebuild the consolidated indicators",
        "2026-10",
        _rebuild_indicators,
        after=_CHANGE_ATTRIBUTES,
        redo_after=_CHANGE_ATTRIBUTES,
    ),
)


def pending(db: Session) -> list[Job]:
    """The jobs to run, in order. Before the table exists that is all of them."""
    done = {}
    if inspect(db.connection()).has_table(UpgradeJob.__tablename__):
        done = {job.name: job.version for job in db.scalars(select(UpgradeJob))}
    found: list[Job] = []
    for job in JOBS:
        version = job.current_version()
        redo = any(other.name in job.redo_after for other in found)
        if redo or version is None or done.get(job.name) != version:
            found.append(job)
    return found


def record(db: Session, job: Job, version: str) -> None:
    db.merge(
        UpgradeJob(
            name=job.name, version=version, completed_at=datetime.now(timezone.utc)
        )
    )
    db.commit()


def run_pending(db: Session, report: Callable[[str], None]) -> list[str]:
    """Run what is pending and return the names of the jobs that didn't
    complete. Those stay pending for the next time."""
    import typer

    failed: list[str] = []
    jobs = pending(db)
    # Don't hold a transaction open during jobs that can take hours.
    db.rollback()
    for number, job in enumerate(jobs, 1):
        report(f"[{number}/{len(jobs)}] {job.name}: {job.description}")
        blocked = [name for name in job.after if name in failed]
        version = job.current_version()
        if blocked:
            report(f"  skipped: {', '.join(blocked)} did not complete")
            failed.append(job.name)
            continue
        if version is None:
            report(f"  failed: {job.source} is empty; run git submodule update --init")
            failed.append(job.name)
            continue
        try:
            job.run()
        except typer.Exit as error:
            if error.exit_code:
                report("  failed: see above")
                failed.append(job.name)
                continue
        except Exception as error:  # noqa: BLE001 - the other jobs still can run
            report(f"  failed: {type(error).__name__}: {error}")
            failed.append(job.name)
            continue
        record(db, job, version)
        report("  done")
    return failed
