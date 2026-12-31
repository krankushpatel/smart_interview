import { Component, ElementRef, HostListener, NgZone, OnDestroy, OnInit, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Subscription } from 'rxjs';
import { AuthService } from '../../services/auth.service';
import { FaceIdService } from '../../services/face-id.service';
import { ProctorEngineService } from '../../services/proctor-engine.service';
import { SttService } from '../../services/stt.service';
import { StudentService } from '../../services/student.service';
import { WebRtcService } from '../../services/webrtc.service';
import { encodeWavMono16 } from '../../services/audio-proctor.service';
import { isMobileDeviceClient, normalizeVoiceWords, verifyVoiceCheckPhrase } from '../../services/voice-check-phrase';
import { ExamRunnerComponent } from './exam-runner.component';

type PortalStep =
  | 'loading'
  | 'book-slot'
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
  templateUrl: './student.page.html',
  styleUrls: ['./student.page.scss'],
})
export class StudentPage implements OnInit, OnDestroy {
  readonly auth = inject(AuthService);
  private studentService = inject(StudentService);
  private faceId = inject(FaceIdService);
  private stt = inject(SttService);
  private webrtc = inject(WebRtcService);
  readonly proctor = inject(ProctorEngineService);
  private ngZone = inject(NgZone);

  @ViewChild('faceVideo') faceVideoRef?: ElementRef<HTMLVideoElement>;
  @ViewChild('camCheckVideo') camCheckVideoRef?: ElementRef<HTMLVideoElement>;
  @ViewChild('meetingVideo') meetingVideoRef?: ElementRef<HTMLVideoElement>;

  step: PortalStep = 'loading';
  statusData: any = null;
  instructionsAccepted = false;
  faceRegistered = false;

  micTesting = false;
  micVerifying = false;
  micPassed = false;
  micLevel = 0;
  micTranscript = '';
  micMismatchMsg = '';
  sttModeLabel = '';
  cameraVerified = false;
  busy = false;
  mediaErr = '';
  activeSessionId = '';
  examQuestions: any[] = [];
  examEffectiveSettings: any = {};
  preSharedScreenStream: MediaStream | null = null;
  portalDisplayBlocked = false;
  portalDisplayUnsupported = false;
  portalDisplayMsg = '';
  meetingInfo: any = null;
  meetingCamActive = false;
  meetingWarnings = 0;
  meetingWarningMsg = '';
  meetingProctorNotice = '';
  meetingRoomState: 'preparing' | 'ready' | 'in_progress' | 'completed' | 'terminated' | 'failed' = 'preparing';
  meetingRoomNotice = '';

  // Self-service slot booking state
  slotModes: any[] = [];
  selectedBookingMode = 'web_portal';
  bookingDate = '';
  bookingStartTime = '10:00';
  bookingEndTime = '11:00';
  selectedExclusiveSlot: any = null;
  slotAvailability: any = null;
  orgTimetableInfo: any = null;
  slotLoading = false;
  slotError = '';
  slotSuccessMsg = '';

  private activeStream: MediaStream | null = null;
  private meetingStream: MediaStream | null = null;
  private meetingNoticeSub?: Subscription;
  private meetingStatusTimer: ReturnType<typeof setInterval> | null = null;
  private meetingOpenedOnce = false;
  private readyScreenTimer: ReturnType<typeof setInterval> | null = null;
  private readyDisplayBusy = false;
  private onReadyScreenChange = () => {
    if (this.step === 'ready') {
      void this.refreshReadyDisplayCheck();
    }
  };
  private rafId: number | null = null;
  private audioCtx: AudioContext | null = null;
  private speechRec: any = null;
  private activeSttProvider: 'web_speech' | 'deepgram' | '' = '';
  private speechStalledMs = 0;
  private dgAccumulatedFinal = '';
  private dgLatestInterim = '';
  private micEnrollGen = 0;
  private micProcNode: ScriptProcessorNode | null = null;
  private micGainNode: GainNode | null = null;
  private micPcmChunks: Int16Array[] = [];
  private micSampleRate = 16000;
  private voiceEnrollPromise: Promise<any> | null = null;
  voiceEnrollNote = '';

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

  @HostListener('window:pagehide')
  onWindowPageHide(): void {
    if (this.scheduledProvider === 'web_portal' && this.activeSessionId && this.step === 'exam') {
      this.studentService.abandonExamKeepalive(this.activeSessionId, this.auth.getToken());
    }
  }

  async ngOnInit(): Promise<void> {
    await this.loadStatus();
  }

  ngOnDestroy(): void {
    this.onWindowPageHide();
    this.stopReadyDisplayWatch();
    this.stopMedia();
    this.stopMeetingCompanion();
  }

  async loadStatus(): Promise<void> {
    this.activeSessionId = '';
    this.stopMeetingCompanion();
    this.step = 'loading';
    this.slotSuccessMsg = '';
    try {
      this.statusData = await this.studentService.getExamStatus();
      this.faceRegistered = Boolean(this.statusData.face_registered);
      if (this.statusData.needs_slot_selection) {
        this.step = 'book-slot';
        await this.initSlotBooking();
      } else {
        this.step = this.statusData.is_eligible ? 'instructions' : 'blocked';
      }
    } catch {
      this.statusData = { block_reason: 'Could not verify exam eligibility. Please log in again.', attempts_taken: 0, max_attempts: 0 };
      this.step = 'blocked';
    }
  }

  async initSlotBooking(): Promise<void> {
    this.slotLoading = true;
    this.slotError = '';
    this.selectedExclusiveSlot = null;
    try {
      const res = await this.studentService.getSlotOptions();
      this.slotModes = res.modes || [];
      this.orgTimetableInfo = res.org_timetable || null;
      this.slotAvailability = res.availability || null;
      if (this.slotModes.length && !this.slotModes.some((m: any) => m.id === this.selectedBookingMode)) {
        this.selectedBookingMode = this.slotModes[0].id;
      }
      if (this.slotAvailability?.date) {
        this.bookingDate = this.slotAvailability.date;
      }
      if (this.slotAvailability?.window_start) {
        this.bookingStartTime = this.slotAvailability.window_start;
        const [h, m] = String(this.bookingStartTime).split(':').map((n: string) => parseInt(n, 10) || 0);
        const eh = Math.min(23, h + 1);
        this.bookingEndTime = `${String(eh).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
      }
    } catch (e: any) {
      this.slotError = e?.error?.detail || 'Could not load available interview slots.';
    } finally {
      this.slotLoading = false;
    }
  }

  async refreshSlotAvailability(): Promise<void> {
    this.slotLoading = true;
    this.slotError = '';
    this.selectedExclusiveSlot = null;
    try {
      const res = await this.studentService.getSlotOptions({
        date: this.bookingDate || undefined,
        provider: this.selectedBookingMode || 'web_portal',
      });
      this.slotModes = res.modes || this.slotModes;
      this.orgTimetableInfo = res.org_timetable || this.orgTimetableInfo;
      this.slotAvailability = res.availability || null;
      if (this.slotAvailability?.date) {
        this.bookingDate = this.slotAvailability.date;
      }
    } catch (e: any) {
      this.slotError = e?.error?.detail || 'Could not load slots for the selected date & mode.';
    } finally {
      this.slotLoading = false;
    }
  }

  selectExclusiveSlot(slot: any): void {
    if (!slot?.available) return;
    this.selectedExclusiveSlot = slot;
    this.slotError = '';
  }

  get selectedBookingModeLabel(): string {
    const found = this.slotModes.find((m: any) => m.id === this.selectedBookingMode);
    return found?.label || 'Web Portal';
  }

  get workingDaysSummary(): string {
    const names = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
    const days = this.orgTimetableInfo?.working_days || [0, 1, 2, 3, 4, 5];
    return days.map((d: number) => names[d]).filter(Boolean).join(', ');
  }

  async confirmSlotBooking(): Promise<void> {
    this.slotError = '';
    if (!this.selectedExclusiveSlot) {
      this.slotError = 'Please select an available slot from the list.';
      return;
    }
    const startIso = this.selectedExclusiveSlot.start_time;
    const endIso = this.selectedExclusiveSlot.end_time;

    this.slotLoading = true;
    try {
      await this.studentService.bookSlot({
        conferencing_provider: this.selectedBookingMode,
        start_time: startIso,
        end_time: endIso,
      });
      await this.loadStatus();
    } catch (e: any) {
      this.slotError = e?.error?.detail || 'Could not confirm your interview slot.';
      if (e?.status === 409) {
        await this.refreshSlotAvailability();
      }
    } finally {
      this.slotLoading = false;
    }
  }

  cancelFaceRegister(): void {
    this.stopMedia();
    this.step = this.statusData?.needs_slot_selection ? 'book-slot' : 'instructions';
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
        void videoEl.play?.().catch(() => {});
      }
    } catch {
      this.mediaErr = 'Camera access denied. Please allow camera permission.';
    }
  }

  async captureAndRegisterFace(): Promise<void> {
    const video = this.faceVideoRef?.nativeElement;
    const stream = (video?.srcObject as MediaStream | null) ?? this.activeStream;
    const videoTracks = stream && typeof stream.getVideoTracks === 'function' ? stream.getVideoTracks() : [];
    const hasLiveTrack = videoTracks.some((t) => t.readyState === 'live' && !t.muted && t.enabled !== false);
    if (!video || !stream || !hasLiveTrack || video.readyState < 2) {
      this.mediaErr = 'Camera not available or permission denied. Please allow camera access and try again.';
      return;
    }
    if (!video.videoWidth || !video.videoHeight) {
      this.mediaErr = 'Camera is still warming up. Please wait a moment and try again.';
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
      let sawFaceWithoutDescriptor = false;
      for (let i = 0; i < 3; i++) {
        const res = await this.faceId.inspectFrame(video, true);
        if (res.faceCount > 1) {
          this.mediaErr = 'Multiple faces detected. Only the candidate may appear during Face ID registration.';
          return;
        }
        if (res.descriptor && this.faceId.isValidDescriptor(res.descriptor)) {
          samples.push(res.descriptor);
        } else if (res.faceCount === 1) {
          sawFaceWithoutDescriptor = true;
        }
        if (i < 2) {
          await new Promise((r) => setTimeout(r, 150));
        }
      }

      if (samples.length === 0) {
        this.mediaErr = sawFaceWithoutDescriptor
          ? 'Could not extract clean facial features. Ensure even front lighting and retry.'
          : 'No clear face detected in frame. Center your face inside the camera view and retry.';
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
      this.step = this.statusData?.needs_slot_selection ? 'book-slot' : 'instructions';
    } catch (e: any) {
      this.mediaErr = e?.error?.detail || 'Face registration failed.';
    } finally {
      this.busy = false;
    }
  }

  get isMobileDevice(): boolean {
    return isMobileDeviceClient();
  }

  goToMicCheck(): void {
    this.micEnrollGen++;
    this.mediaErr = '';
    this.micMismatchMsg = '';
    this.micVerifying = false;
    this.micPassed = false;
    this.micTranscript = '';
    this.voiceEnrollNote = '';
    this.step = 'mic-check';
  }

  cancelMicCheck(): void {
    this.micEnrollGen++;
    this.micVerifying = false;
    this.stopMedia();
    this.step = 'instructions';
  }

  private micMismatchTimer: ReturnType<typeof setTimeout> | null = null;

  private clearMicMismatchTimer(): void {
    if (this.micMismatchTimer) {
      clearTimeout(this.micMismatchTimer);
      this.micMismatchTimer = null;
    }
  }

  private handleMicTranscriptUpdate(transcript: string): void {
    const cleaned = transcript.trim();
    if (!cleaned || !this.micTesting || this.micPassed || this.micVerifying) return;
    if (cleaned !== this.micTranscript) {
      this.speechStalledMs = 0;
    }
    this.micTranscript = cleaned;

    const check = verifyVoiceCheckPhrase(cleaned, this.studentName, isMobileDeviceClient());
    if (check.verified) {
      this.clearMicMismatchTimer();
      this.micMismatchMsg = '';
      void this.finalizeMicCheckWithVoiceEnroll();
      return;
    }

    // Never flash red mismatch while the student is still speaking mid-sentence.
    // Wait until ~1.8s of silence before showing mismatch feedback.
    this.micMismatchMsg = '';
    this.clearMicMismatchTimer();
    const wordCount = normalizeVoiceWords(cleaned).length;
    const minFeedbackWords = isMobileDeviceClient() ? 3 : 6;
    if (wordCount >= minFeedbackWords) {
      this.micMismatchTimer = setTimeout(() => {
        if (!this.micTesting || this.micPassed || this.micVerifying) return;
        const latest = verifyVoiceCheckPhrase(this.micTranscript, this.studentName, isMobileDeviceClient());
        if (!latest.verified) {
          this.micMismatchMsg = latest.detail;
        }
      }, 1800);
    }
  }

  private async startDeepgramVoiceCheck(): Promise<void> {
    if (!this.micTesting || this.micPassed || this.micVerifying) return;
    if (this.activeSttProvider === 'deepgram') return;

    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      this.stopMedia();
      this.mediaErr = 'No internet connection detected. Please check your internet and tap Retry Voice Check.';
      return;
    }

    try {
      this.speechRec?.stop();
    } catch {}
    this.speechRec = null;

    this.activeSttProvider = 'deepgram';
    this.sttModeLabel = 'Deepgram Live STT';
    this.speechStalledMs = 0;
    this.dgAccumulatedFinal = '';
    this.dgLatestInterim = '';

    const tid = this.auth.getTenantId() || 'default';
    const uname = this.auth.getUsername() || '';
    const ok = await this.stt.start(
      tid,
      uname,
      this.activeStream,
      {
        onTranscript: (text, isFinal) => {
          this.ngZone.run(() => {
            if (!this.micTesting || this.micPassed || this.micVerifying) return;
            const part = (text || '').trim();
            if (isFinal) {
              if (part) {
                this.dgAccumulatedFinal = `${this.dgAccumulatedFinal} ${part}`.trim();
              }
              this.dgLatestInterim = '';
            } else {
              this.dgLatestInterim = part;
            }
            const combined = `${this.dgAccumulatedFinal} ${this.dgLatestInterim}`.trim();
            if (combined) {
              this.handleMicTranscriptUpdate(combined);
            }
          });
        },
        onFallback: (reason) => {
          this.ngZone.run(() => {
            if (!this.micTesting || this.micPassed || this.micVerifying) return;
            this.stopMedia();
            if (reason === 'deepgram_not_configured') {
              this.mediaErr =
                'Speech verification service is unavailable and browser speech recognition failed. Please check your browser/internet and try again.';
            } else {
              this.mediaErr =
                'Internet connection is too slow or unstable to verify speech. Please check your connection and tap Retry Voice Check.';
            }
          });
        },
        onError: () => {
          this.ngZone.run(() => {
            if (!this.micTesting || this.micPassed || this.micVerifying) return;
            this.stopMedia();
            this.mediaErr =
              'Internet connection dropped during speech verification. Please check your connection and tap Retry Voice Check.';
          });
        },
      },
      '',
      'voice_check',
    );
    if (!ok && this.micTesting && !this.mediaErr) {
      this.stopMedia();
      this.mediaErr =
        'Internet connection is too slow or unavailable for speech verification. Please check your connection and retry.';
    }
  }

  async startMicCheck(): Promise<void> {
    this.micEnrollGen++;
    this.stopMedia();
    this.mediaErr = '';
    this.micMismatchMsg = '';
    this.micTranscript = '';
    this.micPassed = false;
    this.micVerifying = false;
    this.micPcmChunks = [];
    this.voiceEnrollNote = '';
    this.speechStalledMs = 0;
    this.dgAccumulatedFinal = '';
    this.dgLatestInterim = '';

    if (typeof navigator !== 'undefined' && navigator.onLine === false) {
      this.mediaErr = 'No internet connection detected. Please check your internet and tap Retry Voice Check.';
      return;
    }

    this.micTesting = true;
    try {
      this.activeStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: false,
      });
      try {
        this.audioCtx = new AudioContext({ sampleRate: 16000 });
      } catch {
        this.audioCtx = new AudioContext();
      }
      if (this.audioCtx.state === 'suspended') {
        void this.audioCtx.resume().catch(() => {});
      }
      this.micSampleRate = Math.round(this.audioCtx.sampleRate || 16000);
      const src = this.audioCtx.createMediaStreamSource(this.activeStream);
      const analyser = this.audioCtx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);

      // Capture PCM for Voiceprint Enrollment & Deepgram verification
      this.micProcNode = this.audioCtx.createScriptProcessor(2048, 1, 1);
      this.micGainNode = this.audioCtx.createGain();
      this.micGainNode.gain.value = 0;
      src.connect(this.micProcNode);
      this.micProcNode.connect(this.micGainNode);
      this.micGainNode.connect(this.audioCtx.destination);
      const maxChunks = Math.ceil((12 * this.micSampleRate) / 2048);
      this.micProcNode.onaudioprocess = (ev) => {
        if (!this.micTesting) return;
        const ch = ev.inputBuffer.getChannelData(0);
        const i16 = new Int16Array(ch.length);
        for (let i = 0; i < ch.length; i++) {
          const s = Math.max(-1, Math.min(1, ch[i]));
          i16[i] = s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
        }
        if (this.micPcmChunks.length >= maxChunks) this.micPcmChunks.shift();
        this.micPcmChunks.push(i16);
      };

      const data = new Uint8Array(analyser.frequencyBinCount);
      let lastTickTs = performance.now();

      const tick = (nowTs: number) => {
        if (!this.micTesting) return;
        const dt = Math.min(100, Math.max(0, nowTs - lastTickTs));
        lastTickTs = nowTs;
        analyser.getByteFrequencyData(data);
        const avg = data.reduce((a, b) => a + b, 0) / data.length;
        this.micLevel = Math.min(100, Math.round(avg * 2.2));
        if (this.micLevel > 15 && !this.micPassed && !this.micVerifying) {
          this.speechStalledMs += dt;
          if (this.activeSttProvider === 'web_speech' && this.speechStalledMs >= 4000) {
            void this.startDeepgramVoiceCheck();
            return;
          }
          if (this.activeSttProvider === 'deepgram' && this.speechStalledMs >= 6500) {
            this.ngZone.run(() => {
              this.stopMedia();
              this.mediaErr =
                'Internet connection is too slow - speech verification timed out waiting for server response. Please check your connection and try again.';
            });
            return;
          }
        }
        this.rafId = requestAnimationFrame(tick);
      };
      this.rafId = requestAnimationFrame(tick);

      const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
      if (!SR) {
        await this.startDeepgramVoiceCheck();
        return;
      }

      this.activeSttProvider = 'web_speech';
      this.sttModeLabel = 'Browser Speech Recognition';
      this.speechRec = new SR();
      this.speechRec.continuous = true;
      this.speechRec.interimResults = true;
      this.speechRec.lang = 'en-US';
      this.speechRec.onresult = (ev: any) => {
        let combined = '';
        for (let i = 0; i < ev.results.length; i++) {
          combined += (ev.results[i]?.[0]?.transcript || '') + ' ';
        }
        const cleaned = combined.trim();
        this.ngZone.run(() => {
          this.handleMicTranscriptUpdate(cleaned);
        });
      };
      this.speechRec.onerror = (err: any) => {
        this.ngZone.run(() => {
          if (!this.micTesting || this.micPassed || this.micVerifying) return;
          if (err?.error && err.error !== 'no-speech' && err.error !== 'aborted') {
            void this.startDeepgramVoiceCheck();
          }
        });
      };
      this.speechRec.onend = () => {
        if (this.micTesting && !this.micPassed && !this.micVerifying && this.activeSttProvider === 'web_speech') {
          setTimeout(() => {
            if (
              this.micTesting &&
              !this.micPassed &&
              !this.micVerifying &&
              this.activeSttProvider === 'web_speech' &&
              this.speechRec
            ) {
              try {
                this.speechRec.start();
              } catch {
                void this.startDeepgramVoiceCheck();
              }
            }
          }, 250);
        }
      };
      try {
        this.speechRec.start();
      } catch {
        await this.startDeepgramVoiceCheck();
      }
    } catch {
      this.stopMedia();
      this.mediaErr = 'Microphone access denied. Please allow microphone permission.';
    }
  }

  private async finalizeMicCheckWithVoiceEnroll(): Promise<void> {
    if (this.micPassed || this.micVerifying) return;
    const transcriptSnapshot = this.micTranscript.trim();
    const sttSrc = this.activeSttProvider || 'web_speech';
    const myGen = this.micEnrollGen;

    this.clearMicMismatchTimer();
    this.micVerifying = true;
    this.mediaErr = '';
    this.micMismatchMsg = '';
    this.voiceEnrollNote = 'Verifying sentence & enrolling voiceprint...';

    // Stop STT listeners immediately while letting the audio node flush trailing ~250ms syllables.
    try {
      this.speechRec?.stop();
    } catch {}
    this.speechRec = null;
    this.stt.stop();

    await new Promise((resolve) => setTimeout(resolve, 250));
    if (myGen !== this.micEnrollGen) return;

    const chunks = this.micPcmChunks.slice();
    const sr = this.micSampleRate || 16000;
    this.stopMedia();
    if (chunks.length === 0) {
      this.micVerifying = false;
      this.mediaErr = 'No microphone audio captured. Please click Retry Voice Check and speak clearly.';
      return;
    }

    const wavBlob = encodeWavMono16(chunks, sr);
    const req = this.studentService.enrollVoice(wavBlob, '', {
      spokenTranscript: transcriptSnapshot,
      studentName: this.studentName,
      isMobile: isMobileDeviceClient(),
      sttSource: sttSrc,
    });
    this.voiceEnrollPromise = req;

    try {
      const res = await req;
      this.ngZone.run(() => {
        if (myGen !== this.micEnrollGen) return;
        this.micVerifying = false;
        if (res?.verified) {
          this.micPassed = true;
          this.voiceEnrollNote = res?.enrolled
            ? 'Voiceprint registered for live proctoring.'
            : 'Sentence verified; live voice baseline will calibrate on Q1.';
        } else {
          this.micPassed = false;
          this.voiceEnrollNote = '';
          const detailText = res?.detail || 'Spoken sentence did not match. Please read the sentence clearly and retry.';
          // Single source of truth: sync top "Heard:" caption to server's authoritative transcript
          const heardMatch = detailText.match(/\(Heard:\s*"([^"]+)"\)/i);
          if (res?.transcript) {
            this.micTranscript = String(res.transcript).trim();
          } else if (heardMatch?.[1]) {
            this.micTranscript = heardMatch[1].trim();
          }
          this.mediaErr = detailText;
        }
      });
    } catch (err: any) {
      this.ngZone.run(() => {
        if (myGen !== this.micEnrollGen) return;
        this.micVerifying = false;
        this.micPassed = false;
        this.voiceEnrollNote = '';
        const status = Number(err?.status ?? -1);
        if (err?.name === 'TimeoutError' || status === 0 || status === 503 || status === 504) {
          this.mediaErr =
            err?.error?.detail ||
            'Internet connection is too slow or unavailable for speech verification. Please check your connection and try again.';
        } else {
          this.mediaErr =
            err?.error?.detail || 'Sentence verification failed. Please read the exact sentence clearly and retry.';
        }
      });
    } finally {
      if (this.voiceEnrollPromise === req) {
        this.voiceEnrollPromise = null;
      }
    }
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
    if (!video || !video.videoWidth || !video.videoHeight || video.readyState < 2) {
      this.mediaErr = 'Camera is still warming up. Please wait a moment and try again.';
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
      } else if ((res as any).borderline) {
        this.mediaErr =
          res.reason ||
          'Face almost matched (possible glasses or lighting change). Please adjust lighting or briefly remove glasses and retry.';
      } else {
        this.mediaErr = res.reason || 'Face mismatch detected. Please look directly at the camera or re-register Face ID.';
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
    this.startReadyDisplayWatch();
  }

  async refreshReadyDisplayCheck(): Promise<boolean> {
    if (this.scheduledProvider !== 'web_portal' || this.proctor.isMobileDevice()) {
      this.portalDisplayBlocked = false;
      this.portalDisplayUnsupported = false;
      this.portalDisplayMsg = '';
      return true;
    }
    if (this.readyDisplayBusy) {
      return !this.portalDisplayBlocked && !this.portalDisplayUnsupported;
    }
    this.readyDisplayBusy = true;
    try {
      const res = await this.proctor.checkPortalDisplay();
      this.ngZone.run(() => {
        this.portalDisplayBlocked = res.multiScreenDetected;
        this.portalDisplayUnsupported = !res.supported;
        this.portalDisplayMsg = res.message;
        if (!res.multiScreenDetected && res.supported && this.mediaErr && this.mediaErr === this.portalDisplayMsg) {
          this.mediaErr = '';
        }
      });
      return res.supported && !res.multiScreenDetected;
    } finally {
      this.readyDisplayBusy = false;
    }
  }

  private startReadyDisplayWatch(): void {
    this.stopReadyDisplayWatch();
    if (this.scheduledProvider !== 'web_portal' || this.proctor.isMobileDevice()) {
      return;
    }
    void this.refreshReadyDisplayCheck();
    try {
      (window.screen as unknown as EventTarget | undefined)?.addEventListener?.('change', this.onReadyScreenChange);
    } catch {}
    window.addEventListener('resize', this.onReadyScreenChange);
    this.readyScreenTimer = setInterval(() => {
      if (this.step !== 'ready') {
        this.stopReadyDisplayWatch();
        return;
      }
      void this.refreshReadyDisplayCheck();
    }, 2500);
  }

  private stopReadyDisplayWatch(): void {
    if (this.readyScreenTimer !== null) {
      clearInterval(this.readyScreenTimer);
      this.readyScreenTimer = null;
    }
    try {
      (window.screen as unknown as EventTarget | undefined)?.removeEventListener?.('change', this.onReadyScreenChange);
    } catch {}
    window.removeEventListener('resize', this.onReadyScreenChange);
  }

  async launchPortalExam(): Promise<void> {
    this.busy = true;
    this.mediaErr = '';
    try {
      if (this.scheduledProvider !== 'web_portal') {
        if (!this.cameraVerified) {
          this.mediaErr = `Please complete Face Verification before joining your ${this.providerLabel} interview.`;
          this.goToCameraCheck();
          return;
        }
        this.stopReadyDisplayWatch();
        const res = await this.studentService.launchMeeting();
        this.meetingInfo = res;
        this.meetingRoomState = 'preparing';
        this.meetingRoomNotice = 'Preparing your interview room. Please stay on this page...';
        this.meetingOpenedOnce = false;
        this.step = 'meeting-live';
        await this.startMeetingCompanion(res.session_id);
        return;
      }

      const displayOk = await this.refreshReadyDisplayCheck();
      if (!displayOk) {
        this.mediaErr =
          this.portalDisplayMsg ||
          'Multiple displays or an unsupported desktop browser detected. Use Google Chrome on a single screen to continue.';
        return;
      }

      let sharedScreen: MediaStream | null = null;
      const scrRes = await this.proctor.requestEntireScreenStream();
      if (scrRes.error) {
        this.mediaErr = scrRes.error;
        return;
      }
      sharedScreen = scrRes.stream || null;

      try {
        if (this.voiceEnrollPromise) {
          await Promise.race([
            this.voiceEnrollPromise.catch(() => null),
            new Promise((resolve) => setTimeout(resolve, 4000)),
          ]);
        }
        const qRes = await this.studentService.getExamQuestions();
        const questions = qRes.questions || [];
        if (questions.length === 0) {
          sharedScreen?.getTracks().forEach((t) => t.stop());
          this.mediaErr = 'No questions found for your organization/group yet. Contact your administrator.';
          return;
        }
        const assignedSnapshot = questions.map((q: any) => ({
          question_id: q.question_id,
          question: q.question || '[Image Question]',
          category: q.category || 'General',
        }));
        const startRes = await this.studentService.startExam(questions.length, assignedSnapshot);
        this.activeSessionId = startRes.session_id;
        this.examEffectiveSettings = startRes.effective_settings || this.statusData?.effective_settings || {};
        this.examQuestions = questions;
        this.preSharedScreenStream = sharedScreen;
        this.stopReadyDisplayWatch();
        this.step = 'exam';
      } catch (innerErr) {
        sharedScreen?.getTracks().forEach((t) => t.stop());
        throw innerErr;
      }
    } catch (e: any) {
      const detail = String(e?.error?.detail || '');
      if (e?.status === 409 && /missed|10-minute|another interview scheduled/i.test(detail)) {
        await this.loadStatus();
        return;
      }
      if (Number(e?.status || 0) >= 500 || /\b(bot|docker|container|npipe|http 5|503|502)\b/i.test(detail)) {
        this.mediaErr = 'Server is currently busy. Please try again in a moment, or kindly contact your company/institution.';
        return;
      }
      this.mediaErr = detail || 'Server is currently busy. Please try again shortly, or kindly contact your company/institution.';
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
    this.startMeetingStatusPoll(sessionId);
  }

  openMeetingWindow(): void {
    const url = this.meetingInfo?.redirect_url;
    if (!url) return;
    this.meetingOpenedOnce = true;
    const sid = this.meetingInfo?.session_id;
    if (sid) {
      void this.studentService.markMeetingJoinClicked(sid).catch(() => {});
    }
    window.open(url, '_blank', 'noopener');
  }

  private startMeetingStatusPoll(sessionId: string): void {
    this.stopMeetingStatusPoll();
    const checkOnce = async () => {
      try {
        const res = await this.studentService.getMeetingSessionStatus(sessionId);
        const st = (res?.state || 'preparing') as typeof this.meetingRoomState;
        this.meetingRoomState = st;
        if (res?.join_url && this.meetingInfo) {
          this.meetingInfo = { ...this.meetingInfo, redirect_url: res.join_url };
        }
        if (st === 'ready' || st === 'in_progress') {
          this.meetingRoomNotice = this.meetingOpenedOnce
            ? `Your ${this.providerLabel} interview is active. Keep this tab open.`
            : `Your ${this.providerLabel} room is ready. Click Open below to start.`;
        } else if (st === 'failed') {
          this.meetingRoomNotice = '';
          this.meetingWarningMsg = res?.message || 'Technical issue detected — please try again.';
          this.stopMeetingStatusPoll();
        } else if (st === 'terminated') {
          this.meetingWarningMsg = res?.message || 'Your interview session has ended.';
          this.stopMeetingCompanion();
        } else if (st === 'completed') {
          this.meetingRoomNotice = res?.message || 'Your interview has been completed.';
          this.stopMeetingStatusPoll();
        }
      } catch {
        /* ignore transient network poll errors */
      }
    };
    void checkOnce();
    this.meetingStatusTimer = setInterval(() => {
      void checkOnce();
    }, 2000);
  }

  private stopMeetingStatusPoll(): void {
    if (this.meetingStatusTimer) {
      clearInterval(this.meetingStatusTimer);
      this.meetingStatusTimer = null;
    }
  }

  exitMeetingCompanion(): void {
    this.stopMeetingCompanion();
    void this.loadStatus();
  }

  async logout(): Promise<void> {
    this.stopMedia();
    this.stopMeetingCompanion();
    await this.auth.logout(true);
  }

  private stopMeetingCompanion(): void {
    this.stopMeetingStatusPoll();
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
    this.micLevel = 0;
    this.activeSttProvider = '';
    this.sttModeLabel = '';
    this.stt.stop();
    if (this.rafId !== null) {
      cancelAnimationFrame(this.rafId);
      this.rafId = null;
    }
    try {
      this.speechRec?.stop();
    } catch {}
    this.speechRec = null;
    if (this.micProcNode) {
      this.micProcNode.onaudioprocess = null;
      try { this.micProcNode.disconnect(); } catch {}
      this.micProcNode = null;
    }
    if (this.micGainNode) {
      try { this.micGainNode.disconnect(); } catch {}
      this.micGainNode = null;
    }
    this.micPcmChunks = [];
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
