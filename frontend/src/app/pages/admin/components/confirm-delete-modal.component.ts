import { Component, EventEmitter, HostListener, Input, OnChanges, Output, SimpleChanges } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';

@Component({
  selector: 'app-confirm-delete-modal',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="!busy && cancelled.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="confirm-delete-modal-title" [class.has-head-divider]="showDangerIcon || requireCheckbox" (click)="$event.stopPropagation()">
        <div class="modal-head" *ngIf="showDangerIcon || requireCheckbox; else plainTitleTpl">
          <div class="head-title-wrap">
            <svg
              *ngIf="showDangerIcon"
              class="head-trash-icon"
              width="18"
              height="18"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="M3 6h18"></path>
              <path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"></path>
              <path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"></path>
              <line x1="10" x2="10" y1="11" y2="17"></line>
              <line x1="14" x2="14" y1="11" y2="17"></line>
            </svg>
            <h3 id="confirm-delete-modal-title" class="head-title-neutral">{{ title }}</h3>
          </div>
          <button type="button" class="close-x" [disabled]="busy" (click)="cancelled.emit()" aria-label="Close">&times;</button>
        </div>
        <ng-template #plainTitleTpl>
          <h3 id="confirm-delete-modal-title" class="plain-title">{{ title }}</h3>
        </ng-template>

        <p class="msg" *ngIf="highlightText; else plainMsgTpl">
          {{ messageBefore }}<strong class="msg-highlight">{{ highlightText }}</strong>{{ messageAfter }}
        </p>
        <ng-template #plainMsgTpl>
          <p class="msg">{{ message }}</p>
        </ng-template>

        <label
          class="check-row"
          *ngIf="checkboxLabel"
          [class.is-highlighted]="highlightCheckboxBox"
          [class.is-checked]="checked"
        >
          <input
            type="checkbox"
            [ngModel]="checked"
            (ngModelChange)="onCheckboxToggle($event)"
            [disabled]="busy"
          />
          <span>{{ checkboxLabel }}</span>
        </label>

        <div class="modal-actions">
          <button type="button" class="btn-secondary" [disabled]="busy" (click)="cancelled.emit()">Cancel</button>
          <button
            type="button"
            class="btn-danger"
            [class.is-locked]="requireCheckbox && !checked && !busy"
            [attr.aria-disabled]="requireCheckbox && !checked ? 'true' : null"
            [disabled]="busy"
            (click)="onConfirmClick()"
          >
            {{ busy ? (busyLabel || 'Deleting...') : confirmLabel }}
          </button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.75); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 260; }
    .modal-box {
      width: 100%;
      max-width: 450px;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 14px;
      padding: 20px 22px;
    }
    .plain-title { margin: 0 0 10px; color: var(--danger); font-size: 1.08rem; }
    .modal-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding-bottom: 14px;
      margin-bottom: 16px;
      border-bottom: 1px solid var(--border-color);
    }
    .head-title-wrap {
      display: flex;
      align-items: center;
      gap: 9px;
      min-width: 0;
    }
    .head-trash-icon {
      color: var(--danger);
      flex-shrink: 0;
    }
    .head-title-neutral {
      margin: 0;
      font-size: 1.05rem;
      font-weight: 700;
      color: var(--text-primary);
    }
    .close-x {
      width: 28px;
      height: 28px;
      border-radius: 7px;
      border: none;
      background: transparent;
      color: var(--text-secondary);
      font-size: 1.2rem;
      line-height: 1;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      transition: background-color 0.15s ease, color 0.15s ease;
      &:hover:not(:disabled) { background: var(--bg-elevated); color: var(--text-primary); }
      &:disabled { opacity: 0.5; cursor: not-allowed; }
    }
    .msg { margin: 0 0 16px; font-size: 0.89rem; color: var(--text-secondary); line-height: 1.5; }
    .msg-highlight { color: var(--text-primary); font-weight: 700; }
    .check-row {
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 18px;
      padding: 12px 14px;
      border-radius: 10px;
      background: rgba(239,68,68,0.08);
      border: 1px solid rgba(239,68,68,0.28);
      font-size: 0.86rem;
      font-weight: 500;
      color: var(--text-primary);
      cursor: pointer;
      transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
      input[type="checkbox"] {
        width: 16px;
        height: 16px;
        margin: 0;
        accent-color: var(--danger);
        cursor: pointer;
        flex-shrink: 0;
      }
      &.is-checked {
        border-color: rgba(239,68,68,0.45);
        background: rgba(239,68,68,0.11);
      }
      &.is-highlighted {
        border-color: var(--danger);
        box-shadow: 0 0 0 2px rgba(239,68,68,0.32);
        background: rgba(239,68,68,0.14);
        animation: checkPulseShake 0.32s ease;
      }
    }
    @keyframes checkPulseShake {
      0%, 100% { transform: translateX(0); }
      25% { transform: translateX(-4px); }
      75% { transform: translateX(4px); }
    }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; }
    .btn-secondary {
      padding: 9px 16px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
      background: var(--bg-primary);
      color: var(--text-primary);
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease;
      &:hover:not(:disabled) { background: var(--bg-elevated); }
      &:disabled { opacity: 0.6; }
    }
    .btn-danger {
      padding: 9px 18px;
      border: none;
      border-radius: 8px;
      background: var(--danger);
      color: #fff;
      font-weight: 600;
      cursor: pointer;
      transition: opacity 0.15s ease, filter 0.15s ease;
      &.is-locked {
        opacity: 0.48;
        cursor: not-allowed;
      }
      &:not(.is-locked):hover:not(:disabled) { filter: brightness(1.08); }
      &:disabled { opacity: 0.6; cursor: not-allowed; }
    }
  `],
})
export class ConfirmDeleteModalComponent implements OnChanges {
  @Input() open = false;
  @Input() title = 'Confirm Delete';
  @Input() message = 'Are you sure you want to delete this item? This action cannot be undone.';
  @Input() messageBefore = '';
  @Input() highlightText = '';
  @Input() messageAfter = '';
  @Input() confirmLabel = 'Delete';
  @Input() busyLabel = '';
  @Input() checkboxLabel: string | null = null;
  @Input() checked = false;
  @Input() requireCheckbox = false;
  @Input() showDangerIcon = false;
  @Input() busy = false;
  @Output() checkedChange = new EventEmitter<boolean>();
  @Output() confirmed = new EventEmitter<void>();
  @Output() cancelled = new EventEmitter<void>();

  highlightCheckboxBox = false;
  private highlightTimer: ReturnType<typeof setTimeout> | null = null;

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open && !this.busy) {
      this.cancelled.emit();
    }
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['open'] && !this.open) {
      this.clearHighlight();
    }
  }

  onCheckboxToggle(next: boolean): void {
    this.checkedChange.emit(next);
    if (next) {
      this.clearHighlight();
    }
  }

  onConfirmClick(): void {
    if (this.busy) return;
    if (this.requireCheckbox && !this.checked) {
      this.triggerHighlight();
      return;
    }
    this.confirmed.emit();
  }

  private triggerHighlight(): void {
    this.clearHighlight();
    this.highlightCheckboxBox = true;
    this.highlightTimer = setTimeout(() => {
      this.highlightCheckboxBox = false;
      this.highlightTimer = null;
    }, 1800);
  }

  private clearHighlight(): void {
    if (this.highlightTimer) {
      clearTimeout(this.highlightTimer);
      this.highlightTimer = null;
    }
    this.highlightCheckboxBox = false;
  }
}
