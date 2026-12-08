import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';

interface GradeBarItem {
  key: 'excellent' | 'pass' | 'failed' | 'flagged';
  label: string;
  range: string;
  count: number;
  percent: number;
  heightPct: number;
  barColor: string;
  barGradient: string;
  tintBg: string;
}

@Component({
  selector: 'app-admin-overview',
  standalone: true,
  imports: [CommonModule],
  template: `
    <div class="stats-grid">
      <div class="stat-card"><span>Total Students</span><strong>{{ stats.total_students || 0 }}</strong></div>
      <div class="stat-card"><span>Question Bank</span><strong>{{ stats.total_questions || 0 }}</strong></div>
      <div class="stat-card"><span>Submissions</span><strong>{{ stats.total_submissions || 0 }}</strong></div>
      <div class="stat-card"><span>Live Exams</span><strong>{{ stats.active_exams || 0 }}</strong></div>
      <div class="stat-card"><span>Total Group</span><strong>{{ stats.total_groups || 0 }}</strong></div>
    </div>

    <div class="panel chart-panel">
      <div class="panel-header">
        <div>
          <h2>Performance &amp; Evaluation Overview</h2>
          <p class="sub">A visual breakdown of grading outcomes and student results across the organization.</p>
        </div>
      </div>

      <div class="breakdown-card">
        <div class="breakdown-head">
          <span class="breakdown-title">Evaluation Grades Breakdown</span>
          <span class="graded-legend">
            <span class="legend-dot"></span>
            Graded Candidates <strong>({{ totalOutcomes }})</strong>
          </span>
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
              <div
                class="bar-col"
                *ngFor="let bar of bars"
                [title]="bar.label + ' (' + bar.range + '): ' + bar.count + ' (' + bar.percent + '%)'"
              >
                <div class="bar-track" [style.background]="bar.tintBg">
                  <div class="bar-value-row">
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
              </div>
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

      @media (max-width: 980px) {
        grid-template-columns: repeat(auto-fit, minmax(min(100%, 155px), 1fr));
      }
    }

    .stat-card {
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 14px 16px;
      min-width: 0;
      span {
        display: block;
        font-size: 0.8rem;
        color: var(--text-secondary);
        margin-bottom: 4px;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }
      strong {
        font-size: 1.4rem;
        line-height: 1.15;
        color: var(--text-primary);
      }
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
        margin: 0 0 3px;
        font-size: 1.1rem;
        color: var(--text-primary);
      }

      .sub {
        margin: 0;
        color: var(--text-secondary);
        font-size: 0.85rem;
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
      margin-bottom: 8px;
      flex-shrink: 0;
    }

    .breakdown-title {
      font-size: 0.94rem;
      font-weight: 700;
      color: var(--text-primary);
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

    .bar-chart-shell {
      flex: 1;
      min-height: 0;
      display: grid;
      grid-template-columns: 30px minmax(0, 1fr);
      grid-template-rows: minmax(140px, 1fr) auto;
      column-gap: 12px;
      padding-top: 24px;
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
      display: flex;
      align-items: flex-end;
      justify-content: center;
    }

    .bar-track {
      width: min(72px, 80%);
      height: 100%;
      border-radius: 10px 10px 3px 3px;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: flex-end;
      transition: transform 0.18s ease;
    }

    .bar-col:hover .bar-track {
      transform: translateY(-2px);
    }

    .bar-value-row {
      flex: 0 0 auto;
      height: 20px;
      margin-bottom: 4px;
      display: flex;
      align-items: center;
      justify-content: center;
      gap: 5px;
      white-space: nowrap;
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
      flex: 0 0 auto;
      width: 100%;
      min-height: 10px;
      border-radius: 10px 10px 3px 3px;
      transition: height 0.35s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.2s ease;

      &.zero {
        min-height: 4px;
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
      tintBg: string;
    }> = [
      {
        key: 'excellent',
        label: 'Excellent',
        range: `${this.excellentThreshold}%+`,
        count: Number(b.excellent || 0),
        barColor: '#10b981',
        barGradient: 'linear-gradient(180deg, #34d399 0%, #10b981 100%)',
        tintBg: 'rgba(16, 185, 129, 0.09)',
      },
      {
        key: 'pass',
        label: 'Pass',
        range: `${this.passThreshold}%–${this.excellentThreshold - 1}%`,
        count: this.passCount,
        barColor: 'var(--accent)',
        barGradient: 'linear-gradient(180deg, var(--accent) 0%, var(--accent-hover) 100%)',
        tintBg: 'var(--accent-soft)',
      },
      {
        key: 'failed',
        label: 'Needs Improvement',
        range: `<${this.passThreshold}%`,
        count: Number(b.needs_review || 0),
        barColor: '#f59e0b',
        barGradient: 'linear-gradient(180deg, #fbbf24 0%, #f59e0b 100%)',
        tintBg: 'rgba(245, 158, 11, 0.1)',
      },
      {
        key: 'flagged',
        label: 'Flagged / Terminated',
        range: 'Proctored / Admin',
        count: Number(b.flagged_terminated || 0),
        barColor: 'var(--danger)',
        barGradient: 'linear-gradient(180deg, #f87171 0%, var(--danger) 100%)',
        tintBg: 'rgba(239, 68, 68, 0.09)',
      },
    ];

    return items.map((item) => ({
      ...item,
      percent: total > 0 ? Math.round((item.count / total) * 100) : 0,
      heightPct: item.count > 0 ? Math.min(100, Math.max(6, Math.round((item.count / maxScale) * 100))) : 0,
    }));
  }
}
