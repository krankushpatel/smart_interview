#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "==================================================="
echo "  Smart Interview - Linux First-Time Complete Setup"
echo "==================================================="

# 0. Check prerequisites
if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 is not installed. Please install Python 3.10+ first."
  exit 1
fi

if ! command -v node >/dev/null 2>&1 || ! command -v npm >/dev/null 2>&1; then
  echo "[ERROR] Node.js / npm is not installed. Please install Node.js 18+ first."
  exit 1
fi

# 1. Ensure .env exists
if [ ! -f "$ROOT_DIR/.env" ]; then
  echo "[1/7] Creating .env from .env.example..."
  cp "$ROOT_DIR/.env.example" "$ROOT_DIR/.env"
else
  echo "[1/7] .env already exists."
fi

# 2. Create Python virtual environment in backend/.venv from requirements.txt
VENV_DIR="$ROOT_DIR/backend/.venv"
VENV_PY="$VENV_DIR/bin/python"

if [ ! -x "$VENV_PY" ]; then
  echo "[2/7] Creating Python virtual environment in backend/.venv..."
  if ! python3 -m venv "$VENV_DIR"; then
    echo "[ERROR] Failed to create virtual environment."
    echo "        On Ubuntu/Debian, install venv support with:"
    echo "        sudo apt-get update && sudo apt-get install -y python3-venv"
    exit 1
  fi
else
  echo "[2/7] Local backend/.venv found."
fi

echo "[3/7] Installing Python dependencies (backend + bot-worker)..."
"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r "$ROOT_DIR/backend/requirements.txt"
"$VENV_PY" -m pip install -r "$ROOT_DIR/bot-worker/requirements.txt"

# 4. Install Playwright Chromium (used by bot-worker if system Chrome is not used)
echo "[4/7] Installing Playwright Chromium browser..."
if ! "$VENV_PY" -m playwright install chromium; then
  echo "[WARN] Playwright Chromium install failed. You can retry manually:"
  echo "       $VENV_PY -m playwright install chromium"
fi

# 5. Install frontend node_modules
echo "[5/7] Installing frontend packages..."
(
  cd "$ROOT_DIR/frontend"
  npm install
)

# 6. Sync .env -> frontend/src/assets/env.js
echo "[6/7] Syncing .env to frontend..."
(
  cd "$ROOT_DIR/frontend"
  node scripts/sync-env.mjs
)

# 7. Seed MongoDB default users and build production frontend bundle
echo "[7/7] Seeding MongoDB default users and building frontend..."
if ! (cd "$ROOT_DIR/backend" && "$VENV_PY" -m app.seed); then
  echo "[WARN] MongoDB seeding failed (is MongoDB running and MONGO_URI configured in .env?)."
  echo "       Once MongoDB is running, seed manually with:"
  echo "       cd backend && .venv/bin/python -m app.seed"
fi

(
  cd "$ROOT_DIR/frontend"
  npm run build
)

echo ""
echo "==================================================="
echo "  Linux First-Time Setup Complete!"
echo "  Virtual env: backend/.venv"
echo "  Activate:    source backend/.venv/bin/activate"
echo "==================================================="
