# Candidate / Student Guide

This guide explains how candidates sign in, verify their identity, complete an automated AI interview (either inside the web browser or in a **Zoom**, **Google Meet**, or **Microsoft Teams** video call), and view their AI evaluation report.

> **Platform Flow:** [1. Super Admin](./superadmin.md) &rarr; [2. Company / Institution](./admin.md) &rarr; **3. Candidate / Student** *(this guide)* &nbsp;|&nbsp; [Full Project Document](./AI%20Interview%20&%20Proctoring%20Platform%20%E2%80%93%20Project%20Document.docx)

---

## 1. Signing In & Checking Eligibility

### Signing In
1. Open the shared **Sign In** page.
2. Enter your **Organization ID**, **Username**, and **Password** (shared by your company, college, or schedule email) and click **Sign In**.
   - **Sign-in protection:** Entering the wrong password 5 times in a row temporarily locks sign-in for 5 minutes.
   - **Organization status & single login:** Sign-in works only while your organization is active. If the platform's **Single Session Per User** rule is turned on, you can stay signed in on only one device or browser tab at a time.

### Access Check
Right after sign-in, the portal automatically checks:
- Your organization is active and your account is not terminated.
- You still have interview attempts left (`Attempts Used` vs. your allowed maximum).
- The current date and time are inside your scheduled interview window.

If any rule is not met, the **Access Restricted** screen explains why and displays your **Attempts Used**, **Start Time**, **End Time**, and assigned **Topics**, with **Refresh Status** and **Logout** buttons.

### 1-Click Email Link (For Scheduled Video Calls)
If your **Company / Institution** scheduled a **Zoom**, **Google Meet**, or **Microsoft Teams** interview and sent a 1-click launch link:
1. Clicking the link checks the same eligibility rules automatically.
2. If you have not saved your Face ID yet, a guided **One-Time Face Registration** page opens first (follow the 3 prompts: **Blink Eyes**, **Turn Left**, **Turn Right**, or use the manual capture button if shown after a few seconds), then click **Join Interview Now**.
3. If your organization uses a shared meeting room and another candidate is currently inside, you will see a room-busy notice with a **Retry Joining Now** button. *(When automated private rooms are enabled, you receive your own separate 1-on-1 room automatically.)*

---

## 2. Four-Step Pre-Interview Check

When eligible, a 4-step progress bar guides you before the interview starts:

### Step 1: Instructions & One-Time Face ID
1. Check your welcome details (name, attempts used, and scheduled interview mode) and review the 4 interview rules.
2. Allow browser **Camera** and **Microphone** permissions when asked, and tick the rules acceptance box.
3. If your status shows **Face ID Required**, click **Register My Face**, sit in bright front lighting with only your face visible, and click **Capture & Register Face**.
   - The portal checks lighting brightness, ensures only one person is visible, and captures 3 quick face samples.
   - Your Face ID is saved **once per account** and stays active for future attempts unless your **Company / Institution** resets it.
4. Click **Proceed to Voice Check**.

### Step 2: Voice & Microphone Check
1. Click **Start Voice Check** and watch the live sound bar move as you speak into your microphone.
2. Read this exact sentence clearly at a steady pace *(requires an active, steady internet connection)*:
   > `"My name is <Your Name> and I am ready for the test"`
   - **On Laptop / Desktop:** Verifies the complete sentence including your name.
   - **On Mobile / Tablet:** Verifies 3–4 key words from the sentence (such as your name, `"ready"`, and `"test"`).
3. At the same time, the portal saves your personal **voice profile** so voice monitoring can confirm only you are speaking during the interview. *(If needed, it finishes calibrating during your first spoken interview answer.)*
4. Use **Clear & Restart** or **Retry Voice Check** if needed. Once verified, click **Proceed to Camera Check**.

### Step 3: Camera & Face Unlock
1. Sit alone in front of the camera in clear lighting and click **Verify Camera & Face**.
2. Once your live camera matches your saved Face ID (`Face Identity Verified`), click **Continue**.

### Step 4: Ready to Start (Session Summary)
Review your session setup before starting:
- **Candidate**, **Mode** (`Web Portal`, `Zoom`, `Google Meet`, or `Microsoft Teams`), **Attempt** (`X of Y`), **Time per Question**, **Answer Input** (`Voice + Keyboard` or `Voice Dictation Only`), and **Session Recording** (`Camera + Screen`, `Camera Only`, `Screen Only`, or `Standard Monitoring`).
- On desktop/laptop **Web Portal** interviews, close all other browser tabs and apps first — starting asks you to share your **Entire Screen** and lock the interview window into **full screen**. *(On mobile phones and tablets, screen sharing and full-screen lock are skipped automatically.)*
- Click **Start Web Portal Exam** (in-browser interview) or **Launch \<Mode\> & Start Bot** (video-call interview).

---

## 3. Option A: Taking the Interview in the Web Portal *(Recommended)*

### Full-Screen & Screen-Share Rules (Desktop)
- You must share your **Entire Screen** (sharing a single browser tab or app window is rejected) and stay inside **Fullscreen Lock**.
- The per-question countdown waits until you enter full-screen lock for the first time, then starts automatically.
- Exiting full screen, switching tabs/apps, losing window focus, or stopping screen sharing immediately pauses the screen with a lock prompt and logs a warning until you re-lock full screen or re-share your entire screen.

### Inside the Live Workspace
- **Top Bar:** Shows active recording indicator (`REC` when camera or screen recording is on), **Warnings** count (`Warnings: X / Max`), session timer, and your name.
- **Progress Bar & Question Dots:** Shows which question you are on and how much of the interview is complete.
- **Live Alerts & Company Messages:** Displays any monitoring warnings as well as instant messages sent directly to your screen by your **Company / Institution** (**Proctor Notice**).
- **Question Card:** Shows topic/category, difficulty level, answer input rule (`Voice + Keyboard Allowed` or `Voice Only (Typing Locked)`), optional diagram/image (click to enlarge in a pop-up; some visual questions hide the text so you explain directly from the diagram), and the question text.
- **Answering Questions:**
  - Click **Speak Answer** to turn your spoken voice into text live using **Deepgram**, with your browser's built-in voice typing as automatic backup *(animated sound bars show while listening, up to a **1,000-word** live limit)*.
  - Keyboard typing works only when allowed by your **Company / Institution** settings; otherwise typing is locked to voice only.
  - Note: Light spelling fixes for technical terms may be applied automatically to your transcript so your true meaning is scored fairly.
  - **Submit & Next Question** (**Submit & Finish Exam** on the final question) activates once your answer box has text — otherwise use **Clear** to restart your draft or **Skip Question** to move on.
- **Right Side Panel:**
  - **Live Camera Preview** with active recording indicator.
  - **Question Timer:** Counts down per question (turns yellow under 60 seconds and red under 30 seconds) and automatically submits whatever is in your answer box when it reaches `00:00`.
  - **Session Status:** Live status for Camera Feed, Voice & Audio Monitor, Live Screen Share, Session Recording, and Answer Draft word count.
  - **Monitoring Activity (`Proctor Activity`):** Recent warnings list and strike counter.

---

## 4. Option B: Taking the Interview in Zoom, Google Meet, or Microsoft Teams

1. Clicking **Launch & Start Bot** opens your scheduled video call in a new window/tab (each candidate gets a separate private 1-on-1 room when automated room creation is turned on; Zoom links also pre-fill your name automatically) and dispatches the **AI Interview Bot**.
   - **Safe Rejoin & Bot Protection:** Refreshing or re-clicking while your meeting is still active reuses your same room instead of spending another attempt. If the automated bot is unavailable before your interview starts, your attempt is refunded automatically.
2. **Keep the Browser Monitoring Tab Open:** Stay on this companion tab alongside your video call for the entire interview. It shows bot status, runs continuous camera checks, counts warnings, displays live **Company / Institution** notices, and keeps the live two-way voice channel with your **Company / Institution** connected.
3. **Inside the Video Call:**
   - Join promptly (the bot waits during the configured candidate join window).
   - The bot greets you, displays the current question, topic, and countdown timer on its screen, and posts each question in the meeting chat.
   - Answer out loud clearly into your call microphone.
   - Use these **Meeting Chat Commands** anytime:
     - `/submit` &mdash; submit your current answer and move to the next question
     - `/skip` &mdash; skip the current question
     - `/repeat` &mdash; re-post the current question and remaining time in chat
     - `/end` &mdash; finish the interview early
     - `/help` &mdash; show available chat commands
   - If you stay quiet for a long pause, the bot nudges you in chat and sends a reminder shortly before the timer runs out.
4. **Zoom In-App Sidebar** *(optional when opened inside Zoom)*: Candidates can also sign in directly inside Zoom, preview their camera, click **Share Screen to Proctor**, answer voice or typed questions once Face ID is saved on the portal, view their final score, and download the PDF report.
5. When finished, return to the browser monitoring tab and click **Back & Refresh Status**. *(If a meeting bot fails before any questions are answered, that attempt is refunded automatically.)*

### Web Portal vs. Video Call Mode (Why Web Portal is Recommended)
- **Built-In Web Portal *(Primary Recommended Choice)*:** Gives you one clean workspace with zero extra video-app logins or waiting rooms, plus live Deepgram voice typing, optional keyboard typing (when enabled), a live `1,000`-word draft counter, and clickable `16:9` question diagrams.
- **Zoom, Google Meet, or Microsoft Teams *(Secondary Option)*:** Used only when a **Company / Institution** specifically chooses its own conferencing app and the **Super Admin** has set up and tested all meeting connections. Inside third-party video calls, you answer using speech and chat commands (`/submit`, `/skip`, `/repeat`, `/end`) without an on-screen typing box, `1,000`-word draft counter, or clickable `16:9` diagram viewer, you **must keep the Browser Monitoring Tab open** alongside your call, and you may run into a meeting waiting room, guest sign-in wall, or a busy shared room notice (**Retry Joining Now**).

---

## 5. Automated Monitoring & Live Company / Institution Supervision

Throughout your interview, the platform checks for fairness and records time-stamped alerts (saving camera snapshots when violations happen):
- **Camera Monitoring:** Checks that your face stays visible, matches your registered Face ID, and no extra person enters the camera view.
- **Voice Monitoring:** Checks live microphone audio for overlapping multiple speakers or a different person speaking instead of your saved voice profile.
- **Browser & Screen Monitoring (Web Portal):** Blocks right-click, copy/cut/paste, browser refresh/exit shortcuts, and developer inspection keys, and warns if you switch tabs, exit full screen, or stop screen sharing.
- **Live Supervision:** A regular 20-second status check keeps your session synced with your **Company / Institution**. A reviewer watching **Live Tracking** can view your live camera and screen, listen to your audio, speak directly to you, send instant screen/chat notices, or **Force Terminate** the interview immediately (or if your organization is marked Inactive).
- **Auto-Termination & Recordings:** Reaching your organization's maximum warning limit ends the interview automatically, locks your account as **Terminated** until your **Company / Institution** resets it, uploads any enabled camera/voice or desktop screen recordings (up to **250 MB** each; desktop screen recording is skipped on mobile), and runs AI scoring if at least 1 answer was submitted. *(Closing an unfinished interview with zero answers ends the session without generating a score report.)*

---

## 6. Instant AI Results & PDF Report

1. After submitting your final question in the Web Portal (or shortly after finishing a video-call interview), wait a few seconds for **AI Evaluation** to finish — answers are scored automatically using **Google Gemini**, with **OpenRouter** and any added AI services as automatic backups. *(If scoring takes longer or cannot complete right away, your submitted answers remain safely saved for your **Company / Institution** to review or re-evaluate.)*
2. On the **Evaluation Complete** screen, review:
   - **Adjusted Score out of 100**, **Decision** (`Selected`, `Rejected`, or `Needs Review`), and **Grade** (`Excellent`, `Good`, `Fair`, or `Poor`).
   - **Raw Technical Score** and **Monitoring Deduction** *(shown as Proctoring Deduction on screen)*, if any warnings occurred *(deductions are capped at 40 points and balanced per warning type so minor brief issues do not erase your whole score; blank, skipped, or nonsense responses are also detected automatically)*.
   - **AI Summary** and **Question Breakdown** showing each question's score out of 100, **Correctness** (`/10`), **Completeness** (`/10`), **Clarity** (`/10`), your answer transcript, and per-question **AI Feedback**.
3. Click **Download PDF Report** to save your scorecard PDF locally — when email sending is configured and your profile has an email address, a copy is also emailed to you automatically.
4. Click **Return to Portal** or **Logout** when finished.
