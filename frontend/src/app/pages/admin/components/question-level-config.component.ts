import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { DifficultyCounts, QuestionAvailability } from '../../../services/admin.service';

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
  imports: [CommonModule, FormsModule],
  template: `
    <div class="level-card">
      <div class="level-head">
        <div>
          <strong>Difficulty Level Distribution (L1 / L2 / L3)</strong>
          <small>
            Classify how many questions to pick from L1 (Easy), L2 (Medium), and L3 (Hard) within selected categories. Leave all 0 to pick any mix up to Total Questions.
          </small>
        </div>
        <span class="db-pill" *ngIf="availability">
          {{ loadingAvailability ? 'Checking DB...' : ('DB Total: ' + availability.total) }}
        </span>
      </div>

      <div class="total-row" *ngIf="showTotalInput">
        <div class="field-mini">
          <label>Total Questions in Exam</label>
          <input
            type="number"
            min="1"
            max="100"
            [ngModel]="totalQuestions"
            (ngModelChange)="onTotalInput($event)"
          />
          <small class="db-hint" *ngIf="availability">
            Available in DB (all levels): <strong>{{ availability.total }}</strong>
          </small>
        </div>
      </div>

      <div class="level-grid">
        <div class="level-box" [class.invalid]="availability && difficultyCounts.Easy > availability.easy">
          <label>L1 &middot; Easy</label>
          <input
            type="number"
            min="0"
            max="100"
            [ngModel]="difficultyCounts.Easy"
            (ngModelChange)="onCountInput('Easy', $event)"
          />
          <small class="db-hint" [class.over]="availability && difficultyCounts.Easy > availability.easy">
            Available in DB: <strong>{{ availability ? availability.easy : '—' }}</strong>
          </small>
        </div>

        <div class="level-box" [class.invalid]="availability && difficultyCounts.Medium > availability.medium">
          <label>L2 &middot; Medium</label>
          <input
            type="number"
            min="0"
            max="100"
            [ngModel]="difficultyCounts.Medium"
            (ngModelChange)="onCountInput('Medium', $event)"
          />
          <small class="db-hint" [class.over]="availability && difficultyCounts.Medium > availability.medium">
            Available in DB: <strong>{{ availability ? availability.medium : '—' }}</strong>
          </small>
        </div>

        <div class="level-box" [class.invalid]="availability && difficultyCounts.Hard > availability.hard">
          <label>L3 &middot; Hard</label>
          <input
            type="number"
            min="0"
            max="100"
            [ngModel]="difficultyCounts.Hard"
            (ngModelChange)="onCountInput('Hard', $event)"
          />
          <small class="db-hint" [class.over]="availability && difficultyCounts.Hard > availability.hard">
            Available in DB: <strong>{{ availability ? availability.hard : '—' }}</strong>
          </small>
        </div>
      </div>

      <div class="summary-strip" *ngIf="levelSum > 0">
        <span>Selected sum: <strong>L1 + L2 + L3 = {{ levelSum }}</strong> (Total Questions: <strong>{{ totalQuestions }}</strong>)</span>
        <button
          type="button"
          class="sync-btn"
          *ngIf="levelSum !== totalQuestions"
          (click)="syncTotalToSum()"
        >
          Match Total to {{ levelSum }}
        </button>
      </div>

      <div class="conflict-err" *ngIf="validationError">{{ validationError }}</div>
      <div class="soft-warn" *ngIf="!validationError && levelSum === 0 && availability && totalQuestions > availability.total">
        Note: Total Questions ({{ totalQuestions }}) exceeds {{ availability.total }} available question(s) for these categories; exam will use all {{ availability.total }} available.
      </div>
    </div>
  `,
  styles: [`
    .level-card {
      margin-top: 12px;
      padding: 12px 14px;
      border-radius: 10px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
    }
    .level-head {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 10px;
      margin-bottom: 10px;
      strong { display: block; font-size: 0.86rem; margin-bottom: 2px; }
      small { display: block; font-size: 0.76rem; color: var(--text-muted); line-height: 1.35; }
    }
    .db-pill {
      flex-shrink: 0;
      padding: 3px 10px;
      border-radius: 999px;
      background: rgba(59,130,246,0.14);
      color: var(--accent);
      font-size: 0.75rem;
      font-weight: 700;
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
export class QuestionLevelConfigComponent {
  @Input() totalQuestions = 10;
  @Input() difficultyCounts: DifficultyCounts = { Easy: 0, Medium: 0, Hard: 0 };
  @Input() availability: QuestionAvailability | null = null;
  @Input() loadingAvailability = false;
  @Input() showTotalInput = false;

  @Output() totalQuestionsChange = new EventEmitter<number>();
  @Output() difficultyCountsChange = new EventEmitter<DifficultyCounts>();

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
}
