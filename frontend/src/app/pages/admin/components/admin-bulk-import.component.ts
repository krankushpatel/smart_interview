import { Component, EventEmitter, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { AdminService } from '../../../services/admin.service';

@Component({
  selector: 'app-admin-bulk-import',
  standalone: true,
  imports: [CommonModule],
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
        <input type="file" accept=".csv,.xlsx" (change)="onStudentFile($event)" />
        <button type="button" class="btn-primary" (click)="uploadStudents()" [disabled]="!studentFile || importingStudents">
          {{ importingStudents ? 'Importing...' : 'Import Students' }}
        </button>
        <div class="result-box" *ngIf="studentResult">
          Created: <strong>{{ studentResult.created }}</strong> &middot; Skipped: {{ studentResult.skipped }}
        </div>
      </div>

      <div class="panel">
        <div class="panel-head">
          <h3>Bulk Import Questions (Excel / CSV)</h3>
          <button type="button" class="btn-sm" (click)="downloadTemplate('questions')">
            Download Template (.xlsx)
          </button>
        </div>
        <p class="sub">Columns: <code>question, category, difficulty, class_name, keywords</code></p>
        <input type="file" accept=".csv,.xlsx" (change)="onQuestionFile($event)" />
        <button type="button" class="btn-primary" (click)="uploadQuestions()" [disabled]="!questionFile || importingQuestions">
          {{ importingQuestions ? 'Importing...' : 'Import Questions' }}
        </button>
        <div class="result-box" *ngIf="questionResult">
          Created: <strong>{{ questionResult.created }}</strong>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .import-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 300px), 1fr)); gap: 18px; }
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 20px; display: flex; flex-direction: column; gap: 12px; .sub { margin: 0; color: var(--text-secondary); font-size: 0.86rem; } code { background: var(--bg-elevated); padding: 2px 6px; border-radius: 4px; } }
    .panel-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; h3 { margin: 0; } }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-primary); color: var(--accent); font-weight: 600; font-size: 0.8rem; cursor: pointer; &:hover { border-color: var(--accent); } }
    .btn-primary { padding: 10px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; cursor: not-allowed; } }
    .result-box { padding: 10px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.88rem; }
  `],
})
export class AdminBulkImportComponent {
  @Output() changed = new EventEmitter<void>();
  private adminService = inject(AdminService);

  studentFile: File | null = null;
  questionFile: File | null = null;
  importingStudents = false;
  importingQuestions = false;
  studentResult: any = null;
  questionResult: any = null;

  onStudentFile(e: Event): void {
    this.studentFile = (e.target as HTMLInputElement).files?.[0] || null;
  }

  onQuestionFile(e: Event): void {
    this.questionFile = (e.target as HTMLInputElement).files?.[0] || null;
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
    try {
      this.studentResult = await this.adminService.bulkImportStudents(this.studentFile);
      this.changed.emit();
    } finally {
      this.importingStudents = false;
    }
  }

  async uploadQuestions(): Promise<void> {
    if (!this.questionFile) return;
    this.importingQuestions = true;
    try {
      this.questionResult = await this.adminService.bulkImportQuestions(this.questionFile);
      this.changed.emit();
    } finally {
      this.importingQuestions = false;
    }
  }
}
