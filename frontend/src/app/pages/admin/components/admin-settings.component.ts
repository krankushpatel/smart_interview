import { Component, EventEmitter, Input, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService } from '../../../services/admin.service';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';
import { UiNumberInputComponent } from '../../../components/ui-number-input/ui-number-input.component';

@Component({
  selector: 'app-admin-settings',
  standalone: true,
  imports: [CommonModule, FormsModule, UiSelectComponent, UiNumberInputComponent],
  template: `
    <div class="settings-stack">
      <!-- Card 1: Live Video & Interview Conferencing -->
      <div class="panel">
        <div class="card-head">
          <div>
            <h2>Interview Platforms &amp; Meeting Settings</h2>
            <p class="sub">Select the default interview method and add meeting links for candidates.</p>
          </div>
          <span class="active-chip">
            {{ settings.conferencing_provider === 'zoom' ? 'Zoom Active' :
               settings.conferencing_provider === 'google_meet' ? 'Google Meet Active' :
               settings.conferencing_provider === 'teams' ? 'MS Teams Active' : 'Web Portal Active' }}
          </span>
        </div>

        <div class="field" style="max-width: 340px; margin-bottom: 16px;">
          <label>Default Interview Mode</label>
          <app-ui-select [(ngModel)]="settings.conferencing_provider" [options]="providerOptions"></app-ui-select>
        </div>

        <div class="three-col-grid">
          <div class="field">
            <label>Zoom Meeting Link</label>
            <input type="url" [(ngModel)]="settings.zoom_meeting_link" placeholder="https://zoom.us/j/1234567890?pwd=..." />
          </div>
          <div class="field">
            <label>Google Meet Link</label>
            <input type="url" [(ngModel)]="settings.google_meet_link" placeholder="https://meet.google.com/abc-defg-hij" />
          </div>
          <div class="field">
            <label>Microsoft Teams Link</label>
            <input type="url" [(ngModel)]="settings.teams_meeting_link" placeholder="https://teams.microsoft.com/l/meetup-join/..." />
          </div>
        </div>
        <div class="warn-banner" *ngIf="sharedLinkConcurrencyWarning">
          {{ sharedLinkConcurrencyWarning }}
        </div>
      </div>

      <!-- Card 2: Interview Timer & Input Methods -->
      <div class="panel">
        <div class="card-head">
          <div>
            <h2>Interview Timer &amp; Input Methods</h2>
            <p class="sub">Time allowed per question and whether candidates can type answers.</p>
          </div>
          <div class="clock-preview">{{ formatTimerPreview(settings.question_timer_sec) }}</div>
        </div>

        <label class="field-lbl">Time Per Question Presets</label>
        <div class="preset-row">
          <button type="button" class="preset-btn" [class.active]="settings.question_timer_sec === 60" (click)="settings.question_timer_sec = 60">1 min</button>
          <button type="button" class="preset-btn" [class.active]="settings.question_timer_sec === 120" (click)="settings.question_timer_sec = 120">2 min</button>
          <button type="button" class="preset-btn" [class.active]="settings.question_timer_sec === 180" (click)="settings.question_timer_sec = 180">3 min</button>
          <button type="button" class="preset-btn" [class.active]="settings.question_timer_sec === 300" (click)="settings.question_timer_sec = 300">5 min</button>
          <button type="button" class="preset-btn" [class.active]="settings.question_timer_sec === 600" (click)="settings.question_timer_sec = 600">10 min</button>
          <button type="button" class="preset-btn" [class.active]="settings.question_timer_sec === 900" (click)="settings.question_timer_sec = 900">15 min</button>
        </div>

        <div class="form-grid" style="margin-top: 14px;">
          <div class="field">
            <label>Custom Timer (seconds)</label>
            <app-ui-number-input [min]="30" [max]="3600" [step]="30" [(ngModel)]="settings.question_timer_sec"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Input Method (Keyboard Typing)</label>
            <app-ui-select [(ngModel)]="settings.allow_typing" [options]="typingOptions"></app-ui-select>
          </div>
        </div>
      </div>

      <!-- Card 3: Student Defaults & Scoring Thresholds -->
      <div class="panel">
        <h2>Student Defaults &amp; Thresholds</h2>
        <p class="sub">Default attempt limits, proctoring warnings, and evaluation score cutoffs.</p>
        <div class="form-grid">
          <div class="field">
            <label>Default Max Attempts</label>
            <app-ui-number-input [min]="1" [max]="20" [(ngModel)]="settings.max_attempts_default"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Max Proctoring Warnings</label>
            <app-ui-number-input [min]="1" [max]="20" [(ngModel)]="settings.max_warnings"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Pass Score Threshold (%)</label>
            <app-ui-number-input [min]="1" [max]="100" [(ngModel)]="settings.pass_score_threshold"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Excellent Score Threshold (%)</label>
            <app-ui-number-input [min]="1" [max]="100" [(ngModel)]="settings.excellent_score_threshold"></app-ui-number-input>
          </div>
        </div>
      </div>

      <!-- Card 4: Session Recording Controls -->
      <div class="panel">
        <div class="card-head">
          <div>
            <h2>Session Recording (Student Attempts)</h2>
            <p class="sub">Choose whether to record live camera video, screen sharing, or both during student exams and save them in Attempt Preview.</p>
          </div>
          <span class="active-chip">
            {{ settings.record_camera && settings.record_screen ? 'Camera + Screen' :
               settings.record_camera ? 'Camera Only' :
               settings.record_screen ? 'Screen Only' : 'Recording Off' }}
          </span>
        </div>

        <div class="form-grid">
          <label class="toggle-card">
            <input type="checkbox" [(ngModel)]="settings.record_camera" />
            <div>
              <strong>Record Live Camera &amp; Voice</strong>
              <small>Records student webcam video &amp; audio during the exam and saves to Attempt Preview.</small>
            </div>
          </label>
          <label class="toggle-card">
            <input type="checkbox" [(ngModel)]="settings.record_screen" />
            <div>
              <strong>Record Student Screen</strong>
              <small>Prompts desktop candidates to share &amp; record their screen (skipped automatically on mobile).</small>
            </div>
          </label>
        </div>
      </div>

      <div class="msg-ok" *ngIf="msg">{{ msg }}</div>
      <div class="msg-err" *ngIf="err">{{ err }}</div>

      <div class="actions-bar">
        <button type="button" class="btn-secondary" (click)="reset()" [disabled]="saving">Reset to Defaults</button>
        <button type="button" class="btn-primary" (click)="save()" [disabled]="saving">
          {{ saving ? 'Saving...' : 'Save Settings' }}
        </button>
      </div>
    </div>
  `,
  styles: [`
    .settings-stack { display: flex; flex-direction: column; gap: 14px; padding-bottom: 6px; }
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px 20px; h2 { margin: 0 0 4px; font-size: 1.12rem; } .sub { margin: 0 0 14px; color: var(--text-secondary); font-size: 0.86rem; } }
    .card-head { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; margin-bottom: 10px; }
    .active-chip { font-size: 0.78rem; font-weight: 700; padding: 5px 12px; border-radius: 999px; background: var(--accent-soft); color: var(--accent-text); }
    .clock-preview { font-family: monospace; font-size: 1.35rem; font-weight: 700; padding: 6px 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); color: var(--accent-text); }
    .field-lbl { display: block; font-size: 0.82rem; font-weight: 700; color: var(--text-secondary); margin-bottom: 8px; }
    .preset-row { display: flex; flex-wrap: wrap; gap: 8px; }
    .preset-btn {
      padding: 8px 14px; border-radius: 8px; border: 1px solid var(--border-color);
      background: var(--bg-primary); color: var(--text-secondary); font-weight: 600; font-size: 0.86rem; cursor: pointer;
      &.active { background: var(--accent); color: #fff; border-color: var(--accent); }
    }
    .zoom-box { margin-top: 16px; padding: 16px; border-radius: 12px; background: var(--bg-primary); border: 1px solid var(--border-color); }
    .zoom-head { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; small { color: var(--text-muted); } }
    .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr)); gap: 14px; }
    .three-col-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; @media (max-width: 900px) { grid-template-columns: 1fr; } }
    .full-span { grid-column: 1 / -1; }
    .field { label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } input, select { width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-primary); } }
    .secret-wrap { position: relative; input { padding-right: 40px; } }
    .eye-btn { position: absolute; right: 8px; top: 50%; transform: translateY(-50%); background: transparent; border: none; color: var(--text-secondary); cursor: pointer; display: inline-flex; padding: 4px; }
    .zoom-test-row { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; margin-top: 14px; }
    .ok-txt { color: #10b981; font-weight: 600; font-size: 0.88rem; }
    .err-txt { color: var(--danger); font-weight: 600; font-size: 0.88rem; }
    .actions-bar { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 12px; }
    .btn-primary { padding: 11px 22px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; cursor: not-allowed; } }
    .btn-secondary { padding: 10px 18px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; &:disabled { opacity: 0.6; cursor: not-allowed; } }
    .msg-ok { padding: 10px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.88rem; }
    .msg-err { padding: 10px 12px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.88rem; }
    .warn-banner { margin-top: 12px; padding: 10px 12px; border-radius: 8px; background: rgba(245,158,11,0.12); border: 1px solid rgba(245,158,11,0.35); color: #f59e0b; font-size: 0.83rem; line-height: 1.45; }
    .toggle-card {
      display: flex; align-items: flex-start; gap: 12px; padding: 14px; border-radius: 10px;
      background: var(--bg-primary); border: 1px solid var(--border-color); cursor: pointer;
      input[type="checkbox"] { width: 18px; height: 18px; margin-top: 2px; accent-color: var(--accent); cursor: pointer; flex-shrink: 0; }
      strong { display: block; font-size: 0.92rem; margin-bottom: 3px; }
      small { display: block; font-size: 0.8rem; color: var(--text-secondary); line-height: 1.4; }
    }
  `],
})
export class AdminSettingsComponent {
  @Input() settings: any = {
    conferencing_provider: 'web_portal',
    zoom_meeting_link: '',
    google_meet_link: '',
    teams_meeting_link: '',
    question_timer_sec: 300,
    allow_typing: true,
    max_attempts_default: 3,
    max_warnings: 5,
    pass_score_threshold: 55,
    excellent_score_threshold: 70,
    record_camera: false,
    record_screen: false,
  };
  @Output() changed = new EventEmitter<void>();

  private adminService = inject(AdminService);
  readonly providerOptions: UiSelectOption[] = [
    { value: 'web_portal', label: 'Web Portal (Browser Exam)' },
    { value: 'zoom', label: 'Zoom Video Meeting' },
    { value: 'google_meet', label: 'Google Meet' },
    { value: 'teams', label: 'Microsoft Teams' },
  ];
  readonly typingOptions: UiSelectOption[] = [
    { value: true, label: 'Allow Keyboard Typing + Voice Mic' },
    { value: false, label: 'Voice Mic Only (Read-Only Textbox)' },
  ];
  saving = false;
  msg = '';
  err = '';

  get sharedLinkConcurrencyWarning(): string {
    const mode = this.settings.conferencing_provider;
    if (mode === 'zoom' && String(this.settings.zoom_meeting_link || '').trim()) {
      return 'Shared Zoom link set: only one candidate can use a static Zoom URL at a time. Clear the link if OAuth Auto-Create is enabled, or assign unique URLs per schedule for concurrent students.';
    }
    if (mode === 'google_meet' && String(this.settings.google_meet_link || '').trim()) {
      return 'Shared Google Meet link set: concurrent candidates cannot share one static Meet URL simultaneously unless using Google Meet Auto-Create or separate per-student schedule links.';
    }
    if (mode === 'teams' && String(this.settings.teams_meeting_link || '').trim()) {
      return 'Shared Teams link set: concurrent candidates cannot share one static Teams URL simultaneously unless using Teams Auto-Create or separate per-student schedule links.';
    }
    return '';
  }

  get validationError(): string | null {
    const timer = Number(this.settings.question_timer_sec);
    if (!Number.isFinite(timer) || timer < 30 || timer > 3600) {
      return 'Question timer must be between 30 and 3600 seconds.';
    }
    const maxAtt = Number(this.settings.max_attempts_default);
    if (!Number.isFinite(maxAtt) || maxAtt < 1 || maxAtt > 20) {
      return 'Default Max Attempts must be between 1 and 20.';
    }
    const maxWarn = Number(this.settings.max_warnings);
    if (!Number.isFinite(maxWarn) || maxWarn < 1 || maxWarn > 20) {
      return 'Max Proctoring Warnings must be between 1 and 20.';
    }
    const pass = Number(this.settings.pass_score_threshold);
    const exc = Number(this.settings.excellent_score_threshold);
    if (!Number.isFinite(pass) || pass < 1 || pass > 100 || !Number.isFinite(exc) || exc < 1 || exc > 100) {
      return 'Score thresholds must be between 1% and 100%.';
    }
    if (exc < pass) {
      return 'Excellent Score Threshold must be greater than or equal to Pass Score Threshold.';
    }
    return null;
  }

  formatTimerPreview(seconds: number): string {
    if (!seconds || seconds < 0) return '00:00';
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return `${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
  }

  async save(): Promise<void> {
    this.msg = '';
    this.err = '';
    const vErr = this.validationError;
    if (vErr) {
      this.err = vErr;
      return;
    }
    this.saving = true;
    try {
      const res = await this.adminService.saveExamSettings(this.settings);
      if (res?.settings) Object.assign(this.settings, res.settings);
      this.msg = res?.message || 'Organization exam settings saved.';
      this.changed.emit();
    } catch (err: any) {
      this.err = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Failed to save settings.';
    } finally {
      this.saving = false;
    }
  }

  async reset(): Promise<void> {
    this.saving = true;
    this.msg = '';
    this.err = '';
    try {
      const res = await this.adminService.resetExamSettings();
      if (res?.settings) Object.assign(this.settings, res.settings);
      this.msg = res?.message || 'Settings reset to defaults.';
      this.changed.emit();
    } catch (err: any) {
      this.err = err?.error?.detail || 'Failed to reset settings.';
    } finally {
      this.saving = false;
    }
  }
}
