# Company / Institution Guide

Each **Company / Institution** (company hiring team, college, or institute) manages its own private workspace created by the Super Admin. From this portal, you build your question bank, add candidates and organize them into groups, set question counts and difficulty levels, schedule interviews in the browser or on video calls, monitor live sessions with camera/screen view and two-way voice, and review AI scorecards, recordings, and PDF reports.

> **Platform Hierarchy:** [1. Super Admin](./superadmin.md) &rarr; **2. Company / Institution** *(this guide)* &rarr; [3. Candidate / Student](./student.md) &nbsp;|&nbsp; [Full Project Document](./AI%20Interview%20&%20Proctoring%20Platform%20%E2%80%93%20Project%20Document.docx)

---

## All Features

### 1. Unified Sign In & Sidebar
- Sign in on the shared **Sign In** page by entering your **Organization ID**, **Username**, and **Password** (shared across all roles—no separate tab selection needed).
- Your left sidebar displays your **Organization ID**, your organization's **Head Profile Photo** (or initials), and your name across 7 navigation sections: **Overview**, **All Submissions**, **Students**, **Question Bank**, **Live Tracking**, **Bulk Import**, and **Settings**.

---

### 2. Overview Tab
- **5 Quick Summary Cards** (click any card to jump straight to that section):
  - **Total Students**, **Question Bank**, **Submissions**, **Live Exams** *(shows a pulsing green dot when interviews are running)*, and **Total Groups**.
- **Performance & Evaluation Overview (Grades Bar Chart)**:
  - Displays your organization's **Average Score (%)**, **Graded Candidates** total, and a 4-bar breakdown based on each candidate's latest graded or terminated interview:
    - **Excellent** *(meets or exceeds your Excellent threshold)*
    - **Pass** *(between Pass and Excellent thresholds)*
    - **Needs Improvement** *(below Pass threshold or waiting for review)*
    - **Flagged / Terminated** *(stopped by monitoring rules or by the Company / Institution)*
  - Click any bar to jump to **All Submissions**.

---

### 3. All Submissions Tab
- Search submitted answers across your organization by candidate name, username, question, or answer text, and filter by **Student** or **Category** (with a **Reset Filters** button).
- Click any row or **View** to open **Submission Details**, showing the question, candidate's answer, score, AI feedback, and a **Play Video** button (when video was recorded) with timeline controls and `-10s` / `+10s` skip buttons.

---

### 4. Students Tab (`Individual` & `Groups`)

#### Individual Subtab
- Search candidates by name, username, or email (with a quick clear button).
- **`+ Add Student`**: Add a single candidate (name and email, with an option to **Send login credentials via email**) or switch to the **Bulk Import (Excel / CSV)** tab inside the pop-up. Usernames and passwords are created automatically, with a **Copy Credentials** button.
- **Bulk Actions**: Select multiple candidates using checkboxes to **Assign to Group** or **Bulk Schedule** them together.
- **Row Actions**:
  - **Edit**: Update full name, email, or group assignment, **Reset attempts & clear termination**, or **Reset Face ID registration**.
  - **Schedule**: Set an interview time window, topics, and platform (Web Portal, Zoom, Google Meet, or Teams).
  - **Reset**: Reset the candidate's attempt count to `0` and clear any termination lock without deleting existing scores or recordings.
  - **Delete**: Permanently remove the candidate along with their answers, logs, face photo, and recordings.
- **Candidate Profile Window** *(click any candidate row)*:
  - View the candidate's registered Face Photo (click to zoom full screen), status (`Active` or `Terminated`), attempts used, Face ID status, and group.
  - **Max Attempts Adjuster (`▲` / `▼`)**: Increase or decrease max attempts (`1`–`20`, cannot go below attempts already used).
  - **Quick Resets**: **Reset Termination** (if terminated) or **Reset Face ID** (if already registered).
  - **Question Topics & Classification**: Choose preferred question categories, set **Total Questions** (`1`–`100`), and optionally click **Classification** to specify exact **L1 · Easy**, **L2 · Medium**, and **L3 · Hard** question counts (shows live available counts from your question bank) or **Reset Question Defaults**.
  - **Exam Schedule & Attempt History**: View the active schedule and inspect every past attempt with **Preview**, **Report** (download the candidate's formatted PDF report directly), and **Evaluate** (re-run AI grading for that attempt—useful after updating score thresholds).
- **Attempt Preview Window** *(inside Candidate Profile)*:
  - **AI Evaluation**: Final score out of `100`, selection decision (`Selected` / `Rejected` / `Needs Review`), raw score, monitoring point deduction, and AI summary *(scored automatically using Google Gemini, with OpenRouter and extra AI services as backups)*.
  - **Student Answers**: Per-question breakdown showing Correctness, Completeness, and Clarity (`out of 10`), candidate answer, and AI feedback.
  - **Exam Media & Evidence**: Watch saved **Webcam Recording** and **Screen Recording** (with duration, file size, audio check, and seek controls) and view clicked **Violation Snapshots** full size.
  - **Proctoring Alerts**: Full time-stamped log of any rule alerts during that attempt.

#### Groups Subtab
- Search by group name, candidate name, or candidate email (matching members appear directly under the group card so you can open their profile with one click).
- **`+ Create Group`**: Create a group or batch with a name, optional description, and comma-separated interview topics.
- **Group Actions**: **Questions**, **Schedule**, **Setting**, **Edit**, and **Delete** (deleting a group moves its candidates back to Individual by default, or you can check **"Also delete all students from this group"**).
- **Group Details View** *(click any group card)*:
  - Quickly **Edit Group**, **`+ Add Question`** (just for this group), or **`+ Add Student to Group`**.
  - Switch between **Students** (with **Remove** from group, **Edit**, **Schedule**, **Delete**) and **View Questions** (with an option to **"Also include Org-Wide questions"**).
- **Group Settings (`Setting`)**:
  - Set custom rules just for this group: **Total Questions** (`1`–`100`), **Question Timer (sec)**, **Max Attempts** (`1`–`20`), **Allow typed answers**, **Question Categories for This Group**, and **Classification (L1 Easy / L2 Medium / L3 Hard)** counts, or click **Reset to Org Defaults**.

---

### 5. Question Bank Tab
- Search by question text or keywords and filter by **Group / Org-Wide**, **Class / Subject**, **Category**, and **Difficulty** (`Easy`, `Medium`, `Hard`), with a **Reset Filters** button and page-size selector (`50`, `100`, or `200` questions per page).
- Add new **Categories** and **Classes / Subjects** directly from the top bar.
- **`+ Add Question`**: Create a single question or bulk import from Excel/CSV:
  - Choose **Group** (`Org-Wide` or a specific group), **Difficulty** (`Easy`, `Medium`, `Hard`), **Class / Subject**, **Category**, **Speech Keywords** (optional), and **Question Image** (optional `JPG`/`PNG`, max `1 MB`, `16:9` aspect ratio).
  - When an image is attached, two extra options appear (with an in-app **Checkbox Guide**):
    - **Hide question text from student** — displays only the diagram/image to the candidate.
    - **Send only text to AI (skip image)** — sends only the question text to AI during grading.
  - Duplicate questions within your organization are prevented automatically.
- Per-question actions: **Image** (full-size preview), **Edit**, and **Delete**.

---

### 6. Live Tracking Tab (Real-Time Monitoring & Voice Talk)
- **Live Counters**: Displays **Active Students**, **Questions Answered**, and a clickable **Identity Alerts** card that filters down to candidates with face or voice mismatches (with a **Reset Filter** button).
- **Live Candidate Cards**:
  - Shows candidate name, `LIVE` / `IDLE` indicator, interview mode (`Web Portal`, `Zoom`, `Google Meet`, or `Teams`), automated bot status (for video meetings), **Face Status** (`Face Verified`, `Identity Mismatch`, `Face Pending`), **Voice Status** (`Voice Verified`, `Voice Mismatch`, `Voice Pending`), **Audio Alert** indicator, **Warnings** count, and question progress bar.
- **Live View & Talk Window**:
  - Watch live **Camera Feed** and **Screen / Meeting Feed** side by side (with an **Expand / Collapse** button for full-width view).
  - **Listen Audio / Audio Unmuted**: Listen live to the candidate's microphone.
  - **Talk to Student**: Speak directly to the candidate live using your microphone (automatically mutes incoming candidate audio while you talk to prevent echo, then restores it when muted).
  - **Send Notice**: Send an instant on-screen text banner to the candidate (and into the meeting chat if an automated bot is hosting the call).
  - **Recent Proctoring Logs**: Live-updating alert log (Face Identity Mismatch, Multiple Faces Detected, Multiple Speakers Detected, Different Speaker, Tab Switch, Fullscreen Exit, and more).
  - **Force Terminate**: Immediately end an active interview session and mark the candidate terminated.

---

### 7. Bulk Import Tab
- **Bulk Import Students (Excel / CSV)**: Download the `.xlsx` template, upload a `.xlsx` or `.csv` file with `name` and `email` columns, automatically send login emails (when email is set up), and review Created / Skipped / Error counts.
- **Bulk Import Questions (Excel / CSV)**: Download the `.xlsx` template, choose **Target Scope** (`Org-Wide` or a specific **Group**), upload `.xlsx` or `.csv` (`question, category, difficulty, class_name, keywords`), automatically skip duplicate questions, and view detailed skip/failure reasons.

---

### 8. Settings Tab (Organization Rules & Recording)
- **Live Video & Interview Conferencing**:
  - Choose your organization's **Default Interview Mode**: `Web Portal (Browser Exam)` *(Recommended)*, `Zoom Video Meeting`, `Google Meet`, or `Microsoft Teams`.
  - Optionally save permanent meeting links (**Zoom**, **Google Meet**, **Microsoft Teams**). *(Note: A single manual link allows one live interview at a time; if Super Admin has configured automated meeting creation for Zoom, Meet, or Teams, leave the link blank during scheduling to create separate private 1-on-1 rooms automatically.)*
- **Interview Timer & Input Methods**:
  - Pick quick **Time Per Question Presets** (`1 min`, `2 min`, `3 min`, `5 min`, `10 min`, `15 min`) or enter a **Custom Timer** (`30`–`3600` seconds).
  - Choose **Input Method**: `Allow Keyboard Typing + Voice Mic` or `Voice Mic Only (Read-Only Textbox)`.
- **Student Defaults & Thresholds**:
  - Set **Default Max Attempts** (`1`–`20`), **Max Proctoring Warnings** (`1`–`20` before the interview automatically stops and locks), **Pass Score Threshold (%)**, and **Excellent Score Threshold (%)**.
- **Session Recording (Student Attempts)**:
  - Independently enable **Record Live Camera & Voice** and/or **Record Student Screen** *(screen recording prompts desktop candidates and is skipped automatically on mobile)*. Saved recordings appear in **Attempt Preview**.
- Click **Save Settings** or **Reset to Defaults**.

---

## Step-by-Step Procedure

### Step 1: Sign In as a Company / Institution
1. Open the platform's shared **Sign In** page.
2. Enter your **Organization ID** (shared by your Super Admin), **Username**, and **Password**, then click **Sign In**.

### Step 2: Configure Organization Settings
1. Open **Settings** from the left sidebar.
2. Select your **Default Interview Mode** (`Web Portal` *(Recommended)* for browser interviews, or `Zoom` / `Google Meet` / `Microsoft Teams` for video-call interviews) and add permanent meeting links if not using automated private rooms.
3. Choose the **Question Timer** preset (or custom seconds), **Input Method**, **Default Max Attempts**, **Max Proctoring Warnings**, and score cutoffs (**Pass** and **Excellent**).
4. Under **Session Recording (Student Attempts)**, turn on **Record Live Camera & Voice** and/or **Record Student Screen** if you want videos saved for review.
5. Click **Save Settings**.

### Step 3: Build Your Question Bank
1. Open **Question Bank** (or **Bulk Import** to upload spreadsheets).
2. Add any **Categories** and **Classes / Subjects** you need from the top bar.
3. Click **`+ Add Question`** to create questions one by one (optionally attaching a `16:9` diagram image and choosing visibility/AI options) or import an `.xlsx` / `.csv` file.
4. *(Optional)* Inside **Students &rarr; Groups**, open a group and add group-specific questions.

### Step 4: Add Candidates & Organize Groups
1. Open **Students** in the left sidebar.
2. Click **`+ Add Student`** to add an individual candidate (or upload a spreadsheet) and copy or email their login credentials (**Organization ID**, **Username**, **Password**).
3. *(Optional)* Switch to **Groups**, click **`+ Create Group`**, assign candidates to the group (individually or in bulk), and customize **Setting** for that group (topics, total questions, `L1`/`L2`/`L3` difficulty counts, timer, typing, and attempts).

### Step 5: Schedule Interviews
1. Click **Schedule** on an individual candidate, select multiple candidates for **Bulk Schedule**, or click **Schedule** on a Group.
2. Pick the **Start** and **End** date and time (12-hour `AM`/`PM`), select the **Interview Platform / Mode**, add optional topics, and choose whether to send schedule emails.
3. If your organization uses automated meeting rooms for Zoom, Google Meet, or Teams, leave the meeting link blank so every candidate gets their own private 1-on-1 room automatically.
4. Click **Save Schedule** — if emails are enabled, candidates automatically receive their schedule, Organization ID, login details/portal link, and a one-time Face ID setup link.

### Step 6: Monitor Live Interviews
1. Open **Live Tracking** while candidates are interviewing.
2. Watch the **Identity Alerts** counter and status labels (`Face Verified` / `Identity Mismatch`, `Voice Verified` / `Voice Mismatch`, `Audio Alert`, `Warnings`).
3. Click **Live View & Talk** on any card to watch the live camera/screen feeds, listen to microphone audio, speak directly with **Talk to Student**, send an on-screen notice, or **Force Terminate** if needed.

### Step 7: Review Scorecards, Recordings & PDF Reports
1. Open **Students**, click any candidate row to open their profile, and click **Preview** on an attempt (or use **All Submissions** for individual answers).
2. Review **AI Evaluation**, **Student Answers**, **Exam Media & Evidence** (camera/screen recordings and violation snapshots), and **Proctoring Alerts**.
3. Click **Report** in the candidate's attempt history to download a PDF scorecard, or click **Evaluate** if you changed score thresholds and want that attempt re-scored.

---

## Choosing Web Portal vs. Zoom, Google Meet, or Microsoft Teams

While your **Company / Institution** can schedule interviews using **Zoom**, **Google Meet**, or **Microsoft Teams**, relying on third-party video apps has practical limitations compared to the **Built-In Web Portal**:

### Disadvantages of External Video Apps
- **No full-screen or browser lockdown:** External calls run outside our browser workspace, so we cannot force full-screen mode or block candidates from switching tabs, copying/pasting, or opening external tools. Candidates must also keep a separate **Browser Monitoring Tab** open.
- **Waiting rooms, screen changes, and anti-bot checks:** Zoom, Google Meet, and Teams regularly update their web screens or trigger sign-in / `"Verify you are human"` prompts, and waiting rooms or lobbies can delay or time out the automated AI interviewer.
- **No optional keyboard typing or clickable `16:9` diagrams:** Video calls rely on spoken answers and chat commands (`/submit`, `/skip`, `/repeat`, `/end`), without optional typing controls, click-to-zoom `16:9` diagrams, or a live `1,000`-word draft counter.
- **Shared room conflicts & Super Admin setup dependency:** Saving one permanent meeting link lets only one candidate interview at a time (unless automated private 1-on-1 rooms are set up by the Super Admin).
- **Platform-specific limits:**
  - **Zoom:** Strict meeting settings (`"Only authenticated users can join"`) or verification prompts can block unnamed guests; automated private rooms require paid Zoom credentials.
  - **Google Meet:** Strictly blocks unnamed automated interviewers, relying on Super Admin-saved Google sign-in files that can expire or ask for re-verification over time.
  - **Microsoft Teams:** Automated private rooms require a **Microsoft 365 Work or School** account (personal Microsoft accounts do not work), and turning off guest access blocks unnamed participants at the Microsoft sign-in wall.

### Recommended Interview Delivery Flow
1. **Primary Choice — Built-In Web Portal *(Recommended)*:** Use `Web Portal (Browser Exam)` by default for zero third-party setup, strict full-screen and entire-screen locking, tab/copy/shortcut blocking, live Deepgram voice typing with optional keyboard typing, clear clickable question diagrams, direct camera/screen recording, and instant AI evaluation.
2. **Secondary Option — Zoom, Google Meet, or Microsoft Teams:** Use third-party video calls only when your **Company / Institution** specifically requires interviews inside its own conferencing tool and the **Super Admin** has set up and tested all required credentials and saved sign-ins.
