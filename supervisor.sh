#!/usr/bin/env bash
# Summit Grid Capital supervisor: keep live_bot.py running until the race deadline.
# Hard requirements from the environment: CT_API_KEY, RACE_COMMIT8 (8 hex).
set -u
cd "$(dirname "$0")"

: "${CT_API_KEY:?CT_API_KEY required}"
: "${RACE_COMMIT8:?RACE_COMMIT8 required (8 hex of the submitted commit)}"
export CT_API_KEY RACE_COMMIT8
STATE_DIR="${STATE_DIR:-../summit-week02-state}"
export STATE_DIR
STOP_AT="${STOP_AT:-2027-01-04T21:40:00Z}"
export STOP_AT
mkdir -p "$STATE_DIR"
LOG="$STATE_DIR/supervisor.log"

# single-instance guard: never run two bots against the same state file
old_pid=$(cat "$STATE_DIR/bot.pid" 2>/dev/null || true)
if [ -n "${old_pid:-}" ] && kill -0 "$old_pid" 2>/dev/null; then
  echo "[$(date -u +%FT%TZ)] another bot ($old_pid) is alive; exiting" >> "$LOG"
  exit 0
fi

echo "[$(date -u +%FT%TZ)] supervisor start commit8=$RACE_COMMIT8" >> "$LOG"
while :; do
  now=$(date -u +%s)
  stop=$(python3 -c "import datetime;print(int(datetime.datetime.fromisoformat('$STOP_AT'.replace('Z','+00:00')).timestamp()))")
  if [ "$now" -ge "$stop" ]; then
    echo "[$(date -u +%FT%TZ)] deadline reached; supervisor exits" >> "$LOG"
    break
  fi
  caffeinate -is python3 live_bot.py >> "$STATE_DIR/bot.log" 2>&1 &
  bot_pid=$!
  echo "$bot_pid" > "$STATE_DIR/bot.pid"
  echo "[$(date -u +%FT%TZ)] bot started pid=$bot_pid" >> "$LOG"
  wait "$bot_pid"
  code=$?
  echo "[$(date -u +%FT%TZ)] bot exited code=$code; restart in 15s" >> "$LOG"
  sleep 15
done
