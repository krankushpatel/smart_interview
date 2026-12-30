import { Component, EventEmitter, OnInit, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService } from '../../../services/admin.service';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';
import { UiFilePickerComponent } from '../../../components/ui-file-picker/ui-file-picker.component';

@Component({
  selector: 'app-admin-bulk-import',
  standalone: true,
  imports: [CommonModule, FormsModule, UiSelectComponent, UiFilePickerComponent],
  template: `
    <div class="import-grid">
      <div class="panel">
        <div class="panel-head">
          <div class="panel-title-wrap">
            <h3>Bulk Import Students (Excel / CSV)</h3>
            <p class="sub">
              Duplicate students won't be added.
            </p>
          </div>
          <button type="button" class="btn-sm" (click)="downloadTemplate('students')">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
              <polyline points="7 10 12 15 17 10"></polyline>
              <line x1="12" y1="15" x2="12" y2="3"></line>
            </svg>
            <span>Download Sample Template (.xlsx)</span>
          </button>
        </div>
        <app-ui-file-picker
          accept=".csv,.xlsx"
          [fileName]="studentFile?.name || ''"
          [hasFile]="!!studentFile"
          [disabled]="importingStudents"
          [clearable]="true"
          placeholder="No file chosen (or drag & drop here)"
          dragPlaceholder="Drop Excel (.xlsx) or CSV file here"
          badgeText="Excel or CSV"
          (fileSelected)="setStudentFile($event)"
          (fileError)="studentError = $event; studentResult = null"
        ></app-ui-file-picker>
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
            Created: <strong>{{ studentResult.created || 0 }}</strong><ng-container *ngIf="(studentResult.skipped || 0) > 0">, Skipped (Duplicate): <strong>{{ studentResult.skipped }}</strong></ng-container><ng-container *ngIf="studentResult.errors?.length">, Failed: <strong>{{ studentResult.errors.length }}</strong></ng-container>
          </div>
          <ul class="error-list" *ngIf="studentResult.errors?.length">
            <li *ngFor="let err of studentResult.errors">{{ err }}</li>
          </ul>
        </div>
      </div>

      <div class="panel questions-panel">
        <div class="panel-head">
          <div class="panel-title-wrap">
            <h3>Bulk Import Questions (Excel / CSV)</h3>
            <p class="sub">
              Duplicate questions won't be added.
            </p>
          </div>
          <button type="button" class="btn-sm" (click)="downloadTemplate('questions')">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
              <polyline points="7 10 12 15 17 10"></polyline>
              <line x1="12" y1="15" x2="12" y2="3"></line>
            </svg>
            <span>Download Sample Template (.xlsx)</span>
          </button>
        </div>
        <div class="field-row inline-scope">
          <label>Target Scope:</label>
          <app-ui-select
            class="scope-select"
            [(ngModel)]="selectedQuestionGroupId"
            [options]="groups"
            optionValueKey="group_id"
            optionLabelKey="name"
            optionPrefix="Group: "
            [prefixOptions]="scopePrefixOptions"
            placeholder="Org-Wide (All Students)"
          ></app-ui-select>
        </div>
        <app-ui-file-picker
          accept=".csv,.xlsx"
          [fileName]="questionFile?.name || ''"
          [hasFile]="!!questionFile"
          [disabled]="importingQuestions"
          [clearable]="true"
          placeholder="No file chosen (or drag & drop here)"
          dragPlaceholder="Drop Excel (.xlsx) or CSV file here"
          badgeText="Excel or CSV"
          (fileSelected)="setQuestionFile($event)"
          (fileError)="questionError = $event; questionResult = null"
        ></app-ui-file-picker>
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
    :host {
      flex: 1 0 auto;
      display: flex;
      flex-direction: column;
    }
    .import-grid {
      flex: 1 0 auto;
      display: flex;
      flex-direction: column;
      gap: 16px;
    }
    .panel {
      flex: 1 0 auto;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 14px;
      padding: 16px 22px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 10px;
      .sub { margin: 2px 0 0; color: var(--text-secondary); font-size: 0.81rem; }
    }
    .panel.questions-panel {
      padding: 12px 22px;
      gap: 8px;
      .btn-primary {
        padding: 9px 22px;
      }
    }
    .panel-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; h3 { margin: 0; font-size: 1.06rem; } }
    .panel-title-wrap { min-width: 0; }
    .btn-sm { display: inline-flex; align-items: center; gap: 6px; padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-primary); color: var(--accent); font-weight: 600; font-size: 0.8rem; cursor: pointer; &:hover { border-color: var(--accent); } }
    .btn-primary { width: 100%; padding: 11px 22px; border: none; border-radius: 10px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; cursor: not-allowed; } }
    .field-row {
      display: flex;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
      label { font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); white-space: nowrap; }
    }
    .scope-select { flex: 1; min-width: 220px; max-width: 380px; }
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

  setStudentFile(file: File | null): void {
    this.studentFile = file;
    this.studentResult = null;
    this.studentError = '';
  }

  setQuestionFile(file: File | null): void {
    this.questionFile = file;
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
