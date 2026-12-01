import { Component, ElementRef, EventEmitter, Input, OnDestroy, OnInit, Output, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Subscription } from 'rxjs';
import { AuthService } from '../../services/auth.service';
import { FaceIdService } from '../../services/face-id.service';
import { ProctorEngineService } from '../../services/proctor-engine.service';
import { StudentService } from '../../services/student.service';
import { WebRtcService } from '../../services/webrtc.service';
import { PdfGeneratorService } from '../../services/pdf-generator.service';
import { environment } from '../../../environments/environment';

@Component({
  selector: 'app-exam-runner',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="exam-shell" *ngIf="!finished && !terminatedReason">
      <div class="exam-bar">
        <div class="q-badge">Question {{ currentIndex + 1 }} / {{ questions.length }}</div>
        <div class="warn-badge" [class.hot]="warningCount > 0">
          Warnings: {{ warningCount }} / {{ maxWarnings }}
        </div>
        <div class="timer-badge" [class.low]="timeLeft <= 30">
          ⏱ {{ formattedTime }}
        </div>
      </div>

      <div class="warn-banner" *ngIf="lastWarningMsg">
        ⚠️ Proctoring Alert: {{ lastWarningMsg }}
      </div>

      <div class="notice-banner" *ngIf="proctorNotice">
        <span><strong>Proctor Notice:</strong> {{ proctorNotice }}</span>
        <button type="button" class="notice-close" (click)="proctorNotice = ''">✕</button>
      </div>

      <div class="exam-body">
        <div class="question-pane">
          <div class="q-meta">
            <span class="chip">{{ currentQ.category || 'General' }}</span>
            <span class="chip">{{ currentQ.difficulty || 'Medium' }}</span>
            <span class="chip" [class.ok]="allowTyping">{{ allowTyping ? 'Voice + Typing Allowed' : 'Voice Only (Typing Locked)' }}</span>
          </div>

          <img *ngIf="currentQ.image_url" [src]="apiUrl + currentQ.image_url" class="q-img" alt="Question illustration" />

          <h3 class="q-text" *ngIf="!currentQ.hide_from_student">{{ currentQ.question }}</h3>
          <p class="muted" *ngIf="currentQ.hide_from_student">Look at the question image above and explain your answer.</p>

          <div class="answer-area">
            <div class="voice-controls">
              <button type="button" class="btn-mic" [class.live]="listening" (click)="toggleDictation()">
                {{ listening ? '⏹ Stop Voice Capture' : '🎙️ Speak Answer' }}
              </button>
              <span class="muted" *ngIf="!allowTyping">Keyboard typing is disabled by your organization/group settings.</span>
            </div>

            <textarea
              rows="5"
              [(ngModel)]="answerText"
              [readonly]="!allowTyping"
              [placeholder]="allowTyping ? 'Speak or type your answer here...' : 'Speak using the microphone button above — spoken transcript appears here...'"
            ></textarea>
          </div>

          <div class="actions">
            <button type="button" class="btn-primary" [disabled]="submitting" (click)="submitCurrent(false)">
              {{ submitting ? 'Submitting...' : (isLastQuestion ? 'Submit & Finish Exam' : 'Submit & Next →') }}
            </button>
          </div>
        </div>

        <div class="proctor-pip">
          <video #examVideo autoplay muted playsinline></video>
          <span class="pip-label">Live Camera Active</span>
        </div>
      </div>
    </div>

    <div class="result-card" *ngIf="terminatedReason">
      <div class="status-pill danger">Exam Terminated</div>
      <h2>Session Stopped by Proctoring</h2>
      <p class="sub">{{ terminatedReason }}</p>
      <button type="button" class="btn-secondary" (click)="exited.emit()">Back to Portal</button>
    </div>

    <div class="result-card wide" *ngIf="finished && !terminatedReason">
      <div class="status-pill ok">Exam Submitted</div>
      <h2>{{ evalData?.done ? 'Evaluation Complete' : 'Exam Submitted Successfully' }}</h2>

      <div class="eval-pending" *ngIf="!evalData?.done && evalData?.status !== 'failed' && !evalPollStopped">
        <div class="spinner"></div>
        <p class="sub">AI Evaluation is scoring your {{ questions.length }} answer(s)... This usually takes a few seconds.</p>
      </div>

      <div class="eval-failed" *ngIf="evalData?.status === 'failed' || (evalPollStopped && !evalData?.done)">
        <p class="sub">
          Your {{ questions.length }} answer(s) were saved cleanly.
          {{ evalData?.error ? ('Note: ' + evalData.error) : 'Your administrator will finalize your evaluation report.' }}
        </p>
      </div>

      <ng-container *ngIf="evalData?.done && evalData?.final_result as fr">
        <div class="score-hero">
          <div class="score-num">{{ fr.adjusted_score }}<span>/100</span></div>
          <span
            class="status-pill"
            [class.ok]="fr.decision === 'Selected'"
            [class.danger]="fr.decision === 'Rejected'"
            [class.warn]="fr.decision !== 'Selected' && fr.decision !== 'Rejected'"
          >
            {{ fr.decision }} &middot; {{ fr.grade }}
          </span>
        </div>

        <div class="score-meta" *ngIf="evalData.behavior_analysis?.penalty_percentage > 0">
          Raw Technical Score: {{ fr.raw_score }}/100 &middot; Proctoring Deduction: -{{ evalData.behavior_analysis.penalty_percentage }}
        </div>

        <div class="summary-box" *ngIf="summaryLines.length">
          <p *ngFor="let line of summaryLines">{{ line }}</p>
        </div>

        <div class="qa-breakdown" *ngIf="evalData.questions?.length">
          <h4>Question Breakdown ({{ evalData.questions.length }})</h4>
          <div class="qa-item" *ngFor="let q of evalData.questions; let i = index">
            <div class="qa-head">
              <strong>Q{{ i + 1 }}. {{ q.question_text || q.question }}</strong>
              <span class="q-score">{{ q.score ?? 0 }}/100</span>
            </div>
            <div class="q-subscores" *ngIf="q.scores">
              <span>Correctness: {{ q.scores.correctness }}/10</span>
              <span>Completeness: {{ q.scores.completeness }}/10</span>
              <span>Clarity: {{ q.scores.clarity }}/10</span>
            </div>
            <p class="qa-ans"><strong>Your Answer:</strong> {{ q.answer || '—' }}</p>
            <p class="qa-fb" *ngIf="q.feedback"><strong>AI Feedback:</strong> {{ q.feedback }}</p>
          </div>
        </div>
      </ng-container>

      <div class="done-actions">
        <button
          *ngIf="evalData?.done && evalData?.final_result"
          type="button"
          class="btn-primary"
          [disabled]="downloadingPdf"
          (click)="downloadPdfReport()">
          {{ downloadingPdf ? 'Generating PDF...' : '📄 Download PDF Report' }}
        </button>
        <button type="button" class="btn-secondary" (click)="exited.emit()">Return to Portal</button>
      </div>
    </div>
  `,
  styles: [`
    .exam-shell { width: 100%; max-width: 960px; margin: 0 auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 16px; padding: 22px; }
    .exam-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; padding-bottom: 14px; border-bottom: 1px solid var(--border-color); margin-bottom: 14px; }
    .q-badge { font-weight: 700; font-size: 0.95rem; }
    .warn-badge { padding: 4px 12px; border-radius: 999px; font-size: 0.82rem; font-weight: 700; background: var(--bg-primary); border: 1px solid var(--border-color); &.hot { background: rgba(245,158,11,0.16); color: #f59e0b; border-color: rgba(245,158,11,0.4); } }
    .timer-badge { padding: 5px 14px; border-radius: 999px; font-weight: 800; font-variant-numeric: tabular-nums; background: rgba(59,130,246,0.14); color: var(--accent); &.low { background: rgba(239,68,68,0.16); color: var(--danger); } }
    .warn-banner { padding: 10px 14px; border-radius: 10px; background: rgba(239,68,68,0.14); border: 1px solid rgba(239,68,68,0.35); color: var(--danger); font-weight: 600; font-size: 0.88rem; margin-bottom: 14px; }
    .notice-banner { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 14px; border-radius: 10px; background: rgba(59,130,246,0.14); border: 1px solid rgba(59,130,246,0.4); color: var(--text-primary); font-size: 0.88rem; margin-bottom: 14px; }
    .notice-close { border: none; background: transparent; color: inherit; cursor: pointer; font-weight: 700; }
    .exam-body { display: grid; grid-template-columns: 1fr 220px; gap: 18px; align-items: start; }
    @media (max-width: 780px) { .exam-body { grid-template-columns: 1fr; } }
    .q-meta { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
    .chip { font-size: 0.75rem; font-weight: 600; padding: 3px 9px; border-radius: 999px; background: var(--bg-primary); border: 1px solid var(--border-color); color: var(--text-secondary); &.ok { color: #10b981; border-color: rgba(16,185,129,0.35); } }
    .q-img { width: 100%; max-height: 260px; object-fit: contain; border-radius: 10px; border: 1px solid var(--border-color); background: #020617; margin-bottom: 12px; }
    .q-text { margin: 0 0 14px; line-height: 1.5; }
    .answer-area { display: flex; flex-direction: column; gap: 10px; textarea { width: 100%; box-sizing: border-box; padding: 12px; border-radius: 10px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); font-family: inherit; line-height: 1.5; } }
    .voice-controls { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .btn-mic { padding: 8px 14px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; &.live { background: rgba(239,68,68,0.16); color: var(--danger); border-color: var(--danger); } }
    .proctor-pip { background: #020617; border: 1px solid var(--border-color); border-radius: 12px; overflow: hidden; text-align: center; video { width: 100%; display: block; aspect-ratio: 4/3; object-fit: cover; } .pip-label { display: block; padding: 6px; font-size: 0.76rem; color: #10b981; font-weight: 600; } }
    .actions { display: flex; justify-content: flex-end; margin-top: 14px; }
    .btn-primary { padding: 10px 20px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; } }
    .btn-secondary { padding: 10px 18px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
    .muted { font-size: 0.82rem; color: var(--text-muted); }
    .result-card { width: 100%; max-width: 680px; margin: 20px auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 16px; padding: 28px; text-align: center; .sub { color: var(--text-secondary); margin-bottom: 18px; } &.wide { max-width: 820px; } }
    .status-pill { display: inline-block; padding: 4px 12px; border-radius: 999px; font-weight: 700; font-size: 0.8rem; margin-bottom: 10px; &.ok { background: rgba(16,185,129,0.15); color: #10b981; } &.warn { background: rgba(245,158,11,0.16); color: #f59e0b; } &.danger { background: rgba(239,68,68,0.15); color: var(--danger); } }
    .eval-pending { display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 14px 0; }
    .spinner { width: 28px; height: 28px; border: 3px solid var(--border-color); border-top-color: var(--accent); border-radius: 50%; animation: spin 0.8s linear infinite; }
    @keyframes spin { to { transform: rotate(360deg); } }
    .score-hero { display: flex; align-items: center; justify-content: center; gap: 14px; flex-wrap: wrap; margin: 12px 0; }
    .score-num { font-size: 2.3rem; font-weight: 800; color: var(--accent); span { font-size: 1rem; color: var(--text-muted); } }
    .score-meta { font-size: 0.84rem; color: var(--text-muted); margin-bottom: 12px; }
    .summary-box { text-align: left; padding: 14px 16px; border-radius: 12px; background: var(--bg-primary); border: 1px solid var(--border-color); margin: 14px 0; font-size: 0.88rem; color: var(--text-secondary); line-height: 1.55; p { margin: 0 0 6px; &:last-child { margin-bottom: 0; font-weight: 600; color: var(--text-primary); } } }
    .qa-breakdown { text-align: left; margin-top: 18px; h4 { margin: 0 0 10px; font-size: 0.96rem; } }
    .qa-item { padding: 12px 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); margin-bottom: 10px; font-size: 0.86rem; }
    .qa-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; margin-bottom: 6px; }
    .q-score { font-weight: 700; color: var(--accent); white-space: nowrap; }
    .q-subscores { display: flex; flex-wrap: wrap; gap: 10px; font-size: 0.78rem; color: var(--text-muted); margin-bottom: 6px; }
    .qa-ans { margin: 4px 0; color: var(--text-secondary); }
    .qa-fb { margin: 4px 0 0; color: var(--accent); }
    .done-actions { margin-top: 18px; }
  `],
})
export class ExamRunnerComponent implements OnInit, OnDestroy {
  @Input() sessionId = '';
  @Input() questions: any[] = [];
  @Input() effectiveSettings: any = {};
  @Input() username = '';
  @Input() tenantId = 'default';
  @Output() exited = new EventEmitter<void>();

  @ViewChild('examVideo') examVideoRef?: ElementRef<HTMLVideoElement>;

  private auth = inject(AuthService);
  private faceId = inject(FaceIdService);
  private studentService = inject(StudentService);
  private proctor = inject(ProctorEngineService);
  private webrtc = inject(WebRtcService);
  private pdfGenerator = inject(PdfGeneratorService);
  apiUrl = environment.apiUrl;

  downloadingPdf = false;

  currentIndex = 0;
  answerText = '';
  timeLeft = 300;
  warningCount = 0;
  lastWarningMsg = '';
  proctorNotice = '';
  submitting = false;
  finished = false;
  terminatedReason = '';
  listening = false;
  evalData: any = null;
  evalPollStopped = false;

  private timerRef: any = null;
  private evalPollRef: any = null;
  private camStream: MediaStream | null = null;
  private speechRec: any = null;
  private noticeSub?: Subscription;
  private wsCam: WebSocket | null = null;
  private wsCamTimer: any = null;

  get summaryLines(): string[] {
    const raw = this.evalData?.final_result?.summary || '';
    return String(raw)
      .split('\n')
      .map((l: string) => l.trim())
      .filter(Boolean);
  }

  async downloadPdfReport(): Promise<void> {
    if (!this.evalData || this.downloadingPdf) return;
    this.downloadingPdf = true;
    try {
      const storedName = sessionStorage.getItem('name') || '';
      const storedUser = sessionStorage.getItem('username') || '';
      const resultPayload = {
        ...this.evalData,
        student_name: this.evalData.student_name || storedName || storedUser || 'Student',
        username: this.evalData.username || storedUser,
        session_id: this.evalData.session_id || this.sessionId,
      };
      await this.pdfGenerator.generateFromResult(resultPayload, '', true);
    } finally {
      this.downloadingPdf = false;
    }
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
    this.timeLeft = this.questionSeconds;
    try {
      this.camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: true });
    } catch {
      try {
        this.camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false });
      } catch {}
    }

    if (this.camStream && this.examVideoRef?.nativeElement) {
      this.examVideoRef.nativeElement.srcObject = this.camStream;
    }

    const tid = this.tenantId || this.auth.getTenantId();
    const uname = this.username || this.auth.getUsername() || '';
    this.noticeSub = this.webrtc.proctorMessage$.subscribe((msg) => {
      if (msg) this.proctorNotice = msg;
    });
    if (uname) {
      this.webrtc.startStudent(tid, uname, this.camStream || undefined);
      this.startWsCameraRelay(tid, uname);
    }

    this.proctor.start({
      sessionId: this.sessionId,
      mode: 'portal',
      maxWarnings: this.maxWarnings,
      videoElement: this.examVideoRef?.nativeElement,
      onWarning: (msg, count) => {
        this.warningCount = count;
        this.lastWarningMsg = msg;
      },
      onTerminate: (reason) => {
        this.terminatedReason = reason;
        this.cleanup();
      },
    });
    this.startTimer();
  }

  ngOnDestroy(): void {
    this.cleanup();
  }

  private startTimer(): void {
    this.stopTimer();
    this.timeLeft = this.questionSeconds;
    this.timerRef = setInterval(() => {
      if (this.timeLeft > 0) {
        this.timeLeft--;
      } else {
        this.submitCurrent(true);
      }
    }, 1000);
  }

  private stopTimer(): void {
    if (this.timerRef) {
      clearInterval(this.timerRef);
      this.timerRef = null;
    }
  }

  toggleDictation(): void {
    if (this.listening) {
      this.stopDictation();
      return;
    }
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SR) return;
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

  private stopDictation(): void {
    this.listening = false;
    try {
      this.speechRec?.stop();
    } catch {}
    this.speechRec = null;
  }

  async submitCurrent(_autoSubmit: boolean): Promise<void> {
    if (this.submitting || this.finished) return;
    this.submitting = true;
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
        this.finished = true;
        this.cleanup();
        if (endRes?.evaluation_status !== 'none') {
          this.startEvaluationPolling();
        } else {
          this.evalPollStopped = true;
        }
      } else {
        this.currentIndex++;
        this.answerText = '';
        this.startTimer();
      }
    } finally {
      this.submitting = false;
    }
  }

  private startEvaluationPolling(): void {
    this.stopEvalPoll();
    let attempts = 0;
    const poll = async () => {
      attempts++;
      try {
        const res = await this.studentService.getEvaluation(this.sessionId);
        this.evalData = res;
        if (res?.done || res?.status === 'done' || res?.status === 'failed' || attempts >= 45) {
          this.stopEvalPoll();
          if (attempts >= 45 && !res?.done) {
            this.evalPollStopped = true;
          }
          return;
        }
      } catch {
        if (attempts >= 10) {
          this.evalPollStopped = true;
          this.stopEvalPoll();
          return;
        }
      }
      this.evalPollRef = setTimeout(poll, 2000);
    };
    poll();
  }

  private stopEvalPoll(): void {
    if (this.evalPollRef) {
      clearTimeout(this.evalPollRef);
      this.evalPollRef = null;
    }
  }

  private startWsCameraRelay(tenantId: string, username: string): void {
    const tid = encodeURIComponent((tenantId || 'default').trim().toLowerCase());
    const uname = encodeURIComponent(username.trim());
    const token = this.auth.getToken();
    const qs = token ? `?token=${encodeURIComponent(token)}` : '';
    try {
      this.wsCam = new WebSocket(`${environment.wsUrl}/ws/stream-camera/${tid}/${uname}${qs}`);
      this.wsCamTimer = setInterval(() => {
        const video = this.examVideoRef?.nativeElement;
        if (!video || !video.videoWidth || this.wsCam?.readyState !== WebSocket.OPEN) return;
        const snap = this.faceId.captureSnapshot(video, 320, 0.55);
        if (snap) this.wsCam.send(snap);
      }, 1500);
    } catch {}
  }

  private cleanup(): void {
    this.stopTimer();
    this.stopEvalPoll();
    this.stopDictation();
    this.proctor.stop();
    this.noticeSub?.unsubscribe();
    this.noticeSub = undefined;
    if (this.wsCamTimer) {
      clearInterval(this.wsCamTimer);
      this.wsCamTimer = null;
    }
    if (this.wsCam) {
      try { this.wsCam.close(); } catch {}
      this.wsCam = null;
    }
    this.webrtc.disconnect();
    if (this.camStream) {
      this.camStream.getTracks().forEach((t) => t.stop());
      this.camStream = null;
    }
  }
}
