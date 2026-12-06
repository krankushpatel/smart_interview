import { Component, EventEmitter, Input, OnChanges, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { AdminService } from '../../../services/admin.service';
import { AuthService } from '../../../services/auth.service';
import { formatProctorEventLabel } from '../../../services/proctor-engine.service';
import { VideoModalComponent, formatMediaDuration } from './video-modal.component';
import { environment } from '../../../../environments/environment';

@Component({
  selector: 'app-attempt-preview-modal',
  standalone: true,
  imports: [CommonModule, VideoModalComponent],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="closed.emit()">
      <div class="modal-box" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <h3>Preview: Attempt #{{ attemptNumber }}</h3>
          <button type="button" class="btn-sm" (click)="closed.emit()">✕ Close</button>
        </div>

        <div class="muted-center" *ngIf="loading">Loading attempt details, media, and logs...</div>

        <ng-container *ngIf="!loading && details">
          <!-- 1. AI Evaluation -->
          <div class="acc-card">
            <button type="button" class="acc-head" (click)="sections.eval = !sections.eval">
              <span>AI Evaluation</span>
              <span>{{ sections.eval ? '▾' : '▸' }}</span>
            </button>
            <div class="acc-body" *ngIf="sections.eval">
              <div *ngIf="!details.result" class="muted">Evaluation results not found yet.</div>
              <div *ngIf="details.result" class="eval-box">
                <div class="score-big">{{ details.result.final_result?.adjusted_score ?? 0 }}<span>/100</span></div>
                <span class="pill" [class.ok]="details.result.final_result?.decision === 'Selected'" [class.danger]="details.result.final_result?.decision === 'Rejected'">
                  {{ details.result.final_result?.decision || 'Reviewed' }}
                </span>
                <span class="muted" *ngIf="details.result.final_result?.raw_score !== undefined">
                  Raw: {{ details.result.final_result.raw_score }}/100
                  <ng-container *ngIf="details.result.behavior_analysis?.penalty_percentage">
                    &middot; Proctor Penalty: -{{ details.result.behavior_analysis.penalty_percentage }}
                  </ng-container>
                </span>
                <p class="summary" *ngIf="details.result.final_result?.summary" style="white-space: pre-line;">{{ details.result.final_result.summary }}</p>
              </div>
            </div>
          </div>

          <!-- 2. Student Answers -->
          <div class="acc-card">
            <button type="button" class="acc-head" (click)="sections.answers = !sections.answers">
              <span>Student Answers ({{ answerRows.length }})</span>
              <span>{{ sections.answers ? '▾' : '▸' }}</span>
            </button>
            <div class="acc-body" *ngIf="sections.answers">
              <div *ngIf="answerRows.length === 0" class="muted">No question answers recorded.</div>
              <div class="qa-card" *ngFor="let q of answerRows; let i = index">
                <div class="q-row">
                  <span><strong>Q{{ i + 1 }}:</strong> {{ q.question_text || q.question }}</span>
                </div>
                <div class="muted" *ngIf="q.scores" style="margin-bottom:4px; font-size:0.78rem;">
                  Correctness: {{ q.scores.correctness }}/10 &middot; Completeness: {{ q.scores.completeness }}/10 &middot; Clarity: {{ q.scores.clarity }}/10
                </div>
                <div class="a-row"><strong>Ans:</strong> {{ q.answer || '—' }}</div>
                <div class="fb-row" *ngIf="q.feedback"><strong>AI Feedback:</strong> {{ q.feedback }}</div>
              </div>
            </div>
          </div>

          <!-- 3. Exam Media & Evidence -->
          <div class="acc-card">
            <button type="button" class="acc-head" (click)="sections.media = !sections.media">
              <span>Exam Media &amp; Evidence</span>
              <span>{{ sections.media ? '▾' : '▸' }}</span>
            </button>
            <div class="acc-body" *ngIf="sections.media">
              <div class="media-grid">
                <div class="media-card">
                  <strong>Webcam Recording</strong>
                  <span class="muted" *ngIf="!details.recordings?.length">No video</span>
                  <div class="rec-row" *ngFor="let v of details.recordings">
                    <div class="rec-meta">
                      <span>Duration: <strong>{{ formatDuration(v.duration_sec) }}</strong></span>
                      <span *ngIf="v.size_mb"> &middot; {{ v.size_mb }} MB</span>
                      <span class="aud-tag" [class.off]="v.has_audio === false" *ngIf="v.has_audio !== undefined">
                        &middot; {{ v.has_audio ? 'Audio OK' : 'No Audio' }}
                      </span>
                      <span class="aud-tag off" *ngIf="v.corrupted"> &middot; File Corrupted</span>
                    </div>
                    <button type="button" class="btn-sm primary" (click)="playVideo(v.video_file, 'Webcam Recording', v.duration_sec)">
                      ▶ Play ({{ formatDuration(v.duration_sec) }})
                    </button>
                  </div>
                </div>
                <div class="media-card">
                  <strong>Screen Recording</strong>
                  <span class="muted" *ngIf="!details.screen_recordings?.length">No recording</span>
                  <div class="rec-row" *ngFor="let v of details.screen_recordings">
                    <div class="rec-meta">
                      <span>Duration: <strong>{{ formatDuration(v.duration_sec) }}</strong></span>
                      <span *ngIf="v.size_mb"> &middot; {{ v.size_mb }} MB</span>
                      <span class="aud-tag" [class.off]="v.has_audio === false" *ngIf="v.has_audio !== undefined">
                        &middot; {{ v.has_audio ? 'Audio OK' : 'No Audio' }}
                      </span>
                      <span class="aud-tag off" *ngIf="v.corrupted"> &middot; File Corrupted</span>
                    </div>
                    <button type="button" class="btn-sm primary" (click)="playVideo(v.video_file, 'Screen Recording', v.duration_sec)">
                      ▶ Play ({{ formatDuration(v.duration_sec) }})
                    </button>
                  </div>
                </div>
              </div>

              <div class="sub-sec" *ngIf="details.evidence?.length">
                <strong>Violation Snapshots ({{ details.evidence.length }})</strong>
                <div class="ev-grid">
                  <div class="ev-card" *ngFor="let ev of details.evidence">
                    <div class="ev-title">{{ ev.event_name || 'Alert' }}</div>
                    <small class="muted">{{ ev.timestamp | date:'shortTime' }}</small>
                    <img *ngIf="ev.camera_image_path" [src]="auth.mediaUrl(ev.camera_image_path)" (click)="lightboxUrl = auth.mediaUrl(ev.camera_image_path)" alt="Evidence" />
                  </div>
                </div>
              </div>
            </div>
          </div>

          <!-- 4. Proctoring Alerts -->
          <div class="acc-card">
            <button type="button" class="acc-head" (click)="sections.proctor = !sections.proctor">
              <span>Proctoring Alerts ({{ details.proctoring?.length || 0 }})</span>
              <span>{{ sections.proctor ? '▾' : '▸' }}</span>
            </button>
            <div class="acc-body" *ngIf="sections.proctor">
              <div *ngIf="!details.proctoring?.length" class="muted">No suspicious activity detected.</div>
              <div class="log-row" *ngFor="let p of details.proctoring">
                <strong>{{ formatEventLabel(p.event) }}</strong>
                <span>{{ p.detail }}</span>
                <small class="muted">{{ p.timestamp | date:'shortTime' }}</small>
              </div>
            </div>
          </div>
        </ng-container>
      </div>
    </div>

    <app-video-modal
      [open]="!!videoUrl"
      [videoUrl]="videoUrl"
      [title]="videoTitle"
      [durationSec]="videoDurationSec"
      (closed)="videoUrl = ''; videoDurationSec = 0"
    ></app-video-modal>

    <div class="lb-backdrop" *ngIf="lightboxUrl" (click)="lightboxUrl = ''">
      <img [src]="lightboxUrl" alt="Snapshot" />
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.78); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 250; }
    .modal-box { width: 100%; max-width: 780px; max-height: 90vh; overflow-y: auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 16px; padding: 22px; }
    .modal-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; h3 { margin: 0; } }
    .muted-center { padding: 30px; text-align: center; color: var(--text-muted); }
    .acc-card { border: 1px solid var(--border-color); border-radius: 10px; background: var(--bg-primary); margin-bottom: 10px; overflow: hidden; }
    .acc-head { width: 100%; display: flex; justify-content: space-between; padding: 12px 14px; border: none; background: transparent; color: var(--text-primary); font-weight: 700; font-size: 0.92rem; cursor: pointer; }
    .acc-body { padding: 12px 14px; border-top: 1px solid var(--border-color); }
    .eval-box { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
    .score-big { font-size: 1.8rem; font-weight: 800; color: var(--accent); span { font-size: 0.95rem; color: var(--text-muted); } }
    .summary { width: 100%; margin: 4px 0 0; font-size: 0.86rem; color: var(--text-secondary); }
    .qa-card { padding: 10px; border-radius: 8px; background: var(--bg-secondary); border: 1px solid var(--border-color); margin-bottom: 8px; font-size: 0.86rem; }
    .q-row { margin-bottom: 4px; }
    .a-row { color: var(--text-secondary); }
    .fb-row { margin-top: 4px; color: var(--accent); font-style: italic; }
    .media-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
    .media-card { padding: 12px; border-radius: 8px; background: var(--bg-secondary); border: 1px solid var(--border-color); display: flex; flex-direction: column; gap: 8px; }
    .rec-row { display: flex; flex-direction: column; gap: 6px; }
    .rec-meta { font-size: 0.78rem; color: var(--text-secondary); }
    .aud-tag { color: #10b981; font-weight: 600; &.off { color: #f59e0b; } }
    .sub-sec { margin-top: 14px; }
    .ev-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; margin-top: 8px; }
    .ev-card { padding: 8px; border-radius: 8px; background: var(--bg-secondary); border: 1px solid var(--border-color); text-align: center; img { width: 100%; margin-top: 6px; border-radius: 6px; cursor: pointer; } }
    .ev-title { font-size: 0.76rem; font-weight: 700; color: var(--danger); }
    .log-row { display: flex; justify-content: space-between; gap: 10px; padding: 6px 0; border-bottom: 1px dashed var(--border-color); font-size: 0.84rem; }
    .pill { font-size: 0.75rem; font-weight: 700; padding: 3px 9px; border-radius: 999px; &.ok { background: rgba(16,185,129,0.16); color: #10b981; } &.danger { background: rgba(239,68,68,0.16); color: var(--danger); } }
    .muted { font-size: 0.84rem; color: var(--text-muted); }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .lb-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.86); display: flex; align-items: center; justify-content: center; padding: 20px; z-index: 290; img { max-width: 90vw; max-height: 85vh; border-radius: 10px; } }
  `],
})
export class AttemptPreviewModalComponent implements OnChanges {
  @Input() open = false;
  @Input() username = '';
  @Input() sessionId = '';
  @Input() attemptNumber = 1;
  @Output() closed = new EventEmitter<void>();

  private adminService = inject(AdminService);
  readonly auth = inject(AuthService);
  apiUrl = environment.apiUrl;

  loading = false;
  details: any = null;
  videoUrl = '';
  videoTitle = '';
  videoDurationSec = 0;
  lightboxUrl = '';
  sections = { eval: true, answers: true, media: true, proctor: true };

  async ngOnChanges(): Promise<void> {
    if (this.open && this.username && this.sessionId) {
      this.loading = true;
      try {
        this.details = await this.adminService.getAttemptDetails(this.username, this.sessionId);
      } finally {
        this.loading = false;
      }
    }
  }

  get answerRows(): any[] {
    if (this.details?.submissions?.length) return this.details.submissions;
    return this.details?.result?.questions || [];
  }

  readonly formatEventLabel = formatProctorEventLabel;
  readonly formatDuration = formatMediaDuration;

  playVideo(filePath: string, title: string, durationSec = 0): void {
    this.videoTitle = title;
    this.videoDurationSec = Number(durationSec || 0);
    this.videoUrl = this.auth.mediaUrl(filePath);
  }
}
