import { Injectable } from '@angular/core';
import {
  pickPreferredEnglishVoiceIndex,
  splitIntoSpeechChunks,
} from './question-tts.helpers';

export * from './question-tts.helpers';

export interface QuestionTtsCallbacks {
  onStart?: () => void;
  onEnd?: () => void;
  onError?: (message: string) => void;
}

@Injectable({ providedIn: 'root' })
export class QuestionTtsService {
  private gen = 0;
  private speaking = false;
  private startTimer: ReturnType<typeof setTimeout> | null = null;
  private activeCallbacks: QuestionTtsCallbacks | null = null;

  isSupported(): boolean {
    return (
      typeof window !== 'undefined' &&
      'speechSynthesis' in window &&
      typeof window.speechSynthesis !== 'undefined' &&
      typeof SpeechSynthesisUtterance !== 'undefined'
    );
  }

  isSpeaking(): boolean {
    return this.speaking;
  }

  speak(text: string, callbacks?: QuestionTtsCallbacks): boolean {
    const chunks = splitIntoSpeechChunks(text, 200);
    if (!chunks.length) {
      return false;
    }
    if (!this.isSupported()) {
      callbacks?.onError?.('Question voice playback is not supported in this browser.');
      return false;
    }

    const synth = window.speechSynthesis;
    const wasBusy = synth.speaking || synth.pending;
    this.stopInternal(false);

    const myGen = ++this.gen;
    this.speaking = true;
    this.activeCallbacks = callbacks || null;

    const launch = () => {
      if (myGen !== this.gen) return;
      const voices = synth.getVoices?.() || [];
      const bestIdx = pickPreferredEnglishVoiceIndex(voices);
      const selectedVoice = bestIdx >= 0 ? voices[bestIdx] : null;
      let startedOnce = false;

      const speakChunkAt = (idx: number) => {
        if (myGen !== this.gen) return;
        if (idx >= chunks.length) {
          this.speaking = false;
          const cb = this.activeCallbacks;
          this.activeCallbacks = null;
          cb?.onEnd?.();
          return;
        }

        try {
          const utter = new SpeechSynthesisUtterance(chunks[idx]);
          utter.lang = selectedVoice?.lang || 'en-US';
          utter.rate = 0.98;
          utter.pitch = 1.0;
          if (selectedVoice) {
            utter.voice = selectedVoice;
          }
          utter.onstart = () => {
            if (myGen !== this.gen || startedOnce) return;
            startedOnce = true;
            this.activeCallbacks?.onStart?.();
          };
          utter.onend = () => {
            if (myGen !== this.gen) return;
            speakChunkAt(idx + 1);
          };
          utter.onerror = (ev) => {
            if (myGen !== this.gen) return;
            const errCode = String((ev as SpeechSynthesisErrorEvent | undefined)?.error || '').toLowerCase();
            if (errCode === 'interrupted' || errCode === 'canceled') {
              return;
            }
            this.speaking = false;
            const cb = this.activeCallbacks;
            this.activeCallbacks = null;
            cb?.onError?.('Could not play question audio on this device.');
          };
          synth.speak(utter);
        } catch {
          if (myGen !== this.gen) return;
          this.speaking = false;
          const cb = this.activeCallbacks;
          this.activeCallbacks = null;
          cb?.onError?.('Could not start question voice playback.');
        }
      };

      if (!startedOnce) {
        startedOnce = true;
        this.activeCallbacks?.onStart?.();
      }
      speakChunkAt(0);
    };

    if (wasBusy) {
      this.startTimer = setTimeout(() => {
        this.startTimer = null;
        launch();
      }, 30);
    } else {
      launch();
    }
    return true;
  }

  stop(): void {
    this.stopInternal(true);
  }

  private stopInternal(notifyEnd: boolean): void {
    this.gen++;
    if (this.startTimer !== null) {
      clearTimeout(this.startTimer);
      this.startTimer = null;
    }
    const wasSpeaking = this.speaking;
    this.speaking = false;
    const cb = this.activeCallbacks;
    this.activeCallbacks = null;

    if (this.isSupported()) {
      try {
        window.speechSynthesis.cancel();
      } catch {}
    }
    if (notifyEnd && wasSpeaking) {
      cb?.onEnd?.();
    }
  }
}
