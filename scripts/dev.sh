#!/usr/bin/env bash
# Run the working copy of Sia, server and app, without touching the installed one: `make dev`.
#
#   - builds the macOS app from this checkout
#   - starts a server on its own port (18927) with its own data folder (/tmp/sia-dev), so the
#     installed server on port 8927 and its token, name and logs are left alone
#   - opens the dev app against it, in the foreground; quit it (menu-bar icon) or press Ctrl+C
#   - on the way out, stops the dev server and brings the installed app back if it was running
#
# The installed app is quit while this runs, because both would answer the Right Option key.
# Extra arguments go to the app, e.g. `scripts/dev.sh --snapshot /tmp/box.png`.
# Needs the project's environment: `conda activate sia && make install` (once).
# Settings: SIA_DEV_DIR (data folder), SIA_DEV_PORT, DEV_KEEP_INSTALLED=1 (do not quit the
# installed app).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

dir="${SIA_DEV_DIR:-/tmp/sia-dev}"
port="${SIA_DEV_PORT:-18927}"
export SIA_DATA_DIR="$dir" SIA_SERVER_PORT="$port" SIA_LOG_FILE="$dir/sia.log"
server_log="$dir/server.out"

fail() { echo "error: $*" >&2; exit 1; }

python -c "import sia" 2>/dev/null || fail "Sia is not installed in this Python. Run: conda activate sia && make install"
if curl -s -o /dev/null "http://127.0.0.1:$port/v1/health"; then
  fail "port $port is already in use (an earlier 'make dev'? run: SIA_DATA_DIR=$dir SIA_SERVER_PORT=$port python -m sia stop)"
fi
mkdir -p "$dir"

echo "==> building the app"
make app >/dev/null
app="app/build/Sia.app"

# The installed app, if running: remember where it lives, so it can be started again.
installed=""
if [ -z "${DEV_KEEP_INSTALLED:-}" ]; then
  for pid in $(pgrep -f "/Applications/Sia.app/Contents/MacOS" || true); do
    command_line=$(ps -o command= -p "$pid" 2>/dev/null || true)
    installed="${command_line%%/Contents/MacOS*}"
    [ -n "$installed" ] && kill "$pid" 2>/dev/null && echo "==> quit the installed app (it comes back afterwards)"
  done
fi

server_pid=""
cleanup() {
  trap - EXIT INT TERM
  if [ -n "$server_pid" ]; then
    echo "==> stopping the dev server"
    python -m sia stop >/dev/null 2>&1 || kill "$server_pid" 2>/dev/null || true
  fi
  if [ -n "$installed" ] && [ -d "$installed" ]; then
    echo "==> reopening the installed app"
    open "$installed" --args --background
  fi
}
trap cleanup EXIT INT TERM

echo "==> starting the dev server on port $port (the model takes about 15 s to load)"
python -m sia serve >"$server_log" 2>&1 &
server_pid=$!
for _ in $(seq 1 60); do
  curl -s -o /dev/null "http://127.0.0.1:$port/v1/health" && break
  kill -0 "$server_pid" 2>/dev/null || { cat "$server_log" >&2; fail "the dev server did not start"; }
  sleep 0.5
done
curl -s -o /dev/null "http://127.0.0.1:$port/v1/health" || fail "the dev server did not answer; see $server_log"

echo "==> opening the dev app (quit it from the menu-bar icon, or press Ctrl+C, to finish)"
echo "    server log: $dir/sia.log   app log: ~/Library/Logs/sia/app.log"
# Started through `open`, not by running the binary: a program started from a terminal is blamed by
# macOS for its permission requests, so the Speech Recognition prompt of "Record transcript" went to
# the terminal's app (VS Code has no usage text for it) and the app was killed on the spot.
app_path="$(cd "$app" && pwd)"
cleanup_app() { pkill -f "$app_path/Contents/MacOS/Sia" 2>/dev/null || true; }
trap 'cleanup_app; cleanup' EXIT INT TERM
open -W -n --env SIA_DATA_DIR="$SIA_DATA_DIR" --env SIA_SERVER_PORT="$SIA_SERVER_PORT" \
  --env SIA_LOG_FILE="$SIA_LOG_FILE" "$app_path" --args "$@"
