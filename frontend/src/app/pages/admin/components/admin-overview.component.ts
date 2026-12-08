import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';

interface KpiCardItem {
  key: 'total_students' | 'total_questions' | 'total_submissions' | 'active_exams' | 'total_groups';
  label: string;
  target: string;
  icon: 'students' | 'questions' | 'submissions' | 'live' | 'groups';
}

interface GradeBarItem {
  key: 'excellent' | 'pass' | 'failed' | 'flagged';
  label: string;
  range: string;
  count: number;
  percent: number;
  heightPct: number;
  barColor: string;
  barGradient: string;
}

@Component({
  selector: 'app-admin-overview',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="stats-grid">
      <button
        type="button"
        class="stat-card"
        *ngFor="let card of kpiCards"
        (click)="navigate.emit(card.target)"
        [class.is-live]="card.key === 'active_exams' && (stats?.active_exams || 0) > 0"
        [attr.aria-label]="'Open ' + card.label"
      >
        <div class="stat-card-top">
          <span class="stat-count-wrap">
            <span class="stat-count">{{ stats?.[card.key] || 0 }}</span>
            <span class="live-dot" *ngIf="card.key === 'active_exams' && (stats?.active_exams || 0) > 0" aria-hidden="true"></span>
          </span>
          <span class="stat-icon-box" [class.live]="card.key === 'active_exams' && (stats?.active_exams || 0) > 0" aria-hidden="true">
            <ng-container [ngSwitch]="card.icon">
              <svg *ngSwitchCase="'students'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"></path>
                <circle cx="9" cy="7" r="4"></circle>
                <path d="M22 21v-2a4 4 0 0 0-3-3.87"></path>
                <path d="M16 3.13a4 4 0 0 1 0 7.75"></path>
              </svg>
              <svg *ngSwitchCase="'questions'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"></path>
                <path d="M9 9h6"></path>
                <path d="M9 13h6"></path>
              </svg>
              <svg *ngSwitchCase="'submissions'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"></path>
                <path d="M14 2v6h6"></path>
                <path d="m9 15 2 2 4-4"></path>
              </svg>
              <svg *ngSwitchCase="'live'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M22 12h-4l-3 9L9 3l-3 9H2"></path>
              </svg>
              <svg *ngSwitchCase="'groups'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <rect width="7" height="7" x="3" y="3" rx="1"></rect>
                <rect width="7" height="7" x="14" y="3" rx="1"></rect>
                <rect width="7" height="7" x="14" y="14" rx="1"></rect>
                <rect width="7" height="7" x="3" y="14" rx="1"></rect>
              </svg>
            </ng-container>
          </span>
        </div>
        <div class="stat-bottom">
          <span class="stat-label">{{ card.label }}</span>
          <span class="stat-arrow" aria-hidden="true">&rsaquo;</span>
        </div>
      </button>
    </div>

    <div class="panel chart-panel">
      <div class="panel-header">
        <h2>Performance &amp; Evaluation Overview</h2>
      </div>

      <div class="breakdown-card">
        <div class="breakdown-head">
          <span class="breakdown-title">Evaluation Grades Breakdown</span>
          <div class="breakdown-meta">
            <span class="avg-score-pill">
              Avg Score: <strong>{{ averageScoreDisplay }}%</strong>
            </span>
            <span class="graded-legend">
              <span class="legend-dot"></span>
              Graded Candidates <strong>({{ totalOutcomes }})</strong>
            </span>
          </div>
        </div>

        <div class="empty-chart-note" *ngIf="totalOutcomes === 0">
          No graded exams yet — results will appear once candidates complete an exam.
        </div>

        <div class="bar-chart-shell">
          <div class="y-axis" aria-hidden="true">
            <span *ngFor="let tick of yTicks">{{ tick }}</span>
          </div>

          <div class="plot-area">
            <div class="grid-lines" aria-hidden="true">
              <div class="grid-line" *ngFor="let tick of yTicks"></div>
            </div>

            <div class="bars-grid">
              <button
                type="button"
                class="bar-col"
                *ngFor="let bar of bars"
                (click)="navigate.emit('submissions')"
                [title]="bar.label + ' (' + bar.range + '): ' + bar.count + ' (' + bar.percent + '%) — View submissions'"
                [attr.aria-label]="bar.label + ': ' + bar.count + ' candidates (' + bar.percent + '%). Click to view submissions.'"
              >
                <div class="bar-track">
                  <div class="bar-value-row" [style.bottom]="bar.count > 0 ? bar.heightPct + '%' : '5px'">
                    <span class="bar-count" [style.color]="bar.count > 0 ? bar.barColor : 'var(--text-muted)'">
                      {{ bar.count }}
                    </span>
                    <span class="bar-pct" *ngIf="totalOutcomes > 0">{{ bar.percent }}%</span>
                  </div>
                  <div
                    class="bar-fill"
                    [class.zero]="bar.count === 0"
                    [style.height.%]="bar.count > 0 ? bar.heightPct : 0"
                    [style.background]="bar.count > 0 ? bar.barGradient : bar.barColor"
                  ></div>
                </div>
              </button>
            </div>
          </div>

          <div class="x-axis">
            <div class="x-label-col" *ngFor="let bar of bars">
              <span class="x-title">
                <span class="x-dot" [style.background]="bar.barColor"></span>
                <span>{{ bar.label }}</span>
              </span>
              <span class="x-range">{{ bar.range }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  `,
  styles: [`
    :host {
      @media (min-width: 861px) {
        flex: 1;
        min-height: 0;
        display: flex;
        flex-direction: column;
      }
    }

    .stats-grid {
      display: grid;
      grid-template-columns: repeat(5, minmax(0, 1fr));
      gap: 12px;
      margin-bottom: 14px;
      flex-shrink: 0;

      @media (max-width: 1080px) {
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr));
      }
    }

    .stat-card {
      width: 100%;
      text-align: left;
      font: inherit;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 14px;
      padding: 15px 16px;
      min-width: 0;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      gap: 10px;
      cursor: pointer;
      transition: transform 0.16s ease, border-color 0.18s ease, box-shadow 0.18s ease;

      &:hover {
        transform: translateY(-2px);
        border-color: rgba(59, 130, 246, 0.45);
        box-shadow: 0 8px 20px rgba(15, 23, 42, 0.12);

        .stat-arrow {
          color: var(--accent-text);
          transform: translateX(2px);
        }
      }

      &:focus-visible {
        outline: 2px solid var(--accent);
        outline-offset: 2px;
        border-color: var(--accent);
      }

      &.is-live {
        border-color: rgba(16, 185, 129, 0.35);
      }
    }

    .stat-card-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }

    .stat-count-wrap {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }

    .stat-count {
      display: block;
      font-size: 1.7rem;
      font-weight: 400;
      line-height: 1.1;
      color: var(--text-primary);
      font-variant-numeric: tabular-nums;
    }

    .live-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #10b981;
      box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.65);
      animation: livePulse 1.8s infinite;
      flex-shrink: 0;
    }

    @keyframes livePulse {
      0% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0.65); }
      70% { box-shadow: 0 0 0 7px rgba(16, 185, 129, 0); }
      100% { box-shadow: 0 0 0 0 rgba(16, 185, 129, 0); }
    }

    .stat-icon-box {
      width: 34px;
      height: 34px;
      border-radius: 9px;
      background: var(--bg-elevated);
      border: 1px solid var(--border-color);
      color: var(--text-secondary);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;

      &.live {
        background: rgba(16, 185, 129, 0.14);
        border-color: rgba(16, 185, 129, 0.3);
        color: #10b981;
      }
    }

    .stat-bottom {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      min-width: 0;
    }

    .stat-label {
      display: block;
      font-size: 0.88rem;
      font-weight: 700;
      line-height: 1.3;
      color: var(--text-primary);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }

    .stat-arrow {
      font-size: 1rem;
      line-height: 1;
      color: var(--text-muted);
      transition: color 0.15s ease, transform 0.15s ease;
      flex-shrink: 0;
    }

    .panel {
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 14px;
      padding: 16px 20px;
    }

    .chart-panel {
      flex: 1;
      min-height: 0;
      display: flex;
      flex-direction: column;
    }

    .panel-header {
      margin-bottom: 12px;
      flex-shrink: 0;

      h2 {
        margin: 0;
        font-size: 1.1rem;
        color: var(--text-primary);
      }
    }

    .breakdown-card {
      flex: 1;
      min-height: 0;
      display: flex;
      flex-direction: column;
      background: var(--bg-primary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 14px 18px;
    }

    .breakdown-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
      margin-bottom: 6px;
      flex-shrink: 0;
    }

    .breakdown-title {
      font-size: 0.94rem;
      font-weight: 700;
      color: var(--text-primary);
    }

    .breakdown-meta {
      display: flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
    }

    .avg-score-pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 3px 10px;
      border-radius: 999px;
      background: var(--accent-soft);
      border: 1px solid rgba(59, 130, 246, 0.25);
      color: var(--accent-text);
      font-size: 0.78rem;
      font-weight: 600;

      strong {
        color: var(--text-primary);
      }
    }

    .graded-legend {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--text-secondary);

      strong {
        color: var(--text-primary);
      }
    }

    .legend-dot {
      width: 9px;
      height: 9px;
      border-radius: 50%;
      background: #10b981;
      display: inline-block;
    }

    .empty-chart-note {
      font-size: 0.8rem;
      color: var(--text-muted);
      margin-bottom: 2px;
      flex-shrink: 0;
    }

    .bar-chart-shell {
      flex: 1;
      min-height: 0;
      display: grid;
      grid-template-columns: 30px minmax(0, 1fr);
      grid-template-rows: minmax(140px, 1fr) auto;
      column-gap: 12px;
      padding-top: 26px;
    }

    .y-axis {
      grid-column: 1;
      grid-row: 1;
      height: 100%;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      align-items: flex-end;
      line-height: 1;
      font-size: 0.74rem;
      font-weight: 600;
      color: var(--text-muted);
      user-select: none;
    }

    .plot-area {
      grid-column: 2;
      grid-row: 1;
      position: relative;
      height: 100%;
      min-height: 140px;
      border-bottom: 1px solid var(--border-color);

      @media (max-width: 860px) {
        height: 190px;
      }
    }

    .grid-lines {
      position: absolute;
      inset: 0;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      pointer-events: none;
    }

    .grid-line {
      width: 100%;
      border-top: 1px dashed var(--border-color);

      &:last-child {
        border-top: none;
      }
    }

    .bars-grid {
      position: relative;
      z-index: 1;
      height: 100%;
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 18px;
      padding: 0 12px;

      @media (max-width: 640px) {
        gap: 8px;
        padding: 0 4px;
      }
    }

    .bar-col {
      height: 100%;
      width: 100%;
      border: none;
      background: transparent;
      padding: 0;
      font: inherit;
      cursor: pointer;
      display: flex;
      align-items: flex-end;
      justify-content: center;
      outline: none;

      &:focus-visible .bar-track {
        outline: 2px solid var(--accent);
        outline-offset: 2px;
      }
    }

    .bar-track {
      position: relative;
      width: min(72px, 80%);
      height: 100%;
      border-radius: 10px 10px 3px 3px;
      transition: transform 0.18s ease, background-color 0.18s ease;
    }

    .bar-col:hover .bar-track {
      transform: translateY(-2px);
      background: rgba(148, 163, 184, 0.07);
    }

    .bar-value-row {
      position: absolute;
      left: 50%;
      transform: translateX(-50%);
      height: 20px;
      margin-bottom: 5px;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      white-space: nowrap;
      pointer-events: none;
    }

    .bar-count {
      font-size: 0.9rem;
      font-weight: 800;
    }

    .bar-pct {
      font-size: 0.72rem;
      font-weight: 600;
      color: var(--text-muted);

      @media (max-width: 520px) {
        display: none;
      }
    }

    .bar-fill {
      position: absolute;
      left: 0;
      right: 0;
      bottom: 0;
      border-radius: 10px 10px 3px 3px;
      transition: height 0.35s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.2s ease;

      &.zero {
        height: 4px !important;
        border-radius: 4px 4px 0 0;
        opacity: 0.38;
      }
    }

    .x-axis {
      grid-column: 2;
      grid-row: 2;
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 18px;
      padding: 8px 12px 0;

      @media (max-width: 640px) {
        gap: 8px;
        padding: 8px 4px 0;
      }
    }

    .x-label-col {
      display: flex;
      flex-direction: column;
      align-items: center;
      text-align: center;
      gap: 2px;
      min-width: 0;
    }

    .x-title {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      font-size: 0.82rem;
      font-weight: 700;
      color: var(--text-primary);
      line-height: 1.25;

      @media (max-width: 640px) {
        font-size: 0.72rem;
      }
    }

    .x-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      flex-shrink: 0;

      @media (max-width: 520px) {
        display: none;
      }
    }

    .x-range {
      font-size: 0.74rem;
      font-weight: 600;
      color: var(--text-muted);

      @media (max-width: 640px) {
        font-size: 0.68rem;
      }
    }
  `],
})
export class AdminOverviewComponent {
  @Input() stats: any = {};
  @Input() examSettings: any = {};
  @Output() navigate = new EventEmitter<string>();

  readonly kpiCards: readonly KpiCardItem[] = [
    { key: 'total_students', label: 'Total Students', target: 'students', icon: 'students' },
    { key: 'total_questions', label: 'Question Bank', target: 'questions', icon: 'questions' },
    { key: 'total_submissions', label: 'Submissions', target: 'submissions', icon: 'submissions' },
    { key: 'active_exams', label: 'Live Exams', target: 'live', icon: 'live' },
    { key: 'total_groups', label: 'Total Groups', target: 'students:groups', icon: 'groups' },
  ];

  get averageScoreDisplay(): number {
    const raw = Number(this.stats?.average_score ?? 0);
    return Number.isFinite(raw) ? Math.round(raw * 10) / 10 : 0;
  }

  private get breakdown(): any {
    return this.stats?.grade_breakdown || {};
  }

  get passThreshold(): number {
    const val = Number(this.breakdown.pass_threshold ?? this.examSettings?.pass_score_threshold ?? 55);
    return Number.isFinite(val) ? val : 55;
  }

  get excellentThreshold(): number {
    const raw = Number(this.breakdown.excellent_threshold ?? this.examSettings?.excellent_score_threshold ?? 70);
    const val = Number.isFinite(raw) ? raw : 70;
    return Math.max(this.passThreshold + 1, val);
  }

  private get passCount(): number {
    const b = this.breakdown;
    return Number(b.pass ?? b.passed ?? 0);
  }

  get totalOutcomes(): number {
    const b = this.breakdown;
    const rawExplicit = b.total_graded ?? b.graded_candidates;
    if (rawExplicit !== undefined && rawExplicit !== null) {
      const explicit = Number(rawExplicit);
      if (Number.isFinite(explicit)) return explicit;
    }
    return (
      Number(b.excellent || 0) +
      this.passCount +
      Number(b.needs_review || 0) +
      Number(b.flagged_terminated || 0)
    );
  }

  private get yMax(): number {
    const b = this.breakdown;
    const maxVal = Math.max(
      Number(b.excellent || 0),
      this.passCount,
      Number(b.needs_review || 0),
      Number(b.flagged_terminated || 0),
      0
    );
    if (maxVal <= 4) return 4;
    const step = Math.ceil(maxVal / 4);
    return step * 4;
  }

  get yTicks(): number[] {
    const max = this.yMax;
    return [max, Math.round(max * 0.75), Math.round(max * 0.5), Math.round(max * 0.25), 0];
  }

  get bars(): GradeBarItem[] {
    const b = this.breakdown;
    const total = this.totalOutcomes;
    const maxScale = this.yMax;
    const items: Array<{
      key: GradeBarItem['key'];
      label: string;
      range: string;
      count: number;
      barColor: string;
      barGradient: string;
    }> = [
      {
        key: 'excellent',
        label: 'Excellent',
        range: `${this.excellentThreshold}%+`,
        count: Number(b.excellent || 0),
        barColor: '#10b981',
        barGradient: 'linear-gradient(180deg, #34d399 0%, #10b981 100%)',
      },
      {
        key: 'pass',
        label: 'Pass',
        range: `${this.passThreshold}%–${this.excellentThreshold - 1}%`,
        count: this.passCount,
        barColor: 'var(--accent)',
        barGradient: 'linear-gradient(180deg, var(--accent) 0%, var(--accent-hover) 100%)',
      },
      {
        key: 'failed',
        label: 'Needs Improvement',
        range: `<${this.passThreshold}%`,
        count: Number(b.needs_review || 0),
        barColor: '#f59e0b',
        barGradient: 'linear-gradient(180deg, #fbbf24 0%, #f59e0b 100%)',
      },
      {
        key: 'flagged',
        label: 'Flagged / Terminated',
        range: 'Proctored / Admin',
        count: Number(b.flagged_terminated || 0),
        barColor: 'var(--danger)',
        barGradient: 'linear-gradient(180deg, #f87171 0%, var(--danger) 100%)',
      },
    ];

    return items.map((item) => ({
      ...item,
      percent: total > 0 ? Math.round((item.count / total) * 100) : 0,
      heightPct: item.count > 0 ? Math.min(100, Math.max(4, Math.round((item.count / maxScale) * 100))) : 0,
    }));
  }
}
