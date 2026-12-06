import { Injectable, inject } from '@angular/core';
import { environment } from '../../environments/environment';
import { AuthService } from './auth.service';
import { AudioProctorAlert, floatTo16BitPCM } from './audio-proctor.service';

export interface SttCallbacks {
  onTranscript: (text: string, isFinal: boolean) => void;
  onFallback: (reason: string) => void;
  onError?: (message: string) => void;
  onProctorAlert?: (alert: AudioProctorAlert) => void;
}

@Injectable({ providedIn: 'root' })
export class SttService {
  private auth = inject(AuthService);

  private ws: WebSocket | null = null;
  private audioCtx: AudioContext | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private procNode: ScriptProcessorNode | null = null;
  private gainNode: GainNode | null = null;
  private micStream: MediaStream | null = null;
  private ownsStream = false;
  private keepAliveTimer: any = null;
  private connectTimer: any = null;
  private preBuffer: ArrayBuffer[] = [];
  private connected = false;
  private active = false;
  private gen = 0;

  async start(
    tenantId: string,
    username: string,
    existingStream: MediaStream | null | undefined,
    cb: SttCallbacks,
    sessionId = '',
    purpose = '',
  ): Promise<boolean> {
    this.stop();
    const myGen = ++this.gen;
    this.active = true;
    this.connected = false;
    this.preBuffer = [];

    try {
      const liveTrack = existingStream?.getAudioTracks().find((t) => t.readyState === 'live');
      if (liveTrack) {
        this.micStream = new MediaStream([liveTrack]);
        this.ownsStream = false;
      } else {
        this.micStream = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
          video: false,
        });
        this.ownsStream = true;
      }

      if (!this.active || myGen !== this.gen) return false;

      try {
        this.audioCtx = new AudioContext({ sampleRate: 16000 });
      } catch {
        this.audioCtx = new AudioContext();
      }
      if (this.audioCtx.state === 'suspended') {
        await this.audioCtx.resume();
      }

      const sampleRate = Math.round(this.audioCtx.sampleRate || 16000);
      this.sourceNode = this.audioCtx.createMediaStreamSource(this.micStream);
      this.procNode = this.audioCtx.createScriptProcessor(2048, 1, 1);
      this.gainNode = this.audioCtx.createGain();
      this.gainNode.gain.value = 0;

      this.sourceNode.connect(this.procNode);
      this.procNode.connect(this.gainNode);
      this.gainNode.connect(this.audioCtx.destination);

      this.procNode.onaudioprocess = (ev) => {
        if (!this.active || myGen !== this.gen) return;
        const pcm = floatTo16BitPCM(ev.inputBuffer.getChannelData(0));
        if (this.connected && this.ws?.readyState === WebSocket.OPEN) {
          try {
            this.ws.send(pcm);
          } catch {}
        } else {
          if (this.preBuffer.length >= 20) this.preBuffer.shift();
          this.preBuffer.push(pcm);
        }
      };

      const tid = encodeURIComponent((tenantId || 'default').trim().toLowerCase());
      const uname = encodeURIComponent((username || '').trim());
      const token = this.auth.getToken();
      const qs = new URLSearchParams();
      if (token) qs.set('token', token);
      if (sessionId) qs.set('session_id', sessionId);
      if (purpose) qs.set('purpose', purpose);
      qs.set('sample_rate', String(sampleRate));

      const wsUrl = `${environment.wsUrl}/ws/stt-stream/${tid}/${uname}?${qs.toString()}`;
      this.ws = new WebSocket(wsUrl);
      this.ws.binaryType = 'arraybuffer';

      return await new Promise<boolean>((resolve) => {
        let settled = false;
        const triggerFallback = (reason: string) => {
          if (settled || !this.active || myGen !== this.gen) return;
          settled = true;
          this.stop();
          cb.onFallback(reason);
          resolve(false);
        };

        this.connectTimer = setTimeout(() => {
          triggerFallback('stt_connect_timeout');
        }, 5000);

        this.ws!.onopen = () => {
          if (this.keepAliveTimer) clearInterval(this.keepAliveTimer);
          this.keepAliveTimer = setInterval(() => {
            if (this.ws?.readyState === WebSocket.OPEN) {
              try {
                this.ws.send(JSON.stringify({ type: 'KeepAlive' }));
              } catch {}
            }
          }, 3000);
        };

        this.ws!.onmessage = (event) => {
          if (!this.active || myGen !== this.gen) return;
          try {
            const msg = JSON.parse(event.data);
            if (msg.type === 'fallback') {
              triggerFallback(String(msg.reason || 'deepgram_fallback'));
              return;
            }
            if (msg.type === 'connected') {
              if (this.connectTimer) {
                clearTimeout(this.connectTimer);
                this.connectTimer = null;
              }
              this.connected = true;
              while (this.preBuffer.length > 0 && this.ws?.readyState === WebSocket.OPEN) {
                const chunk = this.preBuffer.shift();
                if (chunk) {
                  try { this.ws.send(chunk); } catch {}
                }
              }
              if (!settled) {
                settled = true;
                resolve(true);
              }
              return;
            }
            if (msg.type === 'transcript') {
              const text = String(msg.transcript || '');
              cb.onTranscript(text, Boolean(msg.is_final));
              return;
            }
            if (msg.type === 'proctor_alert') {
              cb.onProctorAlert?.(msg as AudioProctorAlert);
            }
          } catch {}
        };

        this.ws!.onerror = () => {
          triggerFallback('stt_ws_error');
        };

        this.ws!.onclose = () => {
          if (!settled) {
            triggerFallback('stt_ws_closed');
          } else if (this.active && myGen === this.gen) {
            this.stop();
            cb.onError?.('Live transcription connection ended. Tap Speak Answer to resume.');
          }
        };
      });
    } catch {
      this.stop();
      cb.onFallback('mic_or_audio_context_error');
      return false;
    }
  }

  stop(): void {
    this.gen++;
    this.active = false;
    this.connected = false;
    this.preBuffer = [];

    if (this.connectTimer) {
      clearTimeout(this.connectTimer);
      this.connectTimer = null;
    }
    if (this.keepAliveTimer) {
      clearInterval(this.keepAliveTimer);
      this.keepAliveTimer = null;
    }
    if (this.procNode) {
      this.procNode.onaudioprocess = null;
      try { this.procNode.disconnect(); } catch {}
      this.procNode = null;
    }
    if (this.sourceNode) {
      try { this.sourceNode.disconnect(); } catch {}
      this.sourceNode = null;
    }
    if (this.gainNode) {
      try { this.gainNode.disconnect(); } catch {}
      this.gainNode = null;
    }
    if (this.audioCtx) {
      try { void this.audioCtx.close(); } catch {}
      this.audioCtx = null;
    }
    if (this.ws) {
      this.ws.onopen = null;
      this.ws.onmessage = null;
      this.ws.onerror = null;
      this.ws.onclose = null;
      if (this.ws.readyState === WebSocket.OPEN) {
        try { this.ws.send(JSON.stringify({ type: 'CloseStream' })); } catch {}
      }
      try { this.ws.close(); } catch {}
      this.ws = null;
    }
    if (this.micStream && this.ownsStream) {
      this.micStream.getTracks().forEach((t) => t.stop());
    }
    this.micStream = null;
    this.ownsStream = false;
  }
}
