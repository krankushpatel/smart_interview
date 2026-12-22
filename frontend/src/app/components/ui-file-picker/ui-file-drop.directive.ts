import { Directive, EventEmitter, HostBinding, HostListener, Input, Output } from '@angular/core';

/** Checks whether a File satisfies a comma-separated HTML accept filter (extensions or MIME patterns). */
export function isFileAccepted(file: File, accept: string): boolean {
  const raw = (accept || '').trim();
  if (!raw) return true;

  const tokens = raw
    .split(',')
    .map((t) => t.trim().toLowerCase())
    .filter(Boolean);
  if (!tokens.length) return true;

  const fileName = (file.name || '').toLowerCase();
  const fileType = (file.type || '').toLowerCase();

  return tokens.some((token) => {
    if (token.startsWith('.')) return fileName.endsWith(token);
    if (token.endsWith('/*')) return fileType.startsWith(token.slice(0, -1));
    return fileType === token;
  });
}

function formatAcceptedTypes(accept: string): string {
  const tokens = (accept || '')
    .split(',')
    .map((t) => t.trim())
    .filter(Boolean);
  if (!tokens.length) return '';
  if (tokens.length === 1) return tokens[0];
  return `${tokens.slice(0, -1).join(', ')} or ${tokens[tokens.length - 1]}`;
}

/**
 * Adds HTML5 drag-and-drop file handling with extension/MIME validation and
 * flicker-free `.is-dragging` host state to any dropzone or file-picker element.
 */
@Directive({
  selector: '[appFileDrop]',
  standalone: true,
})
export class UiFileDropDirective {
  @Input() accept = '';
  @Input() dropDisabled = false;

  @Output() fileDrop = new EventEmitter<File>();
  @Output() fileDropError = new EventEmitter<string>();
  @Output() dragStateChange = new EventEmitter<boolean>();

  @HostBinding('class.is-dragging') isDragging = false;
  private dragDepth = 0;

  private setDragging(next: boolean): void {
    if (this.isDragging === next) return;
    this.isDragging = next;
    this.dragStateChange.emit(next);
  }

  @HostListener('dragenter', ['$event'])
  onDragEnter(event: DragEvent): void {
    event.preventDefault();
    event.stopPropagation();
    if (this.dropDisabled) return;
    this.dragDepth += 1;
    this.setDragging(true);
  }

  @HostListener('dragover', ['$event'])
  onDragOver(event: DragEvent): void {
    event.preventDefault();
    event.stopPropagation();
    if (this.dropDisabled) {
      if (event.dataTransfer) event.dataTransfer.dropEffect = 'none';
      return;
    }
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    this.setDragging(true);
  }

  @HostListener('dragleave', ['$event'])
  onDragLeave(event: DragEvent): void {
    event.preventDefault();
    event.stopPropagation();
    this.dragDepth = Math.max(0, this.dragDepth - 1);
    if (this.dragDepth === 0) {
      this.setDragging(false);
    }
  }

  @HostListener('drop', ['$event'])
  onDrop(event: DragEvent): void {
    event.preventDefault();
    event.stopPropagation();
    this.dragDepth = 0;
    this.setDragging(false);
    if (this.dropDisabled) return;

    const file = event.dataTransfer?.files?.[0];
    if (!file) return;

    if (!isFileAccepted(file, this.accept)) {
      const allowed = formatAcceptedTypes(this.accept);
      this.fileDropError.emit(allowed ? `Unsupported file type. Please drop a ${allowed} file.` : 'Unsupported file type.');
      return;
    }

    this.fileDrop.emit(file);
  }
}
