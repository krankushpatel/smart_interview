# Smart Interview — AI Interview & Proctoring Platform

A multi-tenant AI interview, live proctoring, and automated evaluation platform with three isolated portals:
- **Super Admin** (`/super-admin`) — Platform settings, API keys, SMTP/Ngrok, demo requests, and organization provisioning.
- **Company / College Admin** (`/admin`) — Question bank, students & batch groups, scheduling, live monitoring, recordings & reports.
- **Student Portal** (`/student`) — Verification wizard (Face ID + Voiceprint + Camera Unlock), full-screen proctored exam, and instant AI PDF report.

---

## 0. Before You Start (Prerequisites)

Make sure these tools are installed on your computer before running setup:
- **Python 3.10+** (`python3 --version` on Ubuntu / `python --version` on Windows)
- **Node.js 18+ & npm** (`node -v` and `npm -v`)
- **MongoDB** running locally on port `27017` (or a MongoDB Atlas connection string ready for `.env`)
- **Google Chrome** (used for browser/bot interviews)
- *(Ubuntu/Debian only)* Ensure `python3-venv` is available:
  ```bash
  sudo apt-get update && sudo apt-get install -y python3-venv
  ```

---

## 1. First-Time Setup (Run Once Only)

Open a terminal inside the `Smart_Interview` folder and run the single command for your operating system:

### Windows
Double-click **`setup_first_time.bat`** or run in Command Prompt / PowerShell:
```bat
setup_first_time.bat
```

### Linux / Ubuntu
```bash
chmod +x setup_first_time.sh start.sh
./setup_first_time.sh
```

**What this does automatically:**
1. Creates `.env` from `.env.example` (if not already present).
2. Creates the isolated Python environment in `backend/.venv` and installs all `backend` and `bot-worker` packages.
3. Installs Playwright Chromium and `frontend/node_modules`.
4. Syncs `.env` to the frontend, seeds starter MongoDB accounts, and builds the frontend bundle.

> **Configure Your Keys:** Open `.env` (or configure live after login in **Super Admin &rarr; Settings**) to add your `GEMINI_API_KEY`, `DEEPGRAM_API_KEY`, `JWT_SECRET_KEY`, and optional `SMTP_*` / `NGROK_*` values.

---

## 2. Daily Start (One Regular Command After Setup)

Every time you want to run the application after the first setup, run just **one command** inside `Smart_Interview`:

### Windows
Double-click **`start.bat`** or run:
```bat
start.bat
```

### Linux / Ubuntu
```bash
./start.sh
```

**What opens automatically:**
- **Application (Landing Page & Login):** `http://localhost:1903`
- **Backend API:** `http://localhost:7500`
- **Bot Worker Pool:** `http://localhost:7501`
- **Ngrok Public URL:** Starts automatically on port `1903` if `NGROK_DOMAIN` is configured in `.env`.

*(To stop on Linux/Ubuntu, press **`Ctrl + C`** in the terminal. On Windows, close the opened service windows.)*

---

## 3. Signing In & Step-by-Step User Guides

Open **`http://localhost:1903/login`** and select your portal tab:

| Portal | Route | Default Demo Credentials | Detailed Guide |
| :--- | :--- | :--- | :--- |
| **Super Admin** | `/super-admin` | `superadmin` / `superadmin123` | [docs/superadmin.md](./docs/superadmin.md) |
| **Company / College** | `/admin` | Org ID `default` &middot; `admin` / `admin123` | [docs/admin.md](./docs/admin.md) |
| **Student** | `/student` | Org ID `default` &middot; `student1` / `student123` | [docs/student.md](./docs/student.md) |

> **Full Feature Walkthrough & Screenshots:** See [docs/Smart_Interview_Presentation.pptx](./docs/Smart_Interview_Presentation.pptx).

### Create or Update a Custom Super Admin (Optional)
- **Windows:** `create_super_admin.bat`
- **Linux / Ubuntu:** `cd backend && .venv/bin/python -m app.create_super_admin`

---

## 4. Architecture Overview

- **`frontend/`** — Angular 20 SPA (`Landing`, `Login`, `Super Admin`, `Admin`, `Student`, `Zoom App`) with Day/Night theme and proxy config (`frontend/proxy.conf.json`) routing API + WebSocket traffic from `1903` to `7500`.
- **`backend/`** — FastAPI server with JWT + server-side Session ID auth, multi-tenant MongoDB isolation (`tenant_id`), 128-D Face ID verification, 256-D pure-NumPy Voiceprint + Multi-Speaker audio proctoring, AI evaluation, and PDF/recording storage.
- **`bot-worker/`** — Concurrent browser bot pool for Zoom, Google Meet, and Microsoft Teams interviews.
