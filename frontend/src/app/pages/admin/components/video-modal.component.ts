import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';

@Component({
  selector: 'app-video-modal',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="modal-backdrop" *ngIf="open && videoUrl" (click)="closed.emit()">
      <div class="modal-box" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <h3>{{ title || 'Recording Playback' }}</h3>
          <button type="button" class="btn-sm" (click)="closed.emit()">✕ Close</button>
        </div>
        <div class="video-wrap">
          <video [src]="videoUrl" controls autoplay playsinline></video>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.82); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 280; }
    .modal-box { width: 100%; max-width: 780px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px; }
    .modal-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 12px; h3 { margin: 0; } }
    .video-wrap { background: #000; border-radius: 10px; overflow: hidden; video { width: 100%; max-height: 70vh; display: block; } }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
  `],
})
export class VideoModalComponent {
  @Input() open = false;
  @Input() videoUrl = '';
  @Input() title = 'Recording Playback';
  @Output() closed = new EventEmitter<void>();
}
