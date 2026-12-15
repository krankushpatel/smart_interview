import { Component, EventEmitter, OnInit, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService } from '../../../services/admin.service';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';

@Component({
  selector: 'app-admin-bulk-import',
  standalone: true,
  imports: [CommonModule, FormsModule, UiSelectComponent],
  template: `
    <div class="import-grid">
      <div class="panel">
        <div class="panel-head">
          <h3>Bulk Import Students (Excel / CSV)</h3>
          <button type="button" class="btn-sm" (click)="downloadTemplate('students')">
            Download Template (.xlsx)
          </button>
        </div>
        <p class="sub">Columns: <code>name, email</code></p>
        <label class="file-picker">
          <input type="file" class="file-input-hidden" accept=".csv,.xlsx" (change)="onStudentFile($event)" />
          <span class="file-btn">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
              <polyline points="17 8 12 3 7 8"></polyline>
              <line x1="12" y1="3" x2="12" y2="15"></line>
            </svg>
            <span>Choose File</span>
          </span>
          <span class="file-name" [class.has-file]="!!studentFile">{{ studentFile?.name || 'No file chosen' }}</span>
          <span class="file-type-pill">Excel or CSV</span>
        </label>
        <button type="button" class="btn-primary" (click)="uploadStudents()" [disabled]="!studentFile || importingStudents">
          {{ importingStudents ? 'Importing...' : 'Import Students' }}
        </button>
        <div class="result-box err" *ngIf="studentError">{{ studentError }}</div>
        <div
          class="result-box"
          *ngIf="studentResult"
          [class.warn]="(studentResult.skipped || 0) > 0 && (studentResult.created || 0) > 0"
          [class.err]="(studentResult.created || 0) === 0"
        >
          <div class="result-summary">
            Created: <strong>{{ studentResult.created }}</strong>
            &middot; Skipped / Failed: <strong>{{ studentResult.skipped || 0 }}</strong>
          </div>
          <ul class="error-list" *ngIf="studentResult.errors?.length">
            <li *ngFor="let err of studentResult.errors">{{ err }}</li>
          </ul>
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h3>Bulk Import Questions (Excel / CSV)</h3>
          <button type="button" class="btn-sm" (click)="downloadTemplate('questions')">
            Download Template (.xlsx)
          </button>
        </div>
        <p class="sub">
          Columns: <code>question, category, difficulty, class_name, keywords</code>. Duplicate questions across the organization are skipped automatically.
        </p>
        <div class="field-row">
          <label>Target Scope:</label>
          <app-ui-select
            [(ngModel)]="selectedQuestionGroupId"
            [options]="groups"
            optionValueKey="group_id"
            optionLabelKey="name"
            optionPrefix="Group: "
            [prefixOptions]="scopePrefixOptions"
            placeholder="Org-Wide (All Students)"
          ></app-ui-select>
        </div>
        <label class="file-picker">
          <input type="file" class="file-input-hidden" accept=".csv,.xlsx" (change)="onQuestionFile($event)" />
          <span class="file-btn">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
              <polyline points="17 8 12 3 7 8"></polyline>
              <line x1="12" y1="3" x2="12" y2="15"></line>
            </svg>
            <span>Choose File</span>
          </span>
          <span class="file-name" [class.has-file]="!!questionFile">{{ questionFile?.name || 'No file chosen' }}</span>
          <span class="file-type-pill">Excel or CSV</span>
        </label>
        <button type="button" class="btn-primary" (click)="uploadQuestions()" [disabled]="!questionFile || importingQuestions">
          {{ importingQuestions ? 'Importing...' : 'Import Questions' }}
        </button>
        <div class="result-box err" *ngIf="questionError">{{ questionError }}</div>
        <div
          class="result-box"
          *ngIf="questionResult"
          [class.warn]="!(((questionResult.created || 0) === 0 && questionFailedCount > 0) || questionTotalCount === 0) && (questionSkippedCount > 0 || questionFailedCount > 0)"
          [class.err]="((questionResult.created || 0) === 0 && questionFailedCount > 0) || questionTotalCount === 0"
        >
          <div class="result-summary">
            Total: <strong>{{ questionTotalCount }}</strong>
            &middot; Created: <strong>{{ questionResult.created || 0 }}</strong>
            &middot; Skipped (Duplicates): <strong>{{ questionSkippedCount }}</strong>
            &middot; Failed: <strong>{{ questionFailedCount }}</strong>
          </div>
          <div class="result-note" *ngIf="questionTotalCount === 0">
            No data rows were found in the uploaded file. Check the column headers and try again.
          </div>
          <div class="error-block" *ngIf="questionResult.skipped_reasons?.length">
            <div class="error-title">Skipped Duplicates ({{ questionResult.skipped_reasons.length }}):</div>
            <ul class="error-list">
              <li *ngFor="let skipMsg of questionResult.skipped_reasons">{{ skipMsg }}</li>
            </ul>
          </div>
          <div class="error-block" *ngIf="questionResult.errors?.length">
            <div class="error-title">Failure Reasons ({{ questionResult.errors.length }}):</div>
            <ul class="error-list">
              <li *ngFor="let err of questionResult.errors">{{ err }}</li>
            </ul>
          </div>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .import-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 300px), 1fr)); gap: 16px; align-items: stretch; }
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px 20px; display: flex; flex-direction: column; gap: 12px; min-height: 0; .sub { margin: 0; color: var(--text-secondary); font-size: 0.86rem; } code { background: var(--bg-elevated); padding: 2px 6px; border-radius: 4px; } }
    .panel-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; h3 { margin: 0; } }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-primary); color: var(--accent); font-weight: 600; font-size: 0.8rem; cursor: pointer; &:hover { border-color: var(--accent); } }
    .btn-primary { padding: 10px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; cursor: not-allowed; } }
    .field-row { display: flex; flex-direction: column; gap: 5px; label { font-size: 0.82rem; font-weight: 600; color: var(--text-secondary); } select { padding: 8px 10px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); font-family: inherit; } }
    .file-picker {
      position: relative;
      display: flex;
      align-items: center;
      gap: 12px;
      padding: 6px 10px 6px 6px;
      border-radius: 10px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      cursor: pointer;
      transition: border-color 0.15s ease, background-color 0.15s ease;
      min-width: 0;

      &:hover {
        border-color: rgba(148, 163, 184, 0.36);

        .file-btn {
          border-color: rgba(148, 163, 184, 0.38);
          background: var(--bg-elevated);
        }
      }

      &:focus-within {
        border-color: var(--focus-border);
      }
    }
    .file-input-hidden {
      position: absolute;
      width: 1px;
      height: 1px;
      padding: 0;
      margin: -1px;
      overflow: hidden;
      clip: rect(0, 0, 0, 0);
      white-space: nowrap;
      border: 0;
    }
    .file-btn {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 7px 13px;
      border-radius: 7px;
      border: 1px solid var(--border-color);
      background: var(--bg-secondary);
      color: var(--text-primary);
      font-size: 0.85rem;
      font-weight: 600;
      white-space: nowrap;
      flex-shrink: 0;
      cursor: pointer;
      transition: border-color 0.15s ease, background-color 0.15s ease;
    }
    .file-name {
      flex: 1;
      min-width: 0;
      font-size: 0.85rem;
      color: var(--text-muted);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;

      &.has-file {
        color: var(--text-primary);
        font-weight: 500;
      }
    }
    .file-type-pill {
      flex-shrink: 0;
      padding: 3px 10px;
      border-radius: 999px;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      color: var(--text-muted);
      font-size: 0.74rem;
      font-weight: 500;
      white-space: nowrap;
    }
    .result-box { padding: 10px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.88rem; display: flex; flex-direction: column; gap: 8px; }
    .result-box.warn { background: rgba(245,158,11,0.14); color: #f59e0b; }
    .result-box.err { background: rgba(239,68,68,0.14); color: #ef4444; }
    .result-note { font-size: 0.83rem; line-height: 1.4; }
    .error-block { border-top: 1px solid rgba(148,163,184,0.25); padding-top: 8px; }
    .error-title { font-weight: 700; font-size: 0.82rem; margin-bottom: 4px; }
    .error-list { margin: 0; padding-left: 18px; max-height: 180px; overflow-y: auto; font-size: 0.82rem; line-height: 1.45; color: var(--text-primary); scrollbar-width: none; -ms-overflow-style: none; &::-webkit-scrollbar { display: none; } }
  `],
})
export class AdminBulkImportComponent implements OnInit {
  @Output() changed = new EventEmitter<void>();
  private adminService = inject(AdminService);

  groups: { group_id: string; name: string }[] = [];
  readonly scopePrefixOptions: UiSelectOption[] = [{ value: '', label: 'Org-Wide (All Students)' }];
  selectedQuestionGroupId = '';
  studentFile: File | null = null;
  questionFile: File | null = null;
  importingStudents = false;
  importingQuestions = false;
  studentResult: any = null;
  questionResult: any = null;
  studentError = '';
  questionError = '';

  async ngOnInit(): Promise<void> {
    try {
      const res = await this.adminService.getGroups();
      this.groups = res.groups || [];
    } catch {
      this.groups = [];
    }
  }

  get questionSkippedCount(): number {
    if (!this.questionResult) return 0;
    return this.questionResult.skipped ?? (this.questionResult.skipped_reasons?.length || 0);
  }

  get questionFailedCount(): number {
    if (!this.questionResult) return 0;
    return this.questionResult.failed ?? (this.questionResult.errors?.length || 0);
  }

  get questionTotalCount(): number {
    if (!this.questionResult) return 0;
    return this.questionResult.total ?? ((this.questionResult.created || 0) + this.questionSkippedCount + this.questionFailedCount);
  }

  onStudentFile(e: Event): void {
    this.studentFile = (e.target as HTMLInputElement).files?.[0] || null;
    this.studentResult = null;
    this.studentError = '';
  }

  onQuestionFile(e: Event): void {
    this.questionFile = (e.target as HTMLInputElement).files?.[0] || null;
    this.questionResult = null;
    this.questionError = '';
  }

  async downloadTemplate(kind: 'students' | 'questions'): Promise<void> {
    const blob = await this.adminService.downloadBulkTemplate(kind);
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${kind}_import_template.xlsx`;
    a.click();
    URL.revokeObjectURL(url);
  }

  async uploadStudents(): Promise<void> {
    if (!this.studentFile) return;
    this.importingStudents = true;
    this.studentError = '';
    try {
      this.studentResult = await this.adminService.bulkImportStudents(this.studentFile);
      this.changed.emit();
    } catch (e: any) {
      this.studentError = e?.error?.detail || e?.message || 'Student import failed.';
    } finally {
      this.importingStudents = false;
    }
  }

  async uploadQuestions(): Promise<void> {
    if (!this.questionFile) return;
    this.importingQuestions = true;
    this.questionError = '';
    try {
      this.questionResult = await this.adminService.bulkImportQuestions(
        this.questionFile,
        this.selectedQuestionGroupId || null
      );
      this.changed.emit();
    } catch (e: any) {
      this.questionError = e?.error?.detail || e?.message || 'Question import failed.';
    } finally {
      this.importingQuestions = false;
    }
  }
}
