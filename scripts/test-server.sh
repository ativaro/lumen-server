#!/usr/bin/env bash
# The Lumen Server test gate: Rust formatting, Clippy and tests, the Helm chart, then the host pytest suite in
# parallel chunks.
#
#   scripts/test-server.sh                 the stages fmt clippy build cargo chart pytest
#   scripts/test-server.sh STAGE...        only these stages (pytest implies build); audit, the dependency audit,
#                                          only when named: it needs cargo-audit, npm and the network (CI image)
#   scripts/test-server.sh pytest -- ARGS  only these test files, spread over processes like the full suite; anything
#                                          else pytest takes (-k, file.py::test) goes to one process
#
# Sealed: before the first stage HOME, XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_CACHE_HOME, XDG_STATE_HOME and
# XDG_RUNTIME_DIR become fresh folders below LUMEN_TEST_ROOT, and LUMEN_BIN_DIR and DBUS_SESSION_BUS_ADDRESS are
# dropped, so no stage reaches the Lumen installed on this machine (its service, connection and data).
# CARGO_HOME, RUSTUP_HOME and DOCKER_CONFIG (with Go: GOPATH, GOMODCACHE, GOENV) are resolved first and passed on.
# tests/conftest.py stops a pytest run in which anything still points at the installation.
#
# Optional environment:
#   LUMEN_TEST_DATABASE_URL  postgresql://user:password@host:port/postgres of a PostgreSQL superuser. The gate only
#                            creates and drops its own lumen_acceptance_test_* databases there. Without it the gate
#                            starts a throwaway PostgreSQL container (Docker required) and removes it afterwards.
#   LUMEN_TEST_JOBS          parallel pytest processes, each with its own database and data root (default: CPUs)
#   LUMEN_TEST_ROOT          parent of the throwaway data roots (default ${TMPDIR:-/tmp})
#   LUMEN_TEST_VOLUME        parent of the pytest roots, the tests' storage volume (default /var/tmp; keep it
#                            short: tests bind UNIX sockets below it)
#                            Like the deployment's volumes, LUMEN_TEST_ROOT, /dev/shm (source objects and compose
#                            scratch; at least 1 GiB free) and LUMEN_TEST_VOLUME are three filesystems, and /tmp
#                            (tests keep small system trees there) is neither /dev/shm nor LUMEN_TEST_VOLUME.
#   LUMEN_TEST_CHUNK_TIMEOUT seconds per pytest process (default 3600)
#   LUMEN_TEST_LOGS          directory for the pytest logs and JUnit XML (default: inside the throwaway root)
#   LUMEN_TEST_KEEP=1        keep the throwaway roots instead of removing them
#   CARGO_TARGET_DIR         default rust/target; PYTHON default python3
#   LUMEN_HELM_BIN           Helm for the chart stage (deploy/charts/tests); default helm; no cluster needed
#   LUMEN_PHOTO_BIN          the media tool; default: built from media-tools/ with Go into media-tools/.test-lumen-media
#   LUMEN_CADDY_TEST_IMAGE   gateway image for tests/test_container_release.py (default when Docker works: the pinned
#                            Caddy of deploy/Dockerfile.web; set it empty to leave that case out)
#   LUMEN_DLIB_SOURCE        the unpacked dlib source: adds rust/photo-ai to Clippy and cargo test
#   LUMEN_TEST_MEMORY_HOME   an installed memory search bundle (model/, runtime/): cargo test then also checks the
#                            encoder's vectors and measures the search with the model against its floors
#                            (rust/src/worker/encoder.rs); no default: without it these checks are left out. Never
#                            the bundle of an installed Lumen (~/.local/share/lumen): pass a copy from elsewhere.
#                            when it holds one (the desktop's installed bundle); set it empty to leave both out.
#                            The only reach into the installation, resolved before HOME moves and only read; pytest
#                            sees it only when you export it yourself
set -uo pipefail

POSTGRES_IMAGE=postgres:18.7-bookworm@sha256:1757c628698dd1ca67ff7a5fc386bfd91040afc62a45484c346c788b0cbe5402
CADDY_IMAGE=caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
STAGES=(audit fmt clippy build cargo chart pytest)

random_hex() { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }

# Keep a tool's real folder (its default comes from HOME) unless the caller chose one: pin_folder VARIABLE PATH
pin_folder() { [ -n "${!1:-}" ] || [ ! -e "$2" ] || export "$1=$2"; }

# Seal the run from the installed Lumen. The folders are
# short and 0700: tests bind UNIX sockets below them. What the stages need from the real environment is resolved
# first.
seal_environment() {
  local user_home sealed=$TEST_ROOT/home
  user_home=$(getent passwd "$(id -u)" | cut -d: -f6)
  user_home=${user_home:-$HOME}
  pin_folder CARGO_HOME "$user_home/.cargo"
  pin_folder RUSTUP_HOME "$user_home/.rustup"
  pin_folder DOCKER_CONFIG "$user_home/.docker"
  if command -v go >/dev/null; then
    pin_folder GOPATH "$(go env GOPATH)"; pin_folder GOMODCACHE "$(go env GOMODCACHE)"; pin_folder GOENV "$(go env GOENV)"
  fi
  # No reach into the installation: the search bundle is used only when it is named, and never from an installed Lumen.
  MEMORY_BUNDLE=${LUMEN_TEST_MEMORY_HOME-}
  case "$(realpath -m -- "${MEMORY_BUNDLE:-/nonexistent}")" in "$user_home"/.local/share/lumen|"$user_home"/.local/share/lumen/*)
    echo "LUMEN_TEST_MEMORY_HOME points into the installed Lumen; tests never read it." >&2; return 1;; esac
  [ -f "$MEMORY_BUNDLE/model/model.onnx" ] || MEMORY_BUNDLE=
  (umask 077 && mkdir -p "$sealed"/{.config,.cache,.local/share,.local/state} "$TEST_ROOT/run") || return 1
  export HOME=$sealed XDG_CONFIG_HOME=$sealed/.config XDG_DATA_HOME=$sealed/.local/share XDG_CACHE_HOME=$sealed/.cache \
    XDG_STATE_HOME=$sealed/.local/state XDG_RUNTIME_DIR=$TEST_ROOT/run LUMEN_TEST_SEALED=$sealed
  unset LUMEN_BIN_DIR DBUS_SESSION_BUS_ADDRESS
}

# Statements against the administration database, each in autocommit.
sql() {
  "$PYTHON" -c 'import sys, psycopg
with psycopg.connect(sys.argv[1], autocommit=True) as db:
    for statement in sys.argv[2:]: db.execute(statement)' "$ADMIN_URL" "$@"
}

# A new database of this run, empty or a copy of TEMPLATE; prints its URL.
database() {  # database NUMBER [TEMPLATE]
  local name=lumen_acceptance_test_$RUN$(printf %04x "$1")
  sql "DROP DATABASE IF EXISTS $name WITH (FORCE)" "CREATE DATABASE $name${2:+ TEMPLATE $2}" || return 1
  echo "${ADMIN_URL%/*}/$name"
}

drop_databases() {
  "$PYTHON" -c 'import sys, psycopg
with psycopg.connect(sys.argv[1], autocommit=True) as db:
    for (name,) in db.execute("SELECT datname FROM pg_database WHERE datname LIKE %s", (sys.argv[2] + "%",)).fetchall():
        db.execute(f"DROP DATABASE {name} WITH (FORCE)")' "$ADMIN_URL" "lumen_acceptance_test_$RUN"
}

start_database() {
  if [ -n "${LUMEN_TEST_DATABASE_URL:-}" ]; then
    ADMIN_URL=$LUMEN_TEST_DATABASE_URL
  else
    command -v docker >/dev/null || { echo "LUMEN_TEST_DATABASE_URL or Docker is required" >&2; return 1; }
    local password port
    password=$(random_hex 16)
    DB_CONTAINER=lumen-server-gate-$RUN
    docker run -d --rm --name "$DB_CONTAINER" -e POSTGRES_USER=lumen -e POSTGRES_PASSWORD="$password" \
      -p 127.0.0.1::5432 --tmpfs /var/lib/postgresql:rw,size=4g --shm-size=1g "$POSTGRES_IMAGE" \
      -c max_connections=400 -c fsync=off -c synchronous_commit=off -c full_page_writes=off >/dev/null || return 1
    port=$(docker port "$DB_CONTAINER" 5432/tcp | head -1 | sed 's/.*://')
    ADMIN_URL=postgresql://lumen:$password@127.0.0.1:$port/postgres
  fi
  local _
  for _ in $(seq 120); do sql "SELECT 1" >/dev/null 2>&1 && return 0; sleep 0.5; done
  echo "PostgreSQL is not reachable" >&2
  return 1
}

cleanup() {
  local group
  for group in "${GROUPS_STARTED[@]}"; do kill -TERM -- "-$group" 2>/dev/null; done
  if [ -n "$DB_CONTAINER" ]; then
    docker rm -f "$DB_CONTAINER" >/dev/null 2>&1
  elif [ -n "$ADMIN_URL" ]; then
    drop_databases >/dev/null 2>&1
  fi
  if [ -n "${LUMEN_TEST_KEEP:-}" ]; then
    echo "kept: $TEST_ROOT $OBJECTS_ROOT $VOLUME_ROOT"
  else
    rm -rf "$TEST_ROOT" "$OBJECTS_ROOT" "$VOLUME_ROOT"
  fi
}

# The crates with their own lock file; rust/photo-ai only with its dlib source.
crates() {
  echo rust/Cargo.toml rust/shared/document-core/Cargo.toml rust/code-agent/Cargo.toml rust/outpost/Cargo.toml updater/Cargo.toml
  [ -z "${LUMEN_DLIB_SOURCE:-}" ] || echo rust/photo-ai/Cargo.toml
}

# RustSec advisories of every lock file (vulnerabilities fail; unmaintained or yanked crates are only warnings)
# and npm advisories of high or critical severity in production dependencies. Both databases are fetched now.
run_audit() {
  local lock code=0
  for lock in $(git ls-files '*Cargo.lock'); do
    cargo audit --file "$lock" || code=1
  done
  for lock in $(git ls-files '*package-lock.json'); do
    echo "npm audit ${lock%/*}"
    (cd "${lock%/*}" && npm audit --omit=dev --audit-level=high) || code=1
  done
  return $code
}

run_fmt() {
  local manifest
  for manifest in $(crates) rust/photo-ai/Cargo.toml; do
    cargo fmt --manifest-path "$manifest" --all --check || return 1
  done
}

run_clippy() {
  local manifest
  for manifest in $(crates); do
    cargo clippy --locked --quiet --manifest-path "$manifest" --all-targets -- -D warnings || return 1
  done
  # The delivered program has no `debug_assertions`: what only the debug build knows must not be missing there.
  RUSTFLAGS="${RUSTFLAGS:-} -A warnings" cargo check --locked --quiet --release --manifest-path rust/Cargo.toml || return 1
}

run_build() {
  cargo build --locked --quiet --manifest-path rust/Cargo.toml || return 1
  cargo build --locked --quiet --release --manifest-path rust/shared/document-core/Cargo.toml --bin lumen-document || return 1
  # The build-machine program of the SSH tests. The runtime hashes the agents of both architectures, the
  # loopback target only ever runs this machine's: one native build stands in for both.
  cargo build --locked --quiet --manifest-path rust/code-agent/Cargo.toml || return 1
  local architecture
  for architecture in x86_64 aarch64; do
    mkdir -p "$TEST_ROOT/code-agent/$architecture"
    cp "$CARGO_TARGET_DIR/debug/lumen-code-agent" "$TEST_ROOT/code-agent/$architecture/"
  done
  if [ -z "${LUMEN_PHOTO_BIN:-}" ]; then
    if command -v go >/dev/null; then
      (cd media-tools && CGO_ENABLED=0 go build -trimpath -o .test-lumen-media .) || return 1
    elif [ ! -x media-tools/.test-lumen-media ]; then
      echo "Go is required to build media-tools (or set LUMEN_PHOTO_BIN)" >&2
      return 1
    fi
  fi
}

run_cargo() {
  local url manifest
  # rust/tests/lifecycle.rs starts the API on an empty database of its own.
  url=$(database 65535) || return 1
  local memory=$MEMORY_BUNDLE  # resolved by seal_environment, before HOME moved
  if [ -n "$memory" ]; then echo "cargo test: memory search measured with the model in $memory"
  else echo "cargo test: memory search with the model left out (no bundle)"; fi
  for manifest in $(crates); do
    # ONNX Runtime writes a device id below HOME unless telemetry is off; the loaders refuse without it.
    ORT_DISABLE_TELEMETRY=1 LUMEN_TEST_MEMORY_HOME=$memory LUMEN_TEST_DATABASE_URL=$url cargo test --locked --quiet --manifest-path "$manifest" || return 1
  done
  # The file-chunk tests moved with their implementation into the shared dependency.
  cargo test --locked --quiet --manifest-path rust/Cargo.toml -p lumen-computer-files --lib || return 1
}

run_chart() {
  command -v "${LUMEN_HELM_BIN:-helm}" >/dev/null || { echo "Helm is required (or set LUMEN_HELM_BIN)" >&2; return 1; }
  "$PYTHON" -B -m unittest discover -s deploy/charts/tests
}

chunk() {  # chunk INDEX PYTEST-ARGS...: one pytest process with its own database and data roots
  local index=$1 home=$TEST_ROOT/chunk-$1 url
  shift
  url=$(database "$index" "$TEMPLATE") || { echo 1 >"$LOGS/chunk-$index.status"; return 1; }
  # The deployment's separate volumes: source objects and the compose scratch are not on the data volume.
  mkdir -p "$home/data" "$OBJECTS_ROOT/chunk-$index" "$OBJECTS_ROOT/scratch-$index"
  # --foreground keeps pytest and its servers in this process group, which the gate stops as a whole.
  LUMEN_DATABASE_URL=$url LUMEN_DATA=$home/data LUMEN_TEST_SOURCE_OBJECTS=$OBJECTS_ROOT/chunk-$index \
    LUMEN_SERVICE_KEY_FILE=$home/service-keys/key LUMEN_COMPOSE_SCRATCH=$OBJECTS_ROOT/scratch-$index \
    timeout --foreground --kill-after=30 "${LUMEN_TEST_CHUNK_TIMEOUT:-3600}" \
    "$PYTHON" -m pytest -p no:cacheprovider --basetemp="$VOLUME_ROOT/pytest-$index" -q --show-capture=no \
    --tb=short -rfEs --junitxml="$LOGS/chunk-$index.xml" "$@" >"$LOGS/chunk-$index.log" 2>&1
  echo $? >"$LOGS/chunk-$index.status"
  # Servers a crashed or timed-out test left behind; setsid made this shell the group leader.
  trap '' TERM
  kill -TERM -- "-$$" 2>/dev/null
}

run_pytest() {
  export LUMEN_RUST_TOOL_BINARY=$CARGO_TARGET_DIR/debug/lumen-backend
  export LUMEN_DOCUMENT_BIN=${LUMEN_DOCUMENT_BIN:-$CARGO_TARGET_DIR/release/lumen-document}
  export LUMEN_CODE_AGENT_DIR=${LUMEN_CODE_AGENT_DIR:-$TEST_ROOT/code-agent}
  export LUMEN_PHOTO_BIN=${LUMEN_PHOTO_BIN:-$REPO/media-tools/.test-lumen-media}
  export LUMEN_SETUP_TOKEN=${LUMEN_SETUP_TOKEN:-$(random_hex 24)} LUMEN_SECRET_KEY=${LUMEN_SECRET_KEY:-$(random_hex 32)}
  export LUMEN_TEST_TASK_PAGE=1 ORT_DISABLE_TELEMETRY=1 PYTHONUNBUFFERED=1 QT_QPA_PLATFORM=offscreen
  # Debug builds keep whole async state machines on the thread stacks; the default 2 MiB overflows in the worker.
  export RUST_MIN_STACK=${RUST_MIN_STACK:-8388608}
  if [ -z "${LUMEN_CADDY_TEST_IMAGE+set}" ] && docker info >/dev/null 2>&1; then
    export LUMEN_CADDY_TEST_IMAGE=$CADDY_IMAGE
  fi
  local devices
  devices=$(stat -c %d "$TEST_ROOT" /dev/shm "$VOLUME_ROOT" | sort | uniq -d)
  if [ -n "$devices" ] || [ "$(stat -c %d /tmp)" = "$(stat -c %d /dev/shm)" ] \
    || [ "$(stat -c %d /tmp)" = "$(stat -c %d "$VOLUME_ROOT")" ]; then
    echo "LUMEN_TEST_ROOT, /dev/shm and LUMEN_TEST_VOLUME must be separate filesystems, /tmp another than the last two" >&2
    return 1
  fi
  if [ "$(df -Pk /dev/shm | awk 'NR == 2 { print $4 }')" -lt 1048576 ]; then
    echo "/dev/shm needs at least 1 GiB free (docker run --shm-size)" >&2
    return 1
  fi
  # One migration, copied per chunk: the roles it creates belong to the whole server.
  local template
  template=$(database 65534) || return 1
  LUMEN_DATABASE_URL=$template "$LUMEN_RUST_TOOL_BINARY" migrate >"$LOGS/migrate.log" 2>&1 || { cat "$LOGS/migrate.log"; return 1; }
  # Also the source of the tests' isolated databases (tests/conftest.py isolated_database).
  export TEMPLATE=${template##*/} LUMEN_TEST_TEMPLATE=${template##*/}
  export -f sql database chunk
  rm -f "$LOGS"/chunk-*
  local jobs=${LUMEN_TEST_JOBS:-$(nproc)} index count argument files=("${pytest_args[@]}")
  [ ${#files[@]} -gt 0 ] || files=(tests/test_*.py)
  for argument in "${files[@]}"; do [ -f "$argument" ] || files=(); done
  if [ ${#files[@]} -eq 0 ]; then
    count=1
    setsid bash -c 'chunk 0 "$@"' chunk "${pytest_args[@]}" &
    GROUPS_STARTED+=($!)
  else
    # Four chunks per process, largest files first: whichever process is free takes the next one.
    count=$((jobs * 4))
    [ "$count" -le ${#files[@]} ] || count=${#files[@]}
    # Some tests run "cargo test" themselves. Compiling then holds Cargo's lock for minutes, and every other test
    # waits for it at its first "cargo build": so the test programs are built before they start.
    ! grep -qE "['\"]cargo['\"], ?['\"]test['\"]" "${files[@]}" \
      || cargo test --locked --quiet --no-run --lib --bins --manifest-path rust/Cargo.toml || return 1
    ls -S "${files[@]}" | awk -v n="$count" -v dir="$TEST_ROOT" '{ print > (dir "/chunk-" (NR - 1) % n ".txt") }'
    for ((index = 0; index < count; index++)); do
      while [ "$(jobs -rp | wc -l)" -ge "$jobs" ]; do wait -n; done
      setsid bash -c 'chunk "$0" "@$1"' "$index" "$TEST_ROOT/chunk-$index.txt" &
      GROUPS_STARTED+=($!)
    done
  fi
  wait
  local failed=0 status
  for ((index = 0; index < count; index++)); do
    status=$(cat "$LOGS/chunk-$index.status" 2>/dev/null || echo missing)
    [ "$status" = 0 ] || { failed=1; echo "chunk $index: exit $status: $(tail -n 1 "$LOGS/chunk-$index.log" 2>/dev/null)"; }
  done
  grep -h -E '^(FAILED|ERROR) ' "$LOGS"/chunk-*.log | sort >"$LOGS/failures.txt"
  grep -h -E '^SKIPPED ' "$LOGS"/chunk-*.log | sort >"$LOGS/skipped.txt"
  "$PYTHON" -c 'import sys, glob, xml.etree.ElementTree as ET
total = dict(tests=0, failures=0, errors=0, skipped=0)
for path in glob.glob(sys.argv[1] + "/chunk-*.xml"):
    for suite in ET.parse(path).getroot().iter("testsuite"):
        for key in total: total[key] += int(suite.get(key, 0))
print("pytest: {tests} tests, {failures} failed, {errors} errors, {skipped} skipped".format(**total))' "$LOGS"
  [ ! -s "$LOGS/skipped.txt" ] || { echo "-- skipped"; cut -c1-220 "$LOGS/skipped.txt"; }
  [ ! -s "$LOGS/failures.txt" ] || { echo "-- failures"; cut -c1-300 "$LOGS/failures.txt"; }
  return "$failed"
}

main() {
  REPO=$(cd "$(dirname "$0")/.." && pwd)
  cd "$REPO" || exit 2
  export PYTHON=${PYTHON:-python3} CARGO_TARGET_DIR=${CARGO_TARGET_DIR:-$REPO/rust/target}
  local stages=() name
  pytest_args=()
  while [ $# -gt 0 ]; do
    case $1 in
      --) shift; pytest_args=("$@"); break ;;
      audit|fmt|clippy|build|cargo|chart|pytest) stages+=("$1") ;;
      *) echo "unknown stage: $1 (${STAGES[*]})" >&2; exit 2 ;;
    esac
    shift
  done
  [ ${#stages[@]} -gt 0 ] || stages=("${STAGES[@]:1}")
  [[ " ${stages[*]} " != *" pytest "* ]] || stages+=(build)

  export RUN TEST_ROOT OBJECTS_ROOT VOLUME_ROOT LOGS ADMIN_URL=
  RUN=$(random_hex 4)
  TEST_ROOT=$(mktemp -d "${LUMEN_TEST_ROOT:-${TMPDIR:-/tmp}}/lumen-server-gate.XXXXXX")
  OBJECTS_ROOT=$(mktemp -d /dev/shm/lumen-server-gate-objects.XXXXXX)
  VOLUME_ROOT=$(mktemp -d "${LUMEN_TEST_VOLUME:-/var/tmp}/lumen-gate.XXXXXX")
  LOGS=${LUMEN_TEST_LOGS:-$TEST_ROOT/logs}
  mkdir -p "$LOGS"
  DB_CONTAINER= GROUPS_STARTED=()
  trap cleanup EXIT
  trap 'exit 130' INT TERM
  seal_environment || { echo "the sealed test environment could not be created below $TEST_ROOT" >&2; exit 2; }

  local -A took=() status=()
  local ran=() start code=0
  for name in "${STAGES[@]}"; do
    [[ " ${stages[*]} " == *" $name "* ]] || continue
    ran+=("$name")
    echo "== $name"
    start=$SECONDS
    if { [ "$name" = cargo ] || [ "$name" = pytest ]; } && [ -z "$ADMIN_URL" ] && ! start_database; then
      status[$name]=1
    else
      "run_$name"
      status[$name]=$?
    fi
    took[$name]=$((SECONDS - start))
    [ "${status[$name]}" -eq 0 ] || echo "== $name failed"
    # Nothing after a failed build can run: every test would only try to build again, until its time is up.
    [ "$name" != build ] || [ "${status[$name]}" -eq 0 ] || break
  done
  echo "== summary"
  for name in "${ran[@]}"; do
    printf '%-7s %-6s %6ss\n' "$name" "$([ "${status[$name]}" -eq 0 ] && echo ok || echo FAILED)" "${took[$name]}"
    [ "${status[$name]}" -eq 0 ] || code=1
  done
  return $code
}

# One line: bash has read the whole script before main runs, so editing it meanwhile is safe.
main "$@"; exit $?
