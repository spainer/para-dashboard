#!/usr/bin/env bash
#
# verify-container.sh — verify the container build natively (issue #29).
#
#   scripts/verify-container.sh               full verification: build + checks
#   scripts/verify-container.sh --url URL     smoke an already-running dashboard
#
# The full run replicates the Dockerfile's stages on this machine — the
# native linux/arm64 candidate, no container runtime required — and
# verifies the issue #29 acceptance criteria against the exact artifacts
# the image carries:
#
#   1. the candidate with no active Providers by default: the built SPA and
#      the versioned API served on one port, unknown API paths returning
#      the documented problem 404 (ADR 0001), SPA routes and built assets
#      served by the app itself;
#   2. a File fixture read from a read-only mount: the app lists the
#      fixture's entities and downloads files byte-for-byte, leaving the
#      tree untouched. A real bind mount needs CAP_SYS_ADMIN, unavailable
#      in unprivileged environments, so the fixture tree is write-protected
#      instead; the container enforces the same read-only property with the
#      mount's `:ro` flag.
#
# The --url run executes the same zero-Provider HTTP checks against a
# running dashboard — the check the release workflow (issue #30) reuses
# against the built image. It never builds or starts anything.
#
# Requirements: node + npm (frontend build), uv 0.12.9 (the Dockerfile's
# pin; preflight enforces it), curl. The venv builds on Python 3.14, the
# image's interpreter.
# The full run never touches the development backend/.venv: it builds a
# throwaway backend/.container-venv and removes it on success (on failure it
# is kept, with the server log, for debugging).
#
# Like dev.sh: a fixed port, never another one; every check reports; any
# failure exits nonzero.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PORT=8123 # the fixed verification port; occupied means fail, never re-pick
BASE_URL="http://127.0.0.1:${PORT}"
VENV_DIR="${REPO_ROOT}/backend/.container-venv"
# The Dockerfile's pins: uv resolves the lock, the image ships Python 3.14.
# The native build mirrors both, so the verified environment is the one the
# image carries (preflight enforces the uv pin; build_python the Python).
UV_PIN="0.12.9"
PYTHON_PIN="3.14"

MODE="full"
SERVER_PID=""
SERVER_LOG=""
TMP_DIR=""
FIXTURE_DIR=""
FAILURES=0

# fetch URL: one request, results in R_STATUS / R_TYPE / R_CACHE / R_BODY.
fetch() {
  local url="$1" hdrs body
  hdrs="$(mktemp)"
  body="$(mktemp)"
  # || true: an unreachable server is a failed check (status 000), not an
  # aborted script (set -e).
  R_STATUS="$(curl -s -o "$body" -D "$hdrs" -w '%{http_code}' "$url" || true)"
  R_BODY="$(cat "$body")"
  R_TYPE="$(sed -n 's/^[Cc]ontent-[Tt]ype:[[:space:]]*//Ip' "$hdrs" | tr -d '\r' | head -1)"
  R_CACHE="$(sed -n 's/^[Cc]ache-[Cc]ontrol:[[:space:]]*//Ip' "$hdrs" | tr -d '\r' | head -1)"
  rm -f "$hdrs" "$body"
}

pass() { printf '  PASS  %s\n' "$1"; }
fail() { printf '  FAIL  %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
skip() { printf '  SKIP  %s\n' "$1"; }
die() { printf 'verify-container: %s\n' "$1" >&2; exit 1; }

# ---- The zero-Provider HTTP checks (issue #29, acceptance criterion 1) -----------

zero_provider_checks() {
  local base="$1"
  printf 'HTTP checks against %s (no Providers configured):\n' "$base"

  fetch "${base}/"
  if [ "$R_STATUS" = "200" ]; then pass "GET / serves the app shell (200)"; else fail "GET / -> ${R_STATUS}, want 200"; fi
  case "$R_TYPE" in text/html*) pass "GET / content-type ${R_TYPE}" ;; *) fail "GET / content-type '${R_TYPE}', want text/html" ;; esac
  if printf '%s' "$R_BODY" | grep -q '<div id="app"'; then pass "GET / body is the built shell"; else fail "GET / body lacks the app shell markup"; fi
  if [ "$R_CACHE" = "no-store" ]; then pass "GET / cache-control no-store"; else fail "GET / cache-control '${R_CACHE}', want no-store"; fi
  local index_body="$R_BODY"

  fetch "${base}/projects"
  if [ "$R_STATUS" = "200" ] && [ "$R_BODY" = "$index_body" ]; then pass "GET /projects falls back to the app shell"; else fail "GET /projects -> ${R_STATUS}, want the shell"; fi

  # The API prefix matches exactly: /apiary is an application route (README).
  fetch "${base}/apiary"
  if [ "$R_STATUS" = "200" ] && [ "$R_BODY" = "$index_body" ]; then pass "GET /apiary stays with the SPA"; else fail "GET /apiary -> ${R_STATUS}, want the shell"; fi

  # Unknown API paths keep the documented problem 404 (ADR 0001).
  fetch "${base}/api/v1/nope"
  if [ "$R_STATUS" = "404" ]; then pass "GET /api/v1/nope -> 404"; else fail "GET /api/v1/nope -> ${R_STATUS}, want 404"; fi
  case "$R_TYPE" in application/problem+json*) pass "API 404 content-type ${R_TYPE}" ;; *) fail "API 404 content-type '${R_TYPE}', want application/problem+json" ;; esac
  if printf '%s' "$R_BODY" | grep -q '"code":"route_not_found"'; then pass "API 404 code route_not_found"; else fail "API 404 body lacks route_not_found"; fi
  if [ "$R_CACHE" = "no-store" ]; then pass "API 404 cache-control no-store"; else fail "API 404 cache-control '${R_CACHE}', want no-store"; fi

  # The versioned API on the same port: the documented zero-Provider pair.
  fetch "${base}/api/v1/entities"
  if [ "$R_STATUS" = "200" ]; then pass "GET /api/v1/entities -> 200"; else fail "GET /api/v1/entities -> ${R_STATUS}, want 200"; fi
  case "$R_TYPE" in application/x-ndjson*) pass "entities content-type ${R_TYPE}" ;; *) fail "entities content-type '${R_TYPE}', want application/x-ndjson" ;; esac
  if [ "$R_CACHE" = "no-store" ]; then pass "entities cache-control no-store"; else fail "entities cache-control '${R_CACHE}', want no-store"; fi
  local first last line_count
  first="$(printf '%s\n' "$R_BODY" | head -1)"
  last="$(printf '%s\n' "$R_BODY" | tail -1)"
  line_count="$(printf '%s\n' "$R_BODY" | grep -c . || true)"
  if [ "$first" = '{"type":"start","providers":[]}' ]; then pass "entities start line lists no Providers"; else fail "entities start line '${first}', want the empty-Providers start"; fi
  if [ "$last" = '{"type":"end","status":"success"}' ]; then pass "entities end line is success"; else fail "entities end line '${last}', want success"; fi
  if [ "$line_count" = "2" ]; then pass "entities stream is exactly the zero-Provider pair"; else fail "entities stream has ${line_count} lines, want 2"; fi

  # A built asset, addressed exactly as the served shell references it.
  local asset
  asset="$(printf '%s' "$index_body" | grep -o 'assets/[^"]*\.js' | head -1)"
  if [ -n "$asset" ]; then
    fetch "${base}/${asset}"
    if [ "$R_STATUS" = "200" ] && [ -n "$R_BODY" ]; then pass "GET /${asset} serves the built asset"; else fail "GET /${asset} -> ${R_STATUS}, want the asset bytes"; fi
    case "$R_TYPE" in text/javascript*|application/javascript*) pass "asset content-type ${R_TYPE}" ;; *) fail "asset content-type '${R_TYPE}', want a JavaScript type" ;; esac
  else
    fail "the served shell references no JS asset"
  fi

  # Route priority regression: the framework's static schema routes survive
  # the SPA catch-all.
  fetch "${base}/schema/openapi.json"
  if [ "$R_STATUS" = "200" ]; then pass "GET /schema/openapi.json still resolves"; else fail "GET /schema/openapi.json -> ${R_STATUS}, want 200"; fi
}

# ---- The File fixture checks (issue #29, acceptance criterion 2) ------------------

fixture_fingerprint() {
  find "$FIXTURE_DIR" -type f | LC_ALL=C sort | while IFS= read -r file; do
    printf '%s\n' "${file#"$FIXTURE_DIR"/}"
    cat "$file"
  done | cksum
}

fixture_checks() {
  local base="$1"
  printf 'HTTP checks against %s (File provider, read-only fixture):\n' "$base"

  local fingerprint_before="$2"

  # The entity stream lists the fixture's entities through the plugin.
  local stream="$TMP_DIR/entities.ndjson"
  curl -s -o "$stream" "${base}/api/v1/entities" || true
  cat >"$TMP_DIR/check_entities.py" <<'PYEOF'
"""Assert the fixture entity stream (issue #29 verification)."""

import json
import sys

lines = [
    json.loads(line)
    for line in open(sys.argv[1], encoding="utf-8")
    if line.strip()
]
assert lines, "empty stream"
start = lines[0]
assert start["type"] == "start", start
assert [p["id"] for p in start["providers"]] == ["para-files"], start
results = [line for line in lines if line["type"] == "provider"]
assert len(results) == 1, results
result = results[0]
assert result["providerId"] == "para-files", result
assert result["status"] == "success", result
assert result["errors"] == [], result
entities = {(e["category"], e["entityRef"]) for e in result["entities"]}
assert entities == {("projects", "website"), ("areas", "health")}, entities
assert lines[-1] == {"type": "end", "status": "success"}, lines[-1]
assert len(lines) == 3, lines
PYEOF
  if "$VENV_DIR/bin/python" "$TMP_DIR/check_entities.py" "$stream"; then
    pass "entities stream lists the fixture's PARA entities"
  else
    fail "entities stream does not match the fixture (see output above)"
  fi

  # Downloads stream the exact bytes of the fixture's files.
  local download status disposition
  download="$TMP_DIR/brief.md"
  status="$(curl -s -o "$download" -D "$TMP_DIR/dl-headers" -w '%{http_code}' \
    "${base}/api/v1/projects/website/files/para-files/brief.md" || true)"
  disposition="$(sed -n 's/^[Cc]ontent-[Dd]isposition:[[:space:]]*//Ip' "$TMP_DIR/dl-headers" | tr -d '\r' | head -1)"
  if [ "$status" = "200" ]; then pass "GET .../projects/website/files/.../brief.md -> 200"; else fail "file download -> ${status}, want 200"; fi
  if cmp -s "$download" "$FIXTURE_DIR/Projects/Website/brief.md"; then
    pass "downloaded brief.md matches the fixture bytes"
  else
    fail "downloaded brief.md differs from the fixture"
  fi
  case "$disposition" in attachment*) pass "download is an attachment (${disposition%%;*})" ;; *) fail "download content-disposition '${disposition}', want attachment" ;; esac

  download="$TMP_DIR/mock.md"
  status="$(curl -s -o "$download" -w '%{http_code}' \
    "${base}/api/v1/projects/website/files/para-files/design/mock.md" || true)"
  if [ "$status" = "200" ] && cmp -s "$download" "$FIXTURE_DIR/Projects/Website/design/mock.md"; then
    pass "nested download (design/mock.md) matches the fixture bytes"
  else
    fail "nested download -> ${status} or wrong bytes"
  fi

  # The read went to a read-only tree: nothing was written back, and (when
  # not root) the tree itself rejects writes. As root, chmod cannot block
  # writes — the container's `:ro` mount is what enforces it there.
  local fingerprint_after
  fingerprint_after="$(fixture_fingerprint)"
  if [ "$fingerprint_after" = "$fingerprint_before" ]; then
    pass "the fixture tree is untouched after the reads"
  else
    fail "the fixture tree changed during the reads"
  fi
  if [ "$(id -u)" -ne 0 ]; then
    if touch "$FIXTURE_DIR/Projects/Website/new-file.txt" 2>/dev/null; then
      fail "the fixture tree accepted a write"
      rm -f "$FIXTURE_DIR/Projects/Website/new-file.txt"
    else
      pass "the fixture tree rejects writes"
    fi
  else
    skip "write probe (running as root; the container's :ro mount enforces read-only)"
  fi
}

# ---- Build steps mirroring the Dockerfile ----------------------------------------

preflight() {
  local arch
  arch="$(uname -m)"
  case "$arch" in
    aarch64 | arm64) printf 'Architecture %s: verifying the native linux/arm64 candidate.\n' "$arch" ;;
    *) printf 'WARNING: architecture %s — the build steps are verified, but this is not the native linux/arm64 candidate (issue #29).\n' "$arch" ;;
  esac
  command -v npm >/dev/null 2>&1 || die "npm is required (frontend build)"
  command -v uv >/dev/null 2>&1 || die "uv is required (Python environment)"
  command -v curl >/dev/null 2>&1 || die "curl is required"
  # The Dockerfile pins uv==${UV_PIN}; a different uv could resolve the lock
  # differently, so the native build must run the pinned one.
  local uv_version
  uv_version="$(uv --version | awk '{print $2}')"
  if [ "$uv_version" != "$UV_PIN" ]; then
    die "uv ${uv_version} found, but the Dockerfile pins uv ${UV_PIN}; install it (pip install uv==${UV_PIN}) or bump both pins together"
  fi
}

build_web() {
  printf 'Building the frontend (npm ci && npm run build), as the Dockerfile does...\n'
  (cd "$REPO_ROOT/frontend" && npm ci && npm run build)
}

build_python() {
  printf 'Building the Python environment (uv, as the Dockerfile runtime stage)...\n'
  rm -rf "$VENV_DIR"
  # --python mirrors the image's interpreter (python:3.14-slim-bookworm);
  # backend/.python-version pins the same, but pinning here keeps the native
  # build honest even if that file drifts. --frozen mirrors the Dockerfile:
  # install strictly from the committed lock, never re-resolve — a stale
  # lock fails here instead of diverging from what the image builds.
  UV_PROJECT_ENVIRONMENT="$VENV_DIR" \
    uv sync --project "$REPO_ROOT/backend" --python "$PYTHON_PIN" \
      --no-dev --no-editable --frozen
  uv pip install --python "$VENV_DIR/bin/python" \
    "$REPO_ROOT/providers/file" \
    "$REPO_ROOT/providers/markdown"
}

# The runtime stage copies the venv to the exact path it was built at
# (/opt/venv) so the console scripts' shebangs stay valid; the native mirror
# runs the venv where it was built. These checks verify that property — and
# the pinned interpreter — on the built environment itself.
build_artifact_checks() {
  printf 'Build artifact checks (mirroring the runtime stage):\n'

  local py_version
  py_version="$("$VENV_DIR/bin/python" --version 2>&1)"
  case "$py_version" in
    "Python ${PYTHON_PIN}."*) pass "the venv interpreter is ${py_version} (the image's ${PYTHON_PIN})" ;;
    *) fail "the venv interpreter is '${py_version}', want Python ${PYTHON_PIN}.*" ;;
  esac

  local shebang
  shebang="$(head -1 "$VENV_DIR/bin/uvicorn")"
  if [ "$shebang" = "#!${VENV_DIR}/bin/python" ]; then
    pass "the venv's uvicorn shebang resolves inside the venv"
  else
    fail "uvicorn shebang '${shebang}', want '#!${VENV_DIR}/bin/python'"
  fi
}

start_server() {
  local providers_json="${1:-}"
  local env_args=(
    -u PARA_PROVIDERS -u PARA_PROVIDER_TIMEOUT_SECONDS
    "PARA_WEB_DIST=${REPO_ROOT}/frontend/dist"
  )
  if [ -n "$providers_json" ]; then
    env_args+=("PARA_PROVIDERS=${providers_json}")
  fi
  : >"$SERVER_LOG"
  env "${env_args[@]}" "$VENV_DIR/bin/uvicorn" para_dashboard.app:create_app \
    --factory --host 127.0.0.1 --port "$PORT" >>"$SERVER_LOG" 2>&1 &
  SERVER_PID=$!
  local deadline=$((SECONDS + 60))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if curl -sf -o /dev/null "$BASE_URL/"; then
      return 0
    fi
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      printf 'The server exited during startup. Log:\n' >&2
      tail -20 "$SERVER_LOG" >&2
      exit 1
    fi
    sleep 0.5
  done
  printf 'The server did not become ready within 60s. Log:\n' >&2
  tail -20 "$SERVER_LOG" >&2
  exit 1
}

stop_server() {
  if [ -n "$SERVER_PID" ]; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
    SERVER_PID=""
  fi
}

check_port_free() {
  if (exec 3<>"/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null; then
    die "port ${PORT} is already in use; this script never picks another port"
  fi
}

make_read_only_fixture() {
  FIXTURE_DIR="$(mktemp -d)"
  mkdir -p "$FIXTURE_DIR/Projects/Website/design" \
    "$FIXTURE_DIR/Areas/Health" \
    "$FIXTURE_DIR/Resources" \
    "$FIXTURE_DIR/Archives"
  printf 'Website brief\n' >"$FIXTURE_DIR/Projects/Website/brief.md"
  printf 'Design mock\n' >"$FIXTURE_DIR/Projects/Website/design/mock.md"
  chmod -R a-w "$FIXTURE_DIR"
}

cleanup() {
  local status=$?
  stop_server
  if [ -n "$FIXTURE_DIR" ]; then
    chmod -R u+w "$FIXTURE_DIR" 2>/dev/null || true
    rm -rf "$FIXTURE_DIR"
  fi
  if [ "$status" -eq 0 ]; then
    if [ -n "$TMP_DIR" ]; then
      rm -rf "$TMP_DIR"
    fi
    if [ "$MODE" = "full" ]; then
      rm -rf "$VENV_DIR"
    fi
  else
    # Keep the artifacts of a failed run for debugging.
    if [ -n "$SERVER_LOG" ]; then
      printf 'Server log kept at %s\n' "$SERVER_LOG"
    fi
    if [ "$MODE" = "full" ]; then
      printf 'Python environment kept at %s\n' "$VENV_DIR"
    fi
  fi
  return "$status"
}
trap cleanup EXIT

usage() {
  # The script's own header comment, up to the first line that is not a
  # comment — robust to header edits (no hardcoded line range to drift).
  awk 'NR > 1 { if (/^#/) { sub(/^# ?/, ""); print } else exit }' \
    "${BASH_SOURCE[0]}"
}

# ---- Entry point -------------------------------------------------------------------

case "${1:-}" in
  --url)
    [ $# -ge 2 ] && [ -n "${2:-}" ] || die "--url needs a base URL"
    MODE="url"
    BASE_URL="${2%/}"
    shift 2
    [ $# -eq 0 ] || die "unexpected argument: $1"
    command -v curl >/dev/null 2>&1 || die "curl is required"
    TMP_DIR="$(mktemp -d)"
    zero_provider_checks "$BASE_URL"
    ;;
  --help | -h)
    usage
    exit 0
    ;;
  "")
    preflight
    check_port_free
    TMP_DIR="$(mktemp -d)"
    SERVER_LOG="$TMP_DIR/server.log"
    build_web
    build_python
    build_artifact_checks

    # Phase 1: the candidate with no active Providers (the default).
    printf '\n--- Phase 1: no Providers (startup default) ---\n'
    start_server ""
    zero_provider_checks "$BASE_URL"
    stop_server

    # Phase 2: a File fixture read from the read-only tree.
    printf '\n--- Phase 2: File fixture from a read-only tree ---\n'
    make_read_only_fixture
    if [ "$(id -u)" -ne 0 ]; then
      # Precondition: the write-protected tree really rejects writes.
      if touch "$FIXTURE_DIR/Projects/Website/new-file.txt" 2>/dev/null; then
        die "the fixture tree must reject writes before the run"
      fi
    fi
    FINGERPRINT_BEFORE="$(fixture_fingerprint)"
    start_server \
      "[{\"id\":\"para-files\",\"displayName\":\"PARA Files\",\"plugin\":\"file\",\"settings\":{\"root\":\"${FIXTURE_DIR}\"}}]"
    fixture_checks "$BASE_URL" "$FINGERPRINT_BEFORE"
    stop_server
    ;;
  *)
    die "unknown argument: $1 (try --help)"
    ;;
esac

if [ "$FAILURES" -eq 0 ]; then
  printf '\nVERIFIED: all checks passed.\n'
else
  printf '\nFAILED: %s check(s) failed.\n' "$FAILURES" >&2
  exit 1
fi
