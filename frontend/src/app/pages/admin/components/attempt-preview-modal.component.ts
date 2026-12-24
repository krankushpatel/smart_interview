import { Component, EventEmitter, HostListener, Input, OnChanges, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { AdminService } from '../../../services/admin.service';
import { AuthService } from '../../../services/auth.service';
import { PdfGeneratorService } from '../../../services/pdf-generator.service';
import { formatProctorEventLabel } from '../../../services/proctor-engine.service';
import { VideoModalComponent, formatMediaDuration } from './video-modal.component';
import { environment } from '../../../../environments/environment';

@Component({
  selector: 'app-attempt-preview-modal',
  standalone: true,
  imports: [CommonModule, VideoModalComponent],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="closed.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="attempt-preview-modal-title" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <h3 id="attempt-preview-modal-title">Preview: Attempt {{ attemptNumber }}</h3>
          <div class="head-actions">
            <button
              type="button"
              class="btn-sm primary"
              *ngIf="!loading && details"
              [disabled]="downloadingReport"
              (click)="downloadPdfReport()"
            >
              {{ downloadingReport ? 'Generating PDF...' : '📄 Report PDF' }}
            </button>
            <button type="button" class="btn-sm" (click)="closed.emit()">✕ Close</button>
          </div>
        </div>

        <div class="muted-center" *ngIf="loading">Loading attempt details, media, and logs...</div>

        <ng-container *ngIf="!loading && details">
          <!-- Attempt Overview Strip -->
          <div class="summary-strip">
            <span
              class="pill"
              [class.danger]="details.session?.status === 'terminated'"
              [class.ok]="details.session?.status === 'completed'"
            >
              {{ details.session?.status ? (details.session.status | titlecase) : 'Recorded' }}
            </span>
            <span class="pill info">Attempted: {{ attemptCounts.attempted }} / {{ attemptCounts.total }}</span>
            <span class="pill" [class.warn]="attemptCounts.skipped > 0">Skipped: {{ attemptCounts.skipped }}</span>
            <span class="pill" [class.danger]="(details.proctoring?.length || 0) > 0">
              Proctor Logs: {{ details.proctoring?.length || 0 }}
            </span>
          </div>
          <div class="term-banner" *ngIf="details.session?.termination_reason">
            <strong>Termination / Stop Reason:</strong> {{ details.session.termination_reason }}
          </div>

          <!-- 1. AI Evaluation -->
          <div class="acc-card">
            <button type="button" class="acc-head" (click)="sections.eval = !sections.eval">
              <span>AI Evaluation</span>
              <span>{{ sections.eval ? '▾' : '▸' }}</span>
            </button>
            <div class="acc-body" *ngIf="sections.eval">
              <div *ngIf="!details.result" class="muted">Evaluation results not found yet.</div>
              <div *ngIf="details.result && isEvalPending" class="warn-note">
                AI evaluation is currently in progress. Submitted answers and proctoring logs below are available now.
              </div>
              <div *ngIf="details.result && !isEvalPending" class="eval-box">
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
                <div class="warn-note" *ngIf="isEvalIncomplete">
                  Automatic AI scoring could not complete for all answered questions. Click <strong>Evaluate</strong> in Student Profile to retry scoring.
                </div>
                <p class="summary" *ngIf="details.result.final_result?.summary" style="white-space: pre-line;">{{ details.result.final_result.summary }}</p>
              </div>
            </div>
          </div>

          <!-- 2. Student Answers -->
          <div class="acc-card">
            <button type="button" class="acc-head" (click)="sections.answers = !sections.answers">
              <span>
                Student Answers ({{ attemptCounts.attempted }} Attempted &middot; {{ attemptCounts.skipped }} Skipped of {{ attemptCounts.total }})
              </span>
              <span>{{ sections.answers ? '▾' : '▸' }}</span>
            </button>
            <div class="acc-body" *ngIf="sections.answers">
              <div *ngIf="answerRows.length === 0" class="muted">No question answers recorded.</div>
              <div class="qa-card" *ngFor="let q of answerRows; let i = index" [class.qa-skipped]="isQuestionSkipped(q)">
                <div class="q-row">
                  <span><strong>Q{{ i + 1 }}:</strong> {{ q.question_text || q.question }}</span>
                  <div class="q-badges">
                    <span class="pill" [class.ok]="!isQuestionSkipped(q)" [class.warn]="isQuestionSkipped(q)">
                      {{ isQuestionSkipped(q) ? 'Skipped' : 'Attempted' }}
                    </span>
                    <span class="pill info" *ngIf="!isQuestionSkipped(q) && q.score !== undefined && q.score !== null">
                      {{ q.score }}/100
                    </span>
                  </div>
                </div>
                <div class="muted" *ngIf="q.scores && !isQuestionSkipped(q)" style="margin-bottom:4px; font-size:0.78rem;">
                  Correctness: {{ q.scores.correctness }}/10 &middot; Completeness: {{ q.scores.completeness }}/10 &middot; Clarity: {{ q.scores.clarity }}/10
                </div>
                <div class="a-row"><strong>Ans:</strong> {{ q.answer || (isQuestionSkipped(q) ? 'Not answered / skipped' : '-') }}</div>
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
                  <span class="muted" *ngIf="!details.recordings?.length">No video (camera recording disabled or not uploaded)</span>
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
                <div class="muted" style="margin: 4px 0 8px; font-size: 12px;" *ngIf="(details.proctoring?.length || 0) > details.evidence.length">
                  Showing {{ details.evidence.length }} image snapshot(s) out of {{ details.proctoring?.length }} proctor alert(s) (audio alerts like voice mismatch / multiple speakers do not capture camera images).
                </div>
                <div class="ev-grid">
                  <div class="ev-card" *ngFor="let ev of details.evidence">
                    <div class="ev-title">{{ formatEventLabel(ev.event_name || 'Alert') }}</div>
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
              <div class="behavior-bar" *ngIf="behaviorSummary?.events_count">
                <span class="pill" [class.danger]="behaviorSummary.critical_count > 0">
                  {{ behaviorSummary.classification || 'Reviewed' }}
                </span>
                <span class="muted">
                  {{ behaviorSummary.reasoning }}
                  <ng-container *ngIf="behaviorSummary.penalty_percentage"> &middot; Penalty: -{{ behaviorSummary.penalty_percentage }}%</ng-container>
                </span>
              </div>
              <div *ngIf="!details.proctoring?.length" class="muted">No suspicious activity detected.</div>
              <div class="log-row" *ngFor="let p of details.proctoring">
                <strong>{{ formatEventLabel(p.event) }}</strong>
                <span>{{ p.detail }}</span>
                <small class="muted">{{ p.timestamp | date:'mediumTime' }}</small>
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
    .head-actions { display: flex; gap: 8px; align-items: center; }
    .summary-strip { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; }
    .term-banner { padding: 9px 12px; border-radius: 9px; background: rgba(239,68,68,0.12); border: 1px solid rgba(239,68,68,0.35); color: var(--danger); font-size: 0.84rem; margin-bottom: 12px; }
    .warn-note { width: 100%; padding: 9px 11px; border-radius: 8px; background: rgba(245,158,11,0.12); border: 1px solid rgba(245,158,11,0.35); color: #f59e0b; font-size: 0.82rem; }
    .muted-center { padding: 30px; text-align: center; color: var(--text-muted); }
    .acc-card { border: 1px solid var(--border-color); border-radius: 10px; background: var(--bg-primary); margin-bottom: 10px; overflow: hidden; }
    .acc-head { width: 100%; display: flex; justify-content: space-between; padding: 12px 14px; border: none; background: transparent; color: var(--text-primary); font-weight: 700; font-size: 0.92rem; cursor: pointer; }
    .acc-body { padding: 12px 14px; border-top: 1px solid var(--border-color); }
    .eval-box { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
    .score-big { font-size: 1.8rem; font-weight: 800; color: var(--accent); span { font-size: 0.95rem; color: var(--text-muted); } }
    .summary { width: 100%; margin: 4px 0 0; font-size: 0.86rem; color: var(--text-secondary); }
    .qa-card { padding: 10px; border-radius: 8px; background: var(--bg-secondary); border: 1px solid var(--border-color); margin-bottom: 8px; font-size: 0.86rem; &.qa-skipped { opacity: 0.78; } }
    .q-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 4px; }
    .q-badges { display: flex; gap: 6px; flex-shrink: 0; }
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
    .behavior-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 10px; padding-bottom: 8px; border-bottom: 1px solid var(--border-color); }
    .log-row { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; padding: 6px 0; border-bottom: 1px dashed var(--border-color); font-size: 0.84rem; }
    .pill { font-size: 0.75rem; font-weight: 700; padding: 3px 9px; border-radius: 999px; background: rgba(148,163,184,0.16); color: var(--text-secondary); &.ok { background: rgba(16,185,129,0.16); color: #10b981; } &.info { background: rgba(59,130,246,0.16); color: var(--accent-text); } &.warn { background: rgba(245,158,11,0.16); color: #f59e0b; } &.danger { background: rgba(239,68,68,0.16); color: var(--danger); } }
    .muted { font-size: 0.84rem; color: var(--text-muted); }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &:disabled { opacity: 0.6; cursor: not-allowed; } }
    .lb-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.86); display: flex; align-items: center; justify-content: center; padding: 20px; z-index: 290; img { max-width: 90vw; max-height: 85vh; border-radius: 10px; } }
  `],
})
export class AttemptPreviewModalComponent implements OnChanges {
  @Input() open = false;
  @Input() username = '';
  @Input() studentName = '';
  @Input() studentEmail = '';
  @Input() sessionId = '';
  @Input() attemptNumber = 1;
  @Output() closed = new EventEmitter<void>();

  private adminService = inject(AdminService);
  private pdfGenerator = inject(PdfGeneratorService);
  readonly auth = inject(AuthService);
  apiUrl = environment.apiUrl;

  loading = false;
  downloadingReport = false;
  details: any = null;
  videoUrl = '';
  videoTitle = '';
  videoDurationSec = 0;
  lightboxUrl = '';
  sections = { eval: true, answers: true, media: true, proctor: true };

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.lightboxUrl) {
      this.lightboxUrl = '';
    } else if (this.open && !this.videoUrl) {
      this.closed.emit();
    }
  }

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

  get isEvalPending(): boolean {
    const st = String(this.details?.result?.status || '').toLowerCase();
    return Boolean(this.details?.result && !this.details.result.done && (st === 'processing' || st === 'queued'));
  }

  get isEvalIncomplete(): boolean {
    const r = this.details?.result;
    return Boolean(r && !this.isEvalPending && (r.evaluation_incomplete || (Number(r.ai_scored_count || 0) === 0 && Number(r.failed_count || 0) > 0)));
  }

  get behaviorSummary(): any {
    return this.details?.result?.behavior_analysis || this.details?.behavior_analysis || null;
  }

  get answerRows(): any[] {
    if (this.details?.questions_overview?.length) return this.details.questions_overview;
    const resQs = this.details?.result?.questions || [];
    const subs = this.details?.submissions || [];
    if (resQs.length >= subs.length && resQs.length > 0) return resQs;
    return subs;
  }

  get attemptCounts(): { total: number; attempted: number; skipped: number } {
    const sum = this.details?.attempt_summary;
    if (sum && typeof sum.total_questions === 'number') {
      return {
        total: sum.total_questions,
        attempted: Number(sum.attempted_count || 0),
        skipped: Number(sum.skipped_count || 0),
      };
    }
    const rows = this.answerRows;
    const attempted = rows.filter((q) => !this.isQuestionSkipped(q)).length;
    return {
      total: rows.length,
      attempted,
      skipped: Math.max(0, rows.length - attempted),
    };
  }

  isQuestionSkipped(q: any): boolean {
    if (!q) return true;
    if (q.skipped === true) return true;
    if (String(q.status || '').toLowerCase() === 'skipped') return true;
    const ans = String(q.answer_original ?? q.answer ?? '').trim();
    if (!ans) return true;
    return /^\[?\s*(skip|no answer)/i.test(ans);
  }

  async downloadPdfReport(): Promise<void> {
    if (!this.details || this.downloadingReport) return;
    this.downloadingReport = true;
    try {
      const sid = this.sessionId || 'default';
      const sidShort = sid.substring(0, 8);
      const suffix = `_Attempt${this.attemptNumber}_${sidShort}`;
      await this.pdfGenerator.generateFromAttemptDetails(
        this.details,
        {
          student_name: this.studentName || this.details?.result?.student_name || this.username,
          username: this.username,
          email: this.studentEmail,
          score: this.details?.result?.final_result?.adjusted_score ?? this.details?.session?.score ?? null,
          decision: this.details?.result?.final_result?.decision ?? this.details?.session?.decision ?? '',
        },
        suffix,
        false,
      );
    } finally {
      this.downloadingReport = false;
    }
  }

  readonly formatEventLabel = formatProctorEventLabel;
  readonly formatDuration = formatMediaDuration;

  playVideo(filePath: string, title: string, durationSec = 0): void {
    this.videoTitle = title;
    this.videoDurationSec = Number(durationSec || 0);
    this.videoUrl = this.auth.mediaUrl(filePath);
  }
}
