"""``python -m app.upgrade``: the steps scripts/upgrade.sh runs on the data.

Commands import what they need themselves: ``opensearch`` runs before there is a
database, and ``plan`` on the packages of an older version.
"""

import typer

app = typer.Typer(
    help="Upgrade steps. scripts/upgrade.sh runs them in order.",
    no_args_is_help=True,
)


@app.command()
def plan(
    brief: bool = typer.Option(
        False, "--brief", help="Only print which steps have something to do"
    ),
):
    """Show pending migrations, OpenSearch changes and backfills. Changes
    nothing."""
    from sqlalchemy.orm import Session

    from app.database import engine
    from app.upgrade import jobs, migrations, opensearch

    with engine.connect() as connection:
        revisions = migrations.pending(connection)
    setup = opensearch.Setup(opensearch.connect(), dry_run=True).run()
    with Session(engine) as db:
        backfills = jobs.pending(db)

    if brief:
        steps = {
            "migrations": revisions,
            "opensearch": setup.changes,
            "backfills": backfills,
        }
        typer.echo("pending: " + " ".join(name for name, todo in steps.items() if todo))
        return

    def section(title: str, lines: list[str]) -> None:
        typer.echo(f"{title}: {len(lines) or 'none'}")
        for line in lines:
            typer.echo(f"  - {line}")

    section("Database migrations", revisions)
    section("OpenSearch changes", setup.changes)
    if setup.conflicts:
        section("OpenSearch fields that need a manual reindex", setup.conflicts)
    section(
        "Data backfills",
        [
            f"{job.name}: {job.description} (since {job.introduced})"
            + ("" if job.current_version() else ", if the lists changed")
            for job in backfills
        ],
    )


@app.command()
def opensearch(
    wait: int = typer.Option(120, help="Seconds to wait for OpenSearch to be up"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Only show the changes"),
    dashboards_user: bool = typer.Option(
        False,
        "--dashboards-user",
        help="Also set the password of the dashboards_system user to "
        "OPENSEARCH_DASHBOARDS_PASSWORD (production only)",
    ),
    saved_objects: bool = typer.Option(
        False,
        "--saved-objects",
        help="Also import the bundled OpenSearch Dashboards objects",
    ),
):
    """Apply the ingest pipelines, index templates and mappings."""
    from opensearchpy.exceptions import OpenSearchException

    from app.upgrade import opensearch as opensearch_setup

    client = opensearch_setup.connect(wait)
    setup = opensearch_setup.Setup(client, dry_run, typer.echo).run()
    if not setup.changes:
        typer.echo("OpenSearch is up to date.")
    if dry_run:
        return
    if dashboards_user and opensearch_setup.production():
        try:
            opensearch_setup.set_dashboards_password(client)
            typer.echo("dashboards_system user configured")
        except (OpenSearchException, KeyError) as error:
            typer.echo(f"WARNING: dashboards_system user not set: {error}", err=True)
    if saved_objects:
        opensearch_setup.import_saved_objects(typer.echo)


@app.command()
def backfill(
    mark_done: list[str] = typer.Option(
        [], "--mark-done", help="Record a job as run instead of running anything"
    ),
):
    """Run the data backfills this instance hasn't run yet."""
    from app.database import SessionLocal
    from app.upgrade import jobs

    with SessionLocal() as db:
        if mark_done:
            known = {job.name: job for job in jobs.JOBS}
            unknown = [name for name in mark_done if name not in known]
            if unknown:
                raise typer.BadParameter(
                    f"{', '.join(unknown)}; there are: {', '.join(known)}"
                )
            for name in mark_done:
                jobs.record(db, known[name], known[name].current_version() or "")
                typer.echo(f"{name} marked as done.")
            return
        failed = jobs.run_pending(db, typer.echo)
    if failed:
        typer.echo(f"Not completed: {', '.join(failed)}", err=True)
        raise typer.Exit(1)
    typer.echo("Backfills are up to date.")


@app.command()
def check(
    wait: int = typer.Option(90, help="Seconds to wait for services to come up"),
    api_url: str = typer.Option("", help="Health endpoint, when not the default"),
):
    """Check that the instance is up and on the latest schema."""
    from app.database import engine
    from app.upgrade import checks, migrations
    from app.upgrade import opensearch as opensearch_setup

    problems = []
    with engine.connect() as connection:
        if migrations.pending(connection):
            problems.append("The database is not on the latest migration.")
    if (
        opensearch_setup.Setup(opensearch_setup.connect(wait), dry_run=True)
        .run()
        .changes
    ):
        problems.append("OpenSearch definitions are out of date.")
    api = checks.api_problem(wait, [api_url] if api_url else None)
    if api:
        problems.append(f"The API is not healthy. {api}")
    for queue in checks.queues_without_consumer(wait):
        problems.append(
            f"Nothing consumes the queue {queue}: its tasks will pile up. "
            f"Is the {checks.QUEUE_SERVICES[queue]} service running?"
        )
    for problem in problems:
        typer.echo(f"PROBLEM: {problem}", err=True)
    if problems:
        raise typer.Exit(1)
    typer.echo("The database, OpenSearch, the API and every queue are fine.")


if __name__ == "__main__":
    app()
