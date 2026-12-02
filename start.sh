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

# 4. Start Backend (7500), Bot Worker (7501), and Frontend (1903)
echo "[3/4] Starting Backend (7500), Bot Worker (7501), and Frontend (1903)..."
"$PY" -m uvicorn app.main:app --app-dir "$ROOT_DIR/backend" --reload-dir "$ROOT_DIR/backend" --host 0.0.0.0 --port 7500 --reload &
PIDS+=($!)

"$PY" -m uvicorn app.main:app --app-dir "$ROOT_DIR/bot-worker" --reload-dir "$ROOT_DIR/bot-worker" --host 0.0.0.0 --port 7501 --reload &
PIDS+=($!)

(
  cd "$ROOT_DIR/frontend"
  npm run dev
) &
PIDS+=($!)

# 5. Optional Ngrok tunnel if ngrok is installed and NGROK_DOMAIN is set
NGROK_BIN=""
if command -v ngrok >/dev/null 2>&1; then
  NGROK_BIN="$(command -v ngrok)"
elif [ -x "$ROOT_DIR/ngrok" ]; then
  NGROK_BIN="$ROOT_DIR/ngrok"
fi

if [ -n "$NGROK_DOMAIN" ] && [ -n "$NGROK_BIN" ]; then
  NGROK_HOST="${NGROK_DOMAIN#https://}"
  NGROK_HOST="${NGROK_HOST#http://}"
  NGROK_HOST="${NGROK_HOST%%/*}"
  echo "[4/4] Starting Ngrok tunnel for $NGROK_HOST -> localhost:1903..."
  if [ -n "$NGROK_AUTHTOKEN" ]; then
    cat > "$ROOT_DIR/ngrok.yml" <<EOF
version: "2"
authtoken: $NGROK_AUTHTOKEN
EOF
    "$NGROK_BIN" http 1903 --config="$ROOT_DIR/ngrok.yml" --url="$NGROK_HOST" >/dev/null 2>&1 &
  else
    "$NGROK_BIN" http 1903 --url="$NGROK_HOST" >/dev/null 2>&1 &
  fi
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
if [ -n "$NGROK_DOMAIN" ] && [ -n "$NGROK_BIN" ]; then
  echo "  Public URL: https://${NGROK_DOMAIN#https://}"
fi
echo ""
echo "  Press Ctrl+C in this terminal to stop all services."
echo "==================================================="

if command -v xdg-open >/dev/null 2>&1 && [ -n "${DISPLAY:-}" ]; then
  xdg-open "http://localhost:1903" >/dev/null 2>&1 || true
fi

wait
