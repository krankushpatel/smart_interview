import { Component, ElementRef, EventEmitter, HostListener, Input, OnChanges, OnInit, Output, SimpleChanges, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminService, GroupRow, QuestionRow, StudentRow, TimetableRow } from '../../../services/admin.service';
import { AddStudentModalComponent } from './add-student-modal.component';
import { EditStudentModalComponent } from './edit-student-modal.component';
import { StudentProfileModalComponent } from './student-profile-modal.component';
import { CreateGroupModalComponent } from './create-group-modal.component';
import { GroupSettingsModalComponent } from './group-settings-modal.component';
import { ConfirmDeleteModalComponent } from './confirm-delete-modal.component';
import { ScheduleModalComponent } from './schedule-modal.component';
import { QuestionModalComponent } from './question-modal.component';
import { AdminQuestionsComponent } from './admin-questions.component';
import { ResetFilterButtonComponent } from './reset-filter-button.component';
import { UiSelectComponent, UiSelectOption } from '../../../components/ui-select/ui-select.component';

@Component({
  selector: 'app-admin-students',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    AddStudentModalComponent,
    EditStudentModalComponent,
    StudentProfileModalComponent,
    CreateGroupModalComponent,
    GroupSettingsModalComponent,
    ConfirmDeleteModalComponent,
    ScheduleModalComponent,
    QuestionModalComponent,
    AdminQuestionsComponent,
    ResetFilterButtonComponent,
    UiSelectComponent,
  ],
  template: `
    <div class="panel">
      <div class="subtab-bar">
        <button type="button" class="subtab" [class.active]="subTab === 'individual'" (click)="subTab = 'individual'; selectedGroup = null; actionErr = ''; actionMsg = ''">
          Individual ({{ individualStudents.length }})
        </button>
        <button type="button" class="subtab" [class.active]="subTab === 'groups'" (click)="subTab = 'groups'; actionErr = ''; actionMsg = ''">
          Groups ({{ groups.length }})
        </button>
      </div>
      <div class="msg-ok" *ngIf="actionMsg">{{ actionMsg }}</div>
      <div class="msg-err" *ngIf="actionErr">{{ actionErr }}</div>

      <!-- INDIVIDUAL TAB -->
      <ng-container *ngIf="subTab === 'individual'">
        <div class="panel-top">
          <div class="search-wrap">
            <input class="search-input" type="text" [(ngModel)]="search" placeholder="Search individual students by name, username, or email..." />
            <button
              type="button"
              class="search-clear-btn"
              *ngIf="search.trim()"
              (click)="search = ''"
              title="Clear search"
              aria-label="Clear individual student search"
            >
              &times;
            </button>
          </div>
          <app-ui-select
            class="filter-select"
            [(ngModel)]="filterSchedule"
            [options]="scheduleFilterOptions"
            [prefixOptions]="scheduleFilterPrefixOptions"
            placeholder="All Students"
            ariaLabel="Filter individual students by schedule status"
          ></app-ui-select>
          <app-reset-filter-button *ngIf="hasActiveIndividualFilters" (resetClicked)="resetIndividualFilters()"></app-reset-filter-button>
          <button type="button" class="btn-primary" (click)="openAddStudent(null, null)">+ Add Student</button>
        </div>

        <div class="bulk-bar" *ngIf="selectedUsernames.size > 0">
          <span>{{ selectedUsernames.size }} selected</span>
          <div class="assign-group-wrap" (click)="$event.stopPropagation()">
            <button
              type="button"
              class="btn-sm primary assign-trigger-btn"
              [disabled]="assigningGroup"
              (click)="toggleAssignGroupMenu()"
              [attr.aria-expanded]="assignMenuOpen"
            >
              <span>{{ assigningGroup ? 'Assigning...' : 'Assign to Group' }}</span>
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <polyline points="6 9 12 15 18 9"></polyline>
              </svg>
            </button>

            <div class="assign-menu" *ngIf="assignMenuOpen" role="listbox" aria-label="Select group to assign">
              <div class="assign-menu-caret" aria-hidden="true"></div>
              <div class="assign-menu-search">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <circle cx="11" cy="11" r="8"></circle>
                  <line x1="21" y1="21" x2="16.65" y2="16.65"></line>
                </svg>
                <input
                  #assignSearchInput
                  type="text"
                  [(ngModel)]="assignGroupQuery"
                  placeholder="Search or create group..."
                  (keydown.escape)="assignMenuOpen = false"
                />
              </div>

              <div class="assign-menu-list">
                <button
                  type="button"
                  class="assign-menu-item"
                  *ngFor="let g of filteredAssignGroups"
                  (click)="assignSelectedToGroup(g.group_id, g.name)"
                >
                  {{ g.name }}
                </button>
                <div class="assign-menu-empty" *ngIf="filteredAssignGroups.length === 0">
                  No matching groups
                </div>
              </div>

              <button type="button" class="assign-menu-create" (click)="openCreateGroupFromAssign()">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <line x1="12" y1="5" x2="12" y2="19"></line>
                  <line x1="5" y1="12" x2="19" y2="12"></line>
                </svg>
                <span>{{ assignGroupQuery.trim() ? 'Create "' + assignGroupQuery.trim() + '"' : 'Create new group' }}</span>
              </button>
            </div>
          </div>
          <button type="button" class="btn-sm primary" (click)="openBulkSchedule()">Bulk Schedule</button>
          <button type="button" class="btn-sm" (click)="selectedUsernames.clear(); assignMenuOpen = false">Clear</button>
          <button type="button" class="btn-sm danger" (click)="askBulkDeleteStudents()">Delete</button>
        </div>

        <div *ngIf="filteredIndividual.length === 0" class="empty-state">
          <p class="empty-msg">
            {{ hasActiveIndividualFilters ? 'No individual students match your filters.' : 'No individual students found in this organization.' }}
          </p>
          <app-reset-filter-button
            *ngIf="hasActiveIndividualFilters"
            class="empty-reset-btn"
            (resetClicked)="resetIndividualFilters()"
          ></app-reset-filter-button>
        </div>

        <div class="select-all-row" *ngIf="filteredIndividual.length > 0">
          <label class="select-all-label">
            <input
              type="checkbox"
              [checked]="isAllIndividualSelected"
              [indeterminate]="isSomeIndividualSelected"
              (change)="toggleSelectAllIndividual()"
            />
            <span>Select All ({{ filteredIndividual.length }})</span>
          </label>
        </div>

        <div class="list-grid" *ngIf="filteredIndividual.length > 0">
          <div class="item-card group-row" *ngFor="let s of filteredIndividual" (click)="openProfile(s.username)">
            <label class="sel-check" (click)="$event.stopPropagation()">
              <input type="checkbox" [checked]="selectedUsernames.has(s.username)" (change)="toggleSelect(s.username)" />
            </label>
            <div class="item-main">
              <div class="title-row">
                <strong>{{ s.name }}</strong>
                <span class="pill" [class.ok]="s.face_registered">{{ s.face_registered ? 'Face ID Registered' : 'Face ID Pending' }}</span>
                <span class="pill danger" *ngIf="s.is_terminated">Terminated</span>
                <span
                  class="pill"
                  [ngClass]="getScheduleBadgeClass(ss)"
                  *ngIf="s.schedule_summary as ss"
                >
                  {{ formatStudentScheduleBadge(ss) }}
                </span>
              </div>
              <span class="sub-line">
                {{ s.email }} &middot; Group: None &middot; Attempts: {{ s.attempts_taken ?? 0 }} / {{ s.max_attempts ?? 3 }}
              </span>
            </div>
            <div class="item-actions" (click)="$event.stopPropagation()">
              <button type="button" class="btn-sm" (click)="openEditStudent(s)">Edit</button>
              <button type="button" class="btn-sm" (click)="openSchedule(s.username, s.name, 'student')">Schedule</button>
              <button type="button" class="btn-sm" (click)="askResetAttempts(s)">Reset</button>
              <button type="button" class="btn-sm danger" (click)="askDeleteStudent(s)">Delete</button>
            </div>
          </div>
        </div>
      </ng-container>

      <!-- GROUPS TAB -->
      <ng-container *ngIf="subTab === 'groups'">
        <ng-container *ngIf="!selectedGroup; else groupDetailTpl">
          <div class="panel-top">
            <div class="search-wrap">
              <input class="search-input" type="text" [(ngModel)]="groupSearch" placeholder="Search by Group, Student Name, or Email..." />
              <button
                type="button"
                class="search-clear-btn"
                *ngIf="groupSearch.trim()"
                (click)="groupSearch = ''"
                title="Clear search"
                aria-label="Clear group search"
              >
                &times;
              </button>
            </div>
            <button type="button" class="btn-primary" (click)="openGroupModal(null)">+ Create Group</button>
          </div>

          <div *ngIf="filteredGroups.length === 0" class="empty-state">
            <p class="empty-msg">
              {{ groupSearch.trim() ? 'No matching groups or students found.' : 'No groups created yet. Create a group to organize students.' }}
            </p>
            <app-reset-filter-button
              *ngIf="groupSearch.trim()"
              label="Clear Search"
              class="empty-reset-btn"
              (resetClicked)="groupSearch = ''"
            ></app-reset-filter-button>
          </div>

          <div class="list-grid" *ngIf="filteredGroups.length > 0">
            <div class="item-card group-row" *ngFor="let g of filteredGroups" (click)="openGroupDetail(g, 'students')">
              <div class="item-main">
                <div class="title-row">
                  <strong>{{ g.name }}</strong>
                  <span class="pill">{{ g.student_count }} {{ g.student_count === 1 ? 'Student' : 'Students' }}</span>
                  <span class="pill info">{{ getGroupQuestionCount(g.group_id) }} {{ getGroupQuestionCount(g.group_id) === 1 ? 'Question' : 'Questions' }}</span>
                </div>
                <span class="sub-line" *ngIf="g.description">{{ g.description }}</span>
                <div class="topic-row" *ngIf="g.topics.length > 0">
                  <span class="topic-chip" *ngFor="let t of g.topics">{{ t }}</span>
                </div>
                <div class="topic-row" *ngIf="groupSearch.trim() && getMatchingMembers(g).length > 0">
                  <button
                    type="button"
                    class="match-chip"
                    *ngFor="let m of getMatchingMembers(g)"
                    (click)="$event.stopPropagation(); openProfile(m.username)"
                  >
                    {{ m.name }} ({{ m.email }})
                  </button>
                </div>
              </div>
              <div class="item-actions" (click)="$event.stopPropagation()">
                <button type="button" class="btn-sm" (click)="openSchedule(g.group_id, g.name, 'group')">Schedule</button>
                <button type="button" class="btn-sm" (click)="openGroupSettings(g)">Setting</button>
                <button type="button" class="btn-sm" (click)="openGroupModal(g)">Edit</button>
                <button type="button" class="btn-sm danger" (click)="askDeleteGroup(g)">Delete</button>
              </div>
            </div>
          </div>
        </ng-container>

        <ng-template #groupDetailTpl>
          <div class="group-header">
            <button type="button" class="btn-sm" (click)="selectedGroup = null">&larr; All Groups</button>
            <div class="group-title">
              <h3>{{ selectedGroup!.name }}</h3>
              <span class="sub-line">{{ selectedGroup!.description || 'Group members & interview schedule' }}</span>
            </div>
            <div class="item-actions">
              <button type="button" class="btn-sm" (click)="openGroupModal(selectedGroup!)">Edit Group</button>
              <button type="button" class="btn-sm primary" (click)="openGroupQuestionModal(selectedGroup!)">+ Add Question</button>
              <button type="button" class="btn-primary" (click)="openAddStudent(selectedGroup!.group_id, selectedGroup!.name)">+ Add Student to Group</button>
            </div>
          </div>

          <div class="subtab-bar" style="margin-bottom: 14px;">
            <button
              type="button"
              class="subtab"
              [class.active]="groupDetailTab === 'students'"
              (click)="groupDetailTab = 'students'"
            >
              Students ({{ groupMembers.length }})
            </button>
            <button
              type="button"
              class="subtab"
              [class.active]="groupDetailTab === 'questions'"
              (click)="groupDetailTab = 'questions'"
            >
              View Questions ({{ selectedGroupQuestionCount }})
            </button>
          </div>

          <ng-container *ngIf="groupDetailTab === 'students'">
            <div class="panel-top" *ngIf="groupMembers.length > 0">
              <div class="search-wrap">
                <input class="search-input" type="text" [(ngModel)]="groupStudentSearch" placeholder="Search group students by name, username, or email..." />
                <button
                  type="button"
                  class="search-clear-btn"
                  *ngIf="groupStudentSearch.trim()"
                  (click)="groupStudentSearch = ''"
                  title="Clear search"
                  aria-label="Clear group student search"
                >
                  &times;
                </button>
              </div>
              <app-ui-select
                class="filter-select"
                [(ngModel)]="groupFilterSchedule"
                [options]="scheduleFilterOptions"
                [prefixOptions]="scheduleFilterPrefixOptions"
                placeholder="All Students"
                ariaLabel="Filter group students by schedule status"
              ></app-ui-select>
              <app-reset-filter-button *ngIf="hasActiveGroupMemberFilters" (resetClicked)="resetGroupMemberFilters()"></app-reset-filter-button>
            </div>

            <div *ngIf="groupMembers.length === 0" class="empty-state">No students in this group yet.</div>
            <div *ngIf="groupMembers.length > 0 && filteredGroupMembers.length === 0" class="empty-state">
              <p class="empty-msg">No students in this group match your filters.</p>
              <app-reset-filter-button class="empty-reset-btn" (resetClicked)="resetGroupMemberFilters()"></app-reset-filter-button>
            </div>

            <div class="list-grid" *ngIf="filteredGroupMembers.length > 0">
              <div class="item-card group-row" *ngFor="let s of filteredGroupMembers" (click)="openProfile(s.username)">
                <div class="item-main">
                  <div class="title-row">
                    <strong>{{ s.name }}</strong>
                    <span class="pill" [class.ok]="s.face_registered">{{ s.face_registered ? 'Face ID Registered' : 'Face ID Pending' }}</span>
                    <span class="pill danger" *ngIf="s.is_terminated">Terminated</span>
                    <span
                      class="pill"
                      [ngClass]="getScheduleBadgeClass(ss)"
                      *ngIf="s.schedule_summary as ss"
                    >
                      {{ formatStudentScheduleBadge(ss) }}
                    </span>
                  </div>
                  <span class="sub-line">
                    {{ s.email }} &middot; Attempts: {{ s.attempts_taken ?? 0 }} / {{ s.max_attempts ?? 3 }}
                  </span>
                </div>
                <div class="item-actions" (click)="$event.stopPropagation()">
                  <button type="button" class="btn-sm" (click)="openEditStudent(s)">Edit</button>
                  <button type="button" class="btn-sm" (click)="openSchedule(s.username, s.name, 'student')">Schedule</button>
                  <button type="button" class="btn-sm" (click)="removeFromGroup(selectedGroup!.group_id, s.username)">Remove</button>
                  <button type="button" class="btn-sm danger" (click)="askDeleteStudent(s)">Delete</button>
                </div>
              </div>
            </div>
          </ng-container>

          <app-admin-questions
            *ngIf="groupDetailTab === 'questions'"
            [questions]="questions"
            [categories]="categories"
            [classes]="classes"
            [lockedGroupId]="selectedGroup!.group_id"
            [lockedGroupName]="selectedGroup!.name"
            (changed)="reloadAll()"
          ></app-admin-questions>
        </ng-template>
      </ng-container>
    </div>

    <app-add-student-modal
      [open]="showAddModal"
      [tenantId]="tenantId"
      [groupId]="addTargetGroupId"
      [groupName]="addTargetGroupName"
      (closed)="showAddModal = false"
      (created)="reloadAll()"
    ></app-add-student-modal>

    <app-edit-student-modal
      [open]="showEditModal"
      [student]="editingStudent"
      [groups]="groups"
      (closed)="showEditModal = false"
      (saved)="reloadAll()"
    ></app-edit-student-modal>

    <app-student-profile-modal
      [open]="showProfileModal"
      [username]="profileUsername"
      (closed)="showProfileModal = false"
      (updated)="reloadAll()"
      (editRequested)="showProfileModal = false; openEditStudent($event)"
      (scheduleRequested)="showProfileModal = false; openSchedule($event.username, $event.name, 'student')"
    ></app-student-profile-modal>

    <app-create-group-modal
      [open]="showGroupModal"
      [group]="editingGroup"
      [initialName]="newGroupInitialName"
      (closed)="closeGroupModal()"
      (saved)="reloadAll()"
      (created)="onGroupCreated($event)"
    ></app-create-group-modal>

    <app-group-settings-modal
      [open]="showGroupSettingsModal"
      [group]="settingsGroup"
      (closed)="showGroupSettingsModal = false"
      (saved)="reloadAll()"
    ></app-group-settings-modal>

    <app-confirm-delete-modal
      [open]="confirmOpen"
      [title]="confirmTitle"
      [message]="confirmMessage"
      [messageBefore]="confirmMessageBefore"
      [highlightText]="confirmHighlightText"
      [messageAfter]="confirmMessageAfter"
      [confirmLabel]="confirmLabel"
      [busyLabel]="confirmBusyLabel"
      [checkboxLabel]="confirmCheckboxLabel"
      [requireCheckbox]="confirmRequireCheckbox"
      [showDangerIcon]="confirmShowDangerIcon"
      [(checked)]="confirmChecked"
      [busy]="confirmBusy"
      (cancelled)="confirmOpen = false"
      (confirmed)="executeConfirmedDelete()"
    ></app-confirm-delete-modal>

    <app-schedule-modal
      [open]="showScheduleModal"
      [targetId]="schTarget"
      [targetLabel]="schLabel"
      [targetType]="schType"
      [bulkUsernames]="schBulkUsernames"
      (closed)="closeScheduleModal()"
      (saved)="onScheduleSaved()"
    ></app-schedule-modal>

    <app-question-modal
      [open]="showGroupQuestionModal"
      [lockedGroupId]="questionTargetGroupId"
      [lockedGroupName]="questionTargetGroupName"
      [initialMode]="'single'"
      [categories]="categories"
      [classes]="classes"
      (closed)="showGroupQuestionModal = false"
      (saved)="reloadAll()"
    ></app-question-modal>
  `,
  styles: [`
    .panel { background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 18px 20px; }
    .subtab-bar { display: flex; gap: 8px; margin-bottom: 14px; border-bottom: 1px solid var(--border-color); padding-bottom: 10px; }
    .subtab {
      padding: 8px 16px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
      background: var(--bg-primary);
      color: var(--text-secondary);
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
      &:hover:not(.active) { background: var(--bg-elevated); border-color: rgba(59,130,246,0.45); color: var(--text-primary); }
      &.active { background: var(--accent); color: #fff; border-color: var(--accent); }
    }
    .panel-top { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-bottom: 14px; }
    .search-wrap { position: relative; flex: 1.5; min-width: 200px; display: flex; align-items: center; }
    .filter-select { flex: 1; min-width: 180px; max-width: 240px; }
    .search-input { width: 100%; padding: 9px 34px 9px 12px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); }
    .search-clear-btn {
      position: absolute;
      right: 8px;
      width: 22px;
      height: 22px;
      border: none;
      border-radius: 50%;
      background: var(--bg-elevated);
      color: var(--text-secondary);
      font-size: 1rem;
      line-height: 1;
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 0;
      cursor: pointer;
      transition: color 0.15s ease, background-color 0.15s ease;
      &:hover { color: var(--text-primary); background: var(--accent-soft); }
    }
    .bulk-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 10px 14px; margin-bottom: 12px; border-radius: 10px; background: rgba(59,130,246,0.1); border: 1px solid rgba(59,130,246,0.3); font-size: 0.88rem; font-weight: 600; position: relative; }
    .assign-group-wrap { position: relative; display: inline-flex; }
    .assign-trigger-btn { display: inline-flex; align-items: center; gap: 6px; }
    .assign-menu {
      position: absolute;
      top: calc(100% + 10px);
      left: 0;
      width: 268px;
      border-radius: 12px;
      border: 1px solid var(--border-color);
      background: var(--bg-secondary);
      box-shadow: 0 14px 32px rgba(2, 6, 23, 0.45);
      z-index: 60;
      padding: 8px 0 0;
    }
    .assign-menu-caret {
      position: absolute;
      top: -6px;
      left: 64px;
      width: 10px;
      height: 10px;
      background: var(--bg-secondary);
      border-left: 1px solid var(--border-color);
      border-top: 1px solid var(--border-color);
      transform: rotate(45deg);
    }
    .assign-menu-search {
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 2px 10px 8px;
      padding: 0 10px;
      border-radius: 8px;
      border: 1px solid var(--border-color);
      background: var(--bg-primary);
      color: var(--text-muted);

      &:focus-within {
        border-color: var(--focus-border);
      }

      svg { flex-shrink: 0; }

      input {
        width: 100%;
        border: none !important;
        background: transparent;
        color: var(--text-primary);
        font-size: 0.85rem;
        padding: 8px 0;
        outline: none;
        box-shadow: none !important;
      }
    }
    .assign-menu-list {
      max-height: 210px;
      overflow-y: auto;
      padding: 0 6px 6px;
    }
    .assign-menu-item {
      display: block;
      width: 100%;
      padding: 8px 10px;
      border: none;
      border-radius: 8px;
      background: transparent;
      color: var(--text-primary);
      font-size: 0.88rem;
      font-weight: 500;
      text-align: left;
      cursor: pointer;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      transition: background-color 0.14s ease;

      &:hover {
        background: var(--bg-elevated);
      }
    }
    .assign-menu-empty {
      padding: 10px 10px;
      font-size: 0.83rem;
      font-weight: 500;
      color: var(--text-muted);
      text-align: center;
    }
    .assign-menu-create {
      display: flex;
      align-items: center;
      gap: 8px;
      width: 100%;
      padding: 10px 14px;
      border: none;
      border-top: 1px solid var(--border-color);
      border-radius: 0 0 12px 12px;
      background: transparent;
      color: var(--text-secondary);
      font-size: 0.86rem;
      font-weight: 600;
      text-align: left;
      cursor: pointer;
      transition: background-color 0.14s ease, color 0.14s ease;

      &:hover {
        background: var(--bg-elevated);
        color: var(--text-primary);
      }
    }
    .group-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; padding-bottom: 12px; border-bottom: 1px solid var(--border-color); }
    .group-title { flex: 1; min-width: 180px; h3 { margin: 0 0 2px; } }
    .list-grid { display: grid; gap: 10px; }
    .select-all-row { display: flex; align-items: center; padding: 4px 14px 10px; }
    .select-all-label {
      display: inline-flex;
      align-items: center;
      gap: 9px;
      cursor: pointer;
      user-select: none;
      font-size: 0.86rem;
      font-weight: 600;
      color: var(--text-secondary);
      &:hover { color: var(--text-primary); }
      input { cursor: pointer; }
    }
    .item-card { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); &.group-row { cursor: pointer; transition: border-color 0.15s; &:hover { border-color: var(--accent); } } }
    .sel-check { display: flex; align-items: center; cursor: pointer; }
    .item-main { flex: 1; min-width: 220px; &.clickable { cursor: pointer; } }
    .title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 4px; }
    .sub-line { font-size: 0.84rem; color: var(--text-secondary); display: block; }
    .topic-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
    .topic-chip { font-size: 0.74rem; padding: 2px 8px; border-radius: 999px; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); }
    .match-chip { font-size: 0.74rem; font-weight: 600; padding: 3px 9px; border-radius: 999px; background: rgba(59,130,246,0.14); border: 1px solid rgba(59,130,246,0.35); color: var(--accent); cursor: pointer; }
    .pill { font-size: 0.74rem; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: rgba(245,158,11,0.14); color: #f59e0b; &.ok { background: rgba(16,185,129,0.14); color: #10b981; } &.info { background: rgba(59,130,246,0.14); color: var(--accent); } &.danger { background: rgba(239,68,68,0.14); color: var(--danger); } &.muted { background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); } }
    .item-actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .btn-primary {
      padding: 10px 18px;
      border: none;
      border-radius: 8px;
      background: var(--accent);
      color: #fff;
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease;
      &:hover:not(:disabled) { background: var(--accent-hover); }
    }
    .btn-secondary {
      padding: 10px 18px;
      border: 1px solid var(--border-color);
      border-radius: 8px;
      background: var(--bg-primary);
      color: var(--text-primary);
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
      &:hover:not(:disabled) { background: var(--bg-elevated); border-color: rgba(59,130,246,0.45); }
    }
    .btn-sm {
      padding: 6px 12px;
      border: 1px solid var(--border-color);
      border-radius: 7px;
      background: var(--bg-secondary);
      color: var(--text-primary);
      font-weight: 600;
      cursor: pointer;
      transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease;
      &:hover:not(:disabled) { background: var(--bg-elevated); border-color: rgba(59,130,246,0.45); }
      &.primary {
        background: var(--accent);
        color: #fff;
        border-color: var(--accent);
        &:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); color: #fff; }
      }
      &.danger {
        border-color: rgba(239,68,68,0.35);
        color: var(--danger);
        &:hover:not(:disabled) { background: rgba(239,68,68,0.07); border-color: rgba(239,68,68,0.65); color: var(--danger); }
      }
    }
    .empty-state { padding: 26px; text-align: center; color: var(--text-muted); border: 1px dashed var(--border-color); border-radius: 10px; }
    .empty-msg { margin: 0; }
    .empty-reset-btn { margin-top: 12px; }
    .modal-backdrop { position: fixed; inset: 0; background: rgba(2,6,23,0.72); display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 200; }
    .modal-box { width: 100%; max-width: 460px; background: var(--bg-secondary); border: 1px solid var(--border-color); border-radius: 14px; padding: 22px; h3 { margin: 0 0 14px; } }
    .field { margin-bottom: 12px; label { display: block; font-size: 0.84rem; font-weight: 600; color: var(--text-secondary); margin-bottom: 5px; } input { width: 100%; box-sizing: border-box; padding: 9px 11px; border-radius: 8px; border: 1px solid var(--border-color); background: var(--bg-primary); color: var(--text-primary); } }
    .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 14px; }
    .msg-ok { margin-bottom: 12px; padding: 10px 12px; border-radius: 8px; background: rgba(16,185,129,0.14); color: #10b981; font-size: 0.86rem; }
    .msg-err { margin-bottom: 12px; padding: 10px 12px; border-radius: 8px; background: rgba(239,68,68,0.14); color: var(--danger); font-size: 0.86rem; }
  `],
})
export class AdminStudentsComponent implements OnInit, OnChanges {
  @Input() students: StudentRow[] = [];
  @Input() questions: QuestionRow[] = [];
  @Input() categories: string[] = [];
  @Input() classes: string[] = [];
  @Input() tenantId = 'default';
  @Input() initialSubTab: 'individual' | 'groups' = 'individual';
  @Output() changed = new EventEmitter<void>();

  private adminService = inject(AdminService);

  @ViewChild('assignSearchInput') assignSearchInput?: ElementRef<HTMLInputElement>;

  subTab: 'individual' | 'groups' = 'individual';
  groupDetailTab: 'students' | 'questions' = 'students';
  search = '';
  filterSchedule = '';
  groupSearch = '';
  groupStudentSearch = '';
  groupFilterSchedule = '';
  readonly scheduleFilterPrefixOptions: UiSelectOption[] = [{ value: '', label: 'All Students' }];
  readonly scheduleFilterOptions: UiSelectOption[] = [
    { value: 'scheduled', label: 'Scheduled', dotColor: '#10b981' },
    { value: 'completed', label: 'Interview Completed', dotColor: '#3b82f6' },
    { value: 'missed', label: 'Interview Missed', dotColor: '#ef4444' },
    { value: 'no_slot', label: 'No Slot', dotColor: '#94a3b8' },
  ];
  groups: GroupRow[] = [];
  selectedGroup: GroupRow | null = null;
  selectedUsernames = new Set<string>();
  assignMenuOpen = false;
  assignGroupQuery = '';
  assigningGroup = false;
  newGroupInitialName = '';
  private assignAfterGroupCreate = false;

  showAddModal = false;
  addTargetGroupId: string | null = null;
  addTargetGroupName: string | null = null;

  showEditModal = false;
  editingStudent: StudentRow | null = null;

  showProfileModal = false;
  profileUsername: string | null = null;

  showGroupModal = false;
  editingGroup: GroupRow | null = null;

  showGroupSettingsModal = false;
  settingsGroup: GroupRow | null = null;

  confirmOpen = false;
  confirmTitle = '';
  confirmMessage = '';
  confirmMessageBefore = '';
  confirmHighlightText = '';
  confirmMessageAfter = '';
  confirmLabel = 'Delete';
  confirmBusyLabel = 'Deleting...';
  confirmCheckboxLabel: string | null = null;
  confirmChecked = false;
  confirmRequireCheckbox = false;
  confirmShowDangerIcon = false;
  confirmBusy = false;
  actionMsg = '';
  actionErr = '';
  private actionMsgTimer: ReturnType<typeof setTimeout> | null = null;
  private pendingDeleteAction: (() => Promise<void>) | null = null;

  showScheduleModal = false;
  schTarget = '';
  schLabel = '';
  schType: 'student' | 'group' = 'student';
  schBulkUsernames: string[] = [];

  showGroupQuestionModal = false;
  questionTargetGroupId: string | null = null;
  questionTargetGroupName: string | null = null;

  ngOnInit(): void {
    this.subTab = this.initialSubTab || 'individual';
    this.loadGroups();
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (changes['initialSubTab'] && changes['initialSubTab'].currentValue) {
      this.subTab = changes['initialSubTab'].currentValue;
      this.selectedGroup = null;
    }
    if (changes['students']) {
      const activeIndividual = new Set(this.individualStudents.map((s) => s.username));
      for (const uname of Array.from(this.selectedUsernames)) {
        if (!activeIndividual.has(uname)) {
          this.selectedUsernames.delete(uname);
        }
      }
      if (this.selectedUsernames.size === 0) {
        this.assignMenuOpen = false;
      }
    }
  }

  async loadGroups(): Promise<void> {
    try {
      const res = await this.adminService.getGroups();
      this.groups = res.groups || [];
      if (this.selectedGroup) {
        this.selectedGroup = this.groups.find((g) => g.group_id === this.selectedGroup!.group_id) || null;
      }
    } catch {
      this.groups = [];
    }
  }

  async reloadAll(): Promise<void> {
    await this.loadGroups();
    this.changed.emit();
  }

  openGroupDetail(group: GroupRow, tab: 'students' | 'questions' = 'students'): void {
    this.selectedGroup = group;
    this.groupDetailTab = tab;
    this.groupStudentSearch = '';
    this.groupFilterSchedule = '';
  }

  getGroupQuestionCount(groupId: string): number {
    return this.questions.filter((q) => q.group_id === groupId).length;
  }

  get selectedGroupQuestionCount(): number {
    return this.selectedGroup ? this.getGroupQuestionCount(this.selectedGroup.group_id) : 0;
  }

  get individualStudents(): StudentRow[] {
    return this.students.filter((s) => !s.group_id);
  }

  get hasActiveIndividualFilters(): boolean {
    return Boolean(this.search.trim() || this.filterSchedule);
  }

  resetIndividualFilters(): void {
    this.search = '';
    this.filterSchedule = '';
  }

  get hasActiveGroupMemberFilters(): boolean {
    return Boolean(this.groupStudentSearch.trim() || this.groupFilterSchedule);
  }

  resetGroupMemberFilters(): void {
    this.groupStudentSearch = '';
    this.groupFilterSchedule = '';
  }

  private matchesScheduleFilter(s: StudentRow, filterVal: string): boolean {
    if (!filterVal) return true;
    const st = String(s.schedule_summary?.slot_status || 'no_timetable').toLowerCase();
    if (filterVal === 'no_slot') return st === 'no_timetable';
    if (filterVal === 'missed') return st === 'missed';
    if (filterVal === 'completed') return st === 'completed' || st === 'ended' || st === 'consumed';
    if (filterVal === 'scheduled') return st === 'active';
    return true;
  }

  get filteredIndividual(): StudentRow[] {
    const q = this.search.trim().toLowerCase();
    return this.individualStudents.filter((s) => {
      if (!this.matchesScheduleFilter(s, this.filterSchedule)) return false;
      if (!q) return true;
      return (
        s.username.toLowerCase().includes(q) ||
        s.name.toLowerCase().includes(q) ||
        s.email.toLowerCase().includes(q)
      );
    });
  }

  get filteredGroupMembers(): StudentRow[] {
    const q = this.groupStudentSearch.trim().toLowerCase();
    return this.groupMembers.filter((s) => {
      if (!this.matchesScheduleFilter(s, this.groupFilterSchedule)) return false;
      if (!q) return true;
      return (
        s.username.toLowerCase().includes(q) ||
        s.name.toLowerCase().includes(q) ||
        s.email.toLowerCase().includes(q)
      );
    });
  }

  get filteredGroups(): GroupRow[] {
    const q = this.groupSearch.trim().toLowerCase();
    if (!q) return this.groups;
    return this.groups.filter(
      (g) =>
        g.name.toLowerCase().includes(q) ||
        (g.description || '').toLowerCase().includes(q) ||
        this.getMatchingMembers(g).length > 0
    );
  }

  getMatchingMembers(g: GroupRow): StudentRow[] {
    const q = this.groupSearch.trim().toLowerCase();
    if (!q) return [];
    return this.students.filter(
      (s) =>
        s.group_id === g.group_id &&
        (s.name.toLowerCase().includes(q) ||
          s.email.toLowerCase().includes(q) ||
          s.username.toLowerCase().includes(q))
    );
  }

  get groupMembers(): StudentRow[] {
    if (!this.selectedGroup) return [];
    return this.students.filter((s) => s.group_id === this.selectedGroup!.group_id);
  }

  @HostListener('document:click')
  onDocumentClick(): void {
    this.assignMenuOpen = false;
  }

  get filteredAssignGroups(): GroupRow[] {
    const q = this.assignGroupQuery.trim().toLowerCase();
    if (!q) return this.groups;
    return this.groups.filter((g) => (g.name || '').toLowerCase().includes(q));
  }

  toggleAssignGroupMenu(): void {
    this.assignMenuOpen = !this.assignMenuOpen;
    if (this.assignMenuOpen) {
      this.assignGroupQuery = '';
      setTimeout(() => this.assignSearchInput?.nativeElement?.focus(), 0);
    }
  }

  get isAllIndividualSelected(): boolean {
    const visible = this.filteredIndividual;
    return visible.length > 0 && visible.every((s) => this.selectedUsernames.has(s.username));
  }

  get isSomeIndividualSelected(): boolean {
    const visible = this.filteredIndividual;
    return visible.some((s) => this.selectedUsernames.has(s.username)) && !this.isAllIndividualSelected;
  }

  toggleSelectAllIndividual(): void {
    const visible = this.filteredIndividual;
    if (!visible.length) return;
    if (this.isAllIndividualSelected) {
      for (const s of visible) {
        this.selectedUsernames.delete(s.username);
      }
      if (this.selectedUsernames.size === 0) {
        this.assignMenuOpen = false;
      }
    } else {
      for (const s of visible) {
        this.selectedUsernames.add(s.username);
      }
    }
  }

  toggleSelect(username: string): void {
    if (this.selectedUsernames.has(username)) {
      this.selectedUsernames.delete(username);
      if (this.selectedUsernames.size === 0) this.assignMenuOpen = false;
    } else {
      this.selectedUsernames.add(username);
    }
  }

  private showTemporaryActionMsg(msg: string, durationMs = 3000): void {
    if (this.actionMsgTimer) {
      clearTimeout(this.actionMsgTimer);
      this.actionMsgTimer = null;
    }
    this.actionMsg = msg;
    this.actionMsgTimer = setTimeout(() => {
      if (this.actionMsg === msg) {
        this.actionMsg = '';
      }
      this.actionMsgTimer = null;
    }, durationMs);
  }

  async assignSelectedToGroup(groupId: string, groupName?: string): Promise<void> {
    if (!groupId || this.selectedUsernames.size === 0 || this.assigningGroup) return;
    this.assigningGroup = true;
    this.actionErr = '';
    this.actionMsg = '';
    const count = this.selectedUsernames.size;
    try {
      await this.adminService.addGroupMembers(groupId, Array.from(this.selectedUsernames));
      this.selectedUsernames.clear();
      this.assignMenuOpen = false;
      this.assignGroupQuery = '';
      const msg = groupName
        ? `${count} ${count === 1 ? 'student' : 'students'} added to "${groupName}".`
        : `${count} ${count === 1 ? 'student' : 'students'} added to the group.`;
      this.showTemporaryActionMsg(msg, 3000);
      await this.reloadAll();
    } catch (e: any) {
      this.actionErr = e?.error?.detail || 'Failed to add students to the group.';
    } finally {
      this.assigningGroup = false;
    }
  }

  openCreateGroupFromAssign(): void {
    this.assignMenuOpen = false;
    this.assignAfterGroupCreate = true;
    this.newGroupInitialName = this.assignGroupQuery.trim();
    this.assignGroupQuery = '';
    this.openGroupModal(null);
  }

  closeGroupModal(): void {
    this.showGroupModal = false;
    this.newGroupInitialName = '';
    this.assignAfterGroupCreate = false;
  }

  async onGroupCreated(group: GroupRow): Promise<void> {
    if (this.assignAfterGroupCreate && this.selectedUsernames.size > 0 && group?.group_id) {
      this.assignAfterGroupCreate = false;
      await this.assignSelectedToGroup(group.group_id, group.name);
      return;
    }
    this.assignAfterGroupCreate = false;
  }

  openAddStudent(groupId: string | null, groupName: string | null): void {
    this.addTargetGroupId = groupId;
    this.addTargetGroupName = groupName;
    this.showAddModal = true;
  }

  async openGroupQuestionModal(group: GroupRow): Promise<void> {
    this.questionTargetGroupId = group.group_id;
    this.questionTargetGroupName = group.name;
    try {
      const [catRes, clsRes] = await Promise.all([
        this.adminService.getCategories(),
        this.adminService.getClasses(),
      ]);
      this.categories = catRes.categories || [];
      this.classes = clsRes.classes || [];
    } catch {
      this.categories = [];
      this.classes = [];
    }
    this.showGroupQuestionModal = true;
  }

  openEditStudent(student: StudentRow): void {
    this.editingStudent = student;
    this.showEditModal = true;
  }

  getScheduleBadgeClass(ss?: StudentRow['schedule_summary']): string {
    if (!ss) return '';
    const st = String(ss.slot_status || '').toLowerCase();
    if (st === 'missed') return 'danger';
    if (st === 'completed' || st === 'ended' || st === 'consumed') return 'info';
    if (ss.has_schedule && st === 'active') return 'ok';
    return '';
  }

  formatStudentScheduleBadge(ss?: StudentRow['schedule_summary']): string {
    if (!ss || ss.slot_status === 'no_timetable') return 'No Slot';
    const modeMap: Record<string, string> = {
      web_portal: 'Web Portal',
      zoom: 'Zoom',
      google_meet: 'Meet',
      teams: 'Teams',
    };
    const m = modeMap[ss.conferencing_provider || 'web_portal'] || 'Web Portal';
    if (ss.slot_status === 'missed') return `${m} · Interview Missed`;
    if (ss.slot_status === 'completed' || ss.slot_status === 'ended' || ss.slot_status === 'consumed') {
      return `${m} · Interview Completed`;
    }
    if (ss.slot_status === 'inactive') return `${m} · Inactive`;
    return `${m} · ${ss.booked_by === 'student' ? 'Self-Booked' : 'Scheduled'}`;
  }

  openProfile(username: string): void {
    this.profileUsername = username;
    this.showProfileModal = true;
  }

  openGroupModal(group: GroupRow | null): void {
    this.editingGroup = group;
    this.showGroupModal = true;
  }

  openGroupSettings(group: GroupRow): void {
    this.settingsGroup = group;
    this.showGroupSettingsModal = true;
  }

  askDeleteGroup(group: GroupRow): void {
    this.confirmTitle = 'Delete Group';
    this.confirmMessage = `Delete group "${group.name}"? By default, member students will move to Individual.`;
    this.confirmMessageBefore = '';
    this.confirmHighlightText = '';
    this.confirmMessageAfter = '';
    this.confirmLabel = 'Delete';
    this.confirmBusyLabel = 'Deleting...';
    this.confirmCheckboxLabel = 'Also permanently delete all students and their history';
    this.confirmRequireCheckbox = false;
    this.confirmShowDangerIcon = false;
    this.confirmChecked = false;
    this.pendingDeleteAction = async () => {
      await this.adminService.deleteGroup(group.group_id, this.confirmChecked);
      if (this.selectedGroup?.group_id === group.group_id) {
        this.selectedGroup = null;
      }
      await this.reloadAll();
    };
    this.confirmOpen = true;
  }

  askBulkDeleteStudents(): void {
    const usernames = Array.from(this.selectedUsernames);
    if (usernames.length === 0) return;
    if (usernames.length === 1) {
      const target = this.students.find((s) => s.username === usernames[0]);
      if (target) {
        this.askDeleteStudent(target);
        return;
      }
    }
    const count = usernames.length;
    this.confirmTitle = 'Delete Selected Students Permanently?';
    this.confirmMessage = '';
    this.confirmMessageBefore = 'This will permanently remove ';
    this.confirmHighlightText = `${count} selected students`;
    this.confirmMessageAfter = ' along with all their attempt history, proctor logs, and PDF reports. This action cannot be undone.';
    this.confirmLabel = 'Delete Permanently';
    this.confirmBusyLabel = 'Deleting...';
    this.confirmCheckboxLabel = 'I understand this deletes all selected students and their attempt history.';
    this.confirmRequireCheckbox = true;
    this.confirmShowDangerIcon = true;
    this.confirmChecked = false;
    this.pendingDeleteAction = async () => {
      const res = await this.adminService.bulkDeleteStudents(usernames);
      this.selectedUsernames.clear();
      this.assignMenuOpen = false;
      const deletedCount = Number(res?.deleted_count ?? count);
      this.showTemporaryActionMsg(
        `Permanently deleted ${deletedCount} ${deletedCount === 1 ? 'student' : 'students'}.`,
        3500
      );
      await this.reloadAll();
    };
    this.confirmOpen = true;
  }

  askDeleteStudent(student: StudentRow): void {
    const attempts = Math.max(0, Number(student.attempts_taken || 0));
    const attemptPhrase = attempts > 0
      ? `all ${attempts} ${attempts === 1 ? 'attempt' : 'attempts'}, `
      : '';
    this.confirmTitle = 'Delete Student Permanently?';
    this.confirmMessage = '';
    this.confirmMessageBefore = 'This will permanently remove ';
    this.confirmHighlightText = student.name;
    this.confirmMessageAfter = ` along with ${attemptPhrase}proctor logs, and PDF reports. This action cannot be undone.`;
    this.confirmLabel = 'Delete Permanently';
    this.confirmBusyLabel = 'Deleting...';
    this.confirmCheckboxLabel = 'I understand this deletes all attempt history.';
    this.confirmRequireCheckbox = true;
    this.confirmShowDangerIcon = true;
    this.confirmChecked = false;
    this.pendingDeleteAction = async () => {
      await this.adminService.deleteStudent(student.username);
      await this.reloadAll();
    };
    this.confirmOpen = true;
  }

  askResetAttempts(student: StudentRow): void {
    this.confirmTitle = 'Reset Exam Attempts?';
    this.confirmMessage = `Reset attempts counter and clear any termination lock for "${student.name}" (${student.username})? Existing scores/recordings remain untouched.`;
    this.confirmMessageBefore = '';
    this.confirmHighlightText = '';
    this.confirmMessageAfter = '';
    this.confirmLabel = 'Yes, Reset';
    this.confirmBusyLabel = 'Resetting...';
    this.confirmCheckboxLabel = null;
    this.confirmRequireCheckbox = false;
    this.confirmShowDangerIcon = false;
    this.confirmChecked = false;
    this.pendingDeleteAction = async () => {
      await this.adminService.resetStudent(student.username);
      this.actionMsg = `Exam attempts reset for ${student.name} (${student.username}).`;
      await this.reloadAll();
      this.changed.emit();
    };
    this.confirmOpen = true;
  }

  async executeConfirmedDelete(): Promise<void> {
    if (!this.pendingDeleteAction) return;
    this.confirmBusy = true;
    this.actionErr = '';
    this.actionMsg = '';
    try {
      await this.pendingDeleteAction();
      this.confirmOpen = false;
    } catch (e: any) {
      this.confirmOpen = false;
      const detail = e?.error?.detail;
      this.actionErr = Array.isArray(detail) ? (detail[0]?.msg || 'Action failed.') : (detail || 'Action failed.');
    } finally {
      this.confirmBusy = false;
      this.pendingDeleteAction = null;
    }
  }

  async removeFromGroup(groupId: string, username: string): Promise<void> {
    this.actionErr = '';
    try {
      await this.adminService.removeGroupMember(groupId, username);
      await this.reloadAll();
    } catch (e: any) {
      this.actionErr = e?.error?.detail || 'Failed to remove student from group.';
    }
  }

  openSchedule(targetId: string, label: string, type: 'student' | 'group'): void {
    this.schBulkUsernames = [];
    this.schTarget = targetId;
    this.schLabel = label;
    this.schType = type;
    this.showScheduleModal = true;
  }

  openBulkSchedule(): void {
    const usernames = Array.from(this.selectedUsernames);
    if (usernames.length === 0) return;
    this.schBulkUsernames = usernames;
    this.schTarget = '__bulk__';
    this.schLabel = `${usernames.length} selected`;
    this.schType = 'student';
    this.showScheduleModal = true;
  }

  closeScheduleModal(): void {
    this.showScheduleModal = false;
    this.schBulkUsernames = [];
  }

  onScheduleSaved(): void {
    if (this.schBulkUsernames.length > 0) {
      this.selectedUsernames.clear();
      this.schBulkUsernames = [];
    }
    void this.reloadAll();
  }

  async resetAttempts(username: string): Promise<void> {
    await this.adminService.resetStudent(username);
    this.changed.emit();
  }
}
