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
    <div class="picker-card" [class.is-expanded]="expanded">
      <div class="picker-head" (click)="expanded = !expanded">
        <div class="picker-head-left">
          <strong class="picker-title">{{ title }}</strong>
          <div class="picker-sub" *ngIf="selected.length === 0">All eligible topics (No restriction)</div>
          <div class="selected-list" *ngIf="selected.length > 0 && !expanded" (click)="$event.stopPropagation()">
            <span class="sel-chip" *ngFor="let c of selected">
              <span>{{ c }}</span>
              <span class="out-scope" *ngIf="!isInScope(c)" title="Outside current group/org scope">(out of scope)</span>
              <button type="button" class="rm-btn" (click)="removeOne(c)" title="Remove">&times;</button>
            </span>
          </div>
          <div class="picker-sub" *ngIf="selected.length > 0 && expanded">
            {{ selected.length }} topic{{ selected.length === 1 ? '' : 's' }} selected
          </div>
        </div>
        <div class="bar-actions" (click)="$event.stopPropagation()">
          <button type="button" class="btn-toggle" (click)="expanded = !expanded" [attr.aria-expanded]="expanded">
            <span>{{ expanded ? 'Done' : 'Edit' }}</span>
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.2"
              stroke-linecap="round"
              stroke-linejoin="round"
              [class.rotated]="expanded"
              aria-hidden="true"
            >
              <polyline points="6 9 12 15 18 9"></polyline>
            </svg>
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
          <div class="search-input-wrap">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <circle cx="11" cy="11" r="8"></circle>
              <path d="m21 21-4.3-4.3"></path>
            </svg>
            <input type="text" [(ngModel)]="search" placeholder="Search category..." />
          </div>
        </div>

        <div class="quick-row">
          <span class="count-txt">Showing {{ filteredOptions.length }} of {{ options.length }}</span>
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
            <span>{{ opt.name }}</span>
            <span class="chip-x" *ngIf="selectedSet.has(opt.name)" aria-hidden="true">&times;</span>
          </button>
        </div>
      </div>
    </div>
  `,
  styles: [`
    .picker-card {
      padding: 14px 16px;
      border-radius: 12px;
      background: var(--bg-primary);
      border: 1px solid var(--border-color);
      transition: border-color 0.15s ease, box-shadow 0.15s ease;
      &.is-expanded {
        border-color: var(--accent);
        box-shadow: 0 0 0 1px var(--accent-soft);
      }
    }
    .picker-head {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 12px;
      cursor: pointer;
    }
    .picker-head-left {
      flex: 1;
      min-width: 0;
    }
    .picker-title {
      display: block;
      font-size: 0.9rem;
      font-weight: 700;
      color: var(--text-primary);
      margin-bottom: 3px;
    }
    .picker-sub {
      font-size: 0.8rem;
      color: var(--text-muted);
    }
    .selected-list { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-top: 6px; }
    .sel-chip { display: inline-flex; align-items: center; gap: 5px; padding: 3px 10px; border-radius: 999px; background: var(--accent-soft); border: 1px solid rgba(59,130,246,0.35); color: var(--accent-text); font-size: 0.78rem; font-weight: 600; }
    .out-scope { font-size: 0.7rem; color: #f59e0b; font-weight: 500; }
    .rm-btn { border: none; background: transparent; color: inherit; font-weight: 700; cursor: pointer; padding: 0 2px; line-height: 1; }
    .bar-actions { display: flex; gap: 6px; flex-shrink: 0; }
    .btn-toggle {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 6px 12px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
      background: var(--bg-secondary);
      color: var(--text-primary);
      font-weight: 600;
      font-size: 0.8rem;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease;
      &:hover { background: var(--bg-elevated); border-color: rgba(59,130,246,0.45); }
      svg { transition: transform 0.15s ease; }
      svg.rotated { transform: rotate(180deg); }
    }
    .picker-drawer { margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--border-color); }
    .filter-row {
      display: grid;
      grid-template-columns: 1fr 1.15fr;
      gap: 10px;
      margin-bottom: 10px;
      @media (max-width: 500px) { grid-template-columns: 1fr; }
    }
    .search-input-wrap {
      display: flex;
      align-items: center;
      gap: 8px;
      padding: 0 11px;
      border-radius: 8px;
      border: 1px solid var(--border-color);
      background: var(--bg-secondary);
      color: var(--text-muted);
      &:focus-within { border-color: var(--focus-border); }
      svg { flex-shrink: 0; }
      input {
        width: 100%;
        border: none !important;
        background: transparent !important;
        color: var(--text-primary);
        font-size: 0.84rem;
        padding: 7px 0 !important;
        outline: none;
        box-shadow: none !important;
      }
    }
    .quick-row { display: flex; justify-content: space-between; align-items: center; margin-bottom: 10px; font-size: 0.78rem; color: var(--text-muted); }
    .chips-scroll { max-height: 210px; overflow-y: auto; display: flex; flex-wrap: wrap; gap: 8px; padding-right: 4px; }
    .chip {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 12px;
      border-radius: 999px;
      border: 1px solid var(--border-color);
      background: var(--bg-secondary);
      color: var(--text-secondary);
      font-size: 0.8rem;
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
      &:hover:not(.selected) { background: var(--bg-elevated); border-color: rgba(59,130,246,0.45); color: var(--text-primary); }
      &.selected { background: var(--accent); color: #fff; border-color: var(--accent); }
    }
    .chip-x { font-size: 0.92rem; line-height: 1; opacity: 0.9; }
    .muted { font-size: 0.82rem; color: var(--text-muted); }
    .btn-sm { padding: 5px 11px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; font-size: 0.8rem; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &:disabled { opacity: 0.6; } }
  `],
})
export class CategoryPickerComponent implements OnChanges {
  @Input() title = 'Question Categories';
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

  private emitSelection(): void {
    const next = Array.from(this.selectedSet);
    this.selected = next;
    this.selectedChange.emit(next);
  }
}
