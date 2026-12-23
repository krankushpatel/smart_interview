import { Component, EventEmitter, Input, OnChanges, Output, SimpleChanges } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { DifficultyCounts, QuestionAvailability } from '../../../services/admin.service';
import { UiNumberInputComponent } from '../../../components/ui-number-input/ui-number-input.component';

export function getQuestionDistributionError(
  totalQuestions: number,
  counts: DifficultyCounts,
  availability: QuestionAvailability | null
): string {
  const e = Math.max(0, Math.floor(Number(counts?.Easy || 0)));
  const m = Math.max(0, Math.floor(Number(counts?.Medium || 0)));
  const h = Math.max(0, Math.floor(Number(counts?.Hard || 0)));
  const total = Math.max(1, Math.floor(Number(totalQuestions || 0)));
  const levelSum = e + m + h;

  if (levelSum === 0) {
    return '';
  }

  if (levelSum !== total) {
    return `Conflict: L1 (${e}) + L2 (${m}) + L3 (${h}) = ${levelSum}, which does not match Total Questions (${total}).`;
  }

  if (availability) {
    if (e > availability.easy) {
      return `Requested L1 (Easy) = ${e}, but only ${availability.easy} Easy question(s) are available in DB.`;
    }
    if (m > availability.medium) {
      return `Requested L2 (Medium) = ${m}, but only ${availability.medium} Medium question(s) are available in DB.`;
    }
    if (h > availability.hard) {
      return `Requested L3 (Hard) = ${h}, but only ${availability.hard} Hard question(s) are available in DB.`;
    }
  }
  return '';
}

@Component({
  selector: 'app-question-level-config',
  standalone: true,
  imports: [CommonModule, FormsModule, UiNumberInputComponent],
  template: `
    <div class="level-card" [class.is-expanded]="expanded">
      <div class="level-head-bar" (click)="expanded = !expanded">
        <div class="level-head-left">
          <strong class="level-title">Difficulty Level Distribution (L1 / L2 / L3)</strong>
          <div class="level-sub-summary">
            <ng-container *ngIf="levelSum > 0; else allLevelsTpl">
              <span class="level-chip">
                L1: {{ difficultyCounts.Easy }} &middot; L2: {{ difficultyCounts.Medium }} &middot; L3: {{ difficultyCounts.Hard }} (Total: {{ totalQuestions }})
              </span>
              <span *ngIf="availability" style="margin-left: 8px;">
                &middot; DB Total: {{ loadingAvailability ? '...' : availability.total }}
              </span>
            </ng-container>
            <ng-template #allLevelsTpl>
              {{ showTotalInput ? ('Total: ' + totalQuestions + ' Qs · ') : '' }}All levels
              <ng-container *ngIf="availability">
                &middot; DB Total: {{ loadingAvailability ? '...' : availability.total }}
              </ng-container>
            </ng-template>
          </div>
        </div>
        <button
          type="button"
          class="btn-toggle"
          (click)="$event.stopPropagation(); expanded = !expanded"
          [attr.aria-expanded]="expanded"
        >
          <span>{{ expanded ? 'Done' : 'Edit' }}</span>
          <svg
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.2"
            stroke-linecap="round"
            stroke-linejoin="round"
            [class.rotated]="expanded"
            aria-hidden="true"
          >
            <polyline points="6 9 12 15 18 9"></polyline>
          </svg>
        </button>
      </div>

      <div class="conflict-err" *ngIf="!expanded && validationError">
        <span>{{ validationError }}</span>
        <button
          type="button"
          class="sync-btn"
          style="margin-left: 8px;"
          *ngIf="levelSum > 0"
          (click)="resetClassification()"
        >
          Clear Classification (0/0/0)
        </button>
      </div>

      <div class="level-body" *ngIf="expanded">
        <div class="level-body-note">
          Classify how many questions to pick from L1 (Easy), L2 (Medium), and L3 (Hard) within selected categories. Leave all 0 to pick from selected categories across all levels.
        </div>

        <div class="total-row" *ngIf="showTotalInput">
          <div class="field-mini">
            <label>Total Questions in Exam</label>
            <app-ui-number-input
              [compact]="true"
              surface="secondary"
              [min]="1"
              [max]="100"
              [ngModel]="totalQuestions"
              (ngModelChange)="onTotalInput($event)"
            ></app-ui-number-input>
            <small class="db-hint" *ngIf="availability">
              Available in DB (all levels): <strong>{{ availability.total }}</strong>
            </small>
          </div>
        </div>

        <div class="level-grid">
          <div class="level-box" [class.invalid]="availability && difficultyCounts.Easy > availability.easy">
            <label>L1 &middot; Easy</label>
            <app-ui-number-input
              [compact]="true"
              [bold]="true"
              [min]="0"
              [max]="100"
              [ngModel]="difficultyCounts.Easy"
              (ngModelChange)="onCountInput('Easy', $event)"
            ></app-ui-number-input>
            <small class="db-hint" [class.over]="availability && difficultyCounts.Easy > availability.easy">
              Available in DB: <strong>{{ availability ? availability.easy : '-' }}</strong>
            </small>
          </div>

          <div class="level-box" [class.invalid]="availability && difficultyCounts.Medium > availability.medium">
            <label>L2 &middot; Medium</label>
            <app-ui-number-input
              [compact]="true"
              [bold]="true"
              [min]="0"
              [max]="100"
              [ngModel]="difficultyCounts.Medium"
              (ngModelChange)="onCountInput('Medium', $event)"
            ></app-ui-number-input>
            <small class="db-hint" [class.over]="availability && difficultyCounts.Medium > availability.medium">
              Available in DB: <strong>{{ availability ? availability.medium : '-' }}</strong>
            </small>
          </div>

          <div class="level-box" [class.invalid]="availability && difficultyCounts.Hard > availability.hard">
            <label>L3 &middot; Hard</label>
            <app-ui-number-input
              [compact]="true"
              [bold]="true"
              [min]="0"
              [max]="100"
              [ngModel]="difficultyCounts.Hard"
              (ngModelChange)="onCountInput('Hard', $event)"
            ></app-ui-number-input>
            <small class="db-hint" [class.over]="availability && difficultyCounts.Hard > availability.hard">
              Available in DB: <strong>{{ availability ? availability.hard : '-' }}</strong>
            </small>
          </div>
        </div>

        <div class="summary-strip" *ngIf="levelSum > 0">
          <span>Selected sum: <strong>L1 + L2 + L3 = {{ levelSum }}</strong> (Total Questions: <strong>{{ totalQuestions }}</strong>)</span>
          <span style="display: inline-flex; gap: 6px; flex-wrap: wrap;">
            <button
              type="button"
              class="sync-btn"
              *ngIf="levelSum !== totalQuestions"
              (click)="syncTotalToSum()"
            >
              Match Total to {{ levelSum }}
            </button>
            <button
              type="button"
              class="sync-btn"
              (click)="resetClassification()"
            >
              Clear Classification (0/0/0)
            </button>
          </span>
        </div>

        <div class="conflict-err" *ngIf="validationError">{{ validationError }}</div>
        <div class="soft-warn" *ngIf="!validationError && levelSum === 0 && availability && totalQuestions > availability.total">
          Note: Total Questions ({{ totalQuestions }}) exceeds {{ availability.total }} available question(s) for these categories; exam will use all {{ availability.total }} available.
        </div>
      </div>
    </div>
  `,
  styles: [`
    .level-card {
      padding: 14px 16px;
      border-radius: 12px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
      &.is-expanded {
        border-color: var(--accent);
        box-shadow: 0 0 0 1px var(--accent-soft);
      }
    }
    .level-head-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      cursor: pointer;
    }
    .level-head-left {
      flex: 1;
      min-width: 0;
    }
    .level-title {
      display: block;
      font-size: 0.9rem;
      font-weight: 700;
      color: var(--text-primary);
      margin-bottom: 3px;
    }
    .level-sub-summary {
      font-size: 0.8rem;
      color: var(--text-muted);
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 4px;
    }
    .level-chip {
      display: inline-flex;
      align-items: center;
      padding: 2px 9px;
      border-radius: 999px;
      background: var(--accent-soft);
      border: 1px solid rgba(59,130,246,0.35);
      color: var(--accent-text);
      font-size: 0.76rem;
      font-weight: 700;
    }
    .btn-toggle {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 6px 12px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
      background: var(--bg-secondary);
      color: var(--text-primary);
      font-weight: 600;
      font-size: 0.8rem;
      cursor: pointer;
      flex-shrink: 0;
      transition: background-color 0.15s ease, border-color 0.15s ease;
      &:hover { background: var(--bg-elevated); border-color: rgba(59,130,246,0.45); }
      svg { transition: transform 0.15s ease; }
      svg.rotated { transform: rotate(180deg); }
    }
    .level-body {
      margin-top: 14px;
      padding-top: 14px;
      border-top: 1px solid var(--border-color);
    }
    .level-body-note {
      font-size: 0.78rem;
      color: var(--text-muted);
      line-height: 1.4;
      margin-bottom: 12px;
    }
    .total-row { margin-bottom: 10px; }
    .field-mini {
      max-width: 240px;
      label { display: block; font-size: 0.8rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 4px; }
      input { width: 100%; box-sizing: border-box; padding: 7px 10px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-primary); }
    }
    .level-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
      @media (max-width: 520px) { grid-template-columns: 1fr; }
    }
    .level-box {
      padding: 8px 10px;
      border-radius: 8px;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      label { display: block; font-size: 0.79rem; font-weight: 700; color: var(--text-secondary); margin-bottom: 5px; }
      input { width: 100%; box-sizing: border-box; padding: 7px 9px; border-radius: 7px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); font-weight: 600; }
      &.invalid { border-color: rgba(239,68,68,0.65); }
    }
    .db-hint {
      display: block;
      margin-top: 5px;
      font-size: 0.74rem;
      color: var(--text-muted);
      &.over { color: var(--danger); font-weight: 600; }
    }
    .summary-strip {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      margin-top: 10px;
      font-size: 0.78rem;
      color: var(--text-secondary);
    }
    .sync-btn {
      padding: 4px 10px;
      border-radius: 7px;
      border: 1px solid rgba(59,130,246,0.45);
      background: rgba(59,130,246,0.14);
      color: var(--accent);
      font-size: 0.76rem;
      font-weight: 700;
      cursor: pointer;
    }
    .conflict-err {
      margin-top: 8px;
      padding: 8px 10px;
      border-radius: 8px;
      background: rgba(239,68,68,0.14);
      color: var(--danger);
      font-size: 0.8rem;
      font-weight: 600;
    }
    .soft-warn {
      margin-top: 8px;
      padding: 7px 10px;
      border-radius: 8px;
      background: rgba(245,158,11,0.12);
      color: #f59e0b;
      font-size: 0.77rem;
    }
  `],
})
export class QuestionLevelConfigComponent implements OnChanges {
  @Input() totalQuestions = 10;
  @Input() difficultyCounts: DifficultyCounts = { Easy: 0, Medium: 0, Hard: 0 };
  @Input() availability: QuestionAvailability | null = null;
  @Input() loadingAvailability = false;
  @Input() showTotalInput = false;

  @Output() totalQuestionsChange = new EventEmitter<number>();
  @Output() difficultyCountsChange = new EventEmitter<DifficultyCounts>();

  expanded = false;

  ngOnChanges(changes: SimpleChanges): void {
    if (
      (changes['availability'] || changes['difficultyCounts'] || changes['totalQuestions']) &&
      this.validationError
    ) {
      this.expanded = true;
    }
  }

  get levelSum(): number {
    return (
      Math.max(0, Math.floor(Number(this.difficultyCounts?.Easy || 0))) +
      Math.max(0, Math.floor(Number(this.difficultyCounts?.Medium || 0))) +
      Math.max(0, Math.floor(Number(this.difficultyCounts?.Hard || 0)))
    );
  }

  get validationError(): string {
    return getQuestionDistributionError(this.totalQuestions, this.difficultyCounts, this.availability);
  }

  onTotalInput(val: number): void {
    const clean = Math.max(1, Math.min(100, Math.floor(Number(val || 1))));
    this.totalQuestionsChange.emit(clean);
  }

  onCountInput(level: keyof DifficultyCounts, val: number): void {
    const clean = Math.max(0, Math.min(100, Math.floor(Number(val || 0))));
    const next: DifficultyCounts = {
      Easy: Number(this.difficultyCounts?.Easy || 0),
      Medium: Number(this.difficultyCounts?.Medium || 0),
      Hard: Number(this.difficultyCounts?.Hard || 0),
      [level]: clean,
    };
    this.difficultyCountsChange.emit(next);
  }

  syncTotalToSum(): void {
    if (this.levelSum >= 1) {
      this.totalQuestionsChange.emit(Math.min(100, this.levelSum));
    }
  }

  resetClassification(): void {
    this.difficultyCountsChange.emit({ Easy: 0, Medium: 0, Hard: 0 });
  }
}
