import { Injectable, NgZone, inject } from '@angular/core';
import { StudentService } from './student.service';
import { FaceIdService } from './face-id.service';
import { inspectBrowserDisplays, MultiScreenCheckResult } from './display-proctor';

export type ProctorMode = 'portal' | 'meeting';

export function isMobileUserAgent(ua: string): boolean {
  return /android|iphone|ipad|ipod|mobile/i.test(ua || '');
}

export function formatProctorEventLabel(ev?: string): string {
  const clean = String(ev || '').trim();
  const map: Record<string, string> = {
    multiple_speakers_detected: 'Multiple Speakers Detected',
    voice_mismatch: 'Different Speaker (Voice Mismatch)',
    face_mismatch: 'Face Identity Mismatch',
    multiple_faces_detected: 'Multiple Faces Detected',
    no_face_detected: 'No Face Visible',
    looking_away: 'Looking Away / Head Turned',
    screen_share_stopped: 'Screen Sharing Stopped',
    multiple_screens_detected: 'External / Second Screen Detected',
    tab_switch: 'Tab / Window Switch Detected',
    fullscreen_exit: 'Fullscreen Exit Detected',
    devtools_attempt: 'Developer Tools Blocked',
    escape_key_exit: 'Escape / Exit Fullscreen Attempt',
    split_screen_detected: 'Split Screen Detected',
    app_switcher_detected: 'App Switcher Detected',
    screenshot_attempt: 'Screenshot Attempt Detected',
    right_click: 'Right-Click Blocked',
    copy_attempt: 'Copy / Cut / Paste Blocked',
  };
  if (map[clean]) return map[clean];
  if (!clean) return 'Alert';
  return clean.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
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
  private blurTimer: any = null;
  private isFullscreenActive = false;
  private isMultiScreenActive = false;
  private multiScreenCheckBusy = false;
  private screenCheckTimer: ReturnType<typeof setInterval> | null = null;
  private screenDetailsRef: EventTarget | null = null;
  private suppressFocusCheck = false;
  public examUiLocked = false;

  private onWarningCb?: (msg: string, count: number, max: number) => void;
  private onTerminateCb?: (reason: string) => void;
  private onFullscreenChangeCb?: (inFullscreen: boolean) => void;
  private onFocusChangeCb?: (hasFocus: boolean) => void;
  private onMultiScreenChangeCb?: (blocked: boolean, detail: string) => void;

  setExamUiLocked(locked: boolean): void {
    this.examUiLocked = locked;
  }

  setFocusCheckSuppressed(suppressed: boolean): void {
    this.suppressFocusCheck = suppressed;
    if (suppressed && this.blurTimer) {
      clearTimeout(this.blurTimer);
      this.blurTimer = null;
    }
  }

  start(opts: {
    sessionId: string;
    mode: ProctorMode;
    maxWarnings: number;
    videoElement?: HTMLVideoElement | null;
    onWarning: (msg: string, count: number, max: number) => void;
    onTerminate: (reason: string) => void;
    onFullscreenChange?: (inFullscreen: boolean) => void;
    onFocusChange?: (hasFocus: boolean) => void;
    onMultiScreenChange?: (blocked: boolean, detail: string) => void;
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
    this.onFullscreenChangeCb = opts.onFullscreenChange;
    this.onFocusChangeCb = opts.onFocusChange;
    this.onMultiScreenChangeCb = opts.onMultiScreenChange;
    this.isFullscreenActive = !!document.fullscreenElement;
    this.isMultiScreenActive = false;
    this.multiScreenCheckBusy = false;

    this.attachListeners();
    if (this.mode === 'portal' && !this.isMobileDevice()) {
      void this.enterStrictFullscreen();
      this.startPortalDisplayMonitor();
    }
    this.startPeriodicChecks();
  }

  async checkPortalDisplay(): Promise<MultiScreenCheckResult> {
    return inspectBrowserDisplays(this.isMobileDevice());
  }

  isMobileDevice(): boolean {
    const ua = navigator.userAgent || '';
    if (isMobileUserAgent(ua)) return true;
    const coarsePointer = typeof window.matchMedia === 'function' && window.matchMedia('(pointer: coarse)').matches;
    return coarsePointer && window.innerWidth <= 768;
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
    this.examUiLocked = false;
    this.suppressFocusCheck = false;
    this.detachListeners();
    if (this.blurTimer) {
      clearTimeout(this.blurTimer);
      this.blurTimer = null;
    }
    if (this.monitorInterval) {
      clearInterval(this.monitorInterval);
      this.monitorInterval = null;
    }
    this.stopPortalDisplayMonitor();
    this.isMultiScreenActive = false;
    this.multiScreenCheckBusy = false;
    this.onMultiScreenChangeCb = undefined;
    try {
      (navigator as any).keyboard?.unlock?.();
    } catch {}
    if (document.fullscreenElement) {
      document.exitFullscreen?.().catch(() => {});
    }
    this.isFullscreenActive = false;
    document.body.style.userSelect = '';
  }

  private onDisplayConfigChange = () => {
    if (!this.active || this.mode !== 'portal' || this.isMobileDevice()) return;
    void this.evaluateActivePortalDisplay();
  };

  private startPortalDisplayMonitor(): void {
    this.stopPortalDisplayMonitor();
    void this.evaluateActivePortalDisplay();
    try {
      (window.screen as unknown as EventTarget | undefined)?.addEventListener?.('change', this.onDisplayConfigChange);
    } catch {}
    window.addEventListener('resize', this.onDisplayConfigChange);
    this.screenCheckTimer = setInterval(() => {
      void this.evaluateActivePortalDisplay();
    }, 2500);
    void this.attachGrantedScreenDetailsListener();
  }

  private async attachGrantedScreenDetailsListener(): Promise<void> {
    if (typeof window === 'undefined' || typeof (window as unknown as { getScreenDetails?: unknown }).getScreenDetails !== 'function') {
      return;
    }
    try {
      const perms = (navigator as Navigator & {
        permissions?: { query?: (desc: { name: string }) => Promise<{ state?: string }> };
      }).permissions;
      const permStatus = perms?.query ? await perms.query({ name: 'window-management' }) : null;
      if (!this.active || this.mode !== 'portal' || permStatus?.state !== 'granted') return;
      const details = await (window as unknown as {
        getScreenDetails: () => Promise<EventTarget | null>;
      }).getScreenDetails();
      if (!this.active || this.mode !== 'portal' || !details) {
        return;
      }
      this.screenDetailsRef = details;
      details.addEventListener?.('screenschange', this.onDisplayConfigChange);
    } catch {}
  }

  private stopPortalDisplayMonitor(): void {
    if (this.screenCheckTimer !== null) {
      clearInterval(this.screenCheckTimer);
      this.screenCheckTimer = null;
    }
    try {
      (window.screen as unknown as EventTarget | undefined)?.removeEventListener?.('change', this.onDisplayConfigChange);
    } catch {}
    window.removeEventListener('resize', this.onDisplayConfigChange);
    if (this.screenDetailsRef) {
      try {
        this.screenDetailsRef.removeEventListener?.('screenschange', this.onDisplayConfigChange);
      } catch {}
      this.screenDetailsRef = null;
    }
  }

  private async evaluateActivePortalDisplay(): Promise<void> {
    if (!this.active || this.mode !== 'portal' || this.isMobileDevice() || this.multiScreenCheckBusy) return;
    this.multiScreenCheckBusy = true;
    try {
      const res = await this.checkPortalDisplay();
      if (!this.active || this.mode !== 'portal') return;
      if (res.multiScreenDetected) {
        const wasActive = this.isMultiScreenActive;
        this.isMultiScreenActive = true;
        this.ngZone.run(() => this.onMultiScreenChangeCb?.(true, res.message));
        if (!wasActive) {
          this.reportViolation(
            'multiple_screens_detected',
            res.message || 'External or secondary screen detected during exam',
            true,
          );
        }
      } else if (this.isMultiScreenActive) {
        this.isMultiScreenActive = false;
        this.ngZone.run(() => this.onMultiScreenChangeCb?.(false, ''));
      }
    } finally {
      this.multiScreenCheckBusy = false;
    }
  }

  async enterStrictFullscreen(): Promise<boolean> {
    const el = document.documentElement;
    if (!document.fullscreenElement) {
      try {
        await el.requestFullscreen?.({ navigationUI: 'hide' } as FullscreenOptions);
      } catch {
        try {
          await el.requestFullscreen?.();
        } catch {}
      }
    }
    const locked = !!document.fullscreenElement;
    this.isFullscreenActive = locked;
    if (locked) {
      try {
        await (navigator as any).keyboard?.lock?.(['Escape', 'Tab', 'ContextMenu']);
      } catch {}
    }
    this.ngZone.run(() => this.onFullscreenChangeCb?.(locked));
    return locked;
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
    window.addEventListener('blur', this.onWindowBlur);
    window.addEventListener('focus', this.onWindowFocus);
    window.addEventListener('beforeunload', this.onBeforeUnload);
  }

  private detachListeners(): void {
    document.removeEventListener('contextmenu', this.onContextMenu);
    document.removeEventListener('copy', this.onCopyCutPaste);
    document.removeEventListener('cut', this.onCopyCutPaste);
    document.removeEventListener('paste', this.onCopyCutPaste);
    document.removeEventListener('keydown', this.onKeyDown, true);
    document.removeEventListener('visibilitychange', this.onVisibilityChange);
    document.removeEventListener('fullscreenchange', this.onFullscreenChange);
    window.removeEventListener('blur', this.onWindowBlur);
    window.removeEventListener('focus', this.onWindowFocus);
    window.removeEventListener('beforeunload', this.onBeforeUnload);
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
      (e.key === 'Tab' && (ctrl || e.altKey)) ||
      (e.altKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) ||
      (ctrl && ['t', 'n', 'w', 'r', 'p', 'f', 's', 'u', 'l', 'k', '1', '2', '3', '4', '5', '6', '7', '8', '9'].includes(k))
    ) {
      e.preventDefault();
      this.reportViolation('tab_switch', `Blocked shortcut (${e.key})`, true);
    }
  };

  private onVisibilityChange = () => {
    if (!this.active || this.mode !== 'portal' || this.suppressFocusCheck) return;
    if (document.hidden) {
      this.ngZone.run(() => this.onFocusChangeCb?.(false));
      this.reportViolation('tab_switch', 'Switched tab or browser window', true);
    } else if (document.hasFocus()) {
      this.ngZone.run(() => this.onFocusChangeCb?.(true));
    }
  };

  private onWindowBlur = () => {
    if (!this.active || this.mode !== 'portal' || this.suppressFocusCheck) return;
    if (this.blurTimer) clearTimeout(this.blurTimer);
    this.blurTimer = setTimeout(() => {
      if (this.active && this.mode === 'portal' && !this.suppressFocusCheck && !document.hasFocus()) {
        this.ngZone.run(() => {
          this.onFocusChangeCb?.(false);
          this.reportViolation('tab_switch', 'Left exam window focus (switched tab/app or another screen)', true);
        });
      }
    }, 250);
  };

  private onWindowFocus = () => {
    if (this.blurTimer) {
      clearTimeout(this.blurTimer);
      this.blurTimer = null;
    }
    if (this.active) {
      this.ngZone.run(() => this.onFocusChangeCb?.(true));
    }
  };

  private onBeforeUnload = (e: BeforeUnloadEvent) => {
    if (this.active && this.mode === 'portal') {
      e.preventDefault();
      e.returnValue = '';
    }
  };

  private onFullscreenChange = () => {
    if (!this.active || this.mode !== 'portal') return;
    const nowFull = !!document.fullscreenElement;
    if (!nowFull && this.isFullscreenActive && !this.suppressFocusCheck) {
      this.reportViolation('fullscreen_exit', 'Exited fullscreen mode', true);
    }
    this.isFullscreenActive = nowFull;
    this.ngZone.run(() => this.onFullscreenChangeCb?.(nowFull));
  };

  private startPeriodicChecks(): void {
    let consecutiveNoFace = 0;
    let consecutiveFaceMismatch = 0;
    let consecutiveLookingAway = 0;
    let lastFaceAlertAt = 0;
    let lastLookingAwayAt = 0;
    let tickCount = 0;
    let verifyDue = true;
    let checkBusy = false;

    void this.faceId.ensureLoaded().catch(() => {});

    const applyMismatchStrike = (res: any) => {
      if (!res || res.matched !== false) return;
      this.ngZone.run(() => {
        if (typeof res.warnings === 'number') this.warningCount = res.warnings;
        this.onWarningCb?.('Face identity mismatch detected', this.warningCount, this.maxWarnings);
        if (res.should_terminate || this.warningCount >= this.maxWarnings) {
          this.stop();
          this.onTerminateCb?.(`Exceeded maximum proctoring warnings (${this.maxWarnings}).`);
        }
      });
    };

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
          consecutiveFaceMismatch = 0;
          consecutiveLookingAway = 0;
          if (consecutiveNoFace >= 2) {
            consecutiveNoFace = 0;
            this.reportViolation('no_face_detected', 'Candidate face not visible in camera', true);
          }
        } else if (info.faceCount > 1) {
          consecutiveNoFace = 0;
          consecutiveFaceMismatch = 0;
          consecutiveLookingAway = 0;
          this.reportViolation('multiple_faces_detected', `${info.faceCount} faces detected in camera`, true);
        } else {
          consecutiveNoFace = 0;
          // Looking-away / head-turn check via 68-point facial landmarks (requires 2 consecutive ticks)
          if (info.landmarks) {
            const awayDir = this.estimateLookingAway(info.landmarks);
            if (awayDir) {
              consecutiveLookingAway++;
              const canWarn = Date.now() - lastLookingAwayAt >= 20000;
              if (consecutiveLookingAway >= 2 && canWarn) {
                consecutiveLookingAway = 0;
                lastLookingAwayAt = Date.now();
                this.reportViolation(
                  'looking_away',
                  `Candidate looking away from screen (${awayDir})`,
                  true
                );
              }
            } else {
              consecutiveLookingAway = 0;
            }
          }
          if (verifyDue && info.descriptor) {
            verifyDue = false;
            if (consecutiveFaceMismatch === 0) {
              // First check: never attach snapshot_b64 on routine checks and never strike on 1 transient frame
              const res = await this.studentService.verifyFace({
                face_descriptor: info.descriptor,
                session_id: this.sessionId,
                context: 'continuous',
                confirm_strike: false,
              });
              if (res && res.matched === false) {
                consecutiveFaceMismatch = 1;
                // Quick confirmation frame after 1.2s before raising a formal warning strike
                await new Promise((r) => setTimeout(r, 1200));
                if (!this.active || !this.videoEl || !this.videoEl.videoWidth) return;
                const retryInfo = await this.faceId.inspectFrame(this.videoEl, true);
                if (retryInfo.faceCount === 1 && retryInfo.descriptor) {
                  const canStrike = Date.now() - lastFaceAlertAt >= 15000;
                  const snap = canStrike ? this.captureSnapshot() : undefined;
                  const res2 = await this.studentService.verifyFace({
                    face_descriptor: retryInfo.descriptor,
                    session_id: this.sessionId,
                    context: 'continuous',
                    snapshot_b64: snap,
                    confirm_strike: canStrike,
                  });
                  if (res2 && res2.matched === false) {
                    consecutiveFaceMismatch = 0;
                    if (canStrike) {
                      lastFaceAlertAt = Date.now();
                      applyMismatchStrike(res2);
                    }
                  } else {
                    consecutiveFaceMismatch = 0;
                  }
                } else {
                  verifyDue = true;
                }
              } else {
                consecutiveFaceMismatch = 0;
              }
            } else {
              // Already had 1 consecutive mismatch from previous cycle: confirm on this frame
              const canStrike = Date.now() - lastFaceAlertAt >= 15000;
              const snap = canStrike ? this.captureSnapshot() : undefined;
              const res = await this.studentService.verifyFace({
                face_descriptor: info.descriptor,
                session_id: this.sessionId,
                context: 'continuous',
                snapshot_b64: snap,
                confirm_strike: canStrike,
              });
              consecutiveFaceMismatch = 0;
              if (res && res.matched === false && canStrike) {
                lastFaceAlertAt = Date.now();
                applyMismatchStrike(res);
              }
            }
          }
        }
      } catch {
      } finally {
        checkBusy = false;
      }
    }, 5000);
  }

  /**
   * Estimates sustained head-turn / looking-away direction from face-api.js 68-point landmarks.
   * Returns a direction label ('left' | 'right' | 'down' | 'up') or null when facing the screen.
   */
  private estimateLookingAway(landmarks: any): string | null {
    try {
      const leftEye: Array<{ x: number; y: number }> = landmarks?.getLeftEye?.() || [];
      const rightEye: Array<{ x: number; y: number }> = landmarks?.getRightEye?.() || [];
      const nose: Array<{ x: number; y: number }> = landmarks?.getNose?.() || [];
      const jaw: Array<{ x: number; y: number }> = landmarks?.getJawOutline?.() || [];
      if (!leftEye.length || !rightEye.length || nose.length < 4 || jaw.length < 17) {
        return null;
      }

      const avg = (pts: Array<{ x: number; y: number }>) => ({
        x: pts.reduce((s, p) => s + p.x, 0) / pts.length,
        y: pts.reduce((s, p) => s + p.y, 0) / pts.length,
      });

      const lCenter = avg(leftEye);
      const rCenter = avg(rightEye);
      const eyeMidX = (lCenter.x + rCenter.x) / 2;
      const eyeMidY = (lCenter.y + rCenter.y) / 2;
      const eyeDist = Math.hypot(rCenter.x - lCenter.x, rCenter.y - lCenter.y);
      if (eyeDist < 12) return null;

      const noseTip = nose[3];
      const yawRatio = (noseTip.x - eyeMidX) / eyeDist;
      const leftJawDist = Math.abs(noseTip.x - jaw[0].x);
      const rightJawDist = Math.abs(jaw[16].x - noseTip.x);
      const jawSum = leftJawDist + rightJawDist;
      const jawRatio = jawSum > 0 ? (leftJawDist - rightJawDist) / jawSum : 0;
      const pitchRatio = (noseTip.y - eyeMidY) / eyeDist;

      if (yawRatio > 0.38 || jawRatio > 0.42) return 'right';
      if (yawRatio < -0.38 || jawRatio < -0.42) return 'left';
      if (pitchRatio > 1.05) return 'down';
      if (pitchRatio < 0.28) return 'up';
      return null;
    } catch {
      return null;
    }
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
    if (!this.active) return;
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
