import { Injectable, NgZone, inject } from '@angular/core';
import { BehaviorSubject } from 'rxjs';
import { environment } from '../../environments/environment';
import { AuthService } from './auth.service';

const INTERCOM_SAMPLE_RATE = 16000;

function downsampleFloatTo16kPCM(input: Float32Array, sourceRate: number): ArrayBuffer {
  const sr = sourceRate && sourceRate > 0 ? sourceRate : INTERCOM_SAMPLE_RATE;
  if (Math.abs(sr - INTERCOM_SAMPLE_RATE) < 50) {
    const buffer = new ArrayBuffer(input.length * 2);
    const view = new DataView(buffer);
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]));
      view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
    return buffer;
  }
  const ratio = sr / INTERCOM_SAMPLE_RATE;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const buffer = new ArrayBuffer(outLen * 2);
  const view = new DataView(buffer);
  for (let i = 0; i < outLen; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    let cnt = 0;
    for (let j = start; j < end; j++) {
      sum += input[j];
      cnt++;
    }
    const sample = cnt > 0 ? sum / cnt : input[Math.min(input.length - 1, start)];
    const clamped = Math.max(-1, Math.min(1, sample));
    view.setInt16(i * 2, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
  }
  return buffer;
}

@Injectable({ providedIn: 'root' })
export class WebRtcService {
  private auth = inject(AuthService);
  private ngZone = inject(NgZone);
  private pc: RTCPeerConnection | null = null;
  private ws: WebSocket | null = null;
  private intercomWs: WebSocket | null = null;
  private currentRole: 'student' | 'admin' | null = null;

  public connectionState$ = new BehaviorSubject<string>('disconnected');
  public peerOnline$ = new BehaviorSubject<boolean>(false);
  public isWebRtcStreaming$ = new BehaviorSubject<boolean>(false);
  public cameraStream$ = new BehaviorSubject<MediaStream | null>(null);
  public screenStream$ = new BehaviorSubject<MediaStream | null>(null);
  public remoteAudioStream$ = new BehaviorSubject<MediaStream | null>(null);
  public isAdminTalking$ = new BehaviorSubject<boolean>(false);
  public proctorMessage$ = new BehaviorSubject<string>('');

  private savedCameraStream: MediaStream | null = null;
  private savedScreenStream: MediaStream | null = null;
  private expectedCameraStreamId: string | null = null;
  private expectedScreenStreamId: string | null = null;

  private adminMicStream: MediaStream | null = null;
  private studentAudioEl: HTMLAudioElement | null = null;
  private studentRemoteAudioTrack: MediaStreamTrack | null = null;
  private localSenders = new Map<string, RTCRtpSender>();
  private pendingIceCandidates: RTCIceCandidateInit[] = [];
  private manualDisconnect = false;
  private lastStartMeta: { role: 'student' | 'admin'; tenantId: string; username: string } | null = null;
  private reconnectAttempts = 0;
  private reconnectTimer: any = null;
  private negotiating = false;
  private pendingRenegotiate = false;
  private pendingTalkSync = false;
  private listenAudioEnabled = true;
  private remotePeerSource: 'bot' | 'student' = 'student';
  private remoteAudioElementPlaying = false;

  private intercomPlayCtx: AudioContext | null = null;
  private intercomPlayGain: GainNode | null = null;
  private intercomNextPlayTime = 0;
  private intercomSendCtx: AudioContext | null = null;
  private intercomSendSource: MediaStreamAudioSourceNode | null = null;
  private intercomSendProc: ScriptProcessorNode | null = null;
  private intercomSendGain: GainNode | null = null;
  private intercomSendStream: MediaStream | null = null;
  private intercomPingTimer: any = null;
  private intercomReconnectAttempts = 0;
  private intercomReconnectTimer: any = null;

  private readonly rtcConfig: RTCConfiguration = {
    iceServers: [
      { urls: 'stun:stun.l.google.com:19302' },
      { urls: 'stun:stun1.l.google.com:19302' },
    ],
    iceCandidatePoolSize: 4,
  };

  startStudent(tenantId: string, username: string, cameraStream?: MediaStream, screenStream?: MediaStream): void {
    this.disconnect();
    this.manualDisconnect = false;
    this.reconnectAttempts = 0;
    this.lastStartMeta = { role: 'student', tenantId, username };
    this.currentRole = 'student';
    if (cameraStream) this.savedCameraStream = cameraStream;
    if (screenStream) this.savedScreenStream = screenStream;

    this.setupSignalingSocket('student', tenantId, username);
    this.createPeerConnection();

    if (this.savedCameraStream) this.attachStream(this.savedCameraStream, 'camera');
    if (this.savedScreenStream) this.attachStream(this.savedScreenStream, 'screen');
  }

  startAdmin(tenantId: string, username: string): void {
    this.disconnect();
    this.manualDisconnect = false;
    this.reconnectAttempts = 0;
    this.intercomReconnectAttempts = 0;
    this.remotePeerSource = 'student';
    this.remoteAudioElementPlaying = false;
    this.listenAudioEnabled = true;
    this.lastStartMeta = { role: 'admin', tenantId, username };
    this.currentRole = 'admin';
    this.unlockAudioPlayback();
    this.setupSignalingSocket('admin', tenantId, username);
    this.setupIntercomSocket('admin', tenantId, username);
    this.createPeerConnection();
  }

  setRemoteAudioElementPlaying(playing: boolean): void {
    this.remoteAudioElementPlaying = playing;
  }

  setListenAudioEnabled(enabled: boolean): void {
    this.listenAudioEnabled = enabled;
    this.updateIntercomPlaybackGain();
    if (enabled) {
      this.unlockAudioPlayback();
    }
  }

  unlockAudioPlayback(): void {
    const ctx = this.ensureIntercomPlaybackCtx();
    if (ctx && ctx.state === 'suspended') {
      void ctx.resume().catch(() => {});
    }
    this.updateIntercomPlaybackGain();
    if (this.currentRole === 'student' && this.studentAudioEl && this.isAdminTalking$.value) {
      this.studentAudioEl.muted = false;
      this.studentAudioEl.volume = 1.0;
      void this.studentAudioEl.play().catch(() => {});
    }
  }

  async initAdminIntercom(): Promise<boolean> {
    try {
      if (!this.adminMicStream) {
        this.adminMicStream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        });
        this.adminMicStream.getAudioTracks().forEach((t) => (t.enabled = false));
      }
      return true;
    } catch {
      return false;
    }
  }

  async setAdminMicEnabled(enabled: boolean): Promise<boolean> {
    if (enabled && !this.adminMicStream) {
      const ok = await this.initAdminIntercom();
      if (!ok) {
        this.isAdminTalking$.next(false);
        this.updateIntercomPlaybackGain();
        return false;
      }
    }
    if (this.adminMicStream) {
      this.adminMicStream.getAudioTracks().forEach((t) => (t.enabled = enabled));
    }
    this.isAdminTalking$.next(enabled);
    this.updateIntercomPlaybackGain();

    if (enabled && this.adminMicStream && this.lastStartMeta?.role === 'admin') {
      this.setupIntercomSocket('admin', this.lastStartMeta.tenantId, this.lastStartMeta.username);
      this.ensureIntercomMicSender('admin', this.adminMicStream);
    }

    if (this.ws?.readyState === WebSocket.OPEN) {
      this.pendingTalkSync = false;
      this.ws.send(JSON.stringify({ type: 'talk-state', talking: enabled }));
      if (enabled && this.adminMicStream && this.remotePeerSource !== 'bot' && !this.localSenders.has('admin_mic')) {
        this.ws.send(JSON.stringify({ type: 'request-offer' }));
      }
    } else if (enabled) {
      this.pendingTalkSync = true;
    }
    if (this.intercomWs?.readyState === WebSocket.OPEN && this.lastStartMeta?.role === 'admin') {
      try {
        this.intercomWs.send(JSON.stringify({ type: 'talk-state', talking: enabled }));
      } catch {}
    }
    return enabled;
  }

  attachStream(stream: MediaStream, type: 'camera' | 'screen'): void {
    if (type === 'camera') this.savedCameraStream = stream;
    if (type === 'screen') this.savedScreenStream = stream;
    if (!this.pc) return;

    stream.getTracks().forEach((track) => {
      const key = `${type}_${track.kind}`;
      const existing = this.localSenders.get(key);
      if (existing) {
        existing
          .replaceTrack(track)
          .then(() => {
            if (track.kind === 'video') void this.applyVideoEncodingCaps(existing, type);
          })
          .catch(() => {});
      } else {
        try {
          const sender = this.pc!.addTrack(track, stream);
          this.localSenders.set(key, sender);
          if (track.kind === 'video') void this.applyVideoEncodingCaps(sender, type);
        } catch {}
      }
    });

    if (type === 'camera' && this.currentRole === 'student' && this.peerOnline$.value) {
      this.startStudentIntercom();
    }
    if (this.currentRole === 'student' && this.peerOnline$.value && this.ws?.readyState === WebSocket.OPEN) {
      void this.renegotiateAsStudent();
    }
  }

  private async applyVideoEncodingCaps(sender: RTCRtpSender, kind: 'camera' | 'screen'): Promise<void> {
    if (!sender || typeof sender.getParameters !== 'function' || typeof sender.setParameters !== 'function') {
      return;
    }
    const maxBitrate = kind === 'screen' ? 450_000 : 250_000;
    const maxFramerate = kind === 'screen' ? 10 : 15;
    try {
      const params = sender.getParameters();
      if (!params.encodings || params.encodings.length === 0) {
        params.encodings = [{}];
      }
      params.encodings[0].maxBitrate = maxBitrate;
      params.encodings[0].maxFramerate = maxFramerate;
      if (kind === 'screen') {
        params.encodings[0].scaleResolutionDownBy = 1.5;
      }
      await sender.setParameters(params);
    } catch {
      try {
        const params = sender.getParameters();
        if (!params.encodings || params.encodings.length === 0) {
          params.encodings = [{}];
        }
        params.encodings[0].maxBitrate = maxBitrate;
        params.encodings[0].maxFramerate = maxFramerate;
        await sender.setParameters(params);
      } catch {}
    }
  }

  disconnect(): void {
    this.manualDisconnect = true;
    this.lastStartMeta = null;
    this.reconnectAttempts = 0;
    this.intercomReconnectAttempts = 0;
    this.remotePeerSource = 'student';
    this.remoteAudioElementPlaying = false;
    this.pendingTalkSync = false;
    this.listenAudioEnabled = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.teardownIntercom(true);
    this.localSenders.clear();
    this.pendingIceCandidates = [];
    this.savedCameraStream = null;
    this.savedScreenStream = null;
    this.expectedCameraStreamId = null;
    this.expectedScreenStreamId = null;
    this.studentRemoteAudioTrack = null;

    if (this.adminMicStream) {
      this.adminMicStream.getTracks().forEach((t) => t.stop());
      this.adminMicStream = null;
    }
    if (this.studentAudioEl) {
      this.studentAudioEl.pause();
      this.studentAudioEl.srcObject = null;
      this.studentAudioEl.remove();
      this.studentAudioEl = null;
    }
    if (this.ws) {
      this.ws.onopen = null;
      this.ws.onmessage = null;
      this.ws.onerror = null;
      this.ws.onclose = null;
      try { this.ws.close(); } catch {}
      this.ws = null;
    }
    if (this.pc) {
      try { this.pc.close(); } catch {}
      this.pc = null;
    }

    this.currentRole = null;
    this.connectionState$.next('disconnected');
    this.peerOnline$.next(false);
    this.isWebRtcStreaming$.next(false);
    this.cameraStream$.next(null);
    this.screenStream$.next(null);
    this.remoteAudioStream$.next(null);
    this.isAdminTalking$.next(false);
    this.proctorMessage$.next('');
  }

  private createPeerConnection(): void {
    if (this.pc) {
      this.pc.onconnectionstatechange = null;
      this.pc.oniceconnectionstatechange = null;
      this.pc.onicecandidate = null;
      this.pc.ontrack = null;
      try { this.pc.close(); } catch {}
    }
    this.localSenders.clear();
    this.pendingIceCandidates = [];
    this.negotiating = false;
    this.pendingRenegotiate = false;
    this.studentRemoteAudioTrack = null;
    this.pc = new RTCPeerConnection(this.rtcConfig);
    this.connectionState$.next('new');

    const updateConnState = () => {
      const state = this.pc?.connectionState || 'disconnected';
      const ice = this.pc?.iceConnectionState || 'new';
      const effectiveState =
        state === 'failed' || ice === 'failed'
          ? 'failed'
          : state === 'connected' || ice === 'connected' || ice === 'completed'
            ? 'connected'
            : state;
      this.ngZone.run(() => {
        this.connectionState$.next(effectiveState);
        this.isWebRtcStreaming$.next(effectiveState === 'connected');
        if (this.currentRole === 'admin' && (effectiveState === 'failed' || effectiveState === 'closed')) {
          this.remoteAudioElementPlaying = false;
          this.cameraStream$.next(null);
          this.screenStream$.next(null);
          this.remoteAudioStream$.next(null);
        }
      });
    };

    this.pc.onconnectionstatechange = updateConnState;
    this.pc.oniceconnectionstatechange = updateConnState;

    this.pc.onicecandidate = (event) => {
      if (event.candidate && this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ type: 'ice-candidate', candidate: event.candidate }));
      }
    };

    this.pc.ontrack = (event) => {
      this.ngZone.run(() => {
        if (this.currentRole === 'student') {
          if (event.track.kind === 'audio') {
            this.studentRemoteAudioTrack = event.track;
            this.playIncomingAdminAudio(event.streams[0] || new MediaStream([event.track]));
          }
          return;
        }

        if (event.track.kind === 'audio') {
          const incomingStreamId = event.streams[0]?.id;
          if (this.expectedScreenStreamId && incomingStreamId === this.expectedScreenStreamId) {
            return;
          }
          this.remoteAudioStream$.next(new MediaStream([event.track]));
          return;
        }

        const incoming = event.streams[0] || new MediaStream([event.track]);
        if (this.expectedScreenStreamId && incoming.id === this.expectedScreenStreamId) {
          this.screenStream$.next(incoming);
        } else if (this.expectedCameraStreamId && incoming.id === this.expectedCameraStreamId) {
          this.cameraStream$.next(incoming);
        } else {
          const label = (event.track.label || '').toLowerCase();
          if (label.includes('screen') || label.includes('window') || label.includes('display')) {
            this.screenStream$.next(incoming);
          } else if (!this.cameraStream$.value || this.cameraStream$.value.getVideoTracks().length === 0) {
            this.cameraStream$.next(incoming);
          } else {
            this.screenStream$.next(incoming);
          }
        }
      });
    };
  }

  private playIncomingAdminAudio(stream: MediaStream): void {
    try {
      if (!this.studentAudioEl) {
        this.studentAudioEl = document.createElement('audio');
        this.studentAudioEl.autoplay = true;
        (this.studentAudioEl as any).playsInline = true;
        this.studentAudioEl.volume = 1.0;
        this.studentAudioEl.muted = !this.isAdminTalking$.value;
        this.studentAudioEl.style.display = 'none';
        document.body.appendChild(this.studentAudioEl);
      }
      this.studentAudioEl.srcObject = stream;
      this.studentAudioEl.volume = 1.0;
      this.studentAudioEl.muted = !this.isAdminTalking$.value;
      const p = this.studentAudioEl.play();
      if (p) {
        p.catch(() => {
          const resume = () => {
            this.unlockAudioPlayback();
          };
          document.addEventListener('click', resume, { once: true });
          document.addEventListener('keydown', resume, { once: true });
        });
      }
    } catch {}
  }

  private setupSignalingSocket(role: 'student' | 'admin', tenantId: string, username: string): void {
    const tid = encodeURIComponent((tenantId || 'default').trim().toLowerCase());
    const uname = encodeURIComponent(username.trim());
    const token = this.auth.getToken();
    const qs = token ? `?token=${encodeURIComponent(token)}` : '';
    const url = `${environment.wsUrl}/ws/webrtc/${role}/${tid}/${uname}${qs}`;
    this.ws = new WebSocket(url);

    this.ws.onopen = () => {
      this.reconnectAttempts = 0;
      if (this.currentRole === 'admin' && this.pendingTalkSync) {
        this.pendingTalkSync = false;
        const talking = this.isAdminTalking$.value;
        this.ws?.send(JSON.stringify({ type: 'talk-state', talking }));
        if (talking && this.adminMicStream && !this.localSenders.has('admin_mic')) {
          this.ws?.send(JSON.stringify({ type: 'request-offer' }));
        }
      }
    };

    this.ws.onmessage = async (event) => {
      try {
        const msg = JSON.parse(event.data);
        await this.handleSignalingMessage(msg);
      } catch {}
    };

    this.ws.onerror = () => {
      this.connectionState$.next('error');
    };

    this.ws.onclose = () => {
      this.ngZone.run(() => {
        this.peerOnline$.next(false);
        this.isWebRtcStreaming$.next(false);
      });
      if (!this.manualDisconnect && this.lastStartMeta && this.reconnectAttempts < 12) {
        const meta = this.lastStartMeta;
        this.reconnectAttempts++;
        const delayMs = Math.min(8000, this.reconnectAttempts * 1500);
        this.reconnectTimer = setTimeout(() => {
          if (!this.manualDisconnect && this.lastStartMeta === meta) {
            this.setupSignalingSocket(meta.role, meta.tenantId, meta.username);
          }
        }, delayMs);
      }
    };
  }

  private async handleSignalingMessage(msg: any): Promise<void> {
    switch (msg?.type) {
      case 'proctor-message':
        if (this.currentRole === 'student' && msg.message) {
          this.proctorMessage$.next(String(msg.message));
        }
        break;

      case 'talk-state':
        if (this.currentRole === 'student') {
          const talking = Boolean(msg.talking);
          this.isAdminTalking$.next(talking);
          this.updateIntercomPlaybackGain();
          if (this.studentAudioEl) {
            this.studentAudioEl.volume = 1.0;
            this.studentAudioEl.muted = !talking;
            if (talking) {
              void this.studentAudioEl.play().catch(() => {
                const resume = () => this.unlockAudioPlayback();
                document.addEventListener('click', resume, { once: true });
                document.addEventListener('keydown', resume, { once: true });
              });
            }
          }
          if (talking) {
            const ctx = this.ensureIntercomPlaybackCtx();
            if (ctx && ctx.state === 'suspended') {
              void ctx.resume().catch(() => {});
            }
          }
        }
        break;

      case 'admin-joined':
        this.peerOnline$.next(true);
        if (this.currentRole === 'student') {
          this.startStudentIntercom();
          await this.renegotiateAsStudent();
        }
        break;

      case 'admin-left':
        this.peerOnline$.next(false);
        this.isWebRtcStreaming$.next(false);
        if (this.currentRole === 'student') {
          this.teardownIntercom(false);
        }
        break;

      case 'peer-status':
        this.remotePeerSource = msg.source === 'bot' ? 'bot' : 'student';
        this.peerOnline$.next(msg.status === 'online');
        if (msg.status === 'online' && this.currentRole === 'student') {
          this.startStudentIntercom();
          await this.renegotiateAsStudent();
        } else if (msg.status !== 'online' && this.currentRole === 'student') {
          this.teardownIntercom(false);
        }
        break;

      case 'request-offer':
        if (this.currentRole === 'student') await this.renegotiateAsStudent();
        break;

      case 'offer':
        if (this.currentRole === 'admin') {
          this.expectedCameraStreamId = msg.cameraStreamId || null;
          this.expectedScreenStreamId = msg.screenStreamId || null;
          if (
            !this.pc ||
            this.pc.signalingState === 'closed' ||
            this.pc.connectionState === 'closed' ||
            this.pc.connectionState === 'failed' ||
            this.pc.iceConnectionState === 'failed'
          ) {
            this.createPeerConnection();
          }
          await this.pc!.setRemoteDescription(new RTCSessionDescription(msg.sdp));
          if (this.adminMicStream && this.remotePeerSource !== 'bot') {
            const track = this.adminMicStream.getAudioTracks()[0];
            if (track) {
              track.enabled = this.isAdminTalking$.value;
              const audioTr = this.pc!.getTransceivers().find(
                (t) => t.receiver.track?.kind === 'audio' || t.sender.track?.kind === 'audio'
              );
              if (audioTr) {
                audioTr.direction = 'sendrecv';
                await audioTr.sender.replaceTrack(track);
                this.localSenders.set('admin_mic', audioTr.sender);
              } else {
                const sender = this.pc!.addTrack(track, this.adminMicStream);
                this.localSenders.set('admin_mic', sender);
              }
            }
          }
          await this.flushPendingIceCandidates();
          const answer = await this.pc!.createAnswer();
          await this.pc!.setLocalDescription(answer);
          this.ws?.send(JSON.stringify({ type: 'answer', sdp: answer }));
          if (this.isAdminTalking$.value && this.ws?.readyState === WebSocket.OPEN) {
            this.ws.send(JSON.stringify({ type: 'talk-state', talking: true }));
          }
        }
        break;

      case 'answer':
        if (this.currentRole === 'student' && this.pc) {
          await this.pc.setRemoteDescription(new RTCSessionDescription(msg.sdp));
          await this.flushPendingIceCandidates();
        }
        break;

      case 'ice-candidate':
        if (msg.candidate && this.pc) {
          if (this.pc.remoteDescription?.type) {
            try { await this.pc.addIceCandidate(new RTCIceCandidate(msg.candidate)); } catch {}
          } else {
            this.pendingIceCandidates.push(msg.candidate);
          }
        }
        break;
    }
  }

  private async renegotiateAsStudent(): Promise<void> {
    if (this.currentRole !== 'student') return;
    if (this.negotiating) {
      this.pendingRenegotiate = true;
      return;
    }
    this.negotiating = true;
    try {
      if (
        !this.pc ||
        this.pc.signalingState === 'closed' ||
        this.pc.connectionState === 'closed' ||
        this.pc.connectionState === 'failed' ||
        this.pc.iceConnectionState === 'failed'
      ) {
        this.createPeerConnection();
      }
      const ensureStreamTracks = (stream: MediaStream | null, kindTag: 'camera' | 'screen') => {
        if (!stream || !this.pc) return;
        for (const t of stream.getTracks()) {
          if (t.readyState === 'ended') continue;
          const key = `${kindTag}_${t.kind}`;
          const existing = this.localSenders.get(key);
          if (existing) {
            existing
              .replaceTrack(t)
              .then(() => {
                if (t.kind === 'video') void this.applyVideoEncodingCaps(existing, kindTag);
              })
              .catch(() => {});
          } else {
            try {
              const s = this.pc.addTrack(t, stream);
              this.localSenders.set(key, s);
              if (t.kind === 'video') void this.applyVideoEncodingCaps(s, kindTag);
            } catch {}
          }
        }
      };
      ensureStreamTracks(this.savedCameraStream, 'camera');
      ensureStreamTracks(this.savedScreenStream, 'screen');

      const offer = await this.pc!.createOffer({ offerToReceiveAudio: true, offerToReceiveVideo: false });
      await this.pc!.setLocalDescription(offer);
      if (this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(
          JSON.stringify({
            type: 'offer',
            sdp: offer,
            cameraStreamId: this.savedCameraStream?.id,
            screenStreamId: this.savedScreenStream?.id,
          })
        );
      }
    } catch {
    } finally {
      this.negotiating = false;
      if (this.pendingRenegotiate) {
        this.pendingRenegotiate = false;
        void this.renegotiateAsStudent();
      }
    }
  }

  private async flushPendingIceCandidates(): Promise<void> {
    if (!this.pc) return;
    while (this.pendingIceCandidates.length > 0) {
      const cand = this.pendingIceCandidates.shift();
      if (cand) {
        try { await this.pc.addIceCandidate(new RTCIceCandidate(cand)); } catch {}
      }
    }
  }

  private startStudentIntercom(): void {
    if (this.currentRole !== 'student' || !this.lastStartMeta) return;
    this.setupIntercomSocket('student', this.lastStartMeta.tenantId, this.lastStartMeta.username);
    if (this.savedCameraStream) {
      this.ensureIntercomMicSender('student', this.savedCameraStream);
    }
  }

  private setupIntercomSocket(role: 'student' | 'admin', tenantId: string, username: string): void {
    if (
      this.intercomWs &&
      (this.intercomWs.readyState === WebSocket.OPEN || this.intercomWs.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }
    const tid = encodeURIComponent((tenantId || 'default').trim().toLowerCase());
    const uname = encodeURIComponent(username.trim());
    const token = this.auth.getToken();
    const qs = token ? `?token=${encodeURIComponent(token)}` : '';
    try {
      const ws = new WebSocket(`${environment.wsUrl}/ws/intercom/${role}/${tid}/${uname}${qs}`);
      ws.binaryType = 'arraybuffer';
      this.intercomWs = ws;
      ws.onopen = () => {
        this.intercomReconnectAttempts = 0;
        if (this.intercomPingTimer) clearInterval(this.intercomPingTimer);
        this.intercomPingTimer = setInterval(() => {
          if (this.intercomWs?.readyState === WebSocket.OPEN) {
            try { this.intercomWs.send('ping'); } catch {}
          }
        }, 15000);
        if (role === 'admin' && this.isAdminTalking$.value) {
          try {
            ws.send(JSON.stringify({ type: 'talk-state', talking: true }));
          } catch {}
        }
      };
      ws.onmessage = (ev) => {
        if (ev.data instanceof ArrayBuffer) {
          this.playIncomingPcmChunk(ev.data);
        }
      };
      ws.onclose = () => {
        if (this.intercomPingTimer) {
          clearInterval(this.intercomPingTimer);
          this.intercomPingTimer = null;
        }
        if (this.intercomWs === ws) {
          this.intercomWs = null;
        }
        const meta = this.lastStartMeta;
        if (!this.manualDisconnect && meta && meta.role === role && this.intercomReconnectAttempts < 20) {
          this.intercomReconnectAttempts++;
          const delayMs = Math.min(6000, this.intercomReconnectAttempts * 1000);
          if (this.intercomReconnectTimer) clearTimeout(this.intercomReconnectTimer);
          this.intercomReconnectTimer = setTimeout(() => {
            if (!this.manualDisconnect && this.lastStartMeta === meta) {
              this.setupIntercomSocket(meta.role, meta.tenantId, meta.username);
            }
          }, delayMs);
        }
      };
    } catch {}
  }

  private ensureIntercomMicSender(role: 'student' | 'admin', stream: MediaStream): void {
    const audioTrack = stream.getAudioTracks().find((t) => t.readyState === 'live');
    if (!audioTrack) return;
    if (this.intercomSendCtx && this.intercomSendStream === stream) {
      return;
    }
    this.stopIntercomMicSender();
    const AudioCtx = (window as any).AudioContext || (window as any).webkitAudioContext;
    if (!AudioCtx) return;

    try {
      let ctx: AudioContext;
      try {
        ctx = new AudioCtx({ sampleRate: INTERCOM_SAMPLE_RATE });
      } catch {
        ctx = new AudioCtx();
      }
      if (ctx.state === 'suspended') {
        void ctx.resume().catch(() => {});
      }
      const source = ctx.createMediaStreamSource(new MediaStream([audioTrack]));
      const proc = ctx.createScriptProcessor(4096, 1, 1);
      const zeroGain = ctx.createGain();
      zeroGain.gain.value = 0;

      source.connect(proc);
      proc.connect(zeroGain);
      zeroGain.connect(ctx.destination);

      this.intercomSendCtx = ctx;
      this.intercomSendSource = source;
      this.intercomSendProc = proc;
      this.intercomSendGain = zeroGain;
      this.intercomSendStream = stream;

      const sr = Math.round(ctx.sampleRate || INTERCOM_SAMPLE_RATE);
      proc.onaudioprocess = (ev) => {
        if (
          this.manualDisconnect ||
          this.currentRole !== role ||
          this.intercomWs?.readyState !== WebSocket.OPEN ||
          this.intercomWs.bufferedAmount >= 131072
        ) {
          return;
        }
        const webrtcOk = this.isWebRtcStreaming$.value;
        if (role === 'student') {
          if (!this.peerOnline$.value || (webrtcOk && this.localSenders.has('camera_audio'))) {
            return;
          }
        } else {
          if (!this.isAdminTalking$.value || (webrtcOk && this.localSenders.has('admin_mic'))) {
            return;
          }
        }
        const buf = downsampleFloatTo16kPCM(ev.inputBuffer.getChannelData(0), sr);
        try { this.intercomWs.send(buf); } catch {}
      };
    } catch {}
  }

  private ensureIntercomPlaybackCtx(): AudioContext | null {
    if (this.intercomPlayCtx) return this.intercomPlayCtx;
    const AudioCtx = (window as any).AudioContext || (window as any).webkitAudioContext;
    if (!AudioCtx) return null;
    try {
      let ctx: AudioContext;
      try {
        ctx = new AudioCtx({ sampleRate: INTERCOM_SAMPLE_RATE });
      } catch {
        ctx = new AudioCtx();
      }
      const gain = ctx.createGain();
      gain.gain.value = 1.0;
      gain.connect(ctx.destination);
      this.intercomPlayCtx = ctx;
      this.intercomPlayGain = gain;
      this.intercomNextPlayTime = 0;
      return ctx;
    } catch {
      return null;
    }
  }

  private updateIntercomPlaybackGain(): void {
    if (!this.intercomPlayGain || !this.intercomPlayCtx) return;
    let shouldPlay = false;
    if (this.currentRole === 'admin') {
      shouldPlay = this.listenAudioEnabled && !this.isAdminTalking$.value;
    } else if (this.currentRole === 'student') {
      shouldPlay = this.isAdminTalking$.value;
    }
    this.intercomPlayGain.gain.value = shouldPlay ? 1.0 : 0.0;
  }

  private hasLiveUnmutedWebRtcRemoteAudio(): boolean {
    if (!this.isWebRtcStreaming$.value || !this.pc) return false;
    const iceOk = this.pc.iceConnectionState === 'connected' || this.pc.iceConnectionState === 'completed';
    const pcOk = this.pc.connectionState === 'connected' || iceOk;
    if (!pcOk) return false;
    if (this.currentRole === 'admin') {
      if (!this.remoteAudioElementPlaying) return false;
      const tracks = this.remoteAudioStream$.value?.getAudioTracks() || [];
      return tracks.some((t) => t.readyState === 'live' && !t.muted);
    }
    if (this.currentRole === 'student') {
      const t = this.studentRemoteAudioTrack;
      return Boolean(t && t.readyState === 'live' && !t.muted);
    }
    return false;
  }

  private playIncomingPcmChunk(rawBuf: ArrayBuffer): void {
    if (this.currentRole === 'admin' && (!this.listenAudioEnabled || this.isAdminTalking$.value)) return;
    if (this.currentRole === 'student' && !this.isAdminTalking$.value) return;
    if (this.hasLiveUnmutedWebRtcRemoteAudio()) return;

    const ctx = this.ensureIntercomPlaybackCtx();
    if (!ctx || !this.intercomPlayGain) return;
    if (ctx.state === 'suspended') {
      void ctx.resume().catch(() => {});
    }
    this.updateIntercomPlaybackGain();

    const sampleCount = Math.floor(rawBuf.byteLength / 2);
    if (sampleCount <= 0) return;

    const view = new DataView(rawBuf);
    const floats = new Float32Array(sampleCount);
    for (let i = 0; i < sampleCount; i++) {
      floats[i] = view.getInt16(i * 2, true) / 32768.0;
    }

    const audioBuf = ctx.createBuffer(1, sampleCount, INTERCOM_SAMPLE_RATE);
    audioBuf.copyToChannel(floats, 0);
    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(this.intercomPlayGain);

    const now = ctx.currentTime;
    if (this.intercomNextPlayTime < now || this.intercomNextPlayTime - now > 0.45) {
      this.intercomNextPlayTime = now + 0.03;
    }
    src.start(this.intercomNextPlayTime);
    this.intercomNextPlayTime += audioBuf.duration;
  }

  private stopIntercomMicSender(): void {
    if (this.intercomSendProc) {
      this.intercomSendProc.onaudioprocess = null;
      try { this.intercomSendProc.disconnect(); } catch {}
      this.intercomSendProc = null;
    }
    if (this.intercomSendSource) {
      try { this.intercomSendSource.disconnect(); } catch {}
      this.intercomSendSource = null;
    }
    if (this.intercomSendGain) {
      try { this.intercomSendGain.disconnect(); } catch {}
      this.intercomSendGain = null;
    }
    if (this.intercomSendCtx) {
      try { void this.intercomSendCtx.close(); } catch {}
      this.intercomSendCtx = null;
    }
    this.intercomSendStream = null;
  }

  private teardownIntercom(closePlayback: boolean): void {
    this.stopIntercomMicSender();
    if (this.intercomReconnectTimer) {
      clearTimeout(this.intercomReconnectTimer);
      this.intercomReconnectTimer = null;
    }
    if (this.intercomPingTimer) {
      clearInterval(this.intercomPingTimer);
      this.intercomPingTimer = null;
    }
    if (this.intercomWs) {
      this.intercomWs.onopen = null;
      this.intercomWs.onmessage = null;
      this.intercomWs.onerror = null;
      this.intercomWs.onclose = null;
      try { this.intercomWs.close(); } catch {}
      this.intercomWs = null;
    }
    this.intercomNextPlayTime = 0;
    if (closePlayback) {
      if (this.intercomPlayGain) {
        try { this.intercomPlayGain.disconnect(); } catch {}
        this.intercomPlayGain = null;
      }
      if (this.intercomPlayCtx) {
        try { void this.intercomPlayCtx.close(); } catch {}
        this.intercomPlayCtx = null;
      }
    }
  }
}
