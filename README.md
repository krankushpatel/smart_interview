# Smart Interview — AI Interview & Proctoring Platform

A platform for companies, colleges, and institutes to run automated AI interviews, live monitoring, and scoring across isolated organization workspaces:
- **Super Admin** (`/super-admin`) — Platform settings, AI/voice keys, email sending, public web link, demo requests, and organization provisioning.
- **Company / Institution** (`/admin`) — Question bank, candidates & batch groups, 12-hour scheduling, live monitoring, recordings & PDF reports.
- **Candidate / Student** (`/student`) — 4-step verification (Face ID, Voice Check, Camera Unlock, Ready), full-screen Web Portal or video-call interview, and instant AI PDF scorecard.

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

Open **`http://localhost:1903/login`** on the unified Sign In page and enter your **Organization ID**, **Username**, and **Password** (the platform detects your role automatically):

| Portal | Route | Default Demo Credentials | Detailed Guide |
| :--- | :--- | :--- | :--- |
| **Super Admin** | `/super-admin` | Super Admin Org ID &middot; `superadmin` / `superadmin123` | [docs/superadmin.md](./docs/superadmin.md) |
| **Company / Institution** | `/admin` | Org ID `default` &middot; `admin` / `admin123` | [docs/admin.md](./docs/admin.md) |
| **Candidate / Student** | `/student` | Org ID `default` &middot; `student1` / `student123` | [docs/student.md](./docs/student.md) |

> **Full Walkthrough, Presentation & Project Document:** See [docs/Smart_Interview_Presentation.pptx](./docs/Smart_Interview_Presentation.pptx) and [Project Document (.docx)](./docs/AI%20Interview%20&%20Proctoring%20Platform%20%E2%80%93%20Project%20Document.docx).
> **Recommended Delivery Flow:** Default to the **Built-In Web Portal** for zero third-party setup, strict browser/screen lockdown, interactive diagrams, and live voice + optional typing; use **Zoom**, **Google Meet**, or **Microsoft Teams** only when an organization specifically requires it and Super Admin credentials/sign-ins are tested.

### Create or Update a Custom Super Admin (Optional)
- **Windows:** `create_super_admin.bat`
- **Linux / Ubuntu:** `cd backend && .venv/bin/python -m app.create_super_admin`

---

## 4. Architecture Overview

- **`frontend/`** — Angular 20 SPA (`Landing`, `Login`, `Super Admin`, `Admin`, `Student`, `Zoom App`) with Day/Night theme and proxy config (`frontend/proxy.conf.json`) routing API + WebSocket traffic from `1903` to `7500`.
- **`backend/`** — FastAPI server with JWT + server-side Session ID auth, multi-tenant MongoDB isolation (`tenant_id`), 128-D Face ID verification, 256-D pure-NumPy Voiceprint + Multi-Speaker audio proctoring, AI evaluation, and PDF/recording storage.
- **`bot-worker/`** — Concurrent browser bot pool for Zoom, Google Meet, and Microsoft Teams interviews.
