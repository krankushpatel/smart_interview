# Smart Interview — AI Interview & Proctoring Platform

A clean, modular, `.env`-driven, multi-tenant AI interview platform separated into:

- **`frontend/`** — Client-side Angular 20 application (Scrollable Landing Page with Book a Demo, 3-Portal Login, Student Portal, Company/College Admin Console, and Super Admin Console) with global Day/Night theme and single-source branding (`frontend/src/assets/brand/Interviewer.png`).
- **`backend/`** — FastAPI REST & WebSocket server with strict JWT + server-side Session ID (`sid`) security, multi-tenant isolation (`tenant_id`), SMTP demo notifications, live WebRTC/proctoring, and AI evaluation.
- **`bot-worker/`** — Isolated multi-student Bot Worker Pool supporting concurrent Zoom, Google Meet, and Microsoft Teams interviews.

---

## 0. Prerequisites & Clone from GitHub

Ensure you have the following installed:
- **Git**, **Python 3.10+**, **Node.js 18+ (`npm`)**, **MongoDB** (local or MongoDB Atlas), and **Google Chrome** (used by `bot-worker`).

Clone the repository:
```bash
git clone https://github.com/krankushpatel/smart_interview.git
cd smart_interview
```

---

## 1. First-Time Setup (Run Once)

1. Ensure **MongoDB** is running locally (or configure `MONGO_URI` in `.env`).
2. Run the one-time setup script for your OS:

   **Windows:**
   ```bat
   setup_first_time.bat
   ```

   **Linux / macOS:**
   ```bash
   chmod +x setup_first_time.sh
   ./setup_first_time.sh
   ```
   This creates `.env` (from `.env.example`), creates the Python virtual environment in `backend/.venv` and installs packages from `backend/requirements.txt` and `bot-worker/requirements.txt`, installs Playwright Chromium, installs `frontend/node_modules`, syncs `.env`, seeds default MongoDB accounts, and verifies the production build (`frontend/dist`).
3. Open `.env` and set your keys (`GEMINI_API_KEY`, `DEEPGRAM_API_KEY`, `JWT_SECRET_KEY`, and optional `SMTP_*` / `NGROK_*`).

---

## 2. Create Your Super Admin Account

`setup_first_time.bat` seeds default demo accounts (`superadmin` / `superadmin123`, `admin` / `admin123`, `student1` / `student123`).
To create or update your own custom **Super Admin** login before running the app, run:
```bat
create_super_admin.bat
```

---

## 3. Daily Start (Every Time After Setup)

Run the fast launcher (no re-installing libraries):
```bat
start.bat
```
Or start each service manually in 3 separate terminals from the repo root:

**Windows:**
```bat
:: Terminal 1 - Backend (Port 7500)
python -m uvicorn app.main:app --app-dir backend --reload-dir backend --host 0.0.0.0 --port 7500 --reload

:: Terminal 2 - Bot Worker (Port 7501)
python -m uvicorn app.main:app --app-dir bot-worker --reload-dir bot-worker --host 0.0.0.0 --port 7501 --reload

:: Terminal 3 - Frontend (Port 1903)
cd frontend && npm run dev
```

**Linux / macOS:**
```bash
# Terminal 1 - Backend (Port 7500)
backend/.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload-dir backend --host 0.0.0.0 --port 7500 --reload

# Terminal 2 - Bot Worker (Port 7501)
backend/.venv/bin/python -m uvicorn app.main:app --app-dir bot-worker --reload-dir bot-worker --host 0.0.0.0 --port 7501 --reload

# Terminal 3 - Frontend (Port 1903)
cd frontend && npm run dev
```

This opens:
- **Backend API:** `http://localhost:7500`
- **Bot Worker Pool:** `http://localhost:7501`
- **Frontend (Landing Page):** `http://localhost:1903`
- **Ngrok Tunnel (Phone Access):** Automatically starts on port `1903` if `NGROK_DOMAIN` is set in `.env`.

---

## 4. Three Login Portals (`/login`)

| Portal | Route | Who Uses It |
| :--- | :--- | :--- |
| **Super Admin** | `/super-admin` | Platform owner — views **Book a Demo** requests & creates **Company / College** logins |
| **Company / College** | `/admin` | Organization admins (isolated by `Organization ID` / `tenant_id`) |
| **Student** | `/student` | Candidates taking proctored exams (isolated by `Organization ID` / `tenant_id`) |

---

## 5. Book a Demo & SMTP Email

1. Configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `FROM_EMAIL`, and `DEMO_NOTIFY_EMAIL` in `.env`.
2. Visitors click **Book a Demo** on the Landing Page (`/`) to submit Name, Email, and Description.
3. Requests are saved in MongoDB, emailed to `DEMO_NOTIFY_EMAIL`, and visible inside `/super-admin`.

---

## 6. Opening on Phone via Ngrok

1. Put your permanent ngrok domain and token in `.env`:
   ```env
   NGROK_DOMAIN=https://your-permanent-domain.ngrok-free.dev
   PUBLIC_BASE_URL=https://your-permanent-domain.ngrok-free.dev
   NGROK_AUTHTOKEN=your_ngrok_authtoken
   ```
2. Run `start.bat`.
3. Open `https://your-permanent-domain.ngrok-free.dev` on your phone. Angular's proxy (`frontend/proxy.conf.json`) and `environment.ts` automatically route `/auth`, `/demo`, `/student`, `/admin`, `/api/super-admin`, and `/ws` through the same HTTPS tunnel.

---

## 7. Production Deployment

1. Update `.env` with production `MONGO_URI`, strong `JWT_SECRET_KEY`, `GEMINI_API_KEY`, `DEEPGRAM_API_KEY`, `FRONTEND_URL`, `API_URL`, `WS_URL`, and `CORS_ORIGINS`.
2. Build the frontend:
   ```bat
   cd frontend && npm run build
   ```
3. Run `backend` and `bot-worker` with `uvicorn` (without `--reload`).
