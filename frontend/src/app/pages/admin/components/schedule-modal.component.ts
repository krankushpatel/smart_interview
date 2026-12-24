import { Component, EventEmitter, HostListener, Input, OnChanges, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService } from '../../../services/admin.service';
import { ConfirmDeleteModalComponent } from './confirm-delete-modal.component';
import { UiSelectComponent } from '../../../components/ui-select/ui-select.component';

type ConfMode = 'web_portal' | 'zoom' | 'google_meet' | 'teams';

@Component({
  selector: 'app-schedule-modal',
  standalone: true,
  imports: [CommonModule, FormsModule, ConfirmDeleteModalComponent, UiSelectComponent],
  template: `
    <div class="modal-backdrop" *ngIf="open" (click)="closed.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="schedule-modal-title" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <div>
            <h3 id="schedule-modal-title">{{ isBulkMode ? 'Bulk Schedule Interview' : 'Schedule Interview' }}</h3>
            <span class="sub-hint">{{ isBulkMode ? ('Applies individual schedule & email dispatch to ' + bulkUsernames.length + ' selected students') : (targetType === 'group' ? 'Applies to all students in this group (unless individually overridden)' : 'Overrides group schedule for this student only') }}</span>
          </div>
          <span class="pill">{{ isBulkMode ? (bulkUsernames.length + ' Students') : targetLabel }}</span>
        </div>

        <div class="field">
          <label>Start Date &amp; Time (12-Hour) *</label>
          <div class="dt-row">
            <input type="date" [(ngModel)]="startDate" [min]="hasExisting ? (originalStartDate || todayDate) : todayDate" (change)="onStartDateChange()" />
            <div class="time-combo">
              <app-ui-select class="seg-select" [compact]="true" [borderless]="true" [options]="hours" [(ngModel)]="startHour" ariaLabel="Start Hour"></app-ui-select>
              <span class="colon">:</span>
              <app-ui-select class="seg-select" [compact]="true" [borderless]="true" [options]="minutes" [(ngModel)]="startMinute" ariaLabel="Start Minute"></app-ui-select>
            </div>
            <app-ui-select class="ampm-select" [compact]="true" [options]="periods" [(ngModel)]="startPeriod" ariaLabel="Start AM/PM"></app-ui-select>
          </div>
        </div>

        <div class="field">
          <label>End Date &amp; Time (12-Hour) *</label>
          <div class="dt-row">
            <input type="date" [(ngModel)]="endDate" [min]="startDate || todayDate" />
            <div class="time-combo">
              <app-ui-select class="seg-select" [compact]="true" [borderless]="true" [options]="hours" [(ngModel)]="endHour" ariaLabel="End Hour"></app-ui-select>
              <span class="colon">:</span>
              <app-ui-select class="seg-select" [compact]="true" [borderless]="true" [options]="minutes" [(ngModel)]="endMinute" ariaLabel="End Minute"></app-ui-select>
            </div>
            <app-ui-select class="ampm-select" [compact]="true" [options]="periods" [(ngModel)]="endPeriod" ariaLabel="End AM/PM"></app-ui-select>
          </div>
        </div>

        <!-- 4 Interview Conferencing Modes -->
        <div class="field">
          <label>Interview Platform / Mode</label>
          <div class="mode-grid">
            <button type="button" class="mode-btn" [class.active]="mode === 'web_portal'" (click)="selectMode('web_portal')">Web Portal</button>
            <button type="button" class="mode-btn" [class.active]="mode === 'zoom'" (click)="selectMode('zoom')">Zoom</button>
            <button type="button" class="mode-btn" [class.active]="mode === 'google_meet'" (click)="selectMode('google_meet')">Google Meet</button>
            <button type="button" class="mode-btn" [class.active]="mode === 'teams'" (click)="selectMode('teams')">Teams</button>
          </div>
        </div>

        <div class="field" *ngIf="mode !== 'web_portal'">
          <div class="lbl-row">
            <label style="margin:0">{{ modeLabel }} Link(s)</label>
            <button
              type="button"
              class="btn-link"
              *ngIf="canAutoCreateMode && orgSavedLinkForMode && !meetingLink.trim()"
              (click)="meetingLink = orgSavedLinkForMode"
            >
              Use saved company link
            </button>
          </div>
          <textarea class="link-textarea" rows="2" [(ngModel)]="meetingLink" [placeholder]="canAutoCreateMode ? ('Leave blank to auto-create private 1-on-1 ' + modeLabel + ' room per student (or paste 1+ URLs, one per line)') : ('Paste 1 or multiple ' + modeLabel + ' URLs (one per line / comma-separated) for concurrent rooms')"></textarea>
          <span class="link-hint">
            {{ canAutoCreateMode
              ? 'On-Demand 1-on-1 Isolation Active: Leave blank so every candidate receives their own private room distributed across configured hosts — or paste one or more manual URLs (one per line).'
              : 'Paste 1 URL or multiple URLs (one per line) for concurrent group interviews. Each live candidate leases 1 free room cleanly.' }}
          </span>
        </div>

        <div class="field">
          <label>Topics / Instructions (comma-separated, optional)</label>
          <input type="text" [(ngModel)]="topics" placeholder="Python, SQL, System Design" />
        </div>

        <label class="check-row">
          <input type="checkbox" [(ngModel)]="sendEmail" />
          <span>
            {{ isBulkMode ? 'Send schedule notification email to all selected students' : (targetType === 'group' ? 'Send schedule notification email to all students in this group' : 'Send schedule notification email to this student') }}
          </span>
        </label>

        <div class="msg-ok" *ngIf="infoMsg">{{ infoMsg }}</div>
        <div class="msg-err" *ngIf="err">{{ err }}</div>

        <div class="modal-actions">
          <button type="button" class="btn-danger-outline" *ngIf="hasExisting && !isBulkMode" [disabled]="saving" (click)="confirmDeleteOpen = true">
            Delete Schedule
          </button>
          <div style="flex: 1"></div>
          <button type="button" class="btn-secondary" (click)="closed.emit()">Cancel</button>
          <button type="button" class="btn-primary" [disabled]="saving" (click)="save()">
            {{ saving ? 'Saving...' : 'Save Schedule' }}
          </button>
        </div>
      </div>
    </div>

    <app-confirm-delete-modal
      [open]="confirmDeleteOpen"
      title="Delete Schedule"
      [message]="'Remove the scheduled exam window for ' + targetLabel + '?'"
      confirmLabel="Delete Schedule"
      [busy]="deleting"
      (cancelled)="confirmDeleteOpen = false"
      (confirmed)="deleteSchedule()"
    ></app-confirm-delete-modal>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 230; }
    .modal-box { width: 100%; max-width: 540px; max-height: 92vh; overflow-y: auto; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; }
    .modal-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 14px; h3 { margin: 0 0 2px; } }
    .sub-hint { font-size: 0.78rem; color: var(--text-muted); }
    .pill { font-size: 0.78rem; font-weight: 600; padding: 4px 10px; border-radius: 999px; background: rgba(59,130,246,0.14); color: var(--accent); white-space: nowrap; }
    .field { margin-bottom: 13px; label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 6px; } input, select, textarea { padding: 9px 10px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); box-sizing: border-box; font-family: inherit; } input[type="text"], textarea.link-textarea { width: 100%; } textarea.link-textarea { resize: vertical; min-height: 54px; line-height: 1.4; } }
    .dt-row { display: grid; grid-template-columns: 1.7fr 1.15fr 0.75fr; gap: 8px; align-items: center; }
    .time-combo { display: flex; align-items: center; justify-content: center; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); padding: 0 4px; height: 39px; box-sizing: border-box; }
    .time-combo:focus-within { border-color: var(--focus-border, rgba(59, 130, 246, 0.72)); }
    .seg-select { flex: 1; min-width: 0; }
    .colon { font-weight: 700; color: var(--text-secondary); user-select: none; padding: 0 1px; }
    .ampm-select { min-width: 66px; }
    .mode-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; }
    .mode-btn { padding: 8px 6px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-secondary); font-weight: 600; font-size: 0.8rem; cursor: pointer; text-align: center; &.active { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .lbl-row { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }
    .btn-link { border: none; background: transparent; color: var(--accent); font-size: 0.76rem; font-weight: 600; cursor: pointer; padding: 0; &:hover { text-decoration: underline; } }
    .link-hint { display: block; margin-top: 4px; font-size: 0.76rem; color: var(--text-muted); }
    .check-row { display: flex; align-items: center; gap: 8px; font-size: 0.84rem; color: var(--text-secondary); margin-bottom: 12px; cursor: pointer; }
    .msg-ok { margin-bottom: 10px; padding: 10px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.86rem; }
    .msg-err { margin-bottom: 10px; padding: 10px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
    .modal-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
    .btn-primary { padding: 9px 16px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; } }
    .btn-secondary { padding: 9px 14px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
    .btn-danger-outline { padding: 9px 14px; border: 1px solid rgba(239,68,68,0.4); border-radius: 8px; background: transparent; color: var(--danger); font-weight: 600; cursor: pointer; }
  `],
})
export class ScheduleModalComponent implements OnChanges {
  @Input() open = false;
  @Input() targetId = '';
  @Input() targetLabel = '';
  @Input() targetType: 'student' | 'group' = 'student';
  @Input() bulkUsernames: string[] = [];
  @Output() closed = new EventEmitter<void>();
  @Output() saved = new EventEmitter<void>();

  get isBulkMode(): boolean {
    return Array.isArray(this.bulkUsernames) && this.bulkUsernames.length > 0;
  }

  private adminService = inject(AdminService);

  hours = Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, '0'));
  minutes = Array.from({ length: 60 }, (_, i) => String(i).padStart(2, '0'));
  readonly periods = ['AM', 'PM'];

  todayDate = '';
  startDate = '';
  startHour = '09';
  startMinute = '00';
  startPeriod: 'AM' | 'PM' = 'AM';

  endDate = '';
  endHour = '10';
  endMinute = '00';
  endPeriod: 'AM' | 'PM' = 'AM';

  mode: ConfMode = 'web_portal';
  meetingLink = '';
  orgSettings: any = {};
  capabilities: any = {};
  topics = '';
  sendEmail = true;
  hasExisting = false;
  originalStartDate = '';
  private originalStartSignature = '';
  saving = false;
  deleting = false;
  confirmDeleteOpen = false;
  err = '';
  infoMsg = '';

  get canAutoCreateMode(): boolean {
    return (
      (this.mode === 'zoom' && Boolean(this.capabilities?.zoom_auto)) ||
      (this.mode === 'google_meet' && Boolean(this.capabilities?.google_meet_auto)) ||
      (this.mode === 'teams' && Boolean(this.capabilities?.teams_auto))
    );
  }

  get modeLabel(): string {
    if (this.mode === 'zoom') return 'Zoom';
    if (this.mode === 'google_meet') return 'Google Meet';
    if (this.mode === 'teams') return 'Microsoft Teams';
    return 'Web Portal';
  }

  get orgSavedLinkForMode(): string {
    if (this.mode === 'zoom') return (this.orgSettings.zoom_meeting_link || '').trim();
    if (this.mode === 'google_meet') return (this.orgSettings.google_meet_link || '').trim();
    if (this.mode === 'teams') return (this.orgSettings.teams_meeting_link || '').trim();
    return '';
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open && !this.confirmDeleteOpen) {
      this.closed.emit();
    }
  }

  async ngOnChanges(): Promise<void> {
    if (this.open && (this.isBulkMode || this.targetId)) {
      this.err = '';
      this.infoMsg = '';
      this.todayDate = this.formatLocalDate(new Date());
      this.setDefaults();
      try {
        if (this.isBulkMode) {
          const cfgRes = await this.adminService.getExamSettings();
          this.orgSettings = cfgRes?.settings || {};
          this.capabilities = (cfgRes as any)?.capabilities || {};
          const defaultMode: ConfMode = this.orgSettings.conferencing_provider || 'web_portal';
          this.hasExisting = false;
          this.selectMode(defaultMode);
          return;
        }
        const [ttRes, cfgRes] = await Promise.all([
          this.adminService.getTimetable(this.targetId),
          this.adminService.getExamSettings(),
        ]);
        this.orgSettings = cfgRes?.settings || {};
        this.capabilities = (cfgRes as any)?.capabilities || {};
        const defaultMode: ConfMode = this.orgSettings.conferencing_provider || 'web_portal';

        if (ttRes.timetable) {
          this.hasExisting = true;
          this.applyExisting(ttRes.timetable.start_time, ttRes.timetable.end_time, ttRes.timetable.topics || []);
          const existingMode: ConfMode = ttRes.timetable.conferencing_provider || defaultMode;
          const poolLinks = Array.isArray(ttRes.timetable.meeting_links) && ttRes.timetable.meeting_links.length > 0
            ? ttRes.timetable.meeting_links.join('\n')
            : (ttRes.timetable.meeting_link || '');
          this.selectMode(existingMode, poolLinks);
        } else {
          this.hasExisting = false;
          this.selectMode(defaultMode);
        }
      } catch {
        this.hasExisting = false;
      }
    }
  }

  selectMode(m: ConfMode, explicitLink?: string): void {
    this.mode = m;
    if (explicitLink !== undefined && explicitLink) {
      this.meetingLink = explicitLink;
      return;
    }
    if (this.canAutoCreateMode) {
      this.meetingLink = '';
      return;
    }
    if (m === 'zoom') this.meetingLink = this.orgSettings.zoom_meeting_link || '';
    else if (m === 'google_meet') this.meetingLink = this.orgSettings.google_meet_link || '';
    else if (m === 'teams') this.meetingLink = this.orgSettings.teams_meeting_link || '';
    else this.meetingLink = '';
  }

  private setDefaults(): void {
    const now = new Date();
    const start = new Date(now.getTime() + 15 * 60000);
    const end = new Date(start.getTime() + 60 * 60000);
    this.originalStartDate = '';
    this.originalStartSignature = '';
    this.fillFromDate(start, 'start');
    this.fillFromDate(end, 'end');
    this.topics = '';
    this.sendEmail = true;
  }

  private applyExisting(startIso: string, endIso: string, topicsArr: string[]): void {
    const s = new Date(startIso);
    const e = new Date(endIso);
    if (!isNaN(s.getTime())) {
      this.fillFromDate(s, 'start', true);
      this.originalStartDate = this.startDate;
      this.originalStartSignature = this.buildStartSignature();
    }
    if (!isNaN(e.getTime())) this.fillFromDate(e, 'end', true);
    this.topics = topicsArr.join(', ');
  }

  private buildStartSignature(): string {
    return `${this.startDate}|${this.startHour}:${this.startMinute} ${this.startPeriod}`;
  }

  private fillFromDate(d: Date, which: 'start' | 'end', allowPast = false): void {
    const dateStr = this.formatLocalDate(d);
    const h24 = d.getHours();
    const period: 'AM' | 'PM' = h24 >= 12 ? 'PM' : 'AM';
    let h12 = h24 % 12;
    if (h12 === 0) h12 = 12;
    const hStr = String(h12).padStart(2, '0');
    const mStr = String(d.getMinutes()).padStart(2, '0');

    if (which === 'start') {
      this.startDate = (!allowPast && dateStr < this.todayDate) ? this.todayDate : dateStr;
      this.startHour = hStr;
      this.startMinute = mStr;
      this.startPeriod = period;
    } else {
      this.endDate = (!allowPast && dateStr < this.todayDate) ? this.todayDate : dateStr;
      this.endHour = hStr;
      this.endMinute = mStr;
      this.endPeriod = period;
    }
  }

  private formatLocalDate(d: Date): string {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
  }

  private toDate(dateStr: string, hStr: string, mStr: string, period: 'AM' | 'PM'): Date {
    const [y, mo, d] = dateStr.split('-').map(Number);
    let h = Number(hStr) % 12;
    if (period === 'PM') h += 12;
    return new Date(y, mo - 1, d, h, Number(mStr), 0, 0);
  }

  onStartDateChange(): void {
    if (this.endDate && this.startDate && this.endDate < this.startDate) {
      this.endDate = this.startDate;
    }
  }

  async save(): Promise<void> {
    this.err = '';
    if (!this.startDate || !this.endDate) {
      this.err = 'Please select both start and end dates.';
      return;
    }

    const startUnchanged =
      this.hasExisting &&
      Boolean(this.originalStartSignature) &&
      this.buildStartSignature() === this.originalStartSignature;

    if (!startUnchanged && this.startDate < this.todayDate) {
      this.err = 'Start date cannot be in the past.';
      return;
    }

    const startDt = this.toDate(this.startDate, this.startHour, this.startMinute, this.startPeriod);
    const endDt = this.toDate(this.endDate, this.endHour, this.endMinute, this.endPeriod);
    const now = new Date();
    now.setSeconds(0, 0);

    if (!startUnchanged && startDt.getTime() < now.getTime()) {
      this.err = 'Start time cannot be in the past. Choose current or future time.';
      return;
    }
    if (endDt.getTime() <= startDt.getTime()) {
      this.err = 'End date & time must be strictly after start date & time.';
      return;
    }
    if (endDt.getTime() <= now.getTime()) {
      this.err = 'End date & time must be in the future.';
      return;
    }
    if (this.mode !== 'web_portal' && !this.meetingLink.trim() && !this.canAutoCreateMode) {
      this.err = `Please paste a ${this.modeLabel} link or save one in Company Settings.`;
      return;
    }

    this.saving = true;
    this.infoMsg = '';
    try {
      const linksList = this.meetingLink
        .split(/[\r\n,;]+/)
        .map((x) => x.trim())
        .filter(Boolean);
      const trimmedLink = linksList[0] || '';
      const basePayload = {
        start_time: startDt.toISOString(),
        end_time: endDt.toISOString(),
        topics: this.topics.split(',').map((t) => t.trim()).filter(Boolean),
        is_active: true,
        conferencing_provider: this.mode,
        meeting_link: trimmedLink,
        meeting_links: linksList,
        use_auto_create_room: this.canAutoCreateMode && linksList.length === 0,
        send_email: this.sendEmail,
      };
      const res: any = this.isBulkMode
        ? await this.adminService.saveBulkTimetable({
            usernames: this.bulkUsernames,
            ...basePayload,
          })
        : await this.adminService.saveTimetable({
            target_id: this.targetId,
            ...basePayload,
          });
      const failedList = Array.isArray(res?.failed) ? res.failed : [];
      if (failedList.length > 0) {
        const preview = failedList
          .slice(0, 4)
          .map((f: any) => `${f.username || 'student'} (${f.reason || f.error || 'failed'})`)
          .join('; ');
        const suffix = failedList.length > 4 ? ` (+${failedList.length - 4} more)` : '';
        this.err = `${failedList.length} schedule(s) failed: ${preview}${suffix}`;
        this.saved.emit();
        return;
      }
      if (this.sendEmail && res?.recipients_count > 0 && res?.smtp_configured === false) {
        this.err = 'Schedule saved, but SMTP Email is not configured in Super Admin Settings (0 emails sent).';
        this.saved.emit();
        return;
      }
      this.saved.emit();
      this.closed.emit();
    } catch (e: any) {
      this.err = e?.error?.detail || 'Could not save schedule.';
    } finally {
      this.saving = false;
    }
  }

  async deleteSchedule(): Promise<void> {
    this.deleting = true;
    try {
      await this.adminService.deleteTimetable(this.targetId);
      this.confirmDeleteOpen = false;
      this.saved.emit();
      this.closed.emit();
    } finally {
      this.deleting = false;
    }
  }
}
