import { ChangeDetectorRef, Component, ElementRef, EventEmitter, HostListener, Input, NgZone, OnDestroy, OnInit, Output, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Subscription } from 'rxjs';
import { AuthService } from '../../services/auth.service';
import { FaceIdService } from '../../services/face-id.service';
import { ProctorEngineService } from '../../services/proctor-engine.service';
import { StudentService } from '../../services/student.service';
import { WebRtcService } from '../../services/webrtc.service';
import { PdfGeneratorService } from '../../services/pdf-generator.service';
import { AudioProctorAlert, AudioProctorService } from '../../services/audio-proctor.service';
import { getSpeakableQuestionText, QuestionTtsService } from '../../services/question-tts.service';
import { SttService } from '../../services/stt.service';
import { environment } from '../../../environments/environment';

@Component({
  selector: 'app-exam-runner',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './exam-runner.component.html',
  styleUrls: ['./exam-runner.component.scss'],
})
export class ExamRunnerComponent implements OnInit, OnDestroy {
  @Input() sessionId = '';
  @Input() questions: any[] = [];
  @Input() effectiveSettings: any = {};
  @Input() initialScreenStream: MediaStream | null = null;
  @Input() username = '';
  @Input() studentName = '';
  @Input() tenantId = 'default';
  @Output() exited = new EventEmitter<void>();

  @ViewChild('examVideo') examVideoRef?: ElementRef<HTMLVideoElement>;

  readonly auth = inject(AuthService);
  private faceId = inject(FaceIdService);
  private studentService = inject(StudentService);
  readonly proctor = inject(ProctorEngineService);
  private webrtc = inject(WebRtcService);
  private pdfGenerator = inject(PdfGeneratorService);
  private audioProctor = inject(AudioProctorService);
  private questionTts = inject(QuestionTtsService);
  private stt = inject(SttService);
  private ngZone = inject(NgZone);
  private cdr = inject(ChangeDetectorRef);
  apiUrl = environment.apiUrl;

  downloadingPdf = false;

  readonly MAX_WORDS = 1000;

  currentIndex = 0;
  answerText = '';
  wordCount = 0;
  imageLightboxOpen = false;
  submitError = '';
  speechError = '';
  timeLeft = 300;
  examElapsedSec = 0;
  camReady = false;
  warningCount = 0;
  lastWarningMsg = '';
  recentAlerts: string[] = [];
  proctorNotice = '';
  submitting = false;
  submittingAction: 'skip' | 'submit' | null = null;
  finished = false;
  terminatedReason = '';
  listening = false;
  isReadingQuestion = false;
  ttsError = '';
  evalData: any = null;
  evalPollStopped = false;
  screenSharedLive = false;
  screenShareRequiredStopped = false;
  screenShareErr = '';
  fullscreenRequired = false;
  isFullscreenLocked = false;
  fullscreenLockEverEntered = false;
  focusLostBlocked = false;
  multiScreenBlocked = false;
  multiScreenErr = '';
  private timerStartedOnce = false;

  private timerRef: any = null;
  private evalPollRef: any = null;
  private camStream: MediaStream | null = null;
  private screenStream: MediaStream | null = null;
  private camRecorder: MediaRecorder | null = null;
  private screenRecorder: MediaRecorder | null = null;
  private camChunks: Blob[] = [];
  private screenChunks: Blob[] = [];
  private screenClonedAudioTracks: MediaStreamTrack[] = [];
  private examStartedAt = 0;
  private recordingsUploaded = false;
  private speechRec: any = null;
  private dictationGen = 0;
  private dictationBaseText = '';
  private dgCommittedText = '';
  private dictationRestartTimer: any = null;
  private noticeSub?: Subscription;
  private wsCam: WebSocket | null = null;
  private wsCamTimer: any = null;
  private wsCamRetryTimer: any = null;
  private wsCamRetry = 0;
  private wsScreen: WebSocket | null = null;
  private wsScreenTimer: any = null;
  private wsScreenRetryTimer: any = null;
  private wsScreenRetry = 0;
  private screenRelayVideo: HTMLVideoElement | null = null;
  private bootSuppressTimer: any = null;
  private heartbeatRef: any = null;
  private sessionEndedOnServer = false;
  private destroyed = false;

  @HostListener('window:pagehide')
  onWindowPageHide(): void {
    this.abandonIfUnfinishedKeepalive();
  }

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

  get recordCamera(): boolean {
    return Boolean(this.effectiveSettings?.record_camera);
  }

  get recordScreen(): boolean {
    return Boolean(this.effectiveSettings?.record_screen);
  }

  get formattedTime(): string {
    const m = Math.floor(this.timeLeft / 60);
    const s = this.timeLeft % 60;
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  get formattedElapsed(): string {
    const m = Math.floor(this.examElapsedSec / 60);
    const s = this.examElapsedSec % 60;
    return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }

  get candidateDisplayName(): string {
    return (this.studentName || this.username || 'Candidate').trim();
  }

  get candidateInitials(): string {
    const parts = this.candidateDisplayName.split(/\s+/).filter(Boolean);
    if (!parts.length) return 'ST';
    return parts.slice(0, 2).map((p) => p[0].toUpperCase()).join('');
  }

  get progressPct(): number {
    const total = Math.max(1, this.questions.length);
    return Math.min(100, Math.round(((this.currentIndex + 1) / total) * 100));
  }

  get isAnyRecordingActive(): boolean {
    return (this.recordCamera && !!this.camRecorder) || (this.recordScreen && !!this.screenRecorder);
  }

  get recordingStatusLabel(): string {
    if (this.recordCamera && this.recordScreen) return 'Camera + Screen';
    if (this.recordCamera) return 'Camera Only';
    if (this.recordScreen) return 'Screen Only';
    return 'Off';
  }

  private pushRecentAlert(msg: string): void {
    const clean = (msg || '').trim();
    if (!clean) return;
    const now = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    this.recentAlerts = [`[${now}] ${clean}`, ...this.recentAlerts].slice(0, 12);
  }

  async ngOnInit(): Promise<void> {
    this.destroyed = false;
    this.examStartedAt = Date.now();
    this.timeLeft = this.questionSeconds;
    this.proctor.setExamUiLocked(true);
    this.proctor.setFocusCheckSuppressed(true);
    this.fullscreenRequired = !this.proctor.isMobileDevice();
    this.isFullscreenLocked = !!document.fullscreenElement;
    this.fullscreenLockEverEntered = this.isFullscreenLocked;
    try {
      this.camStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'user' },
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
    } catch {
      try {
        this.camStream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
      } catch {
        let vidStream: MediaStream | null = null;
        let audStream: MediaStream | null = null;
        try {
          vidStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'user' }, audio: false });
        } catch {}
        try {
          audStream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
        } catch {}
        if (vidStream || audStream) {
          this.camStream = new MediaStream([
            ...(vidStream?.getVideoTracks() || []),
            ...(audStream?.getAudioTracks() || []),
          ]);
        }
      }
    }
    this.camStream?.getAudioTracks().forEach((t) => {
      t.enabled = true;
    });

    if (this.camStream && this.examVideoRef?.nativeElement) {
      const videoEl = this.examVideoRef.nativeElement;
      videoEl.muted = true;
      videoEl.volume = 0;
      const vTracks = this.camStream.getVideoTracks();
      videoEl.srcObject = vTracks.length ? new MediaStream(vTracks) : this.camStream;
      this.camReady = true;
    }

    if (this.recordCamera && this.camStream) {
      this.camRecorder = this.startMediaRecorder(this.camStream, this.camChunks);
    }

    const tid = this.tenantId || this.auth.getTenantId();
    const uname = this.username || this.auth.getUsername() || '';
    this.noticeSub = this.webrtc.proctorMessage$.subscribe((msg) => {
      if (msg) this.proctorNotice = msg;
    });
    if (uname) {
      this.webrtc.startStudent(tid, uname, this.camStream || undefined);
      this.startWsCameraRelay(tid, uname);
      if (this.camStream?.getAudioTracks().some((t) => t.readyState === 'live')) {
        void this.audioProctor.startMonitoring({
          tenantId: tid,
          username: uname,
          sessionId: this.sessionId,
          stream: this.camStream,
          onAlert: (alert) => this.handleAudioProctorAlert(alert),
        });
      }
    }

    if (!this.proctor.isMobileDevice() && typeof navigator.mediaDevices?.getDisplayMedia === 'function') {
      await this.initScreenCaptureAndRecording(tid, uname);
    }

    if (!this.proctor.isMobileDevice()) {
      const initDisp = await this.proctor.checkPortalDisplay();
      if (initDisp.multiScreenDetected) {
        this.multiScreenBlocked = true;
        this.multiScreenErr = initDisp.message || '';
      }
    }

    this.proctor.start({
      sessionId: this.sessionId,
      mode: 'portal',
      maxWarnings: this.maxWarnings,
      videoElement: this.examVideoRef?.nativeElement,
      onWarning: (msg, count) => {
        this.warningCount = count;
        this.lastWarningMsg = msg;
        this.pushRecentAlert(msg);
      },
      onTerminate: (reason) => {
        this.terminateExamWithReason(reason);
      },
      onFullscreenChange: (locked) => {
        this.isFullscreenLocked = locked;
        if (locked) {
          this.fullscreenLockEverEntered = true;
          this.focusLostBlocked = false;
          if (!this.timerStartedOnce && !this.multiScreenBlocked) {
            this.timerStartedOnce = true;
            this.startTimer();
          }
        } else if (this.fullscreenRequired) {
          this.stopQuestionSpeech();
        }
        this.cdr.detectChanges();
      },
      onFocusChange: (hasFocus) => {
        this.focusLostBlocked = !hasFocus;
        if (!hasFocus) {
          this.stopQuestionSpeech();
        }
        this.cdr.detectChanges();
      },
      onMultiScreenChange: (blocked, detail) => {
        this.multiScreenBlocked = blocked;
        this.multiScreenErr = detail || '';
        if (blocked) {
          this.stopQuestionSpeech();
          this.stopDictation();
        } else if ((!this.fullscreenRequired || this.isFullscreenLocked) && !this.timerStartedOnce) {
          this.timerStartedOnce = true;
          this.startTimer();
        }
        this.cdr.detectChanges();
      },
    });
    if (this.fullscreenRequired && !document.fullscreenElement) {
      try {
        await this.proctor.enterStrictFullscreen();
      } catch {}
    }
    this.bootSuppressTimer = setTimeout(() => {
      this.proctor.setFocusCheckSuppressed(false);
    }, 1800);
    if ((!this.fullscreenRequired || this.isFullscreenLocked) && !this.multiScreenBlocked) {
      this.timerStartedOnce = true;
      this.startTimer();
    }
    this.startHeartbeat();
  }

  async recheckMultiScreen(): Promise<void> {
    const res = await this.proctor.checkPortalDisplay();
    this.multiScreenBlocked = res.multiScreenDetected;
    this.multiScreenErr = res.message || '';
    if (!this.multiScreenBlocked) {
      if (this.fullscreenRequired && !document.fullscreenElement) {
        await this.lockFullscreenNow();
      } else if (!this.timerStartedOnce) {
        this.timerStartedOnce = true;
        this.startTimer();
      }
    }
    this.cdr.detectChanges();
  }

  private startHeartbeat(): void {
    this.stopHeartbeat();
    if (!this.sessionId) return;
    this.heartbeatRef = setInterval(async () => {
      if (this.destroyed || this.finished || this.terminatedReason || !this.sessionId) return;
      try {
        const res = await this.studentService.heartbeat(this.sessionId);
        if (res && res.active === false && !this.finished && !this.terminatedReason) {
          this.sessionEndedOnServer = true;
          this.ngZone.run(() => {
            this.terminateExamWithReason(res.termination_reason || 'Exam session was ended.');
          });
        }
      } catch {}
    }, 20000);
  }

  private stopHeartbeat(): void {
    if (this.heartbeatRef) {
      clearInterval(this.heartbeatRef);
      this.heartbeatRef = null;
    }
  }

  private abandonIfUnfinishedKeepalive(): void {
    if (this.sessionEndedOnServer || this.finished || !this.sessionId) return;
    this.sessionEndedOnServer = true;
    this.studentService.abandonExamKeepalive(this.sessionId, this.auth.getToken());
  }

  private async abandonIfUnfinishedAsync(terminationReason = ''): Promise<void> {
    if (this.sessionEndedOnServer || this.finished || !this.sessionId) return;
    this.sessionEndedOnServer = true;
    try {
      await this.studentService.endExam({
        session_id: this.sessionId,
        completed: false,
        termination_reason: terminationReason,
      });
    } catch {}
  }

  async lockFullscreenNow(): Promise<void> {
    this.focusLostBlocked = false;
    this.proctor.setFocusCheckSuppressed(true);
    try {
      const locked = await this.proctor.enterStrictFullscreen();
      this.isFullscreenLocked = locked;
      if (locked) {
        this.fullscreenLockEverEntered = true;
        if (!this.timerStartedOnce && !this.multiScreenBlocked) {
          this.timerStartedOnce = true;
          this.startTimer();
        }
      }
      this.cdr.detectChanges();
    } finally {
      setTimeout(() => this.proctor.setFocusCheckSuppressed(false), 600);
    }
  }

  ngOnDestroy(): void {
    this.abandonIfUnfinishedKeepalive();
    this.cleanup();
  }

  async logout(): Promise<void> {
    await this.abandonIfUnfinishedAsync();
    this.cleanup();
    await this.auth.logout(true);
  }

  private startTimer(reset = true): void {
    this.stopTimer();
    if (reset) {
      this.timeLeft = this.questionSeconds;
    }
    this.timerRef = setInterval(() => {
      this.examElapsedSec++;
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

  openImageLightbox(): void {
    if (this.currentQ?.image_url) {
      this.imageLightboxOpen = true;
    }
  }

  closeImageLightbox(): void {
    this.imageLightboxOpen = false;
  }

  onAnswerInput(): void {
    this.syncWordCount(true);
  }

  clearAnswer(): void {
    if (this.submitting || this.finished) return;
    this.stopDictation();
    this.answerText = '';
    this.wordCount = 0;
    this.submitError = '';
  }

  private syncWordCount(clamp: boolean): void {
    const trimmed = (this.answerText || '').trim();
    if (!trimmed) {
      this.wordCount = 0;
      return;
    }
    const words = trimmed.split(/\s+/);
    if (clamp && words.length > this.MAX_WORDS) {
      this.answerText = words.slice(0, this.MAX_WORDS).join(' ');
      this.wordCount = this.MAX_WORDS;
      return;
    }
    this.wordCount = words.length;
  }

  toggleQuestionSpeech(): void {
    if (this.finished || this.terminatedReason || this.submitting) return;
    if (this.isReadingQuestion) {
      this.stopQuestionSpeech();
      return;
    }
    this.ttsError = '';
    const text = getSpeakableQuestionText(this.currentQ);
    if (!text) {
      this.ttsError = 'No question text available to read aloud.';
      return;
    }
    if (this.listening) {
      this.stopDictation();
    }
    this.audioProctor.setTemporarilyMuted(true);
    const started = this.questionTts.speak(text, {
      onStart: () => {
        this.ngZone.run(() => {
          this.isReadingQuestion = true;
          this.cdr.detectChanges();
        });
      },
      onEnd: () => {
        this.ngZone.run(() => {
          this.isReadingQuestion = false;
          this.audioProctor.setTemporarilyMuted(false, 400);
          this.cdr.detectChanges();
        });
      },
      onError: (msg) => {
        this.ngZone.run(() => {
          this.isReadingQuestion = false;
          this.ttsError = msg;
          this.audioProctor.setTemporarilyMuted(false, 200);
          this.cdr.detectChanges();
        });
      },
    });
    if (!started) {
      this.isReadingQuestion = false;
      this.audioProctor.setTemporarilyMuted(false, 0);
    }
  }

  private stopQuestionSpeech(): void {
    this.questionTts.stop();
    if (this.isReadingQuestion) {
      this.isReadingQuestion = false;
    }
    this.audioProctor.setTemporarilyMuted(false, 300);
  }

  toggleDictation(): void {
    if (this.listening) {
      this.stopDictation();
      return;
    }
    if (this.isReadingQuestion) {
      this.stopQuestionSpeech();
    }
    this.speechError = '';
    const gen = ++this.dictationGen;
    this.listening = true;
    this.dictationBaseText = (this.answerText || '').trim();
    this.dgCommittedText = '';

    const tid = this.tenantId || this.auth.getTenantId();
    const uname = this.username || this.auth.getUsername() || '';

    void this.stt.start(tid, uname, this.camStream, {
      onTranscript: (text, isFinal) => {
        if (gen !== this.dictationGen || !this.listening) return;
        const clean = text.trim();
        this.ngZone.run(() => {
          if (isFinal) {
            if (clean) {
              this.dgCommittedText = [this.dgCommittedText, clean].filter(Boolean).join(' ');
            }
            this.answerText = [this.dictationBaseText, this.dgCommittedText].filter(Boolean).join(' ');
          } else {
            this.answerText = [this.dictationBaseText, this.dgCommittedText, clean].filter(Boolean).join(' ');
          }
          this.syncWordCount(true);
          this.cdr.detectChanges();
        });
      },
      onFallback: () => {
        if (gen !== this.dictationGen || !this.listening) return;
        this.ngZone.run(() => {
          const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
          if (!SR) {
            this.listening = false;
            this.speechError = 'Voice dictation is unavailable on this browser. Please type your answer or use Chrome.';
            this.cdr.detectChanges();
            return;
          }
          this.dictationBaseText = (this.answerText || '').trim();
          this.startDictationInstance(SR, gen);
        });
      },
      onError: (msg) => {
        if (gen !== this.dictationGen) return;
        this.ngZone.run(() => {
          this.listening = false;
          this.speechError = msg;
          this.cdr.detectChanges();
        });
      },
      onProctorAlert: (alert) => this.handleAudioProctorAlert(alert),
    }, this.sessionId);
  }

  private startDictationInstance(SR: any, gen: number): void {
    if (!this.listening || gen !== this.dictationGen) return;
    if (this.dictationRestartTimer) {
      clearTimeout(this.dictationRestartTimer);
      this.dictationRestartTimer = null;
    }
    try {
      const rec = new SR();
      this.speechRec = rec;
      rec.continuous = true;
      rec.interimResults = true;
      rec.lang = 'en-US';

      rec.onresult = (ev: any) => {
        if (gen !== this.dictationGen) return;
        const finals: string[] = [];
        const interims: string[] = [];
        for (let i = 0; i < ev.results.length; i++) {
          const res = ev.results[i];
          const text = (res?.[0]?.transcript || '').trim();
          if (!text) continue;
          if (res.isFinal) {
            if (finals[finals.length - 1] !== text) finals.push(text);
          } else {
            interims.push(text);
          }
        }
        const spoken = [...finals, ...interims].join(' ').trim();
        const combined = [this.dictationBaseText, spoken].filter(Boolean).join(' ');
        this.ngZone.run(() => {
          this.answerText = combined;
          this.syncWordCount(true);
          this.cdr.detectChanges();
        });
      };

      rec.onerror = (ev: any) => {
        if (gen !== this.dictationGen) return;
        this.ngZone.run(() => {
          const code = ev?.error;
          if (code === 'not-allowed' || code === 'service-not-allowed') {
            this.speechError = 'Microphone permission for voice dictation was blocked.';
            this.stopDictation();
          } else if (code === 'audio-capture') {
            this.speechError = 'Microphone is busy or unavailable for speech recognition on this device.';
            this.stopDictation();
          } else if (code === 'network') {
            this.speechError = 'Speech recognition network error. Please check your connection.';
          }
          this.cdr.detectChanges();
        });
      };

      rec.onend = () => {
        if (gen !== this.dictationGen) return;
        this.ngZone.run(() => {
          if (this.listening) {
            this.dictationBaseText = (this.answerText || '').trim();
            this.dictationRestartTimer = setTimeout(() => {
              this.startDictationInstance(SR, gen);
            }, 250);
          } else {
            this.listening = false;
          }
          this.cdr.detectChanges();
        });
      };

      rec.start();
    } catch {
      this.ngZone.run(() => {
        this.listening = false;
        this.speechRec = null;
        this.speechError = 'Could not start voice dictation on this browser.';
        this.cdr.detectChanges();
      });
    }
  }

  private stopDictation(): void {
    this.dictationGen++;
    this.listening = false;
    this.stt.stop();
    if (this.dictationRestartTimer) {
      clearTimeout(this.dictationRestartTimer);
      this.dictationRestartTimer = null;
    }
    const rec = this.speechRec;
    this.speechRec = null;
    if (rec) {
      try {
        rec.onresult = null;
        rec.onerror = null;
        rec.onend = null;
        rec.stop();
      } catch {}
    }
  }

  async skipQuestion(): Promise<void> {
    if (this.submitting || this.finished) return;
    await this.persistAnswerAndAdvance('[Skipped by student]');
  }

  async submitCurrent(autoSubmit: boolean): Promise<void> {
    if (this.submitting || this.finished) return;
    const trimmed = (this.answerText || '').trim();
    if (!trimmed && !autoSubmit) return;
    const payloadAnswer = trimmed ? this.answerText : '[No answer - timed out]';
    await this.persistAnswerAndAdvance(payloadAnswer);
  }

  private async persistAnswerAndAdvance(answerPayload: string): Promise<void> {
    if (this.submitting || this.finished) return;
    this.submitting = true;
    this.submittingAction = answerPayload === '[Skipped by student]' ? 'skip' : 'submit';
    this.submitError = '';
    this.ttsError = '';
    this.stopQuestionSpeech();
    this.stopDictation();
    this.stopTimer();
    const q = this.currentQ;
    try {
      await this.studentService.submitAnswer({
        session_id: this.sessionId,
        question_id: q.question_id,
        question_text: q.question || '[Image Question]',
        question_category: q.category || 'General',
        answer: answerPayload,
        answered_count: this.currentIndex + 1,
        next_question_index: Math.min(this.questions.length, this.currentIndex + 2),
        question_order: this.currentIndex + 1,
      });

      if (this.isLastQuestion) {
        await this.stopAndUploadRecordings();
        const endRes = await this.studentService.endExam({ session_id: this.sessionId, completed: true });
        this.sessionEndedOnServer = true;
        this.finished = true;
        this.imageLightboxOpen = false;
        this.cleanup();
        if (endRes?.evaluation_status !== 'none') {
          this.startEvaluationPolling();
        } else {
          this.evalPollStopped = true;
        }
      } else {
        this.currentIndex++;
        this.answerText = '';
        this.wordCount = 0;
        this.imageLightboxOpen = false;
        this.startTimer();
      }
    } catch (err: any) {
      this.submitError = err?.error?.detail || 'Could not submit answer. Please check your connection and try again.';
      if (this.timeLeft > 0) {
        this.startTimer(false);
      }
    } finally {
      this.submitting = false;
      this.submittingAction = null;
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
    if (this.wsCamTimer) {
      clearInterval(this.wsCamTimer);
      this.wsCamTimer = null;
    }
    try {
      const ws = new WebSocket(`${environment.wsUrl}/ws/stream-camera/${tid}/${uname}${qs}`);
      this.wsCam = ws;
      ws.onopen = () => {
        this.wsCamRetry = 0;
      };
      ws.onclose = () => {
        if (!this.destroyed && !this.finished && !this.terminatedReason && this.wsCam === ws) {
          this.wsCamRetry = Math.min(8, this.wsCamRetry + 1);
          const delay = Math.min(10000, this.wsCamRetry * 1500);
          this.wsCamRetryTimer = setTimeout(() => this.startWsCameraRelay(tenantId, username), delay);
        }
      };
      this.wsCamTimer = setInterval(() => {
        const video = this.examVideoRef?.nativeElement;
        if (
          !video ||
          !video.videoWidth ||
          this.wsCam?.readyState !== WebSocket.OPEN ||
          this.wsCam.bufferedAmount >= 262144
        ) {
          return;
        }
        const snap = this.faceId.captureSnapshot(video, 320, 0.55);
        if (snap) this.wsCam.send(snap);
      }, 1500);
    } catch {}
  }

  private getRecorderMimeType(): string {
    const candidates = ['video/webm;codecs=vp8,opus', 'video/webm;codecs=vp9,opus', 'video/webm', 'video/mp4'];
    if (typeof MediaRecorder === 'undefined') return '';
    return candidates.find((m) => MediaRecorder.isTypeSupported(m)) || '';
  }

  private startMediaRecorder(stream: MediaStream, chunks: Blob[]): MediaRecorder | null {
    if (typeof MediaRecorder === 'undefined') return null;
    try {
      const mimeType = this.getRecorderMimeType();
      const rec = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      rec.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunks.push(ev.data);
      };
      rec.start(1000);
      return rec;
    } catch {
      return null;
    }
  }

  private stopRecorderToBlob(rec: MediaRecorder | null, chunks: Blob[]): Promise<Blob | null> {
    if (!rec) return Promise.resolve(null);
    if (rec.state === 'inactive') {
      return Promise.resolve(chunks.length ? new Blob(chunks, { type: rec.mimeType || 'video/webm' }) : null);
    }
    return new Promise((resolve) => {
      rec.onstop = () => {
        resolve(chunks.length ? new Blob(chunks, { type: rec.mimeType || 'video/webm' }) : null);
      };
      try {
        rec.stop();
      } catch {
        resolve(chunks.length ? new Blob(chunks, { type: 'video/webm' }) : null);
      }
    });
  }

  private bindScreenStream(stream: MediaStream, tenantId: string, username: string): void {
    this.screenStream = stream;
    this.screenSharedLive = true;
    this.screenShareRequiredStopped = false;
    this.screenShareErr = '';
    if (this.recordScreen && !this.screenRecorder) {
      const recTracks: MediaStreamTrack[] = [...stream.getVideoTracks()];
      const liveMic = this.camStream?.getAudioTracks().find((t) => t.readyState === 'live');
      if (liveMic) {
        try {
          const clonedMic = liveMic.clone();
          clonedMic.enabled = true;
          this.screenClonedAudioTracks.push(clonedMic);
          recTracks.push(clonedMic);
        } catch {}
      }
      this.screenRecorder = this.startMediaRecorder(new MediaStream(recTracks), this.screenChunks);
    }
    if (username) {
      this.webrtc.attachStream(stream, 'screen');
      this.startWsScreenRelay(tenantId, username);
    }
    const track = stream.getVideoTracks()[0];
    if (track) {
      track.onended = () => {
        if (!this.finished && !this.terminatedReason) {
          this.ngZone.run(() => {
            this.stopQuestionSpeech();
            this.screenSharedLive = false;
            this.screenShareRequiredStopped = true;
            this.screenShareErr = 'Entire screen sharing was stopped. Re-share your entire screen to continue.';
            if (this.wsScreenTimer) {
              clearInterval(this.wsScreenTimer);
              this.wsScreenTimer = null;
            }
            if (this.wsScreen) {
              try { this.wsScreen.close(); } catch {}
              this.wsScreen = null;
            }
            if (this.screenChunks.length === 0) {
              this.screenRecorder = null;
            }
            this.proctor.reportViolation('screen_share_stopped', 'Candidate stopped sharing screen during exam', true);
            this.cdr.detectChanges();
          });
        }
      };
    }
  }

  private async initScreenCaptureAndRecording(tenantId: string, username: string): Promise<void> {
    if (this.proctor.isMobileDevice() || typeof navigator.mediaDevices?.getDisplayMedia !== 'function') return;
    if (this.initialScreenStream && this.initialScreenStream.getVideoTracks().some((t) => t.readyState === 'live')) {
      this.bindScreenStream(this.initialScreenStream, tenantId, username);
      return;
    }
    this.proctor.setFocusCheckSuppressed(true);
    try {
      const res = await this.proctor.requestEntireScreenStream();
      if (res.stream) {
        this.bindScreenStream(res.stream, tenantId, username);
      } else if (res.error) {
        this.screenSharedLive = false;
        this.screenShareRequiredStopped = true;
        this.screenShareErr = res.error;
      }
    } finally {
      this.proctor.setFocusCheckSuppressed(false);
    }
  }

  async resumeScreenShare(): Promise<void> {
    this.screenShareErr = '';
    this.proctor.setFocusCheckSuppressed(true);
    try {
      const res = await this.proctor.requestEntireScreenStream();
      if (res.error) {
        this.screenShareErr = res.error;
        return;
      }
      if (res.stream) {
        const tid = this.tenantId || this.auth.getTenantId();
        const uname = this.username || this.auth.getUsername() || '';
        this.bindScreenStream(res.stream, tid, uname);
        if (this.fullscreenRequired && !document.fullscreenElement) {
          await this.lockFullscreenNow();
        }
      }
    } finally {
      this.proctor.setFocusCheckSuppressed(false);
    }
  }

  private startWsScreenRelay(tenantId: string, username: string): void {
    if (!this.screenStream) return;
    const tid = encodeURIComponent((tenantId || 'default').trim().toLowerCase());
    const uname = encodeURIComponent(username.trim());
    const token = this.auth.getToken();
    const qs = token ? `?token=${encodeURIComponent(token)}` : '';
    if (this.wsScreenTimer) {
      clearInterval(this.wsScreenTimer);
      this.wsScreenTimer = null;
    }
    try {
      if (!this.screenRelayVideo) {
        const v = document.createElement('video');
        v.muted = true;
        v.playsInline = true;
        v.srcObject = this.screenStream;
        void v.play().catch(() => {});
        this.screenRelayVideo = v;
      }

      const ws = new WebSocket(`${environment.wsUrl}/ws/stream-screen/${tid}/${uname}${qs}`);
      this.wsScreen = ws;
      ws.onopen = () => {
        this.wsScreenRetry = 0;
      };
      ws.onclose = () => {
        if (!this.destroyed && !this.finished && !this.terminatedReason && this.screenSharedLive && this.wsScreen === ws) {
          this.wsScreenRetry = Math.min(8, this.wsScreenRetry + 1);
          const delay = Math.min(10000, this.wsScreenRetry * 1500);
          this.wsScreenRetryTimer = setTimeout(() => this.startWsScreenRelay(tenantId, username), delay);
        }
      };
      this.wsScreenTimer = setInterval(() => {
        if (
          !this.screenRelayVideo ||
          !this.screenRelayVideo.videoWidth ||
          this.wsScreen?.readyState !== WebSocket.OPEN ||
          this.wsScreen.bufferedAmount >= 262144
        ) {
          return;
        }
        const snap = this.faceId.captureSnapshot(this.screenRelayVideo, 640, 0.5);
        if (snap) this.wsScreen.send(snap);
      }, 2000);
    } catch {}
  }

  private async stopAndUploadRecordings(): Promise<void> {
    if (this.recordingsUploaded || !this.sessionId) return;
    this.recordingsUploaded = true;
    const durationSec = Math.max(0, Math.round((Date.now() - this.examStartedAt) / 1000));
    const [camBlob, screenBlob] = await Promise.all([
      this.stopRecorderToBlob(this.camRecorder, this.camChunks),
      this.stopRecorderToBlob(this.screenRecorder, this.screenChunks),
    ]);
    const uploads: Promise<any>[] = [];
    if (camBlob && camBlob.size > 0) {
      uploads.push(this.studentService.uploadCameraRecording(this.sessionId, durationSec, camBlob).catch(() => null));
    }
    if (screenBlob && screenBlob.size > 0) {
      uploads.push(this.studentService.uploadScreenRecording(this.sessionId, durationSec, screenBlob).catch(() => null));
    }
    if (uploads.length) {
      await Promise.allSettled(uploads);
    }
  }

  private terminateExamWithReason(reason: string): void {
    if (this.terminatedReason || this.finished) return;
    this.stopQuestionSpeech();
    this.proctor.stop();
    this.audioProctor.stopMonitoring();
    this.terminatedReason = reason;
    void this.abandonIfUnfinishedAsync(reason);
    void this.stopAndUploadRecordings().finally(() => this.cleanup());
  }

  private handleAudioProctorAlert(alert: AudioProctorAlert): void {
    if (!alert || this.finished || this.terminatedReason) return;
    this.ngZone.run(() => {
      if (typeof alert.warnings === 'number') {
        this.warningCount = Math.max(this.warningCount, alert.warnings);
      }
      const msg =
        alert.event === 'voice_mismatch'
          ? 'Different speaker voice detected - only the registered candidate may speak'
          : alert.detail || 'Multiple speakers detected in room audio';
      this.lastWarningMsg = msg;
      this.pushRecentAlert(msg);
      if (alert.should_terminate || this.warningCount >= this.maxWarnings) {
        this.terminateExamWithReason(`Exceeded maximum proctoring warnings (${this.maxWarnings}).`);
      }
      this.cdr.detectChanges();
    });
  }

  private cleanup(): void {
    this.destroyed = true;
    this.stopHeartbeat();
    if (this.bootSuppressTimer) {
      clearTimeout(this.bootSuppressTimer);
      this.bootSuppressTimer = null;
    }
    if (this.wsCamRetryTimer) {
      clearTimeout(this.wsCamRetryTimer);
      this.wsCamRetryTimer = null;
    }
    if (this.wsScreenRetryTimer) {
      clearTimeout(this.wsScreenRetryTimer);
      this.wsScreenRetryTimer = null;
    }
    this.stopTimer();
    this.stopEvalPoll();
    this.stopQuestionSpeech();
    this.stopDictation();
    this.audioProctor.stopMonitoring();
    this.proctor.stop();
    this.noticeSub?.unsubscribe();
    this.noticeSub = undefined;
    if (this.camRecorder && this.camRecorder.state !== 'inactive') {
      try { this.camRecorder.stop(); } catch {}
    }
    this.camRecorder = null;
    if (this.screenRecorder && this.screenRecorder.state !== 'inactive') {
      try { this.screenRecorder.stop(); } catch {}
    }
    this.screenRecorder = null;
    if (this.wsCamTimer) {
      clearInterval(this.wsCamTimer);
      this.wsCamTimer = null;
    }
    if (this.wsCam) {
      try { this.wsCam.close(); } catch {}
      this.wsCam = null;
    }
    if (this.wsScreenTimer) {
      clearInterval(this.wsScreenTimer);
      this.wsScreenTimer = null;
    }
    if (this.wsScreen) {
      try { this.wsScreen.close(); } catch {}
      this.wsScreen = null;
    }
    if (this.screenRelayVideo) {
      this.screenRelayVideo.srcObject = null;
      this.screenRelayVideo = null;
    }
    this.camReady = false;
    this.webrtc.disconnect();
    if (this.camStream) {
      this.camStream.getTracks().forEach((t) => t.stop());
      this.camStream = null;
    }
    if (this.screenStream) {
      this.screenStream.getTracks().forEach((t) => t.stop());
      this.screenStream = null;
    }
    if (this.screenClonedAudioTracks.length) {
      this.screenClonedAudioTracks.forEach((t) => {
        try { t.stop(); } catch {}
      });
      this.screenClonedAudioTracks = [];
    }
  }
}
