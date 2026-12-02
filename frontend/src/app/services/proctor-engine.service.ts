import { Injectable, NgZone, inject } from '@angular/core';
import { StudentService } from './student.service';
import { FaceIdService } from './face-id.service';

export type ProctorMode = 'portal' | 'meeting';

export function formatProctorEventLabel(ev?: string): string {
  const map: Record<string, string> = {
    multiple_speakers_detected: 'Multiple Speakers Detected',
    voice_mismatch: 'Different Speaker (Voice Mismatch)',
    face_mismatch: 'Face Identity Mismatch',
    multiple_faces_detected: 'Multiple Faces Detected',
    no_face_detected: 'No Face Visible',
    screen_share_stopped: 'Screen Sharing Stopped',
  };
  return map[ev || ''] || ev || 'Alert';
}

@Injectable({ providedIn: 'root' })
export class ProctorEngineService {
  private ngZone = inject(NgZone);
  private studentService = inject(StudentService);
  private faceId = inject(FaceIdService);

  private active = false;
  private mode: ProctorMode = 'portal';
  private sessionId = '';
  private maxWarnings = 5;
  private warningCount = 0;
  private lastAlertTime = new Map<string, number>();
  private videoEl: HTMLVideoElement | null = null;
  private monitorInterval: any = null;
  private isFullscreenActive = false;

  private onWarningCb?: (msg: string, count: number, max: number) => void;
  private onTerminateCb?: (reason: string) => void;

  start(opts: {
    sessionId: string;
    mode: ProctorMode;
    maxWarnings: number;
    videoElement?: HTMLVideoElement | null;
    onWarning: (msg: string, count: number, max: number) => void;
    onTerminate: (reason: string) => void;
  }): void {
    if (this.active) this.stop();
    this.active = true;
    this.sessionId = opts.sessionId;
    this.mode = opts.mode;
    this.maxWarnings = Math.max(1, opts.maxWarnings || 5);
    this.warningCount = 0;
    this.lastAlertTime.clear();
    this.videoEl = opts.videoElement || null;
    this.onWarningCb = opts.onWarning;
    this.onTerminateCb = opts.onTerminate;

    this.attachListeners();
    if (this.mode === 'portal' && !this.isMobileDevice()) {
      this.requestFullscreen();
    }
    this.startPeriodicChecks();
  }

  isMobileDevice(): boolean {
    const ua = navigator.userAgent || '';
    if (/android|iphone|ipad|ipod|mobile/i.test(ua)) return true;
    return window.innerWidth <= 768 && 'ontouchstart' in window;
  }

  async requestEntireScreenStream(): Promise<{ stream?: MediaStream; error?: string; skippedMobile?: boolean }> {
    if (this.isMobileDevice() || typeof navigator.mediaDevices?.getDisplayMedia !== 'function') {
      return { skippedMobile: true };
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({
        video: { displaySurface: 'monitor' } as any,
        audio: false,
        preferCurrentTab: false,
      } as any);
    } catch {
      try {
        stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
      } catch {
        return {
          error: 'Entire screen sharing is mandatory to take this exam. Please allow screen sharing and try again.',
        };
      }
    }
    const track = stream.getVideoTracks()[0];
    const surface = (track?.getSettings?.() as any)?.displaySurface;
    if (surface && surface !== 'monitor') {
      stream.getTracks().forEach((t) => t.stop());
      return {
        error: 'Please choose "Entire Screen" (not a single tab or window) so live proctoring can monitor your full screen.',
      };
    }
    return { stream };
  }

  stop(): void {
    this.active = false;
    this.detachListeners();
    if (this.monitorInterval) {
      clearInterval(this.monitorInterval);
      this.monitorInterval = null;
    }
    if (document.fullscreenElement) {
      document.exitFullscreen?.().catch(() => {});
    }
    document.body.style.userSelect = '';
  }

  private requestFullscreen(): void {
    const el = document.documentElement;
    el.requestFullscreen?.()
      .then(() => (this.isFullscreenActive = true))
      .catch(() => {});
  }

  private attachListeners(): void {
    document.body.style.userSelect = 'none';
    document.addEventListener('contextmenu', this.onContextMenu);
    document.addEventListener('copy', this.onCopyCutPaste);
    document.addEventListener('cut', this.onCopyCutPaste);
    document.addEventListener('paste', this.onCopyCutPaste);
    document.addEventListener('keydown', this.onKeyDown, true);
    document.addEventListener('visibilitychange', this.onVisibilityChange);
    document.addEventListener('fullscreenchange', this.onFullscreenChange);
  }

  private detachListeners(): void {
    document.removeEventListener('contextmenu', this.onContextMenu);
    document.removeEventListener('copy', this.onCopyCutPaste);
    document.removeEventListener('cut', this.onCopyCutPaste);
    document.removeEventListener('paste', this.onCopyCutPaste);
    document.removeEventListener('keydown', this.onKeyDown, true);
    document.removeEventListener('visibilitychange', this.onVisibilityChange);
    document.removeEventListener('fullscreenchange', this.onFullscreenChange);
  }

  private onContextMenu = (e: Event) => {
    if (!this.active) return;
    e.preventDefault();
    this.reportViolation('right_click', 'Right-click is disabled during exam', false);
  };

  private onCopyCutPaste = (e: Event) => {
    if (!this.active) return;
    e.preventDefault();
    this.reportViolation('copy_attempt', 'Copy/Cut/Paste is disabled during exam', false);
  };

  private onKeyDown = (e: KeyboardEvent) => {
    if (!this.active) return;
    const ctrl = e.ctrlKey || e.metaKey;
    const k = e.key.toLowerCase();

    if (e.key === 'F12' || (ctrl && e.shiftKey && ['i', 'j', 'c'].includes(k))) {
      e.preventDefault();
      this.reportViolation('devtools_attempt', 'Developer Tools (F12 / Inspect) blocked', true);
      return;
    }
    if (e.key === 'Escape' && this.mode === 'portal') {
      e.preventDefault();
      this.reportViolation('escape_key_exit', 'Escape / Exit Fullscreen attempted', true);
      return;
    }
    if (
      e.key === 'F5' ||
      e.key === 'F11' ||
      (ctrl && ['t', 'n', 'w', 'r', 'p', 'f', 's', 'u'].includes(k)) ||
      (e.altKey && e.key === 'Tab')
    ) {
      e.preventDefault();
      this.reportViolation('tab_switch', `Blocked shortcut (${e.key})`, true);
    }
  };

  private onVisibilityChange = () => {
    if (!this.active || this.mode !== 'portal') return;
    if (document.hidden) {
      this.reportViolation('tab_switch', 'Switched tab or browser window', true);
    }
  };

  private onFullscreenChange = () => {
    if (!this.active || this.mode !== 'portal') return;
    const nowFull = !!document.fullscreenElement;
    if (!nowFull && this.isFullscreenActive) {
      this.reportViolation('fullscreen_exit', 'Exited fullscreen mode', true);
      setTimeout(() => this.active && this.requestFullscreen(), 800);
    }
    this.isFullscreenActive = nowFull;
  };

  private startPeriodicChecks(): void {
    let consecutiveNoFace = 0;
    let tickCount = 0;
    let verifyDue = true;
    let checkBusy = false;

    void this.faceId.ensureLoaded().catch(() => {});

    this.monitorInterval = setInterval(async () => {
      if (!this.active || !this.videoEl || !this.videoEl.videoWidth || checkBusy) return;
      checkBusy = true;
      tickCount++;
      if (tickCount % 2 === 0) {
        verifyDue = true;
      }
      try {
        const info = await this.faceId.inspectFrame(this.videoEl, verifyDue);
        if (info.faceCount === 0) {
          consecutiveNoFace++;
          if (consecutiveNoFace >= 2) {
            consecutiveNoFace = 0;
            this.reportViolation('no_face_detected', 'Candidate face not visible in camera', true);
          }
        } else if (info.faceCount > 1) {
          consecutiveNoFace = 0;
          this.reportViolation('multiple_faces_detected', `${info.faceCount} faces detected in camera`, true);
        } else {
          consecutiveNoFace = 0;
          if (verifyDue && info.descriptor) {
            verifyDue = false;
            const snap = this.captureSnapshot();
            const res = await this.studentService.verifyFace({
              face_descriptor: info.descriptor,
              session_id: this.sessionId,
              context: 'continuous',
              snapshot_b64: snap,
            });
            if (res && res.matched === false) {
              this.ngZone.run(() => {
                if (typeof res.warnings === 'number') this.warningCount = res.warnings;
                this.onWarningCb?.('Face identity mismatch detected', this.warningCount, this.maxWarnings);
                if (res.should_terminate || this.warningCount >= this.maxWarnings) {
                  this.stop();
                  this.onTerminateCb?.(`Exceeded maximum proctoring warnings (${this.maxWarnings}).`);
                }
              });
            }
          }
        }
      } catch {
      } finally {
        checkBusy = false;
      }
    }, 5000);
  }

  private captureSnapshot(): string | undefined {
    const v = this.videoEl;
    if (!v || !v.videoWidth) return undefined;
    try {
      const c = document.createElement('canvas');
      c.width = 320;
      c.height = Math.round((v.videoHeight / v.videoWidth) * 320) || 240;
      c.getContext('2d')?.drawImage(v, 0, 0, c.width, c.height);
      return c.toDataURL('image/jpeg', 0.7);
    } catch {
      return undefined;
    }
  }

  reportViolation(eventType: string, message: string, isCritical: boolean): void {
    const now = Date.now();
    const last = this.lastAlertTime.get(eventType) || 0;
    if (now - last < 4000) return;
    this.lastAlertTime.set(eventType, now);

    const eventId = `ev_${now}_${Math.random().toString(36).slice(2, 8)}`;
    const snapshot = isCritical ? this.captureSnapshot() : undefined;

    this.studentService
      .logProctorEvent({
        session_id: this.sessionId,
        event_type: eventType,
        detail: message,
        event_id: eventId,
        snapshot_b64: snapshot,
      })
      .then((res) => {
        this.ngZone.run(() => {
          if (typeof res?.warnings === 'number') {
            this.warningCount = res.warnings;
          } else if (isCritical) {
            this.warningCount++;
          }
          if (isCritical || res?.warnings) {
            this.onWarningCb?.(message, this.warningCount, this.maxWarnings);
          }
          if (res?.should_terminate || this.warningCount >= this.maxWarnings) {
            this.stop();
            this.onTerminateCb?.(`Exceeded maximum proctoring warnings (${this.maxWarnings}).`);
          }
        });
      })
      .catch(() => {
        if (isCritical) {
          this.ngZone.run(() => {
            this.warningCount++;
            this.onWarningCb?.(message, this.warningCount, this.maxWarnings);
          });
        }
      });
  }
}
