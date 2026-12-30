import { Component, ElementRef, EventEmitter, HostListener, Input, OnChanges, Output, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService } from '../../../services/admin.service';
import { BulkDropzoneComponent } from '../../../components/ui-file-picker/bulk-dropzone.component';

@Component({
  selector: 'app-add-student-modal',
  standalone: true,
  imports: [CommonModule, FormsModule, BulkDropzoneComponent],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="close()">
      <div class="modal-box" #modalBox role="dialog" aria-modal="true" aria-labelledby="add-student-modal-title" (click)="$event.stopPropagation()" (keydown.tab)="onTrapTab($event)">
        <div class="modal-head">
          <h3 id="add-student-modal-title">{{ groupName ? 'Add Student to Group' : 'Add Student' }}</h3>
          <span class="context-pill">{{ groupName ? 'Group: ' + groupName : 'Individual (Group: None)' }}</span>
        </div>

        <div class="mode-tabs" *ngIf="!createdCreds">
          <button type="button" class="mode-tab" [class.active]="mode === 'individual'" (click)="mode = 'individual'; err = ''">
            Individual
          </button>
          <button type="button" class="mode-tab" [class.active]="mode === 'bulk'" (click)="mode = 'bulk'; err = ''">
            Bulk Import (Excel / CSV)
          </button>
        </div>

        <!-- INDIVIDUAL TAB -->
        <div class="tab-body" *ngIf="mode === 'individual' && !createdCreds">
          <p class="hint">
            Fill in the details below to add a new candidate.
          </p>
          <div class="field">
            <label>Student Name *</label>
            <input #nameInput type="text" [(ngModel)]="name" placeholder="e.g. Ram Sharma" (keyup.enter)="submit()" />
          </div>
          <div class="field">
            <label>Student Email *</label>
            <input type="email" [(ngModel)]="email" placeholder="e.g. ram@example.com" (keyup.enter)="submit()" />
          </div>
          <label class="check-row">
            <input type="checkbox" [(ngModel)]="sendEmail" />
            <span>Send login credentials via email</span>
          </label>

          <div class="msg-err" *ngIf="err">{{ err }}</div>
          <div class="modal-actions">
            <button type="button" class="btn-secondary" (click)="close()">Cancel</button>
            <button type="button" class="btn-primary" [disabled]="saving" (click)="submit()">
              {{ saving ? 'Creating...' : 'Create Student' }}
            </button>
          </div>
        </div>

        <!-- BULK IMPORT TAB -->
        <div class="tab-body" *ngIf="mode === 'bulk'">
          <app-bulk-dropzone
            [file]="bulkFile"
            [disabled]="importing"
            [minHeight]="152"
            hint="Duplicate students won't be added."
            (fileSelected)="setBulkFile($event)"
            (fileError)="err = $event; bulkResult = null"
            (templateClick)="downloadTemplate()"
          ></app-bulk-dropzone>

          <div class="msg-err" *ngIf="err">{{ err }}</div>
          <div
            class="result-box"
            *ngIf="bulkResult"
            [class.warn]="(bulkResult.skipped || 0) > 0 && (bulkResult.created || 0) > 0"
            [class.err]="(bulkResult.created || 0) === 0"
          >
            Created: <strong>{{ bulkResult.created || 0 }}</strong><ng-container *ngIf="(bulkResult.skipped || 0) > 0">, Skipped (Duplicate): <strong>{{ bulkResult.skipped }}</strong></ng-container><ng-container *ngIf="bulkResult.errors?.length">, Errors: <strong>{{ bulkResult.errors.length }}</strong></ng-container>
          </div>

          <div class="modal-actions">
            <button type="button" class="btn-secondary" (click)="close()">Close</button>
            <button type="button" class="btn-primary" [disabled]="!bulkFile || importing" (click)="uploadBulk()">
              {{ importing ? 'Importing...' : 'Import Students' }}
            </button>
          </div>
        </div>

        <!-- ONE-TIME CREDENTIALS -->
        <ng-container *ngIf="createdCreds">
          <div class="creds-box">
            <div class="creds-title">Student Created Successfully</div>
            <div class="cred-row"><span>Username</span><code>{{ createdCreds.username }}</code></div>
            <div class="cred-row"><span>Password</span><code>{{ createdCreds.password }}</code></div>
            <div class="cred-row"><span>Group</span><span>{{ groupName || 'None (Individual)' }}</span></div>
            <div class="cred-note" *ngIf="emailSent">Credentials were sent to {{ email }}.</div>
            <div class="cred-note" *ngIf="!emailSent">Copy and share these credentials with the student.</div>
          </div>
          <div class="modal-actions">
            <button type="button" class="btn-secondary" (click)="copyCreds()">{{ copied ? 'Copied!' : 'Copy Credentials' }}</button>
            <button type="button" class="btn-primary" (click)="close()">Done</button>
          </div>
        </ng-container>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 220; }
    .modal-box { width: 100%; max-width: 460px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; }
    .modal-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; h3 { margin: 0; } }
    .context-pill { font-size: 0.78rem; font-weight: 600; padding: 4px 10px; border-radius: 999px; background: rgba(59,130,246,0.14); color: var(--accent); }
    .mode-tabs { display: flex; gap: 8px; margin-bottom: 14px; border-bottom: 1px solid var(--border-color); padding-bottom: 10px; }
    .mode-tab { flex: 1; padding: 7px 10px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-secondary); font-weight: 600; font-size: 0.84rem; cursor: pointer; &.active { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .tab-body { display: flex; flex-direction: column; min-height: 270px; }
    .hint { font-size: 0.84rem; color: var(--text-secondary); margin: 0 0 14px; line-height: 1.45; code { background: var(--bg-primary); padding: 1px 5px; border-radius: 4px; } }
    .field { margin-bottom: 12px; label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } input { width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .check-row { display: flex; align-items: center; gap: 8px; font-size: 0.86rem; color: var(--text-secondary); margin-bottom: 12px; cursor: pointer; }
    .msg-err { margin-bottom: 10px; padding: 10px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
    .result-box { margin-bottom: 10px; padding: 10px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.86rem; &.warn { background: rgba(245,158,11,0.14); color: #f59e0b; } &.err { background: rgba(239,68,68,0.14); color: #ef4444; } }
    .creds-box { padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); margin-bottom: 14px; }
    .creds-title { font-weight: 700; color: #10b981; margin-bottom: 10px; }
    .cred-row { display: flex; justify-content: space-between; align-items: center; padding: 5px 0; font-size: 0.9rem; code { background: var(--bg-secondary); padding: 3px 8px; border-radius: 6px; font-weight: 700; } }
    .cred-note { margin-top: 8px; font-size: 0.8rem; color: var(--text-muted); }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: auto; padding-top: 12px; }
    .btn-primary { padding: 9px 16px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; cursor: not-allowed; } }
    .btn-secondary { padding: 9px 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
  `],
})
export class AddStudentModalComponent implements OnChanges {
  @Input() open = false;
  @Input() tenantId = 'default';
  @Input() groupId: string | null = null;
  @Input() groupName: string | null = null;
  @Output() closed = new EventEmitter<void>();
  @Output() created = new EventEmitter<void>();

  @ViewChild('modalBox') modalBox?: ElementRef<HTMLElement>;
  @ViewChild('nameInput') nameInput?: ElementRef<HTMLInputElement>;
  private previousFocus: HTMLElement | null = null;
  private adminService = inject(AdminService);

  mode: 'individual' | 'bulk' = 'individual';
  name = '';
  email = '';
  sendEmail = true;
  saving = false;
  err = '';
  createdCreds: { username: string; password: string } | null = null;
  emailSent = false;
  copied = false;

  bulkFile: File | null = null;
  importing = false;
  bulkResult: any = null;

  ngOnChanges(): void {
    if (this.open) {
      if (typeof document !== 'undefined' && document.activeElement instanceof HTMLElement) {
        this.previousFocus = document.activeElement;
      }
      this.mode = 'individual';
      this.name = '';
      this.email = '';
      this.sendEmail = true;
      this.err = '';
      this.createdCreds = null;
      this.emailSent = false;
      this.copied = false;
      this.bulkFile = null;
      this.bulkResult = null;
      setTimeout(() => this.nameInput?.nativeElement?.focus(), 0);
    } else if (this.previousFocus) {
      const target = this.previousFocus;
      this.previousFocus = null;
      setTimeout(() => target.focus(), 0);
    }
  }

  onTrapTab(event: Event): void {
    const kb = event as KeyboardEvent;
    const box = this.modalBox?.nativeElement;
    if (!box) return;
    const focusables = Array.from(
      box.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')
    ).filter((el) => el.offsetParent !== null);
    if (!focusables.length) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    if (kb.shiftKey && document.activeElement === first) {
      kb.preventDefault();
      last.focus();
    } else if (!kb.shiftKey && document.activeElement === last) {
      kb.preventDefault();
      first.focus();
    }
  }

  async downloadTemplate(): Promise<void> {
    const blob = await this.adminService.downloadBulkTemplate('students');
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'students_import_template.xlsx';
    a.click();
    URL.revokeObjectURL(url);
  }

  setBulkFile(file: File | null): void {
    this.bulkFile = file;
    this.bulkResult = null;
    this.err = '';
  }

  async uploadBulk(): Promise<void> {
    if (!this.bulkFile) return;
    this.err = '';
    this.importing = true;
    try {
      this.bulkResult = await this.adminService.bulkImportStudents(this.bulkFile, this.groupId);
      this.created.emit();
    } catch (e: any) {
      this.err = e?.error?.detail || 'Bulk import failed.';
    } finally {
      this.importing = false;
    }
  }

  async submit(): Promise<void> {
    this.err = '';
    if (this.name.trim().length < 2 || !this.email.trim()) {
      this.err = 'Please enter both student name and valid email.';
      return;
    }
    this.saving = true;
    try {
      const res = await this.adminService.createStudent({
        name: this.name.trim(),
        email: this.email.trim(),
        group_id: this.groupId,
        send_email: this.sendEmail,
      });
      this.createdCreds = res.generated_credentials;
      this.emailSent = res.email_sent;
      this.created.emit();
    } catch (e: any) {
      this.err = e?.error?.detail?.[0]?.msg || e?.error?.detail || 'Could not create student.';
    } finally {
      this.saving = false;
    }
  }

  copyCreds(): void {
    if (!this.createdCreds) return;
    const text = `Username: ${this.createdCreds.username}\nPassword: ${this.createdCreds.password}`;
    navigator.clipboard?.writeText(text);
    this.copied = true;
    setTimeout(() => (this.copied = false), 2000);
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open) {
      this.close();
    }
  }

  close(): void {
    this.closed.emit();
  }
}
