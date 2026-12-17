# Ephemeral Bot Containers (`docker-bots/`)

Dedicated folder for running **1 Student = 1 Isolated Ephemeral Docker Bot Container** (`BOT_EXECUTION_MODE=container`), without disturbing local Windows `BOT_EXECUTION_MODE=local` development.

## Files Included

- [`Dockerfile`](Dockerfile): Linux Playwright Chromium + `Xvfb` + `PulseAudio` null-sink + `FFmpeg` + `bot-worker` + `face-lib` / `face-models`.
- [`backend.Dockerfile`](backend.Dockerfile): FastAPI Backend + `@zoom/meetingsdk` local assets (`/zoom-sdk-lib`).
- [`entrypoint.sh`](entrypoint.sh): Starts virtual display (`Xvfb :99`) and PulseAudio virtual sink, then invokes `container_runner.py`.
- [`container_runner.py`](container_runner.py): One-shot entrypoint running 1 interview session, flushing callbacks/recordings on completion or `SIGTERM`, then exiting (`--rm` auto-deletes container).
- [`container_dispatcher.py`](container_dispatcher.py): `EphemeralDockerBotPool` spawning `docker run -d --rm` per candidate with CPU/RAM/SHM limits, `localhost` -> container host URL rewriting, and teardown.
- [`docker-compose.yml`](docker-compose.yml): Optional full multi-container stack (`mongo`, `backend`, `bot-pool`).
- [`load_test_50.py`](load_test_50.py): 50-student concurrent load-test harness (`--mode dry-run` or `--mode live`).

---

## Option A: Windows Backend Locally + Ephemeral Bot Containers in Docker Desktop

1. **Install Docker Desktop for Windows** (with WSL 2 backend enabled) and verify:
   ```powershell
   docker --version
   ```
2. **Build the bot image** from repo root (`d:\code\Smart_Interview`):
   ```powershell
   docker build -f docker-bots/Dockerfile -t smart-interview-bot-worker:latest .
   ```
3. **Enable container dispatch in `.env`**:
   ```env
   BOT_EXECUTION_MODE=container
   BOT_CONTAINER_IMAGE=smart-interview-bot-worker:latest
   BOT_CONTAINER_BACKEND_HOST=host.docker.internal
   BOT_MAX_CONCURRENT=50
   ```
4. **Start Backend (`7500`) and Bot-Pool (`7501`)** as usual — now every incoming interview spawns a fresh isolated `--rm` Docker container!

## Option B: Full Stack via Docker Compose (Linux / Cloud Server — 50+ Concurrent Bots)

```bash
docker compose -f docker-bots/docker-compose.yml up --build -d
```

Recommended server sizing for **50 simultaneous Chrome bot containers**: **32+ vCPU / 64–96 GB RAM** (~1–1.5 GB RAM per active Chromium interview container).

## Load Verification

```powershell
# Self-contained 50-student Zoom multi-host + ephemeral container dry run:
.\backend\.venv\Scripts\python.exe docker-bots\load_test_50.py --mode dry-run --count 50
```
