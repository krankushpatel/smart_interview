#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "==================================================="
echo "  Smart Interview Platform - Daily Launcher"
echo "==================================================="

PY="$ROOT_DIR/backend/.venv/bin/python"
if [ ! -x "$PY" ]; then
  echo "[ERROR] backend/.venv not found. Please run ./setup_first_time.sh first!"
  exit 1
fi

if [ ! -d "$ROOT_DIR/frontend/node_modules" ]; then
  echo "[ERROR] frontend/node_modules not found. Please run ./setup_first_time.sh first!"
  exit 1
fi

# 1. Sync .env -> frontend/src/assets/env.js
echo "[1/4] Syncing .env to frontend..."
(
  cd "$ROOT_DIR/frontend"
  node scripts/sync-env.mjs
)

# 2. Seed default users silently if MongoDB is up
echo "[2/4] Checking MongoDB seed..."
(
  cd "$ROOT_DIR/backend"
  "$PY" -m app.seed
) || echo "[WARN] Seed skipped (ensure MongoDB is running)."

# 3. Read optional Ngrok config from .env (strip Windows CR if present)
get_env_val() {
  local key="$1"
  if [ -f "$ROOT_DIR/.env" ]; then
    grep -E "^${key}=" "$ROOT_DIR/.env" | head -n 1 | cut -d '=' -f 2- | tr -d '\r' || true
  fi
}

NGROK_DOMAIN="$(get_env_val NGROK_DOMAIN)"
NGROK_AUTHTOKEN="$(get_env_val NGROK_AUTHTOKEN)"

NGROK_BIN=""
if command -v ngrok >/dev/null 2>&1; then
  NGROK_BIN="$(command -v ngrok)"
elif [ -x "$ROOT_DIR/ngrok" ]; then
  NGROK_BIN="$ROOT_DIR/ngrok"
fi

NGROK_CMD=""
NGROK_HOST=""
if [ -n "$NGROK_DOMAIN" ] && [ -n "$NGROK_BIN" ]; then
  NGROK_HOST="${NGROK_DOMAIN#https://}"
  NGROK_HOST="${NGROK_HOST#http://}"
  NGROK_HOST="${NGROK_HOST%%/*}"
  if [ -n "$NGROK_AUTHTOKEN" ]; then
    cat > "$ROOT_DIR/ngrok.yml" <<EOF
version: "2"
authtoken: $NGROK_AUTHTOKEN
EOF
    NGROK_CMD="\"$NGROK_BIN\" http 1903 --config=\"$ROOT_DIR/ngrok.yml\" --url=\"$NGROK_HOST\""
  else
    NGROK_CMD="\"$NGROK_BIN\" http 1903 --url=\"$NGROK_HOST\""
  fi
fi

BACKEND_CMD="cd \"$ROOT_DIR/backend\" && \"$PY\" -m uvicorn app.main:app --host 0.0.0.0 --port 7500 --reload"
BOT_CMD="cd \"$ROOT_DIR/bot-worker\" && \"$PY\" -m uvicorn app.main:app --host 0.0.0.0 --port 7501 --reload"
FRONTEND_CMD="cd \"$ROOT_DIR/frontend\" && npm run dev"

# 4. Detect desktop terminal emulator so each service opens in its own visible window
TERM_APP=""
if [ -n "${DISPLAY:-}" ] || [ -n "${WAYLAND_DISPLAY:-}" ]; then
  for candidate in gnome-terminal xfce4-terminal konsole mate-terminal x-terminal-emulator xterm; do
    if command -v "$candidate" >/dev/null 2>&1; then
      TERM_APP="$candidate"
      break
    fi
  done
fi

launch_window() {
  local title="$1"
  local cmd="$2"
  local full_cmd="$cmd; echo ''; echo '[Process exited. Close this window or press Ctrl+C]'; exec bash"
  case "$TERM_APP" in
    gnome-terminal)
      gnome-terminal --title="$title" -- bash -c "$full_cmd" &
      ;;
    xfce4-terminal)
      xfce4-terminal --title="$title" -e "bash -c $(printf '%q' "$full_cmd")" &
      ;;
    konsole)
      konsole -e bash -c "$full_cmd" &
      ;;
    mate-terminal)
      mate-terminal --title="$title" -- bash -c "$full_cmd" &
      ;;
    x-terminal-emulator)
      x-terminal-emulator -T "$title" -e bash -c "$full_cmd" &
      ;;
    xterm)
      xterm -T "$title" -e bash -c "$full_cmd" &
      ;;
  esac
}

if [ -n "$TERM_APP" ]; then
  echo "[3/4] Opening separate terminal windows using $TERM_APP..."
  launch_window "Smart Interview - Backend 7500" "$BACKEND_CMD"
  launch_window "Smart Interview - Bot Worker 7501" "$BOT_CMD"
  launch_window "Smart Interview - Frontend 1903" "$FRONTEND_CMD"

  if [ -n "$NGROK_CMD" ]; then
    echo "[4/4] Opening Ngrok terminal for $NGROK_HOST -> localhost:1903..."
    launch_window "Smart Interview - Ngrok Tunnel" "$NGROK_CMD"
  else
    echo "[4/4] Ngrok skipped (optional)."
  fi

  sleep 3
  echo ""
  echo "==================================================="
  echo "  Smart Interview is Running in Separate Terminals!"
  echo "  Frontend:   http://localhost:1903"
  echo "  Backend:    http://localhost:7500"
  echo "  Bot Worker: http://localhost:7501"
  if [ -n "$NGROK_CMD" ]; then
    echo "  Public URL: https://${NGROK_HOST}"
  fi
  echo ""
  echo "  Close the opened terminal windows to stop services."
  echo "==================================================="

  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "http://localhost:1903" >/dev/null 2>&1 || true
  fi
else
  # Headless / SSH fallback: run in current terminal with clean Ctrl+C shutdown
  PIDS=()
  cleanup() {
    echo ""
    echo "Stopping Smart Interview services..."
    for pid in "${PIDS[@]:-}"; do
      if kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null || true
      fi
    done
    wait 2>/dev/null || true
    echo "All services stopped."
  }
  trap cleanup INT TERM EXIT

  echo "[3/4] No desktop terminal detected; running services in this terminal..."
  eval "$BACKEND_CMD" &
  PIDS+=($!)

  eval "$BOT_CMD" &
  PIDS+=($!)

  eval "$FRONTEND_CMD" &
  PIDS+=($!)

  if [ -n "$NGROK_CMD" ]; then
    echo "[4/4] Starting Ngrok tunnel for $NGROK_HOST -> localhost:1903..."
    eval "$NGROK_CMD" >/dev/null 2>&1 &
    PIDS+=($!)
  else
    echo "[4/4] Ngrok skipped (optional)."
  fi

  sleep 3
  echo ""
  echo "==================================================="
  echo "  Smart Interview is Running!"
  echo "  Frontend:   http://localhost:1903"
  echo "  Backend:    http://localhost:7500"
  echo "  Bot Worker: http://localhost:7501"
  if [ -n "$NGROK_CMD" ]; then
    echo "  Public URL: https://${NGROK_HOST}"
  fi
  echo ""
  echo "  Press Ctrl+C in this terminal to stop all services."
  echo "==================================================="

  wait
fi
