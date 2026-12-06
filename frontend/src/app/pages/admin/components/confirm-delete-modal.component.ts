import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';

@Component({
  selector: 'app-confirm-delete-modal',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="!busy && cancelled.emit()">
      <div class="modal-box" (click)="$event.stopPropagation()">
        <h3>{{ title }}</h3>
        <p class="msg">{{ message }}</p>
        <label class="check-row" *ngIf="checkboxLabel">
          <input type="checkbox" [ngModel]="checked" (ngModelChange)="checkedChange.emit($event)" [disabled]="busy" />
          <span>{{ checkboxLabel }}</span>
        </label>
        <div class="modal-actions">
          <button type="button" class="btn-secondary" [disabled]="busy" (click)="cancelled.emit()">Cancel</button>
          <button type="button" class="btn-danger" [disabled]="busy" (click)="confirmed.emit()">
            {{ busy ? (busyLabel || 'Deleting...') : confirmLabel }}
          </button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.75); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 260; }
    .modal-box { width: 100%; max-width: 420px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; h3 { margin: 0 0 10px; color: var(--danger); } }
    .msg { margin: 0 0 14px; font-size: 0.9rem; color: var(--text-secondary); line-height: 1.5; }
    .check-row { display: flex; align-items: center; gap: 8px; margin-bottom: 16px; padding: 10px 12px; border-radius: 8px; background: rgba(239,68,68,0.08); border: 1px solid rgba(239,68,68,0.25); font-size: 0.86rem; font-weight: 600; color: var(--text-primary); cursor: pointer; }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; }
    .btn-secondary { padding: 9px 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; } }
    .btn-danger { padding: 9px 16px; border: none; border-radius: 8px; background: var(--danger); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; cursor: not-allowed; } }
  `],
})
export class ConfirmDeleteModalComponent {
  @Input() open = false;
  @Input() title = 'Confirm Delete';
  @Input() message = 'Are you sure you want to delete this item? This action cannot be undone.';
  @Input() confirmLabel = 'Delete';
  @Input() busyLabel = '';
  @Input() checkboxLabel: string | null = null;
  @Input() checked = false;
  @Input() busy = false;
  @Output() checkedChange = new EventEmitter<boolean>();
  @Output() confirmed = new EventEmitter<void>();
  @Output() cancelled = new EventEmitter<void>();
}
