import {
  Component,
  ElementRef,
  HostListener,
  Input,
  OnChanges,
  OnDestroy,
  SimpleChanges,
  ViewChild,
  forwardRef,
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { ControlValueAccessor, NG_VALUE_ACCESSOR } from '@angular/forms';

export interface UiSelectOption {
  value: any;
  label: string;
  dotColor?: string;
}

const ACTIVE_SELECTS = new Set<UiSelectComponent>();

@Component({
  selector: 'app-ui-select',
  standalone: true,
  imports: [CommonModule],
  providers: [
    {
      provide: NG_VALUE_ACCESSOR,
      useExisting: forwardRef(() => UiSelectComponent),
      multi: true,
    },
  ],
  template: `
    <div
      class="ui-select-wrap"
      [class.is-open]="isOpen"
      [class.is-compact]="compact"
      [class.is-borderless]="borderless"
      [class.is-disabled]="disabled"
    >
      <button
        #triggerBtn
        type="button"
        class="ui-select-trigger"
        [disabled]="disabled"
        [attr.aria-label]="ariaLabel || placeholder"
        [attr.aria-expanded]="isOpen"
        aria-haspopup="listbox"
        (click)="toggle($event)"
        (keydown)="onTriggerKeydown($event)"
      >
        <svg
          *ngIf="leadingIcon === 'clock'"
          class="ui-select-leading"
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
          <circle cx="12" cy="12" r="10"></circle>
          <polyline points="12 6 12 12 16 14"></polyline>
        </svg>
        <span
          class="opt-dot"
          *ngIf="selectedOption?.dotColor"
          [style.background]="selectedOption!.dotColor"
          aria-hidden="true"
        ></span>
        <span class="ui-select-label" [class.is-placeholder]="!selectedOption">{{ selectedLabel }}</span>
        <svg
          *ngIf="!borderless"
          class="ui-select-chevron"
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2.4"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <polyline points="6 9 12 15 18 9"></polyline>
        </svg>
      </button>

      <div
        #menuPanel
        *ngIf="isOpen"
        class="ui-select-menu"
        role="listbox"
        [style.top]="menuTop"
        [style.bottom]="menuBottom"
        [style.left.px]="menuLeft"
        [style.minWidth.px]="menuMinWidth"
        [style.maxHeight.px]="menuMaxHeight"
        (click)="$event.stopPropagation()"
      >
        <button
          *ngFor="let opt of normalizedOptions; let idx = index; trackBy: trackByOption"
          type="button"
          role="option"
          class="ui-select-opt"
          [class.selected]="isSelected(opt)"
          [class.highlighted]="idx === highlightedIndex"
          [attr.aria-selected]="isSelected(opt)"
          (click)="selectOption(opt)"
        >
          <span
            class="opt-dot"
            *ngIf="opt.dotColor"
            [style.background]="opt.dotColor"
            aria-hidden="true"
          ></span>
          <span class="opt-text">{{ opt.label }}</span>
          <svg
            *ngIf="isSelected(opt)"
            class="opt-check"
            width="15"
            height="15"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <polyline points="20 6 9 17 4 12"></polyline>
          </svg>
        </button>
      </div>
    </div>
  `,
  styles: [`
    :host {
      display: block;
      width: 100%;
      min-width: 0;
    }

    .ui-select-wrap {
      position: relative;
      width: 100%;
    }

    .ui-select-trigger {
      width: 100%;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      padding: 9px 12px;
      border-radius: 10px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      color: var(--text-primary);
      font-family: inherit;
      font-size: 0.9rem;
      font-weight: 500;
      line-height: 1.3;
      cursor: pointer;
      text-align: left;
      transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
      box-sizing: border-box;
    }

    .ui-select-leading {
      flex-shrink: 0;
      color: var(--text-secondary);
    }

    .ui-select-trigger:hover:not(:disabled) {
      border-color: rgba(148, 163, 184, 0.35);
    }

    .is-open .ui-select-trigger,
    .ui-select-trigger:focus,
    .ui-select-trigger:focus-visible {
      outline: none;
      border-color: var(--focus-border, rgba(59, 130, 246, 0.72));
      box-shadow: none;
    }

    .is-disabled .ui-select-trigger {
      opacity: 0.55;
      cursor: not-allowed;
    }

    .is-compact .ui-select-trigger {
      padding: 6px 10px;
      border-radius: 8px;
      font-size: 0.84rem;
      font-weight: 600;
    }

    .is-borderless .ui-select-trigger {
      border: none;
      background: transparent;
      padding: 5px 4px;
      box-shadow: none;
      font-weight: 600;
      font-variant-numeric: tabular-nums;
      justify-content: center;
      text-align: center;
    }

    .ui-select-label {
      flex: 1;
      min-width: 0;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;

      &.is-placeholder {
        color: var(--text-muted);
        font-weight: 500;
      }
    }

    .opt-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      flex-shrink: 0;
    }

    .is-borderless .ui-select-label {
      text-align: center;
    }

    .ui-select-chevron {
      flex-shrink: 0;
      color: var(--text-secondary);
      transition: transform 0.16s ease, color 0.16s ease;
    }

    .is-open .ui-select-chevron {
      transform: rotate(180deg);
      color: var(--accent-text);
    }

    .ui-select-menu {
      position: fixed;
      z-index: 1600;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 5px;
      box-shadow: 0 14px 36px rgba(2, 6, 23, 0.48);
      overflow-y: auto;
      box-sizing: border-box;
      display: flex;
      flex-direction: column;
      gap: 2px;
    }

    .ui-select-opt {
      width: 100%;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      padding: 9px 12px;
      border: none;
      border-radius: 8px;
      background: transparent;
      color: var(--text-secondary);
      font-family: inherit;
      font-size: 0.88rem;
      font-weight: 500;
      line-height: 1.35;
      text-align: left;
      cursor: pointer;
      transition: background-color 0.12s ease, color 0.12s ease;
      box-sizing: border-box;
    }

    .ui-select-opt + .ui-select-opt {
      border-top: 1px solid rgba(148, 163, 184, 0.12);
    }

    .ui-select-opt:hover,
    .ui-select-opt.highlighted {
      background: var(--bg-elevated);
      color: var(--text-primary);
    }

    .ui-select-opt.selected {
      background: #1e40af;
      color: #ffffff;
      font-weight: 600;
      border-top-color: transparent;
    }

    .ui-select-opt.selected + .ui-select-opt {
      border-top-color: transparent;
    }

    :host-context([data-theme='light']) .ui-select-opt.selected {
      background: var(--accent);
      color: #ffffff;
    }

    .opt-text {
      flex: 1;
      min-width: 0;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .opt-check {
      flex-shrink: 0;
      color: rgba(255, 255, 255, 0.95);
    }
  `],
})
export class UiSelectComponent implements ControlValueAccessor, OnChanges, OnDestroy {
  @Input() options: any[] = [];
  @Input() prefixOptions: UiSelectOption[] = [];
  @Input() optionLabelKey = 'label';
  @Input() optionValueKey = 'value';
  @Input() optionPrefix = '';
  @Input() placeholder = 'Select...';
  @Input() compact = false;
  @Input() borderless = false;
  @Input() leadingIcon: 'clock' | '' = '';
  @Input() disabled = false;
  @Input() ariaLabel = '';

  @ViewChild('triggerBtn') triggerBtn?: ElementRef<HTMLButtonElement>;
  @ViewChild('menuPanel') menuPanel?: ElementRef<HTMLDivElement>;

  isOpen = false;
  highlightedIndex = -1;
  value: any = '';
  normalizedOptions: UiSelectOption[] = [];

  menuTop: string | null = null;
  menuBottom: string | null = null;
  menuLeft = 0;
  menuMinWidth = 160;
  menuMaxHeight = 280;

  private onChange: (val: any) => void = () => {};
  private onTouched: () => void = () => {};

  constructor(private hostEl: ElementRef<HTMLElement>) {
    ACTIVE_SELECTS.add(this);
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (
      changes['options'] ||
      changes['prefixOptions'] ||
      changes['optionLabelKey'] ||
      changes['optionValueKey'] ||
      changes['optionPrefix']
    ) {
      this.rebuildOptions();
    }
  }

  ngOnDestroy(): void {
    ACTIVE_SELECTS.delete(this);
  }

  private rebuildOptions(): void {
    const out: UiSelectOption[] = [];
    for (const p of this.prefixOptions || []) {
      out.push({ value: p.value, label: p.label });
    }
    for (const item of this.options || []) {
      if (item !== null && typeof item === 'object') {
        const val = item[this.optionValueKey];
        const rawLabel = item[this.optionLabelKey];
        const label = `${this.optionPrefix}${rawLabel ?? val ?? ''}`;
        const dotColor = item.dotColor ? String(item.dotColor) : undefined;
        out.push({ value: val, label, ...(dotColor ? { dotColor } : {}) });
      } else {
        out.push({ value: item, label: `${this.optionPrefix}${item}` });
      }
    }
    const same =
      out.length === this.normalizedOptions.length &&
      out.every(
        (o, i) =>
          o.value === this.normalizedOptions[i].value &&
          o.label === this.normalizedOptions[i].label &&
          o.dotColor === this.normalizedOptions[i].dotColor
      );
    if (!same) {
      this.normalizedOptions = out;
    }
  }

  trackByOption(idx: number, opt: UiSelectOption): string {
    return `${idx}::${String(opt.value)}::${opt.label}`;
  }

  get selectedOption(): UiSelectOption | undefined {
    return this.normalizedOptions.find((o) => this.isSelected(o));
  }

  get selectedLabel(): string {
    return this.selectedOption?.label ?? this.placeholder;
  }

  isSelected(opt: UiSelectOption): boolean {
    return opt.value === this.value;
  }

  writeValue(val: any): void {
    this.value = val;
  }

  registerOnChange(fn: (val: any) => void): void {
    this.onChange = fn;
  }

  registerOnTouched(fn: () => void): void {
    this.onTouched = fn;
  }

  setDisabledState(isDisabled: boolean): void {
    this.disabled = isDisabled;
  }

  toggle(event: MouseEvent): void {
    event.stopPropagation();
    if (this.disabled) return;
    if (this.isOpen) {
      this.close();
      return;
    }
    for (const inst of ACTIVE_SELECTS) {
      if (inst !== this) inst.close();
    }
    this.updateMenuPosition();
    this.highlightedIndex = Math.max(
      0,
      this.normalizedOptions.findIndex((o) => this.isSelected(o))
    );
    this.isOpen = true;
  }

  close(): void {
    if (!this.isOpen) return;
    this.isOpen = false;
    this.onTouched();
  }

  selectOption(opt: UiSelectOption): void {
    this.value = opt.value;
    this.onChange(opt.value);
    this.close();
  }

  onTriggerKeydown(event: KeyboardEvent): void {
    if (this.disabled) return;
    if (event.key === 'Escape') {
      this.close();
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!this.isOpen) {
        this.updateMenuPosition();
        this.isOpen = true;
        this.highlightedIndex = Math.max(
          0,
          this.normalizedOptions.findIndex((o) => this.isSelected(o))
        );
        return;
      }
      const len = this.normalizedOptions.length;
      if (len === 0) return;
      const delta = event.key === 'ArrowDown' ? 1 : -1;
      this.highlightedIndex = (this.highlightedIndex + delta + len) % len;
      return;
    }
    if (event.key === ' ' || event.key === 'Spacebar') {
      event.preventDefault();
      if (!this.isOpen) {
        this.updateMenuPosition();
        this.isOpen = true;
        this.highlightedIndex = Math.max(
          0,
          this.normalizedOptions.findIndex((o) => this.isSelected(o))
        );
      } else if (this.highlightedIndex >= 0) {
        const chosen = this.normalizedOptions[this.highlightedIndex];
        if (chosen) this.selectOption(chosen);
      } else {
        this.close();
      }
      return;
    }
    if (event.key === 'Enter' && this.isOpen && this.highlightedIndex >= 0) {
      event.preventDefault();
      const chosen = this.normalizedOptions[this.highlightedIndex];
      if (chosen) this.selectOption(chosen);
    }
  }

  private updateMenuPosition(): void {
    const btn = this.triggerBtn?.nativeElement;
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    const minW = this.borderless ? 76 : this.compact ? 115 : 160;
    const width = Math.max(rect.width, minW);
    const estH = Math.min(280, Math.max(1, this.normalizedOptions.length) * 40 + 14);
    const spaceBelow = window.innerHeight - rect.bottom - 12;
    const spaceAbove = rect.top - 12;

    if (spaceBelow < estH && spaceAbove > spaceBelow) {
      this.menuTop = null;
      this.menuBottom = `${Math.round(window.innerHeight - rect.top + 6)}px`;
      this.menuMaxHeight = Math.max(120, Math.min(280, Math.floor(spaceAbove)));
    } else {
      this.menuBottom = null;
      this.menuTop = `${Math.round(rect.bottom + 6)}px`;
      this.menuMaxHeight = Math.max(120, Math.min(280, Math.floor(spaceBelow)));
    }

    this.menuMinWidth = Math.round(width);
    this.menuLeft = Math.round(Math.max(10, Math.min(rect.left, window.innerWidth - width - 10)));
  }

  @HostListener('document:mousedown', ['$event'])
  onDocumentClick(event: MouseEvent): void {
    if (!this.isOpen) return;
    const target = event.target as Node | null;
    if (target && !this.hostEl.nativeElement.contains(target)) {
      this.close();
    }
  }

  @HostListener('document:keydown.escape')
  onEscape(): void {
    this.close();
  }

  @HostListener('window:resize')
  onWindowResize(): void {
    this.close();
  }

  @HostListener('document:scroll', ['$event'])
  onDocumentScroll(event: Event): void {
    if (!this.isOpen) return;
    const target = event.target as Node | null;
    if (target && this.menuPanel?.nativeElement?.contains(target)) {
      return;
    }
    this.close();
  }
}
