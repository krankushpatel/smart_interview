import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';

interface BreakdownRow {
  key: 'excellent' | 'pass' | 'needs_review' | 'flagged_terminated';
  label: string;
  count: number;
  color: string;
  trackBg: string;
  barPct: number;
}

interface DonutSlice {
  key: string;
  color: string;
  dashArray: string;
  dashOffset: number;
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
        [attr.aria-label]="'Open ' + card.label"
      >
        <div class="stat-top">
          <span>{{ card.label }}</span>
          <span class="stat-arrow" aria-hidden="true">&rsaquo;</span>
        </div>
        <strong>{{ stats?.[card.key] || 0 }}</strong>
      </button>
    </div>

    <section class="perf-panel" aria-labelledby="perf-overview-heading">
      <div class="perf-head">
        <h2 id="perf-overview-heading">Performance &amp; Evaluation Overview</h2>
        <p class="perf-sub">A visual breakdown of grading outcomes and student results across the organization.</p>
      </div>

      <div class="breakdown-card">
        <div class="breakdown-head">
          <h3>Evaluation Grades Breakdown</h3>
          <span class="legend-pill">
            <span class="legend-dot" aria-hidden="true"></span>
            <span>{{ totalGraded }} Graded {{ totalGraded === 1 ? 'Candidate' : 'Candidates' }}</span>
          </span>
        </div>

        <div class="breakdown-body">
          <div class="donut-col">
            <div class="donut-wrap" role="img" [attr.aria-label]="'Grade distribution across ' + totalGraded + ' graded candidates'">
              <svg viewBox="0 0 120 120" class="donut-svg">
                <circle
                  cx="60"
                  cy="60"
                  r="44"
                  fill="none"
                  class="donut-track"
                  stroke-width="18"
                ></circle>
                <circle
                  *ngFor="let slice of donutSlices"
                  cx="60"
                  cy="60"
                  r="44"
                  fill="none"
                  [attr.stroke]="slice.color"
                  stroke-width="18"
                  stroke-linecap="butt"
                  [attr.stroke-dasharray]="slice.dashArray"
                  [attr.stroke-dashoffset]="slice.dashOffset"
                  transform="rotate(-90 60 60)"
                ></circle>
              </svg>
              <div class="donut-center">
                <strong>{{ totalGraded }}</strong>
                <span>Graded</span>
              </div>
            </div>
            <span class="donut-caption">Grade Distribution</span>
          </div>

          <div class="bars-col">
            <div class="bar-row" *ngFor="let row of breakdownRows">
              <span class="bar-label">{{ row.label }}</span>
              <div class="bar-track" [style.background]="row.trackBg">
                <div
                  class="bar-fill"
                  [style.width.%]="row.barPct"
                  [style.background]="row.color"
                ></div>
              </div>
              <span class="bar-count">{{ row.count }}</span>
            </div>
          </div>
        </div>
      </div>
    </section>
  `,
  styles: [`
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr));
      gap: 14px;
      margin-bottom: 20px;
    }
    .stat-card {
      width: 100%;
      text-align: left;
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 18px;
      cursor: pointer;
      transition: transform 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease;
      strong {
        display: block;
        font-size: 1.55rem;
        color: var(--text-primary);
      }
      &:hover {
        transform: translateY(-2px);
        border-color: var(--accent);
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
    }
    .stat-top {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      margin-bottom: 6px;
      span {
        font-size: 0.82rem;
        color: var(--text-secondary);
      }
    }
    .stat-arrow {
      font-size: 1rem;
      line-height: 1;
      color: var(--text-muted);
      transition: color 0.15s ease, transform 0.15s ease;
    }

    .perf-panel {
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 14px;
      padding: 22px;
    }
    .perf-head {
      margin-bottom: 16px;
      h2 {
        margin: 0 0 4px;
        font-size: 1.15rem;
        color: var(--text-primary);
      }
    }
    .perf-sub {
      margin: 0;
      font-size: 0.88rem;
      color: var(--text-secondary);
    }

    .breakdown-card {
      background: var(--bg-primary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 18px 20px;
    }
    .breakdown-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 18px;
      h3 {
        margin: 0;
        font-size: 1rem;
        font-weight: 700;
        color: var(--text-primary);
      }
    }
    .legend-pill {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--text-secondary);
    }
    .legend-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #10b981;
      flex-shrink: 0;
    }

    .breakdown-body {
      display: grid;
      grid-template-columns: 160px minmax(0, 1fr);
      align-items: center;
      gap: 24px;
      @media (max-width: 720px) {
        grid-template-columns: 1fr;
        gap: 18px;
      }
    }
    .donut-col {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 10px;
    }
    .donut-wrap {
      position: relative;
      width: 118px;
      height: 118px;
    }
    .donut-svg {
      width: 100%;
      height: 100%;
      display: block;
    }
    .donut-track {
      stroke: var(--bg-elevated);
    }
    .donut-center {
      position: absolute;
      inset: 0;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      pointer-events: none;
      strong {
        font-size: 1.25rem;
        line-height: 1.1;
        color: var(--text-primary);
      }
      span {
        font-size: 0.68rem;
        color: var(--text-muted);
        text-transform: uppercase;
        letter-spacing: 0.04em;
      }
    }
    .donut-caption {
      font-size: 0.8rem;
      color: var(--text-secondary);
      font-weight: 500;
    }

    .bars-col {
      display: flex;
      flex-direction: column;
      gap: 13px;
      min-width: 0;
    }
    .bar-row {
      display: grid;
      grid-template-columns: minmax(150px, 185px) minmax(0, 1fr) 28px;
      align-items: center;
      gap: 12px;
      @media (max-width: 560px) {
        grid-template-columns: 1fr 28px;
        gap: 6px 10px;
        .bar-label {
          grid-column: 1 / -1;
          text-align: left;
        }
      }
    }
    .bar-label {
      font-size: 0.84rem;
      color: var(--text-secondary);
      text-align: right;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .bar-track {
      height: 18px;
      border-radius: 6px;
      overflow: hidden;
      position: relative;
    }
    .bar-fill {
      height: 100%;
      border-radius: 6px;
      transition: width 0.3s ease;
    }
    .bar-count {
      font-size: 0.85rem;
      font-weight: 700;
      color: var(--text-primary);
      text-align: right;
      font-variant-numeric: tabular-nums;
    }
  `],
})
export class AdminOverviewComponent {
  @Input() stats: any = {};
  @Input() examSettings: any = {};
  @Output() navigate = new EventEmitter<string>();

  readonly kpiCards = [
    { key: 'total_students', label: 'Total Students', target: 'students' },
    { key: 'total_questions', label: 'Question Bank', target: 'questions' },
    { key: 'total_submissions', label: 'Submissions', target: 'submissions' },
    { key: 'active_exams', label: 'Live Exams', target: 'live' },
    { key: 'total_categories', label: 'Categories', target: 'questions' },
    { key: 'total_groups', label: 'Total Group', target: 'students:groups' },
  ] as const;

  private get gradeBreakdown(): any {
    return this.stats?.grade_breakdown || {};
  }

  private get passThreshold(): number {
    const val = Number(this.gradeBreakdown.pass_threshold ?? this.examSettings?.pass_score_threshold ?? 55);
    return Number.isFinite(val) ? Math.max(1, Math.min(99, Math.round(val))) : 55;
  }

  private get excellentThreshold(): number {
    const val = Number(this.gradeBreakdown.excellent_threshold ?? this.examSettings?.excellent_score_threshold ?? 70);
    return Number.isFinite(val) ? Math.max(this.passThreshold + 1, Math.min(100, Math.round(val))) : 70;
  }

  get totalGraded(): number {
    const gb = this.gradeBreakdown;
    const sum =
      Number(gb.excellent || 0) +
      Number(gb.pass || 0) +
      Number(gb.needs_review || 0) +
      Number(gb.flagged_terminated || 0);
    return typeof gb.total_graded === 'number' ? gb.total_graded : sum;
  }

  get breakdownRows(): BreakdownRow[] {
    const gb = this.gradeBreakdown;
    const passTh = this.passThreshold;
    const excTh = this.excellentThreshold;
    const items: Array<Omit<BreakdownRow, 'barPct'>> = [
      {
        key: 'excellent',
        label: `Excellent (${excTh}%+)`,
        count: Number(gb.excellent || 0),
        color: '#10b981',
        trackBg: 'rgba(16, 185, 129, 0.12)',
      },
      {
        key: 'pass',
        label: `Pass (${passTh}%-${excTh - 1}%)`,
        count: Number(gb.pass || 0),
        color: '#0ea5e9',
        trackBg: 'rgba(14, 165, 233, 0.12)',
      },
      {
        key: 'needs_review',
        label: `Needs Review (<${passTh}%)`,
        count: Number(gb.needs_review || 0),
        color: '#f59e0b',
        trackBg: 'rgba(245, 158, 11, 0.12)',
      },
      {
        key: 'flagged_terminated',
        label: 'Flagged / Terminated',
        count: Number(gb.flagged_terminated || 0),
        color: '#ef4444',
        trackBg: 'rgba(239, 68, 68, 0.12)',
      },
    ];
    const maxCount = Math.max(1, ...items.map((i) => i.count));
    return items.map((i) => ({
      ...i,
      barPct: i.count > 0 ? Math.max(6, Math.round((i.count / maxCount) * 100)) : 0,
    }));
  }

  get donutSlices(): DonutSlice[] {
    const total = this.totalGraded;
    if (total <= 0) return [];
    const circumference = 2 * Math.PI * 44;
    let offset = 0;
    const slices: DonutSlice[] = [];
    for (const row of this.breakdownRows) {
      if (row.count <= 0) continue;
      const segLen = (row.count / total) * circumference;
      slices.push({
        key: row.key,
        color: row.color,
        dashArray: `${segLen.toFixed(2)} ${circumference.toFixed(2)}`,
        dashOffset: Number((-offset).toFixed(2)),
      });
      offset += segLen;
    }
    return slices;
  }
}
