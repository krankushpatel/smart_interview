import { Component, ElementRef, OnDestroy, OnInit, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Subscription } from 'rxjs';
import { AuthService } from '../../services/auth.service';
import { FaceIdService } from '../../services/face-id.service';
import { ProctorEngineService } from '../../services/proctor-engine.service';
import { StudentService } from '../../services/student.service';
import { WebRtcService } from '../../services/webrtc.service';
import { ExamRunnerComponent } from './exam-runner.component';

type PortalStep =
  | 'loading'
  | 'blocked'
  | 'instructions'
  | 'face-register'
  | 'mic-check'
  | 'camera-check'
  | 'ready'
  | 'meeting-live'
  | 'exam';

@Component({
  selector: 'app-student',
  standalone: true,
  imports: [CommonModule, FormsModule, ExamRunnerComponent],
  template: `
    <div class="portal-wrap">
      <div class="portal-card" *ngIf="step === 'loading'">
        <h2>Checking Exam Eligibility...</h2>
        <p class="sub">Verifying your attempts, schedule window, and Face ID status.</p>
      </div>

      <!-- BLOCKED SCREEN (Checks 1 & 2) -->
      <div class="portal-card blocked" *ngIf="step === 'blocked'">
        <div class="status-badge danger">Access Restricted</div>
        <h2>Cannot Start Exam Right Now</h2>
        <p class="reason">{{ statusData?.block_reason }}</p>

        <div class="info-box">
          <div><strong>Attempts Used:</strong> {{ statusData?.attempts_taken }} / {{ statusData?.max_attempts }}</div>
          <ng-container *ngIf="statusData?.effective_schedule?.schedule as sc">
            <div><strong>Start Time:</strong> {{ sc.start_time | date:'medium' }}</div>
            <div><strong>End Time:</strong> {{ sc.end_time | date:'medium' }}</div>
            <div *ngIf="sc.topics?.length"><strong>Topics:</strong> {{ sc.topics.join(', ') }}</div>
          </ng-container>
        </div>

        <div class="actions">
          <button type="button" class="btn-secondary" (click)="loadStatus()">↻ Refresh Status</button>
          <button type="button" class="btn-danger" (click)="auth.logout()">Logout</button>
        </div>
      </div>

      <!-- STEP 1: INSTRUCTIONS + FACE REGISTRATION GATE (Check 3) -->
      <div class="portal-card" *ngIf="step === 'instructions'">
        <div class="head-row">
          <div>
            <h2>Exam Instructions</h2>
            <p class="sub">Welcome, <strong>{{ studentName }}</strong> &middot; Attempts: {{ statusData?.attempts_taken }}/{{ statusData?.max_attempts }}</p>
          </div>
          <span class="status-badge" [class.ok]="faceRegistered" [class.warn]="!faceRegistered">
            {{ faceRegistered ? 'Face ID Registered' : 'Face ID Required' }}
          </span>
        </div>

        <div class="alert-banner" *ngIf="!faceRegistered">
          <div>
            <strong>One-Time Face Registration Required</strong>
            <p>Register your face once before proceeding to Microphone &amp; Camera checks.</p>
          </div>
          <button type="button" class="btn-primary" (click)="openFaceRegister()">Register My Face</button>
        </div>

        <ol class="rules-list">
          <li>Ensure you are in a quiet, well-lit room with no one else present.</li>
          <li>Do not switch tabs, minimize the browser, or open external applications.</li>
          <li>Your camera, microphone, and screen may be recorded for proctoring.</li>
          <li>Violations are logged automatically and may result in exam termination.</li>
        </ol>

        <label class="accept-box">
          <input type="checkbox" [(ngModel)]="instructionsAccepted" />
          <span>I have read and understood all instructions and permit camera/microphone access.</span>
        </label>

        <div class="actions">
          <button
            type="button"
            class="btn-primary"
            [disabled]="!instructionsAccepted || !faceRegistered"
            (click)="goToMicCheck()"
          >
            {{ faceRegistered ? 'Proceed to Voice Check →' : 'Register Face First to Proceed' }}
          </button>
        </div>
      </div>

      <!-- STEP 1.5: ONE-TIME FACE REGISTRATION -->
      <div class="portal-card" *ngIf="step === 'face-register'">
        <h2>One-Time Face Registration</h2>
        <p class="sub">Look straight at the camera in good lighting and capture your Face ID.</p>

        <div class="video-box">
          <video #faceVideo autoplay muted playsinline></video>
        </div>
        <div class="msg-err" *ngIf="mediaErr">{{ mediaErr }}</div>

        <div class="actions">
          <button type="button" class="btn-secondary" (click)="stopMedia(); step = 'instructions'">← Back</button>
          <button type="button" class="btn-primary" [disabled]="busy" (click)="captureAndRegisterFace()">
            {{ busy ? 'Saving Face ID...' : 'Capture & Register Face' }}
          </button>
        </div>
      </div>

      <!-- STEP 2: VOICE / MICROPHONE CHECK (Check 4) -->
      <div class="portal-card" *ngIf="step === 'mic-check'">
        <h2>Voice &amp; Microphone Check</h2>
        <p class="sub">Please read this sentence clearly into your microphone:</p>
        <div class="quote-box">"My name is <strong>{{ studentName }}</strong> and I am ready for the test"</div>

        <div class="mic-bar-wrap">
          <div class="mic-bar-fill" [style.width.%]="micLevel"></div>
        </div>
        <div class="heard-box" *ngIf="micTranscript">Heard: <em>"{{ micTranscript }}"</em></div>
        <div class="msg-err" *ngIf="mediaErr">{{ mediaErr }}</div>
        <div class="msg-ok" *ngIf="micPassed">Microphone &amp; voice verified!</div>

        <div class="actions">
          <button type="button" class="btn-secondary" (click)="stopMedia(); step = 'instructions'">← Back</button>
          <button type="button" class="btn-secondary" *ngIf="!micTesting && !micPassed" (click)="startMicCheck()">Start Voice Check</button>
          <button type="button" class="btn-secondary" *ngIf="micTesting" (click)="completeMicManually()">Confirm Voice Works</button>
          <button type="button" class="btn-primary" [disabled]="!micPassed" (click)="goToCameraCheck()">
            Proceed to Camera Check →
          </button>
        </div>
      </div>

      <!-- STEP 3: CAMERA & FACE UNLOCK CHECK (Check 5) -->
      <div class="portal-card" *ngIf="step === 'camera-check'">
        <h2>Camera &amp; Face Verification</h2>
        <p class="sub">Confirm your camera feed is clear before starting the Web Portal exam.</p>

        <div class="video-box">
          <video #camCheckVideo autoplay muted playsinline></video>
        </div>
        <div class="msg-err" *ngIf="mediaErr">{{ mediaErr }}</div>
        <div class="msg-ok" *ngIf="cameraVerified">Face &amp; Camera verified!</div>

        <div class="actions">
          <button type="button" class="btn-secondary" (click)="stopMedia(); step = 'mic-check'">← Back</button>
          <button type="button" class="btn-secondary" *ngIf="!cameraVerified" [disabled]="busy" (click)="verifyCameraFace()">
            {{ busy ? 'Verifying...' : 'Verify Camera & Face' }}
          </button>
          <button type="button" class="btn-primary" [disabled]="!cameraVerified" (click)="enterReadyGate()">
            Continue →
          </button>
        </div>
      </div>

      <!-- STEP 4: READY GATE (ALL 4 MODES) -->
      <div class="portal-card" *ngIf="step === 'ready'">
        <div class="status-badge ok">All Pre-Exam Checks Passed</div>
        <h2>Ready for {{ providerLabel }} Exam</h2>
        <div class="info-box">
          <div><strong>Candidate:</strong> {{ studentName }} (&#64;{{ statusData?.student?.username }})</div>
          <div><strong>Exam Mode:</strong> {{ providerLabel }}</div>
          <div><strong>Attempts:</strong> {{ statusData?.attempts_taken }} / {{ statusData?.max_attempts }}</div>
          <div><strong>Question Timer:</strong> {{ statusData?.effective_settings?.question_timer_sec || 300 }} sec / question</div>
          <div *ngIf="scheduledProvider === 'web_portal'">
            <strong>Typed Answers:</strong> {{ statusData?.effective_settings?.allow_typing ? 'Allowed' : 'Voice Only' }}
          </div>
          <div *ngIf="scheduledProvider !== 'web_portal'">
            <strong>AI Interview Bot:</strong> Joins automatically and conducts + records the interview in {{ providerLabel }}. Keep this tab open for live proctoring notices.
          </div>
        </div>
        <div class="msg-err" *ngIf="mediaErr">{{ mediaErr }}</div>
        <div class="actions">
          <button type="button" class="btn-primary" [disabled]="busy" (click)="launchPortalExam()">
            {{ busy ? 'Launching...' : (scheduledProvider === 'web_portal' ? 'Start Web Portal Exam →' : 'Launch ' + providerLabel + ' & Start Bot →') }}
          </button>
        </div>
      </div>

      <!-- STEP 5A: MEETING COMPANION VIEW (ZOOM / GOOGLE MEET / TEAMS) -->
      <div class="portal-card" *ngIf="step === 'meeting-live' && meetingInfo">
        <div class="head-row">
          <div>
            <div class="status-badge ok">{{ providerLabel }} Session Active</div>
            <h2>Interview Running in {{ providerLabel }}</h2>
          </div>
          <span class="status-badge" [class.ok]="meetingInfo.bot_dispatched" [class.warn]="!meetingInfo.bot_dispatched">
            {{ meetingInfo.bot_dispatched ? 'AI Interview Bot Dispatched' : 'Bot Dispatch Pending' }}
          </span>
        </div>

        <p class="sub">
          Your {{ providerLabel }} interview window has opened and your session is being tracked live. Keep this companion tab open until the interview concludes.
        </p>

        <div class="msg-ok" *ngIf="meetingProctorNotice" style="margin-bottom: 12px;">
          <strong>Proctor Message:</strong> {{ meetingProctorNotice }}
        </div>
        <div class="msg-err" *ngIf="meetingWarningMsg">{{ meetingWarningMsg }}</div>
        <div class="msg-err" *ngIf="meetingInfo.bot_error">Bot notice: {{ meetingInfo.bot_error }}</div>

        <div class="info-box">
          <div><strong>Session ID:</strong> {{ meetingInfo.session_id }}</div>
          <div><strong>Companion Warnings:</strong> {{ meetingWarnings }} / {{ statusData?.effective_settings?.max_warnings || 5 }}</div>
          <div><strong>Proctor Audio Link:</strong> Connected (two-way admin voice &amp; chat enabled)</div>
        </div>

        <div class="video-box" *ngIf="meetingCamActive">
          <video #meetingVideo autoplay muted playsinline></video>
        </div>

        <div class="actions">
          <a
            *ngIf="meetingInfo.redirect_url"
            [href]="meetingInfo.redirect_url"
            target="_blank"
            rel="noopener"
            class="btn-primary"
            style="text-decoration:none;display:inline-flex;align-items:center;"
          >
            Open {{ providerLabel }} Window ↗
          </a>
          <button type="button" class="btn-secondary" (click)="exitMeetingCompanion()">Back &amp; Refresh Status</button>
        </div>
      </div>

      <!-- STEP 5B: ACTIVE WEB PORTAL RUNNER -->
      <app-exam-runner
        *ngIf="step === 'exam'"
        [sessionId]="activeSessionId"
        [questions]="examQuestions"
        [effectiveSettings]="examEffectiveSettings"
        [username]="statusData?.student?.username || auth.getUsername() || ''"
        [tenantId]="statusData?.student?.tenant_id || auth.getTenantId()"
        (exited)="loadStatus()"
      ></app-exam-runner>
    </div>
  `,
  styles: [`
    .portal-wrap { min-height: calc(100vh - 64px); background: var(--bg-primary); color: var(--text-primary); padding: 28px 16px; display: flex; justify-content: center; align-items: flex-start; }
    .portal-card { width: 100%; max-width: 700px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 16px; padding: 26px; h2 { margin: 0 0 8px; } }
    .head-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }
    .sub { color: var(--text-secondary); margin: 0 0 14px; font-size: 0.92rem; }
    .reason { color: var(--danger); font-weight: 600; margin-bottom: 16px; }
    .status-badge { display: inline-block; padding: 4px 12px; border-radius: 999px; font-size: 0.78rem; font-weight: 700; margin-bottom: 10px; &.ok { background: rgba(16,185,129,0.15); color: #10b981; } &.warn { background: rgba(245,158,11,0.15); color: #f59e0b; } &.danger { background: rgba(239,68,68,0.15); color: var(--danger); } }
    .alert-banner { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; padding: 14px; border-radius: 10px; background: rgba(245,158,11,0.12); border: 1px solid rgba(245,158,11,0.4); margin-bottom: 16px; p { margin: 4px 0 0; font-size: 0.84rem; color: var(--text-secondary); } }
    .info-box { display: grid; gap: 6px; padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); margin-bottom: 16px; font-size: 0.9rem; }
    .rules-list { margin: 0 0 16px; padding-left: 20px; color: var(--text-secondary); line-height: 1.7; font-size: 0.92rem; }
    .accept-box { display: flex; align-items: center; gap: 10px; padding: 12px 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); cursor: pointer; font-size: 0.88rem; margin-bottom: 16px; }
    .video-box { width: 100%; max-width: 480px; margin: 0 auto 14px; border-radius: 12px; overflow: hidden; background: #020617; border: 1px solid var(--border-color); video { width: 100%; display: block; max-height: 300px; object-fit: cover; } }
    .quote-box { padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); text-align: center; font-size: 0.98rem; margin-bottom: 14px; }
    .mic-bar-wrap { height: 12px; border-radius: 999px; background: var(--bg-primary); border: 1px solid var(--border-color); overflow: hidden; margin-bottom: 12px; }
    .mic-bar-fill { height: 100%; background: #10b981; transition: width 0.08s linear; }
    .heard-box { font-size: 0.86rem; color: var(--text-secondary); margin-bottom: 10px; }
    .msg-err { padding: 10px 12px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; margin-bottom: 12px; }
    .msg-ok { padding: 10px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.86rem; margin-top: 12px; }
    .actions { display: flex; justify-content: flex-end; gap: 10px; flex-wrap: wrap; }
    .btn-primary { padding: 10px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.55; cursor: not-allowed; } }
    .btn-secondary { padding: 10px 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
    .btn-danger { padding: 10px 16px; border: none; border-radius: 8px; background: var(--danger); color: #fff; font-weight: 600; cursor: pointer; }
  `],
})
export class StudentPage implements OnInit, OnDestroy {
  readonly auth = inject(AuthService);
  private studentService = inject(StudentService);
  private faceId = inject(FaceIdService);
  private webrtc = inject(WebRtcService);
  private proctor = inject(ProctorEngineService);

  @ViewChild('faceVideo') faceVideoRef?: ElementRef<HTMLVideoElement>;
  @ViewChild('camCheckVideo') camCheckVideoRef?: ElementRef<HTMLVideoElement>;
  @ViewChild('meetingVideo') meetingVideoRef?: ElementRef<HTMLVideoElement>;

  step: PortalStep = 'loading';
  statusData: any = null;
  instructionsAccepted = false;
  faceRegistered = false;

  micTesting = false;
  micPassed = false;
  micLevel = 0;
  micTranscript = '';
  cameraVerified = false;
  busy = false;
  mediaErr = '';
  activeSessionId = '';
  examQuestions: any[] = [];
  examEffectiveSettings: any = {};
  meetingInfo: any = null;
  meetingCamActive = false;
  meetingWarnings = 0;
  meetingWarningMsg = '';
  meetingProctorNotice = '';

  private activeStream: MediaStream | null = null;
  private meetingStream: MediaStream | null = null;
  private meetingNoticeSub?: Subscription;
  private rafId: number | null = null;
  private audioCtx: AudioContext | null = null;
  private speechRec: any = null;

  get scheduledProvider(): string {
    return (
      this.statusData?.effective_schedule?.schedule?.conferencing_provider ||
      this.statusData?.effective_settings?.conferencing_provider ||
      'web_portal'
    );
  }

  get providerLabel(): string {
    const map: Record<string, string> = {
      web_portal: 'Web Portal',
      zoom: 'Zoom Meeting',
      google_meet: 'Google Meet',
      teams: 'Microsoft Teams',
    };
    return map[this.scheduledProvider] || 'Web Portal';
  }

  get studentName(): string {
    return this.statusData?.student?.name || this.auth.getName() || 'Student';
  }

  async ngOnInit(): Promise<void> {
    await this.loadStatus();
  }

  ngOnDestroy(): void {
    this.stopMedia();
    this.stopMeetingCompanion();
  }

  async loadStatus(): Promise<void> {
    this.stopMeetingCompanion();
    this.step = 'loading';
    try {
      this.statusData = await this.studentService.getExamStatus();
      this.faceRegistered = Boolean(this.statusData.face_registered);
      this.step = this.statusData.is_eligible ? 'instructions' : 'blocked';
    } catch {
      this.statusData = { block_reason: 'Could not verify exam eligibility. Please log in again.', attempts_taken: 0, max_attempts: 0 };
      this.step = 'blocked';
    }
  }

  async openFaceRegister(): Promise<void> {
    this.mediaErr = '';
    this.step = 'face-register';
    void this.faceId.ensureLoaded().catch(() => {});
    setTimeout(() => this.startCamera(this.faceVideoRef?.nativeElement), 50);
  }

  private async startCamera(videoEl?: HTMLVideoElement): Promise<void> {
    this.stopMedia();
    try {
      this.activeStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false });
      if (videoEl) {
        videoEl.srcObject = this.activeStream;
      }
    } catch {
      this.mediaErr = 'Camera access denied. Please allow camera permission.';
    }
  }

  async captureAndRegisterFace(): Promise<void> {
    const video = this.faceVideoRef?.nativeElement;
    if (!video || !video.videoWidth) {
      this.mediaErr = 'Camera is not ready yet.';
      return;
    }
    this.busy = true;
    this.mediaErr = '';
    try {
      const lum = this.faceId.getAverageBrightness(video);
      if (lum < 22) {
        this.mediaErr = 'Environment is too dark. Please turn on a front light and try again.';
        return;
      }

      const samples: number[][] = [];
      for (let i = 0; i < 3; i++) {
        const res = await this.faceId.inspectFrame(video, true);
        if (res.faceCount > 1) {
          this.mediaErr = 'Multiple faces detected. Only the candidate may appear during Face ID registration.';
          return;
        }
        if (res.descriptor) {
          samples.push(res.descriptor);
        }
        if (i < 2) {
          await new Promise((r) => setTimeout(r, 150));
        }
      }

      if (samples.length === 0) {
        this.mediaErr = 'No clear face detected in frame. Center your face inside the camera view and retry.';
        return;
      }

      const avg = this.faceId.averageDescriptors(samples);
      const photoB64 = this.faceId.captureSnapshot(video, 360, 0.85);
      await this.studentService.registerFace({
        face_descriptor: avg,
        face_descriptors: samples,
        face_photo_b64: photoB64,
      });
      this.faceRegistered = true;
      this.stopMedia();
      this.step = 'instructions';
    } catch (e: any) {
      this.mediaErr = e?.error?.detail || 'Face registration failed.';
    } finally {
      this.busy = false;
    }
  }

  goToMicCheck(): void {
    this.mediaErr = '';
    this.step = 'mic-check';
  }

  async startMicCheck(): Promise<void> {
    this.mediaErr = '';
    this.micTranscript = '';
    this.micTesting = true;
    try {
      this.activeStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
      this.audioCtx = new AudioContext();
      const src = this.audioCtx.createMediaStreamSource(this.activeStream);
      const analyser = this.audioCtx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);
      const data = new Uint8Array(analyser.frequencyBinCount);
      let heardVoiceFrames = 0;

      const tick = () => {
        if (!this.micTesting) return;
        analyser.getByteFrequencyData(data);
        const avg = data.reduce((a, b) => a + b, 0) / data.length;
        this.micLevel = Math.min(100, Math.round(avg * 2.2));
        if (this.micLevel > 15) heardVoiceFrames++;
        if (heardVoiceFrames >= 12 && !this.micPassed) {
          this.micPassed = true;
          this.stopMedia();
        }
        this.rafId = requestAnimationFrame(tick);
      };
      this.rafId = requestAnimationFrame(tick);

      const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
      if (SR) {
        this.speechRec = new SR();
        this.speechRec.lang = 'en-US';
        this.speechRec.onresult = (ev: any) => {
          this.micTranscript = ev.results?.[0]?.[0]?.transcript || '';
          if (this.micTranscript.trim().length > 3) {
            this.micPassed = true;
            this.stopMedia();
          }
        };
        this.speechRec.start();
      }
    } catch {
      this.micTesting = false;
      this.mediaErr = 'Microphone access denied. Please allow microphone permission.';
    }
  }

  completeMicManually(): void {
    this.micPassed = true;
    this.stopMedia();
  }

  goToCameraCheck(): void {
    this.mediaErr = '';
    this.cameraVerified = false;
    this.step = 'camera-check';
    void this.faceId.ensureLoaded().catch(() => {});
    setTimeout(() => this.startCamera(this.camCheckVideoRef?.nativeElement), 50);
  }

  async verifyCameraFace(): Promise<void> {
    const video = this.camCheckVideoRef?.nativeElement;
    if (!video || !video.videoWidth) {
      this.mediaErr = 'Camera is not ready yet.';
      return;
    }
    this.busy = true;
    this.mediaErr = '';
    try {
      const det = await this.faceId.inspectFrame(video, true);
      if (det.faceCount === 0) {
        this.mediaErr = 'No face detected. Look straight into the camera.';
        return;
      }
      if (det.faceCount > 1) {
        this.mediaErr = 'Multiple faces detected. Only the registered candidate is allowed.';
        return;
      }
      if (!det.descriptor) {
        this.mediaErr = 'Could not extract facial descriptor. Please improve lighting and try again.';
        return;
      }

      const snap = this.faceId.captureSnapshot(video, 320, 0.78);
      const res = await this.studentService.verifyFace({
        face_descriptor: det.descriptor,
        context: 'pre_exam',
        snapshot_b64: snap,
      });
      if (res.matched) {
        this.cameraVerified = true;
      } else {
        this.mediaErr = 'Face mismatch detected. Please look directly at the camera or re-register Face ID.';
      }
    } catch (e: any) {
      this.mediaErr = e?.error?.detail || 'Face verification failed.';
    } finally {
      this.busy = false;
    }
  }

  enterReadyGate(): void {
    this.stopMedia();
    this.step = 'ready';
  }

  async launchPortalExam(): Promise<void> {
    this.busy = true;
    this.mediaErr = '';
    try {
      if (this.scheduledProvider !== 'web_portal') {
        const res = await this.studentService.launchMeeting();
        this.meetingInfo = res;
        this.step = 'meeting-live';
        if (res?.redirect_url) {
          window.open(res.redirect_url, '_blank', 'noopener');
        }
        await this.startMeetingCompanion(res.session_id);
        return;
      }

      const qRes = await this.studentService.getExamQuestions();
      const questions = qRes.questions || [];
      if (questions.length === 0) {
        this.mediaErr = 'No questions found for your organization/group yet. Contact your administrator.';
        return;
      }
      const startRes = await this.studentService.startExam(questions.length);
      this.activeSessionId = startRes.session_id;
      this.examEffectiveSettings = startRes.effective_settings || this.statusData?.effective_settings || {};
      this.examQuestions = questions;
      this.step = 'exam';
    } catch (e: any) {
      this.mediaErr = e?.error?.detail || 'Could not start exam.';
    } finally {
      this.busy = false;
    }
  }

  private async startMeetingCompanion(sessionId: string): Promise<void> {
    this.stopMeetingCompanion();
    this.meetingWarnings = 0;
    this.meetingWarningMsg = '';
    this.meetingProctorNotice = '';
    const tid = this.statusData?.student?.tenant_id || this.auth.getTenantId();
    const uname = this.statusData?.student?.username || this.auth.getUsername() || '';

    try {
      this.meetingStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false });
      this.meetingCamActive = true;
      setTimeout(() => {
        if (this.meetingVideoRef?.nativeElement && this.meetingStream) {
          this.meetingVideoRef.nativeElement.srcObject = this.meetingStream;
        }
      }, 60);
    } catch {
      this.meetingStream = null;
      this.meetingCamActive = false;
    }

    this.meetingNoticeSub = this.webrtc.proctorMessage$.subscribe((msg) => {
      if (msg) this.meetingProctorNotice = msg;
    });
    if (uname) {
      this.webrtc.startStudent(tid, uname, this.meetingStream || undefined);
    }

    const maxW = Number(this.statusData?.effective_settings?.max_warnings || 5);
    this.proctor.start({
      sessionId,
      mode: 'meeting',
      maxWarnings: maxW,
      videoElement: this.meetingCamActive ? this.meetingVideoRef?.nativeElement : null,
      onWarning: (msg, count) => {
        this.meetingWarnings = count;
        this.meetingWarningMsg = msg;
      },
      onTerminate: (reason) => {
        this.meetingWarningMsg = `Session terminated: ${reason}`;
        this.stopMeetingCompanion();
      },
    });
  }

  exitMeetingCompanion(): void {
    this.stopMeetingCompanion();
    void this.loadStatus();
  }

  private stopMeetingCompanion(): void {
    this.proctor.stop();
    this.meetingNoticeSub?.unsubscribe();
    this.meetingNoticeSub = undefined;
    this.webrtc.disconnect();
    this.meetingCamActive = false;
    if (this.meetingStream) {
      this.meetingStream.getTracks().forEach((t) => t.stop());
      this.meetingStream = null;
    }
  }

  stopMedia(): void {
    this.micTesting = false;
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    try {
      this.speechRec?.stop();
    } catch {}
    this.speechRec = null;
    try {
      this.audioCtx?.close();
    } catch {}
    this.audioCtx = null;
    if (this.activeStream) {
      this.activeStream.getTracks().forEach((t) => t.stop());
      this.activeStream = null;
    }
  }
}
