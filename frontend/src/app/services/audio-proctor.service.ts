import { Injectable, inject } from '@angular/core';
import { environment } from '../../environments/environment';
import { AuthService } from './auth.service';

export interface AudioProctorAlert {
  type: 'proctor_alert';
  event: string;
  detail: string;
  warnings?: number;
  max_warnings?: number;
  should_terminate?: boolean;
}

export function floatTo16BitPCM(input: Float32Array): ArrayBuffer {
  const buffer = new ArrayBuffer(input.length * 2);
  const view = new DataView(buffer);
  for (let i = 0; i < input.length; i++) {
    const s = Math.max(-1, Math.min(1, input[i]));
    view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buffer;
}

export function encodeWavMono16(chunks: Int16Array[], sampleRate: number): Blob {
  let totalSamples = 0;
  for (const c of chunks) totalSamples += c.length;
  const dataBytes = totalSamples * 2;
  const buffer = new ArrayBuffer(44 + dataBytes);
  const view = new DataView(buffer);

  const writeStr = (offset: number, s: string) => {
    for (let i = 0; i < s.length; i++) view.setUint8(offset + i, s.charCodeAt(i));
  };

  writeStr(0, 'RIFF');
  view.setUint32(4, 36 + dataBytes, true);
  writeStr(8, 'WAVE');
  writeStr(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, 'data');
  view.setUint32(40, dataBytes, true);

  let offset = 44;
  for (const c of chunks) {
    for (let i = 0; i < c.length; i++) {
      view.setInt16(offset, c[i], true);
      offset += 2;
    }
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

@Injectable({ providedIn: 'root' })
export class AudioProctorService {
  private auth = inject(AuthService);

  private ws: WebSocket | null = null;
  private audioCtx: AudioContext | null = null;
  private sourceNode: MediaStreamAudioSourceNode | null = null;
  private procNode: ScriptProcessorNode | null = null;
  private gainNode: GainNode | null = null;
  private micStream: MediaStream | null = null;
  private pingTimer: any = null;
  private active = false;
  private suppressed = false;
  private suppressReleaseTimer: ReturnType<typeof setTimeout> | null = null;
  private gen = 0;

  /** Temporarily pause audio-proctor PCM streaming during question TTS playback to prevent speaker echo false positives. */
  setTemporarilyMuted(muted: boolean, trailingGraceMs = 350): void {
    if (this.suppressReleaseTimer !== null) {
      clearTimeout(this.suppressReleaseTimer);
      this.suppressReleaseTimer = null;
    }
    if (muted) {
      this.suppressed = true;
      return;
    }
    if (!this.suppressed) return;
    const delay = Math.max(0, Math.min(2000, trailingGraceMs));
    if (delay === 0) {
      this.suppressed = false;
      return;
    }
    this.suppressReleaseTimer = setTimeout(() => {
      this.suppressReleaseTimer = null;
      this.suppressed = false;
    }, delay);
  }

  async startMonitoring(opts: {
    tenantId: string;
    username: string;
    sessionId: string;
    stream: MediaStream | null | undefined;
    onAlert: (alert: AudioProctorAlert) => void;
  }): Promise<void> {
    this.stopMonitoring();
    const audioTrack = opts.stream?.getAudioTracks().find((t) => t.readyState === 'live');
    if (!audioTrack || !opts.sessionId) return;

    const myGen = ++this.gen;
    this.active = true;

    try {
      this.micStream = new MediaStream([audioTrack]);
      try {
        this.audioCtx = new AudioContext({ sampleRate: 16000 });
      } catch {
        this.audioCtx = new AudioContext();
      }
      if (this.audioCtx.state === 'suspended') {
        await this.audioCtx.resume().catch(() => {});
      }
      if (!this.active || myGen !== this.gen) {
        this.stopMonitoring();
        return;
      }

      const sampleRate = Math.round(this.audioCtx.sampleRate || 16000);
      this.sourceNode = this.audioCtx.createMediaStreamSource(this.micStream);
      this.procNode = this.audioCtx.createScriptProcessor(4096, 1, 1);
      this.gainNode = this.audioCtx.createGain();
      this.gainNode.gain.value = 0;

      this.sourceNode.connect(this.procNode);
      this.procNode.connect(this.gainNode);
      this.gainNode.connect(this.audioCtx.destination);

      const tid = encodeURIComponent((opts.tenantId || 'default').trim().toLowerCase());
      const uname = encodeURIComponent((opts.username || '').trim());
      const token = this.auth.getToken();
      const qs = new URLSearchParams();
      if (token) qs.set('token', token);
      qs.set('session_id', opts.sessionId);
      qs.set('sample_rate', String(sampleRate));

      this.ws = new WebSocket(`${environment.wsUrl}/ws/audio-proctor/${tid}/${uname}?${qs.toString()}`);
      this.ws.binaryType = 'arraybuffer';

      this.ws.onopen = () => {
        if (this.pingTimer) clearInterval(this.pingTimer);
        this.pingTimer = setInterval(() => {
          if (this.ws?.readyState === WebSocket.OPEN) {
            try { this.ws.send(JSON.stringify({ type: 'ping' })); } catch {}
          }
        }, 15000);
      };

      this.ws.onmessage = (ev) => {
        if (!this.active || myGen !== this.gen) return;
        try {
          const msg = JSON.parse(ev.data);
          if (msg?.type === 'proctor_alert') {
            opts.onAlert(msg as AudioProctorAlert);
          }
        } catch {}
      };

      this.procNode.onaudioprocess = (ev) => {
        if (!this.active || myGen !== this.gen || this.suppressed) return;
        if (this.ws?.readyState === WebSocket.OPEN && this.ws.bufferedAmount < 131072) {
          const pcm = floatTo16BitPCM(ev.inputBuffer.getChannelData(0));
          try { this.ws.send(pcm); } catch {}
        }
      };
    } catch {
      this.stopMonitoring();
    }
  }

  stopMonitoring(): void {
    this.gen++;
    this.active = false;
    this.suppressed = false;
    if (this.suppressReleaseTimer !== null) {
      clearTimeout(this.suppressReleaseTimer);
      this.suppressReleaseTimer = null;
    }
    if (this.pingTimer) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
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
      try { this.ws.close(); } catch {}
      this.ws = null;
    }
    this.micStream = null;
  }
}
