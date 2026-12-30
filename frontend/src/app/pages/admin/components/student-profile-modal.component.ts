import { Component, EventEmitter, HostListener, Input, OnChanges, Output, SimpleChanges, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, CategoryOption, DifficultyCounts, QuestionAvailability, StudentProfileResponse, StudentRow, formatExamPlatformLabel } from '../../../services/admin.service';
import { AuthService } from '../../../services/auth.service';
import { PdfGeneratorService } from '../../../services/pdf-generator.service';
import { environment } from '../../../../environments/environment';
import { ConfirmDeleteModalComponent } from './confirm-delete-modal.component';
import { CategoryPickerComponent } from './category-picker.component';
import { QuestionLevelConfigComponent, getQuestionDistributionError } from './question-level-config.component';
import { AttemptPreviewModalComponent } from './attempt-preview-modal.component';
import { UiNumberInputComponent } from '../../../components/ui-number-input/ui-number-input.component';

@Component({
  selector: 'app-student-profile-modal',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    ConfirmDeleteModalComponent,
    CategoryPickerComponent,
    QuestionLevelConfigComponent,
    AttemptPreviewModalComponent,
    UiNumberInputComponent,
  ],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="closed.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="student-profile-modal-title" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <h3 id="student-profile-modal-title">Student Profile</h3>
          <div class="head-actions">
            <button type="button" class="btn-sm" *ngIf="data?.profile" (click)="editRequested.emit(data!.profile)">Edit</button>
            <button type="button" class="btn-sm danger" *ngIf="data?.profile" (click)="openDeleteConfirm()">Delete</button>
            <button type="button" class="btn-sm" (click)="closed.emit()">✕ Close</button>
          </div>
        </div>

        <div class="loading-box" *ngIf="loading">Loading student profile &amp; history...</div>
        <div class="msg-err" *ngIf="err && !loading">{{ err }}</div>

        <ng-container *ngIf="!loading && data">
          <!-- Hero Profile Card -->
          <div class="ph-card">
            <div
              class="ph-avatar"
              [class.clickable]="!!data.profile.face_photo_path"
              [class.faded]="photoZoomOpen"
              [attr.title]="data.profile.face_photo_path ? 'Click to view full photo' : null"
              (click)="openPhotoZoom()"
            >
              <img *ngIf="data.profile.face_photo_path" [src]="auth.mediaUrl(data.profile.face_photo_path)" alt="Face" />
              <span *ngIf="!data.profile.face_photo_path">{{ (data.profile.name || data.profile.username).charAt(0).toUpperCase() }}</span>
            </div>
            <div class="ph-info">
              <h4>{{ data.profile.name }}</h4>
              <p>&#64;{{ data.profile.username }} &middot; {{ data.profile.email }}</p>
              <div class="ph-tags">
                <span class="pill" [class.ok]="!data.profile.is_terminated" [class.danger]="data.profile.is_terminated">
                  {{ data.profile.is_terminated ? 'Terminated' : 'Active' }}
                </span>
                <span class="pill info">
                  Attempts: {{ data.profile.attempts_taken ?? 0 }} / {{ data.profile.max_attempts ?? 3 }}
                </span>
                <span class="pill" [class.ok]="data.profile.face_registered">
                  {{ data.profile.face_registered ? 'Face ID Registered' : 'Face ID Pending' }}
                </span>
                <span class="pill">
                  {{ data.profile.group_name ? 'Group: ' + data.profile.group_name : 'Individual (None)' }}
                </span>
              </div>
              <div class="meta-date" *ngIf="data.profile.created_at">
                Created: {{ data.profile.created_at | date:'medium' }} &middot; Org: {{ data.profile.tenant_id }}
              </div>
            </div>
            <div class="ph-actions">
              <div class="attempt-control" [class.busy]="updatingAttempts">
                <span class="ac-label">Max Attempts</span>
                <app-ui-number-input
                  [min]="minAllowedAttempts"
                  [max]="maxAllowedAttempts"
                  [step]="1"
                  [bold]="true"
                  [disabled]="updatingAttempts"
                  ariaLabel="Max attempts"
                  [title]="'Allowed range: ' + minAllowedAttempts + ' to ' + maxAllowedAttempts"
                  [(ngModel)]="maxAttemptsDraft"
                  (committed)="commitMaxAttempts($event)"
                ></app-ui-number-input>
                <span class="ac-hint">
                  {{ updatingAttempts ? 'Saving...' : 'Min ' + minAllowedAttempts + ' · Max ' + maxAllowedAttempts }}
                </span>
              </div>
              <button
                type="button"
                class="btn-sm"
                *ngIf="data.profile.is_terminated"
                [disabled]="!!actionBusy"
                (click)="resetTermination()"
              >
                {{ actionBusy === 'termination' ? 'Resetting...' : 'Reset Termination' }}
              </button>
              <button
                type="button"
                class="btn-sm"
                *ngIf="data.profile.face_registered"
                [disabled]="!!actionBusy"
                (click)="resetFaceId()"
              >
                {{ actionBusy === 'face' ? 'Resetting...' : 'Reset Face ID' }}
              </button>
            </div>
          </div>

          <div class="msg-err" *ngIf="actionErr">{{ actionErr }}</div>

          <!-- Preferred Categories & Difficulty Distribution -->
          <div class="section-card">
            <button
              type="button"
              class="sec-accordion-btn"
              [class.open]="topicsSectionOpen"
              [attr.aria-expanded]="topicsSectionOpen"
              (click)="topicsSectionOpen = !topicsSectionOpen"
            >
              <span class="sec-acc-left">
                <span class="sec-acc-title">Question Topics &amp; Classification</span>
                <span class="pill info" *ngIf="hasQuestionOverride || hasTimerOverride">Custom Student Override</span>
                <span class="pill muted-pill" *ngIf="!topicsSectionOpen">
                  {{ selectedCatsList.length ? selectedCatsList.length + ' topic' + (selectedCatsList.length === 1 ? '' : 's') : 'All topics' }} &middot; {{ studentTotalQuestions }} Qs &middot; {{ studentQuestionTimerSec }}s
                </span>
              </span>
              <span class="sec-acc-chevron" aria-hidden="true">{{ topicsSectionOpen ? '▾' : '▸' }}</span>
            </button>
            <div class="sec-accordion-body" *ngIf="topicsSectionOpen">
            <app-category-picker
              style="display: block; margin-bottom: 10px;"
              [options]="categoryOptions"
              [(selected)]="selectedCatsList"
              (selectedChange)="onCategoriesChanged($event)"
              [showSaveButton]="false"
            ></app-category-picker>

            <app-question-level-config
              [(totalQuestions)]="studentTotalQuestions"
              [difficultyCounts]="studentDifficultyCounts"
              (difficultyCountsChange)="studentDifficultyCounts = $event"
              [availability]="availability"
              [loadingAvailability]="loadingAvailability"
              [showTotalInput]="true"
            ></app-question-level-config>

            <div class="timer-override-row">
              <div class="timer-field">
                <label>
                  Question Timer Override (seconds)
                  <span class="pill info" *ngIf="hasTimerOverride" style="margin-left: 6px;">Custom</span>
                </label>
                <app-ui-number-input
                  [min]="30"
                  [max]="3600"
                  [step]="30"
                  [(ngModel)]="studentQuestionTimerSec"
                ></app-ui-number-input>
              </div>
              <button
                type="button"
                class="btn-sm"
                *ngIf="hasTimerOverride"
                [disabled]="savingCats"
                (click)="resetTimerOverride()"
              >
                Reset Timer
              </button>
            </div>
            <div class="warn-banner" *ngIf="studentZoomDurationWarning">
              {{ studentZoomDurationWarning }}
            </div>

            <div class="msg-ok" *ngIf="catSaveMsg" style="margin-top: 8px;">{{ catSaveMsg }}</div>
            <div class="msg-err" *ngIf="catSaveErr" style="margin-top: 8px; margin-bottom: 0;">{{ catSaveErr }}</div>

            <div class="cat-save-bar">
              <button
                type="button"
                class="btn-sm"
                *ngIf="hasQuestionOverride"
                [disabled]="savingCats"
                (click)="resetQuestionOverride()"
              >
                Reset Question Defaults
              </button>
              <button
                type="button"
                class="btn-sm primary"
                [disabled]="savingCats || !!studentDistError"
                (click)="saveCategoriesAndLevels()"
              >
                {{ savingCats ? 'Saving...' : 'Save Topics & Levels' }}
              </button>
            </div>
            </div>
          </div>

          <!-- Exam Schedule -->
          <div class="section-card">
            <div class="sec-head">
              <h5>Exam Schedule (IST)</h5>
              <div class="head-actions">
                <button
                  type="button"
                  class="btn-sm"
                  (click)="scheduleRequested.emit(data.profile)"
                >
                  {{ data.schedule ? 'Override Schedule' : 'Assign Schedule' }}
                </button>
                <button
                  type="button"
                  class="btn-sm danger"
                  *ngIf="canClearStudentSlot"
                  [disabled]="!!actionBusy"
                  (click)="clearStudentSlot()"
                >
                  {{ actionBusy === 'clear_slot' ? 'Clearing...' : 'Clear / Re-open Slot' }}
                </button>
              </div>
            </div>
            <div *ngIf="!data.schedule || data.schedule_state === 'no_timetable'" class="muted">
              No active slot booked yet.
            </div>
            <div class="sched-grid" *ngIf="data.schedule && data.schedule_state !== 'no_timetable'">
              <div><strong>Mode:</strong> {{ formatProviderLabel(data.schedule.conferencing_provider) }}</div>
              <div><strong>Date:</strong> {{ data.schedule.start_time | date:'EEE, d MMM yyyy':'+0530' }}</div>
              <div><strong>Time:</strong> {{ data.schedule.start_time | date:'shortTime':'+0530' }} – {{ data.schedule.end_time | date:'shortTime':'+0530' }} IST</div>
              <div><strong>Booked By:</strong> {{ data.schedule.booked_by === 'student' ? 'Student (Self-Booked)' : 'Administrator' }}</div>
              <div><strong>Slot Status:</strong> {{ formatSlotStatus(data.schedule_state || data.schedule.slot_status, data.schedule.is_active) }}</div>
              <div><strong>Topics:</strong> {{ data.schedule.topics.join(', ') || 'All org topics' }}</div>
            </div>
          </div>

          <!-- Exam Attempt History -->
          <div class="section-card">
            <h5>Exam Attempt History ({{ data.history.length }})</h5>
            <div *ngIf="data.history.length === 0" class="muted">No exam attempts recorded yet.</div>
            <div class="history-list" *ngIf="data.history.length > 0">
              <div class="hist-row" *ngFor="let h of data.history; let i = index">
                <div class="hist-left">
                  <div class="hist-title-row">
                    <strong>Attempt {{ getAttemptDisplayNumber(h, i) }}</strong>
                    <span class="pill hist-platform-pill">{{ formatProviderLabel(h.platform || h.mode) }}</span>
                  </div>
                  <div class="muted">
                    {{ h.submitted_at ? (h.submitted_at | date:'medium') : 'Completed' }}
                  </div>
                  <div class="muted" *ngIf="h.total_questions">
                    {{ h.questions_attempted ?? h.questions_answered ?? 0 }}/{{ h.total_questions }} Attempted
                    &middot; {{ h.questions_skipped ?? 0 }} Skipped
                  </div>
                </div>
                <div class="hist-right">
                  <span class="pill danger" *ngIf="isTerminatedAttempt(h); else normalAttemptPills">Terminated</span>
                  <ng-template #normalAttemptPills>
                    <span class="pill info" *ngIf="h.score !== null && h.score !== undefined">Score: {{ h.score }}%</span>
                    <span
                      class="pill"
                      [class.ok]="h.decision === 'Selected'"
                      [class.danger]="h.decision === 'Rejected'"
                    >
                      {{ h.decision || 'Submitted' }}
                    </span>
                  </ng-template>
                  <button type="button" class="btn-sm" (click)="openAttemptPreview(h, getAttemptDisplayNumber(h, i))">Preview</button>
                  <button type="button" class="btn-sm" (click)="downloadAttemptReport(h, getAttemptDisplayNumber(h, i))">Report</button>
                  <button type="button" class="btn-sm primary" [disabled]="evaluatingSid === (h.session_id || 'default')" (click)="askReEvaluate(h, getAttemptDisplayNumber(h, i))">
                    {{ evaluatingSid === (h.session_id || 'default') ? 'Evaluating...' : 'Evaluate' }}
                  </button>
                </div>
              </div>
            </div>
          </div>
        </ng-container>
      </div>
    </div>

    <app-confirm-delete-modal
      [open]="confirmDeleteOpen"
      title="Delete Student Permanently?"
      [showDangerIcon]="true"
      [requireCheckbox]="true"
      checkboxLabel="I understand this deletes all attempt history."
      confirmLabel="Delete Permanently"
      busyLabel="Deleting..."
      [(checked)]="confirmDeleteChecked"
      messageBefore="This will permanently remove "
      [highlightText]="data?.profile?.name || ''"
      [messageAfter]="deleteStudentConfirmMessageAfter"
      [busy]="deleting"
      (cancelled)="confirmDeleteOpen = false"
      (confirmed)="deleteStudent()"
    ></app-confirm-delete-modal>

    <app-confirm-delete-modal
      [open]="confirmEvalOpen"
      title="Re-evaluate Attempt?"
      [message]="'Re-run evaluation for Attempt ' + evalAttemptNum + ' and update score & decision?'"
      confirmLabel="Yes, Evaluate"
      [busy]="!!evaluatingSid"
      (cancelled)="confirmEvalOpen = false"
      (confirmed)="runReEvaluation()"
    ></app-confirm-delete-modal>

    <app-attempt-preview-modal
      [open]="previewOpen"
      [username]="data?.profile?.username || ''"
      [studentName]="data?.profile?.name || ''"
      [studentEmail]="data?.profile?.email || ''"
      [sessionId]="previewSessionId"
      [attemptNumber]="previewAttemptNum"
      (closed)="previewOpen = false"
    ></app-attempt-preview-modal>

    <div class="wa-photo-backdrop" *ngIf="photoZoomOpen && data?.profile?.face_photo_path" (click)="photoZoomOpen = false">
      <div class="wa-photo-header" (click)="$event.stopPropagation()">
        <div class="wa-photo-title">
          <strong>{{ data?.profile?.name }}</strong>
          <span>&#64;{{ data?.profile?.username }} &middot; Registered Face ID</span>
        </div>
        <button type="button" class="wa-close-btn" (click)="photoZoomOpen = false" aria-label="Close photo">✕</button>
      </div>
      <div class="wa-photo-stage" (click)="$event.stopPropagation()">
        <img [src]="auth.mediaUrl(data!.profile.face_photo_path)" [alt]="data?.profile?.name || 'Student Face'" />
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.75); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 230; }
    .modal-box { width: 100%; max-width: 820px; max-height: 90vh; overflow-y: auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 16px; padding: 22px; }
    .modal-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; h3 { margin: 0; } }
    .head-actions { display: flex; gap: 8px; flex-wrap: wrap; }
    .loading-box { padding: 36px; text-align: center; color: var(--text-secondary); }
    .msg-err { padding: 10px 12px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); margin-bottom: 12px; }
    .msg-ok { padding: 8px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.84rem; }
    .cat-save-bar { display: flex; justify-content: flex-end; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
    .timer-override-row { display: flex; align-items: flex-end; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--border-color); }
    .timer-field { flex: 1; min-width: 180px; max-width: 260px; label { display: block; font-size: 0.82rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } }
    .warn-banner { margin-top: 8px; padding: 9px 11px; border-radius: 8px; background: rgba(245,158,11,0.12); border: 1px solid rgba(245,158,11,0.35); color: #f59e0b; font-size: 0.81rem; line-height: 1.4; }
    .ph-card { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; padding: 16px; border-radius: 12px; background: var(--bg-primary); border: 1px solid var(--border-color); margin-bottom: 14px; }
    .ph-avatar { width: 58px; height: 58px; border-radius: 50%; background: var(--accent); color: #fff; display: flex; align-items: center; justify-content: center; font-size: 1.5rem; font-weight: 800; flex-shrink: 0; overflow: hidden; transition: opacity 0.22s ease, transform 0.22s ease, box-shadow 0.2s ease; img { width: 100%; height: 100%; object-fit: cover; } &.clickable { cursor: zoom-in; &:hover { transform: scale(1.06); box-shadow: 0 0 0 3px rgba(59,130,246,0.45); } } &.faded { opacity: 0.2; transform: scale(0.92); } }
    .wa-photo-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.9); backdrop-filter: blur(6px); display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 20px; z-index: 280; animation: waFadeIn 0.18s ease-out; }
    .wa-photo-header { position: fixed; top: 0; left: 0; right: 0; display: flex; justify-content: space-between; align-items: center; padding: 14px 22px; background: linear-gradient(180deg, rgba(2,6,23,0.85), transparent); color: #f8fafc; }
    .wa-photo-title { display: flex; flex-direction: column; gap: 2px; strong { font-size: 1rem; } span { font-size: 0.78rem; color: #cbd5e1; } }
    .wa-close-btn { width: 38px; height: 38px; border-radius: 50%; border: 1px solid rgba(255,255,255,0.2); background: rgba(15,23,42,0.75); color: #fff; font-size: 1.05rem; cursor: pointer; display: flex; align-items: center; justify-content: center; &:hover { background: rgba(255,255,255,0.16); } }
    .wa-photo-stage { max-width: min(88vw, 480px); max-height: 76vh; border-radius: 14px; overflow: hidden; background: #0f172a; border: 1px solid rgba(255,255,255,0.12); box-shadow: 0 24px 60px rgba(0,0,0,0.65); animation: waZoomIn 0.2s cubic-bezier(0.2, 0.8, 0.2, 1); img { display: block; max-width: min(88vw, 480px); max-height: 76vh; width: auto; height: auto; object-fit: contain; } }
    @keyframes waFadeIn { from { opacity: 0; } to { opacity: 1; } }
    @keyframes waZoomIn { from { opacity: 0; transform: scale(0.86); } to { opacity: 1; transform: scale(1); } }
    .ph-info { flex: 1; min-width: 220px; h4 { margin: 0 0 3px; font-size: 1.15rem; } p { margin: 0 0 8px; font-size: 0.88rem; color: var(--text-secondary); } }
    .ph-tags { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
    .meta-date { font-size: 0.78rem; color: var(--text-muted); }
    .ph-actions { display: flex; flex-direction: column; gap: 10px; align-items: stretch; min-width: 156px; }
    .attempt-control { display: flex; flex-direction: column; gap: 6px; &.busy { opacity: 0.78; } }
    .ac-label { font-size: 0.72rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: var(--text-muted); }
    .ac-hint { font-size: 0.72rem; color: var(--text-muted); }
    .section-card { padding: 14px 16px; border-radius: 12px; background: var(--bg-primary); border: 1px solid var(--border-color); margin-bottom: 12px; h5 { margin: 0 0 10px; font-size: 0.95rem; } }
    .sec-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 10px; h5 { margin: 0; } }
    .sec-accordion-btn { width: 100%; display: flex; justify-content: space-between; align-items: center; gap: 10px; background: transparent; border: none; padding: 0; color: inherit; cursor: pointer; text-align: left; &.open { margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px solid var(--border-color); } }
    .sec-acc-left { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
    .sec-acc-title { font-size: 0.95rem; font-weight: 700; color: var(--text-primary); }
    .sec-acc-chevron { font-size: 0.95rem; color: var(--text-secondary); flex-shrink: 0; }
    .pill.muted-pill { background: var(--bg-secondary); color: var(--text-secondary); border: 1px solid var(--border-color); }
    .chips { display: flex; flex-wrap: wrap; gap: 8px; }
    .chip { padding: 5px 12px; border-radius: 999px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-secondary); font-size: 0.82rem; font-weight: 600; cursor: pointer; &.selected { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .sched-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px; font-size: 0.86rem; color: var(--text-secondary); }
    .history-list { display: grid; gap: 8px; }
    .hist-row { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px 14px; padding: 10px 12px; border-radius: 9px; background: var(--bg-secondary); border: 1px solid var(--border-color); }
    .hist-left { flex: 1; min-width: 210px; display: flex; flex-direction: column; gap: 2px; }
    .hist-title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 2px; }
    .hist-platform-pill { background: var(--bg-primary); color: var(--text-secondary); border: 1px solid var(--border-color); }
    .hist-right { display: flex; gap: 6px; align-items: center; flex-wrap: nowrap; flex-shrink: 0; .btn-sm { white-space: nowrap; flex-shrink: 0; } }
    @media (max-width: 680px) { .hist-right { flex-wrap: wrap; } }
    .pill { font-size: 0.74rem; font-weight: 600; padding: 2px 9px; border-radius: 999px; white-space: nowrap; flex-shrink: 0; background: rgba(245,158,11,0.14); color: #f59e0b; &.ok { background: rgba(16,185,129,0.14); color: #10b981; } &.info { background: rgba(59,130,246,0.14); color: var(--accent); } &.danger { background: rgba(239,68,68,0.14); color: var(--danger); } }
    .muted { font-size: 0.84rem; color: var(--text-muted); }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; font-size: 0.82rem; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &.danger { border-color: rgba(239,68,68,0.35); color: var(--danger); } &:disabled { opacity: 0.6; cursor: not-allowed; } }
  `],
})
export class StudentProfileModalComponent implements OnChanges {
  @Input() open = false;
  @Input() username: string | null = null;
  @Output() closed = new EventEmitter<void>();
  @Output() updated = new EventEmitter<void>();
  @Output() editRequested = new EventEmitter<StudentRow>();
  @Output() scheduleRequested = new EventEmitter<StudentRow>();

  private adminService = inject(AdminService);
  readonly auth = inject(AuthService);
  private pdfGenerator = inject(PdfGeneratorService);
  apiUrl = environment.apiUrl;

  loading = false;
  updatingAttempts = false;
  maxAttemptsDraft: number | null = 3;
  actionBusy: '' | 'termination' | 'face' | 'clear_slot' = '';
  actionErr = '';
  savingCats = false;
  confirmDeleteOpen = false;
  confirmDeleteChecked = false;
  deleting = false;
  previewOpen = false;
  previewSessionId = '';
  previewAttemptNum = 1;
  confirmEvalOpen = false;
  evalAttemptNum = 1;
  evalTargetSid = '';
  evaluatingSid = '';
  photoZoomOpen = false;
  err = '';
  data: StudentProfileResponse | null = null;
  categoryOptions: CategoryOption[] = [];
  selectedCatsList: string[] = [];
  studentTotalQuestions = 10;
  studentQuestionTimerSec = 300;
  private initialQuestionTimerSec = 300;
  studentDifficultyCounts: DifficultyCounts = { Easy: 0, Medium: 0, Hard: 0 };
  hasQuestionOverride = false;
  hasTimerOverride = false;
  topicsSectionOpen = false;
  availability: QuestionAvailability | null = null;
  loadingAvailability = false;
  catSaveMsg = '';
  catSaveErr = '';
  private availSeq = 0;

  get studentZoomDurationWarning(): string {
    const totalMin = Math.round(((this.studentTotalQuestions || 10) * (this.studentQuestionTimerSec || 300)) / 60);
    if (totalMin <= 35) return '';
    return `Estimated max duration (${this.studentTotalQuestions} questions × ${this.studentQuestionTimerSec}s ≈ ${totalMin} min) exceeds Zoom's 35-min limit. Adjust Question Timer above if using Zoom.`;
  }

  get studentDistError(): string {
    return getQuestionDistributionError(this.studentTotalQuestions, this.studentDifficultyCounts, this.availability);
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.photoZoomOpen) {
      this.photoZoomOpen = false;
    } else if (this.open && !this.confirmDeleteOpen && !this.confirmEvalOpen && !this.previewOpen) {
      this.closed.emit();
    }
  }

  openPhotoZoom(): void {
    if (this.data?.profile?.face_photo_path) {
      this.photoZoomOpen = true;
    }
  }

  readonly maxAllowedAttempts = 20;

  get attemptsTaken(): number {
    return Math.max(0, Number(this.data?.profile?.attempts_taken ?? 0));
  }

  get minAllowedAttempts(): number {
    return Math.max(1, this.attemptsTaken);
  }

  get currentMaxAttempts(): number {
    const raw = Number(this.data?.profile?.max_attempts ?? 3);
    return Number.isFinite(raw) ? raw : 3;
  }

  ngOnChanges(changes: SimpleChanges): void {
    this.photoZoomOpen = false;
    if ((changes['open'] || changes['username']) && this.open && this.username) {
      this.actionErr = '';
      this.loadProfile();
    }
  }

  async loadProfile(): Promise<void> {
    if (!this.username) return;
    this.loading = true;
    this.err = '';
    this.catSaveMsg = '';
    this.catSaveErr = '';
    try {
      this.data = await this.adminService.getStudentProfile(this.username);
      this.maxAttemptsDraft = this.currentMaxAttempts;
      this.categoryOptions = this.data.category_options || (this.data.available_categories || []).map((c) => ({ name: c, class_names: ['General'] }));
      this.selectedCatsList = [...(this.data.profile.preferred_categories || [])];
      const eff = this.data.effective_settings;
      const dc = eff?.difficulty_counts || this.data.profile.difficulty_counts || { Easy: 0, Medium: 0, Hard: 0 };
      this.studentTotalQuestions = Number(eff?.total_questions || this.data.profile.total_questions || 10);
      this.studentQuestionTimerSec = Number(eff?.question_timer_sec || this.data.profile.question_timer_sec || 300);
      this.initialQuestionTimerSec = this.studentQuestionTimerSec;
      this.studentDifficultyCounts = {
        Easy: Number(dc.Easy || 0),
        Medium: Number(dc.Medium || 0),
        Hard: Number(dc.Hard || 0),
      };
      this.hasQuestionOverride = Boolean(eff?.has_student_question_override);
      this.hasTimerOverride = Boolean(eff?.has_student_timer_override);
      this.topicsSectionOpen = this.hasQuestionOverride || this.hasTimerOverride;
      this.availability = this.data.question_availability || null;
    } catch (e: any) {
      this.err = e?.error?.detail || 'Could not load student profile.';
    } finally {
      this.loading = false;
    }
  }

  onCategoriesChanged(cats: string[]): void {
    this.selectedCatsList = cats;
    this.catSaveMsg = '';
    this.catSaveErr = '';
    void this.refreshAvailability(cats);
  }

  private async refreshAvailability(cats: string[]): Promise<void> {
    if (!this.data) return;
    const seq = ++this.availSeq;
    this.loadingAvailability = true;
    try {
      const res = await this.adminService.getQuestionAvailability({
        group_id: this.data.profile.group_id || null,
        selected_categories: cats || [],
        student_username: this.data.profile.username,
      });
      if (seq === this.availSeq) {
        this.availability = res;
      }
    } catch {
      if (seq === this.availSeq) {
        this.availability = null;
      }
    } finally {
      if (seq === this.availSeq) {
        this.loadingAvailability = false;
      }
    }
  }

  async saveCategoriesAndLevels(): Promise<void> {
    if (!this.data) return;
    const dErr = this.studentDistError;
    if (dErr) {
      this.catSaveErr = dErr;
      return;
    }
    this.savingCats = true;
    this.catSaveMsg = '';
    this.catSaveErr = '';
    try {
      const nextTimer = Math.max(30, Math.min(3600, Math.round(Number(this.studentQuestionTimerSec || 300))));
      const payload: any = {
        preferred_categories: this.selectedCatsList,
        total_questions: this.studentTotalQuestions,
        difficulty_counts: this.studentDifficultyCounts,
      };
      if (this.hasTimerOverride || nextTimer !== this.initialQuestionTimerSec) {
        payload.question_timer_sec = nextTimer;
      }
      await this.adminService.updateStudent(this.data.profile.username, payload);
      await this.loadProfile();
      this.catSaveMsg = 'Question topics, timer, and difficulty distribution saved.';
      this.updated.emit();
    } catch (e: any) {
      this.catSaveErr = e?.error?.detail?.[0]?.msg || e?.error?.detail || 'Could not save topics & difficulty settings.';
    } finally {
      this.savingCats = false;
    }
  }

  async resetTimerOverride(): Promise<void> {
    if (!this.data) return;
    this.savingCats = true;
    this.catSaveMsg = '';
    this.catSaveErr = '';
    try {
      await this.adminService.updateStudent(this.data.profile.username, {
        clear_timer_override: true,
      });
      await this.loadProfile();
      this.catSaveMsg = 'Question timer override reset to group/org default.';
      this.updated.emit();
    } catch (e: any) {
      this.catSaveErr = e?.error?.detail || 'Could not reset question timer override.';
    } finally {
      this.savingCats = false;
    }
  }

  async resetQuestionOverride(): Promise<void> {
    if (!this.data) return;
    this.savingCats = true;
    this.catSaveMsg = '';
    this.catSaveErr = '';
    try {
      await this.adminService.updateStudent(this.data.profile.username, {
        clear_question_override: true,
      });
      await this.loadProfile();
      this.catSaveMsg = 'Question count & difficulty override reset to defaults.';
      this.updated.emit();
    } catch (e: any) {
      this.catSaveErr = e?.error?.detail || 'Could not reset question settings.';
    } finally {
      this.savingCats = false;
    }
  }

  commitMaxAttempts(rawValue: number | null): void {
    if (!this.data || this.updatingAttempts) {
      this.maxAttemptsDraft = this.currentMaxAttempts;
      return;
    }
    if (rawValue === null || !Number.isFinite(Number(rawValue))) {
      this.maxAttemptsDraft = this.currentMaxAttempts;
      return;
    }
    const rounded = Math.round(Number(rawValue));
    const clamped = Math.min(this.maxAllowedAttempts, Math.max(this.minAllowedAttempts, rounded));
    this.maxAttemptsDraft = clamped;
    if (clamped !== this.currentMaxAttempts) {
      void this.applyMaxAttempts(clamped);
    }
  }

  private async applyMaxAttempts(nextMax: number): Promise<void> {
    if (!this.data || this.updatingAttempts) return;
    if (
      !Number.isInteger(nextMax) ||
      nextMax < this.minAllowedAttempts ||
      nextMax > this.maxAllowedAttempts ||
      nextMax === this.currentMaxAttempts
    ) {
      return;
    }

    this.updatingAttempts = true;
    this.actionErr = '';
    try {
      const res = await this.adminService.updateStudent(this.data.profile.username, { max_attempts: nextMax });
      this.patchProfileInPlace(res?.student, { max_attempts: nextMax });
      this.updated.emit();
    } catch (e: any) {
      this.maxAttemptsDraft = this.currentMaxAttempts;
      this.actionErr = this.extractError(e, 'Could not update max attempts.');
    } finally {
      this.updatingAttempts = false;
    }
  }

  async resetTermination(): Promise<void> {
    if (!this.data || this.actionBusy) return;
    this.actionBusy = 'termination';
    this.actionErr = '';
    try {
      const res = await this.adminService.updateStudent(this.data.profile.username, { is_terminated: false });
      this.patchProfileInPlace(res?.student, { is_terminated: false });
      this.updated.emit();
    } catch (e: any) {
      this.actionErr = this.extractError(e, 'Could not reset termination status.');
    } finally {
      this.actionBusy = '';
    }
  }

  get canClearStudentSlot(): boolean {
    const sc = this.data?.schedule;
    if (!sc) return false;
    return sc.source === 'student' || sc.booked_by === 'student';
  }

  formatProviderLabel(p?: string): string {
    return formatExamPlatformLabel(p);
  }

  formatSlotStatus(st?: string, isActive?: boolean): string {
    const clean = String(st || '').toLowerCase();
    if (clean === 'missed') return 'Interview Missed';
    if (clean === 'completed' || clean === 'consumed' || clean === 'ended') return 'Interview Completed';
    if (clean === 'upcoming') return 'Upcoming';
    if (clean === 'inactive' || isActive === false) return 'Inactive';
    return 'Active';
  }

  async clearStudentSlot(): Promise<void> {
    if (!this.data || this.actionBusy) return;
    this.actionBusy = 'clear_slot';
    this.actionErr = '';
    try {
      await this.adminService.deleteTimetable(this.data.profile.username);
      await this.loadProfile();
      this.updated.emit();
    } catch (e: any) {
      this.actionErr = this.extractError(e, 'Could not clear student timetable slot.');
    } finally {
      this.actionBusy = '';
    }
  }

  async resetFaceId(): Promise<void> {
    if (!this.data || this.actionBusy) return;
    this.actionBusy = 'face';
    this.actionErr = '';
    try {
      const res = await this.adminService.updateStudent(this.data.profile.username, { reset_face_id: true });
      this.patchProfileInPlace(res?.student, { face_registered: false, face_photo_path: '' });
      this.updated.emit();
    } catch (e: any) {
      this.actionErr = this.extractError(e, 'Could not reset Face ID.');
    } finally {
      this.actionBusy = '';
    }
  }

  private patchProfileInPlace(updatedStudent?: Partial<StudentRow>, fallback: Partial<StudentRow> = {}): void {
    if (!this.data) return;
    this.data = {
      ...this.data,
      profile: {
        ...this.data.profile,
        ...fallback,
        ...(updatedStudent || {}),
      },
    };
    this.maxAttemptsDraft = this.currentMaxAttempts;
  }

  private extractError(e: any, fallback: string): string {
    const detail = e?.error?.detail;
    if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
    if (typeof detail === 'string' && detail.trim()) return detail;
    return fallback;
  }

  openDeleteConfirm(): void {
    this.confirmDeleteChecked = false;
    this.confirmDeleteOpen = true;
  }

  get deleteStudentConfirmMessageAfter(): string {
    const p = this.data?.profile;
    if (!p) return '';
    const attempts = Math.max(0, Number(p.attempts_taken || 0));
    const attemptPhrase = attempts > 0
      ? `all ${attempts} ${attempts === 1 ? 'attempt' : 'attempts'}, `
      : '';
    return ` along with ${attemptPhrase}proctor logs, and PDF reports. This action cannot be undone.`;
  }

  async deleteStudent(): Promise<void> {
    if (!this.data) return;
    this.deleting = true;
    this.err = '';
    try {
      await this.adminService.deleteStudent(this.data.profile.username);
      this.confirmDeleteOpen = false;
      this.updated.emit();
      this.closed.emit();
    } catch (e: any) {
      this.confirmDeleteOpen = false;
      this.err = e?.error?.detail || 'Failed to delete student.';
    } finally {
      this.deleting = false;
    }
  }

  isTerminatedAttempt(item: { status?: string; decision?: string } | null | undefined): boolean {
    return (
      String(item?.status || '').trim().toLowerCase() === 'terminated' ||
      String(item?.decision || '').trim().toLowerCase() === 'terminated'
    );
  }

  getAttemptDisplayNumber(item: { attempt_number?: number }, index: number): number {
    const history = this.data?.history || [];
    const fallback = Math.max(1, history.length - index);
    const num = Number(item?.attempt_number);
    if (!Number.isFinite(num) || num <= 0) return fallback;
    const nums = history.map((entry) => Number(entry?.attempt_number));
    const hasDuplicates = new Set(nums).size !== nums.length;
    return hasDuplicates ? fallback : num;
  }

  openAttemptPreview(h: any, attemptNum: number): void {
    this.previewSessionId = h.session_id || 'default';
    this.previewAttemptNum = attemptNum;
    this.previewOpen = true;
  }

  async downloadAttemptReport(h: any, attemptNum: number): Promise<void> {
    if (!this.data) return;
    const sid = h.session_id || 'default';
    const details = await this.adminService.getAttemptDetails(this.data.profile.username, sid);
    const sidShort = sid ? sid.substring(0, 8) : 'unknown';
    const suffix = `_Attempt${attemptNum}_${sidShort}`;
    const ok = await this.pdfGenerator.generateFromAttemptDetails(
      details,
      {
        student_name: this.data.profile.name,
        username: this.data.profile.username,
        email: this.data.profile.email,
        score: h.score ?? null,
        decision: h.decision || 'Pending Evaluation',
      },
      suffix,
      false,
    );
    if (!ok) {
      window.alert('No evaluation result, recorded responses, or proctoring logs found for this attempt yet.');
    }
  }

  askReEvaluate(h: any, attemptNum: number): void {
    this.evalTargetSid = h.session_id || 'default';
    this.evalAttemptNum = attemptNum;
    this.confirmEvalOpen = true;
  }

  async runReEvaluation(): Promise<void> {
    if (!this.data || !this.evalTargetSid) return;
    this.evaluatingSid = this.evalTargetSid;
    try {
      await this.adminService.reEvaluateAttempt(this.data.profile.username, this.evalTargetSid);
      this.confirmEvalOpen = false;
      await this.loadProfile();
      this.updated.emit();
    } finally {
      this.evaluatingSid = '';
    }
  }
}
