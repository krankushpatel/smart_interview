import { Component, ElementRef, EventEmitter, Input, OnChanges, Output, SimpleChanges, ViewChild } from '@angular/core';
import { CommonModule } from '@angular/common';
import { UiFileDropDirective } from './ui-file-drop.directive';

/**
 * Shared Excel/CSV dropzone with sample-template download action and drag-and-drop support,
 * used across the Bulk Import tabs in the Question and Student modals.
 */
@Component({
  selector: 'app-bulk-dropzone',
  standalone: true,
  imports: [CommonModule, UiFileDropDirective],
  template: `
    <div class="bulk-hint-row" [class.has-hint]="!!hint">
      <span class="bulk-hint-text" *ngIf="hint">{{ hint }}</span>
      <button type="button" class="btn-template" (click)="templateClick.emit()">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
          <polyline points="7 10 12 15 17 10"></polyline>
          <line x1="12" y1="15" x2="12" y2="3"></line>
        </svg>
        <span>Sample Template (.xlsx)</span>
      </button>
    </div>

    <label
      class="dropzone"
      [style.min-height.px]="minHeight"
      appFileDrop
      [accept]="accept"
      [dropDisabled]="disabled"
      (fileDrop)="onFileDropped($event)"
      (fileDropError)="fileError.emit($event)"
      (dragStateChange)="isDragging = $event"
    >
      <input
        #fileInput
        type="file"
        [attr.accept]="accept"
        (change)="onFileInput($event)"
        hidden
        [disabled]="disabled"
      />
      <div class="dropzone-icon" aria-hidden="true">
        <svg width="46" height="46" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M8.5 18.5H7a4.5 4.5 0 0 1-.88-8.91A5.5 5.5 0 0 1 16.9 10.5a4 4 0 0 1 .1 8h-1.5"></path>
          <polyline points="9.5 14.5 12 12 14.5 14.5"></polyline>
          <line x1="12" y1="12" x2="12" y2="20"></line>
        </svg>
      </div>
      <div class="dropzone-text">
        <strong>{{ isDragging ? 'Drop Excel (.xlsx) or CSV File Here' : (file ? file.name : 'Drag & drop Excel (.xlsx) or CSV file') }}</strong>
        <span>{{ file ? 'Click or drop a file to replace selection' : 'or click to browse' }}</span>
      </div>
      <button
        type="button"
        class="btn-clear-file"
        *ngIf="file && !disabled"
        (click)="clearFile($event)"
      >
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <line x1="18" y1="6" x2="6" y2="18"></line>
          <line x1="6" y1="6" x2="18" y2="18"></line>
        </svg>
        <span>Remove file</span>
      </button>
    </label>
  `,
  styles: [`
    :host {
      display: flex;
      flex-direction: column;
      flex: 1;
    }
    .bulk-hint-row {
      display: flex;
      justify-content: flex-end;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;

      &.has-hint {
        justify-content: space-between;
      }
    }
    .bulk-hint-text {
      font-size: 0.8rem;
      color: var(--text-secondary);
      line-height: 1.35;
    }
    .btn-template {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 10px;
      border: 1px solid var(--border-color);
      border-radius: 7px;
      background: var(--bg-primary);
      color: var(--accent);
      font-weight: 600;
      font-size: 0.8rem;
      cursor: pointer;
      white-space: nowrap;
      transition: border-color 0.15s ease;

      &:hover {
        border-color: var(--accent);
      }
    }
    .dropzone {
      flex: 1;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 12px;
      padding: 20px 18px;
      margin-bottom: 12px;
      border: 1.5px dashed var(--border-color);
      border-radius: 10px;
      background: var(--bg-primary);
      text-align: center;
      cursor: pointer;
      transition: border-color 0.15s ease, background-color 0.15s ease;

      &:hover {
        border-color: var(--accent);
      }

      &.is-dragging {
        border-color: var(--accent);
        background: rgba(59, 130, 246, 0.08);

        .dropzone-text strong {
          color: var(--accent);
        }
      }
    }
    .dropzone-icon {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      color: var(--accent-text);
      opacity: 0.78;
      transition: transform 0.15s ease, opacity 0.15s ease;
    }
    .dropzone:hover .dropzone-icon,
    .dropzone.is-dragging .dropzone-icon {
      opacity: 1;
      transform: translateY(-1px);
    }
    .dropzone-text {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 5px;

      strong {
        font-size: 0.9rem;
        color: var(--text-primary);
        word-break: break-word;
      }

      span {
        font-size: 0.8rem;
        color: var(--text-muted);
      }
    }
    .btn-clear-file {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      margin-top: 2px;
      padding: 4px 10px;
      border-radius: 7px;
      border: 1px solid rgba(239, 68, 68, 0.34);
      background: rgba(239, 68, 68, 0.08);
      color: var(--danger);
      font-size: 0.78rem;
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease;

      &:hover {
        background: rgba(239, 68, 68, 0.16);
        border-color: rgba(239, 68, 68, 0.55);
      }
    }
  `],
})
export class BulkDropzoneComponent implements OnChanges {
  @Input() accept = '.csv,.xlsx';
  @Input() file: File | null = null;
  @Input() disabled = false;
  @Input() minHeight = 160;
  @Input() hint = '';

  @Output() fileSelected = new EventEmitter<File | null>();
  @Output() fileError = new EventEmitter<string>();
  @Output() templateClick = new EventEmitter<void>();

  isDragging = false;
  @ViewChild('fileInput') private fileInput?: ElementRef<HTMLInputElement>;

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['file'] && !this.file && this.fileInput?.nativeElement) {
      this.fileInput.nativeElement.value = '';
    }
  }

  onFileInput(event: Event): void {
    const input = event.target as HTMLInputElement;
    const picked = input.files?.[0] || null;
    this.fileSelected.emit(picked);
    input.value = '';
  }

  onFileDropped(file: File): void {
    this.fileSelected.emit(file);
  }

  clearFile(event: MouseEvent): void {
    event.preventDefault();
    event.stopPropagation();
    if (this.fileInput?.nativeElement) {
      this.fileInput.nativeElement.value = '';
    }
    this.fileSelected.emit(null);
  }
}
