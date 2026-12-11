#!/usr/bin/env bash
#
# dev.sh — start the whole development stack with one command (issue #20).
#
#   ./dev.sh        start backend + frontend; Ctrl-C stops both
#
# Starts the Litestar backend on 127.0.0.1:8000 and the Vite frontend on
# localhost:5173, and supervises them as one unit. The contract (wayfinder
# #13, resolving #17):
#
# - Fixed ports. If either port is already occupied the launcher fails
#   before starting anything: it never picks another port and never stops
#   the existing listener.
# - If either service fails to start or exits unexpectedly, the launcher
#   reports which one, brings down the other service's whole process tree,
#   and exits nonzero.
# - Ctrl-C, SIGTERM, SIGHUP, and OpenChamber's Stop clean up both process
#   trees and release both ports, then exit zero.
# - Both services run in this script's process group, so a signal to the
#   group reaches them directly even if this script's own handler is slow:
#   Ctrl-C sends SIGINT to the foreground process group, and OpenChamber's
#   Stop does the same, escalating to SIGKILL on the group if needed.
# - Every service process is a direct child or descendant of this script
#   and is signalled as a whole tree, so nothing is ever orphaned (the
#   failure mode that leaked a live Vite in earlier launchers; see
#   docs/research/mileage-development-and-release.md on the
#   research/mileage-development-and-release branch).
# - Vite runs as a direct child so this script reaps it promptly when it
#   dies: an unreaped zombie PID would otherwise make Vite's command lock
#   report a "running" dev server forever on systems whose PID 1 does not
#   reap (as in some containers), blocking every later start.

set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

FRONTEND_PORT=5173
BACKEND_PORT=8000
# The first `uv run` may create the virtualenv and install dependencies.
STARTUP_TIMEOUT_SECONDS=120
POLL_SECONDS=0.5
GRACE_SECONDS=3

BACKEND_PID=""
FRONTEND_PID=""
CLEANING_UP=0

log() { printf '%s\n' "$*"; }
fail() { printf 'dev.sh: %s\n' "$*" >&2; }

# True when something accepts connections on the port (IPv4 and IPv6
# loopback). Uses bash's /dev/tcp so no external tool is needed.
port_busy() {
  local host
  for host in 127.0.0.1 ::1; do
    (exec 3<>"/dev/tcp/$host/$1") 2>/dev/null && return 0
  done
  return 1
}

# True while the PID is a running, non-zombie process. A child that exited
# but has not been reaped yet shows as a zombie; treating it as gone lets
# the supervisor notice a dead service promptly.
alive() {
  [ -n "$1" ] || return 1
  kill -0 "$1" 2>/dev/null || return 1
  local state
  state="$(ps -o state= -p "$1" 2>/dev/null || true)"
  case "$state" in
    *Z*) return 1 ;;
  esac
  return 0
}

# Signal a process and every descendant, so wrapper processes (uv, npm)
# cannot orphan their children (uvicorn, vite). Deepest first.
signal_tree() {
  local signal="$1" pid="$2" child
  [ -n "$pid" ] || return 0
  for child in $(pgrep -P "$pid" 2>/dev/null || true); do
    signal_tree "$signal" "$child"
  done
  kill -"$signal" "$pid" 2>/dev/null || true
}

# Bring both service trees down: TERM, a bounded grace period for graceful
# shutdown, then KILL any survivors. Releases both ports either way.
stop_all() {
  local waited=0
  signal_tree TERM "$BACKEND_PID"
  signal_tree TERM "$FRONTEND_PID"
  while { alive "$BACKEND_PID" || alive "$FRONTEND_PID"; } && \
        [ "$waited" -lt $((GRACE_SECONDS * 10)) ]; do
    sleep 0.1
    waited=$((waited + 1))
  done
  signal_tree KILL "$BACKEND_PID"
  signal_tree KILL "$FRONTEND_PID"
  [ -n "$BACKEND_PID" ] && wait "$BACKEND_PID" 2>/dev/null
  [ -n "$FRONTEND_PID" ] && wait "$FRONTEND_PID" 2>/dev/null
  return 0
}

# Ctrl-C / SIGTERM / SIGHUP (including OpenChamber's Stop): an expected,
# clean shutdown, so exit 0. Further signals are ignored while the cleanup
# runs so it cannot be interrupted into leaving orphans.
on_shutdown_signal() {
  [ "$CLEANING_UP" -eq 1 ] && return
  CLEANING_UP=1
  trap '' INT TERM HUP
  log ""
  log "dev.sh: stopping both services..."
  stop_all
  log "dev.sh: services stopped; ports $FRONTEND_PORT and $BACKEND_PORT released."
  exit 0
}
trap on_shutdown_signal INT TERM HUP

# Safety net: an unexpected exit (e.g. a `set -u` violation) still tears
# the stack down instead of leaving services running.
trap '[ "$CLEANING_UP" -eq 1 ] || stop_all' EXIT

# Report a failure, stop the other service's tree, exit nonzero.
fail_exit() {
  CLEANING_UP=1
  log ""
  fail "$1"
  stop_all
  exit 1
}

# One supervision check. A service counts as down when its wrapper process
# is gone *or* its port stops accepting connections — the port check also
# catches a service that died while its wrapper (uv, npm) somehow lingered.
supervise() {
  local name="$1" pid="$2" port="$3" other="$4"
  if ! alive "$pid" || ! port_busy "$port"; then
    fail_exit "$name (port $port) exited unexpectedly; stopping the $other too"
  fi
}

# Wait until the port accepts connections, failing fast if the service dies
# on the way up (bad config, missing tool, occupied port race, ...).
wait_until_listening() {
  local port="$1" name="$2" pid="$3"
  local deadline=$((SECONDS + STARTUP_TIMEOUT_SECONDS))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if port_busy "$port"; then
      return 0
    fi
    if ! alive "$pid"; then
      fail_exit "$name failed to start on port $port; see its error output above"
    fi
    sleep "$POLL_SECONDS"
  done
  fail_exit "$name did not open port $port within ${STARTUP_TIMEOUT_SECONDS}s"
}

main() {
  command -v uv >/dev/null 2>&1 || {
    fail "uv is not on PATH; install it from https://docs.astral.sh/uv/"
    exit 1
  }
  command -v node >/dev/null 2>&1 || {
    fail "node is not on PATH; install Node.js as described in README.md"
    exit 1
  }
  # The backend installs itself on the first `uv run`; the frontend
  # dependencies need one explicit `npm ci` (README: "Frontend: install
  # and start"). Fail with that instruction instead of letting vite die
  # with a module-not-found error on a fresh clone.
  if [ ! -f "$ROOT_DIR/frontend/node_modules/vite/bin/vite.js" ]; then
    fail "frontend dependencies are not installed."
    fail "Run 'npm ci' in frontend/ once (see README.md), then run ./dev.sh again."
    exit 1
  fi

  local port
  for port in "$FRONTEND_PORT" "$BACKEND_PORT"; do
    if port_busy "$port"; then
      fail "port $port is already in use."
      fail "Stop whatever holds it and run ./dev.sh again."
      fail "(The launcher never switches ports and never stops another process.)"
      exit 1
    fi
  done

  # Default sample data for development (issue #22): two independent sample
  # Provider records whose normalized entity names overlap ("Travel"/"travel",
  # "Gym Membership"/"gym  membership"), so the browse UI has something to
  # merge and both category trees fill in. A deployment overrides this by
  # exporting PARA_PROVIDERS itself before running the launcher; Provider
  # configuration applies on restart (wayfinder #10).
  DEFAULT_PROVIDERS='[{"id":"alpha","displayName":"Alpha","plugin":"sample","settings":{"variant":"alpha"}},{"id":"beta","displayName":"Beta","plugin":"sample","settings":{"variant":"beta"}}]'
  export PARA_PROVIDERS="${PARA_PROVIDERS:-$DEFAULT_PROVIDERS}"

  log "dev.sh: starting backend  (uvicorn on 127.0.0.1:$BACKEND_PORT)"
  (cd "$ROOT_DIR/backend" && exec uv run uvicorn para_dashboard.app:create_app \
    --factory --host 127.0.0.1 --port "$BACKEND_PORT") &
  BACKEND_PID=$!

  log "dev.sh: starting frontend (vite on localhost:$FRONTEND_PORT)"
  # Direct node invocation (instead of `npm run dev`) keeps vite a direct
  # child that this script reaps on exit — see the header note about the
  # command lock and zombie PIDs. Equivalent to the package.json "dev"
  # script, which is exactly `vite`.
  (cd "$ROOT_DIR/frontend" && exec node node_modules/vite/bin/vite.js) &
  FRONTEND_PID=$!

  # Both services come up concurrently; the frontend address is what the
  # OpenChamber preview opens, so it is waited for and printed first.
  wait_until_listening "$FRONTEND_PORT" "frontend" "$FRONTEND_PID"
  wait_until_listening "$BACKEND_PORT" "backend" "$BACKEND_PID"

  log ""
  log "  Frontend   http://localhost:$FRONTEND_PORT   (OpenChamber preview opens here)"
  log "  Backend    http://127.0.0.1:$BACKEND_PORT    (API only; Vite proxies /api/* to it)"
  log ""
  log "  Press Ctrl-C to stop both services."
  log ""

  # Supervise: whichever service stops first takes the other down with it.
  while true; do
    supervise backend "$BACKEND_PID" "$BACKEND_PORT" frontend
    supervise frontend "$FRONTEND_PID" "$FRONTEND_PORT" backend
    sleep "$POLL_SECONDS"
  done
}

main
