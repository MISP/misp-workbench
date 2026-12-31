from pathlib import Path

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

API_DIR = Path(__file__).resolve().parents[2]


def pending(connection) -> list[str]:
    """The migrations still to run, oldest first."""
    config = Config()
    config.set_main_option("script_location", str(API_DIR / "alembic"))
    script = ScriptDirectory.from_config(config)
    current = MigrationContext.configure(connection).get_current_heads()
    revisions = script.iterate_revisions(script.get_heads(), current or "base")
    return [f"{r.revision} {r.doc}" for r in reversed(list(revisions))]
