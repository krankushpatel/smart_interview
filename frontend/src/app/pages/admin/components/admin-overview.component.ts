import { Component, EventEmitter, Input, Output } from '@angular/core';
import { CommonModule } from '@angular/common';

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
      <div class="stat-card"><span>Categories</span><strong>{{ stats.total_categories || 0 }}</strong></div>
      <div class="stat-card"><span>Total Group</span><strong>{{ stats.total_groups || 0 }}</strong></div>
    </div>

    <div class="panel">
      <h2>Quick Actions</h2>
      <p class="sub">Jump straight into managing your organization's candidates, questions, and live sessions.</p>
      <div class="quick-actions">
        <button type="button" class="btn-primary" (click)="navigate.emit('students')">Manage Students</button>
        <button type="button" class="btn-secondary" (click)="navigate.emit('questions')">Question Bank</button>
        <button type="button" class="btn-secondary" (click)="navigate.emit('live')">Live Tracking</button>
        <button type="button" class="btn-secondary" (click)="navigate.emit('bulkimport')">Bulk Import CSV</button>
      </div>
    </div>
  `,
  styles: [`
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr));
      gap: 14px;
      margin-bottom: 20px;
    }
    .stat-card {
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 12px;
      padding: 18px;
      span { display: block; font-size: 0.82rem; color: var(--text-secondary); margin-bottom: 6px; }
      strong { font-size: 1.55rem; color: var(--text-primary); }
    }
    .panel {
      background: var(--bg-secondary);
      border: 1px solid var(--border-color);
      border-radius: 14px;
      padding: 20px;
      h2 { margin: 0 0 6px; font-size: 1.15rem; }
      .sub { margin: 0 0 16px; color: var(--text-secondary); font-size: 0.9rem; }
    }
    .quick-actions { display: flex; flex-wrap: wrap; gap: 10px; }
    .btn-primary {
      padding: 10px 18px; border: none; border-radius: 8px;
      background: var(--accent); color: #fff; font-weight: 600; cursor: pointer;
    }
    .btn-secondary {
      padding: 10px 18px; border: 1px solid var(--border-color); border-radius: 8px;
      background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer;
    }
  `],
})
export class AdminOverviewComponent {
  @Input() stats: any = {};
  @Output() navigate = new EventEmitter<string>();
}
