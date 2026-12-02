# Super Admin Guide

The **Super Admin** is the platform owner responsible for global configuration, AI/STT API keys, centralized email (SMTP), Ngrok/HTTPS public tunnel links, demo request tracking, and creating isolated **Company / College** tenant organizations and their Admin accounts.

> **Platform Flow:** **1. Super Admin** *(this guide)* &rarr; [2. Company / College Admin](./admin.md) &rarr; [3. Student](./student.md)

---

## All Features

### 1. Overview Tab
- **Platform KPIs**: Displays live counts for Total Companies/Colleges, Total Demo Requests, Pending Demos, and Backend Status (`Online` / `Checking`).
- **Book a Demo Requests**: Lists incoming requests submitted from the Landing Page with requester name, email, description, timestamp, and a status selector (`Pending`, `Contacted`, `Converted`, `Archived`).

### 2. Company Tab (Tenant & Admin Provisioning)
- **Create Organization & Admin Login**: Provisions a new isolated organization with its own `tenant_id` slug, organization name, type (`Company`, `College`, `Institute`, `Other`), `Max Concurrent Bots` (1–50), and initial Admin user credentials (`Admin Username`, `Admin Display Name`, `Admin Email`, `Admin Password`).
- **Active Organizations Directory**: Displays all created tenants with organization name, type badge, Org ID slug, Admin username, and bot concurrency limit.

### 3. Platform Settings Tab (Live Runtime Configuration)
Settings are saved in MongoDB with `.env` synchronization and apply live without restarting the server.
- **Secret Status Bar**: Read-only status badges showing whether `Gemini API Key`, `Deepgram Key`, `OpenRouter Key`, and `SMTP Email` are configured.
- **Branding & Notifications**:
  - `Platform Name (APP_NAME)` and **Brand Logo** upload (`PNG`, `JPEG`, `WEBP`, `SVG`) with live preview modal.
  - `Demo Notification Email` and `Single Session Per User` toggle (`false` allows multiple tabs/devices; `true` restricts each user to 1 active login).
  - Centralized SMTP settings (`SMTP Host`, `SMTP Port`, `From Email`, `SMTP Email User`, `SMTP App Password`) plus a **Test Centralized SMTP** button.
- **Public HTTPS Tunnel (Ngrok) & Verification Links**:
  - `Ngrok Domain`, `Public Base URL`, `Ngrok Authtoken`, and **Check Ngrok Tunnel Status** verification button (used for generating external links in student emails and Face ID registration links).
- **API Keys & AI / STT Models**:
  - **Gemini**: `Gemini API Key`, free-text `Primary Gemini Model` (clear to disable/remove Gemini), and `Fallback Gemini Model`.
  - **Speech-to-Text (STT)**: `Deepgram API Key`, `STT Provider` (`deepgram` / `whisper`), and `Deepgram Model` (`nova-3` / `nova-2`).
  - **OpenRouter**: `OpenRouter API Key`, `OpenRouter Model`, and `OpenRouter Fallback Model`.
  - **Custom AI Providers (`+ Add More API Key`)**: Add/remove any custom OpenAI-compatible provider with Display Name, API Key, Model Name, and optional Fallback Model.
- **Conferencing & Bot Worker Pool**:
  - **Zoom Server-to-Server OAuth**: `Zoom Account ID`, `Zoom Client ID`, `Zoom Client Secret` + **Test Zoom Connection** button.
  - **Zoom Video SDK**: `Video SDK Key` and `Video SDK Secret` for in-app `/zoom-app` sessions.
  - **Bot Worker Pool**: `Bot Display Name`, `Bot Provider` (`self_hosted`), `Bot Headless Mode` (`true`/`false`), `Max Concurrent Bots`, `Silence Timeout (sec)`, and `Warning Before End (sec)`.

---

## Step-by-Step Procedure

### Step 1: Sign In as Super Admin
1. Open the application and click **Login** (`/login`).
2. Select the **Super Admin** portal tab.
3. Enter your **Username** and **Password** (no Organization ID is needed for Super Admin) and click **Sign In**.

### Step 2: Configure Global Platform Settings
1. In the left sidebar, click **Settings**.
2. **Configure Branding & SMTP**:
   - Set **Platform Name** and optionally upload a **Brand Logo** (click the eye icon to preview).
   - Enter `SMTP Host`, `SMTP Port`, `From Email`, `SMTP Email User`, and `SMTP App Password`.
   - Click **Test Centralized SMTP** to verify email delivery works for schedule emails, demo alerts, and PDF reports.
3. **Configure Ngrok / Public URL** *(if students join from external networks)*:
   - Enter `Ngrok Domain`, `Public Base URL`, and `Ngrok Authtoken`, then click **Check Ngrok Tunnel Status**.
4. **Configure AI Evaluation & Speech-to-Text (STT)**:
   - Enter your **Gemini API Key** and type your **Primary Gemini Model** (e.g., `gemini-2.5-flash`) and optional **Fallback Gemini Model** (clear the primary field if you want to remove Gemini).
   - Enter your **Deepgram API Key**, choose `STT Provider = deepgram`, and select `nova-3` (recommended) or `nova-2`.
   - Optionally configure **OpenRouter** or click **+ Add More API Key** to add custom fallback AI providers.
5. **Configure Zoom & Bot Worker Pool** *(if organizations will run Zoom/Meet/Teams bot interviews)*:
   - Fill in Zoom S2S OAuth / Video SDK credentials and click **Test Zoom Connection**.
   - Adjust `Bot Display Name`, `Bot Headless Mode`, `Max Concurrent Bots`, and `Silence Timeout`.
6. Click **Save Settings** at the bottom of the page.

### Step 3: Create a Company / College Organization & Admin Account
1. In the left sidebar, click **Company**.
2. Fill out **Create Company / Institution Login**:
   - **Organization ID (slug)**: Unique lowercase identifier (e.g., `acme_corp` or `iit_delhi`).
   - **Organization Name**: Display name (e.g., `Acme Technologies`).
   - **Type**: `Company`, `College`, `Institute`, or `Other`.
   - **Max Concurrent Bots**: Concurrency limit for this tenant (1–50).
   - **Admin Username**, **Admin Display Name**, **Admin Email**, and **Admin Password** (minimum 6 characters).
3. Click **Create Organization & Admin Login**.
4. Share the **Organization ID**, **Admin Username**, and **Admin Password** with the organization's administrator so they can follow the [Admin Guide](./admin.md).

### Step 4: Review & Update Demo Requests
1. Open the **Overview** tab in the sidebar.
2. Monitor **Pending Demos** and review each incoming request card under **Book a Demo Requests**.
3. Update each request's status dropdown (`Pending` &rarr; `Contacted` &rarr; `Converted` or `Archived`) as you onboard new organizations.
