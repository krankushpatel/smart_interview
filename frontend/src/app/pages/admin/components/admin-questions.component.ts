import { Component, EventEmitter, Input, OnInit, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, GroupRow, QuestionRow } from '../../../services/admin.service';
import { ConfirmDeleteModalComponent } from './confirm-delete-modal.component';
import { QuestionModalComponent } from './question-modal.component';
import { environment } from '../../../../environments/environment';

@Component({
  selector: 'app-admin-questions',
  standalone: true,
  imports: [CommonModule, FormsModule, ConfirmDeleteModalComponent, QuestionModalComponent],
  template: `
    <div class="panel" style="margin-bottom: 16px;">
      <div class="panel-top">
        <input
          type="text"
          class="filter-select search-box"
          [(ngModel)]="searchText"
          placeholder="Search questions or keywords..."
        />
        <select class="filter-select" *ngIf="!lockedGroupId" [(ngModel)]="filterGroup">
          <option value="">All Groups &amp; Org-Wide</option>
          <option value="__org__">Org-Wide Only</option>
          <option *ngFor="let g of groups" [value]="g.group_id">{{ g.name }}</option>
        </select>
        <select class="filter-select" [(ngModel)]="filterClass">
          <option value="">All Classes / Subjects</option>
          <option *ngFor="let cl of classes" [value]="cl">{{ cl }}</option>
        </select>
        <select class="filter-select" [(ngModel)]="filterCategory">
          <option value="">All Categories</option>
          <option *ngFor="let c of categories" [value]="c">{{ c }}</option>
        </select>
        <select class="filter-select" [(ngModel)]="filterDifficulty">
          <option value="">All Difficulties</option>
          <option value="Easy">Easy</option>
          <option value="Medium">Medium</option>
          <option value="Hard">Hard</option>
        </select>
        <button type="button" class="btn-primary" (click)="openAdd()">+ Add Question</button>
      </div>
      <div class="scope-bar" *ngIf="lockedGroupId">
        <span>Showing <strong>{{ filtered.length }}</strong> question{{ filtered.length === 1 ? '' : 's' }} for <strong>{{ lockedGroupName || lockedGroupId }}</strong></span>
        <label class="scope-check">
          <input type="checkbox" [(ngModel)]="includeOrgWideInGroup" />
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

    <div class="panel">
      <div *ngIf="filtered.length === 0" class="empty-state">
        {{ lockedGroupId ? 'No questions assigned to this group yet. Click "+ Add Question" to add or bulk import questions.' : 'No questions match your filters.' }}
      </div>
      <div class="list-grid" *ngIf="filtered.length > 0">
        <div class="item-card" *ngFor="let q of filtered; let i = index">
          <div class="item-main">
            <div class="title-row">
              <strong>{{ i + 1 }}. {{ q.question }}</strong>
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
            <button type="button" class="btn-sm danger" (click)="askDelete(q)">Delete</button>
          </div>
        </div>
      </div>
    </div>

    <app-question-modal
      [open]="showModal"
      [editing]="editingQuestion"
      [lockedGroupId]="lockedGroupId"
      [lockedGroupName]="lockedGroupName"
      [questions]="questions"
      [categories]="categories"
      [classes]="classes"
      [groups]="groups"
      (closed)="showModal = false"
      (saved)="changed.emit()"
    ></app-question-modal>

    <app-confirm-delete-modal
      [open]="confirmDeleteOpen"
      title="Delete Question"
      [message]="'Delete Question #' + (deletingQuestion?.question_id || '') + '? This action cannot be undone.'"
      [busy]="deletingBusy"
      (cancelled)="confirmDeleteOpen = false"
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
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 20px; }
    .panel-top { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
    .filter-select { flex: 1; min-width: 150px; padding: 9px 10px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); }
    .search-box { flex: 1.4; min-width: 200px; }
    .scope-bar { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--border-color); font-size: 0.85rem; color: var(--text-secondary); }
    .scope-check { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; font-weight: 600; input { width: auto; } }
    .tags-bar { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 14px; }
    .inline-add { display: flex; gap: 8px; input { padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .list-grid { display: grid; gap: 10px; }
    .item-card { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); }
    .item-main { flex: 1; min-width: 220px; strong { display: block; margin-bottom: 6px; } }
    .meta-pills { display: flex; flex-wrap: wrap; gap: 6px; }
    .pill { font-size: 0.74rem; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); &.group { background: rgba(59,130,246,0.14); border-color: rgba(59,130,246,0.35); color: var(--accent); } }
    .item-actions { display: flex; gap: 8px; }
    .btn-primary { padding: 10px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &.danger { border-color: rgba(239,68,68,0.35); color: var(--danger); } }
    .empty-state { padding: 26px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-color); border-radius: 10px; }
    .img-modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.82); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 260; }
    .img-modal-box { position: relative; max-width: 780px; width: 100%; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 12px; padding: 12px; img { width: 100%; max-height: 80vh; object-fit: contain; border-radius: 8px; display: block; } }
    .img-modal-close { position: absolute; top: 10px; right: 10px; width: 30px; height: 30px; border: none; border-radius: 50%; background: rgba(2,6,23,0.75); color: #fff; font-weight: 700; cursor: pointer; }
  `],
})
export class AdminQuestionsComponent implements OnInit {
  @Input() questions: QuestionRow[] = [];
  @Input() categories: string[] = [];
  @Input() classes: string[] = [];
  @Input() lockedGroupId: string | null = null;
  @Input() lockedGroupName: string | null = null;
  @Output() changed = new EventEmitter<void>();

  private adminService = inject(AdminService);
  apiUrl = environment.apiUrl;

  groups: GroupRow[] = [];
  searchText = '';
  includeOrgWideInGroup = false;
  filterGroup = '';
  filterClass = '';
  filterCategory = '';
  filterDifficulty = '';
  newCategory = '';
  newClass = '';

  showModal = false;
  editingQuestion: QuestionRow | null = null;
  previewImageUrl: string | null = null;
  confirmDeleteOpen = false;
  deletingQuestion: QuestionRow | null = null;
  deletingBusy = false;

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

  openAdd(): void {
    this.editingQuestion = null;
    this.showModal = true;
  }

  openEdit(q: QuestionRow): void {
    this.editingQuestion = q;
    this.showModal = true;
  }

  openImagePreview(imagePath: string): void {
    this.previewImageUrl = `${this.apiUrl}${imagePath}`;
  }

  askDelete(q: QuestionRow): void {
    this.deletingQuestion = q;
    this.confirmDeleteOpen = true;
  }

  async confirmDelete(): Promise<void> {
    if (!this.deletingQuestion) return;
    this.deletingBusy = true;
    try {
      await this.adminService.deleteQuestion(this.deletingQuestion.question_id);
      this.confirmDeleteOpen = false;
      this.deletingQuestion = null;
      this.changed.emit();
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
