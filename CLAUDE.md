# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**misp-workbench** is a MISP-compatible threat intelligence platform. It provides event/attribute management, correlation, feed sync, and search without requiring a full MISP instance. It is a monorepo with a Python FastAPI backend and a Vue.js 3 frontend.

## Development Stack

| Layer | Technology |
|---|---|
| Backend | Python 3.11 (pyproject: ^3.10), FastAPI, SQLAlchemy 2.0, Alembic, Celery 5, Poetry |
| Frontend | Vue 3, Vite, Pinia, TypeScript, Bootstrap 5 |
| Database | PostgreSQL 16 |
| Search | OpenSearch 3 |
| Broker/Cache | Redis |
| Storage | Garage (S3) or local filesystem |
| Task Monitor | Flower (port 5555) |

## Commands

### Start dev environment

```bash
docker compose -f docker-compose.yml -f docker-compose.dev.yml --env-file=".env.dev" up --build
```

Copy `.env.dev.dist` to `.env.dev` and set required secrets before first run.

### Backend (run inside the `api` container)

```bash
# Run all tests. ENVIRONMENT=test is required: the suite DELETES every row in
# the database and every document in the OpenSearch indices it points at, and
# a guard in ApiTester refuses to run without it.
docker compose exec -e ENVIRONMENT=test api poetry run pytest

# Run a single test file or test (same caveat -- a single ApiTester-based file
# wipes just as much as the whole suite)
docker compose exec -e ENVIRONMENT=test api poetry run pytest tests/path/to/test_file.py::test_name

# Apply migrations
docker compose exec api poetry run alembic upgrade head

# Create a new migration
docker compose exec api poetry run alembic revision -m "description"

# CLI admin tools
docker compose exec api poetry run python -m app.cli --help

# Seed a full walkthrough dataset for a live demo (additive; --reset removes
# only its own rows). Covers what the screenshot suite stubs and so never
# persists: servos, reactor scripts, analyst data, feeds, notebooks, sinks,
# exports/feeds and warninglists (--skip-warninglists to save ~2 min), plus
# overlapping indicators that give the correlation engine something to find.
docker compose exec api poetry run python -m app.cli seed-demo
docker compose exec api poetry run python -m app.cli create-organisation <name>
docker compose exec api poetry run python -m app.cli create-user <email> <password> --org-name <org_name> --role-id <role_id>

# Pre-commit linting (black, flake8, isort, autoflake)
cd api && poetry run pre-commit run --all-files
```

### Frontend

Copy `frontend/.env.dist` to `frontend/.env` and set `VITE_API_URL` to the API base URL before building:

```bash
cp frontend/.env.dist frontend/.env
# Edit frontend/.env and set VITE_API_URL=https://api.your-domain.com
```

`pivotick` (graph visualization, built on D3 force simulations) is not published
on npm. It is a git submodule at `frontend/submodules/pivotick`, pinned to a
release tag, and built from source into `submodules/pivotick/dist`, which the
`pivotick` alias in `vite.config.mts` resolves. `npm run build` builds it first;
run `npm run build:pivotick` once before `npm run dev` on a fresh clone. Upstream
type-checks with `noEmit`, so it ships no `.d.ts` — the ambient declarations live
in `src/types/pivotick.d.ts`.

`pivotick-graph-transformer` converts MISP-standard JSON into the nodes/edges
pivotick draws, and powers the event view's Graph tab. Also a submodule
(`frontend/submodules/pivotick-graph-transformer`), but it ships no build —
Vite transpiles its TypeScript sources directly through the
`pivotick-transformer` / `pivotick-transformer/misp` aliases in
`vite.config.mts`. Initialise it **non-recursively**: its nested
`misp-iconify` vendor submodules only exist to regenerate the (committed)
icon set and add ~30 MB for nothing.

Because it reads MISP's own event shape, the graph is fed by
`GET /events/{uuid}/misp-json`, which serializes the event with the same
`Event.to_misp_format()` used to push to a remote MISP server — one canonical
format rather than a second schema for the importer to learn.

```bash
cd frontend
npm install
npm run build:pivotick  # build the pinned pivotick submodule
npm run dev          # Dev server
npm run build        # Production build (builds pivotick first)
npm run lint         # ESLint fix
npm run test:unit    # Vitest unit tests
npm run test:e2e     # Cypress interactive
npm run test:e2e:ci  # Cypress headless
```

## Architecture

### Backend (`api/`)

Layered architecture: **Router → Repository → storage**. Threat data (events, attributes, objects) lives in OpenSearch; everything else (users, orgs, feeds, servers, tags, …) is SQLAlchemy models in PostgreSQL.

- `app/routers/` — FastAPI route definitions, one file per resource (events, attributes, feeds, servers, correlations, tasks, etc.)
- `app/models/` — SQLAlchemy ORM models
- `app/repositories/` — Database access logic
- `app/schemas/` — Pydantic request/response models
- `app/auth/` — JWT OAuth2 authentication
- `app/auth/security.py` — current-user dependency and scope checks (`get_current_active_user`, used via `Security(..., scopes=[...])`)
- `app/worker/tasks.py` — Celery async task definitions (server sync, feed ingestion, correlations, notifications)
- `app/services/` — Business logic shared by routers and workers (exports, sinks, normalisation, scoring, settings, S3/OpenSearch/Redis clients)
- `app/cli/` — Admin CLI commands (Typer app in `__main__.py`, run as `python -m app.cli`)

Background jobs are enqueued to Redis via Celery and scheduled by Celery Beat (redbeat scheduler).

### Frontend (`frontend/src/`)

Store-based component architecture:

- `views/` — Page-level components, organized by domain (`events/`, `attributes/`, `feeds/`, `servers/`, etc.)
- `stores/` — Pinia stores per domain; each store owns API communication and state
- `components/` — Shared reusable components
- `router/` — Vue Router SPA configuration
- `schemas/` — Yup validation schemas for forms
- `helpers/` — Utility functions

### Supporting Services (dev extras)

- **pgAdmin** — PostgreSQL GUI
- **MailHog** — Email capture for testing
- **Redis Commander** — Redis GUI
- **OpenSearch Dashboards** (port 5601)

## Remote Debugging (VS Code)

Debug configurations are in `.vscode/launch.json`:

| Target | Port |
|---|---|
| API | 5678 |
| Celery Worker | 5679 |
| Celery Beat | 5680 |
| Test runner | 5677 |

To debug tests: `docker compose exec api poetry run python -m debugpy --listen 0.0.0.0:5677 --wait-for-client -m pytest`

## Code Style

**Python** (enforced by pre-commit):
- `black` formatter
- `flake8` (ignores E501, W503, E203)
- `isort` (black profile)
- `pyupgrade` targeting Python 3.9+

**Frontend**: ESLint with Vue/TypeScript plugins + Prettier via Husky pre-commit hooks.

## Key Env Variables

See `.env.dev.dist` for the full list. Required secrets to set:
- `OAUTH2_SECRET_KEY` / `OAUTH2_REFRESH_SECRET_KEY`
- Database credentials
- Garage/S3 credentials (if `STORAGE_ENGINE=s3`)

## CI

GitHub Actions (`.github/workflows/api_test.yml`) runs on PRs: migrations → pytest with full service stack (PostgreSQL, OpenSearch, Redis).
