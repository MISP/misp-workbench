#!/usr/bin/env bash
# Upgrades a misp-workbench install, Docker or systemd, to the latest version.
# See docs/upgrading.md.
#
# Everything is in functions called from the last line, so that bash has read
# all of it before the upgrade replaces this file.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/upgrade.sh [--docker | --systemd] [options]

Upgrades misp-workbench: checks, backup, code, dependencies, migrations,
OpenSearch definitions, services and data backfills. Safe to run again: it only
does what is left to do. Run it as the user who owns the checkout.

  --docker               Installed with Docker Compose
  --systemd              Runs as misp-workbench-*.service units
                         (default: whichever of the two is found)
  --dry-run              Show the checks and the plan, then stop
  -y, --yes              Don't ask for confirmation

  --ref REF              Version to upgrade to (default: origin/main)
  --repo DIR             The checkout to upgrade (default: the one this script
                         is in, or the current directory)
  --env-file FILE        Settings of the install (default: .env in the checkout)
  --compose-file FILE    Compose file, instead of docker-compose.yml; repeat it
                         for several

  --backup-dir DIR       Where the database dump goes
                         (default: ~/misp-workbench-backups)
  --backup-hook CMD      Also run CMD before changing anything, such as an
                         OpenSearch snapshot. It stops the upgrade if it fails.
  --skip-backup          Don't dump the database

  --skip-frontend        Don't build the frontend on this host (systemd)
  --api-url URL          Health endpoint of the API, when not on port 80 or 8080
  --write-units DIR      Only write systemd units for this install to DIR
  -h, --help             Show this
EOF
}

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

ERRORS=0
# A failed check. All are shown before giving up.
fail() {
  printf 'BLOCKED: %s\n' "$*" >&2
  ERRORS=$((ERRORS + 1))
}
indent() { sed 's/^/    /'; }

parse_args() {
  MODE="" DRY_RUN="" YES="" REF="origin/main" REPO="" ENV_FILE="" API_URL=""
  BACKUP_DIR="${HOME:-/tmp}/misp-workbench-backups" BACKUP_HOOK="" SKIP_BACKUP=""
  SKIP_FRONTEND="" WRITE_UNITS="" COMPOSE_FILES=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --ref | --repo | --env-file | --compose-file | --backup-dir | --backup-hook | --api-url | --write-units)
        [ $# -ge 2 ] || die "$1 needs a value"
        ;;
    esac
    case "$1" in
      --docker) MODE=docker ;;
      --systemd) MODE=systemd ;;
      --dry-run) DRY_RUN=1 ;;
      -y | --yes) YES=1 ;;
      --ref) REF=$2; shift ;;
      --repo) REPO=$2; shift ;;
      --env-file) ENV_FILE=$2; shift ;;
      --compose-file) COMPOSE_FILES+=("$2"); shift ;;
      --backup-dir) BACKUP_DIR=$2; shift ;;
      --backup-hook) BACKUP_HOOK=$2; shift ;;
      --skip-backup) SKIP_BACKUP=1 ;;
      --skip-frontend) SKIP_FRONTEND=1 ;;
      --api-url) API_URL=$2; shift ;;
      --write-units) WRITE_UNITS=$2; shift ;;
      -h | --help) usage; exit 0 ;;
      *) usage >&2; die "Unknown option: $1" ;;
    esac
    shift
  done
}

# --- The install --------------------------------------------------------------

find_repo() {
  local here
  if [ -z "$REPO" ]; then
    here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
    if [ -e "$here/../.git" ] && [ -d "$here/../api" ]; then
      REPO=$here/..
    else
      REPO=$(git rev-parse --show-toplevel 2>/dev/null) ||
        die "Not in a misp-workbench checkout: use --repo"
    fi
  fi
  REPO=$(cd "$REPO" && pwd -P) || die "No such directory"
  if [ ! -d "$REPO/api" ] || [ ! -e "$REPO/.git" ]; then
    die "$REPO is not a misp-workbench checkout"
  fi

  # As root git would refuse the checkout, and leave root's files behind in it.
  local owner
  owner=$(stat -c %U "$REPO")
  [ "$owner" = "$(id -un)" ] ||
    die "$REPO belongs to $owner. Run this as that user: sudo -u $owner -H $0 ..."

  # Relative paths are from where the command was run.
  ENV_FILE=$(realpath -m "${ENV_FILE:-$REPO/.env}")
  BACKUP_DIR=$(realpath -m "$BACKUP_DIR")
  [ -z "$WRITE_UNITS" ] || WRITE_UNITS=$(realpath -m "$WRITE_UNITS")
  local i
  for i in "${!COMPOSE_FILES[@]}"; do
    COMPOSE_FILES[i]=$(realpath -m "${COMPOSE_FILES[i]}")
  done
  cd "$REPO"
  # Kept in .git: it says something about this checkout, and is no part of it.
  STATE=$(git rev-parse --absolute-git-dir)/misp-workbench-upgrade
}

installed_units() {
  command -v systemctl >/dev/null || return 0
  systemctl list-unit-files 'misp-workbench*.service' --no-legend --plain 2>/dev/null |
    awk '{print $1}'
}

dc() { docker compose --env-file "$ENV_FILE" "${COMPOSE_ARGS[@]}" "$@"; }

detect_mode() {
  COMPOSE_ARGS=(--project-directory "$REPO")
  local file
  for file in "${COMPOSE_FILES[@]}"; do COMPOSE_ARGS+=(-f "$file"); done
  [ -z "$MODE" ] || return 0

  local units containers=""
  units=$(installed_units)
  if command -v docker >/dev/null && [ -f "$ENV_FILE" ]; then
    containers=$(dc ps -aq 2>/dev/null || true)
  fi
  if [ -n "$units" ] && [ -z "$containers" ]; then
    MODE=systemd
  elif [ -z "$units" ] && [ -n "$containers" ]; then
    MODE=docker
  else
    die "Can't tell how misp-workbench is installed: use --docker or --systemd"
  fi
  say "Found a $MODE install."
}

# The value of a variable in the env file, without running the file: values
# can hold characters that mean something to a shell.
env_get() {
  local value
  value=$(sed -n "s/^[[:space:]]*$1=//p" "$ENV_FILE" | tail -n 1)
  value=${value%$'\r'}
  case "$value" in
    \"*\") value=${value#\"} value=${value%\"} ;;
    \'*\') value=${value#\'} value=${value%\'} ;;
  esac
  printf '%s' "${value:-${2:-}}"
}
# Names set in an env file read from stdin.
env_names() { sed -n 's/^[[:space:]]*\([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' | sort -u; }

# Runs a command in api/ with the settings of the install (systemd).
in_api() (
  local name
  while read -r name; do
    export "$name=$(env_get "$name")"
  done < <(env_names <"$ENV_FILE")
  cd "$REPO/api"
  "$@"
)

# python -m app.upgrade, from the code of this checkout.
app_upgrade() {
  if [ "$MODE" = docker ]; then
    dc run --rm --no-deps -T --entrypoint poetry api run python -m app.upgrade "$@"
  else
    in_api poetry run python -m app.upgrade "$@"
  fi
}

sysctl_units() {
  if [ "$(id -u)" = 0 ]; then systemctl "$@"; else sudo systemctl "$@"; fi
}

# --- Checks: read only --------------------------------------------------------

in_target() { git show "$TARGET:$1" 2>/dev/null; }
target_has() { git cat-file -e "$TARGET:$1" 2>/dev/null; }

find_target() {
  if [ "${REF#origin/}" != "$REF" ]; then
    say "Fetching ${REF}..."
    git fetch --quiet --no-recurse-submodules origin || die "git fetch failed"
  fi
  TARGET=$(git rev-parse --verify --quiet "$REF^{commit}") || die "No such version: $REF"
  HEAD_NOW=$(git rev-parse HEAD)
}

check_checkout() {
  local path changed blocking=()

  git merge-base --is-ancestor HEAD "$TARGET" ||
    fail "This checkout has commits that are not in $REF, so it can't be fast-forwarded."
  if [ -e "$(git rev-parse --git-path MERGE_HEAD)" ]; then
    fail "A git merge is in progress."
  fi

  changed=$(git diff --name-only --no-renames HEAD "$TARGET")
  while IFS= read -r path; do
    [ -z "$path" ] && continue
    if grep -qxF -- "$path" <<<"$changed"; then blocking+=("$path"); fi
  done < <(git diff --name-only --ignore-submodules=all HEAD)
  if [ ${#blocking[@]} -gt 0 ]; then
    fail "Files changed here that the upgrade changes too. Commit, stash or undo them:"
    printf '%s\n' "${blocking[@]}" | indent >&2
  fi

  # Ignored files too: git would overwrite those without a word.
  blocking=()
  while IFS= read -r path; do
    [ -z "$path" ] && continue
    if [ -d "$path" ] && [ ! -L "$path" ]; then
      # A submodule to be: an empty directory is fine.
      [ -n "$(ls -A "$path")" ] || continue
    elif [ ! -e "$path" ] && [ ! -L "$path" ]; then
      continue
    fi
    blocking+=("$path")
  done < <(git diff --name-only --no-renames --diff-filter=A HEAD "$TARGET")
  if [ ${#blocking[@]} -gt 0 ]; then
    fail "Files that git doesn't track are where the upgrade adds some. Move them away:"
    printf '%s\n' "${blocking[@]}" | indent >&2
  fi

  while read -r _ path; do
    [ -e "$path/.git" ] || continue
    if [ -n "$(git -C "$path" status --porcelain --untracked-files=no --ignore-submodules=all)" ]; then
      fail "The submodule $path has local changes. Undo them: git -C $path checkout ."
    fi
  done < <(git config --file .gitmodules --get-regexp '\.path$' || true)

  # Uploads and caches belong to whoever runs the services, and nothing here
  # writes to them.
  local foreign
  foreign=$(find . \( -name __pycache__ -o -path ./api/attachments \) -prune -o \
    ! -user "$(id -u)" -print 2>/dev/null | head -n 11 || true)
  if [ -n "$foreign" ]; then
    fail "Files that don't belong to $(id -un), so the upgrade could stop halfway." \
      "Fix: sudo chown -R $(id -un): $REPO"
    { head -n 10 <<<"$foreign"; [ "$(wc -l <<<"$foreign")" -le 10 ] || echo ...; } |
      indent >&2
  fi
}

check_env() {
  local file=$1 dist=$2 names missing new name
  if [ ! -f "$file" ]; then
    fail "No $file. Copy $dist and fill it in${3:-}."
    return
  fi
  names=$(env_names <"$file")
  missing=$(comm -13 <(printf '%s\n' "$names") <(in_target "$dist" | env_names))
  # Those this install already did without matter less than the new ones.
  new=$(comm -13 <(git show "HEAD:$dist" 2>/dev/null | env_names) <(printf '%s\n' "$missing"))
  if [ -n "$new" ]; then
    warn "This version has new settings, which $file doesn't have. In $dist they are:"
    while read -r name; do
      in_target "$dist" | sed -n "/^$name=/{p;q}" | indent >&2
    done <<<"$new"
  fi
  missing=$(comm -23 <(printf '%s\n' "$missing") <(printf '%s\n' "$new"))
  # shellcheck disable=SC2086 # on one line
  [ -z "$missing" ] ||
    say "Not set in $file, as before:" $missing
}

# Whether version $1 satisfies an npm or poetry range such as
# "^20.19.0 || >=22.12.0".
satisfies() {
  python3 - "$1" "$2" <<'EOF'
import re, sys

def parts(text):
    found = [int(n) for n in re.findall(r"\d+", text)[:3]]
    return tuple(found + [0] * (3 - len(found)))

def ok(have, clause):
    op, want = re.match(r"(\^|~|>=|<=|>|<|=)?\s*v?(.*)", clause).groups()
    want = parts(want)
    if op == "^":
        return want <= have < (want[0] + 1, 0, 0)
    if op == "~":
        return want <= have < (want[0], want[1] + 1, 0)
    return {">=": have >= want, "<=": have <= want, ">": have > want,
            "<": have < want}.get(op, have == want)

have = parts(sys.argv[1])
ranges = [re.sub(r"([\^~<>=])\s+", r"\1", r) for r in sys.argv[2].split("||")]
sys.exit(not any(all(ok(have, c) for c in re.split(r"[\s,]+", r.strip())) for r in ranges))
EOF
}

check_tool() {
  local name=$1 have=$2 want=$3
  if [ -z "$have" ]; then
    fail "$name is not installed, or not in the PATH of $(id -un). It needs $want."
  elif ! satisfies "$have" "$want"; then
    fail "$name is $have, and this version needs $want."
  fi
}

check_toolchain() {
  if ! command -v python3 >/dev/null; then
    fail "python3 is not installed."
    return
  fi
  local want
  want=$(in_target api/pyproject.toml | sed -n 's/^python = "\(.*\)"/\1/p' | head -n 1)
  # The Python of the virtualenv there is, which poetry goes on using.
  check_tool Python \
    "$( (cd api && poetry run python -c 'import platform; print(platform.python_version())') 2>/dev/null ||
      python3 -c 'import platform; print(platform.python_version())')" "${want:-^3.11}"
  want=$(in_target api/Dockerfile | sed -n 's/.*POETRY_VERSION=\([0-9]*\).*/\1/p' | head -n 1)
  check_tool Poetry "$(poetry --version 2>/dev/null | grep -o '[0-9][0-9.]*' | head -n 1 || true)" ">=${want:-2}.0.0"

  if [ -z "$SKIP_FRONTEND" ]; then
    # Vite is what builds the frontend, and says which Node it runs on.
    want=$(in_target frontend/package-lock.json |
      python3 -c 'import json, sys; print(json.load(sys.stdin)["packages"]["node_modules/vite"]["engines"]["node"])' 2>/dev/null || true)
    check_tool Node.js "$(node --version 2>/dev/null || true)" "${want:->=20.19.0}"
    command -v npm >/dev/null || fail "npm is not installed."
  fi
}

# shellcheck disable=SC2016 # the inner bash expands them
tcp_open() { timeout 5 bash -c 'exec 3<>"/dev/tcp/$0/$1"' "$1" "$2" 2>/dev/null; }

check_docker() {
  docker info >/dev/null 2>&1 || {
    fail "$(id -un) can't use Docker. Is it running, and is $(id -un) in the docker group?"
    return
  }
  docker compose version >/dev/null 2>&1 || {
    fail "The docker compose plugin is not installed."
    return
  }
  [ -f "$ENV_FILE" ] || return 0
  local error name
  error=$(dc config --quiet 2>&1) || {
    fail "docker compose can't read the configuration:"
    indent <<<"$error" >&2
    return
  }
  # The API container refuses to start without these.
  # shellcheck disable=SC2016 # a pattern
  while read -r name; do
    [ -n "$(env_get "$name")" ] || fail "$name must be set in $ENV_FILE."
  done < <(in_target api/entrypoint.sh | sed -n 's/^: "${\([A-Z0-9_]*\):?.*/\1/p')

  # shellcheck disable=SC2016 # expanded in the container
  dc exec -T postgres sh -c 'pg_isready -q -U "$POSTGRES_USER"' >/dev/null 2>&1 ||
    fail "The database doesn't answer. Start it: docker compose up -d postgres"
  dc exec -T opensearch sh -c \
    'curl -sk -o /dev/null https://localhost:9200 || curl -s -o /dev/null http://localhost:9200' \
    >/dev/null 2>&1 ||
    fail "OpenSearch doesn't answer. Start it: docker compose up -d opensearch"
}

check_systemd() {
  if [ -z "$(installed_units)" ]; then
    fail "There are no misp-workbench-*.service units. Create them with --write-units DIR."
  elif [ "$(id -u)" != 0 ] && ! command -v sudo >/dev/null; then
    fail "sudo is needed to restart the services."
  elif [ "$(id -u)" != 0 ] && [ ! -t 0 ] && ! sudo -n systemctl --version >/dev/null 2>&1; then
    fail "$(id -un) can't run sudo systemctl without a password, and there is no terminal to ask for it."
  fi
  if [ -f "$ENV_FILE" ]; then
    local host port
    host=$(env_get POSTGRES_HOSTNAME localhost) port=$(env_get POSTGRES_PORT 5432)
    tcp_open "$host" "$port" || fail "The database doesn't answer on $host:$port."
    host=$(env_get OPENSEARCH_HOSTNAME localhost) port=$(env_get OPENSEARCH_PORT 9200)
    tcp_open "$host" "$port" || fail "OpenSearch doesn't answer on $host:$port."
  fi
  if [ -z "$SKIP_BACKUP" ] && ! command -v pg_dump >/dev/null; then
    fail "pg_dump is not installed, to back up the database. Install it, or use --skip-backup."
  fi
  check_units
}

# Queues consumed by the systemd units read from stdin.
unit_queues() {
  # A worker that isn't told which queues takes Celery's default one.
  sed -e ':a' -e '/\\$/{N;s/\\\n/ /;ba' -e '}' |
    grep -E '^ *ExecStart=.*celery.* worker' |
    sed -E 's/.*(--queues|-Q)[= ]([^ ]+).*/\2/; t; s/.*/celery/' | tr ',' '\n' | sort -u
}

# A new release can bring a worker that a systemd host has no unit for.
check_units() {
  local units installed path queue
  units=$(installed_units)
  [ -n "$units" ] || return 0
  # shellcheck disable=SC2086 # one argument for each unit
  installed=$(systemctl cat $units 2>/dev/null | unit_queues || true)
  while read -r path; do
    while read -r queue; do
      grep -qxF "$queue" <<<"$installed" && continue
      warn "No service consumes the queue $queue, so its tasks will pile up." \
        "Install $(basename "$path"), after the upgrade:"
      say "    scripts/upgrade.sh --write-units DIR && sudo cp DIR/$(basename "$path") /etc/systemd/system/" >&2
      say "    sudo systemctl daemon-reload && sudo systemctl enable --now $(basename "$path")" >&2
    done < <(in_target "$path" | unit_queues || true)
  done < <(git ls-tree --name-only "$TARGET" deploy/systemd/ 2>/dev/null | grep '\.service$' || true)
}

preflight() {
  step "Checks"
  check_checkout
  check_env "$ENV_FILE" .env.dist
  if [ "$MODE" = docker ]; then
    check_env frontend/.env frontend/.env.dist
    check_docker
  else
    [ -n "$SKIP_FRONTEND" ] || check_env frontend/.env frontend/.env.dist " (or use --skip-frontend)"
    check_toolchain
    check_systemd
  fi
  if [ "$ERRORS" -gt 0 ]; then
    die "Nothing was changed. Fix what is BLOCKED above ($ERRORS) and run this again."
  fi
  say "Nothing blocks the upgrade."
}

# --- The plan -----------------------------------------------------------------

# What the new version has to do to the data. It isn't installed yet, so it runs
# from a temporary copy, on the packages that are.
preview_data() {
  if ! target_has api/app/upgrade/__main__.py; then
    say "(this version can't show it)"
    return
  fi
  # shellcheck disable=SC2016 # expanded where it runs
  local run='
    set -e
    python=$(cd "$1" && poetry env info --executable 2>/dev/null)
    dir=$(mktemp -d)
    trap "rm -rf \"$dir\"" EXIT
    tar -x -C "$dir"
    cd "$dir/api"
    PYTHONDONTWRITEBYTECODE=1 "$python" -m app.upgrade plan
  '
  local copy=(git archive "$TARGET" api/app api/alembic opensearch)
  if [ "$MODE" = docker ]; then
    "${copy[@]}" | dc exec -T api bash -c "$run" _ /code
  else
    "${copy[@]}" | in_api bash -c "$run" _ "$REPO/api"
  fi
}

show_plan() {
  step "Plan"
  if [ "$HEAD_NOW" = "$TARGET" ]; then
    say "Code: already at $(git log -1 --format='%h (%cs)' "$TARGET")"
  else
    say "Code: $(git log -1 --format='%h (%cs)' HEAD) -> $(git log -1 --format='%h (%cs)' "$TARGET"), $(git rev-list --count "HEAD..$TARGET") commits"
  fi
  if [ "$NEEDS_DEPLOY" = 1 ]; then
    if [ "$MODE" = docker ]; then
      say "Build the images and recreate the containers."
    else
      say "Install the dependencies${SKIP_FRONTEND:+ (not the frontend)}, build and restart these services:"
      installed_units | indent
    fi
  fi
  if [ "$HEAD_NOW" = "$TARGET" ] && [ -z "$NEEDS_DEPLOY" ]; then
    app_upgrade plan
  else
    preview_data || warn "Could not look at the data. The upgrade works out what to do once the new version is installed."
  fi
}

confirm() {
  [ -z "$YES" ] || return 0
  [ -t 0 ] || die "Use --yes to upgrade without a terminal."
  local answer
  read -r -p "$1 [y/N] " answer
  case "$answer" in y | Y | yes) ;; *) die "Stopped. Nothing was changed." ;; esac
}

# --- Changes ------------------------------------------------------------------

backup() {
  step "Backup"
  if [ -n "$SKIP_BACKUP" ]; then
    warn "Not backing up the database."
  else
    local file
    file=$BACKUP_DIR/misp-workbench-$(date +%Y%m%d-%H%M%S)-${HEAD_NOW:0:8}.dump
    # It holds password hashes and API keys.
    (umask 077 && mkdir -p "$BACKUP_DIR" && : >"$file")
    if [ "$MODE" = docker ]; then
      # shellcheck disable=SC2016 # expanded in the container
      dc exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB"' >"$file"
    else
      PGPASSWORD=$(env_get POSTGRES_PASSWORD) pg_dump -Fc \
        -h "$(env_get POSTGRES_HOSTNAME localhost)" -p "$(env_get POSTGRES_PORT 5432)" \
        -U "$(env_get POSTGRES_USER postgres)" "$(env_get POSTGRES_DB misp)" >"$file"
    fi || { rm -f "$file"; die "The database could not be dumped. Nothing was changed."; }
    say "Database: $file"
    say "Events and attributes are in OpenSearch, which this does not include."
  fi
  if [ -n "$BACKUP_HOOK" ]; then
    say "Running the backup hook..."
    bash -c "$BACKUP_HOOK" || die "The backup hook failed. Nothing was changed."
  fi
}

update_code() {
  step "Code"
  git merge --ff-only --quiet "$TARGET"
  git submodule sync --quiet
  # Not --recursive: pivotick-graph-transformer has submodules of its own that
  # are large and not needed.
  git submodule update --init
  git log -1 --format='Now at %h (%cs)'
}

unit_uses_lab() {
  local units queues
  units=$(installed_units)
  [ -n "$units" ] || return 1
  # shellcheck disable=SC2086 # one argument for each unit
  queues=$(systemctl cat $units 2>/dev/null | unit_queues || true)
  grep -qx lab_kernel <<<"$queues"
}

install_dependencies() {
  if [ "$MODE" = docker ]; then
    step "Images"
    dc build --pull
    return
  fi
  step "Dependencies"
  local groups=main
  if unit_uses_lab; then groups=main,lab; fi
  (cd api && poetry sync --no-interaction --only "$groups")
  # Upgrading fastmcp from 2 or 3 to 4 leaves it without its files, see
  # docs/upgrading.md.
  if ! (cd api && poetry run python -c 'from fastmcp import FastMCP' 2>/dev/null); then
    say "Repairing fastmcp..."
    (
      cd api
      version=$(poetry run python -c 'from importlib.metadata import version; print(version("fastmcp-slim"))')
      poetry run python -m pip --version >/dev/null 2>&1 || poetry run python -m ensurepip
      poetry run python -m pip install --quiet --force-reinstall --no-deps "fastmcp-slim==$version"
      poetry run python -c 'from fastmcp import FastMCP'
    )
  fi
  if [ -z "$SKIP_FRONTEND" ]; then
    step "Frontend"
    (cd frontend && npm ci --no-audit --no-fund && npm run build)
  fi
}

app_services() {
  dc config --services |
    grep -vxE 'postgres|opensearch|setup-opensearch|redis|garage|dashboards|modules|frontend'
}

# The old version must not write while the database changes under it.
stop_services() {
  step "Stopping the services"
  STOPPED=1
  if [ "$MODE" = docker ]; then
    # shellcheck disable=SC2046 # one argument for each service
    dc stop $(app_services)
    # Their images may be newer too.
    dc up -d --wait postgres redis opensearch
    return
  fi
  # Remembered, in case this stops halfway: next time they would look like
  # services that somebody turned off.
  local unit
  while read -r unit; do
    if systemctl is-active --quiet "$unit" || systemctl is-enabled --quiet "$unit"; then
      say "$unit"
    fi
  done < <(installed_units) >>"$STATE.units"
  sort -u -o "$STATE.units" "$STATE.units"
  # shellcheck disable=SC2046 # one argument for each unit
  [ ! -s "$STATE.units" ] || sysctl_units stop $(cat "$STATE.units")
}

start_services() {
  step "Starting the services"
  if [ "$MODE" = docker ]; then
    dc up -d
  elif [ -s "$STATE.units" ]; then
    # shellcheck disable=SC2046 # one argument for each unit
    sysctl_units start $(cat "$STATE.units")
    rm -f "$STATE.units"
  else
    warn "There are no enabled misp-workbench services to start."
  fi
  STOPPED=""
}

on_exit() {
  local status=$?
  if [ "$status" != 0 ] && [ -n "${STOPPED:-}" ]; then
    printf '\n' >&2
    warn "The upgrade did not finish, and the services are stopped." \
      "Fix the error above and run it again: it goes on from there."
  fi
}

check_result() {
  step "Checking the result"
  local args=()
  [ -z "$API_URL" ] || args=(--api-url "$API_URL")
  if [ "$MODE" = docker ]; then
    # In the API's own container, where it is on localhost.
    dc exec -T api poetry run python -m app.upgrade check "${args[@]}"
  else
    in_api poetry run python -m app.upgrade check "${args[@]}"
  fi
}

# The units of deploy/systemd, for this user and these paths.
write_units() {
  local unit poetry
  poetry=$(command -v poetry) || die "poetry is not in the PATH of $(id -un)"
  mkdir -p "$WRITE_UNITS"
  for unit in deploy/systemd/*.service; do
    sed -e "s|^User=.*|User=$(id -un)|" \
      -e "s|/opt/misp-workbench/\.env|$ENV_FILE|" \
      -e "s|/opt/misp-workbench|$REPO|" \
      -e "s|/usr/local/bin/poetry|$poetry|" "$unit" >"$WRITE_UNITS/$(basename "$unit")"
  done
  say "Wrote the units to $WRITE_UNITS. Read them, then copy those you need to /etc/systemd/system/."
}

# --- In order -----------------------------------------------------------------

main() {
  parse_args "$@"
  command -v git >/dev/null || die "git is not installed."
  find_repo
  if [ -n "$WRITE_UNITS" ]; then
    write_units
    return
  fi
  detect_mode
  trap on_exit EXIT
  STOPPED=""

  if [ -z "${MISP_WORKBENCH_UPGRADE_TARGET:-}" ]; then
    exec 9>"$STATE.lock"
    flock -n 9 || die "Another upgrade is running."
    find_target
    # The version whose services were last started: when a run stopped after
    # updating the code, there is more to do than git can tell.
    NEEDS_DEPLOY=1
    if [ "$HEAD_NOW" = "$TARGET" ] && [ "$(cat "$STATE" 2>/dev/null)" = "$TARGET" ]; then
      NEEDS_DEPLOY=""
    fi
    preflight
    show_plan
    if [ -n "$DRY_RUN" ]; then
      printf '\nDry run: nothing was changed.\n'
      return
    fi
    if [ -z "$NEEDS_DEPLOY" ] && [ "$(app_upgrade plan --brief | tr -d '\r' | tail -n 1)" = "pending: " ]; then
      check_result
      printf '\nAlready up to date.\n'
      return
    fi
    confirm "Upgrade now?"
    backup
    if [ "$HEAD_NOW" != "$TARGET" ]; then
      update_code
      # From here on the new version of this script knows best.
      if [ -f scripts/upgrade.sh ]; then
        export MISP_WORKBENCH_UPGRADE_TARGET=$TARGET
        local args=("--$MODE" --repo "$REPO" --env-file "$ENV_FILE") file
        for file in "${COMPOSE_FILES[@]}"; do args+=(--compose-file "$file"); done
        [ -z "$SKIP_FRONTEND" ] || args+=(--skip-frontend)
        [ -z "$API_URL" ] || args+=(--api-url "$API_URL")
        exec bash scripts/upgrade.sh "${args[@]}"
      fi
    else
      git submodule sync --quiet
      git submodule update --init
    fi
  else
    TARGET=$MISP_WORKBENCH_UPGRADE_TARGET
    unset MISP_WORKBENCH_UPGRADE_TARGET
    NEEDS_DEPLOY=1
  fi

  local pending=""
  [ -z "$NEEDS_DEPLOY" ] || install_dependencies
  if [ -z "$NEEDS_DEPLOY" ]; then
    pending=$(app_upgrade plan --brief | tr -d '\r' | tail -n 1)
  fi
  if [ -n "$NEEDS_DEPLOY" ] || [[ $pending == *migrations* ]]; then
    stop_services
    step "Database migrations"
    if [ "$MODE" = docker ]; then
      dc run --rm --no-deps -T --entrypoint poetry api run alembic upgrade head
    else
      in_api poetry run alembic upgrade head
    fi
    step "OpenSearch"
    app_upgrade opensearch
    start_services
    printf '%s\n' "$TARGET" >"$STATE"
  else
    step "OpenSearch"
    app_upgrade opensearch
  fi

  # With the services up: these can take hours, and are safe to run beside them.
  step "Data backfills"
  local incomplete=""
  app_upgrade backfill || incomplete=1
  check_result || incomplete=1
  if [ -n "$incomplete" ]; then
    printf '\n' >&2
    die "The new version is installed, but see the problems above. Run this again to retry what is left."
  fi
  printf '\nUpgraded to %s.\n' "$(git log -1 --format='%h (%cs)' HEAD)"
}

main "$@"
