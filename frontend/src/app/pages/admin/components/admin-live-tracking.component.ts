import { Component, EventEmitter, Input, OnChanges, Output, SimpleChanges } from '@angular/core';
import { CommonModule } from '@angular/common';
import { LiveViewModalComponent } from './live-view-modal.component';
import { ResetFilterButtonComponent } from './reset-filter-button.component';

@Component({
  selector: 'app-admin-live-tracking',
  standalone: true,
  imports: [CommonModule, LiveViewModalComponent, ResetFilterButtonComponent],
  template: `
    <div class="panel">
      <div class="panel-head">
        <div>
          <h2>Live Exam Tracking</h2>
          <p class="sub">Real-time monitoring of active candidates, identity alerts, and proctoring feeds.</p>
        </div>
        <div class="panel-head-actions">
          <app-reset-filter-button
            *ngIf="showAlertsOnly"
            label="Reset Filter"
            (resetClicked)="showAlertsOnly = false"
          ></app-reset-filter-button>
          <span class="live-pill">{{ liveExams.length }} Active</span>
        </div>
      </div>

      <div class="kpi-row">
        <div class="kpi-card">
          <span class="kpi-val green">{{ liveExams.length }}</span>
          <span class="kpi-lbl">Active Students</span>
        </div>
        <div class="kpi-card">
          <span class="kpi-val indigo">{{ totalAnswered }}</span>
          <span class="kpi-lbl">Questions Answered</span>
        </div>
        <div class="kpi-card clickable" (click)="showAlertsOnly = !showAlertsOnly" [class.alert]="mismatchCount > 0">
          <span class="kpi-val red">{{ mismatchCount }}</span>
          <span class="kpi-lbl">{{ showAlertsOnly ? 'Showing Alerts Only (Click to Reset)' : 'Identity Alerts' }}</span>
        </div>
      </div>

      <div *ngIf="displayedExams.length === 0" class="empty-state">
        <p class="empty-msg">
          {{ showAlertsOnly ? 'No identity mismatch alerts right now.' : 'No students are currently taking an exam in this organization.' }}
        </p>
        <app-reset-filter-button
          *ngIf="showAlertsOnly"
          label="Show All Live Exams"
          class="empty-reset-btn"
          (resetClicked)="showAlertsOnly = false"
        ></app-reset-filter-button>
      </div>

      <div class="live-grid" *ngIf="displayedExams.length > 0">
        <div class="live-card" *ngFor="let ex of displayedExams; trackBy: trackByExam" (click)="selectedExam = ex">
          <div class="live-top">
            <div>
              <strong>{{ ex.student_name || ex.username }}</strong>
              <span class="sub-user">&#64;{{ ex.username }}</span>
            </div>
            <span class="dot-live" [class.warn]="isWaitingCard(ex)">{{ getCardStatusLabel(ex) }}</span>
          </div>

          <div class="pills">
            <span class="pill mode">{{ formatMode(ex.mode) }}</span>
            <span class="pill" *ngIf="ex.mode && ex.mode !== 'web_portal' && ex.bot_status">
              Bot: {{ formatBotStatus(ex.bot_status) }}
            </span>
            <span class="pill" [class.ok]="ex.identity_status === 'verified'" [class.danger]="ex.identity_status === 'mismatch'">
              {{ ex.identity_status === 'verified' ? 'Face Verified' : ex.identity_status === 'mismatch' ? 'Identity Mismatch' : 'Face Pending' }}
            </span>
            <span class="pill" [class.ok]="ex.voice_status === 'verified'" [class.danger]="ex.voice_status === 'mismatch'">
              {{ ex.voice_status === 'verified' ? 'Voice Verified' : ex.voice_status === 'mismatch' ? 'Voice Mismatch' : 'Voice Pending' }}
            </span>
            <span class="pill danger" *ngIf="ex.audio_alert">Audio Alert</span>
            <span class="pill">Warnings: {{ ex.warnings || 0 }}</span>
          </div>

          <div class="prog-row">
            <span>Q{{ ex.answered_count || ex.question_index || 0 }} / {{ ex.total_questions || 10 }}</span>
            <span>{{ (((ex.answered_count || 0) / (ex.total_questions || 1)) * 100) | number:'1.0-0' }}%</span>
          </div>
          <div class="prog-track">
            <div class="prog-fill" [style.width.%]="((ex.answered_count || 0) / (ex.total_questions || 1)) * 100"></div>
          </div>

          <div class="card-actions" (click)="$event.stopPropagation()">
            <button type="button" class="btn-sm primary" (click)="selectedExam = ex">Live View &amp; Talk</button>
          </div>
        </div>
      </div>
    </div>

    <app-live-view-modal
      [open]="!!selectedExam"
      [exam]="selectedExam"
      (closed)="selectedExam = null"
      (terminated)="changed.emit()"
    ></app-live-view-modal>
  `,
  styles: [`
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px 20px; }
    .panel-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; h2 { margin: 0 0 4px; font-size: 1.15rem; } .sub { margin: 0; color: var(--text-secondary); font-size: 0.88rem; } }
    .panel-head-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
    .live-pill { padding: 5px 12px; border-radius: 999px; background: rgba(16,185,129,0.16); color: #10b981; font-weight: 700; font-size: 0.84rem; }
    .kpi-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 14px; }
    .kpi-card { background: var(--bg-primary); border: 1px solid var(--border-color); border-radius: 10px; padding: 14px; &.clickable { cursor: pointer; } &.alert { border-color: rgba(239,68,68,0.45); } }
    .kpi-val { display: block; font-size: 1.45rem; font-weight: 800; &.green { color: #10b981; } &.indigo { color: var(--accent); } &.red { color: var(--danger); } }
    .kpi-lbl { font-size: 0.8rem; color: var(--text-secondary); }
    .live-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr)); gap: 14px; }
    .live-card { background: var(--bg-primary); border: 1px solid var(--border-color); border-radius: 10px; padding: 16px; cursor: pointer; &:hover { border-color: var(--accent); } }
    .live-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 8px; }
    .sub-user { display: block; font-size: 0.78rem; color: var(--text-muted); }
    .dot-live { font-size: 0.72rem; font-weight: 800; color: #10b981; background: rgba(16,185,129,0.14); padding: 2px 8px; border-radius: 999px; &.warn { color: #f59e0b; background: rgba(245,158,11,0.14); } }
    .pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
    .pill { font-size: 0.72rem; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); &.mode { background: rgba(59,130,246,0.14); color: var(--accent); border-color: rgba(59,130,246,0.35); } &.ok { background: rgba(16,185,129,0.14); color: #10b981; } &.danger { background: rgba(239,68,68,0.14); color: var(--danger); } }
    .prog-row { display: flex; justify-content: space-between; font-size: 0.78rem; color: var(--text-secondary); margin-bottom: 4px; }
    .prog-track { height: 6px; border-radius: 999px; background: var(--bg-secondary); overflow: hidden; margin-bottom: 12px; }
    .prog-fill { height: 100%; background: var(--accent); }
    .card-actions { display: flex; justify-content: flex-end; }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; font-weight: 600; font-size: 0.8rem; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .empty-state { padding: 26px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-color); border-radius: 10px; }
    .empty-msg { margin: 0; }
    .empty-reset-btn { margin-top: 12px; }
  `],
})
export class AdminLiveTrackingComponent implements OnChanges {
  @Input() liveExams: any[] = [];
  @Output() changed = new EventEmitter<void>();

  showAlertsOnly = false;
  selectedExam: any = null;

  trackByExam = (_index: number, ex: any): string =>
    `${String(ex?.tenant_id || 'default').trim().toLowerCase()}::${String(ex?.username || '').trim()}`;

  ngOnChanges(_changes: SimpleChanges): void {
    if (this.selectedExam) {
      const selKey = this.trackByExam(0, this.selectedExam);
      const updated = (this.liveExams || []).find((e) => this.trackByExam(0, e) === selKey);
      if (updated) {
        this.selectedExam = updated;
      }
    }
  }

  get totalAnswered(): number {
    return this.liveExams.reduce((sum, e) => sum + (Number(e.answered_count) || 0), 0);
  }

  get mismatchCount(): number {
    return this.liveExams.filter((e) => e.identity_status === 'mismatch' || e.voice_status === 'mismatch').length;
  }

  get displayedExams(): any[] {
    if (!this.showAlertsOnly) return this.liveExams;
    return this.liveExams.filter((e) => e.identity_status === 'mismatch' || e.voice_status === 'mismatch');
  }

  formatMode(mode?: string): string {
    const map: Record<string, string> = {
      web_portal: 'Web Portal',
      zoom: 'Zoom',
      google_meet: 'Google Meet',
      teams: 'Teams',
    };
    return map[mode || 'web_portal'] || 'Web Portal';
  }

  isWaitingCard(ex: any): boolean {
    if (ex?.status === 'idle') return true;
    if (ex?.mode && ex.mode !== 'web_portal') {
      return String(ex?.bot_status || '').toLowerCase() !== 'in_progress';
    }
    return false;
  }

  getCardStatusLabel(ex: any): string {
    if (ex?.status === 'idle') return 'IDLE';
    if (this.isWaitingCard(ex)) return 'WAITING';
    return 'LIVE';
  }

  formatBotStatus(status?: string): string {
    const s = String(status || '').trim().toLowerCase();
    if (s === 'in_progress') return 'In Interview';
    if (s === 'waiting_for_candidate') return 'Waiting for Student';
    if (s === 'launching' || s === 'joining' || s === 'dispatched' || s === 'preparing') return 'Joining Room';
    return s.replace(/_/g, ' ') || 'Ready';
  }
}
