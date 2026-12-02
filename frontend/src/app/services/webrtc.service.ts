import { Injectable, inject } from '@angular/core';
import { BehaviorSubject } from 'rxjs';
import { environment } from '../../environments/environment';
import { AuthService } from './auth.service';

@Injectable({ providedIn: 'root' })
export class WebRtcService {
  private auth = inject(AuthService);
  private pc: RTCPeerConnection | null = null;
  private ws: WebSocket | null = null;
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
  private localSenders = new Map<string, RTCRtpSender>();
  private pendingIceCandidates: RTCIceCandidateInit[] = [];

  private readonly rtcConfig: RTCConfiguration = {
    iceServers: [
      { urls: 'stun:stun.l.google.com:19302' },
      { urls: 'stun:stun1.l.google.com:19302' },
    ],
    iceCandidatePoolSize: 4,
  };

  startStudent(tenantId: string, username: string, cameraStream?: MediaStream, screenStream?: MediaStream): void {
    this.disconnect();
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
    this.currentRole = 'admin';
    this.setupSignalingSocket('admin', tenantId, username);
    this.createPeerConnection();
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
        return false;
      }
    }
    if (this.adminMicStream) {
      this.adminMicStream.getAudioTracks().forEach((t) => (t.enabled = enabled));
    }
    this.isAdminTalking$.next(enabled);

    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: 'talk-state', talking: enabled }));
      if (enabled && this.adminMicStream && !this.localSenders.has('admin_mic')) {
        this.ws.send(JSON.stringify({ type: 'request-offer' }));
      }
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
        existing.replaceTrack(track).catch(() => {});
      } else {
        try {
          const sender = this.pc!.addTrack(track, stream);
          this.localSenders.set(key, sender);
        } catch {}
      }
    });

    if (this.currentRole === 'student' && this.peerOnline$.value && this.ws?.readyState === WebSocket.OPEN) {
      void this.renegotiateAsStudent();
    }
  }

  disconnect(): void {
    this.localSenders.clear();
    this.pendingIceCandidates = [];
    this.savedCameraStream = null;
    this.savedScreenStream = null;
    this.expectedCameraStreamId = null;
    this.expectedScreenStreamId = null;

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
      try { this.pc.close(); } catch {}
    }
    this.localSenders.clear();
    this.pendingIceCandidates = [];
    this.pc = new RTCPeerConnection(this.rtcConfig);
    this.connectionState$.next('new');

    this.pc.onconnectionstatechange = () => {
      const state = this.pc?.connectionState || 'disconnected';
      this.connectionState$.next(state);
      this.isWebRtcStreaming$.next(state === 'connected');
    };

    this.pc.onicecandidate = (event) => {
      if (event.candidate && this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ type: 'ice-candidate', candidate: event.candidate }));
      }
    };

    this.pc.ontrack = (event) => {
      if (this.currentRole === 'student') {
        if (event.track.kind === 'audio') {
          this.playIncomingAdminAudio(event.streams[0] || new MediaStream([event.track]));
        }
        return;
      }

      if (event.track.kind === 'audio') {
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
    };
  }

  private playIncomingAdminAudio(stream: MediaStream): void {
    try {
      if (!this.studentAudioEl) {
        this.studentAudioEl = document.createElement('audio');
        this.studentAudioEl.autoplay = true;
        (this.studentAudioEl as any).playsInline = true;
        this.studentAudioEl.muted = !this.isAdminTalking$.value;
        this.studentAudioEl.style.display = 'none';
        document.body.appendChild(this.studentAudioEl);
      }
      this.studentAudioEl.srcObject = stream;
      const p = this.studentAudioEl.play();
      if (p) {
        p.catch(() => {
          const resume = () => {
            this.studentAudioEl?.play().catch(() => {});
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

    this.ws.onopen = () => {};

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
      this.peerOnline$.next(false);
      this.isWebRtcStreaming$.next(false);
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
          if (this.studentAudioEl) {
            this.studentAudioEl.muted = !talking;
          }
        }
        break;

      case 'admin-joined':
        this.peerOnline$.next(true);
        if (this.currentRole === 'student') await this.renegotiateAsStudent();
        break;

      case 'admin-left':
        this.peerOnline$.next(false);
        this.isWebRtcStreaming$.next(false);
        break;

      case 'peer-status':
        this.peerOnline$.next(msg.status === 'online');
        if (msg.status === 'online' && this.currentRole === 'student') {
          await this.renegotiateAsStudent();
        }
        break;

      case 'request-offer':
        if (this.currentRole === 'student') await this.renegotiateAsStudent();
        break;

      case 'offer':
        if (this.currentRole === 'admin') {
          this.expectedCameraStreamId = msg.cameraStreamId || null;
          this.expectedScreenStreamId = msg.screenStreamId || null;
          if (!this.pc || this.pc.signalingState !== 'stable' || this.pc.remoteDescription) {
            this.createPeerConnection();
          }
          await this.pc!.setRemoteDescription(new RTCSessionDescription(msg.sdp));
          if (this.adminMicStream) {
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
    try {
      this.createPeerConnection();
      if (this.savedCameraStream) {
        this.savedCameraStream.getTracks().forEach((t) => {
          try {
            const s = this.pc!.addTrack(t, this.savedCameraStream!);
            this.localSenders.set(`camera_${t.kind}`, s);
          } catch {}
        });
      }
      if (this.savedScreenStream) {
        this.savedScreenStream.getTracks().forEach((t) => {
          try {
            const s = this.pc!.addTrack(t, this.savedScreenStream!);
            this.localSenders.set(`screen_${t.kind}`, s);
          } catch {}
        });
      }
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
    } catch {}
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
}
