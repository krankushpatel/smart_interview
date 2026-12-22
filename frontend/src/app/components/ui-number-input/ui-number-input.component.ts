import { Component, ElementRef, EventEmitter, Input, Output, ViewChild, forwardRef } from '@angular/core';
import { CommonModule } from '@angular/common';
import { ControlValueAccessor, NG_VALUE_ACCESSOR } from '@angular/forms';

@Component({
  selector: 'app-ui-number-input',
  standalone: true,
  imports: [CommonModule],
  providers: [
    {
      provide: NG_VALUE_ACCESSOR,
      useExisting: forwardRef(() => UiNumberInputComponent),
      multi: true,
    },
  ],
  template: `
    <div
      class="ui-num-wrap"
      [class.is-compact]="compact"
      [class.is-secondary]="surface === 'secondary'"
      [class.is-bold]="bold"
      [class.is-invalid]="invalid"
      [class.is-disabled]="disabled"
    >
      <input
        #numInput
        type="number"
        class="ui-num-field"
        [value]="displayValue"
        [attr.min]="min ?? null"
        [attr.max]="max ?? null"
        [attr.step]="step"
        [placeholder]="placeholder"
        [disabled]="disabled"
        [attr.aria-label]="ariaLabel || placeholder || null"
        (input)="onRawInput($event)"
        (blur)="onInputBlur()"
        (keydown.enter)="onEnterKey($event)"
      />
      <span class="ui-num-unit" *ngIf="unit">{{ unit }}</span>
      <div class="ui-num-steppers" aria-hidden="false">
        <button
          type="button"
          class="ui-num-btn"
          tabindex="-1"
          [disabled]="!canIncrement"
          aria-label="Increment value"
          (mousedown)="$event.preventDefault()"
          (click)="stepBy(1)"
        >
          <svg
            width="12"
            height="12"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <polyline points="18 15 12 9 6 15"></polyline>
          </svg>
        </button>
        <button
          type="button"
          class="ui-num-btn"
          tabindex="-1"
          [disabled]="!canDecrement"
          aria-label="Decrement value"
          (mousedown)="$event.preventDefault()"
          (click)="stepBy(-1)"
        >
          <svg
            width="12"
            height="12"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <polyline points="6 9 12 15 18 9"></polyline>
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

    .ui-num-wrap {
      display: flex;
      align-items: stretch;
      width: 100%;
      box-sizing: border-box;
      border-radius: 10px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
    }

    .ui-num-wrap.is-secondary {
      background: var(--bg-secondary);
    }

    .ui-num-wrap.is-compact {
      border-radius: 8px;
    }

    .ui-num-wrap.is-invalid {
      border-color: rgba(239, 68, 68, 0.7);
    }

    .ui-num-wrap:hover:not(.is-disabled) {
      border-color: rgba(148, 163, 184, 0.35);
    }

    .ui-num-wrap:focus-within:not(.is-disabled) {
      border-color: var(--focus-border, rgba(59, 130, 246, 0.72));
      box-shadow: none;
    }

    .ui-num-wrap.is-disabled {
      opacity: 0.55;
      cursor: not-allowed;
    }

    .ui-num-field {
      flex: 1;
      min-width: 0;
      width: 100%;
      border: none;
      background: transparent;
      color: var(--text-primary);
      font-family: inherit;
      font-size: 0.92rem;
      font-weight: 500;
      font-variant-numeric: tabular-nums;
      line-height: 1.3;
      padding: 9px 4px 9px 12px;
      outline: none;
      box-sizing: border-box;
      appearance: textfield;
      -moz-appearance: textfield;
    }

    .ui-num-field::-webkit-outer-spin-button,
    .ui-num-field::-webkit-inner-spin-button {
      -webkit-appearance: none;
      margin: 0;
    }

    .ui-num-field:disabled {
      cursor: not-allowed;
    }

    .is-compact .ui-num-field {
      padding: 7px 4px 7px 10px;
      font-size: 0.88rem;
    }

    .is-bold .ui-num-field {
      font-weight: 700;
    }

    .ui-num-unit {
      align-self: center;
      flex-shrink: 0;
      padding-right: 8px;
      font-size: 0.86rem;
      font-weight: 500;
      color: var(--text-secondary);
      user-select: none;
    }

    .ui-num-steppers {
      display: flex;
      flex-direction: column;
      justify-content: center;
      align-items: center;
      gap: 1px;
      padding: 3px 8px 3px 4px;
      flex-shrink: 0;
    }

    .is-compact .ui-num-steppers {
      padding: 2px 6px 2px 2px;
    }

    .ui-num-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 20px;
      height: 14px;
      padding: 0;
      border: none;
      border-radius: 4px;
      background: transparent;
      color: var(--text-secondary);
      cursor: pointer;
      transition: color 0.12s ease, background-color 0.12s ease;
    }

    .is-compact .ui-num-btn {
      width: 18px;
      height: 13px;
    }

    .ui-num-btn:hover:not(:disabled) {
      color: var(--text-primary);
      background: var(--accent-soft);
    }

    .ui-num-btn:active:not(:disabled) {
      color: var(--accent-text);
    }

    .ui-num-btn:disabled {
      opacity: 0.32;
      cursor: not-allowed;
    }
  `],
})
export class UiNumberInputComponent implements ControlValueAccessor {
  @Input() min?: number;
  @Input() max?: number;
  @Input() step = 1;
  @Input() disabled = false;
  @Input() compact = false;
  @Input() surface: 'primary' | 'secondary' = 'primary';
  @Input() bold = false;
  @Input() invalid = false;
  @Input() placeholder = '';
  @Input() unit = '';
  @Input() ariaLabel = '';
  @Output() committed = new EventEmitter<number | null>();

  @ViewChild('numInput') numInput?: ElementRef<HTMLInputElement>;

  displayValue = '';
  numericValue: number | null = null;

  private onChange: (val: number | null) => void = () => {};
  private onTouched: () => void = () => {};

  get canIncrement(): boolean {
    if (this.disabled) return false;
    if (this.max !== undefined && this.numericValue !== null) {
      return this.numericValue < this.max;
    }
    return true;
  }

  get canDecrement(): boolean {
    if (this.disabled) return false;
    if (this.min !== undefined && this.numericValue !== null) {
      return this.numericValue > this.min;
    }
    return true;
  }

  writeValue(val: any): void {
    if (val === null || val === undefined || val === '') {
      this.numericValue = null;
      this.displayValue = '';
    } else {
      const parsed = Number(val);
      if (Number.isFinite(parsed)) {
        this.numericValue = parsed;
        this.displayValue = String(parsed);
      } else {
        this.numericValue = null;
        this.displayValue = '';
      }
    }
    if (this.numInput?.nativeElement) {
      this.numInput.nativeElement.value = this.displayValue;
    }
  }

  registerOnChange(fn: (val: number | null) => void): void {
    this.onChange = fn;
  }

  registerOnTouched(fn: () => void): void {
    this.onTouched = fn;
  }

  setDisabledState(isDisabled: boolean): void {
    this.disabled = isDisabled;
  }

  onRawInput(event: Event): void {
    const raw = (event.target as HTMLInputElement).value;
    this.displayValue = raw;
    if (raw.trim() === '') {
      this.numericValue = null;
      this.onChange(null);
      return;
    }
    const parsed = Number(raw);
    if (Number.isFinite(parsed)) {
      this.numericValue = parsed;
      this.onChange(parsed);
    }
  }

  onInputBlur(): void {
    this.onTouched();
    this.committed.emit(this.numericValue);
  }

  onEnterKey(event: Event): void {
    event.preventDefault();
    (event.target as HTMLInputElement)?.blur();
  }

  stepBy(direction: 1 | -1): void {
    if (this.disabled) return;
    const stepVal = Number.isFinite(Number(this.step)) && Number(this.step) > 0 ? Number(this.step) : 1;
    const base =
      this.numericValue !== null
        ? this.numericValue
        : this.min !== undefined
          ? (direction > 0 ? this.min - stepVal : this.min)
          : 0;
    let next = Math.round((base + direction * stepVal) * 1e6) / 1e6;
    if (this.min !== undefined) next = Math.max(this.min, next);
    if (this.max !== undefined) next = Math.min(this.max, next);
    this.numericValue = next;
    this.displayValue = String(next);
    if (this.numInput?.nativeElement) {
      this.numInput.nativeElement.value = this.displayValue;
    }
    this.onChange(next);
    this.onTouched();
    this.committed.emit(next);
  }
}
