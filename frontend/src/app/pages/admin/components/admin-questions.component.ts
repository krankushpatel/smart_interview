import { Component, EventEmitter, Input, OnChanges, OnInit, Output, SimpleChanges, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, GroupRow, QuestionRow } from '../../../services/admin.service';
import { AuthService } from '../../../services/auth.service';
import { ConfirmDeleteModalComponent } from './confirm-delete-modal.component';
import { QuestionModalComponent } from './question-modal.component';
import { ResetFilterButtonComponent } from './reset-filter-button.component';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';
import { environment } from '../../../../environments/environment';

@Component({
  selector: 'app-admin-questions',
  standalone: true,
  imports: [CommonModule, FormsModule, ConfirmDeleteModalComponent, QuestionModalComponent, ResetFilterButtonComponent, UiSelectComponent],
  template: `
    <div class="panel filter-panel">
      <div class="panel-top">
        <input
          type="text"
          class="search-box"
          [(ngModel)]="searchText"
          (ngModelChange)="onFilterChange()"
          placeholder="Search questions or keywords..."
        />
        <app-ui-select
          class="filter-select"
          *ngIf="!lockedGroupId"
          [(ngModel)]="filterGroup"
          (ngModelChange)="onFilterChange()"
          [options]="groups"
          optionValueKey="group_id"
          optionLabelKey="name"
          [prefixOptions]="groupPrefixOptions"
          placeholder="All Groups & Org-Wide"
        ></app-ui-select>
        <app-ui-select
          class="filter-select"
          [(ngModel)]="filterClass"
          (ngModelChange)="onFilterChange()"
          [options]="classes"
          [prefixOptions]="classPrefixOptions"
          placeholder="All Classes / Subjects"
        ></app-ui-select>
        <app-ui-select
          class="filter-select"
          [(ngModel)]="filterCategory"
          (ngModelChange)="onFilterChange()"
          [options]="categories"
          [prefixOptions]="categoryPrefixOptions"
          placeholder="All Categories"
        ></app-ui-select>
        <app-ui-select
          class="filter-select"
          [(ngModel)]="filterDifficulty"
          (ngModelChange)="onFilterChange()"
          [options]="difficultyOptions"
          placeholder="All Difficulties"
        ></app-ui-select>
        <app-reset-filter-button *ngIf="hasActiveFilters" (resetClicked)="resetFilters()"></app-reset-filter-button>
        <button type="button" class="btn-primary" (click)="openAdd()">+ Add Question</button>
      </div>
      <div class="scope-bar" *ngIf="lockedGroupId">
        <span>Showing <strong>{{ filtered.length }}</strong> question{{ filtered.length === 1 ? '' : 's' }} for <strong>{{ lockedGroupName || lockedGroupId }}</strong></span>
        <label class="scope-check">
          <input type="checkbox" [(ngModel)]="includeOrgWideInGroup" (ngModelChange)="onFilterChange()" />
          <span>Also include Org-Wide questions</span>
        </label>
      </div>
      <div class="tags-bar" *ngIf="!lockedGroupId">
        <div class="inline-add">
          <input type="text" [(ngModel)]="newCategory" placeholder="New category..." />
          <button type="button" class="btn-sm" (click)="addCategory()">Add Category</button>
        </div>
        <div class="inline-add">
          <input type="text" [(ngModel)]="newClass" placeholder="New class/subject..." />
          <button type="button" class="btn-sm" (click)="addClass()">Add Class</button>
        </div>
      </div>
    </div>

    <div class="panel list-panel">
      <div *ngIf="filtered.length === 0" class="empty-state">
        <p class="empty-msg">
          {{
            hasActiveFilters
              ? 'No questions match your filters.'
              : lockedGroupId
                ? 'No questions assigned to this group yet. Click "+ Add Question" to add or bulk import questions.'
                : 'No questions added yet. Click "+ Add Question" to create your first question.'
          }}
        </p>
        <app-reset-filter-button
          *ngIf="hasActiveFilters"
          class="empty-reset-btn"
          (resetClicked)="resetFilters()"
        ></app-reset-filter-button>
      </div>
      <ng-container *ngIf="filtered.length > 0">
        <div class="pagination-bar">
          <div class="page-left">
            <label class="sel-all-check">
              <input
                type="checkbox"
                [checked]="allPagedSelected"
                [indeterminate]="somePagedSelected && !allPagedSelected"
                (change)="toggleSelectAllOnPage()"
              />
              <span>Select All</span>
            </label>
            <span class="page-summary">
              Showing <strong>{{ rangeStart }}-{{ rangeEnd }}</strong> of <strong>{{ filtered.length }}</strong> questions
            </span>
          </div>
          <div class="page-controls">
            <label class="page-size-wrap">
              <span>Per page:</span>
              <app-ui-select
                class="page-size-select"
                [compact]="true"
                [options]="pageSizeOptions"
                [ngModel]="pageSize"
                (ngModelChange)="onPageSizeChange($event)"
                ariaLabel="Questions per page"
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

        <div class="bulk-bar" *ngIf="selectedQuestionIds.size > 0">
          <span>{{ selectedQuestionIds.size }} selected</span>
          <button type="button" class="btn-sm danger-solid" (click)="askBulkDelete()">
            Delete Selected
          </button>
          <button type="button" class="btn-sm" (click)="selectedQuestionIds.clear()">Clear</button>
        </div>

        <div class="msg-err" *ngIf="deleteErr">{{ deleteErr }}</div>

        <div class="list-grid">
          <div
            class="item-card"
            *ngFor="let q of pagedQuestions; let i = index"
            [class.selected]="selectedQuestionIds.has(q.question_id)"
          >
            <label class="sel-check">
              <input
                type="checkbox"
                [checked]="selectedQuestionIds.has(q.question_id)"
                (change)="toggleSelect(q.question_id)"
                [attr.aria-label]="'Select question ' + q.question_id"
              />
            </label>
            <div class="item-main">
              <div class="title-row">
                <strong>{{ (safePage - 1) * pageSize + i + 1 }}. {{ q.question }}</strong>
              </div>
              <div class="meta-pills">
                <span class="pill" [class.group]="q.group_id">{{ q.group_name ? 'Group: ' + q.group_name : 'Org-Wide' }}</span>
                <span class="pill">{{ q.class_name || 'General' }}</span>
                <span class="pill">{{ q.category || 'General' }}</span>
                <span class="pill">{{ q.difficulty }}</span>
              </div>
            </div>
            <div class="item-actions">
              <button type="button" class="btn-sm primary" *ngIf="q.image_url" (click)="openImagePreview(q.image_url!)">Image</button>
              <button type="button" class="btn-sm" (click)="openEdit(q)">Edit</button>
            </div>
          </div>
        </div>

        <div class="pagination-bar bottom" *ngIf="totalPages > 1">
          <span class="page-summary">Page <strong>{{ safePage }}</strong> of <strong>{{ totalPages }}</strong></span>
          <div class="page-btns">
            <button type="button" class="btn-sm" [disabled]="safePage <= 1" (click)="goToPage(safePage - 1)">Prev</button>
            <button type="button" class="btn-sm" [disabled]="safePage >= totalPages" (click)="goToPage(safePage + 1)">Next</button>
          </div>
        </div>
      </ng-container>
    </div>

    <app-question-modal
      [open]="showModal"
      [editing]="editingQuestion"
      [lockedGroupId]="lockedGroupId"
      [lockedGroupName]="lockedGroupName"
      [categories]="categories"
      [classes]="classes"
      [groups]="groups"
      (closed)="showModal = false"
      (saved)="changed.emit()"
    ></app-question-modal>

    <app-confirm-delete-modal
      [open]="confirmDeleteOpen"
      title="Delete Selected Questions"
      [message]="deleteConfirmMessage"
      confirmLabel="Delete Selected"
      [busy]="deletingBusy"
      (cancelled)="cancelDelete()"
      (confirmed)="confirmDelete()"
    ></app-confirm-delete-modal>

    <!-- Image Preview Lightbox -->
    <div class="img-modal-backdrop" *ngIf="previewImageUrl" (click)="previewImageUrl = null">
      <div class="img-modal-box" (click)="$event.stopPropagation()">
        <button type="button" class="img-modal-close" (click)="previewImageUrl = null" title="Close">✕</button>
        <img [src]="previewImageUrl" alt="Question Image Preview" />
      </div>
    </div>
  `,
  styles: [`
    :host { display: flex; flex-direction: column; gap: 14px; }
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px 20px; }
    .panel-top { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    .filter-select { flex: 1; min-width: 150px; }
    .search-box { flex: 1.4; min-width: 200px; padding: 9px 10px; border-radius: 10px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); }
    .scope-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border-color); font-size: 0.85rem; color: var(--text-secondary); }
    .scope-check { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; font-weight: 600; input { width: auto; } }
    .tags-bar { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 12px; }
    .inline-add { display: flex; gap: 8px; input { padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .list-grid { display: grid; gap: 10px; }
    .bulk-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 10px 14px; margin-bottom: 12px; border-radius: 10px; background: rgba(59,130,246,0.1); border: 1px solid rgba(59,130,246,0.3); font-size: 0.88rem; font-weight: 600; }
    .msg-err { margin-bottom: 12px; padding: 10px 12px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
    .item-card { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); transition: border-color 0.15s, background-color 0.15s; &.selected { border-color: var(--accent); background: rgba(59,130,246,0.06); } }
    .sel-check, .sel-all-check { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
    .sel-all-check { font-weight: 600; color: var(--text-primary); }
    .page-left { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 14px; }
    .item-main { flex: 1; min-width: 220px; strong { display: block; margin-bottom: 6px; } }
    .meta-pills { display: flex; flex-wrap: wrap; gap: 6px; }
    .pill { font-size: 0.74rem; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); &.group { background: rgba(59,130,246,0.14); border-color: rgba(59,130,246,0.35); color: var(--accent); } }
    .item-actions { display: flex; gap: 8px; }
    .btn-primary { padding: 10px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &.danger { border-color: rgba(239,68,68,0.35); color: var(--danger); } &.danger-solid { background: var(--danger); border-color: var(--danger); color: #fff; } &:disabled { opacity: 0.45; cursor: not-allowed; } }
    .pagination-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; padding-bottom: 10px; border-bottom: 1px solid var(--border-color); font-size: 0.85rem; color: var(--text-secondary); flex-shrink: 0; &.bottom { margin-bottom: 0; margin-top: 12px; padding-bottom: 0; padding-top: 10px; border-bottom: none; border-top: 1px solid var(--border-color); } }
    .page-controls { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
    .page-size-wrap { display: inline-flex; align-items: center; gap: 6px; font-weight: 600; }
    .page-size-select { width: 76px; }
    .page-btns { display: inline-flex; align-items: center; flex-wrap: wrap; gap: 6px; }
    .page-ellipsis { padding: 0 4px; color: var(--text-muted); }
    .empty-state { padding: 26px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-color); border-radius: 10px; }
    .empty-msg { margin: 0; }
    .empty-reset-btn { margin-top: 12px; }
    .img-modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.82); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 260; }
    .img-modal-box { position: relative; max-width: 780px; width: 100%; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 12px; padding: 12px; img { width: 100%; max-height: 80vh; object-fit: contain; border-radius: 8px; display: block; } }
    .img-modal-close { position: absolute; top: 10px; right: 10px; width: 30px; height: 30px; border: none; border-radius: 50%; background: rgba(2,6,23,0.75); color: #fff; font-weight: 700; cursor: pointer; }
  `],
})
export class AdminQuestionsComponent implements OnInit, OnChanges {
  @Input() questions: QuestionRow[] = [];
  @Input() categories: string[] = [];
  @Input() classes: string[] = [];
  @Input() lockedGroupId: string | null = null;
  @Input() lockedGroupName: string | null = null;
  @Output() changed = new EventEmitter<void>();

  private adminService = inject(AdminService);
  private auth = inject(AuthService);
  apiUrl = environment.apiUrl;

  groups: GroupRow[] = [];
  readonly groupPrefixOptions: UiSelectOption[] = [
    { value: '', label: 'All Groups & Org-Wide' },
    { value: '__org__', label: 'Org-Wide Only' },
  ];
  readonly classPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Classes / Subjects' }];
  readonly categoryPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Categories' }];
  readonly difficultyOptions: UiSelectOption[] = [
    { value: '', label: 'All Difficulties' },
    { value: 'Easy', label: 'Easy' },
    { value: 'Medium', label: 'Medium' },
    { value: 'Hard', label: 'Hard' },
  ];
  readonly pageSizeOptions: number[] = [50, 100, 200];
  searchText = '';
  includeOrgWideInGroup = false;
  filterGroup = '';
  filterClass = '';
  filterCategory = '';
  filterDifficulty = '';
  newCategory = '';
  newClass = '';
  pageSize = 50;
  currentPage = 1;

  showModal = false;
  editingQuestion: QuestionRow | null = null;
  previewImageUrl: string | null = null;
  confirmDeleteOpen = false;
  deletingBusy = false;
  deleteErr = '';
  selectedQuestionIds = new Set<number>();

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['questions'] && this.selectedQuestionIds.size > 0) {
      const validIds = new Set(this.questions.map((q) => q.question_id));
      for (const id of Array.from(this.selectedQuestionIds)) {
        if (!validIds.has(id)) {
          this.selectedQuestionIds.delete(id);
        }
      }
    }
  }

  async ngOnInit(): Promise<void> {
    try {
      const res = await this.adminService.getGroups();
      this.groups = res.groups || [];
    } catch {
      this.groups = [];
    }
  }

  get filtered(): QuestionRow[] {
    const qLower = this.searchText.trim().toLowerCase();
    return this.questions.filter((q) => {
      if (this.lockedGroupId) {
        if (this.includeOrgWideInGroup) {
          if (q.group_id && q.group_id !== this.lockedGroupId) return false;
        } else {
          if (q.group_id !== this.lockedGroupId) return false;
        }
      } else {
        if (this.filterGroup === '__org__' && q.group_id) return false;
        if (this.filterGroup && this.filterGroup !== '__org__' && q.group_id !== this.filterGroup) return false;
      }
      if (this.filterClass && (q.class_name || 'General') !== this.filterClass) return false;
      if (this.filterCategory && q.category !== this.filterCategory) return false;
      if (this.filterDifficulty && q.difficulty !== this.filterDifficulty) return false;
      if (qLower) {
        const hay = `${q.question} ${q.category || ''} ${q.class_name || ''} ${(q.keywords || []).join(' ')}`.toLowerCase();
        if (!hay.includes(qLower)) return false;
      }
      return true;
    });
  }

  get totalPages(): number {
    return Math.max(1, Math.ceil(this.filtered.length / this.pageSize));
  }

  get safePage(): number {
    return Math.min(Math.max(1, this.currentPage), this.totalPages);
  }

  get rangeStart(): number {
    if (this.filtered.length === 0) return 0;
    return (this.safePage - 1) * this.pageSize + 1;
  }

  get rangeEnd(): number {
    return Math.min(this.safePage * this.pageSize, this.filtered.length);
  }

  get pagedQuestions(): QuestionRow[] {
    const start = (this.safePage - 1) * this.pageSize;
    return this.filtered.slice(start, start + this.pageSize);
  }

  get pageButtons(): number[] {
    const total = this.totalPages;
    const current = this.safePage;
    if (total <= 7) {
      return Array.from({ length: total }, (_, idx) => idx + 1);
    }
    const pages: number[] = [1];
    const start = Math.max(2, current - 1);
    const end = Math.min(total - 1, current + 1);
    if (start > 2) pages.push(-1);
    for (let p = start; p <= end; p++) pages.push(p);
    if (end < total - 1) pages.push(-1);
    pages.push(total);
    return pages;
  }

  get hasActiveFilters(): boolean {
    const groupFilterActive = this.lockedGroupId
      ? this.includeOrgWideInGroup
      : Boolean(this.filterGroup);
    return Boolean(
      this.searchText.trim() ||
      groupFilterActive ||
      this.filterClass ||
      this.filterCategory ||
      this.filterDifficulty
    );
  }

  onFilterChange(): void {
    this.currentPage = 1;
  }

  resetFilters(): void {
    this.searchText = '';
    this.filterGroup = '';
    this.includeOrgWideInGroup = false;
    this.filterClass = '';
    this.filterCategory = '';
    this.filterDifficulty = '';
    this.currentPage = 1;
  }

  onPageSizeChange(size: number): void {
    this.pageSize = Number(size) || 50;
    this.currentPage = 1;
  }

  goToPage(page: number): void {
    this.currentPage = Math.min(Math.max(1, page), this.totalPages);
  }

  openAdd(): void {
    this.editingQuestion = null;
    this.showModal = true;
  }

  openEdit(q: QuestionRow): void {
    this.editingQuestion = q;
    this.showModal = true;
  }

  openImagePreview(imagePath: string): void {
    this.previewImageUrl = this.auth.mediaUrl(imagePath);
  }

  get allPagedSelected(): boolean {
    return this.pagedQuestions.length > 0 && this.pagedQuestions.every((q) => this.selectedQuestionIds.has(q.question_id));
  }

  get somePagedSelected(): boolean {
    return this.pagedQuestions.some((q) => this.selectedQuestionIds.has(q.question_id));
  }

  get deleteConfirmMessage(): string {
    const count = this.selectedQuestionIds.size;
    return `Delete ${count} selected question${count === 1 ? '' : 's'}? This action cannot be undone.`;
  }

  toggleSelect(questionId: number): void {
    this.deleteErr = '';
    if (this.selectedQuestionIds.has(questionId)) {
      this.selectedQuestionIds.delete(questionId);
    } else {
      this.selectedQuestionIds.add(questionId);
    }
  }

  toggleSelectAllOnPage(): void {
    this.deleteErr = '';
    if (this.allPagedSelected) {
      for (const q of this.pagedQuestions) {
        this.selectedQuestionIds.delete(q.question_id);
      }
    } else {
      for (const q of this.pagedQuestions) {
        this.selectedQuestionIds.add(q.question_id);
      }
    }
  }

  askBulkDelete(): void {
    if (this.selectedQuestionIds.size === 0) return;
    this.deleteErr = '';
    this.confirmDeleteOpen = true;
  }

  cancelDelete(): void {
    this.confirmDeleteOpen = false;
  }

  async confirmDelete(): Promise<void> {
    const ids = Array.from(this.selectedQuestionIds);
    if (ids.length === 0) return;
    this.deletingBusy = true;
    this.deleteErr = '';
    let failedCount = 0;
    let deletedCount = 0;
    try {
      const batchSize = 8;
      for (let i = 0; i < ids.length; i += batchSize) {
        const chunk = ids.slice(i, i + batchSize);
        const results = await Promise.allSettled(
          chunk.map((id) => this.adminService.deleteQuestion(id))
        );
        results.forEach((res, idx) => {
          if (res.status === 'fulfilled') {
            this.selectedQuestionIds.delete(chunk[idx]);
            deletedCount++;
          } else {
            failedCount++;
          }
        });
      }
      this.confirmDeleteOpen = false;
      if (failedCount > 0) {
        this.deleteErr = `Deleted ${deletedCount} question(s), but ${failedCount} could not be deleted.`;
      }
      if (deletedCount > 0) {
        this.changed.emit();
      }
    } finally {
      this.deletingBusy = false;
    }
  }

  async addCategory(): Promise<void> {
    if (!this.newCategory.trim()) return;
    await this.adminService.addCategory(this.newCategory.trim());
    this.newCategory = '';
    this.changed.emit();
  }

  async addClass(): Promise<void> {
    if (!this.newClass.trim()) return;
    await this.adminService.addClass(this.newClass.trim());
    this.newClass = '';
    this.changed.emit();
  }
}
