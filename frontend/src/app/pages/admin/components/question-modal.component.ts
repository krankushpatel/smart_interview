import { Component, EventEmitter, Input, OnChanges, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, GroupRow, QuestionRow } from '../../../services/admin.service';
import { AuthService } from '../../../services/auth.service';
import { environment } from '../../../../environments/environment';

@Component({
  selector: 'app-question-modal',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="closed.emit()">
      <div class="modal-box" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <h3>{{ activeEditing ? 'Edit Question #' + activeEditing.question_id : 'Add Question' }}</h3>
          <span class="context-pill">{{ lockedGroupName ? 'Group: ' + lockedGroupName : (selectedGroupName ? 'Group: ' + selectedGroupName : 'Org-Wide (Group: None)') }}</span>
        </div>

        <div class="mode-tabs" *ngIf="!activeEditing">
          <button type="button" class="mode-tab" [class.active]="mode === 'single'" (click)="mode = 'single'; err = ''">
            Single Question
          </button>
          <button type="button" class="mode-tab" [class.active]="mode === 'bulk'" (click)="mode = 'bulk'; err = ''">
            Bulk Import (Excel / CSV)
          </button>
          <button
            type="button"
            class="mode-tab"
            *ngIf="lockedGroupId"
            [class.active]="mode === 'list'"
            (click)="mode = 'list'; err = ''"
          >
            Group Questions ({{ groupQuestions.length }})
          </button>
        </div>

        <!-- SINGLE QUESTION TAB -->
        <div class="tab-body" *ngIf="mode === 'single'">
          <div class="field">
            <label>Question Text <span class="req">*</span></label>
            <textarea rows="3" [(ngModel)]="qText" placeholder="Enter your interview question..."></textarea>
          </div>

          <div class="grid-2">
            <!-- Searchable Group Dropdown -->
            <div class="field" *ngIf="!lockedGroupId">
              <label>Group (Optional)</label>
              <div class="combo-wrap">
                <input
                  type="text"
                  [(ngModel)]="groupSearch"
                  (focus)="showGroupList = true"
                  (input)="showGroupList = true; onGroupInput()"
                  (blur)="closeSoon('group')"
                  placeholder="None (Org-Wide) — type to search..."
                />
                <div class="combo-list" *ngIf="showGroupList">
                  <button type="button" class="combo-item" (mousedown)="selectGroup(null)">None (Org-Wide)</button>
                  <button type="button" class="combo-item" *ngFor="let g of filteredGroups" (mousedown)="selectGroup(g)">
                    {{ g.name }}
                  </button>
                </div>
              </div>
            </div>

            <!-- Difficulty -->
            <div class="field">
              <label>Difficulty</label>
              <select [(ngModel)]="difficulty">
                <option value="Easy">Easy</option>
                <option value="Medium">Medium</option>
                <option value="Hard">Hard</option>
              </select>
            </div>

            <!-- Searchable Class / Subject Dropdown -->
            <div class="field">
              <label>Class / Subject (Default: General)</label>
              <div class="combo-wrap">
                <input
                  type="text"
                  [(ngModel)]="className"
                  (focus)="showClassList = true"
                  (input)="showClassList = true"
                  (blur)="closeSoon('class')"
                  placeholder="General"
                />
                <div class="combo-list" *ngIf="showClassList">
                  <button type="button" class="combo-item" *ngFor="let c of filteredClasses" (mousedown)="className = c; showClassList = false">
                    {{ c }}
                  </button>
                  <button type="button" class="combo-item add" *ngIf="className.trim() && !classes.includes(className.trim())" (mousedown)="showClassList = false">
                    + Use "{{ className.trim() }}"
                  </button>
                </div>
              </div>
            </div>

            <!-- Searchable Category Dropdown -->
            <div class="field">
              <label>Category (Default: General)</label>
              <div class="combo-wrap">
                <input
                  type="text"
                  [(ngModel)]="category"
                  (focus)="showCatList = true"
                  (input)="showCatList = true"
                  (blur)="closeSoon('cat')"
                  placeholder="General"
                />
                <div class="combo-list" *ngIf="showCatList">
                  <button type="button" class="combo-item" *ngFor="let c of filteredCategories" (mousedown)="category = c; showCatList = false">
                    {{ c }}
                  </button>
                  <button type="button" class="combo-item add" *ngIf="category.trim() && !categories.includes(category.trim())" (mousedown)="showCatList = false">
                    + Use "{{ category.trim() }}"
                  </button>
                </div>
              </div>
            </div>
          </div>

          <div class="field">
            <label>Speech Keywords (Optional, comma-separated)</label>
            <input type="text" [(ngModel)]="keywords" placeholder="e.g. Python, REST API, SQL" />
          </div>

          <!-- Optional 1 MB, 16:9 Image -->
          <div class="field">
            <label>Question Image (Optional &middot; JPG/PNG &middot; Max 1 MB &middot; 16:9 Ratio)</label>
            <input type="file" accept=".jpg,.jpeg,.png" (change)="onImageSelected($event)" />
            <div class="img-err" *ngIf="imageErr">{{ imageErr }}</div>
            <div class="img-preview" *ngIf="imagePreviewUrl && !imageErr">
              <img [src]="imagePreviewUrl" alt="Preview" />
              <button type="button" class="btn-sm danger" (click)="removeImage()">Remove Image</button>
            </div>
          </div>

          <div class="flags-row" *ngIf="(imagePreviewUrl || selectedImage) && !imageErr">
            <div class="flag-item">
              <label class="check-row">
                <input type="checkbox" [(ngModel)]="hideFromStudent" />
                <span>Hide question text from student</span>
              </label>
              <button type="button" class="info-icon-btn" (click)="showCheckboxGuide = true" title="How these options work">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                  <circle cx="12" cy="12" r="10"/>
                  <line x1="12" y1="16" x2="12" y2="12"/>
                  <line x1="12" y1="8" x2="12.01" y2="8"/>
                </svg>
              </button>
            </div>
            <div class="flag-item">
              <label class="check-row">
                <input type="checkbox" [(ngModel)]="sendTextOnlyToAi" />
                <span>Send only text to AI (skip image)</span>
              </label>
            </div>
          </div>

          <div class="msg-err" *ngIf="err">{{ err }}</div>
          <div class="modal-actions">
            <button type="button" class="btn-secondary" (click)="cancelSingle()">Cancel</button>
            <button type="button" class="btn-primary" [disabled]="saving" (click)="submitSingle()">
              {{ saving ? 'Saving...' : (activeEditing ? 'Update Question' : 'Save Question') }}
            </button>
          </div>
        </div>

        <!-- BULK IMPORT TAB -->
        <div class="tab-body" *ngIf="mode === 'bulk'">
          <div class="bulk-hint-row">
            <p class="hint" style="margin: 0;">
              Upload a <code>.xlsx</code> or <code>.csv</code> file with columns <code>question, category, difficulty, class_name, keywords</code>.
              {{ lockedGroupName ? 'Assigned to ' + lockedGroupName + '.' : 'Imported as Org-Wide.' }}
            </p>
            <button type="button" class="btn-sm" (click)="downloadTemplate()">Template (.xlsx)</button>
          </div>
          <label class="dropzone">
            <input type="file" accept=".csv,.xlsx" (change)="onBulkFile($event)" hidden />
            <strong>{{ bulkFile ? bulkFile.name : 'Choose Excel (.xlsx) or CSV File' }}</strong>
            <span>{{ bulkFile ? 'Click to replace selected file' : 'Mandatory column: question (others default automatically)' }}</span>
          </label>

          <div class="msg-err" *ngIf="err">{{ err }}</div>
          <div
            class="result-box"
            *ngIf="bulkResult"
            [class.warn]="!(((bulkResult.created || 0) === 0 && bulkFailedCount > 0) || bulkTotalCount === 0) && (bulkSkippedCount > 0 || bulkFailedCount > 0)"
            [class.err]="((bulkResult.created || 0) === 0 && bulkFailedCount > 0) || bulkTotalCount === 0"
          >
            <div>
              Total: <strong>{{ bulkTotalCount }}</strong>
              &middot; Created: <strong>{{ bulkResult.created || 0 }}</strong>
              &middot; Skipped (Duplicates): <strong>{{ bulkSkippedCount }}</strong>
              &middot; Failed: <strong>{{ bulkFailedCount }}</strong>
            </div>
            <div *ngIf="bulkTotalCount === 0" style="margin-top: 6px; font-size: 0.82rem;">
              No data rows were found in the uploaded file. Check the column headers and try again.
            </div>
            <div *ngIf="bulkResult.skipped_reasons?.length" style="margin-top: 8px; border-top: 1px solid rgba(148,163,184,0.25); padding-top: 6px;">
              <div style="font-weight: 700; font-size: 0.8rem; margin-bottom: 4px;">Skipped Duplicates ({{ bulkResult.skipped_reasons.length }}):</div>
              <ul style="margin: 0; padding-left: 18px; max-height: 150px; overflow-y: auto; font-size: 0.8rem; line-height: 1.4; color: var(--text-primary);">
                <li *ngFor="let skipMsg of bulkResult.skipped_reasons">{{ skipMsg }}</li>
              </ul>
            </div>
            <div *ngIf="bulkResult.errors?.length" style="margin-top: 8px; border-top: 1px solid rgba(148,163,184,0.25); padding-top: 6px;">
              <div style="font-weight: 700; font-size: 0.8rem; margin-bottom: 4px;">Failure Reasons ({{ bulkResult.errors.length }}):</div>
              <ul style="margin: 0; padding-left: 18px; max-height: 150px; overflow-y: auto; font-size: 0.8rem; line-height: 1.4; color: var(--text-primary);">
                <li *ngFor="let itemErr of bulkResult.errors">{{ itemErr }}</li>
              </ul>
            </div>
          </div>

          <div class="modal-actions">
            <button type="button" class="btn-secondary" (click)="closed.emit()">Close</button>
            <button type="button" class="btn-primary" [disabled]="!bulkFile || importing" (click)="uploadBulk()">
              {{ importing ? 'Importing...' : 'Import Questions' }}
            </button>
          </div>
        </div>

        <!-- GROUP QUESTIONS LIST TAB -->
        <div class="tab-body" *ngIf="mode === 'list'">
          <div class="field" style="margin-bottom: 10px;">
            <input type="text" [(ngModel)]="groupSearchText" placeholder="Search questions in this group..." />
          </div>

          <div class="q-scroll-list" *ngIf="filteredGroupQuestions.length > 0">
            <div class="q-mini-card" *ngFor="let q of filteredGroupQuestions; let i = index">
              <div class="q-mini-main">
                <strong>{{ i + 1 }}. {{ q.question }}</strong>
                <div class="q-mini-pills">
                  <span class="mini-pill">{{ q.class_name || 'General' }}</span>
                  <span class="mini-pill">{{ q.category || 'General' }}</span>
                  <span class="mini-pill">{{ q.difficulty }}</span>
                </div>
              </div>
              <div class="q-mini-actions">
                <button type="button" class="btn-sm" (click)="editInlineQuestion(q)">Edit</button>
                <button
                  type="button"
                  class="btn-sm danger"
                  *ngIf="confirmDeleteId !== q.question_id"
                  (click)="confirmDeleteId = q.question_id"
                >
                  Delete
                </button>
                <button
                  type="button"
                  class="btn-sm danger"
                  *ngIf="confirmDeleteId === q.question_id"
                  [disabled]="deletingId === q.question_id"
                  (click)="deleteGroupQuestion(q)"
                >
                  {{ deletingId === q.question_id ? '...' : 'Confirm' }}
                </button>
              </div>
            </div>
          </div>

          <div class="empty-inline" *ngIf="filteredGroupQuestions.length === 0">
            No questions assigned to this group yet. Use Single Question or Bulk Import to add some.
          </div>

          <div class="msg-err" *ngIf="err">{{ err }}</div>
          <div class="modal-actions">
            <button type="button" class="btn-secondary" (click)="mode = 'single'">+ Add Single</button>
            <button type="button" class="btn-primary" (click)="closed.emit()">Done</button>
          </div>
        </div>
      </div>
    </div>

    <!-- Checkbox Guide Popup -->
    <div class="guide-backdrop" *ngIf="showCheckboxGuide" (click)="showCheckboxGuide = false">
      <div class="guide-modal" (click)="$event.stopPropagation()">
        <div class="guide-head">
          <h4>Checkbox Guide</h4>
          <button type="button" class="btn-sm" (click)="showCheckboxGuide = false">✕</button>
        </div>
        <p class="guide-intro">
          These two checkboxes control how the question appears to students and what gets sent to the AI for evaluation.
        </p>
        <table class="guide-table">
          <thead>
            <tr>
              <th>#</th>
              <th>Hide Text</th>
              <th>Send Only Text</th>
              <th>Student Sees</th>
              <th>AI Gets</th>
            </tr>
          </thead>
          <tbody>
            <tr><td>1</td><td>☐</td><td>☐</td><td>Text + Image</td><td>Text + Image</td></tr>
            <tr><td>2</td><td>☑</td><td>☐</td><td><strong>Image Only</strong></td><td>Text + Image</td></tr>
            <tr><td>3</td><td>☐</td><td>☑</td><td>Text + Image</td><td><strong>Text Only</strong></td></tr>
            <tr class="hi"><td>4</td><td>☑</td><td>☑</td><td><strong>Image Only</strong></td><td><strong>Text Only</strong></td></tr>
          </tbody>
        </table>
        <div class="guide-tip">
          <strong>Tip:</strong> Whether an image is sent to the AI is controlled ONLY by <code>Send only text to AI</code>. <code>Hide question text from student</code> only affects the student display.
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.74); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 230; }
    .modal-box { width: 100%; max-width: 620px; max-height: 92vh; overflow-y: auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; }
    .modal-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; h3 { margin: 0; } }
    .context-pill { font-size: 0.78rem; font-weight: 600; padding: 4px 10px; border-radius: 999px; background: rgba(59,130,246,0.14); color: var(--accent); }
    .mode-tabs { display: flex; gap: 8px; margin-bottom: 14px; border-bottom: 1px solid var(--border-color); padding-bottom: 10px; }
    .mode-tab { flex: 1; padding: 7px 10px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-secondary); font-weight: 600; font-size: 0.84rem; cursor: pointer; &.active { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .tab-body { display: flex; flex-direction: column; min-height: 360px; }
    .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
    .field { margin-bottom: 12px; label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } input, select, textarea { width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); font-family: inherit; } }
    .req { color: var(--danger); }
    .combo-wrap { position: relative; }
    .combo-list { position: absolute; left: 0; right: 0; top: calc(100% + 4px); max-height: 160px; overflow-y: auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 8px; z-index: 30; box-shadow: 0 10px 24px rgba(0,0,0,0.28); }
    .combo-item { width: 100%; text-align: left; padding: 8px 11px; border: none; background: transparent; color: var(--text-primary); font-size: 0.84rem; cursor: pointer; &:hover { background: rgba(59,130,246,0.12); } &.add { color: var(--accent); font-weight: 600; } }
    .flags-row { display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px; padding: 10px 12px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); }
    .flag-item { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
    .check-row { display: flex; align-items: center; gap: 8px; font-size: 0.84rem; color: var(--text-secondary); cursor: pointer; input { width: auto; } }
    .info-icon-btn { border: none; background: transparent; color: var(--accent); cursor: pointer; padding: 2px; display: inline-flex; align-items: center; }
    .guide-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.78); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 260; }
    .guide-modal { width: 100%; max-width: 520px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 20px; }
    .guide-head { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; h4 { margin: 0; } }
    .guide-intro { font-size: 0.84rem; color: var(--text-secondary); margin: 0 0 12px; }
    .guide-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; margin-bottom: 12px; th, td { padding: 7px 8px; border: 1px solid var(--border-color); text-align: left; } th { background: var(--bg-primary); color: var(--text-secondary); } tr.hi { background: rgba(59,130,246,0.1); } }
    .guide-tip { font-size: 0.8rem; color: var(--text-secondary); padding: 9px 11px; border-radius: 8px; background: var(--bg-primary); border: 1px solid var(--border-color); code { color: var(--accent); } }
    .img-err { margin-top: 6px; font-size: 0.82rem; color: var(--danger); }
    .img-preview { margin-top: 8px; display: flex; align-items: center; gap: 10px; img { width: 128px; height: 72px; object-fit: cover; border-radius: 8px; border: 1px solid var(--border-color); } }
    .hint { font-size: 0.84rem; color: var(--text-secondary); margin: 0 0 14px; line-height: 1.45; code { background: var(--bg-primary); padding: 1px 5px; border-radius: 4px; } }
    .bulk-hint-row { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; margin-bottom: 12px; }
    .dropzone { flex: 1; min-height: 180px; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; padding: 18px; margin-bottom: 12px; border: 1.5px dashed var(--border-color); border-radius: 10px; background: var(--bg-primary); text-align: center; cursor: pointer; &:hover { border-color: var(--accent); } strong { font-size: 0.9rem; color: var(--text-primary); } span { font-size: 0.8rem; color: var(--text-muted); } }
    .msg-err { margin-bottom: 10px; padding: 10px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
    .result-box { margin-bottom: 10px; padding: 10px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.86rem; &.warn { background: rgba(245,158,11,0.14); color: #f59e0b; } &.err { background: rgba(239,68,68,0.14); color: #ef4444; } }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: auto; padding-top: 12px; }
    .q-scroll-list { display: grid; gap: 8px; max-height: 290px; overflow-y: auto; margin-bottom: 10px; padding-right: 4px; }
    .q-mini-card { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 12px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); }
    .q-mini-main { flex: 1; min-width: 0; strong { display: block; font-size: 0.86rem; margin-bottom: 5px; line-height: 1.35; } }
    .q-mini-pills { display: flex; flex-wrap: wrap; gap: 5px; }
    .mini-pill { font-size: 0.72rem; font-weight: 600; padding: 2px 7px; border-radius: 999px; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); }
    .q-mini-actions { display: flex; gap: 6px; flex-shrink: 0; }
    .empty-inline { padding: 24px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-color); border-radius: 10px; font-size: 0.86rem; }
    .btn-primary { padding: 9px 16px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; } }
    .btn-secondary { padding: 9px 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
    .btn-sm { padding: 5px 10px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-primary); font-size: 0.8rem; cursor: pointer; &.danger { color: var(--danger); border-color: rgba(239,68,68,0.35); } }
  `],
})
export class QuestionModalComponent implements OnChanges {
  @Input() open = false;
  @Input() editing: QuestionRow | null = null;
  @Input() questions: QuestionRow[] = [];
  @Input() categories: string[] = [];
  @Input() classes: string[] = [];
  @Input() groups: GroupRow[] = [];
  @Input() lockedGroupId: string | null = null;
  @Input() lockedGroupName: string | null = null;
  @Input() initialMode: 'single' | 'bulk' | 'list' = 'single';
  @Output() closed = new EventEmitter<void>();
  @Output() saved = new EventEmitter<void>();

  private adminService = inject(AdminService);
  private auth = inject(AuthService);

  mode: 'single' | 'bulk' | 'list' = 'single';
  inlineEditing: QuestionRow | null = null;
  groupSearchText = '';
  confirmDeleteId: number | null = null;
  deletingId: number | null = null;
  qText = '';
  category = 'General';
  className = 'General';
  difficulty: 'Easy' | 'Medium' | 'Hard' = 'Medium';
  keywords = '';
  selectedGroupId: string | null = null;
  selectedGroupName: string | null = null;
  groupSearch = '';

  selectedImage: File | null = null;
  imagePreviewUrl = '';
  imageErr = '';
  clearExistingImage = false;
  hideFromStudent = false;
  sendTextOnlyToAi = false;

  showGroupList = false;
  showClassList = false;
  showCatList = false;
  showCheckboxGuide = false;

  bulkFile: File | null = null;
  bulkResult: any = null;
  saving = false;
  importing = false;
  err = '';

  get activeEditing(): QuestionRow | null {
    return this.editing || this.inlineEditing;
  }

  get bulkSkippedCount(): number {
    if (!this.bulkResult) return 0;
    return this.bulkResult.skipped ?? (this.bulkResult.skipped_reasons?.length || 0);
  }

  get bulkFailedCount(): number {
    if (!this.bulkResult) return 0;
    return this.bulkResult.failed ?? (this.bulkResult.errors?.length || 0);
  }

  get bulkTotalCount(): number {
    if (!this.bulkResult) return 0;
    return this.bulkResult.total ?? ((this.bulkResult.created || 0) + this.bulkSkippedCount + this.bulkFailedCount);
  }

  get groupQuestions(): QuestionRow[] {
    if (!this.lockedGroupId) return [];
    return this.questions.filter((q) => q.group_id === this.lockedGroupId);
  }

  get filteredGroupQuestions(): QuestionRow[] {
    const qLower = this.groupSearchText.trim().toLowerCase();
    const list = this.groupQuestions;
    if (!qLower) return list;
    return list.filter((q) =>
      `${q.question} ${q.category || ''} ${q.class_name || ''} ${(q.keywords || []).join(' ')}`
        .toLowerCase()
        .includes(qLower)
    );
  }

  private loadIntoForm(row: QuestionRow): void {
    this.qText = row.question;
    this.category = row.category || 'General';
    this.className = row.class_name || 'General';
    this.difficulty = row.difficulty || 'Medium';
    this.keywords = (row.keywords || []).join(', ');
    this.selectedGroupId = row.group_id || this.lockedGroupId || null;
    this.selectedGroupName = row.group_name || this.lockedGroupName || null;
    this.groupSearch = this.selectedGroupName || '';
    this.hideFromStudent = Boolean(row.hide_from_student);
    this.sendTextOnlyToAi = Boolean(row.send_text_only_to_ai);
    this.imagePreviewUrl = row.image_url ? this.auth.mediaUrl(row.image_url) : '';
  }

  ngOnChanges(): void {
    if (!this.open) return;
    this.err = '';
    this.imageErr = '';
    this.bulkResult = null;
    this.bulkFile = null;
    this.selectedImage = null;
    this.clearExistingImage = false;
    this.inlineEditing = null;
    this.confirmDeleteId = null;
    this.groupSearchText = '';

    if (this.editing) {
      this.mode = 'single';
      this.loadIntoForm(this.editing);
    } else {
      this.mode = this.initialMode || 'single';
      this.qText = '';
      this.category = 'General';
      this.className = 'General';
      this.difficulty = 'Medium';
      this.keywords = '';
      this.selectedGroupId = this.lockedGroupId;
      this.selectedGroupName = this.lockedGroupName;
      this.groupSearch = this.lockedGroupName || '';
      this.hideFromStudent = false;
      this.sendTextOnlyToAi = false;
      this.imagePreviewUrl = '';
    }
  }

  get filteredGroups(): GroupRow[] {
    const q = this.groupSearch.trim().toLowerCase();
    return q ? this.groups.filter((g) => g.name.toLowerCase().includes(q)) : this.groups;
  }

  get filteredClasses(): string[] {
    const q = this.className.trim().toLowerCase();
    const list = Array.from(new Set(['General', ...this.classes]));
    return q ? list.filter((c) => c.toLowerCase().includes(q)) : list;
  }

  get filteredCategories(): string[] {
    const q = this.category.trim().toLowerCase();
    const list = Array.from(new Set(['General', ...this.categories]));
    return q ? list.filter((c) => c.toLowerCase().includes(q)) : list;
  }

  onGroupInput(): void {
    if (!this.groupSearch.trim()) {
      this.selectedGroupId = null;
      this.selectedGroupName = null;
    }
  }

  selectGroup(g: GroupRow | null): void {
    this.selectedGroupId = g ? g.group_id : null;
    this.selectedGroupName = g ? g.name : null;
    this.groupSearch = g ? g.name : '';
    this.showGroupList = false;
  }

  closeSoon(which: 'group' | 'class' | 'cat'): void {
    setTimeout(() => {
      if (which === 'group') this.showGroupList = false;
      if (which === 'class') this.showClassList = false;
      if (which === 'cat') this.showCatList = false;
    }, 150);
  }

  onImageSelected(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    this.imageErr = '';
    if (!file) return;

    const allowed = ['image/jpeg', 'image/jpg', 'image/png'];
    if (!allowed.includes(file.type)) {
      this.imageErr = 'Only JPG and PNG images are allowed.';
      input.value = '';
      return;
    }
    if (file.size > 1 * 1024 * 1024) {
      this.imageErr = `Image exceeds 1 MB limit (${(file.size / (1024 * 1024)).toFixed(2)} MB).`;
      input.value = '';
      return;
    }

    const reader = new FileReader();
    reader.onload = (e: any) => {
      const img = new Image();
      img.onload = () => {
        const ratio = img.naturalWidth / img.naturalHeight;
        if (Math.abs(ratio - 16 / 9) > 0.1) {
          this.imageErr = `Image ratio must be ~16:9 (yours is ${img.naturalWidth}x${img.naturalHeight}).`;
          input.value = '';
        } else {
          this.selectedImage = file;
          this.imagePreviewUrl = e.target.result;
          this.clearExistingImage = false;
        }
      };
      img.src = e.target.result;
    };
    reader.readAsDataURL(file);
  }

  removeImage(): void {
    this.selectedImage = null;
    this.imagePreviewUrl = '';
    this.imageErr = '';
    this.clearExistingImage = true;
    this.hideFromStudent = false;
    this.sendTextOnlyToAi = false;
  }

  async submitSingle(): Promise<void> {
    this.err = '';
    if (this.qText.trim().length < 5) {
      this.err = 'Question text must be at least 5 characters.';
      return;
    }
    if (this.hideFromStudent && !this.imagePreviewUrl && !this.selectedImage) {
      this.err = 'Hide question text from student requires an image.';
      return;
    }

    const fd = new FormData();
    fd.append('question', this.qText.trim());
    fd.append('category', this.category.trim() || 'General');
    fd.append('difficulty', this.difficulty);
    fd.append('class_name', this.className.trim() || 'General');
    fd.append('group_id', this.lockedGroupId || this.selectedGroupId || '');
    fd.append('keywords', this.keywords);
    fd.append('hide_from_student', String(this.hideFromStudent));
    fd.append('send_text_only_to_ai', String(this.sendTextOnlyToAi));
    if (this.activeEditing) fd.append('clear_image', String(this.clearExistingImage));
    if (this.selectedImage) fd.append('image', this.selectedImage);

    this.saving = true;
    try {
      if (this.activeEditing) {
        await this.adminService.updateQuestion(this.activeEditing.question_id, fd);
      } else {
        await this.adminService.createQuestion(fd);
      }
      this.saved.emit();
      if (this.inlineEditing) {
        this.inlineEditing = null;
        this.mode = 'list';
      } else {
        this.closed.emit();
      }
    } catch (e: any) {
      this.err = e?.error?.detail?.[0]?.msg || e?.error?.detail || 'Could not save question.';
    } finally {
      this.saving = false;
    }
  }

  async downloadTemplate(): Promise<void> {
    const blob = await this.adminService.downloadBulkTemplate('questions');
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'questions_import_template.xlsx';
    a.click();
    URL.revokeObjectURL(url);
  }

  onBulkFile(e: Event): void {
    this.bulkFile = (e.target as HTMLInputElement).files?.[0] || null;
    this.bulkResult = null;
    this.err = '';
  }

  async uploadBulk(): Promise<void> {
    if (!this.bulkFile) return;
    this.err = '';
    this.importing = true;
    try {
      const targetGid = this.lockedGroupId || this.selectedGroupId;
      this.bulkResult = await this.adminService.bulkImportQuestions(this.bulkFile, targetGid);
      this.saved.emit();
    } catch (e: any) {
      this.err = e?.error?.detail || 'Bulk import failed.';
    } finally {
      this.importing = false;
    }
  }

  cancelSingle(): void {
    if (this.inlineEditing) {
      this.inlineEditing = null;
      this.err = '';
      this.imageErr = '';
      this.mode = 'list';
      return;
    }
    this.closed.emit();
  }

  editInlineQuestion(q: QuestionRow): void {
    this.err = '';
    this.imageErr = '';
    this.selectedImage = null;
    this.clearExistingImage = false;
    this.inlineEditing = q;
    this.loadIntoForm(q);
    this.mode = 'single';
  }

  async deleteGroupQuestion(q: QuestionRow): Promise<void> {
    this.err = '';
    this.deletingId = q.question_id;
    try {
      await this.adminService.deleteQuestion(q.question_id);
      this.confirmDeleteId = null;
      this.saved.emit();
    } catch (e: any) {
      this.err = e?.error?.detail || 'Could not delete question.';
    } finally {
      this.deletingId = null;
    }
  }
}
