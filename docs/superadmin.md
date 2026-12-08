# Super Admin Guide

The **Super Admin** is the main owner of the AI Interview Platform. From this portal, you manage global settings, connect AI scoring, voice-to-text, email sending, and video meeting services, reply to incoming **Book a Demo** requests, and create or manage separate accounts for each **Company, College, or Institute**.

> **Platform Hierarchy:** **1. Super Admin** *(this guide)* &rarr; [2. Company / Institution](./admin.md) &rarr; [3. Candidate / Student](./student.md) &nbsp;|&nbsp; [Full Project Document](./AI%20Interview%20&%20Proctoring%20Platform%20%E2%80%93%20Project%20Document.docx)

---

## All Features

### 1. Unified Sign In
- Everyone (**Super Admin**, **Company / Institution**, and **Candidate / Student**) signs in from the same **Sign In** page using three fields: **Organization ID**, **Username**, and **Password** (with a show/hide eye icon).
- For **Super Admin**, enter the platform's dedicated **Super Admin Organization ID**, your Username, and your Password. The platform detects your role automatically and opens the Super Admin dashboard.
- **Account Safety**: After 5 wrong password attempts in a row, sign-in is paused for 5 minutes. If **Single Session Per User** is turned on in Settings, signing in on a new browser or device automatically signs out older sessions.

---

### 2. Overview Tab
- **Summary Cards**: Live counts at the top of the dashboard:
  - **Registered Companies** — Total companies, colleges, and institutes created on the platform.
  - **Demo Requests** — Total **Book a Demo** requests submitted from the home page.
  - **Pending Demos** — Requests waiting for a response.
  - **Active Users** — Number of **Company / Institution** users and **Candidates** currently signed in across organizations.
- **Book a Demo Requests**:
  - **Filter Tabs**: Switch between **New Request**, **Contacted**, **Rejected**, **Archived**, and **All** (each shows its live count).
  - **Request Cards**: Displays the visitor's name, current status label, email address, message/requirements, and received date/time.
  - **Reply / Reply Again**: Opens a pop-up showing the original message so you can write a **Subject** and **Message** and send an email reply directly from the platform (with an option to automatically mark the request as **Contacted** after sending).
  - **Sent Messages History**: Click **View Sent Messages** on any card to see all past email replies sent to that person, along with timestamps.
  - **Status Selector**: Change any request's status anytime between **New Request**, **Contacted**, **Rejected**, and **Archived**.

---

### 3. Companies Tab (Companies & Institutions)
Every organization you create gets its own completely private workspace—its candidates, questions, interview recordings, and settings stay separate from every other organization.

- **Create a New Organization (`+ Create`)**:
  - **Head Profile Photo *(Optional)***: Upload a `PNG`, `JPG`, or `WEBP` photo (up to 2 MB) for the organization's head or representative. It appears on the Companies directory card and in that **Company / Institution** sidebar.
  - **Organization ID**: A unique short ID using lowercase letters, numbers, `_`, or `-` (2–40 characters, e.g., `acme_corp` or `iit_delhi`). System-reserved IDs (such as `default` or the Super Admin Organization ID) cannot be used.
  - **Organization Name**: Full display name (e.g., `Acme Technologies`).
  - **Type**: Choose `Company`, `College`, `Institute`, or `Other`.
  - **Max Concurrent Bots**: Maximum number of automated video-meeting interviews this organization can run at the same time (`1` to `50`).
  - **Company / Institution Login Details**: Set the login **Username**, **Display Name**, **Email**, and **Password** *(at least 6 characters, with a show/hide eye icon; labeled "Admin Username / Display Name / Email / Password" in the form)*.
- **Companies Directory & Editing**:
  - Displays each organization card with its profile photo (or initials), name, type label, Organization ID, Company / Institution username & display name, email, and allotted bot limit.
  - Click the **Edit** (pencil) button on any card to:
    - Upload, change, or remove the **Head Profile Photo**.
    - Update **Organization Name**, **Type**, **Max Concurrent Bots**, login **Username**, **Display Name**, or **Email**.
    - **Reset Password** *(optional—leave blank to keep the current password)*.
    - Switch **Organization Status** between **Active (Enabled)** and **Inactive (All Logins & Interviews Stopped)**.
  - **What happens when an organization is marked Inactive?** All active users in that organization are immediately logged out, new **Company / Institution** and **Candidate** logins are blocked, any ongoing live interviews and meeting bots for that organization are stopped, and its card shows an inactive warning banner. Switching it back to **Active** restores access.

---

### 4. Settings Tab (Platform Settings)
All settings are saved securely on the server and take effect immediately—no restart is required.

- **Status Summary Bar**: Quick status indicators at the top showing `Set` / `Not Set` (or `Active` count) for **Gemini**, **Deepgram**, **OpenRouter**, **Email Sending**, and **Google Meet Bot Sign-In**.
- **Safe Password & Key Handling**: Once any API key, token, or password is saved, it stays hidden. Leave the field blank to keep the existing saved key, click the eye icon while typing to check it, or click **Clear** (and **Undo** if needed) before saving to remove it.
- **Branding & Notifications**:
  - **Platform Name**: Name shown in the header bar, browser tab, and outgoing emails.
  - **Brand Logo**: Upload a `PNG`, `JPG`, `WEBP`, or `SVG` logo (up to 5 MB; replaces the old logo) and click the eye icon to preview it.
  - **Demo Notification Email**: Email address where alerts for new **Book a Demo** requests are sent.
  - **Single Session Per User**: Choose `Off — Allow multiple tabs / devices` or `On — Force 1 active login per user`.
  - **Email Sending Setup**: Enter your **Outgoing Email Server**, **Email Server Port**, **Sender Email Address**, **Email Account Login**, and **Email App Password**, then click the test email button to confirm emails (demo replies, interview schedules, and notifications) send properly.
- **Public Internet Link Setup** *(needed when candidates or company/institution teams open links from outside your local office network)*:
  - Enter your **Public Website Name**, **Public Website Address**, and **Public Link Access Key**, and click the public link status check button to verify external links used in candidate emails and face-setup links.
- **AI Scoring & Voice-to-Text (`API Keys & Models`)**:
  - **How AI Evaluation Works**: Interview answers are scored using **Google Gemini** first, with **OpenRouter** and any extra added AI services (such as Groq or OpenAI) as automatic backups if Gemini is busy or unavailable.
  - **Gemini (Main AI)**: Enter **Gemini API Key**, **Primary Gemini Model** (e.g., `gemini-2.5-flash`; clear this box to disable Gemini), and optional **Fallback Gemini Model** (e.g., `gemini-2.0-flash`).
  - **Voice-to-Text (`Speech-to-Text`)**: Enter **Deepgram API Key**, select **Speech-to-Text Provider** (`Deepgram` recommended, or `Whisper`), and choose **Deepgram Model** (`nova-3` recommended, or `nova-2`).
    - *How this works in practice:* Live voice typing in browser interviews and voice checks runs on **Deepgram**, with the browser's built-in voice recognition as automatic backup. If you choose **Whisper**, browser interviews skip Deepgram and use browser voice recognition; **Whisper** only works as an offline backup for **Zoom / Google Meet / Teams interview bots** if offline Whisper is installed separately on the server (not installed by default).
  - **OpenRouter (Backup AI)**: Enter **OpenRouter API Key**, **OpenRouter Model**, and **OpenRouter Fallback Model**.
  - **Extra AI Providers (`+ Add More API Key`)**: Add extra AI services (such as Groq or OpenAI) with **Display Name**, **API Key**, **Model Name**, and optional **Fallback Model**, or remove them with **`×`**. If the main AI service is busy or unavailable, the platform automatically switches to the next configured backup model or provider.
- **Video Meeting Integrations** *(for live interviews on Zoom, Google Meet, or Microsoft Teams)*:
  - **Zoom**:
    - Enter **Zoom Account ID**, **Zoom Client ID**, and **Zoom Client Secret**, then click **Test Zoom Connection**.
    - Optionally enter **In-App Zoom Video Key** and **In-App Zoom Video Secret** for Zoom sessions running directly inside the app.
  - **Google Meet**:
    - Enter **Google Meet Client ID**, **Google Meet Client Secret**, and **Google Meet Refresh Token**, then click **Test Google Meet Connection**.
    - **Google Meet Saved Account Sign-Ins (`Google Meet Bot Browser Sessions`)**: Google Meet blocks unnamed bots from joining calls. Run the one-time **Google Sign-In Helper** tool on your computer to sign into a dedicated Google account, then upload one or more saved account sign-in files here (up to 20 accounts, max 1 MB each). You can view `Active` / `Expired` status, click **Test** or **Test Bot Session** to check if Google still accepts the sign-in, and remove individual files or click **Clear All**.
  - **Microsoft Teams**:
    - Enter **Microsoft 365 Organization ID** *(shown on screen as Microsoft Tenant ID)*, **Microsoft Client ID**, **Teams Client Secret**, and **Teams Organizer User ID / Email**, then click **Test Teams Connection** (requires a Microsoft 365 Work/School app setup).
- **Automated Interviewer (`Bot Worker Pool`)**:
  - **Bot Display Name**: Name the automated interviewer uses inside video calls (e.g., `AI Interviewer`).
  - **Bot Provider**: `Self-Hosted Bot`.
  - **Bot Browser Mode**: `Headless — Run in background (Recommended)` or `Visible — Show browser window`.
  - **Max Concurrent Bots**: Overall platform limit (`1` to `50`) for how many automated meeting interviews can run at the same time.
  - **Silence Timeout (seconds)**: How long (`5`–`180`) the interviewer waits in silence after a candidate finishes speaking.
  - **Warning Before End (seconds)**: Time warning (`10`–`300`) shown before an interview ends.
  - **Student Join Wait Timeout (seconds)**: How long (`10`–`1800`) the bot waits in a meeting room for the candidate to join.
  - **Zoom Bot Join Mode**: `Guest — Join via guest link (Default)` or `Host — Join as meeting host`.

---

## Step-by-Step Procedure

### Step 1: Sign In as Super Admin
1. Open the platform and click **Login** (or **Sign In**).
2. Enter the dedicated **Super Admin Organization ID**, your **Username**, and your **Password**.
3. Click **Sign In** — the platform automatically opens the **Super Admin** dashboard.

### Step 2: Configure Platform Settings
1. Click **Settings** in the left sidebar.
2. **Branding & Email**:
   - Set **Platform Name** and upload your **Brand Logo** if desired (use the eye icon to preview).
   - Set **Demo Notification Email** and choose your **Single Session Per User** rule.
   - Fill in your email details (**Outgoing Email Server**, **Email Server Port**, **Sender Email Address**, **Email Account Login**, and **Email App Password**) and click the test email button to confirm email delivery works.
3. **Public Internet Link *(optional, for external users)***:
   - Enter your **Public Website Name**, **Public Website Address**, and **Public Link Access Key**, then check the public link status.
4. **AI Scoring & Voice-to-Text**:
   - Enter your **Gemini API Key**, **Primary Gemini Model**, and optional **Fallback Gemini Model**.
   - Enter your **Deepgram API Key**, select `Deepgram`, and pick `nova-3` (recommended) or `nova-2`.
   - Optionally add **OpenRouter** or click **+ Add More API Key** to set up backup AI providers.
5. **Video Meeting Services & Bot Settings *(if organizations run Zoom, Google Meet, or Teams interviews)***:
   - Enter **Zoom** details and click **Test Zoom Connection** (plus in-app Zoom video keys if running Zoom inside the app).
   - Enter **Google Meet** details and click **Test Google Meet Connection**. Also run the one-time **Google Sign-In Helper** tool, upload the saved account sign-in file(s) under **Google Meet Bot Browser Sessions**, and click **Test Bot Session**.
   - Enter **Microsoft Teams** details and click **Test Teams Connection** if using Teams auto-created meetings.
   - Review **Bot Worker Pool** settings (`Bot Display Name`, `Bot Browser Mode`, `Max Concurrent Bots`, timeouts, and `Zoom Bot Join Mode`).
6. Click **Save Settings** at the bottom of the page.

### Step 3: Create & Manage Companies / Colleges
1. Click **Companies** in the left sidebar, then click **`+ Create`**.
2. Optionally upload a **Company / Institution Head Photo**.
3. Enter a unique **Organization ID** (e.g., `acme_corp` or `iit_delhi`), **Organization Name**, **Type**, and **Max Concurrent Bots** (`1`–`50`).
4. Enter the organization's initial **Company / Institution Login Details** (**Username**, **Display Name**, **Email**, and **Password** of at least 6 characters).
5. Click the create button (`Create Organization & Admin Login` on screen).
6. Share the **Organization ID**, **Username**, and **Password** with that **Company / Institution** so they can follow the [Company / Institution Guide](./admin.md).
7. Later, click the **Edit** (pencil) icon on any organization card to update details, change the head photo, reset their login password, or switch the organization between **Active** and **Inactive**.

### Step 4: Review & Reply to Demo Requests
1. Open the **Overview** tab in the left sidebar.
2. Check **Pending Demos** and use the tabs (**New Request**, **Contacted**, **Rejected**, **Archived**, **All**) to view incoming requests.
3. Click **Reply** on any card to email the requester directly from the platform (sent messages are saved on the card under **View Sent Messages**).
4. Use the status dropdown on each card to keep requests organized (**New Request** &rarr; **Contacted** / **Rejected** / **Archived**).

---

## Web Portal vs. Zoom, Google Meet & Teams (Limitations & Recommended Flow)

While you can connect **Zoom**, **Google Meet**, and **Microsoft Teams**, third-party video apps require extra setup and have practical limitations compared to the **Built-In Web Portal**:

### Common Disadvantages Across External Video Apps
- **No full-screen or browser lockdown:** External video calls run outside our browser workspace, so we cannot force full-screen mode or block candidates from switching tabs, copying/pasting, or opening external tools. Candidates must also keep a separate **Browser Monitoring Tab** open.
- **Extra accounts and ongoing upkeep:** Unlike the out-of-the-box Web Portal, video calls depend on third-party accounts, connection credentials, and ongoing Super Admin maintenance.
- **Screen updates and anti-bot checks:** Zoom, Google Meet, and Microsoft Teams regularly update their web screens or show sign-in / `"Verify you are human"` prompts that can delay or block the automated AI interviewer.
- **Waiting room and lobby delays:** If a call uses a waiting room or lobby, the automated AI interviewer must wait to be admitted and can time out if nobody lets it in.
- **Limited answer input and visual features:** Video calls rely on spoken answers and chat commands (`/submit`, `/skip`, `/repeat`, `/end`), without optional keyboard typing controls, click-to-zoom `16:9` diagrams, or a live `1,000`-word draft counter.
- **Shared room conflicts:** If an organization saves a single shared meeting link instead of automated private 1-on-1 rooms, only one candidate can interview in that room at a time.

### Platform-Specific Limitations for Super Admin Setup
| Video App | Specific Disadvantages & Requirements |
| :--- | :--- |
| **Zoom** | Strict meeting settings can block unnamed guests (`"Only authenticated users can join"`) or trigger sign-in / human-verification screens; automated private rooms also require paid Zoom connection credentials. |
| **Google Meet** | Strictly blocks unnamed automated interviewers from joining calls, so you must manually capture and upload saved Google account sign-in files (using **Google Sign-In Helper**)—and those saved sign-ins can expire or ask for re-verification over time. |
| **Microsoft Teams** | Automated private rooms require a **Microsoft 365 Work or School** account (personal Microsoft accounts do not work), and meetings with guest access turned off block unnamed participants at the Microsoft sign-in wall. |

### Recommended Interview Delivery Flow
1. **Primary Choice — Built-In Web Portal *(Recommended)*:** Use and recommend the Web Portal by default for zero third-party setup, strict full-screen and entire-screen locking, tab/copy/shortcut blocking, live Deepgram voice typing with optional keyboard typing, clear clickable question diagrams, direct camera/screen recording, and instant AI evaluation.
2. **Secondary Option — Zoom, Google Meet, or Microsoft Teams:** Enable third-party video calls only when a **Company / Institution** specifically requires interviews inside its own conferencing tool and you have configured and live-tested all required credentials and saved Google Meet sign-ins.
