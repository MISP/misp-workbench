# Upgrading

Upgrading follows the same steps every time; the [version notes](#version-notes)
below list the upgrades that need something extra. Read the ones newer than the
version you are on before you start.

## Docker

```bash
git pull
git submodule update --init
docker compose --env-file=".env" up --build -d
```

The images are rebuilt with the dependencies the new code pins, and the `api`
container applies pending database migrations (`alembic upgrade head`) when it
starts.

## Without Docker

When the API, the Celery workers and beat run from a checkout on the host (as
systemd services, say), the code and its dependencies are updated separately:
the API's entrypoint applies migrations but **does not install dependencies**.
After a `git pull` that changes `api/poetry.lock`, the services would otherwise
start on the old packages.

Run everything as the user the services run as, so their virtualenv is the one
updated (`poetry` keeps one per user; as root you would update root's):

```bash
cd /path/to/misp-workbench
git pull
git submodule update --init

cd api
poetry install --only main --sync    # Poetry 2.x: poetry sync --only main
```

`--sync` also removes packages the lock file no longer lists. Then restart the
API, worker and beat services; the API applies pending migrations as it
starts. Rebuild the frontend if it is served from this checkout:

```bash
cd ../frontend
npm ci
npm run build
```

## Version notes

### fastmcp 4 (November 2026)

The MCP server moved to fastmcp 4 (with FastAPI and Starlette 1.x). In
fastmcp 4 the `fastmcp` package is only a wrapper; the module itself ships in
`fastmcp-slim`.

**Docker:** nothing to do; `--build` installs both from scratch.

**Without Docker,** upgrading an existing virtualenv from fastmcp 2.x or 3.x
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
