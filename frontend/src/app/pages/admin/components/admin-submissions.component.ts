import { Component, Input, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { VideoModalComponent } from './video-modal.component';
import { ResetFilterButtonComponent } from './reset-filter-button.component';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';
import { AuthService } from '../../../services/auth.service';
import { environment } from '../../../../environments/environment';

@Component({
  selector: 'app-admin-submissions',
  standalone: true,
  imports: [CommonModule, FormsModule, VideoModalComponent, ResetFilterButtonComponent, UiSelectComponent],
  template: `
    <div class="panel">
      <div class="panel-top">
        <input class="search-input" type="text" [(ngModel)]="search" placeholder="Search by student, question, or answer..." />
        <app-ui-select
          class="filter-select"
          [(ngModel)]="filterStudent"
          [options]="uniqueStudents"
          [prefixOptions]="studentPrefixOptions"
          placeholder="All Students"
        ></app-ui-select>
        <app-ui-select
          class="filter-select"
          [(ngModel)]="filterCategory"
          [options]="uniqueCategories"
          [prefixOptions]="categoryPrefixOptions"
          placeholder="All Categories"
        ></app-ui-select>
        <app-reset-filter-button *ngIf="hasActiveFilters" (resetClicked)="resetFilters()"></app-reset-filter-button>
      </div>

      <div *ngIf="filtered.length === 0" class="empty-state">
        <p class="empty-msg">
          {{ hasActiveFilters ? 'No submissions match your filters.' : 'No submissions found yet.' }}
        </p>
        <app-reset-filter-button
          *ngIf="hasActiveFilters"
          class="empty-reset-btn"
          (resetClicked)="resetFilters()"
        ></app-reset-filter-button>
      </div>

      <div class="list-grid" *ngIf="filtered.length > 0">
        <div class="item-card" *ngFor="let s of filtered" (click)="selected = s">
          <div class="item-main">
            <div class="title-row">
              <strong>{{ s.student_name || s.username }}</strong>
              <span class="badge">{{ s.question_category || s.category || 'General' }}</span>
              <span class="badge" [class.vid]="s.has_video || s.video_file">{{ (s.has_video || s.video_file) ? '🎥 Video' : 'No video' }}</span>
            </div>
            <span class="sub-line">{{ s.question_text || s.question }}</span>
            <small class="meta">Score: <strong>{{ s.score ?? 'N/A' }}</strong> &middot; {{ s.submitted_at | date:'medium' }}</small>
          </div>
          <button type="button" class="btn-sm" (click)="$event.stopPropagation(); selected = s">View</button>
        </div>
      </div>
    </div>

    <div class="modal-backdrop" *ngIf="selected" (click)="selected = null">
      <div class="modal-box" (click)="$event.stopPropagation()">
        <h3>Submission Details</h3>
        <p><strong>Student:</strong> {{ selected.student_name || selected.username }} (&#64;{{ selected.username }})</p>
        <p><strong>Category:</strong> {{ selected.question_category || selected.category || 'General' }}</p>
        <p><strong>Question:</strong> {{ selected.question_text || selected.question }}</p>
        <p><strong>Answer:</strong> {{ selected.answer || '-' }}</p>
        <p><strong>Score:</strong> {{ selected.score ?? 'N/A' }}</p>
        <p *ngIf="selected.feedback"><strong>AI Feedback:</strong> {{ selected.feedback }}</p>
        <div class="modal-actions">
          <button type="button" class="btn-sm primary" *ngIf="selected.video_file" (click)="playVideo(selected.video_file)">
            ▶ Play Video
          </button>
          <button type="button" class="btn-primary" (click)="selected = null">Close</button>
        </div>
      </div>
    </div>

    <app-video-modal [open]="!!videoUrl" [videoUrl]="videoUrl" title="Submission Video Playback" (closed)="videoUrl = ''"></app-video-modal>
  `,
  styles: [`
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px 20px; }
    .panel-top { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin-bottom: 14px; }
    .search-input { flex: 1.5; min-width: 200px; padding: 9px 12px; border-radius: 10px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); }
    .filter-select { flex: 1; min-width: 150px; }
    .list-grid { display: grid; gap: 10px; }
    .item-card { display: flex; justify-content: space-between; align-items: center; gap: 12px; padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); flex-wrap: wrap; cursor: pointer; &:hover { border-color: var(--accent); } }
    .item-main { flex: 1; min-width: 220px; }
    .title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 4px; }
    .sub-line { display: block; font-size: 0.86rem; color: var(--text-secondary); margin-bottom: 4px; }
    .meta { color: var(--text-muted); }
    .badge { font-size: 0.74rem; padding: 2px 8px; border-radius: 999px; background: var(--accent-soft); color: var(--accent-text); &.vid { background: rgba(16,185,129,0.14); color: #10b981; } }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .btn-primary { padding: 9px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .empty-state { padding: 26px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-color); border-radius: 10px; }
    .empty-msg { margin: 0; }
    .empty-reset-btn { margin-top: 12px; }
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 200; }
    .modal-box { width: 100%; max-width: 540px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; max-height: 90vh; overflow-y: auto; h3 { margin-top: 0; } p { line-height: 1.5; color: var(--text-secondary); } }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px; }
  `],
})
export class AdminSubmissionsComponent {
  @Input() submissions: any[] = [];
  private auth = inject(AuthService);
  search = '';
  filterStudent = '';
  filterCategory = '';
  readonly studentPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Students' }];
  readonly categoryPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Categories' }];
  selected: any = null;
  videoUrl = '';

  get hasActiveFilters(): boolean {
    return Boolean(this.search.trim() || this.filterStudent || this.filterCategory);
  }

  resetFilters(): void {
    this.search = '';
    this.filterStudent = '';
    this.filterCategory = '';
  }

  get uniqueStudents(): string[] {
    return Array.from(new Set(this.submissions.map((s) => s.username).filter(Boolean))).sort();
  }

  get uniqueCategories(): string[] {
    return Array.from(new Set(this.submissions.map((s) => s.question_category || s.category || 'General'))).sort();
  }

  get filtered(): any[] {
    const q = this.search.trim().toLowerCase();
    return this.submissions.filter((s) => {
      if (this.filterStudent && s.username !== this.filterStudent) return false;
      const cat = s.question_category || s.category || 'General';
      if (this.filterCategory && cat !== this.filterCategory) return false;
      if (!q) return true;
      return (
        (s.username || '').toLowerCase().includes(q) ||
        (s.student_name || '').toLowerCase().includes(q) ||
        (s.question_text || s.question || '').toLowerCase().includes(q) ||
        (s.answer || '').toLowerCase().includes(q)
      );
    });
  }

  playVideo(filePath: string): void {
    this.videoUrl = this.auth.mediaUrl(filePath);
  }
}
