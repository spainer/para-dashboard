#!/usr/bin/env bash
#
# smoke-image.sh — smoke-test a built dashboard image natively (issue #30).
#
#   scripts/smoke-image.sh IMAGE_REF     e.g. para-dashboard:candidate
#
# Runs the exact image twice on this machine's container runtime — the
# issue #12 release gate, against the image the release workflow is about
# to publish:
#
#   Phase 1, no Provider records (the startup default): delegates the
#     zero-Provider HTTP checks to verify-container.sh --url — the built
#     SPA and the versioned API on one port, the documented problem 404s,
#     and the empty-Provider entity stream.
#   Phase 2, restart with runtime configuration and a real read-only
#     fixture mount: the File Provider lists the fixture's PARA entities
#     and serves byte-exact downloads (nested paths included), and the
#     mount itself rejects writes from inside the container.
#
# The release workflow (.github/workflows/release.yml) publishes the
# candidate only when this exits 0. Every check reports; any failure
# exits nonzero. A failed run keeps its container and fixture for
# debugging; the next run removes them.
#
# Requirements: docker (a reachable daemon), curl, python3 (stdlib only,
# for the entity-stream assertions). Fixed port 8124 — occupied means
# fail, never re-pick (the same posture as dev.sh and verify-container.sh,
# whose own runs use 8123).

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

PORT=8124 # the fixed smoke port; never re-picked
BASE_URL="http://127.0.0.1:${PORT}"
CONTAINER="para-dashboard-smoke"
CANDIDATE=""

FAILURES=0
TMP_DIR=""
FIXTURE_DIR=""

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
die() { printf 'smoke-image: %s\n' "$1" >&2; exit 1; }

# ---- Container lifecycle ---------------------------------------------------------

require_runtime() {
  command -v docker >/dev/null 2>&1 || die "docker is required (the smoke test runs the real image)"
  docker info >/dev/null 2>&1 || die "the docker daemon is not reachable"
  command -v curl >/dev/null 2>&1 || die "curl is required"
  command -v python3 >/dev/null 2>&1 || die "python3 is required (the entity-stream assertions)"
}

check_port_free() {
  if (exec 3<>"/dev/tcp/127.0.0.1/${PORT}") 2>/dev/null; then
    die "port ${PORT} is already in use; this script never picks another port"
  fi
}

# start_container [PROVIDERS_JSON]: (re)start the candidate on the fixed
# port. With a Provider record, the fixture tree is mounted read-only at
# /srv/para — the deployment shape the README documents.
start_container() {
  local providers_json="${1:-}"
  local run_args=(
    -d --name "$CONTAINER"
    -p "127.0.0.1:${PORT}:8000"
  )
  if [ -n "$providers_json" ]; then
    run_args+=(
      -v "${FIXTURE_DIR}:/srv/para:ro"
      -e "PARA_PROVIDERS=${providers_json}"
    )
  fi
  # A leftover from a failed run is removed here, never by hand.
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  docker run "${run_args[@]}" "$CANDIDATE" >/dev/null

  local deadline=$((SECONDS + 60))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if curl -sf -o /dev/null "$BASE_URL/"; then
      return 0
    fi
    if [ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" != "true" ]; then
      printf 'The container exited during startup. Logs:\n' >&2
      docker logs "$CONTAINER" >&2 || true
      exit 1
    fi
    sleep 0.5
  done
  printf 'The container did not become ready within 60s. Logs:\n' >&2
  docker logs "$CONTAINER" >&2 || true
  exit 1
}

stop_container() {
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
}

# ---- Phase 2 fixture (the same shape verify-container.sh verifies) ----------------

make_fixture() {
  FIXTURE_DIR="$(mktemp -d)"
  mkdir -p "$FIXTURE_DIR/Projects/Website/design" \
    "$FIXTURE_DIR/Areas/Health" \
    "$FIXTURE_DIR/Resources" \
    "$FIXTURE_DIR/Archives"
  printf 'Website brief\n' >"$FIXTURE_DIR/Projects/Website/brief.md"
  printf 'Design mock\n' >"$FIXTURE_DIR/Projects/Website/design/mock.md"
  # mktemp's top directory is 0700 and a bind mount keeps the host's mode:
  # the container reads the fixture as its non-root user (uid 10001), which
  # 0700 denies — the File Provider's read fails with EACCES on traversal.
  # The fixture is throwaway data, so make it world-readable (directories
  # traversable, files readable) regardless of the host umask. The :ro
  # mount still rejects every write.
  chmod -R a+rX "$FIXTURE_DIR"
}

fixture_fingerprint() {
  find "$FIXTURE_DIR" -type f | LC_ALL=C sort | while IFS= read -r file; do
    printf '%s\n' "${file#"$FIXTURE_DIR"/}"
    cat "$file"
  done | cksum
}

# ---- Phase 2 checks (issue #12: runtime configuration + read-only mount) ----------

fixture_smoke_checks() {
  local fingerprint_before="$1"

  fetch "${BASE_URL}/"
  if [ "$R_STATUS" = "200" ]; then
    pass "GET / still serves the app shell with a Provider configured (200)"
  else
    fail "GET / -> ${R_STATUS}, want 200"
  fi
  case "$R_TYPE" in
    text/html*) pass "GET / content-type ${R_TYPE}" ;;
    *) fail "GET / content-type '${R_TYPE}', want text/html" ;;
  esac
  if [ "$R_CACHE" = "no-store" ]; then
    pass "GET / cache-control no-store"
  else
    fail "GET / cache-control '${R_CACHE}', want no-store"
  fi
  if printf '%s' "$R_BODY" | grep -q '<div id="app"'; then
    pass "GET / body is the built shell"
  else
    fail "GET / body lacks the app shell markup"
  fi

  # The entity stream lists the fixture's entities through the File plugin.
  local stream="$TMP_DIR/entities.ndjson"
  curl -s -o "$stream" "${BASE_URL}/api/v1/entities" || true
  cat >"$TMP_DIR/check_entities.py" <<'PYEOF'
"""Assert the fixture entity stream (issue #30 image smoke test)."""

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
  if python3 "$TMP_DIR/check_entities.py" "$stream" 2>&1; then
    pass "entities stream lists the fixture's PARA entities"
  else
    fail "entities stream does not match the fixture (see output above)"
  fi

  # Downloads stream the exact bytes of the fixture's files.
  local download status disposition
  download="$TMP_DIR/brief.md"
  status="$(curl -s -o "$download" -D "$TMP_DIR/dl-headers" -w '%{http_code}' \
    "${BASE_URL}/api/v1/projects/website/files/para-files/brief.md" || true)"
  disposition="$(sed -n 's/^[Cc]ontent-[Dd]isposition:[[:space:]]*//Ip' "$TMP_DIR/dl-headers" | tr -d '\r' | head -1)"
  if [ "$status" = "200" ]; then
    pass "GET .../projects/website/files/.../brief.md -> 200"
  else
    fail "file download -> ${status}, want 200"
  fi
  if cmp -s "$download" "$FIXTURE_DIR/Projects/Website/brief.md"; then
    pass "downloaded brief.md matches the fixture bytes"
  else
    fail "downloaded brief.md differs from the fixture"
  fi
  case "$disposition" in
    attachment*) pass "download is an attachment (${disposition%%;*})" ;;
    *) fail "download content-disposition '${disposition}', want attachment" ;;
  esac

  download="$TMP_DIR/mock.md"
  status="$(curl -s -o "$download" -w '%{http_code}' \
    "${BASE_URL}/api/v1/projects/website/files/para-files/design/mock.md" || true)"
  if [ "$status" = "200" ] && cmp -s "$download" "$FIXTURE_DIR/Projects/Website/design/mock.md"; then
    pass "nested download (design/mock.md) matches the fixture bytes"
  else
    fail "nested download -> ${status} or wrong bytes"
  fi

  # The mount is read-only: a write from inside the container fails. Unlike
  # the native verification, the real `:ro` bind mount is available here —
  # this is the image-level read-only check the container enforces in
  # deployment.
  if docker exec "$CONTAINER" touch /srv/para/smoke-probe.txt 2>/dev/null; then
    fail "the container wrote into the read-only mount"
    rm -f "$FIXTURE_DIR/smoke-probe.txt"
  else
    pass "the read-only mount rejects writes from inside the container"
  fi

  # The reads went to the mounted tree: nothing was written back.
  local fingerprint_after
  fingerprint_after="$(fixture_fingerprint)"
  if [ "$fingerprint_after" = "$fingerprint_before" ]; then
    pass "the fixture tree is untouched after the reads"
  else
    fail "the fixture tree changed during the reads"
  fi
}

cleanup() {
  local status=$?
  if [ "$status" -eq 0 ]; then
    stop_container
    if [ -n "$FIXTURE_DIR" ]; then
      rm -rf "$FIXTURE_DIR"
    fi
    if [ -n "$TMP_DIR" ]; then
      rm -rf "$TMP_DIR"
    fi
  else
    # Keep the artifacts of a failed run for debugging; the next run
    # removes them (start_container force-removes the container).
    printf 'smoke-image: failed run; container "%s" kept for debugging (docker logs %s)\n' \
      "$CONTAINER" "$CONTAINER" >&2
    if [ -n "$FIXTURE_DIR" ]; then
      printf 'smoke-image: fixture kept at %s\n' "$FIXTURE_DIR" >&2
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
  --help | -h)
    usage
    exit 0
    ;;
  "")
    usage >&2
    die "IMAGE_REF is required (try --help)"
    ;;
  *)
    CANDIDATE="$1"
    shift
    [ $# -eq 0 ] || die "unexpected argument: $1"
    ;;
esac

require_runtime
check_port_free
TMP_DIR="$(mktemp -d)"

printf 'Smoke-testing %s on this machine (port %s).\n' "$CANDIDATE" "$PORT"

# Phase 1: the image with no Provider records — the startup default.
printf -- '--- Phase 1: no Providers (startup default) ---\n'
start_container ""
if ! "$REPO_ROOT/scripts/verify-container.sh" --url "$BASE_URL"; then
  die "the zero-Provider checks failed against the image (output above)"
fi
stop_container

# Phase 2: restart with runtime configuration and the read-only fixture.
printf -- '--- Phase 2: runtime configuration + read-only fixture mount ---\n'
make_fixture
FINGERPRINT_BEFORE="$(fixture_fingerprint)"
start_container \
  '[{"id":"para-files","displayName":"PARA Files","plugin":"file","settings":{"root":"/srv/para"}}]'
fixture_smoke_checks "$FINGERPRINT_BEFORE"

if [ "$FAILURES" -eq 0 ]; then
  printf '\nVERIFIED: all checks passed.\n'
else
  printf '\nFAILED: %s check(s) failed.\n' "$FAILURES" >&2
  exit 1
fi
