# Upgrading

`scripts/upgrade.sh` upgrades an install to the latest version, whether it runs
with Docker Compose or as systemd services. Run it as the user who owns the
checkout:

```bash
cd /path/to/misp-workbench
scripts/upgrade.sh --dry-run    # check, and show what it would do
scripts/upgrade.sh
```

Versions from before the script don't have it yet. Run the latest one the first
time:

```bash
git fetch origin
git show origin/main:scripts/upgrade.sh > /tmp/upgrade.sh
bash /tmp/upgrade.sh --repo "$PWD" --dry-run
bash /tmp/upgrade.sh --repo "$PWD"
```

Read the [version notes](#version-notes) newer than your version first.

## What it does

1. **Checks**, without changing anything. All the problems are listed at once:
    - local changes, commits or untracked files in the way of the new code
    - files that belong to another user, such as root
    - settings of the new version that your `.env` doesn't have (a warning)
    - the database and OpenSearch can be reached
    - Docker: the compose configuration is valid
    - systemd: the versions of Python, Poetry and Node.js, `pg_dump`, and Celery
      queues that no unit consumes (a warning)
2. **Backs up** the database to `~/misp-workbench-backups`, after asking you to
   go on. Events and attributes are in OpenSearch, which this **does not
   include**: use `--backup-hook` to take a snapshot.
3. **Updates the code** and its submodules.
4. **Builds** the images, or installs the dependencies and builds the frontend.
5. **Stops the services**, applies the **database migrations** and the
   **[OpenSearch definitions](features/opensearch/index.md#bootstrap)**, and
   starts the services again. This is the only downtime.
6. **Runs the [data backfills](#data-backfills)** the instance hasn't run yet.
   They can take long on a large instance, with everything up meanwhile.
7. **Checks the result**: the API answers, the database and OpenSearch are up to
   date, and every queue has a worker.

If it stops halfway, fix what it says and run it again: it goes on with what is
left. When there is nothing left, it changes nothing.

## Options

| Option | Description |
|---|---|
| `--docker`, `--systemd` | How it is installed, when that can't be detected |
| `--dry-run` | Only do the checks and show the plan. It does run `git fetch` |
| `-y`, `--yes` | Don't ask for confirmation |
| `--ref REF` | Version to upgrade to, instead of `origin/main` |
| `--repo DIR` | The checkout to upgrade |
| `--env-file FILE` | Settings of the install, instead of `.env` in the checkout |
| `--compose-file FILE` | Compose file, instead of `docker-compose.yml`. Repeat it for several |
| `--backup-dir DIR` | Where to put the database dump |
| `--backup-hook CMD` | Also run this before changing anything. The upgrade stops if it fails |
| `--skip-backup` | Don't dump the database |
| `--skip-frontend` | Don't build the frontend on this host (systemd) |
| `--api-url URL` | Health endpoint of the API, when it is not on port 80 or 8080 |
| `--write-units DIR` | Only write the systemd units for this install to `DIR` |

To restore a dump:

```bash
pg_restore --clean --if-exists -h HOST -U USER -d misp FILE.dump
```

## systemd units

`deploy/systemd/` has a unit for each service. When a new version brings a
worker, the script says which unit is missing. To write them for your user and
paths, then install one:

```bash
scripts/upgrade.sh --write-units /tmp/units
sudo cp /tmp/units/misp-workbench-sinks-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now misp-workbench-sinks-worker
```

The script stops and starts all the units named `misp-workbench*.service`. It
uses `sudo systemctl` unless it runs as root.

These units don't generate secrets as the Docker containers do: set
`OAUTH2_SECRET_KEY` and `OAUTH2_REFRESH_SECRET_KEY` in `.env`. The lab worker
needs the packages of the `lab` group, which the script installs when it has a
unit.

## Data backfills

Some versions need existing data to be processed again. Each instance records
which of these jobs it has run, and an upgrade runs the others:

| Job | What it does |
|---|---|
| `load-taxonomies`, `load-galaxies`, `load-warninglists` | Load the bundled lists. They run again whenever these change |
| `normalise-attributes` | Apply the [normalisation rules](features/normalisation.md) to stored attributes |
| `backfill-ja4` | Recognise [JA4+ fingerprints](features/correlations.md) among stored attributes |
| `backfill-deleted-events` | Mark the contents of deleted events deleted |
| `sync-event-counts` | Recount the attributes and objects of events |
| `rebuild-lookup-cache`, `rebuild-indicators` | Rebuild what is derived from the attributes |

An instance has no record of jobs that were run by hand before it had this
script, so the first upgrade runs all of them. That is safe. To leave one out,
record it as done once the new version is installed:

```bash
docker compose exec api poetry run python -m app.cli upgrade backfill --mark-done normalise-attributes
```

## By hand

The steps that work on the data are commands too:

```bash
python -m app.cli upgrade plan         # what is pending
alembic upgrade head
python -m app.cli upgrade opensearch
python -m app.cli upgrade backfill
python -m app.cli upgrade check
```

Prefix them with `docker compose exec api poetry run`, or run them in `api/`
with `poetry run` and the settings of `.env` in the environment.

## Version notes

### fastmcp 4 (November 2026)

The MCP server moved to fastmcp 4 (with FastAPI and Starlette 1.x). In
fastmcp 4 the `fastmcp` package is only a wrapper; the module itself ships in
`fastmcp-slim`.

**Docker:** nothing to do; building the images installs both from scratch.

**Without Docker,** `scripts/upgrade.sh` repairs this by itself. By hand, upgrading an existing virtualenv from fastmcp 2.x or 3.x
can leave `fastmcp` broken: pip installs `fastmcp-slim`, then uninstalls the
old `fastmcp`, which removes the same files `fastmcp-slim` had just written.
The API then fails to start with:

```
ImportError: cannot import name 'FastMCP' from 'fastmcp' (unknown location)
```

`poetry install` doesn't repair it, since `fastmcp-slim` is already recorded
as installed, and reinstalling `fastmcp` doesn't either, since it holds no
code. Reinstall `fastmcp-slim`, as the services' user:

```bash
cd /path/to/misp-workbench/api
poetry run pip install --force-reinstall --no-deps "fastmcp-slim==4.1.2"
poetry run python -c "from fastmcp import FastMCP; import fastmcp; print(fastmcp.__version__)"
```

The check prints `4.1.2`. Then restart the API, worker and beat services.
