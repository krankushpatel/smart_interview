import { Component, EventEmitter, HostListener, Input, OnChanges, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, GroupRow } from '../../../services/admin.service';

@Component({
  selector: 'app-create-group-modal',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="closed.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="create-group-modal-title" (click)="$event.stopPropagation()">
        <h3 id="create-group-modal-title">{{ group ? 'Edit Group' : 'Create Group' }}</h3>
        <div class="field"><label>Group Name *</label><input type="text" [(ngModel)]="name" placeholder="e.g. Batch 2026 - CS" /></div>
        <div class="field"><label>Description</label><input type="text" [(ngModel)]="description" placeholder="Optional group description" /></div>
        <div class="field"><label>Interview Topics (comma-separated)</label><input type="text" [(ngModel)]="topics" placeholder="Python, SQL, System Design" /></div>
        <div class="msg-err" *ngIf="err">{{ err }}</div>
        <div class="modal-actions">
          <button type="button" class="btn-secondary" (click)="closed.emit()">Cancel</button>
          <button type="button" class="btn-primary" [disabled]="saving" (click)="save()">
            {{ saving ? 'Saving...' : (group ? 'Update Group' : 'Create Group') }}
          </button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 220; }
    .modal-box { width: 100%; max-width: 450px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; h3 { margin: 0 0 14px; } }
    .field { margin-bottom: 12px; label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } input { width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .msg-err { margin-bottom: 10px; padding: 10px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px; }
    .btn-primary { padding: 9px 16px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .btn-secondary { padding: 9px 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
  `],
})
export class CreateGroupModalComponent implements OnChanges {
  @Input() open = false;
  @Input() group: GroupRow | null = null;
  @Input() initialName = '';
  @Output() closed = new EventEmitter<void>();
  @Output() saved = new EventEmitter<void>();
  @Output() created = new EventEmitter<GroupRow>();

  private adminService = inject(AdminService);

  name = '';
  description = '';
  topics = '';
  saving = false;
  err = '';

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open) {
      this.closed.emit();
    }
  }

  ngOnChanges(): void {
    if (this.open) {
      this.name = this.group ? (this.group.name || '') : (this.initialName || '');
      this.description = this.group?.description || '';
      this.topics = (this.group?.topics || []).join(', ');
      this.err = '';
    }
  }

  async save(): Promise<void> {
    this.err = '';
    if (this.name.trim().length < 2) {
      this.err = 'Group name must be at least 2 characters.';
      return;
    }
    const payload = {
      name: this.name.trim(),
      description: this.description.trim(),
      topics: this.topics.split(',').map((t) => t.trim()).filter(Boolean),
    };
    this.saving = true;
    try {
      if (this.group) {
        await this.adminService.updateGroup(this.group.group_id, payload);
      } else {
        const res = await this.adminService.createGroup(payload);
        if (res?.group) {
          this.created.emit(res.group);
        }
      }
      this.saved.emit();
      this.closed.emit();
    } catch (e: any) {
      this.err = e?.error?.detail?.[0]?.msg || e?.error?.detail || 'Could not save group.';
    } finally {
      this.saving = false;
    }
  }
}
