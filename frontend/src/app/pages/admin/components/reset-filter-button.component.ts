import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';

/** Reusable secondary button to clear active table/list filters. */
@Component({
  selector: 'app-reset-filter-button',
  standalone: true,
  imports: [CommonModule],
  template: `
    <button type="button" class="btn-reset" [attr.aria-label]="label" (click)="resetClicked.emit()">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"></path>
        <path d="M3 3v5h5"></path>
      </svg>
      <span>{{ label }}</span>
    </button>
  `,
  styles: [`
    :host {
      display: inline-flex;
    }

    .btn-reset {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 9px 14px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
      background: var(--bg-primary);
      color: var(--text-secondary);
      font: inherit;
      font-size: 0.85rem;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: border-color 0.15s ease, color 0.15s ease, background-color 0.15s ease;

      &:hover {
        border-color: var(--accent);
        color: var(--text-primary);
        background: var(--bg-elevated);
      }
    }
  `],
})
export class ResetFilterButtonComponent {
  @Input() label = 'Reset Filters';
  @Output() resetClicked = new EventEmitter<void>();
}
