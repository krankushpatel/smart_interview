# Company / College Admin Guide

The **Admin** manages an isolated organization (`tenant_id`) created by the Super Admin. Admins build the question bank, enroll students and groups/batches, schedule exams across Web Portal or Video Conferencing, monitor live exams with two-way proctoring, and review AI evaluations, proctor evidence, and recordings.

> **Platform Flow:** [1. Super Admin](./superadmin.md) &rarr; **2. Company / College Admin** *(this guide)* &rarr; [3. Student](./student.md)

---

## All Features

### 1. Overview Tab
- Organization dashboard summary metrics and quick navigation shortcuts (**Manage Students**, **Question Bank**, **Live Tracking**, **Bulk Import CSV**).

### 2. All Submissions Tab
- Searchable table of submitted exam answers across the organization (`Search by student, question, or answer...`) with a **View** modal for individual submission inspection.

### 3. Students Tab (Individual Students & Groups/Batches)
- **Individual Students Subtab**:
  - Search by name, username, or email.
  - **+ Add Student**: Add a single student or bulk upload from Excel/CSV (`.xlsx` template download included) and copy generated credentials.
  - **Bulk Actions**: Select multiple students to **Assign to Group** or **Bulk Schedule**.
  - **Row Actions**:
    - Click a student row to open the **Student Profile Modal** (attempts list, attempt preview, **AI Evaluation**, **Question Breakdown**, **Webcam & Screen Recording** playback, **Violation Snapshots**, **Proctoring Alerts**, and **Re-evaluate**).
    - **Edit**: Update student details, max attempts, termination status, or **Reset Face ID**.
    - **Schedule**: Set an individual exam time window, topics, and conferencing mode (sends schedule email automatically).
    - **Reset**: Reset attempts counter.
    - **Delete**: Permanently remove student and associated data/media.
- **Groups / Batches Subtab**:
  - Search by Group Name, Student Name, or Email.
  - **+ Create Group**: Organize candidates into cohorts/batches.
  - **Group Actions**: Manage group-specific **Questions**, **Schedule**, **Setting** (group overrides for timer, typing, attempts, topics/categories), **Edit**, or **Delete**.

### 4. Question Bank Tab
- Search by question text or keywords and filter by category/class.
- **+ Add Question**: Create text or image-illustrated questions (`category`, `difficulty`, `class/subject`, optional `image` upload, and `hide_from_student` option for diagram-only prompts).
- **Manage Categories & Classes**: Inline creation of new categories and classes/subjects.
- **Edit / Image Preview / Delete** per question.

### 5. Live Tracking Tab (Real-Time Proctoring & Intercom)
- **Live KPIs**: `Active Students`, `Questions Answered`, and clickable `Identity Alerts` filter (highlights candidates with Face or Voice mismatch).
- **Live Candidate Cards**:
  - Mode pill (`Web Portal`, `Zoom`, `Google Meet`, `Teams`) and Bot status (for meeting modes).
  - Real-time **Face Status** (`Face Verified`, `Identity Mismatch`, `Face Pending`), **Voice Status** (`Voice Verified`, `Voice Mismatch`, `Voice Pending`), **Audio Alert** badge, **Warnings** counter, and question progress bar.
- **Live View & Talk Modal**:
  - Live WebRTC HD camera + screen stream (with WebSocket frame fallback).
  - **🔊 Listen Audio**: Unmute and listen live to the candidate's microphone.
  - **🎙️ Talk to Student**: Two-way live voice intercom to speak directly to the candidate.
  - **Send Notice**: Push an instant text banner to the candidate's exam screen (and meeting bot chat).
  - **Recent Proctoring Logs**: Live refreshing log of proctoring events (`Face Identity Mismatch`, `Multiple Faces Detected`, `Multiple Speakers Detected`, `Different Speaker (Voice Mismatch)`, `Tab Switch`, `Fullscreen Exit`, etc.).
  - **Force Terminate**: Immediately end and terminate a live exam session.

### 6. Bulk Import Tab
- Download `.xlsx` templates and bulk import **Students** or **Questions** via Excel / CSV.

### 7. Settings Tab (Organization Exam Rules & Recording)
- **Live Video & Interview Conferencing**: Choose default exam mode (`Web Portal`, `Zoom Meeting`, `Google Meet`, `Microsoft Teams`) and configure meeting links (`Zoom`, `Google Meet`, `Teams`).
- **Interview Timer & Input Method**: Set default `Question Timer` (presets `3 min`, `5 min`, `10 min`, `15 min`, or custom) and `Allow Typing` vs `Voice Dictation Only`.
- **Student Defaults & Thresholds**: Configure `Default Max Attempts`, `Max Proctoring Warnings` (auto-termination limit), `Pass Score Threshold`, and `Excellent Score Threshold`.
- **Session Recording (Student Attempts)**:
  - **Record Student Live Video (Camera + Audio)** (`record_camera`)
  - **Record Student Screen** (`record_screen`)
  - Toggle neither, one, or both independently; saved recordings appear inside Student Attempt Preview.
- **Save / Reset to Defaults** actions.

---

## Step-by-Step Procedure

### Step 1: Sign In as Company / College Admin
1. Open `/login` and select the **Company / College** portal tab.
2. Enter your **Organization ID** (provided by Super Admin), **Username**, and **Password**, then click **Sign In**.

### Step 2: Configure Organization Settings
1. Open **Settings** from the left sidebar.
2. Select your **Conferencing Mode** (`Web Portal` for browser-based AI exams, or `Zoom` / `Google Meet` / `Teams` + meeting link for bot-hosted interviews).
3. Set **Question Timer**, **Typing Allowed / Voice Only**, **Max Attempts**, **Max Proctoring Warnings**, and score cutoffs (`Pass` / `Excellent`).
4. Under **Session Recording (Student Attempts)**, turn on **Record Student Live Video (Camera + Audio)** and/or **Record Student Screen** if you want attempt videos saved to candidate reports.
5. Click **Save Settings**.

### Step 3: Build Your Question Bank
1. Open **Question Bank** (or **Bulk Import** for Excel/CSV upload).
2. Add custom **Categories** and **Classes/Subjects** if needed.
3. Click **+ Add Question** (or bulk import `.xlsx`/`.csv`) to create questions, optionally attaching diagrams/images.
4. *(Optional)* Inside **Students &rarr; Groups**, assign group-specific questions or preferred question categories.

### Step 4: Add Students & Organize Groups
1. Open **Students** in the sidebar.
2. Click **+ Add Student** to add an individual student (or switch to Bulk tab / **Bulk Import** for spreadsheets) and copy/share their login credentials (**Organization ID**, **Username**, **Password**).
3. *(Optional)* Switch to **Groups**, click **+ Create Group**, assign students to the group, and customize group settings via **Setting**.

### Step 5: Schedule Interviews
1. Click **Schedule** on an individual student row, select multiple students for **Bulk Schedule**, or click **Schedule** on a Group.
2. Set the **Start Time**, **End Time**, **Topics**, and conferencing mode, then save.
3. The system automatically emails the student their schedule, Organization ID, credentials/portal link, and one-time Face ID setup notice.

### Step 6: Monitor Live Exams
1. Open **Live Tracking** while candidates are testing.
2. Watch the **Identity Alerts** KPI and per-card badges (`Face Verified` / `Identity Mismatch`, `Voice Verified` / `Voice Mismatch`, `Audio Alert`, `Warnings`).
3. Click **Live View & Talk** on any active card to inspect live camera/screen feeds, listen to audio, speak via **Talk to Student**, send a screen notice, or **Force Terminate** if needed.

### Step 7: Review Reports, Evidence & Recordings
1. Open **Students**, click on a completed student row, and select an attempt to open the **Attempt Preview Modal**.
2. Inspect:
   - **AI Evaluation** (adjusted score, raw score, proctor deduction, pass/fail decision, summary).
   - **Student Answers** (per-question transcript, AI feedback, correctness/completeness/clarity breakdown).
   - **Exam Media & Evidence** (play saved **Webcam Recording** and **Screen Recording**, plus view captured violation snapshots).
   - **Proctoring Alerts** (full timestamped violation log).
3. Click **Re-evaluate** if you update org scoring thresholds and want scores recalculated.
