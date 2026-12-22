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
        <div class="card-head" style="margin-bottom: 14px;">
          <h2>Interview Method &amp; Meeting Links</h2>
          <span class="active-chip">
            {{ settings.conferencing_provider === 'zoom' ? 'Zoom Active' :
               settings.conferencing_provider === 'google_meet' ? 'Google Meet Active' :
               settings.conferencing_provider === 'teams' ? 'MS Teams Active' : 'Web Portal Active' }}
          </span>
        </div>

        <label class="section-lbl">Select Your Interview Mode</label>
        <div class="mode-cards-grid" role="radiogroup" aria-label="Select Your Interview Mode">
          <button
            type="button"
            class="mode-card"
            *ngFor="let opt of modeCardOptions"
            role="radio"
            [attr.aria-checked]="settings.conferencing_provider === opt.value"
            [class.active]="settings.conferencing_provider === opt.value"
            (click)="settings.conferencing_provider = opt.value"
          >
            <svg
              *ngIf="settings.conferencing_provider === opt.value"
              class="mode-check"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <polyline points="20 6 9 17 4 12"></polyline>
            </svg>
            <span class="mode-title">{{ opt.label }}</span>
          </button>
        </div>

        <label class="section-lbl" style="margin-top: 18px;">Platform Meeting Links (Permanent Host Links)</label>
        <div class="two-col-grid">
          <div class="field">
            <label>Zoom</label>
            <div class="link-input-wrap">
              <input type="url" [(ngModel)]="settings.zoom_meeting_link" placeholder="https://zoom.us/j/1234567890?pwd=..." />
              <button
                type="button"
                class="link-action-btn"
                [disabled]="!(settings.zoom_meeting_link || '').trim()"
                (click)="copyMeetingLink('zoom', settings.zoom_meeting_link)"
                [title]="copiedLinkField === 'zoom' ? 'Copied!' : 'Copy Zoom link'"
                aria-label="Copy Zoom link"
              >
                <svg *ngIf="copiedLinkField === 'zoom'" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
                  <polyline points="20 6 9 17 4 12"></polyline>
                </svg>
                <svg *ngIf="copiedLinkField !== 'zoom' && (settings.zoom_meeting_link || '').trim()" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <rect width="14" height="14" x="8" y="8" rx="2" ry="2"></rect>
                  <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"></path>
                </svg>
                <svg *ngIf="copiedLinkField !== 'zoom' && !(settings.zoom_meeting_link || '').trim()" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path>
                  <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path>
                </svg>
              </button>
            </div>
          </div>

          <div class="field">
            <label>Google Meet</label>
            <div class="link-input-wrap">
              <input type="url" [(ngModel)]="settings.google_meet_link" placeholder="https://meet.google.com/abc-defg-hij" />
              <button
                type="button"
                class="link-action-btn"
                [disabled]="!(settings.google_meet_link || '').trim()"
                (click)="copyMeetingLink('google_meet', settings.google_meet_link)"
                [title]="copiedLinkField === 'google_meet' ? 'Copied!' : 'Copy Google Meet link'"
                aria-label="Copy Google Meet link"
              >
                <svg *ngIf="copiedLinkField === 'google_meet'" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">
                  <polyline points="20 6 9 17 4 12"></polyline>
                </svg>
                <svg *ngIf="copiedLinkField !== 'google_meet' && (settings.google_meet_link || '').trim()" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <rect width="14" height="14" x="8" y="8" rx="2" ry="2"></rect>
                  <path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"></path>
                </svg>
                <svg *ngIf="copiedLinkField !== 'google_meet' && !(settings.google_meet_link || '').trim()" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                  <path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path>
                  <path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path>
                </svg>
              </button>
            </div>
          </div>
        </div>
        <div class="warn-banner" *ngIf="sharedLinkConcurrencyWarning">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"></path>
            <path d="M12 9v4"></path>
            <path d="M12 17h.01"></path>
          </svg>
          <span>{{ sharedLinkConcurrencyWarning }}</span>
        </div>
      </div>

      <!-- Card 1B: Schedule Mode & Operating Hours -->
      <div class="panel">
        <div class="card-head" style="margin-bottom: 14px;">
          <h2>Schedule &amp; Operating Hours</h2>
          <span class="active-chip">
            {{ settings.schedule_selection_mode === 'student' ? 'Student Self-Booking' : 'Admin Assigns Manually' }}
          </span>
        </div>

        <label class="section-lbl">Scheduling Mode</label>
        <div class="seg-toggle" role="radiogroup" aria-label="Scheduling Mode">
          <button
            type="button"
            class="seg-option"
            role="radio"
            [attr.aria-checked]="settings.schedule_selection_mode !== 'student'"
            [class.active]="settings.schedule_selection_mode !== 'student'"
            (click)="settings.schedule_selection_mode = 'admin'"
          >
            <svg
              *ngIf="settings.schedule_selection_mode !== 'student'"
              class="mode-check"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <polyline points="20 6 9 17 4 12"></polyline>
            </svg>
            <span>Admin Assigns Manually</span>
          </button>
          <button
            type="button"
            class="seg-option"
            role="radio"
            [attr.aria-checked]="settings.schedule_selection_mode === 'student'"
            [class.active]="settings.schedule_selection_mode === 'student'"
            (click)="settings.schedule_selection_mode = 'student'"
          >
            <svg
              *ngIf="settings.schedule_selection_mode === 'student'"
              class="mode-check"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <polyline points="20 6 9 17 4 12"></polyline>
            </svg>
            <span>Student Self-Booking</span>
          </button>
        </div>

        <label class="section-lbl" style="margin-top: 18px;">Working Days</label>
        <div class="day-chip-row">
          <button
            type="button"
            class="day-pill-btn"
            *ngFor="let d of weekDays"
            [class.active]="isWorkingDay(d.value)"
            (click)="toggleWorkingDay(d.value)"
          >
            {{ d.label }}
          </button>
        </div>
        <div class="tz-note">Timezone: Asia/Kolkata (IST)</div>

        <label class="section-lbl" style="margin-top: 18px;">Business Hours</label>
        <div class="two-col-grid">
          <div class="field">
            <label>Start Time</label>
            <app-ui-select
              leadingIcon="clock"
              [options]="getTimeOptions(timetable.start_time || '09:00')"
              [(ngModel)]="timetable.start_time"
              ariaLabel="Start Time"
            ></app-ui-select>
          </div>
          <div class="field">
            <label>End Time</label>
            <app-ui-select
              leadingIcon="clock"
              [options]="getTimeOptions(timetable.end_time || '18:00')"
              [(ngModel)]="timetable.end_time"
              ariaLabel="End Time"
            ></app-ui-select>
          </div>
        </div>

        <div class="two-col-grid" style="margin-top: 14px;">
          <div class="field">
            <label>Advance Booking Limit</label>
            <app-ui-number-input
              [min]="1"
              [max]="60"
              unit="Days"
              [(ngModel)]="timetable.advance_booking_days"
              ariaLabel="Advance Booking Limit"
            ></app-ui-number-input>
          </div>
        </div>

        <div class="info-note" *ngIf="settings.schedule_selection_mode === 'student'">
          <strong>Platform Rules:</strong> Web Portal &amp; MS Teams (Auto-Create) allow unlimited concurrent interviews inside these hours. Zoom offers 40-min exclusive slots (35-min call guard + 5-min gap); Google Meet offers 55-min exclusive slots (+ 5-min gap).
        </div>
      </div>

      <!-- Card 2: Assessment & Timer Settings -->
      <div class="panel">
        <div class="card-head" style="margin-bottom: 14px;">
          <h2>Assessment &amp; Timer Settings</h2>
          <div class="clock-preview">{{ formatTimerPreview(settings.question_timer_sec) }}</div>
        </div>

        <label class="section-lbl">Time Per Question</label>
        <div class="preset-row">
          <button
            type="button"
            class="preset-btn"
            *ngFor="let p of timerPresets"
            [class.active]="settings.question_timer_sec === p.sec"
            (click)="settings.question_timer_sec = p.sec"
          >
            <span>{{ p.label }}</span>
            <svg
              *ngIf="settings.question_timer_sec === p.sec"
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.6"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <polyline points="20 6 9 17 4 12"></polyline>
            </svg>
          </button>

          <label class="custom-timer-pill" [class.active]="isCustomTimerValue">
            <span class="custom-lbl">Custom:</span>
            <input
              type="number"
              min="30"
              max="3600"
              step="30"
              [(ngModel)]="settings.question_timer_sec"
              aria-label="Custom Timer (seconds)"
            />
            <span class="custom-unit">s</span>
          </label>
        </div>

        <label class="section-lbl" style="margin-top: 18px;">Input Method</label>
        <div class="radio-cards-row" role="radiogroup" aria-label="Input Method">
          <label class="radio-card" [class.active]="settings.allow_typing !== false">
            <input
              type="radio"
              name="candidateInputMethod"
              [value]="true"
              [(ngModel)]="settings.allow_typing"
            />
            <span>Allow Keyboard Typing + Voice Mic</span>
          </label>
          <label class="radio-card" [class.active]="settings.allow_typing === false">
            <input
              type="radio"
              name="candidateInputMethod"
              [value]="false"
              [(ngModel)]="settings.allow_typing"
            />
            <span>Voice Mic Only (Read-Only Textbox)</span>
          </label>
        </div>

        <div class="warn-banner" *ngIf="zoomDurationWarning">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"></path>
            <path d="M12 9v4"></path>
            <path d="M12 17h.01"></path>
          </svg>
          <span>{{ zoomDurationWarning }}</span>
        </div>
      </div>

      <!-- Card 3: Student Defaults & Scoring Thresholds -->
      <!-- Card 3: Proctoring, Student Defaults & Session Recording -->
      <div class="panel">
        <div class="card-head" style="margin-bottom: 14px;">
          <h2>Proctoring &amp; Student Defaults</h2>
        </div>

        <div class="two-col-grid">
          <div class="field">
            <label>Default Max Attempts</label>
            <app-ui-number-input [min]="1" [max]="20" [(ngModel)]="settings.max_attempts_default"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Max Proctoring Warnings</label>
            <app-ui-number-input [min]="1" [max]="20" [(ngModel)]="settings.max_warnings"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Pass Threshold (%)</label>
            <app-ui-number-input [min]="1" [max]="100" unit="%" [(ngModel)]="settings.pass_score_threshold"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Excellent Threshold (%)</label>
            <app-ui-number-input [min]="1" [max]="100" unit="%" [(ngModel)]="settings.excellent_score_threshold"></app-ui-number-input>
          </div>
        </div>

        <div class="sub-section-head">
          <label class="section-lbl" style="margin-bottom: 0;">Session Recording (Student Attempts)</label>
          <span class="active-chip">
            {{ settings.record_camera && settings.record_screen ? 'Camera + Screen' :
               settings.record_camera ? 'Camera Only' :
               settings.record_screen ? 'Screen Only' : 'Recording Off' }}
          </span>
        </div>

        <div class="two-col-grid">
          <label class="toggle-card">
            <input type="checkbox" [(ngModel)]="settings.record_camera" />
            <div>
              <strong>Record Live Camera &amp; Audio</strong>
              <small>Saves webcam video &amp; voice to Attempt Preview.</small>
            </div>
          </label>
          <label class="toggle-card">
            <input type="checkbox" [(ngModel)]="settings.record_screen" />
            <div>
              <strong>Record Student Screen</strong>
              <small>Prompts desktop candidates to share screen (skipped on mobile).</small>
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
    .section-lbl { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 10px; }
    .mode-cards-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
      gap: 12px;
    }
    .mode-card {
      display: flex;
      align-items: center;
      gap: 10px;
      width: 100%;
      min-height: 60px;
      padding: 12px 15px;
      border-radius: 10px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      color: var(--text-primary);
      text-align: left;
      cursor: pointer;
      transition: border-color 0.15s ease, background-color 0.15s ease;

      &:hover {
        border-color: var(--focus-border);
        background: var(--bg-elevated);
      }

      &.active {
        border-color: var(--accent);
        background: var(--accent-soft);

        .mode-title {
          color: var(--text-primary);
        }
      }
    }
    .mode-check {
      flex-shrink: 0;
      color: var(--accent-text);
    }
    .mode-card-text {
      display: flex;
      flex-direction: column;
      gap: 2px;
      min-width: 0;
    }
    .mode-title {
      font-size: 0.89rem;
      font-weight: 600;
      line-height: 1.3;
    }
    .mode-sub {
      font-size: 0.78rem;
      color: var(--text-secondary);
      line-height: 1.25;
    }
    .link-input-wrap {
      position: relative;
      input {
        padding-right: 38px !important;
      }
    }
    .link-action-btn {
      position: absolute;
      right: 8px;
      top: 50%;
      transform: translateY(-50%);
      border: none;
      background: transparent;
      color: var(--text-secondary);
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 4px;
      border-radius: 6px;
      transition: color 0.15s ease, background-color 0.15s ease;

      &:hover:not(:disabled) {
        color: var(--text-primary);
        background: var(--bg-elevated);
      }

      &:disabled {
        cursor: default;
        opacity: 0.6;
      }
    }
    .preset-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
    .preset-btn {
      display: inline-flex; align-items: center; gap: 7px;
      padding: 8px 15px; border-radius: 8px; border: 1px solid var(--border-color);
      background: var(--bg-primary); color: var(--text-secondary); font-weight: 600; font-size: 0.86rem; cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
      &:hover:not(.active) { border-color: var(--focus-border); color: var(--text-primary); }
      &.active { background: var(--accent); color: #fff; border-color: var(--accent); }
    }
    .custom-timer-pill {
      display: inline-flex; align-items: center; gap: 5px;
      padding: 7px 12px; border-radius: 8px; border: 1px solid var(--border-color);
      background: var(--bg-primary); color: var(--text-secondary); font-size: 0.86rem; font-weight: 500;
      cursor: text; transition: border-color 0.15s ease, background-color 0.15s ease;
      &:hover { border-color: var(--focus-border); }
      &:focus-within { border-color: var(--focus-border); }
      &.active { border-color: var(--accent); background: var(--accent-soft); color: var(--text-primary); }
      .custom-lbl { color: var(--text-muted); user-select: none; }
      input {
        width: 44px; border: none; background: transparent; color: var(--text-primary);
        font-family: inherit; font-size: 0.86rem; font-weight: 600; text-align: right;
        padding: 0; outline: none; font-variant-numeric: tabular-nums;
        appearance: textfield; -moz-appearance: textfield;
        &::-webkit-outer-spin-button, &::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
      }
      .custom-unit { color: var(--text-muted); user-select: none; }
    }
    .radio-cards-row {
      display: grid; grid-template-columns: repeat(2, 1fr); gap: 12px;
      @media (max-width: 720px) { grid-template-columns: 1fr; }
    }
    .radio-card {
      display: flex; align-items: center; gap: 11px;
      padding: 11px 14px; border-radius: 10px;
      border: 1px solid var(--border-color); background: var(--bg-primary);
      color: var(--text-secondary); font-size: 0.88rem; font-weight: 500;
      cursor: pointer; transition: border-color 0.15s ease, background-color 0.15s ease, color 0.15s ease;
      &:hover { border-color: var(--focus-border); color: var(--text-primary); }
      &.active { border-color: var(--accent); background: var(--accent-soft); color: var(--text-primary); font-weight: 600; }
      input[type="radio"] {
        appearance: none; -webkit-appearance: none;
        width: 18px; height: 18px; min-width: 18px; min-height: 18px;
        margin: 0; padding: 0; border-radius: 50%;
        border: 2px solid var(--checkbox-border); background: transparent;
        cursor: pointer; flex-shrink: 0;
        transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
        &:checked {
          border-color: var(--accent);
          background: var(--accent);
          box-shadow: inset 0 0 0 3.5px var(--bg-primary);
        }
      }
    }
    .zoom-box { margin-top: 16px; padding: 16px; border-radius: 12px; background: var(--bg-primary); border: 1px solid var(--border-color); }
    .zoom-head { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; small { color: var(--text-muted); } }
    .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 220px), 1fr)); gap: 14px; }
    .two-col-grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 14px; @media (max-width: 760px) { grid-template-columns: 1fr; } }
    .day-chip-row { display: flex; flex-wrap: wrap; gap: 10px; }
    .seg-toggle {
      display: grid;
      grid-template-columns: 1fr 1fr;
      padding: 3px;
      border-radius: 10px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      gap: 4px;

      @media (max-width: 560px) {
        grid-template-columns: 1fr;
      }
    }
    .seg-option {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      border: 1px solid transparent;
      border-radius: 8px;
      background: transparent;
      color: var(--text-secondary);
      padding: 9px 14px;
      font-size: 0.88rem;
      font-weight: 500;
      cursor: pointer;
      text-align: center;
      transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;

      &:hover:not(.active) {
        color: var(--text-primary);
      }

      &.active {
        background: var(--accent-soft);
        border-color: var(--accent);
        color: var(--text-primary);
        font-weight: 600;
      }
    }
    .day-pill-btn {
      padding: 7px 16px;
      border-radius: 999px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      color: var(--text-muted);
      font-size: 0.86rem;
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, color 0.15s ease, border-color 0.15s ease;

      &:hover:not(.active) {
        border-color: var(--focus-border);
        color: var(--text-primary);
      }

      &.active {
        background: var(--accent);
        border-color: var(--accent);
        color: #ffffff;
      }
    }
    .tz-note {
      margin-top: 8px;
      font-size: 0.78rem;
      color: var(--text-muted);
    }
    .info-note { margin-top: 12px; padding: 10px 12px; border-radius: 8px; background: rgba(59,130,246,0.1); border: 1px solid rgba(59,130,246,0.28); color: var(--text-secondary); font-size: 0.82rem; line-height: 1.45; }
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
    .warn-banner {
      display: flex; align-items: center; gap: 10px;
      margin-top: 14px; padding: 11px 14px; border-radius: 8px;
      background: rgba(245,158,11,0.12); border: 1px solid rgba(245,158,11,0.35);
      color: #f59e0b; font-size: 0.83rem; line-height: 1.45;
      svg { flex-shrink: 0; }
    }
    .sub-section-head {
      display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
      margin: 18px 0 10px;
    }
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
    schedule_selection_mode: 'admin',
    org_timetable: {
      timezone: 'Asia/Kolkata',
      working_days: [0, 1, 2, 3, 4, 5],
      start_time: '09:00',
      end_time: '18:00',
      advance_booking_days: 15,
      portal_max_duration_minutes: 60,
      slot_gap_minutes: 5,
    },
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
  readonly modeCardOptions: Array<{ value: string; label: string }> = [
    { value: 'web_portal', label: 'Web Portal' },
    { value: 'zoom', label: 'Zoom Meeting' },
    { value: 'google_meet', label: 'Google Meet' },
    { value: 'teams', label: 'Microsoft Teams' },
  ];
  copiedLinkField: 'zoom' | 'google_meet' | '' = '';
  private copyTimer: any = null;
  readonly weekDays = [
    { value: 0, label: 'Mon' },
    { value: 1, label: 'Tue' },
    { value: 2, label: 'Wed' },
    { value: 3, label: 'Thu' },
    { value: 4, label: 'Fri' },
    { value: 5, label: 'Sat' },
    { value: 6, label: 'Sun' },
  ];
  readonly baseTimeOptions: UiSelectOption[] = Array.from({ length: 48 }, (_, idx) => {
    const h24 = Math.floor(idx / 2);
    const min = idx % 2 === 0 ? '00' : '30';
    const val = `${String(h24).padStart(2, '0')}:${min}`;
    return { value: val, label: this.format24hTo12h(val) };
  });
  private customTimeCache = new Map<string, UiSelectOption[]>();
  readonly timerPresets = [
    { sec: 60, label: '1 min' },
    { sec: 120, label: '2 min' },
    { sec: 180, label: '3 min' },
    { sec: 300, label: '5 min' },
    { sec: 600, label: '10 min' },
    { sec: 900, label: '15 min' },
  ];

  get isCustomTimerValue(): boolean {
    const cur = Number(this.settings?.question_timer_sec);
    return !this.timerPresets.some((p) => p.sec === cur);
  }
  saving = false;
  msg = '';
  err = '';

  get timetable(): any {
    if (!this.settings.org_timetable || typeof this.settings.org_timetable !== 'object') {
      this.settings.org_timetable = {
        timezone: 'Asia/Kolkata',
        working_days: [0, 1, 2, 3, 4, 5],
        start_time: '09:00',
        end_time: '18:00',
        advance_booking_days: 15,
        portal_max_duration_minutes: 60,
        slot_gap_minutes: 5,
      };
    }
    return this.settings.org_timetable;
  }

  private format24hTo12h(hhmm: string): string {
    const clean = /^\d{2}:\d{2}$/.test(String(hhmm || '')) ? String(hhmm) : '09:00';
    const [hStr, mStr] = clean.split(':');
    const h24 = Number(hStr);
    const period: 'AM' | 'PM' = h24 >= 12 ? 'PM' : 'AM';
    let h12 = h24 % 12;
    if (h12 === 0) h12 = 12;
    return `${String(h12).padStart(2, '0')}:${mStr} ${period}`;
  }

  getTimeOptions(currentValue: string): UiSelectOption[] {
    const clean = /^\d{2}:\d{2}$/.test(String(currentValue || '')) ? String(currentValue) : '09:00';
    if (this.baseTimeOptions.some((o) => o.value === clean)) {
      return this.baseTimeOptions;
    }
    const cached = this.customTimeCache.get(clean);
    if (cached) return cached;
    const merged = [...this.baseTimeOptions, { value: clean, label: this.format24hTo12h(clean) }].sort((a, b) =>
      String(a.value).localeCompare(String(b.value))
    );
    this.customTimeCache.set(clean, merged);
    return merged;
  }

  isWorkingDay(day: number): boolean {
    const arr = Array.isArray(this.timetable.working_days) ? this.timetable.working_days : [];
    return arr.includes(day);
  }

  toggleWorkingDay(day: number): void {
    const cur: number[] = Array.isArray(this.timetable.working_days) ? [...this.timetable.working_days] : [];
    const idx = cur.indexOf(day);
    if (idx >= 0) {
      if (cur.length <= 1) return;
      cur.splice(idx, 1);
    } else {
      cur.push(day);
    }
    cur.sort((a, b) => a - b);
    this.timetable.working_days = cur;
  }

  get zoomDurationWarning(): string {
    const totalQ = Number(this.settings.total_questions || 10);
    const timerSec = Number(this.settings.question_timer_sec ?? 300);
    if (!Number.isFinite(timerSec) || timerSec <= 0) return '';
    const exactMin = (totalQ * timerSec) / 60;
    if (exactMin <= 35) return '';
    const totalMin = Math.max(36, Math.round(exactMin));
    return `Estimated max exam time (${totalQ} questions × ${timerSec}s ≈ ${totalMin} min) exceeds Zoom's 35-minute limit. Zoom calls will auto-conclude at 35 min and score only displayed questions; reduce timer per question / student if needed or use Web Portal.`;
  }

  get sharedLinkConcurrencyWarning(): string {
    const mode = this.settings.conferencing_provider;
    if (mode === 'zoom' && String(this.settings.zoom_meeting_link || '').trim()) {
      return 'Shared Zoom link set: only one candidate can attend at a time (40-min exclusive slots in Student Select mode).';
    }
    if (mode === 'google_meet' && String(this.settings.google_meet_link || '').trim()) {
      return 'Shared Google Meet link set: only one candidate can attend at a time (55-min exclusive slots in Student Select mode).';
    }
    return '';
  }

  get validationError(): string | null {
    const tt = this.timetable;
    if (!Array.isArray(tt.working_days) || tt.working_days.length === 0) {
      return 'Select at least one working day for the Company Timetable.';
    }
    if (String(tt.end_time || '18:00') <= String(tt.start_time || '09:00')) {
      return 'Company Timetable closing time must be after opening time.';
    }
    const adv = Number(tt.advance_booking_days ?? 15);
    if (!Number.isFinite(adv) || adv < 1 || adv > 60) {
      return 'Advance Booking Limit must be between 1 and 60 days.';
    }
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

  copyMeetingLink(field: 'zoom' | 'google_meet', rawUrl: string): void {
    const clean = String(rawUrl || '').trim();
    if (!clean) return;
    navigator.clipboard?.writeText(clean).catch(() => {});
    this.copiedLinkField = field;
    if (this.copyTimer) clearTimeout(this.copyTimer);
    this.copyTimer = setTimeout(() => {
      this.copiedLinkField = '';
    }, 1800);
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
