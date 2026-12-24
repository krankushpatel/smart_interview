import { Component, ElementRef, EventEmitter, HostListener, Input, OnChanges, Output, SimpleChanges, ViewChild } from '@angular/core';
import { CommonModule } from '@angular/common';

export function formatMediaDuration(seconds?: number | null): string {
  const s = typeof seconds === 'number' && Number.isFinite(seconds) && seconds > 0 ? Math.floor(seconds) : 0;
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

@Component({
  selector: 'app-video-modal',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="modal-backdrop" *ngIf="open && videoUrl" (click)="closed.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="video-modal-title" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <div class="title-wrap">
            <h3 id="video-modal-title">{{ title || 'Recording Playback' }}</h3>
            <span class="dur-badge" *ngIf="effectiveDuration > 0">
              Length: {{ formatDuration(effectiveDuration) }}
            </span>
          </div>
          <button type="button" class="btn-sm" (click)="closed.emit()">✕ Close</button>
        </div>

        <div class="video-wrap">
          <video
            #videoEl
            [src]="videoUrl"
            controls
            preload="metadata"
            autoplay
            playsinline
            (loadedmetadata)="syncMediaDuration()"
            (durationchange)="syncMediaDuration()"
            (timeupdate)="onTimeUpdate()"
          ></video>
        </div>

        <div class="seek-bar-row">
          <button type="button" class="btn-step" (click)="skipBy(-10)" title="Back 10 seconds">-10s</button>
          <span class="time-mono">{{ formatDuration(currentTime) }}</span>
          <input
            type="range"
            class="seek-slider"
            min="0"
            [max]="effectiveDuration > 0 ? effectiveDuration : 1"
            step="0.1"
            [value]="currentTime"
            [disabled]="effectiveDuration <= 0"
            (input)="onSeekInput($event)"
            aria-label="Seek video timeline"
          />
          <span class="time-mono">{{ effectiveDuration > 0 ? formatDuration(effectiveDuration) : '--:--' }}</span>
          <button type="button" class="btn-step" (click)="skipBy(10)" title="Forward 10 seconds">+10s</button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.82); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 280; }
    .modal-box { width: 100%; max-width: 820px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px; }
    .modal-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 12px; h3 { margin: 0; } }
    .title-wrap { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
    .dur-badge { font-size: 0.78rem; font-weight: 700; padding: 3px 10px; border-radius: 999px; background: rgba(59,130,246,0.16); color: var(--accent); font-variant-numeric: tabular-nums; }
    .video-wrap { background: #000; border-radius: 10px; overflow: hidden; video { width: 100%; max-height: 68vh; display: block; } }
    .seek-bar-row {
      display: flex; align-items: center; gap: 10px; margin-top: 12px;
      padding: 8px 12px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color);
    }
    .seek-slider { flex: 1; accent-color: var(--accent); cursor: pointer; &:disabled { opacity: 0.45; cursor: not-allowed; } }
    .time-mono { font-family: ui-monospace, 'SFMono-Regular', Menlo, monospace; font-size: 0.82rem; font-weight: 600; color: var(--text-secondary); min-width: 46px; text-align: center; }
    .btn-step { padding: 4px 9px; border: 1px solid var(--border-color); border-radius: 6px; background: var(--bg-secondary); color: var(--text-primary); font-size: 0.76rem; font-weight: 600; cursor: pointer; }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
  `],
})
export class VideoModalComponent implements OnChanges {
  @Input() open = false;
  @Input() videoUrl = '';
  @Input() title = 'Recording Playback';
  @Input() durationSec = 0;
  @Output() closed = new EventEmitter<void>();

  @ViewChild('videoEl') videoElRef?: ElementRef<HTMLVideoElement>;

  currentTime = 0;
  mediaDuration = 0;

  readonly formatDuration = formatMediaDuration;

  get effectiveDuration(): number {
    if (Number.isFinite(this.mediaDuration) && this.mediaDuration > 0) {
      return this.mediaDuration;
    }
    return this.durationSec > 0 ? this.durationSec : 0;
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open && this.videoUrl) {
      this.closed.emit();
    }
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['videoUrl'] || changes['open']) {
      this.currentTime = 0;
      this.mediaDuration = 0;
    }
  }

  syncMediaDuration(): void {
    const el = this.videoElRef?.nativeElement;
    if (!el) return;
    if (Number.isFinite(el.duration) && el.duration > 0) {
      this.mediaDuration = el.duration;
    }
  }

  onTimeUpdate(): void {
    const el = this.videoElRef?.nativeElement;
    if (!el) return;
    this.currentTime = el.currentTime || 0;
    if (Number.isFinite(el.duration) && el.duration > 0) {
      this.mediaDuration = el.duration;
    }
  }

  onSeekInput(event: Event): void {
    const target = event.target as HTMLInputElement;
    const nextSec = Number(target.value);
    const el = this.videoElRef?.nativeElement;
    if (el && Number.isFinite(nextSec)) {
      el.currentTime = nextSec;
      this.currentTime = nextSec;
    }
  }

  skipBy(deltaSec: number): void {
    const el = this.videoElRef?.nativeElement;
    if (!el) return;
    const maxD = this.effectiveDuration;
    const target = Math.max(0, Math.min(maxD || (el.currentTime + deltaSec), (el.currentTime || 0) + deltaSec));
    el.currentTime = target;
    this.currentTime = target;
  }
}
