import { Component, ElementRef, EventEmitter, Input, OnChanges, Output, SimpleChanges, ViewChild } from '@angular/core';
import { CommonModule } from '@angular/common';
import { UiFileDropDirective } from './ui-file-drop.directive';

@Component({
  selector: 'app-ui-file-picker',
  standalone: true,
  imports: [CommonModule, UiFileDropDirective],
  template: `
    <label
      class="file-picker"
      [class.is-disabled]="disabled"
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
        class="file-input-hidden"
        [attr.accept]="accept || null"
        [disabled]="disabled"
        (change)="onInputChange($event)"
      />
      <span class="file-btn">
        <svg
          width="15"
          height="15"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
          <polyline points="17 8 12 3 7 8"></polyline>
          <line x1="12" y1="3" x2="12" y2="15"></line>
        </svg>
        <span>{{ buttonText }}</span>
      </span>
      <span class="file-name" [class.has-file]="hasFile">{{ isDragging ? dragPlaceholder : (fileName || placeholder) }}</span>
      <button
        type="button"
        class="file-clear-btn"
        *ngIf="clearable && hasFile && !disabled"
        (click)="onClear($event)"
        title="Remove file"
        aria-label="Remove file"
      >
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <line x1="18" y1="6" x2="6" y2="18"></line>
          <line x1="6" y1="6" x2="18" y2="18"></line>
        </svg>
        <span>Remove</span>
      </button>
      <span class="file-type-pill" *ngIf="badgeText">{{ badgeText }}</span>
    </label>
  `,
  styles: [`
    :host {
      display: block;
      width: 100%;
    }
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
      box-sizing: border-box;

      &:hover:not(.is-disabled) {
        border-color: rgba(148, 163, 184, 0.36);

        .file-btn {
          border-color: rgba(148, 163, 184, 0.38);
          background: var(--bg-elevated);
        }
      }

      &:focus-within:not(.is-disabled) {
        border-color: var(--focus-border);
      }

      &.is-dragging:not(.is-disabled) {
        border-style: dashed;
        border-color: var(--accent);
        background: rgba(59, 130, 246, 0.08);

        .file-btn {
          border-color: var(--accent);
          color: var(--accent);
        }

        .file-name {
          color: var(--accent);
        }
      }

      &.is-disabled {
        opacity: 0.6;
        cursor: not-allowed;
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
      cursor: inherit;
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
    .file-clear-btn {
      flex-shrink: 0;
      display: inline-flex;
      align-items: center;
      gap: 4px;
      padding: 4px 9px;
      border-radius: 7px;
      border: 1px solid rgba(239, 68, 68, 0.34);
      background: rgba(239, 68, 68, 0.08);
      color: var(--danger);
      font-size: 0.76rem;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
      transition: background-color 0.15s ease, border-color 0.15s ease;

      &:hover {
        background: rgba(239, 68, 68, 0.16);
        border-color: rgba(239, 68, 68, 0.55);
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
  `],
})
export class UiFilePickerComponent implements OnChanges {
  @Input() accept = '';
  @Input() fileName = '';
  @Input() placeholder = 'No file chosen';
  @Input() dragPlaceholder = 'Drop file here';
  @Input() buttonText = 'Choose File';
  @Input() badgeText = '';
  @Input() hasFile = false;
  @Input() disabled = false;
  @Input() clearable = false;
  @Output() fileChange = new EventEmitter<Event>();
  @Output() fileSelected = new EventEmitter<File | null>();
  @Output() fileError = new EventEmitter<string>();
  @Output() cleared = new EventEmitter<void>();

  isDragging = false;

  @ViewChild('fileInput') private fileInput?: ElementRef<HTMLInputElement>;

  ngOnChanges(changes: SimpleChanges): void {
    if ((changes['hasFile'] || changes['fileName']) && !this.hasFile && !this.fileName && this.fileInput?.nativeElement) {
      this.fileInput.nativeElement.value = '';
    }
  }

  onInputChange(event: Event): void {
    const file = (event.target as HTMLInputElement).files?.[0] || null;
    this.fileChange.emit(event);
    this.fileSelected.emit(file);
  }

  onFileDropped(file: File): void {
    const input = this.fileInput?.nativeElement;
    if (input && typeof DataTransfer !== 'undefined') {
      const dt = new DataTransfer();
      dt.items.add(file);
      input.files = dt.files;
      this.fileChange.emit({ target: input } as unknown as Event);
    } else {
      this.fileChange.emit({ target: { files: [file] } } as unknown as Event);
    }
    this.fileSelected.emit(file);
  }

  onClear(event: MouseEvent): void {
    event.preventDefault();
    event.stopPropagation();
    if (this.fileInput?.nativeElement) {
      this.fileInput.nativeElement.value = '';
    }
    this.cleared.emit();
    this.fileSelected.emit(null);
    this.fileChange.emit({ target: { files: [] } } as unknown as Event);
  }
}
