import { Component, EventEmitter, Input, OnChanges, Output } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { CategoryOption } from '../../../services/admin.service';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';

@Component({
  selector: 'app-category-picker',
  standalone: true,
  imports: [CommonModule, FormsModule, UiSelectComponent],
  template: `
    <div class="picker-wrap">
      <div class="summary-bar">
        <div class="selected-list">
          <span class="muted" *ngIf="selected.length === 0">All eligible topics (No restriction)</span>
          <span class="sel-chip" *ngFor="let c of selected">
            {{ c }}
            <span class="out-scope" *ngIf="!isInScope(c)" title="Outside current group/org scope">(out of scope)</span>
            <button type="button" class="rm-btn" (click)="removeOne(c)" title="Remove">&times;</button>
          </span>
        </div>
        <div class="bar-actions">
          <button type="button" class="btn-sm" (click)="expanded = !expanded">
            {{ expanded ? 'Hide Picker' : (selected.length > 0 ? 'Edit Categories' : 'Select Categories') }}
          </button>
          <button type="button" class="btn-sm primary" *ngIf="showSaveButton" [disabled]="saving" (click)="saveClicked.emit(selected)">
            {{ saving ? 'Saving...' : 'Save' }}
          </button>
        </div>
      </div>

      <div class="picker-drawer" *ngIf="expanded">
        <div class="filter-row">
          <app-ui-select
            [compact]="true"
            [(ngModel)]="selectedClass"
            [options]="availableClasses"
            [prefixOptions]="classPrefixOptions"
            placeholder="All Classes / Subjects"
          ></app-ui-select>
          <input type="text" [(ngModel)]="search" placeholder="Search category..." />
        </div>

        <div class="quick-row">
          <span class="count-txt">Showing {{ filteredOptions.length }} of {{ options.length }}</span>
          <div class="quick-btns">
            <button type="button" class="link-btn" (click)="selectAllVisible()">Select All Visible</button>
            <button type="button" class="link-btn" (click)="clearAll()">Clear All</button>
          </div>
        </div>

        <div *ngIf="filteredOptions.length === 0" class="muted" style="padding: 10px 0;">
          No categories match this filter.
        </div>

        <div class="chips-scroll" *ngIf="filteredOptions.length > 0">
          <button
            type="button"
            class="chip"
            *ngFor="let opt of filteredOptions"
            [class.selected]="selectedSet.has(opt.name)"
            (click)="toggle(opt.name)"
          >
            {{ opt.name }}
          </button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .summary-bar { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; flex-wrap: wrap; }
    .selected-list { flex: 1; display: flex; flex-wrap: wrap; gap: 6px; align-items: center; min-height: 28px; }
    .sel-chip { display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 999px; background: rgba(59,130,246,0.14); border: 1px solid rgba(59,130,246,0.35); color: var(--accent); font-size: 0.78rem; font-weight: 600; }
    .out-scope { font-size: 0.7rem; color: #f59e0b; font-weight: 500; }
    .rm-btn { border: none; background: transparent; color: inherit; font-weight: 700; cursor: pointer; padding: 0 2px; line-height: 1; }
    .bar-actions { display: flex; gap: 6px; flex-shrink: 0; }
    .picker-drawer { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border-color); }
    .filter-row { display: grid; grid-template-columns: 1fr 1.2fr; gap: 8px; margin-bottom: 8px; select, input { width: 100%; box-sizing: border-box; padding: 7px 10px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-primary); font-size: 0.84rem; } }
    .quick-row { display: flex; justify-content: space-between; align-items: center; margin-bottom: 8px; font-size: 0.76rem; color: var(--text-muted); }
    .quick-btns { display: flex; gap: 10px; }
    .link-btn { border: none; background: transparent; color: var(--accent); font-weight: 600; font-size: 0.78rem; cursor: pointer; padding: 0; }
    .chips-scroll { max-height: 210px; overflow-y: auto; display: flex; flex-wrap: wrap; gap: 7px; padding-right: 4px; }
    .chip { padding: 4px 11px; border-radius: 999px; border: 1px solid var(--border-color); background: var(--bg-secondary); color: var(--text-secondary); font-size: 0.8rem; font-weight: 600; cursor: pointer; &.selected { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .muted { font-size: 0.82rem; color: var(--text-muted); }
    .btn-sm { padding: 5px 11px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; font-size: 0.8rem; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &:disabled { opacity: 0.6; } }
  `],
})
export class CategoryPickerComponent implements OnChanges {
  @Input() options: CategoryOption[] = [];
  @Input() selected: string[] = [];
  @Input() showSaveButton = true;
  @Input() saving = false;
  @Output() selectedChange = new EventEmitter<string[]>();
  @Output() saveClicked = new EventEmitter<string[]>();

  expanded = false;
  readonly classPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Classes / Subjects' }];
  selectedClass = '';
  search = '';
  selectedSet = new Set<string>();
  private scopeNames = new Set<string>();

  ngOnChanges(): void {
    this.selectedSet = new Set(this.selected || []);
    this.scopeNames = new Set((this.options || []).map((o) => o.name));
  }

  get availableClasses(): string[] {
    const set = new Set<string>();
    for (const o of this.options) {
      for (const cl of o.class_names || []) set.add(cl);
    }
    return Array.from(set).sort((a, b) => a.localeCompare(b));
  }

  get filteredOptions(): CategoryOption[] {
    const q = this.search.trim().toLowerCase();
    return this.options.filter((o) => {
      if (this.selectedClass && !(o.class_names || []).includes(this.selectedClass)) return false;
      if (q && !o.name.toLowerCase().includes(q)) return false;
      return true;
    });
  }

  isInScope(cat: string): boolean {
    return this.scopeNames.has(cat);
  }

  toggle(cat: string): void {
    if (this.selectedSet.has(cat)) {
      this.selectedSet.delete(cat);
    } else {
      this.selectedSet.add(cat);
    }
    this.emitSelection();
  }

  removeOne(cat: string): void {
    this.selectedSet.delete(cat);
    this.emitSelection();
  }

  selectAllVisible(): void {
    for (const o of this.filteredOptions) this.selectedSet.add(o.name);
    this.emitSelection();
  }

  clearAll(): void {
    this.selectedSet.clear();
    this.emitSelection();
  }

  private emitSelection(): void {
    const next = Array.from(this.selectedSet);
    this.selected = next;
    this.selectedChange.emit(next);
  }
}
