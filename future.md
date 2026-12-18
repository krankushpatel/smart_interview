# Future Features Roadmap

Planned features saved for future implementation.

---

## Feature 1: Cross-Platform Live Interview Report & Immediate PDF Download

### Current Gap
- **Chrome (`web_portal`):** `exam-runner` polls `GET /student/evaluation/{session_id}` on completion, displays the live AI score, decision, summary, and Q&A breakdown, and offers an instant **`Download PDF Report`** button via `PdfGeneratorService` (`jsPDF`).
- **Zoom / Google Meet / Microsoft Teams:** `run_session_ai_evaluation_task` already runs in the background after `/meetings/bot-callback`, and `GET /student/evaluation/{session_id}` already serves evaluation data for those sessions—however:
  1. The Student Portal companion view (`step === 'meeting-live'` in `student.page.html` / `student.page.ts`) stops at `"Your interview has been completed"` and does not poll or render the evaluation report or PDF download button.
  2. The standalone email launcher waiting page (`/meetings/session-room` in `backend/app/meetings/routes.py`) stops polling at `state === 'completed'` with `"Interview Completed"`.
  3. Students who close the tab or log in later do not have a **"My Past Interview Reports"** view on the Student Portal to download past reports across attempts.

### Phase-by-Phase Implementation Plan

#### Phase 1: Backend Queued State, Reports History API & Standalone Session Evaluation
1. **Immediate `"queued"` status on meeting end:**
   - In `backend/app/meetings/routes.py` (`handle_bot_callback`) and `backend/app/services/meeting_service.py` (`schedule_zoom_duration_guard`), upsert `db.evaluations` with `status: "queued", done: False` before queuing `run_session_ai_evaluation_task` whenever submissions exist, so rapid companion polling never receives `not_started` during worker handoff.
2. **Organization visibility setting:**
   - Add `show_report_to_student: bool = True` to `DEFAULT_ORG_EXAM_SETTINGS` (`backend/app/services/settings_resolver.py`), `TenantExamSettingsPayload` (`backend/app/admin/routes.py`), and `admin-settings.component.ts`.
3. **Student past-reports API (`GET /student/my-reports`):**
   - Return chronological attempts (`session_id`, `attempt_number`, `mode`, `started_at`, `ended_at`, `ended_reason`, `evaluation_status`, `done`, `score`, `grade`, `decision`, `show_report_to_student`) in `backend/app/student/routes.py`.
   - Extend `GET /student/evaluation/{session_id}` with `mode`, `ended_reason`, `scoring_scope`, and `hidden_by_org` (omitting scores/answers when `show_report_to_student` is `False`).
4. **Token-verified standalone endpoint (`GET /meetings/session-evaluation`):**
   - Authenticate via `verify_session_room_token(tid, uname, sid, token)` and `is_tenant_active(db, tid)` in `backend/app/meetings/routes.py` so email-launched `/meetings/session-room` sessions can poll evaluation results safely without a portal JWT.

#### Phase 2: Shared Evaluation Report Component & Meeting Companion Tab
1. **Extract reusable `<app-evaluation-report>` component** (`frontend/src/app/pages/student/components/evaluation-report.component.ts`):
   - Consolidate loading spinner, error/timeout handling, score card (`adjusted_score/100`), decision & grade pill, proctoring penalty note, `scoring_scope` note (cutoff vs full assigned), AI summary, Q&A breakdown, and **`Download PDF Report`** (`PdfGeneratorService.generateFromResult(...)`).
   - Use `<app-evaluation-report>` inside `exam-runner.component.html`.
2. **Integrate into `meeting-live` (`student.page.ts` / `student.page.html`):**
   - When `meetingRoomState === 'completed'` (or `'terminated'` with submissions), poll `studentService.getEvaluation(sessionId)` every 2s (max 45 attempts; cancelled cleanly on `exitMeetingCompanion()` / `ngOnDestroy()`) and render `<app-evaluation-report>` inline inside the companion card.

#### Phase 3: Student Portal "My Past Interview Reports" Section
1. Add `getMyReports()` in `frontend/src/app/services/student.service.ts`.
2. Render a compact **"My Past Interview Reports"** card on `book-slot`, `blocked`, and `instructions` portal steps (hidden during active `exam` or pre-flight steps).
3. Clicking **`View & Download PDF`** fetches `/student/evaluation/{session_id}` and opens an inline report modal with `<app-evaluation-report>`.

#### Phase 4: Standalone Email Launcher (`/meetings/session-room`) Live Report & Print-to-PDF
1. Update `_SESSION_ROOM_TEMPLATE` in `backend/app/meetings/routes.py` so `state === 'completed'` transitions to polling `/meetings/session-evaluation` using the signed `session_room_token`.
2. Once evaluated, display Score, Grade/Decision, Summary, and Q&A breakdown, plus:
   - **`Print / Save as PDF`** button with `@media print` styling (`window.print()`) for instant client PDF saving without logging in.
   - **`Open Student Portal`** button (`/login`) to download the full jsPDF hexagon report from **My Past Interview Reports**.
3. Handle `hidden_by_org === true` and 0-submission exits cleanly.

#### Phase 5: Tests & Build Verification
1. Add automated tests (`backend/tests/test_cross_platform_live_reports.py`) covering `"queued"` upsert in `bot-callback`, `GET /student/my-reports`, `GET /meetings/session-evaluation` token security + tenant isolation, and `show_report_to_student = False`.
2. Verify full `backend/tests`, `bot-worker/tests`, frontend `node --test`, and `npm run build`.

### Open Decisions to Confirm Before Starting
1. Should Company Settings include the `"Show Live Report & PDF to Student"` toggle (default **ON**), or always show reports?
2. On `/meetings/session-room`, is Live Score + Print/Save PDF + Open Portal link sufficient, or should AI evaluation completion also auto-email the result report to the student?

---

## Feature 2: Admin Student Profile — "Send Slot Booking Email" Button

### Goal
Recover easily when a student deletes their onboarding credentials email (or needs a fresh self-scheduling link after Attempt 1 finishes, `Clear / Re-open Slot`, or `Max Attempts` increase) without relying on the 24-hour onboarding Face ID link.

### Planned Behavior
- Add a **`Send Slot Booking Email`** action in `student-profile-modal.component.ts` (and backend endpoint `POST /api/admin/students/{username}/send-slot-booking-email` in `backend/app/admin/routes.py`).
- Active when org `schedule_selection_mode == "student"`, student is not terminated, attempts remain (`attempts_taken < max_attempts`), and no active/missed slot blocks booking.
- Issues a fresh signed token link to `/meetings/face-register-page` (automatically bypassing Face ID scan when `face_registered == True` and opening Step 2 Slot Picker directly) plus the Student Portal `/login` URL.
