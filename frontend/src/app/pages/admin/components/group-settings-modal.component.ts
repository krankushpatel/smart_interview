import { Component, EventEmitter, HostListener, Input, OnChanges, Output, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, CategoryOption, DifficultyCounts, GroupRow, GroupSettings, QuestionAvailability } from '../../../services/admin.service';
import { CategoryPickerComponent } from './category-picker.component';
import { QuestionLevelConfigComponent, getQuestionDistributionError } from './question-level-config.component';
import { UiNumberInputComponent } from '../../../components/ui-number-input/ui-number-input.component';

@Component({
  selector: 'app-group-settings-modal',
  standalone: true,
  imports: [CommonModule, FormsModule, CategoryPickerComponent, QuestionLevelConfigComponent, UiNumberInputComponent],
  template: `
    <div class="modal-backdrop" *ngIf="open && group" (click)="closed.emit()">
      <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="group-settings-modal-title" (click)="$event.stopPropagation()">
        <div class="modal-head">
          <div>
            <h3 id="group-settings-modal-title">Group Settings</h3>
            <span class="sub-hint">{{ hasCustomOverride ? 'Custom Group Override (applies only to this group)' : 'Using Organization Defaults' }}</span>
          </div>
          <span class="pill">{{ group.name }}</span>
        </div>

        <div class="grid-2">
          <div class="field">
            <label>Total Questions</label>
            <app-ui-number-input [min]="1" [max]="100" [(ngModel)]="settings.total_questions"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Question Timer (sec)</label>
            <app-ui-number-input [min]="30" [max]="3600" [(ngModel)]="settings.question_timer_sec"></app-ui-number-input>
          </div>
          <div class="field">
            <label>Max Attempts</label>
            <app-ui-number-input [min]="1" [max]="20" [(ngModel)]="settings.max_attempts"></app-ui-number-input>
          </div>
        </div>

        <label class="check-row">
          <input type="checkbox" [(ngModel)]="settings.allow_typing" />
          <span>Allow typed answers (only for this group)</span>
        </label>

        <div class="config-boxes">
          <app-category-picker
            title="Question Categories for This Group"
            [options]="categoryOptions"
            [(selected)]="settings.selected_categories"
            (selectedChange)="onCategoriesChanged($event)"
            [showSaveButton]="false"
          ></app-category-picker>

          <app-question-level-config
            [(totalQuestions)]="settings.total_questions"
            [difficultyCounts]="settings.difficulty_counts || { Easy: 0, Medium: 0, Hard: 0 }"
            (difficultyCountsChange)="settings.difficulty_counts = $event"
            [availability]="availability"
            [loadingAvailability]="loadingAvailability"
            [showTotalInput]="false"
          ></app-question-level-config>
        </div>

        <div class="msg-err" *ngIf="err">{{ err }}</div>
        <div class="warn-banner" *ngIf="groupZoomDurationWarning">{{ groupZoomDurationWarning }}</div>
        <div class="modal-actions">
          <button type="button" class="btn-secondary" *ngIf="hasCustomOverride" [disabled]="saving" (click)="resetToOrg()">
            Reset to Org Defaults
          </button>
          <div style="flex: 1"></div>
          <button type="button" class="btn-secondary" (click)="closed.emit()">Cancel</button>
          <button type="button" class="btn-primary" [disabled]="saving || !!distError" (click)="save()">
            {{ saving ? 'Saving...' : 'Save Settings' }}
          </button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 225; }
    .modal-box { width: 100%; max-width: 520px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; max-height: 90vh; overflow-y: auto; }
    .modal-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 14px; h3 { margin: 0 0 2px; } }
    .sub-hint { font-size: 0.78rem; color: var(--text-muted); }
    .pill { font-size: 0.78rem; font-weight: 600; padding: 4px 10px; border-radius: 999px; background: rgba(59,130,246,0.14); color: var(--accent); }
    .grid-2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; }
    .field { margin-bottom: 12px; label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } input { width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .config-boxes { display: flex; flex-direction: column; gap: 12px; margin-bottom: 14px; }
    .check-row { display: flex; align-items: center; gap: 8px; font-size: 0.86rem; color: var(--text-secondary); margin: 4px 0 14px; cursor: pointer; }
    .chips { display: flex; flex-wrap: wrap; gap: 8px; }
    .chip { padding: 5px 12px; border-radius: 999px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-secondary); font-size: 0.82rem; font-weight: 600; cursor: pointer; &.selected { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .msg-err { margin-bottom: 10px; padding: 10px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
    .warn-banner { margin-bottom: 10px; padding: 10px 12px; border-radius: 8px; background: rgba(245,158,11,0.12); border: 1px solid rgba(245,158,11,0.35); color: #f59e0b; font-size: 0.82rem; line-height: 1.4; }
    .modal-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
    .btn-primary { padding: 9px 16px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .btn-secondary { padding: 9px 14px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
  `],
})
export class GroupSettingsModalComponent implements OnChanges {
  @Input() open = false;
  @Input() group: GroupRow | null = null;
  @Output() closed = new EventEmitter<void>();
  @Output() saved = new EventEmitter<void>();

  private adminService = inject(AdminService);

  categoryOptions: CategoryOption[] = [];
  hasCustomOverride = false;
  availability: QuestionAvailability | null = null;
  loadingAvailability = false;
  private availSeq = 0;
  settings: GroupSettings = {
    allow_typing: true,
    question_timer_sec: 300,
    total_questions: 10,
    max_attempts: 3,
    selected_categories: [],
    difficulty_counts: { Easy: 0, Medium: 0, Hard: 0 },
  };
  saving = false;
  err = '';

  get groupZoomDurationWarning(): string {
    const totalMin = Math.round(((this.settings.total_questions || 10) * (this.settings.question_timer_sec || 300)) / 60);
    if (totalMin <= 35) return '';
    return `Estimated max exam time (${this.settings.total_questions} questions × ${this.settings.question_timer_sec}s ≈ ${totalMin} min) exceeds Zoom's 35-min meeting cap. For Zoom interviews, only displayed questions before 35 min are scored.`;
  }

  get distError(): string {
    return getQuestionDistributionError(
      this.settings.total_questions,
      this.settings.difficulty_counts || { Easy: 0, Medium: 0, Hard: 0 },
      this.availability
    );
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.open && this.group) {
      this.closed.emit();
    }
  }

  async ngOnChanges(): Promise<void> {
    if (this.open && this.group) {
      this.err = '';
      this.hasCustomOverride = Boolean(this.group.settings);
      try {
        const [catRes, orgRes] = await Promise.all([
          this.adminService.getScopedCategories(this.group.group_id),
          this.adminService.getExamSettings(),
        ]);
        this.categoryOptions = catRes.categories || [];
        const org = orgRes?.settings || {};
        const s = this.group.settings;
        const dc = s?.difficulty_counts || { Easy: 0, Medium: 0, Hard: 0 };
        this.settings = {
          allow_typing: s?.allow_typing ?? org.allow_typing ?? true,
          question_timer_sec: s?.question_timer_sec ?? org.question_timer_sec ?? 300,
          total_questions: s?.total_questions ?? org.total_questions ?? 10,
          max_attempts: s?.max_attempts ?? org.max_attempts_default ?? 3,
          selected_categories: [...(s?.selected_categories || [])],
          difficulty_counts: {
            Easy: Number(dc.Easy || 0),
            Medium: Number(dc.Medium || 0),
            Hard: Number(dc.Hard || 0),
          },
        };
        await this.refreshAvailability(this.settings.selected_categories);
      } catch {
        this.categoryOptions = [];
      }
    }
  }

  onCategoriesChanged(cats: string[]): void {
    this.settings.selected_categories = cats;
    void this.refreshAvailability(cats);
  }

  private async refreshAvailability(cats: string[]): Promise<void> {
    if (!this.group) return;
    const seq = ++this.availSeq;
    this.loadingAvailability = true;
    try {
      const res = await this.adminService.getQuestionAvailability({
        group_id: this.group.group_id,
        selected_categories: cats || [],
      });
      if (seq === this.availSeq) {
        this.availability = res;
      }
    } catch {
      if (seq === this.availSeq) {
        this.availability = null;
      }
    } finally {
      if (seq === this.availSeq) {
        this.loadingAvailability = false;
      }
    }
  }

  async save(): Promise<void> {
    if (!this.group) return;
    const dErr = this.distError;
    if (dErr) {
      this.err = dErr;
      return;
    }
    this.err = '';
    this.saving = true;
    try {
      await this.adminService.saveGroupSettings(this.group.group_id, this.settings);
      this.saved.emit();
      this.closed.emit();
    } catch (e: any) {
      this.err = e?.error?.detail?.[0]?.msg || e?.error?.detail || 'Could not save group settings.';
    } finally {
      this.saving = false;
    }
  }

  async resetToOrg(): Promise<void> {
    if (!this.group) return;
    this.err = '';
    this.saving = true;
    try {
      await this.adminService.resetGroupSettings(this.group.group_id);
      this.saved.emit();
      this.closed.emit();
    } catch (e: any) {
      this.err = e?.error?.detail || 'Could not reset group settings.';
    } finally {
      this.saving = false;
    }
  }
}
