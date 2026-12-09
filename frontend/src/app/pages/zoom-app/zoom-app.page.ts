import { CommonModule } from '@angular/common';
import { HttpClient } from '@angular/common/http';
import { Component, ElementRef, OnDestroy, OnInit, ViewChild, inject } from '@angular/core';
import { FormsModule } from '@angular/forms';
import zoomSdk from '@zoom/appssdk';
import { lastValueFrom } from 'rxjs';
import { environment } from '../../../environments/environment';
import { AuthService } from '../../services/auth.service';
import { FaceIdService } from '../../services/face-id.service';
import { ProctorEngineService } from '../../services/proctor-engine.service';
import { StudentService } from '../../services/student.service';
import { PdfGeneratorService } from '../../services/pdf-generator.service';

type SidebarStage = 'login' | 'loading' | 'blocked' | 'ready' | 'exam' | 'finished' | 'terminated';

@Component({
  selector: 'app-zoom-app',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="zapp-shell">
      <header class="zapp-header">
        <div>
          <span class="zapp-brand">AI Interviewer</span>
          <span class="zapp-pill" [class.zoom]="zoomContext === 'inMeeting'">
            {{ zoomContext === 'inMeeting' ? 'Zoom In-Meeting' : 'Zoom App Sidebar' }}
          </span>
        </div>
        <div class="zapp-user" *ngIf="isStudentSignedIn">
          <span>&#64;{{ username }}</span>
          <button type="button" class="btn-link" (click)="logout()">Logout</button>
        </div>
      </header>

      <!-- INLINE CANDIDATE LOGIN (when opened inside Zoom WebView without active session) -->
      <section class="zapp-card" *ngIf="stage === 'login'">
        <h2>Candidate Sign-In</h2>
        <p class="sub">Sign in with your organization candidate credentials to sync your scheduled interview.</p>

        <div class="field">
          <label>Organization ID (Tenant)</label>
          <input type="text" [(ngModel)]="loginTenant" placeholder="e.g. default or acme" />
        </div>
        <div class="field">
          <label>Username</label>
          <input type="text" [(ngModel)]="loginUsername" placeholder="Enter candidate username" />
        </div>
        <div class="field">
          <label>Password</label>
          <input type="password" [(ngModel)]="loginPassword" placeholder="Enter password" (keyup.enter)="signIn()" />
        </div>

        <div class="msg-err" *ngIf="errorMsg">{{ errorMsg }}</div>

        <button type="button" class="btn-primary full" [disabled]="busy" (click)="signIn()">
          {{ busy ? 'Signing In...' : 'Sign In & Load Interview' }}
        </button>
      </section>

      <!-- LOADING -->
      <section class="zapp-card" *ngIf="stage === 'loading'">
        <h2>Loading Interview Session...</h2>
        <p class="sub">Checking schedule eligibility, proctoring settings, and Zoom SDK status.</p>
      </section>

      <!-- BLOCKED -->
      <section class="zapp-card" *ngIf="stage === 'blocked'">
        <span class="status-badge danger">Unavailable</span>
        <h2>Cannot Start Right Now</h2>
        <p class="sub">{{ statusData?.block_reason || errorMsg || 'You are not currently eligible to start.' }}</p>
        <div class="meta-box" *ngIf="statusData">
          <div><strong>Attempts:</strong> {{ statusData.attempts_taken }} / {{ statusData.max_attempts }}</div>
          <div *ngIf="statusData.effective_schedule?.schedule as sc">
            <strong>Window:</strong> {{ sc.start_time | date:'short' }} - {{ sc.end_time | date:'short' }}
          </div>
        </div>
        <button type="button" class="btn-secondary full" (click)="loadStatus()">Refresh Eligibility</button>
      </section>

      <!-- READY TO START -->
      <section class="zapp-card" *ngIf="stage === 'ready'">
        <div class="top-row">
          <span class="status-badge ok">Ready</span>
          <span class="chip" *ngIf="zoomSdkConfig?.has_video_sdk">Video SDK Active</span>
        </div>
        <h2>{{ studentName }}</h2>
        <p class="sub">Questions: {{ questions.length }} &middot; Timer: {{ questionSeconds }}s / question</p>

        <div class="cam-preview">
          <video #previewVideo autoplay muted playsinline></video>
          <span class="cam-hint" *ngIf="!camActive">Camera preview initializing...</span>
        </div>

        <div class="toggle-row">
          <button type="button" class="btn-secondary" (click)="toggleScreenShare()">
            {{ screenActive ? 'Stop Screen Relay' : 'Share Screen to Proctor' }}
          </button>
        </div>

        <div class="warn-banner" *ngIf="statusData && !statusData.face_registered">
          Face ID not yet registered. Complete one-time Face ID setup on the Student Portal before starting.
        </div>

        <div class="msg-err" *ngIf="errorMsg">{{ errorMsg }}</div>

        <button
          type="button"
          class="btn-primary full"
          [disabled]="busy || questions.length === 0 || (statusData && !statusData.face_registered)"
          (click)="startInterview()"
        >
          {{ busy ? 'Starting Session...' : 'Start Zoom Interview' }}
        </button>
      </section>

      <!-- ACTIVE INTERVIEW RUNNER -->
      <section class="zapp-card" *ngIf="stage === 'exam'">
        <div class="exam-bar">
          <span class="chip">Q {{ currentIndex + 1 }} / {{ questions.length }}</span>
          <span class="chip" [class.warn]="warningCount > 0">Strikes: {{ warningCount }} / {{ maxWarnings }}</span>
          <span class="chip timer" [class.low]="timeLeft <= 30">{{ formattedTime }}</span>
        </div>

        <div class="warn-banner" *ngIf="lastWarningMsg">{{ lastWarningMsg }}</div>

        <div class="video-mini">
          <video #examVideo autoplay muted playsinline></video>
        </div>

        <div class="q-meta">
          <span class="chip">{{ currentQ.category || 'General' }}</span>
          <span class="chip">{{ allowTyping ? 'Voice + Typing' : 'Voice Only' }}</span>
        </div>
        <h3 class="q-text" *ngIf="!currentQ.hide_from_student">{{ currentQ.question }}</h3>

        <div class="voice-row">
          <button type="button" class="btn-mic" [class.live]="listening" (click)="toggleDictation()">
            {{ listening ? 'Stop Dictation' : 'Speak Answer' }}
          </button>
        </div>

        <textarea
          rows="4"
          [(ngModel)]="answerText"
          [readonly]="!allowTyping"
          [placeholder]="allowTyping ? 'Speak or type your answer...' : 'Voice-only mode enabled - use Speak Answer'"
        ></textarea>

        <div class="msg-err" *ngIf="errorMsg">{{ errorMsg }}</div>

        <button type="button" class="btn-primary full" [disabled]="submitting" (click)="submitCurrent()">
          {{ submitting ? 'Submitting...' : (isLastQuestion ? 'Submit & Finish' : 'Next Question') }}
        </button>
      </section>

      <!-- TERMINATED -->
      <section class="zapp-card" *ngIf="stage === 'terminated'">
        <span class="status-badge danger">Session Terminated</span>
        <h2>Proctoring Limit Reached</h2>
        <p class="sub">{{ terminatedReason }}</p>
        <button type="button" class="btn-secondary full" (click)="loadStatus()">Back to Status</button>
      </section>

      <!-- FINISHED / EVALUATION -->
      <section class="zapp-card" *ngIf="stage === 'finished'">
        <span class="status-badge ok">{{ evalData?.done ? 'Evaluation Ready' : 'Submitted' }}</span>
        <h2>Interview Completed</h2>
        <p class="sub" *ngIf="!evalData?.done">Evaluating your responses...</p>
        <div class="score-box" *ngIf="evalData?.done && evalData?.final_result as fr">
          <div class="score-val">{{ fr.adjusted_score ?? fr.overall_score ?? '-' }} / 100</div>
          <div class="sub">{{ fr.decision || fr.recommendation || '' }}</div>
        </div>
        <button
          *ngIf="evalData?.done && evalData?.final_result"
          type="button"
          class="btn-primary full"
          [disabled]="downloadingPdf"
          (click)="downloadPdfReport()">
          {{ downloadingPdf ? 'Generating PDF...' : '📄 Download PDF Report' }}
        </button>
        <button type="button" class="btn-secondary full" (click)="loadStatus()">Return to Overview</button>
      </section>
    </div>
  `,
  styles: [`
    .zapp-shell { min-height: 100vh; padding: 14px; background: var(--bg-primary, #0b1120); color: var(--text-primary, #f1f5f9); font-family: inherit; max-width: 460px; margin: 0 auto; }
    .zapp-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; padding-bottom: 10px; border-bottom: 1px solid var(--border-color, #273244); }
    .zapp-brand { font-weight: 800; font-size: 1rem; margin-right: 8px; }
    .zapp-pill { font-size: 0.72rem; padding: 2px 8px; border-radius: 999px; background: rgba(59, 130, 246, 0.16); color: #60a5fa; font-weight: 600; }
    .zapp-pill.zoom { background: rgba(16, 185, 129, 0.16); color: #34d399; }
    .zapp-user { display: flex; align-items: center; gap: 8px; font-size: 0.8rem; color: var(--text-muted, #94a3b8); }
    .btn-link { background: transparent; border: none; color: var(--accent, #3b82f6); cursor: pointer; font-weight: 600; padding: 0; }
    .zapp-card { background: var(--bg-card, #111827); border: 1px solid var(--border-color, #273244); border-radius: 12px; padding: 16px; display: flex; flex-direction: column; gap: 10px; }
    .zapp-card h2 { margin: 0; font-size: 1.1rem; }
    .sub { margin: 0; font-size: 0.85rem; color: var(--text-muted, #94a3b8); }
    .field { display: flex; flex-direction: column; gap: 4px; }
    .field label { font-size: 0.78rem; font-weight: 600; color: var(--text-secondary, #cbd5e1); }
    .field input, textarea { background: var(--bg-primary, #0b1120); border: 1px solid var(--border-color, #273244); color: var(--text-primary, #f1f5f9); border-radius: 8px; padding: 8px 10px; font-size: 0.9rem; width: 100%; box-sizing: border-box; }
    .btn-primary { background: var(--accent, #2563eb); color: #fff; border: none; border-radius: 8px; padding: 10px 14px; font-weight: 700; cursor: pointer; }
    .btn-primary:disabled { opacity: 0.55; cursor: not-allowed; }
    .btn-secondary { background: transparent; color: var(--text-primary, #f1f5f9); border: 1px solid var(--border-color, #334155); border-radius: 8px; padding: 8px 12px; font-weight: 600; cursor: pointer; }
    .full { width: 100%; }
    .cam-preview { position: relative; width: 100%; height: 170px; background: #020617; border-radius: 10px; overflow: hidden; display: flex; align-items: center; justify-content: center; }
    .cam-preview video, .video-mini video { width: 100%; height: 100%; object-fit: cover; }
    .video-mini { width: 100%; height: 120px; background: #020617; border-radius: 8px; overflow: hidden; }
    .cam-hint { position: absolute; font-size: 0.78rem; color: #94a3b8; }
    .exam-bar, .q-meta, .top-row { display: flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; }
    .chip { font-size: 0.75rem; padding: 3px 8px; border-radius: 999px; background: rgba(148, 163, 184, 0.14); font-weight: 600; }
    .chip.warn { background: rgba(245, 158, 11, 0.2); color: #fbbf24; }
    .chip.timer.low { background: rgba(239, 68, 68, 0.2); color: #f87171; }
    .status-badge { display: inline-block; align-self: flex-start; font-size: 0.75rem; font-weight: 700; padding: 3px 10px; border-radius: 999px; }
    .status-badge.ok { background: rgba(16, 185, 129, 0.18); color: #34d399; }
    .status-badge.danger { background: rgba(239, 68, 68, 0.18); color: #f87171; }
    .q-text { margin: 4px 0; font-size: 0.98rem; line-height: 1.45; }
    .btn-mic { background: #1e293b; color: #e2e8f0; border: 1px solid #334155; border-radius: 8px; padding: 6px 12px; font-weight: 600; cursor: pointer; font-size: 0.84rem; }
    .btn-mic.live { background: rgba(239, 68, 68, 0.2); border-color: #ef4444; color: #fca5a5; }
    .warn-banner { padding: 8px 10px; border-radius: 8px; background: rgba(245, 158, 11, 0.16); color: #fbbf24; font-size: 0.82rem; font-weight: 600; }
    .msg-err { color: #f87171; font-size: 0.84rem; font-weight: 600; }
    .score-box { padding: 12px; border-radius: 10px; background: rgba(16, 185, 129, 0.1); text-align: center; }
    .score-val { font-size: 1.4rem; font-weight: 800; color: #34d399; }
    .meta-box { font-size: 0.84rem; display: flex; flex-direction: column; gap: 4px; color: var(--text-secondary, #cbd5e1); }
  `],
})
export class ZoomAppPage implements OnInit, OnDestroy {
  @ViewChild('previewVideo') previewVideoRef?: ElementRef<HTMLVideoElement>;
  @ViewChild('examVideo') examVideoRef?: ElementRef<HTMLVideoElement>;

  private http = inject(HttpClient);
  private auth = inject(AuthService);
  private studentService = inject(StudentService);
  private pdfGenerator = inject(PdfGeneratorService);
  downloadingPdf = false;
  private faceId = inject(FaceIdService);
  private proctor = inject(ProctorEngineService);

  stage: SidebarStage = 'loading';
  zoomContext = 'standalone';
  zoomSdkConfig: { has_video_sdk?: boolean; has_oauth?: boolean; has_jwt?: boolean } | null = null;
  videoSdkToken = '';

  loginTenant = 'default';
  loginUsername = '';
  loginPassword = '';

  statusData: any = null;
  questions: any[] = [];
  effectiveSettings: any = {};
  sessionId = '';
  currentIndex = 0;
  answerText = '';
  timeLeft = 300;
  warningCount = 0;
  lastWarningMsg = '';
  terminatedReason = '';
  evalData: any = null;

  busy = false;
  submitting = false;
  listening = false;
  camActive = false;
  screenActive = false;
  errorMsg = '';

  private camStream: MediaStream | null = null;
  private screenStream: MediaStream | null = null;
  private wsCam: WebSocket | null = null;
  private wsScreen: WebSocket | null = null;
  private wsCamTimer: any = null;
  private wsScreenTimer: any = null;
  private timerRef: any = null;
  private evalPollRef: any = null;
  private speechRec: any = null;

  async downloadPdfReport(): Promise<void> {
    if (!this.evalData || this.downloadingPdf) return;
    this.downloadingPdf = true;
    try {
      await this.pdfGenerator.generateFromResult(
        {
          ...this.evalData,
          student_name: this.evalData.student_name || this.studentName,
          username: this.evalData.username || this.username,
          session_id: this.evalData.session_id || this.sessionId,
        },
        '',
        true,
      );
    } finally {
      this.downloadingPdf = false;
    }
  }

  get isStudentSignedIn(): boolean {
    return Boolean(this.auth.getToken()) && this.auth.getRole() === 'student';
  }

  get username(): string {
    return this.statusData?.student?.username || this.auth.getUsername() || '';
  }

  get studentName(): string {
    return this.statusData?.student?.name || this.username || 'Candidate';
  }

  get currentQ(): any {
    return this.questions[this.currentIndex] || {};
  }

  get isLastQuestion(): boolean {
    return this.currentIndex >= this.questions.length - 1;
  }

  get allowTyping(): boolean {
    return this.effectiveSettings?.allow_typing !== false;
  }

  get maxWarnings(): number {
    return Number(this.effectiveSettings?.max_warnings || 5);
  }

  get questionSeconds(): number {
    return Math.max(30, Number(this.effectiveSettings?.question_timer_sec || 300));
  }

  get formattedTime(): string {
    const m = Math.floor(this.timeLeft / 60);
    const s = this.timeLeft % 60;
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  async ngOnInit(): Promise<void> {
    await this.initZoomClientSdk();
    if (!this.isStudentSignedIn) {
      this.stage = 'login';
      return;
    }
    await this.loadStatus();
  }

  ngOnDestroy(): void {
    this.cleanupExamMedia();
    this.stopPreviewStreams();
  }

  private async initZoomClientSdk(): Promise<void> {
    try {
      await zoomSdk.config({
        capabilities: ['getRunningContext', 'onMeetingConfigChanged'],
      });
      const ctx = await zoomSdk.getRunningContext();
      this.zoomContext = ctx?.context || 'zoom';
    } catch {
      this.zoomContext = 'standalone';
    }
  }

  async signIn(): Promise<void> {
    this.errorMsg = '';
    if (!this.loginUsername.trim() || !this.loginPassword) {
      this.errorMsg = 'Username and password are required.';
      return;
    }
    this.busy = true;
    try {
      const res = await this.auth.login(
        this.loginUsername.trim(),
        this.loginPassword,
        (this.loginTenant || 'default').trim().toLowerCase()
      );
      if (res.role !== 'student') {
        await this.auth.logout(false);
        this.errorMsg = 'Please sign in with a student/candidate account.';
        return;
      }
      await this.loadStatus();
    } catch (err: any) {
      this.errorMsg = err?.error?.detail || 'Sign-in failed.';
    } finally {
      this.busy = false;
    }
  }

  async logout(): Promise<void> {
    this.cleanupExamMedia();
    this.stopPreviewStreams();
    await this.auth.logout(false);
    this.stage = 'login';
  }

  async loadStatus(): Promise<void> {
    this.stage = 'loading';
    this.errorMsg = '';
    try {
      const [status, sdkCfg] = await Promise.all([
        this.studentService.getExamStatus(),
        lastValueFrom(this.http.get<any>(`${environment.apiUrl}/meetings/zoom/config`)).catch(() => null),
      ]);
      this.statusData = status;
      this.zoomSdkConfig = sdkCfg;
      this.effectiveSettings = status?.effective_settings || {};

      if (!status?.is_eligible) {
        this.stage = 'blocked';
        return;
      }
      const qRes = await this.studentService.getExamQuestions();
      this.questions = qRes?.questions || [];
      this.stage = 'ready';
      await this.initCameraPreview();
    } catch (err: any) {
      this.errorMsg = err?.error?.detail || 'Unable to verify interview eligibility.';
      this.stage = this.isStudentSignedIn ? 'blocked' : 'login';
    }
  }

  private async initCameraPreview(): Promise<void> {
    try {
      if (!this.camStream) {
        this.camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: true });
      }
      this.camActive = true;
      setTimeout(() => {
        if (this.previewVideoRef?.nativeElement && this.camStream) {
          this.previewVideoRef.nativeElement.srcObject = this.camStream;
        }
      }, 40);
    } catch {
      this.camActive = false;
    }
  }

  async toggleScreenShare(): Promise<void> {
    if (this.screenActive) {
      this.stopScreenShare();
      return;
    }
    try {
      this.screenStream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
      this.screenActive = true;
      this.screenStream.getVideoTracks().forEach((t) => {
        t.onended = () => {
          this.screenActive = false;
        };
      });
    } catch {
      this.screenActive = false;
    }
  }

  async startInterview(): Promise<void> {
    if (this.busy || this.questions.length === 0) return;
    this.busy = true;
    this.errorMsg = '';
    try {
      const startRes = await this.studentService.startExam(this.questions.length);
      this.sessionId = startRes.session_id;
      this.effectiveSettings = startRes.effective_settings || this.effectiveSettings;
      this.currentIndex = 0;
      this.answerText = '';
      this.warningCount = 0;
      this.lastWarningMsg = '';
      this.terminatedReason = '';
      this.evalData = null;

      if (this.zoomSdkConfig?.has_video_sdk) {
        const tid = this.statusData?.student?.tenant_id || this.auth.getTenantId();
        const tokRes = await lastValueFrom(
          this.http.post<any>(`${environment.apiUrl}/meetings/zoom/session-token`, {
            user_identity: this.username,
            session_name: `${tid}_zoom_${this.sessionId}`,
            role: 0,
          })
        ).catch(() => null);
        this.videoSdkToken = tokRes?.token || '';
      }

      this.stage = 'exam';
      setTimeout(() => {
        if (this.examVideoRef?.nativeElement && this.camStream) {
          this.examVideoRef.nativeElement.srcObject = this.camStream;
        }
      }, 40);

      this.startWsRelays();
      this.proctor.start({
        sessionId: this.sessionId,
        mode: 'meeting',
        maxWarnings: this.maxWarnings,
        videoElement: this.camActive ? this.examVideoRef?.nativeElement : null,
        onWarning: (msg, count) => {
          this.warningCount = count;
          this.lastWarningMsg = msg;
        },
        onTerminate: (reason) => {
          this.terminatedReason = reason;
          this.cleanupExamMedia();
          this.stage = 'terminated';
        },
      });
      this.startTimer();
    } catch (err: any) {
      this.errorMsg = err?.error?.detail || 'Could not start exam session.';
    } finally {
      this.busy = false;
    }
  }

  async submitCurrent(): Promise<void> {
    if (this.submitting || this.stage !== 'exam') return;
    this.submitting = true;
    this.errorMsg = '';
    this.stopDictation();
    const q = this.currentQ;
    try {
      await this.studentService.submitAnswer({
        session_id: this.sessionId,
        question_id: q.question_id,
        question_text: q.question || '[Image Question]',
        question_category: q.category || 'General',
        answer: this.answerText,
        answered_count: this.currentIndex + 1,
        next_question_index: Math.min(this.questions.length, this.currentIndex + 2),
      });

      if (this.isLastQuestion) {
        const endRes = await this.studentService.endExam({ session_id: this.sessionId, completed: true });
        this.cleanupExamMedia();
        this.stopPreviewStreams();
        this.stage = 'finished';
        if (endRes?.evaluation_status !== 'none') {
          this.startEvaluationPolling();
        }
      } else {
        this.currentIndex++;
        this.answerText = '';
        this.startTimer();
      }
    } catch (err: any) {
      this.errorMsg = err?.error?.detail || 'Failed to submit answer.';
    } finally {
      this.submitting = false;
    }
  }

  toggleDictation(): void {
    if (this.listening) {
      this.stopDictation();
      return;
    }
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SR) {
      this.errorMsg = 'Speech recognition is unavailable in this browser.';
      return;
    }
    this.speechRec = new SR();
    this.speechRec.continuous = true;
    this.speechRec.interimResults = false;
    this.speechRec.lang = 'en-US';
    this.speechRec.onresult = (ev: any) => {
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        if (ev.results[i].isFinal) {
          const chunk = ev.results[i][0]?.transcript || '';
          this.answerText = (this.answerText ? `${this.answerText} ` : '') + chunk.trim();
        }
      }
    };
    this.speechRec.onend = () => {
      this.listening = false;
    };
    this.speechRec.start();
    this.listening = true;
  }

  private startWsRelays(): void {
    const tid = encodeURIComponent((this.statusData?.student?.tenant_id || this.auth.getTenantId() || 'default').trim().toLowerCase());
    const uname = encodeURIComponent(this.username.trim());
    const token = this.auth.getToken();
    if (!token || !uname) return;
    const qs = `?token=${encodeURIComponent(token)}`;

    try {
      this.wsCam = new WebSocket(`${environment.wsUrl}/ws/stream-camera/${tid}/${uname}${qs}`);
      this.wsCamTimer = setInterval(() => {
        const video = this.examVideoRef?.nativeElement;
        if (!video || !video.videoWidth || this.wsCam?.readyState !== WebSocket.OPEN) return;
        const snap = this.faceId.captureSnapshot(video, 320, 0.55);
        if (snap) this.wsCam.send(snap);
      }, 1500);
    } catch {}

    if (this.screenStream) {
      try {
        this.wsScreen = new WebSocket(`${environment.wsUrl}/ws/stream-screen/${tid}/${uname}${qs}`);
        const screenVid = document.createElement('video');
        screenVid.srcObject = this.screenStream;
        screenVid.muted = true;
        void screenVid.play().catch(() => {});
        this.wsScreenTimer = setInterval(() => {
          if (!screenVid.videoWidth || this.wsScreen?.readyState !== WebSocket.OPEN) return;
          const snap = this.faceId.captureSnapshot(screenVid, 640, 0.55);
          if (snap) this.wsScreen.send(snap);
        }, 2000);
      } catch {}
    }
  }

  private startTimer(): void {
    this.stopTimer();
    this.timeLeft = this.questionSeconds;
    this.timerRef = setInterval(() => {
      if (this.timeLeft > 0) {
        this.timeLeft--;
      } else {
        void this.submitCurrent();
      }
    }, 1000);
  }

  private stopTimer(): void {
    if (this.timerRef) {
      clearInterval(this.timerRef);
      this.timerRef = null;
    }
  }

  private stopDictation(): void {
    this.listening = false;
    try {
      this.speechRec?.stop();
    } catch {}
    this.speechRec = null;
  }

  private startEvaluationPolling(): void {
    if (this.evalPollRef) clearTimeout(this.evalPollRef);
    let attempts = 0;
    const poll = async () => {
      attempts++;
      try {
        const res = await this.studentService.getEvaluation(this.sessionId);
        this.evalData = res;
        if (res?.done || res?.status === 'done' || res?.status === 'failed' || attempts >= 45) return;
      } catch {
        if (attempts >= 10) return;
      }
      this.evalPollRef = setTimeout(poll, 2000);
    };
    void poll();
  }

  private stopScreenShare(): void {
    this.screenActive = false;
    if (this.screenStream) {
      this.screenStream.getTracks().forEach((t) => t.stop());
      this.screenStream = null;
    }
  }

  private stopPreviewStreams(): void {
    this.camActive = false;
    if (this.camStream) {
      this.camStream.getTracks().forEach((t) => t.stop());
      this.camStream = null;
    }
    this.stopScreenShare();
  }

  private cleanupExamMedia(): void {
    this.stopTimer();
    if (this.evalPollRef) {
      clearTimeout(this.evalPollRef);
      this.evalPollRef = null;
    }
    this.stopDictation();
    this.proctor.stop();
    if (this.wsCamTimer) {
      clearInterval(this.wsCamTimer);
      this.wsCamTimer = null;
    }
    if (this.wsScreenTimer) {
      clearInterval(this.wsScreenTimer);
      this.wsScreenTimer = null;
    }
    if (this.wsCam) {
      try { this.wsCam.close(); } catch {}
      this.wsCam = null;
    }
    if (this.wsScreen) {
      try { this.wsScreen.close(); } catch {}
      this.wsScreen = null;
    }
  }
}
