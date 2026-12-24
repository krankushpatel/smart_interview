import { Component, EventEmitter, HostListener, Input, OnChanges, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, GroupRow, StudentRow } from '../../../services/admin.service';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';

@Component({
  selector: 'app-edit-student-modal',
  standalone: true,
  imports: [CommonModule, FormsModule, UiSelectComponent],
  template: `
    <div class="modal-backdrop" *ngIf="open && student" (click)="closed.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="edit-student-modal-title" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <h3 id="edit-student-modal-title">Edit Student</h3>
          <span class="badge" [class.ok]="student.face_registered">{{ student.face_registered ? 'Face ID Registered' : 'Face ID Pending' }}</span>
        </div>

        <div class="meta-line">Username: <code>{{ student.username }}</code> &middot; Attempts: {{ student.attempts_taken ?? 0 }} / {{ student.max_attempts ?? 3 }}</div>

        <div class="field"><label>Full Name</label><input type="text" [(ngModel)]="name" /></div>
        <div class="field"><label>Email</label><input type="email" [(ngModel)]="email" /></div>
        <div class="field">
          <label>Group Assignment</label>
          <app-ui-select
            [(ngModel)]="groupId"
            [options]="groups"
            optionValueKey="group_id"
            optionLabelKey="name"
            [prefixOptions]="groupPrefixOptions"
            placeholder="None (Individual Student)"
          ></app-ui-select>
        </div>

        <label class="check-row"><input type="checkbox" [(ngModel)]="resetAttempts" /><span>Reset attempts &amp; clear termination</span></label>
        <label class="check-row"><input type="checkbox" [(ngModel)]="resetFaceId" /><span>Reset Face ID registration</span></label>

        <div class="msg-err" *ngIf="err">{{ err }}</div>
        <div class="modal-actions">
          <button type="button" class="btn-secondary" (click)="closed.emit()">Cancel</button>
          <button type="button" class="btn-primary" [disabled]="saving" (click)="save()">
            {{ saving ? 'Saving...' : 'Save Changes' }}
          </button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 220; }
    .modal-box { width: 100%; max-width: 460px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; }
    .modal-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 8px; h3 { margin: 0; } }
    .badge { font-size: 0.75rem; font-weight: 600; padding: 3px 9px; border-radius: 999px; background: rgba(245,158,11,0.16); color: #f59e0b; &.ok { background: rgba(16,185,129,0.16); color: #10b981; } }
    .meta-line { font-size: 0.82rem; color: var(--text-secondary); margin-bottom: 14px; code { background: var(--bg-primary); padding: 2px 6px; border-radius: 5px; } }
    .field { margin-bottom: 12px; label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } input, select { width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .check-row { display: flex; align-items: center; gap: 8px; font-size: 0.85rem; color: var(--text-secondary); margin-bottom: 8px; cursor: pointer; }
    .msg-err { margin: 10px 0; padding: 10px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px; }
    .btn-primary { padding: 9px 16px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .btn-secondary { padding: 9px 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
  `],
})
export class EditStudentModalComponent implements OnChanges {
  @Input() open = false;
  @Input() student: StudentRow | null = null;
  @Input() groups: GroupRow[] = [];
  @Output() closed = new EventEmitter<void>();
  @Output() saved = new EventEmitter<void>();

  private adminService = inject(AdminService);
  readonly groupPrefixOptions: UiSelectOption[] = [{ value: '', label: 'None (Individual Student)' }];

  name = '';
  email = '';
  groupId = '';
  resetAttempts = false;
  resetFaceId = false;
  saving = false;
  err = '';

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open && this.student) {
      this.closed.emit();
    }
  }

  ngOnChanges(): void {
    if (this.open && this.student) {
      this.name = this.student.name;
      this.email = this.student.email;
      this.groupId = this.student.group_id || '';
      this.resetAttempts = false;
      this.resetFaceId = false;
      this.err = '';
    }
  }

  async save(): Promise<void> {
    if (!this.student) return;
    const cleanName = this.name.trim();
    if (cleanName.length < 2) {
      this.err = 'Full Name must be at least 2 characters.';
      return;
    }
    this.err = '';
    this.saving = true;
    try {
      await this.adminService.updateStudent(this.student.username, {
        name: cleanName,
        email: this.email.trim(),
        group_id: this.groupId ? this.groupId : null,
        reset_attempts: this.resetAttempts,
        reset_face_id: this.resetFaceId,
      });
      this.saved.emit();
      this.closed.emit();
    } catch (e: any) {
      this.err = e?.error?.detail?.[0]?.msg || e?.error?.detail || 'Could not update student.';
    } finally {
      this.saving = false;
    }
  }
}
