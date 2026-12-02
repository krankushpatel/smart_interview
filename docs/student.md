# Student Guide

The **Student Portal** guides candidates through eligibility & schedule verification, one-time biometric Face ID registration, pre-exam Voice & Microphone verification (with automatic voiceprint enrollment), live Camera & Face Unlock, and the full-screen proctored **Web Portal Exam** or **Meeting Companion** (`Zoom` / `Google Meet` / `Microsoft Teams`).

> **Platform Flow:** [1. Super Admin](./superadmin.md) &rarr; [2. Company / College Admin](./admin.md) &rarr; **3. Student** *(this guide)*

---

## All Features

### 1. Pre-Exam Eligibility & Schedule Gate
- Automatically checks account status (not terminated), remaining attempts (`attempts_taken / max_attempts`), and active schedule window.
- If ineligible or outside the scheduled window, displays a clear **Access Restricted** screen showing attempts used, scheduled start/end times, and assigned topics.

### 2. Four-Step Pre-Exam Verification Wizard
1. **Step 1 — Instructions & One-Time Face Registration**:
   - Displays numbered exam rules, attempt count, exam mode, and camera/microphone permission notice.
   - **Register My Face**: Captures multi-angle 128-D Face ID descriptors and a reference photo (stored securely per organization). Once registered, Face ID stays active for future attempts unless reset by an Admin.
2. **Step 2 — Voice & Microphone Check (with Voiceprint Enrollment)**:
   - Displays the verification phrase (`"My name is <Name> and I am ready for the test"`) with a live microphone level meter and speech recognition feedback.
   - Automatically records the spoken phrase and enrolls the candidate's **256-D Voiceprint** for continuous speaker-identity proctoring during the exam.
3. **Step 3 — Camera & Face Unlock**:
   - Verifies live webcam feed against the candidate's registered 128-D Face ID before unlocking the exam.
4. **Step 4 — Ready Gate**:
   - Summarizes Candidate, Exam Mode, Attempt Number, Time per Question, Answer Input Mode (`Voice + Keyboard` or `Voice Dictation Only`), and Session Recording status.

### 3. Full-Screen Web Portal Exam Workspace
- **Sticky Exam Topbar**: Shows live recording status badge (`REC CAMERA + SCREEN` / `CAMERA ONLY` / `SCREEN ONLY` when enabled), strike warnings counter (`Warnings: X / Max`), live session elapsed clock, and candidate profile badge.
- **Progress Strip & Question Dots**: Visualizes progress across all questions (`completed`, `current`, `remaining`).
- **Question & Diagram Pane**: Displays question category, difficulty, input mode badge, question text, and clickable diagram images with full-size lightbox zoom.
- **Answer Input & Voice Dictation**:
  - Supports **Speak Answer** live transcription (Deepgram `nova-3` streaming with browser Web Speech fallback), circular animated mic bar with 5-bar live waveform, and keyboard typing (when `allow_typing` is enabled by the Admin).
  - Includes a `1000`-word live counter, **Clear**, **Skip Question**, and **Submit & Next / Finish** controls.
- **Live Proctoring Sidebar**:
  - Mirrored live camera preview (collapses to a compact circular floating PiP on mobile screens).
  - Live **Question Countdown Timer** (turns amber at `<= 60s`, flashes red at `<= 30s`, and auto-submits at `00:00`).
  - Live **Session Status** (`Camera Feed`, `Voice & Audio Monitor`, `Session Recording`, `Answer Draft`) and **Proctor Activity** log.
  - Real-time **Proctor Notice** banner when an Admin sends a message or speaks via two-way intercom.

### 4. Automated Multi-Modal Proctoring & Recording
- **Visual Proctoring**: Continuously checks for **Face Identity Mismatch**, **No Face Visible**, and **Multiple Faces Detected** (captures violation snapshots).
- **Audio Proctoring**: Continuously monitors room audio for **Multiple Active Speakers** (simultaneous overlapping voices, Deepgram diarization speaker IDs, or multi-speaker turns) and **Different Speaker / Voice Mismatch** (another person speaking instead of the enrolled candidate).
- **Browser Proctoring**: Detects tab switches, fullscreen exit, Escape key, DevTools shortcuts, right-click, and copy/cut/paste attempts.
- **Auto-Termination**: Exceeding the organization's `max_warnings` threshold automatically finalizes the session, uploads recordings, and triggers AI evaluation.
- **Conditional Session Recording**: Records and uploads webcam+audio `.webm` and/or screen-share `.webm` automatically on submission/termination according to Admin settings.

### 5. Meeting Companion Mode (`Zoom` / `Google Meet` / `Microsoft Teams`)
- Opens the scheduled conferencing room while keeping a companion proctoring tab active with bot dispatch status, live webcam proctoring, companion warnings counter, and two-way Admin voice/notice support.

### 6. Instant AI Evaluation & PDF Report
- Polls AI evaluation automatically upon exam completion and displays:
  - Final adjusted score (`/100`), decision (`Selected` / `Rejected` / grade), raw score, and any proctoring deduction.
  - AI overall summary and per-question breakdown (`Correctness`, `Completeness`, `Clarity`, transcript, and AI feedback).
  - **Download PDF Report** button to save a full formatted PDF report.

---

## Step-by-Step Procedure

### Step 1: Sign In to Student Portal
1. Open the platform URL and go to **Login** (`/login`).
2. Keep the **Student** portal tab selected.
3. Enter your **Organization ID**, **Username**, and **Password** (from your Admin or schedule email) and click **Sign In**.

### Step 2: Check Eligibility & Accept Instructions (Step 1)
1. Confirm your schedule is active (if blocked, check the displayed start/end window or contact your Admin).
2. If your status shows **Face ID Required**, click **📸 Register My Face**:
   - Allow camera permission, look straight at the camera in bright front lighting with nobody else in frame, and click **Capture & Register Face**.
3. Read all numbered exam rules, check **"I have read and understood all exam rules..."**, and click **Proceed to Voice Check &rarr;**.

### Step 3: Complete Voice Check & Voiceprint Enrollment (Step 2)
1. Click **🎙️ Start Voice Check** and allow microphone permission.
2. Speak the displayed sentence clearly at a normal pace:
   > *"My name is `<Your Name>` and I am ready for the test"*
3. Wait for the green **Microphone & voice verified!** confirmation (which also enrolls your voiceprint for live proctoring), then click **Proceed to Camera Check &rarr;**.

### Step 4: Verify Camera & Face Unlock (Step 3)
1. Ensure good front lighting and that only your face is visible in the preview.
2. Click **Verify Camera & Face**.
3. Once **Face Identity Verified** appears, click **Continue &rarr;** to enter the Ready Gate.

### Step 5: Launch Exam (Step 4)
1. Review your **Exam Mode**, **Time per Question**, **Answer Input** mode, and **Session Recording** settings.
2. Click **Start Web Portal Exam &rarr;** (or **Launch `<Platform>` & Start Bot &rarr;** for Zoom/Meet/Teams).
3. If **Screen Recording** is enabled on desktop, select your screen/window and click **Share** when prompted by the browser.

### Step 6: Answer Questions & Follow Proctoring Rules
1. Read the question (click any diagram image to zoom in).
2. Click the **🎤 Speak Answer** button in the Mic Bar to dictate your answer (or type in the text area if keyboard typing is allowed). Click **⏹** when finished speaking.
3. Stay centered in front of your camera, remain in fullscreen, do not switch tabs, and ensure **no other person** appears on camera or speaks near your microphone.
4. Click **Submit & Next Question &rarr;** (or **⏩ Skip Question** / **🗑 Clear**). On the final question, click **Submit & Finish Exam &rarr;**.

### Step 7: View Evaluation & Download PDF Report
1. Wait a few seconds on the **Exam Submitted** screen while AI Evaluation completes.
2. Review your overall score, summary, and question-by-question feedback.
3. Click **📄 Download PDF Report** to save your report, then click **Return to Portal** when done.
