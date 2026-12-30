import { Component, ElementRef, HostListener, Input, OnChanges, SimpleChanges, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { VideoModalComponent } from './video-modal.component';
import { AttemptPreviewModalComponent } from './attempt-preview-modal.component';
import { ResetFilterButtonComponent } from './reset-filter-button.component';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';
import { AdminService, formatExamPlatformLabel } from '../../../services/admin.service';
import { AuthService } from '../../../services/auth.service';
import { PdfGeneratorService } from '../../../services/pdf-generator.service';

export interface AttemptSubmissionItem {
  session_id: string;
  username: string;
  student_name: string;
  attempt_number: number;
  mode?: string;
  platform?: string;
  submitted_at: string;
  score: number | null;
  decision?: string;
  status?: string;
  is_terminated?: boolean;
  termination_reason?: string;
  categories: string[];
  question_count: number;
  total_questions?: number;
  attempted_count?: number;
  skipped_count?: number;
  proctoring_count?: number;
  has_video: boolean;
  video_file: string;
  questions: any[];
}

@Component({
  selector: 'app-admin-submissions',
  standalone: true,
  imports: [CommonModule, FormsModule, VideoModalComponent, AttemptPreviewModalComponent, ResetFilterButtonComponent, UiSelectComponent],
  template: `
    <div class="panel">
      <div class="panel-top">
        <input class="search-input" type="text" [(ngModel)]="search" (ngModelChange)="onFilterChange()" placeholder="Search by student, attempt, question, or answer..." />
        <app-ui-select
          class="filter-select"
          [(ngModel)]="filterStudent"
          (ngModelChange)="onFilterChange()"
          [options]="studentOptions"
          [prefixOptions]="studentPrefixOptions"
          placeholder="All Students"
        ></app-ui-select>
        <app-ui-select
          class="filter-select"
          [(ngModel)]="filterAttempt"
          (ngModelChange)="onFilterChange()"
          [options]="attemptOptions"
          [prefixOptions]="attemptPrefixOptions"
          placeholder="All Attempts"
        ></app-ui-select>
        <app-reset-filter-button *ngIf="hasActiveFilters" (resetClicked)="resetFilters()"></app-reset-filter-button>
      </div>

      <div *ngIf="filtered.length === 0" class="empty-state">
        <p class="empty-msg">
          {{ hasActiveFilters ? 'No submissions match your filters.' : 'No submissions found yet.' }}
        </p>
        <app-reset-filter-button
          *ngIf="hasActiveFilters"
          class="empty-reset-btn"
          (resetClicked)="resetFilters()"
        ></app-reset-filter-button>
      </div>

      <div class="pagination-bar" *ngIf="filtered.length > 0">
        <span class="page-summary">
          Showing <strong>{{ rangeStart }}-{{ rangeEnd }}</strong> of <strong>{{ filtered.length }}</strong> submissions
        </span>
        <div class="page-controls">
          <label class="page-size-wrap">
            <span>Per page:</span>
            <app-ui-select
              class="page-size-select"
              [compact]="true"
              [options]="pageSizeOptions"
              [ngModel]="pageSize"
              (ngModelChange)="onPageSizeChange($event)"
              ariaLabel="Submissions per page"
            ></app-ui-select>
          </label>
          <div class="page-btns" *ngIf="totalPages > 1">
            <button type="button" class="btn-sm" [disabled]="safePage <= 1" (click)="goToPage(safePage - 1)">Prev</button>
            <ng-container *ngFor="let p of pageButtons">
              <span class="page-ellipsis" *ngIf="p === -1">...</span>
              <button
                *ngIf="p !== -1"
                type="button"
                class="btn-sm"
                [class.primary]="p === safePage"
                (click)="goToPage(p)"
              >
                {{ p }}
              </button>
            </ng-container>
            <button type="button" class="btn-sm" [disabled]="safePage >= totalPages" (click)="goToPage(safePage + 1)">Next</button>
          </div>
        </div>
      </div>

      <div class="list-grid" *ngIf="filtered.length > 0">
        <div
          class="item-card"
          *ngFor="let s of paginatedFiltered; trackBy: trackByAttempt"
          [class.is-highlighted]="isCardHighlighted(s)"
          [attr.data-attempt-key]="getAttemptKey(s)"
          (click)="onCardClick(s)"
        >
          <div class="item-main">
            <div class="title-row">
              <strong>{{ s.student_name || s.username }}</strong>
              <span class="badge attempt">Attempt {{ s.attempt_number }}</span>
              <span class="badge terminated" *ngIf="isAttemptTerminated(s)">Terminated</span>
              <span class="badge muted" *ngIf="!isAttemptTerminated(s) && s.status === 'abandoned'">Abandoned</span>
              <span class="badge" *ngFor="let cat of s.categories.slice(0, 2)">{{ cat }}</span>
              <span class="badge muted" *ngIf="s.categories.length > 2">+{{ s.categories.length - 2 }}</span>
              <span class="badge" [class.vid]="s.has_video">{{ s.has_video ? '🎥 Video' : 'No video' }}</span>
            </div>
            <span class="sub-line">
              <ng-container *ngIf="s.total_questions; else basicSubCount">
                {{ s.attempted_count ?? s.questions.length }}/{{ s.total_questions }} attempted &middot; {{ s.skipped_count ?? 0 }} skipped
              </ng-container>
              <ng-template #basicSubCount>
                {{ s.questions.length }} question{{ s.questions.length === 1 ? '' : 's' }} submitted
              </ng-template>
            </span>
            <small class="meta">Score: <strong>{{ formatScorePercent(s.score) }}</strong> &middot; {{ s.submitted_at | date:'medium' }}</small>
          </div>
          <button type="button" class="btn-sm" (click)="$event.stopPropagation(); onCardClick(s)">View</button>
        </div>
      </div>

      <div class="pagination-bar bottom" *ngIf="filtered.length > 0 && totalPages > 1">
        <span class="page-summary">
          Page <strong>{{ safePage }}</strong> of <strong>{{ totalPages }}</strong>
        </span>
        <div class="page-btns">
          <button type="button" class="btn-sm" [disabled]="safePage <= 1" (click)="goToPage(safePage - 1)">Prev</button>
          <button type="button" class="btn-sm" [disabled]="safePage >= totalPages" (click)="goToPage(safePage + 1)">Next</button>
        </div>
      </div>
    </div>

    <div class="modal-backdrop" *ngIf="selected as att" (click)="selected = null">
      <div class="modal-box" (click)="$event.stopPropagation()" role="dialog" aria-modal="true" aria-labelledby="submission-details-modal-title">
        <div class="modal-head">
          <div class="modal-title-row">
            <h3 id="submission-details-modal-title">Submission Details</h3>
            <span class="attempt-pill-top">Attempt {{ att.attempt_number }}</span>
            <span class="platform-pill-top">{{ formatProviderLabel(att.platform || att.mode) }}</span>
            <span class="terminated-pill-top" *ngIf="isAttemptTerminated(att)">Terminated</span>
            <span class="badge muted" *ngIf="!isAttemptTerminated(att) && att.status === 'abandoned'">Abandoned</span>
          </div>
          <button type="button" class="close-x" (click)="selected = null" aria-label="Close">&times;</button>
        </div>

        <div class="attempt-meta-bar">
          <div class="meta-top-row">
            <div class="meta-student">
              <strong>{{ att.student_name || att.username }}</strong>
              <span class="meta-uname">(&#64;{{ att.username }})</span>
            </div>
            <div class="meta-actions">
              <button
                type="button"
                class="btn-sm"
                (click)="openAttemptPreview(att)"
              >
                🔍 Preview &amp; Proctor Logs
              </button>
              <button
                type="button"
                class="btn-sm"
                [disabled]="downloadingReport"
                (click)="downloadAttemptReport(att)"
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                  <polyline points="7 10 12 15 17 10"></polyline>
                  <line x1="12" y1="15" x2="12" y2="3"></line>
                </svg>
                <span>{{ downloadingReport ? 'Generating...' : 'Report PDF' }}</span>
              </button>
              <button
                type="button"
                class="btn-sm primary"
                *ngIf="att.video_file"
                (click)="playVideo(att.video_file)"
              >
                ▶ Play Video
              </button>
            </div>
          </div>
          <div class="attempt-meta-pills">
            <span class="meta-chip" *ngIf="att.total_questions; else subModalCount">
              {{ att.attempted_count ?? att.questions.length }} / {{ att.total_questions }} Attempted &middot; {{ att.skipped_count ?? 0 }} Skipped
            </span>
            <ng-template #subModalCount>
              <span class="meta-chip">{{ att.questions.length }} Question{{ att.questions.length === 1 ? '' : 's' }}</span>
            </ng-template>
            <span class="meta-chip is-flagged" *ngIf="(att.proctoring_count || 0) > 0">
              ⚠ {{ att.proctoring_count }} Proctor Alert{{ att.proctoring_count === 1 ? '' : 's' }}
            </span>
            <span class="meta-chip score" [ngClass]="getScoreGradeClass(att)">Score: {{ formatScorePercent(att.score) }}</span>
          </div>
        </div>
        <div class="term-reason-banner" *ngIf="att.questions.length > 0 && att.termination_reason">
          <strong>Termination Reason:</strong> {{ att.termination_reason }}
        </div>

        <div class="qa-list">
          <div class="terminated-empty-card" *ngIf="att.questions.length === 0 && isAttemptTerminated(att)">
            <svg class="term-empty-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"></path>
              <line x1="12" y1="9" x2="12" y2="13"></line>
              <line x1="12" y1="17" x2="12.01" y2="17"></line>
            </svg>
            <div class="term-empty-body">
              <strong class="term-empty-title">Attempt Terminated</strong>
              <p class="term-empty-reason" *ngIf="att.termination_reason">
                Reason: {{ att.termination_reason }}
              </p>
              <p class="term-empty-sub">No answers were submitted before this attempt ended.</p>
            </div>
          </div>
          <div class="empty-state" *ngIf="att.questions.length === 0 && !isAttemptTerminated(att)">
            <p class="empty-msg">
              {{
                att.status === 'abandoned'
                  ? 'Attempt was abandoned or superseded before any answers were submitted.'
                  : 'No question answers were submitted in this attempt.'
              }}
            </p>
            <p class="empty-msg" *ngIf="att.termination_reason" style="margin-top: 6px;">
              Reason: {{ att.termination_reason }}
            </p>
          </div>
          <div class="qa-card" *ngFor="let q of att.questions; let idx = index">
            <div class="qa-head">
              <strong class="qa-q">Q{{ idx + 1 }}. {{ q.question_text || q.question || 'Question' }}</strong>
              <div class="qa-badges">
                <span class="badge">{{ q.question_category || q.category || 'General' }}</span>
                <span class="badge muted" *ngIf="q.score !== undefined && q.score !== null">Score: {{ formatScorePercent(q.score) }}</span>
                <button
                  type="button"
                  class="btn-xs primary"
                  *ngIf="q.video_file && q.video_file !== att.video_file"
                  (click)="playVideo(q.video_file)"
                >
                  ▶ Video
                </button>
              </div>
            </div>
            <div class="qa-answer">
              <span class="qa-lbl">Answer:</span>
              <p>{{ q.answer || '-' }}</p>
            </div>
            <div class="qa-feedback" *ngIf="q.feedback">
              <span class="qa-lbl">AI Feedback:</span>
              <p>{{ q.feedback }}</p>
            </div>
          </div>
        </div>

        <div class="modal-actions">
          <button type="button" class="btn-primary" (click)="selected = null">Close</button>
        </div>
      </div>
    </div>

    <app-video-modal [open]="!!videoUrl" [videoUrl]="videoUrl" title="Submission Video Playback" (closed)="videoUrl = ''"></app-video-modal>

    <app-attempt-preview-modal
      [open]="previewOpen"
      [username]="previewTarget?.username || ''"
      [studentName]="previewTarget?.student_name || ''"
      [sessionId]="previewTarget?.session_id || ''"
      [attemptNumber]="previewTarget?.attempt_number || 1"
      (closed)="previewOpen = false"
    ></app-attempt-preview-modal>
  `,
  styles: [`
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px 20px; }
    .panel-top { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 14px; }
    .search-input { flex: 1.5; min-width: 200px; padding: 9px 12px; border-radius: 10px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); }
    .filter-select { flex: 1; min-width: 150px; }
    .list-grid { display: grid; gap: 10px; }
    .item-card { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); flex-wrap: wrap; cursor: pointer; transition: border-color 0.15s ease; &:hover, &.is-highlighted { border-color: var(--accent); } }
    .item-main { flex: 1; min-width: 220px; }
    .title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 4px; }
    .sub-line { display: block; font-size: 0.86rem; color: var(--text-secondary); margin-bottom: 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 720px; }
    .meta { color: var(--text-muted); }
    .badge { font-size: 0.74rem; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--accent-soft); color: var(--accent-text); &.attempt { background: rgba(59,130,246,0.18); border: 1px solid rgba(59,130,246,0.35); color: var(--accent-text); } &.terminated { background: rgba(239,68,68,0.14); border: 1px solid rgba(239,68,68,0.35); color: var(--danger); } &.muted { background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); } &.vid { background: rgba(16,185,129,0.14); color: #10b981; } }
    .btn-sm {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 6px 12px;
      border: 1px solid var(--border-color);
      border-radius: 7px;
      background: var(--bg-secondary);
      color: var(--text-primary);
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
      &:hover:not(:disabled) { background: var(--bg-elevated); border-color: rgba(59,130,246,0.45); }
      &.primary {
        background: var(--accent);
        color: #fff;
        border-color: var(--accent);
        &:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); color: #fff; }
      }
    }
    .btn-xs { padding: 3px 9px; border: 1px solid var(--border-color); border-radius: 6px; font-size: 0.74rem; font-weight: 600; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .btn-primary { padding: 9px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .pagination-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px solid var(--border-color); font-size: 0.85rem; color: var(--text-secondary); &.bottom { margin-bottom: 0; margin-top: 12px; padding-bottom: 0; padding-top: 10px; border-bottom: none; border-top: 1px solid var(--border-color); } }
    .page-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
    .page-size-wrap { display: inline-flex; align-items: center; gap: 6px; font-weight: 600; }
    .page-size-select { width: 76px; }
    .page-btns { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 6px; }
    .page-ellipsis { padding: 0 4px; color: var(--text-muted); }
    .empty-state { padding: 26px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-color); border-radius: 10px; }
    .empty-msg { margin: 0; }
    .empty-reset-btn { margin-top: 12px; }
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 200; }
    .modal-box { width: 100%; max-width: 720px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; max-height: 88vh; display: flex; flex-direction: column; }
    .modal-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding-bottom: 14px; margin-bottom: 16px; border-bottom: 1px solid var(--border-color); flex-shrink: 0; }
    .modal-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; h3 { margin: 0; font-size: 1.12rem; } }
    .attempt-pill-top { display: inline-flex; align-items: center; padding: 4px 11px; border-radius: 999px; background: var(--accent-soft); border: 1px solid rgba(59,130,246,0.35); color: var(--accent-text); font-size: 0.8rem; font-weight: 700; }
    .platform-pill-top { display: inline-flex; align-items: center; padding: 4px 11px; border-radius: 999px; background: var(--bg-primary); border: 1px solid var(--border-color); color: var(--text-secondary); font-size: 0.8rem; font-weight: 600; }
    .terminated-pill-top { display: inline-flex; align-items: center; padding: 4px 11px; border-radius: 999px; background: rgba(239,68,68,0.14); border: 1px solid rgba(239,68,68,0.38); color: var(--danger); font-size: 0.8rem; font-weight: 700; }
    .close-x { width: 32px; height: 32px; border-radius: 999px; border: 1px solid var(--border-color); background: var(--bg-elevated, var(--bg-primary)); color: var(--text-secondary); font-size: 1.15rem; line-height: 1; cursor: pointer; display: inline-flex; align-items: center; justify-content: center; &:hover { color: var(--text-primary); } }
    .attempt-meta-bar { display: flex; flex-direction: column; align-items: stretch; gap: 12px; padding: 14px 16px; margin-bottom: 14px; border-radius: 12px; background: var(--bg-primary); border: 1px solid var(--border-color); flex-shrink: 0; }
    .meta-top-row { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; }
    .meta-student { display: flex; align-items: baseline; flex-wrap: wrap; gap: 6px; font-size: 0.98rem; }
    .meta-uname { font-size: 0.86rem; color: var(--text-muted); }
    .meta-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
    .attempt-meta-pills { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
    .meta-chip {
      font-size: 0.78rem;
      font-weight: 600;
      padding: 4px 11px;
      border-radius: 999px;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      color: var(--text-secondary);
      &.score.is-excellent { background: rgba(16, 185, 129, 0.14); border-color: rgba(16, 185, 129, 0.35); color: #10b981; }
      &.score.is-pass { background: var(--accent-soft); border-color: rgba(59, 130, 246, 0.35); color: var(--accent-text); }
      &.score.is-warn { background: rgba(245, 158, 11, 0.14); border-color: rgba(245, 158, 11, 0.35); color: #f59e0b; }
      &.score.is-flagged, &.is-flagged { background: rgba(239, 68, 68, 0.14); border-color: rgba(239, 68, 68, 0.35); color: var(--danger); }
    }
    .term-reason-banner { padding: 8px 12px; border-radius: 8px; background: rgba(239, 68, 68, 0.12); border: 1px solid rgba(239, 68, 68, 0.35); color: var(--danger); font-size: 0.84rem; margin-bottom: 10px; flex-shrink: 0; }
    .terminated-empty-card { display: flex; align-items: flex-start; gap: 12px; padding: 16px 18px; border-radius: 12px; background: rgba(239, 68, 68, 0.08); border: 1px solid rgba(239, 68, 68, 0.28); }
    .term-empty-icon { width: 22px; height: 22px; color: var(--danger); flex-shrink: 0; margin-top: 1px; }
    .term-empty-body { display: flex; flex-direction: column; gap: 4px; }
    .term-empty-title { font-size: 0.95rem; font-weight: 700; color: var(--danger); }
    .term-empty-reason { margin: 0; font-size: 0.86rem; color: var(--danger); }
    .term-empty-sub { margin: 0; font-size: 0.84rem; color: var(--text-muted); }
    .qa-list { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; padding-right: 2px; }
    .qa-card { padding: 12px 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); }
    .qa-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
    .qa-q { font-size: 0.92rem; color: var(--text-primary); line-height: 1.4; flex: 1; min-width: 200px; }
    .qa-badges { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
    .qa-answer, .qa-feedback { margin-top: 6px; font-size: 0.87rem; line-height: 1.5; color: var(--text-secondary); p { margin: 2px 0 0; white-space: pre-wrap; word-break: break-word; color: var(--text-primary); } }
    .qa-feedback p { color: var(--text-secondary); }
    .qa-lbl { font-size: 0.78rem; font-weight: 700; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.03em; }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px; flex-shrink: 0; }
  `],
})
export class AdminSubmissionsComponent implements OnChanges {
  @Input() submissions: any[] = [];
  @Input() examSettings: any = null;
  @Input() highlightTarget: { username: string; attempt_number?: number; session_id?: string } | null = null;
  private auth = inject(AuthService);
  private adminService = inject(AdminService);
  private pdfGenerator = inject(PdfGeneratorService);
  private hostEl = inject(ElementRef<HTMLElement>);
  search = '';
  filterStudent = '';
  filterAttempt = '';
  readonly studentPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Students' }];
  readonly attemptPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Attempts' }];
  studentOptions: UiSelectOption[] = [];
  attemptOptions: UiSelectOption[] = [];
  groupedAttempts: AttemptSubmissionItem[] = [];
  highlightedAttemptKey = '';
  selected: AttemptSubmissionItem | null = null;
  videoUrl = '';
  previewOpen = false;
  previewTarget: AttemptSubmissionItem | null = null;
  readonly pageSizeOptions: number[] = [25, 50, 100];
  pageSize = 25;
  currentPage = 1;
  downloadingReport = false;

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['submissions']) {
      this.groupedAttempts = this.normalizeSubmissions(this.submissions || []);
      const stuMap = new Map<string, string>();
      for (const s of this.groupedAttempts) {
        if (!s.username || stuMap.has(s.username)) continue;
        const name = String(s.student_name || '').trim();
        const label = name && name.toLowerCase() !== s.username.toLowerCase()
          ? `${name} (${s.username})`
          : (name || s.username);
        stuMap.set(s.username, label);
      }
      this.studentOptions = Array.from(stuMap.entries())
        .map(([value, label]) => ({ value, label }))
        .sort((a, b) => a.label.localeCompare(b.label));
      this.attemptOptions = Array.from(
        new Set(this.groupedAttempts.map((s) => Number(s.attempt_number)).filter((n) => Number.isFinite(n) && n >= 1))
      )
        .sort((a, b) => a - b)
        .map((n) => ({ value: String(n), label: `Attempt ${n}` }));
      if (this.selected) {
        const key = `${this.selected.username}::${this.selected.session_id}`;
        this.selected =
          this.groupedAttempts.find((a) => `${a.username}::${a.session_id}` === key) || null;
      }
    }
    if (changes['highlightTarget'] || changes['submissions']) {
      this.applyHighlightTarget();
    }
  }

  private applyHighlightTarget(): void {
    const target = this.highlightTarget;
    if (!target || !target.username) {
      this.highlightedAttemptKey = '';
      return;
    }
    const sid = String(target.session_id || '').trim();
    const uname = String(target.username || '').trim();
    const attNum = target.attempt_number !== undefined ? Number(target.attempt_number) : null;

    const match =
      (sid ? this.groupedAttempts.find((a) => a.session_id === sid && a.username === uname) : undefined) ||
      (attNum ? this.groupedAttempts.find((a) => a.username === uname && a.attempt_number === attNum) : undefined) ||
      this.groupedAttempts.find((a) => a.username === uname);

    if (!match) {
      this.highlightedAttemptKey = '';
      return;
    }

    this.resetFilters();
    const idx = this.filtered.findIndex((a) => this.getAttemptKey(a) === this.getAttemptKey(match));
    if (idx >= 0) {
      this.currentPage = Math.floor(idx / this.pageSize) + 1;
    }
    const key = this.getAttemptKey(match);
    this.highlightedAttemptKey = key;
    setTimeout(() => {
      const card = this.hostEl.nativeElement.querySelector(`[data-attempt-key="${CSS.escape(key)}"]`);
      card?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }, 40);
  }

  getAttemptKey(item: AttemptSubmissionItem): string {
    return `${item.username}::${item.session_id}::${item.attempt_number}`;
  }

  isCardHighlighted(item: AttemptSubmissionItem): boolean {
    return Boolean(this.highlightedAttemptKey && this.getAttemptKey(item) === this.highlightedAttemptKey);
  }

  onCardClick(item: AttemptSubmissionItem): void {
    this.highlightedAttemptKey = '';
    this.selected = item;
  }

  private normalizeSubmissions(rows: any[]): AttemptSubmissionItem[] {
    if (!Array.isArray(rows) || rows.length === 0) return [];

    // Already grouped by backend (each row has questions array)
    if (Array.isArray(rows[0]?.questions)) {
      return rows.map((r) => ({
        session_id: String(r.session_id || 'default'),
        username: String(r.username || ''),
        student_name: String(r.student_name || r.username || ''),
        attempt_number: Math.max(1, Number(r.attempt_number || 1)),
        mode: String(r.platform || r.mode || 'web_portal'),
        platform: String(r.platform || r.mode || 'web_portal'),
        submitted_at: String(r.submitted_at || ''),
        score: r.score ?? null,
        decision: r.decision,
        status: r.status,
        is_terminated: Boolean(r.is_terminated || String(r.status || '').toLowerCase() === 'terminated' || String(r.decision || '').toLowerCase() === 'terminated'),
        termination_reason: r.termination_reason,
        categories: Array.isArray(r.categories) && r.categories.length
          ? r.categories
          : r.question_category || r.category
            ? [String(r.question_category || r.category)]
            : [],
        question_count: Number(r.question_count ?? r.questions.length),
        total_questions: r.total_questions !== undefined ? Number(r.total_questions) : undefined,
        attempted_count: r.attempted_count !== undefined ? Number(r.attempted_count) : undefined,
        skipped_count: r.skipped_count !== undefined ? Number(r.skipped_count) : undefined,
        proctoring_count: r.proctoring_count !== undefined ? Number(r.proctoring_count) : undefined,
        has_video: Boolean(r.has_video || r.video_file),
        video_file: String(r.video_file || ''),
        questions: r.questions,
      }));
    }

    // Fallback grouping for ungrouped per-question rows
    const byKey = new Map<string, any[]>();
    for (const s of rows) {
      const uname = String(s?.username || '').trim();
      const sid = String(s?.session_id || 'default').trim() || 'default';
      const key = `${uname}::${sid}`;
      if (!byKey.has(key)) byKey.set(key, []);
      byKey.get(key)!.push(s);
    }

    // Resolve sequential attempt numbers per student
    const keysByUser = new Map<string, string[]>();
    for (const key of byKey.keys()) {
      const uname = key.split('::')[0];
      if (!keysByUser.has(uname)) keysByUser.set(uname, []);
      keysByUser.get(uname)!.push(key);
    }
    const resolvedAttempt = new Map<string, number>();
    for (const [, keys] of keysByUser.entries()) {
      const ordered = [...keys].sort((ka, kb) => {
        const minA = byKey.get(ka)!.reduce((acc, x) => {
          const t = String(x.submitted_at || '');
          return !acc || t < acc ? t : acc;
        }, '');
        const minB = byKey.get(kb)!.reduce((acc, x) => {
          const t = String(x.submitted_at || '');
          return !acc || t < acc ? t : acc;
        }, '');
        return minA.localeCompare(minB);
      });
      const explicitNums = ordered.map((k) => Number(byKey.get(k)![0]?.attempt_number || 0));
      const validDistinct =
        explicitNums.every((n) => Number.isFinite(n) && n >= 1) &&
        new Set(explicitNums).size === explicitNums.length;
      ordered.forEach((k, idx) => {
        resolvedAttempt.set(k, validDistinct ? explicitNums[idx] : idx + 1);
      });
    }

    const out: AttemptSubmissionItem[] = [];
    for (const [key, list] of byKey.entries()) {
      const orderedQs = [...list].sort((a, b) => {
        const oa = Number(a?.question_order || 1e9);
        const ob = Number(b?.question_order || 1e9);
        if (oa !== ob) return oa - ob;
        return String(a?.submitted_at || '').localeCompare(String(b?.submitted_at || ''));
      });
      const cats: string[] = [];
      const seenCats = new Set<string>();
      let videoFile = '';
      let hasVideo = false;
      let latestTs = '';
      const qScores: number[] = [];
      for (const q of orderedQs) {
        const cat = String(q?.question_category || q?.category || 'General').trim() || 'General';
        if (!seenCats.has(cat)) {
          seenCats.add(cat);
          cats.push(cat);
        }
        const vf = String(q?.video_file || '').trim();
        if (vf || q?.has_video) {
          hasVideo = true;
          if (vf && !videoFile) videoFile = vf;
        }
        const ts = String(q?.submitted_at || '');
        if (ts > latestTs) latestTs = ts;
        if (typeof q?.score === 'number') qScores.push(q.score);
      }
      const first = orderedQs[0];
      out.push({
        session_id: String(first?.session_id || 'default'),
        username: String(first?.username || ''),
        student_name: String(first?.student_name || first?.username || ''),
        attempt_number: resolvedAttempt.get(key) || 1,
        mode: String(first?.platform || first?.mode || 'web_portal'),
        platform: String(first?.platform || first?.mode || 'web_portal'),
        submitted_at: latestTs,
        score: qScores.length ? Math.round((qScores.reduce((a, b) => a + b, 0) / qScores.length) * 10) / 10 : null,
        categories: cats,
        question_count: orderedQs.length,
        has_video: hasVideo,
        video_file: videoFile,
        questions: orderedQs,
      });
    }

    return out.sort((a, b) => {
      const cmp = String(b.submitted_at || '').localeCompare(String(a.submitted_at || ''));
      return cmp !== 0 ? cmp : b.attempt_number - a.attempt_number;
    });
  }

  trackByAttempt(_: number, item: AttemptSubmissionItem): string {
    return `${item.username}::${item.session_id}::${item.attempt_number}`;
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.previewOpen) {
      this.previewOpen = false;
      return;
    }
    if (this.videoUrl) {
      this.videoUrl = '';
      return;
    }
    if (this.selected) {
      this.selected = null;
    }
  }

  get hasActiveFilters(): boolean {
    return Boolean(this.search.trim() || this.filterStudent || this.filterAttempt);
  }

  resetFilters(): void {
    this.search = '';
    this.filterStudent = '';
    this.filterAttempt = '';
    this.currentPage = 1;
  }

  onFilterChange(): void {
    this.currentPage = 1;
  }

  onPageSizeChange(size: any): void {
    const n = Number(size);
    if (Number.isFinite(n) && n > 0) {
      this.pageSize = n;
      this.currentPage = 1;
    }
  }

  goToPage(page: number): void {
    this.currentPage = Math.min(Math.max(1, page), this.totalPages);
  }

  get totalPages(): number {
    return Math.max(1, Math.ceil(this.filtered.length / this.pageSize));
  }

  get safePage(): number {
    return Math.min(Math.max(1, this.currentPage), this.totalPages);
  }

  get rangeStart(): number {
    return (this.safePage - 1) * this.pageSize + 1;
  }

  get rangeEnd(): number {
    return Math.min(this.safePage * this.pageSize, this.filtered.length);
  }

  get paginatedFiltered(): AttemptSubmissionItem[] {
    const start = (this.safePage - 1) * this.pageSize;
    return this.filtered.slice(start, start + this.pageSize);
  }

  get pageButtons(): number[] {
    const total = this.totalPages;
    const cur = this.safePage;
    if (total <= 7) {
      return Array.from({ length: total }, (_, i) => i + 1);
    }
    const pages: number[] = [1];
    if (cur > 3) pages.push(-1);
    for (let p = Math.max(2, cur - 1); p <= Math.min(total - 1, cur + 1); p++) {
      pages.push(p);
    }
    if (cur < total - 2) pages.push(-1);
    pages.push(total);
    return pages;
  }

  get filtered(): AttemptSubmissionItem[] {
    const q = this.search.trim().toLowerCase();
    return this.groupedAttempts.filter((s) => {
      if (this.filterStudent && s.username.toLowerCase() !== String(this.filterStudent).toLowerCase()) return false;
      if (this.filterAttempt && String(s.attempt_number) !== String(this.filterAttempt)) return false;
      if (!q) return true;
      if (
        s.username.toLowerCase().includes(q) ||
        s.student_name.toLowerCase().includes(q) ||
        `attempt ${s.attempt_number}`.includes(q)
      ) {
        return true;
      }
      return s.questions.some(
        (item) =>
          String(item.question_text || item.question || '').toLowerCase().includes(q) ||
          String(item.answer || '').toLowerCase().includes(q) ||
          String(item.question_category || item.category || '').toLowerCase().includes(q)
      );
    });
  }

  isAttemptTerminated(att: AttemptSubmissionItem): boolean {
    if (att.is_terminated) return true;
    if (String(att.status || '').trim().toLowerCase() === 'terminated') return true;
    if (String(att.decision || '').trim().toLowerCase() === 'terminated') return true;
    return att.questions.some(
      (q) =>
        String(q?.status || '').trim().toLowerCase() === 'terminated' ||
        String(q?.decision || '').trim().toLowerCase() === 'terminated'
    );
  }

  get passThreshold(): number {
    const val = Number(this.examSettings?.pass_score_threshold ?? 55);
    return Number.isFinite(val) ? val : 55;
  }

  get excellentThreshold(): number {
    const raw = Number(this.examSettings?.excellent_score_threshold ?? 70);
    const val = Number.isFinite(raw) ? raw : 70;
    return Math.max(this.passThreshold + 1, val);
  }

  getScoreGradeClass(att: AttemptSubmissionItem): string {
    if (this.isAttemptTerminated(att)) {
      return 'is-flagged';
    }
    if (att.score === null || att.score === undefined || (att.score as unknown) === '') {
      return '';
    }
    const num = Number(att.score);
    if (!Number.isFinite(num)) {
      return '';
    }
    if (num >= this.excellentThreshold) {
      return 'is-excellent';
    }
    if (num >= this.passThreshold) {
      return 'is-pass';
    }
    return 'is-warn';
  }

  formatScorePercent(value: unknown): string {
    if (value === null || value === undefined || value === '') {
      return 'N/A';
    }
    const num = Number(value);
    if (!Number.isFinite(num)) {
      return 'N/A';
    }
    const rounded = Math.round(num * 10) / 10;
    return `${rounded}%`;
  }

  formatProviderLabel(p?: string): string {
    return formatExamPlatformLabel(p);
  }

  playVideo(filePath: string): void {
    this.videoUrl = this.auth.mediaUrl(filePath);
  }

  openAttemptPreview(att: AttemptSubmissionItem): void {
    this.previewTarget = att;
    this.previewOpen = true;
  }

  async downloadAttemptReport(att: AttemptSubmissionItem): Promise<void> {
    if (!att || this.downloadingReport) return;
    this.downloadingReport = true;
    try {
      const details = await this.adminService.getAttemptDetails(att.username, att.session_id);
      const sidShort = (att.session_id || 'default').substring(0, 8);
      const suffix = `_Attempt${att.attempt_number}_${sidShort}`;
      const ok = await this.pdfGenerator.generateFromAttemptDetails(
        details,
        {
          student_name: att.student_name || att.username,
          username: att.username,
          score: att.score,
          decision: att.decision || (att.is_terminated ? 'Needs Review' : 'Pending Evaluation'),
        },
        suffix,
        false,
      );
      if (!ok) {
        window.alert('No evaluation result, recorded responses, or proctoring logs found for this attempt yet.');
      }
    } finally {
      this.downloadingReport = false;
    }
  }
}
