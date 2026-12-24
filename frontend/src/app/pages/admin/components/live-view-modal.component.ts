import { Component, ElementRef, EventEmitter, HostListener, Input, NgZone, OnChanges, OnDestroy, Output, SimpleChanges, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Subscription } from 'rxjs';
import { AdminService } from '../../../services/admin.service';
import { AuthService } from '../../../services/auth.service';
import { formatProctorEventLabel } from '../../../services/proctor-engine.service';
import { WebRtcService } from '../../../services/webrtc.service';
import { environment } from '../../../../environments/environment';

@Component({
  selector: 'app-live-view-modal',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="modal-backdrop" *ngIf="open && exam" (click)="closeModal()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="live-view-modal-title" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <div>
            <h3 id="live-view-modal-title">Live Proctoring: {{ exam.student_name || exam.username }}</h3>
            <span class="sub-line">
              &#64;{{ exam.username }} &middot; Mode: {{ formatMode(exam.mode) }} &middot;
              Question {{ exam.question_index || 1 }} / {{ exam.total_questions || 10 }} &middot;
              Warnings: {{ exam.warnings || 0 }}
            </span>
          </div>
          <div class="head-actions">
            <button type="button" class="btn-sm" [class.active]="listenAudio" (click)="toggleListenAudio()">
              {{ listenAudio ? '🔊 Audio Unmuted' : '🔇 Listen Audio' }}
            </button>
            <button type="button" class="btn-sm" [class.talk-on]="isTalking" (click)="toggleAdminTalk()">
              {{ isTalking ? '🎙️ Talking Live (Click to Mute)' : '🎙️ Talk to Student' }}
            </button>
            <button type="button" class="btn-sm danger" [disabled]="terminating" (click)="terminateExam()">
              {{ terminating ? 'Terminating...' : 'Force Terminate' }}
            </button>
            <button type="button" class="btn-sm" (click)="closeModal()">✕ Close</button>
          </div>
        </div>

        <div class="talk-bar">
          <input
            type="text"
            [(ngModel)]="talkText"
            (keyup.enter)="sendTalkMessage()"
            placeholder="Send instant message to candidate screen &amp; meeting bot chat..."
          />
          <button type="button" class="btn-sm primary" [disabled]="sendingMsg || !talkText.trim()" (click)="sendTalkMessage()">
            {{ sendingMsg ? 'Sending...' : 'Send Notice' }}
          </button>
          <span class="talk-status" *ngIf="talkFeedback">{{ talkFeedback }}</span>
        </div>

        <div class="feed-grid">
          <div class="feed-card">
            <div class="feed-label">
              <span>Live Camera Feed</span>
              <span class="badge" [class.live]="(webrtcConnected && camVideoReady) || !!wsCamFrame">
                {{ (webrtcConnected && camVideoReady) ? 'WebRTC HD' : (wsCamFrame ? 'Live Frame' : 'Snapshot') }}
              </span>
            </div>
            <div class="feed-frame">
              <video
                #camVideo
                *ngIf="cameraStream"
                [hidden]="!(webrtcConnected && camVideoReady)"
                [srcObject]="cameraStream"
                autoplay
                playsinline
                muted
                (loadeddata)="onVideoReady('cam')"
                (playing)="onVideoReady('cam')"
                (resize)="onVideoReady('cam')"
              ></video>
              <audio
                #remoteAudio
                [srcObject]="remoteAudioStream"
                autoplay
                playsinline
                [muted]="!listenAudio"
                (playing)="syncAudioPlaybackState()"
                (pause)="syncAudioPlaybackState()"
                (ended)="syncAudioPlaybackState()"
                style="display: none;"
              ></audio>
              <img *ngIf="!(webrtcConnected && camVideoReady) && (wsCamFrame || exam.camera_snapshot)" [src]="wsCamFrame || exam.camera_snapshot" alt="Camera feed" />
              <span *ngIf="!(webrtcConnected && camVideoReady) && !wsCamFrame && !exam.camera_snapshot" class="muted">
                Waiting for camera / meeting bot frame...
              </span>
            </div>
          </div>

          <div class="feed-card" [class.expanded]="screenExpanded">
            <div class="feed-label">
              <span>Live Screen / Meeting Feed</span>
              <div class="feed-label-actions">
                <button type="button" class="btn-mini" (click)="screenExpanded = !screenExpanded">
                  {{ screenExpanded ? 'Collapse' : 'Expand' }}
                </button>
                <span class="badge" [class.live]="(webrtcConnected && screenVideoReady) || !!wsScreenFrame">
                  {{ (webrtcConnected && screenVideoReady) ? 'WebRTC Screen' : (wsScreenFrame ? 'Meeting Stream' : 'Waiting') }}
                </span>
              </div>
            </div>
            <div class="feed-frame">
              <video
                #screenVideo
                *ngIf="screenStream"
                [hidden]="!(webrtcConnected && screenVideoReady)"
                [srcObject]="screenStream"
                autoplay
                playsinline
                muted
                (loadeddata)="onVideoReady('screen')"
                (playing)="onVideoReady('screen')"
                (resize)="onVideoReady('screen')"
              ></video>
              <img *ngIf="!(webrtcConnected && screenVideoReady) && (wsScreenFrame || exam.screen_snapshot)" [src]="wsScreenFrame || exam.screen_snapshot" alt="Screen feed" />
              <span *ngIf="!(webrtcConnected && screenVideoReady) && !wsScreenFrame && !exam.screen_snapshot" class="muted">
                Waiting for screen share / bot meeting video...
              </span>
            </div>
          </div>
        </div>

        <div class="logs-card">
          <h5>Recent Proctoring Logs ({{ logs.length }})</h5>
          <div *ngIf="logs.length === 0" class="muted">No proctoring warnings recorded.</div>
          <div class="log-row" *ngFor="let l of logs">
            <strong>{{ formatEventLabel(l.event) }}</strong>
            <span>{{ l.detail }}</span>
            <small class="muted">{{ l.timestamp | date:'shortTime' }}</small>
          </div>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.78); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 250; }
    .modal-box { width: 100%; max-width: 1080px; max-height: 92vh; overflow-y: auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 16px; padding: 22px; }
    .modal-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; h3 { margin: 0 0 2px; } }
    .sub-line { font-size: 0.82rem; color: var(--text-secondary); }
    .head-actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .talk-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; input { flex: 1; min-width: 220px; padding: 8px 12px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .talk-status { font-size: 0.78rem; color: #10b981; font-weight: 600; }
    .feed-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; margin-bottom: 14px; }
    .feed-card { border: 1px solid var(--border-color); border-radius: 10px; background: var(--bg-primary); overflow: hidden; &.expanded { grid-column: 1 / -1; } }
    .feed-label { display: flex; justify-content: space-between; align-items: center; padding: 8px 12px; font-size: 0.82rem; font-weight: 700; border-bottom: 1px solid var(--border-color); }
    .feed-label-actions { display: flex; align-items: center; gap: 8px; }
    .btn-mini { padding: 2px 8px; border-radius: 6px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-secondary); font-size: 0.72rem; font-weight: 600; cursor: pointer; &:hover { color: var(--text-primary); border-color: var(--accent); } }
    .badge { font-size: 0.7rem; padding: 2px 8px; border-radius: 999px; background: var(--bg-secondary); color: var(--text-muted); &.live { background: rgba(16,185,129,0.16); color: #10b981; } }
    .feed-frame { aspect-ratio: 16 / 9; min-height: 240px; max-height: 360px; display: flex; align-items: center; justify-content: center; background: #020617; img, video { width: 100%; height: 100%; object-fit: contain; display: block; } }
    .feed-card.expanded .feed-frame { max-height: 62vh; }
    .logs-card { border: 1px solid var(--border-color); border-radius: 10px; background: var(--bg-primary); padding: 14px; h5 { margin: 0 0 10px; } }
    .log-row { display: flex; justify-content: space-between; gap: 10px; padding: 6px 0; border-bottom: 1px dashed var(--border-color); font-size: 0.84rem; }
    .muted { font-size: 0.82rem; color: var(--text-muted); }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; font-size: 0.8rem; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &.active { border-color: #10b981; color: #10b981; } &.talk-on { background: rgba(239,68,68,0.16); border-color: var(--danger); color: var(--danger); } &.danger { border-color: rgba(239,68,68,0.4); color: var(--danger); } &:disabled { opacity: 0.55; cursor: not-allowed; } }
  `],
})
export class LiveViewModalComponent implements OnChanges, OnDestroy {
  @Input() open = false;
  @Input() exam: any = null;
  @Output() closed = new EventEmitter<void>();
  @Output() terminated = new EventEmitter<void>();

  private adminService = inject(AdminService);
  private auth = inject(AuthService);
  private webrtc = inject(WebRtcService);
  private ngZone = inject(NgZone);

  logs: any[] = [];
  terminating = false;
  listenAudio = false;
  isTalking = false;
  sendingMsg = false;
  screenExpanded = false;
  talkText = '';
  talkFeedback = '';

  @ViewChild('remoteAudio') remoteAudioRef?: ElementRef<HTMLAudioElement>;
  @ViewChild('camVideo') camVideoRef?: ElementRef<HTMLVideoElement>;
  @ViewChild('screenVideo') screenVideoRef?: ElementRef<HTMLVideoElement>;

  cameraStream: MediaStream | null = null;
  screenStream: MediaStream | null = null;
  remoteAudioStream: MediaStream | null = null;
  webrtcConnected = false;
  camVideoReady = false;
  screenVideoReady = false;
  wsCamFrame = '';
  wsScreenFrame = '';

  private connectedKey = '';
  private listenBeforeTalk = true;
  private subs: Subscription[] = [];
  private wsCam: WebSocket | null = null;
  private wsScreen: WebSocket | null = null;
  private logTimer: any = null;
  private healthTimer: any = null;

  ngOnChanges(_changes: SimpleChanges): void {
    if (!this.open || !this.exam?.username) {
      this.screenExpanded = false;
      this.teardownStreams();
      return;
    }
    const tid = (this.exam.tenant_id || this.auth.getTenantId() || 'default').trim().toLowerCase();
    const uname = String(this.exam.username).trim();
    const sid = String(this.exam.session_id || '').trim();
    const key = `${tid}::${uname}::${sid}`;

    if (key !== this.connectedKey) {
      this.connectCandidateStreams(tid, uname, key);
    }
    void this.refreshLogs();
  }

  ngOnDestroy(): void {
    this.teardownStreams();
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open && this.exam) {
      this.closeModal();
    }
  }

  closeModal(): void {
    this.screenExpanded = false;
    this.teardownStreams();
    this.closed.emit();
  }

  readonly formatEventLabel = formatProctorEventLabel;

  formatMode(mode?: string): string {
    const map: Record<string, string> = {
      web_portal: 'Web Portal',
      zoom: 'Zoom Meeting',
      google_meet: 'Google Meet',
      teams: 'Microsoft Teams',
    };
    return map[mode || 'web_portal'] || 'Web Portal';
  }

  toggleListenAudio(): void {
    this.listenAudio = !this.listenAudio;
    this.webrtc.setListenAudioEnabled(this.listenAudio);
    this.webrtc.unlockAudioPlayback();
    this.syncRemoteAudioElement();
    this.syncAudioPlaybackState();
  }

  syncAudioPlaybackState(): void {
    const el = this.remoteAudioRef?.nativeElement;
    const playing = Boolean(
      el &&
      this.listenAudio &&
      this.webrtcConnected &&
      el.srcObject &&
      !el.paused &&
      !el.muted &&
      el.readyState >= 2
    );
    this.webrtc.setRemoteAudioElementPlaying(playing);
  }

  private syncRemoteAudioElement(): void {
    setTimeout(() => {
      const el = this.remoteAudioRef?.nativeElement;
      if (!el) {
        this.webrtc.setRemoteAudioElementPlaying(false);
        return;
      }
      if (this.remoteAudioStream && el.srcObject !== this.remoteAudioStream) {
        el.srcObject = this.remoteAudioStream;
      }
      el.volume = 1.0;
      el.muted = !this.listenAudio;
      if (this.listenAudio && el.srcObject) {
        const p = el.play();
        if (p && typeof p.then === 'function') {
          void p.then(() => this.syncAudioPlaybackState()).catch(() => {
            el.muted = true;
            this.webrtc.setRemoteAudioElementPlaying(false);
            const resume = () => {
              this.webrtc.unlockAudioPlayback();
              if (this.listenAudio && el.srcObject) {
                el.muted = false;
                el.volume = 1.0;
                void el.play().then(() => this.syncAudioPlaybackState()).catch(() => {});
              }
            };
            document.addEventListener('pointerdown', resume, { once: true });
            document.addEventListener('keydown', resume, { once: true });
          });
        } else {
          this.syncAudioPlaybackState();
        }
      } else {
        this.syncAudioPlaybackState();
      }
    }, 0);
  }

  async toggleAdminTalk(): Promise<void> {
    this.talkFeedback = '';
    this.webrtc.unlockAudioPlayback();
    const next = !this.isTalking;
    if (next) {
      this.listenBeforeTalk = this.listenAudio;
      if (this.listenAudio) {
        this.listenAudio = false;
        this.webrtc.setListenAudioEnabled(false);
        const el = this.remoteAudioRef?.nativeElement;
        if (el) el.muted = true;
      }
    }
    const ok = await this.webrtc.setAdminMicEnabled(next);
    if (next && !ok) {
      this.talkFeedback = 'Microphone access denied by browser.';
      if (this.listenBeforeTalk) {
        this.listenAudio = true;
        this.webrtc.setListenAudioEnabled(true);
        this.syncRemoteAudioElement();
      }
    } else if (next) {
      this.talkFeedback = 'Microphone live - speaking to candidate (student audio muted to prevent echo).';
    } else {
      if (this.listenBeforeTalk) {
        this.listenAudio = true;
        this.webrtc.setListenAudioEnabled(true);
        this.syncRemoteAudioElement();
        this.talkFeedback = 'Microphone muted - student audio restored.';
      } else {
        this.talkFeedback = 'Microphone muted.';
      }
    }
  }

  async sendTalkMessage(): Promise<void> {
    const msg = this.talkText.trim();
    if (!msg || !this.exam?.username || this.sendingMsg) return;
    this.sendingMsg = true;
    this.talkFeedback = '';
    try {
      const res = await this.adminService.sendLiveProctorMessage(this.exam.username, msg);
      this.talkText = '';
      this.talkFeedback = res?.bot_sent ? 'Sent to candidate screen & meeting chat' : 'Sent to candidate screen';
    } catch {
      this.talkFeedback = 'Failed to send notice.';
    } finally {
      this.sendingMsg = false;
    }
  }

  async terminateExam(): Promise<void> {
    if (!this.exam?.username) return;
    this.terminating = true;
    try {
      await this.adminService.terminateLiveExam(this.exam.username);
      this.teardownStreams();
      this.terminated.emit();
      this.closed.emit();
    } finally {
      this.terminating = false;
    }
  }

  onVideoReady(kind: 'cam' | 'screen'): void {
    const el = kind === 'cam' ? this.camVideoRef?.nativeElement : this.screenVideoRef?.nativeElement;
    const ready = Boolean(el && el.readyState >= 2 && el.videoWidth > 0);
    if (kind === 'cam') {
      this.camVideoReady = ready;
    } else {
      this.screenVideoReady = ready;
    }
  }

  private checkVideoHealth(): void {
    if (!this.webrtcConnected) {
      this.camVideoReady = false;
      this.screenVideoReady = false;
      this.webrtc.setRemoteAudioElementPlaying(false);
      return;
    }
    this.syncAudioPlaybackState();
    if (this.cameraStream) {
      const camEl = this.camVideoRef?.nativeElement;
      const camLive = this.cameraStream.getVideoTracks().some((t) => t.readyState === 'live');
      if (camLive && camEl && camEl.paused && camEl.srcObject) {
        void camEl.play().catch(() => {});
      }
      this.camVideoReady = Boolean(camLive && camEl && camEl.readyState >= 2 && camEl.videoWidth > 0);
    } else {
      this.camVideoReady = false;
    }
    if (this.screenStream) {
      const scrEl = this.screenVideoRef?.nativeElement;
      const scrLive = this.screenStream.getVideoTracks().some((t) => t.readyState === 'live');
      if (scrLive && scrEl && scrEl.paused && scrEl.srcObject) {
        void scrEl.play().catch(() => {});
      }
      this.screenVideoReady = Boolean(scrLive && scrEl && scrEl.readyState >= 2 && scrEl.videoWidth > 0);
    } else {
      this.screenVideoReady = false;
    }
  }

  private connectCandidateStreams(tenantId: string, username: string, key: string): void {
    this.teardownStreams();
    this.connectedKey = key;
    this.listenAudio = true;
    this.listenBeforeTalk = true;

    this.subs.push(
      this.webrtc.isWebRtcStreaming$.subscribe((ok) => {
        this.webrtcConnected = ok;
        if (!ok) {
          this.camVideoReady = false;
          this.screenVideoReady = false;
        } else {
          setTimeout(() => this.checkVideoHealth(), 150);
        }
      }),
      this.webrtc.cameraStream$.subscribe((s) => {
        this.cameraStream = s;
        this.camVideoReady = false;
        setTimeout(() => this.checkVideoHealth(), 100);
      }),
      this.webrtc.screenStream$.subscribe((s) => {
        this.screenStream = s;
        this.screenVideoReady = false;
        setTimeout(() => this.checkVideoHealth(), 100);
      }),
      this.webrtc.remoteAudioStream$.subscribe((s) => {
        this.remoteAudioStream = s;
        this.syncRemoteAudioElement();
      }),
      this.webrtc.isAdminTalking$.subscribe((v) => (this.isTalking = v))
    );
    this.webrtc.startAdmin(tenantId, username);

    const encTid = encodeURIComponent(tenantId);
    const encUname = encodeURIComponent(username);
    const token = this.auth.getToken();
    const qs = token ? `?token=${encodeURIComponent(token)}` : '';
    this.wsCam = this.openViewerSocket(`${environment.wsUrl}/ws/view-camera/${encTid}/${encUname}${qs}`, (img) => {
      this.ngZone.run(() => {
        this.wsCamFrame = img;
      });
    });
    this.wsScreen = this.openViewerSocket(`${environment.wsUrl}/ws/view-screen/${encTid}/${encUname}${qs}`, (img) => {
      this.ngZone.run(() => {
        this.wsScreenFrame = img;
      });
    });

    this.logTimer = setInterval(() => void this.refreshLogs(), 4000);
    this.healthTimer = setInterval(() => {
      this.ngZone.run(() => this.checkVideoHealth());
    }, 1000);
  }

  private openViewerSocket(url: string, onImage: (src: string) => void): WebSocket | null {
    try {
      const ws = new WebSocket(url);
      ws.onmessage = (ev) => {
        const raw = typeof ev.data === 'string' ? ev.data : '';
        if (!raw) return;
        if (raw.startsWith('data:image/')) {
          onImage(raw);
          return;
        }
        try {
          const obj = JSON.parse(raw);
          const candidate = obj.image || obj.frame || '';
          if (candidate) {
            onImage(candidate.startsWith('data:') ? candidate : `data:image/jpeg;base64,${candidate}`);
          }
        } catch {
          if (raw.length > 64) onImage(`data:image/jpeg;base64,${raw}`);
        }
      };
      return ws;
    } catch {
      return null;
    }
  }

  private async refreshLogs(): Promise<void> {
    if (!this.open || !this.exam?.username) return;
    try {
      const res = await this.adminService.getLiveProctorLogs(this.exam.username, this.exam.session_id);
      this.logs = res.logs || [];
    } catch {
      this.logs = [];
    }
  }

  private teardownStreams(): void {
    this.connectedKey = '';
    this.logs = [];
    this.wsCamFrame = '';
    this.wsScreenFrame = '';
    this.cameraStream = null;
    this.screenStream = null;
    this.remoteAudioStream = null;
    this.talkFeedback = '';
    this.listenAudio = false;
    this.isTalking = false;
    this.subs.forEach((s) => s.unsubscribe());
    this.subs = [];
    if (this.logTimer) {
      clearInterval(this.logTimer);
      this.logTimer = null;
    }
    if (this.healthTimer) {
      clearInterval(this.healthTimer);
      this.healthTimer = null;
    }
    this.webrtcConnected = false;
    this.camVideoReady = false;
    this.screenVideoReady = false;
    for (const sock of [this.wsCam, this.wsScreen]) {
      if (sock) {
        try { sock.close(); } catch {}
      }
    }
    this.wsCam = null;
    this.wsScreen = null;
    this.webrtc.disconnect();
    this.cameraStream = null;
    this.screenStream = null;
    this.remoteAudioStream = null;
    this.wsCamFrame = '';
    this.wsScreenFrame = '';
    this.isTalking = false;
    this.listenAudio = false;
  }
}
