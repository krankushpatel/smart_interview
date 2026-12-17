import { Component, EventEmitter, Input, OnChanges, OnInit, Output, SimpleChanges, inject } from '@angular/core';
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
          <button type="button" class="btn-primary" (click)="openAddStudent(null, null)">+ Add Student</button>
        </div>

        <div class="bulk-bar" *ngIf="selectedUsernames.size > 0">
          <span>{{ selectedUsernames.size }} selected</span>
          <app-ui-select
            class="inline-select"
            [compact]="true"
            [(ngModel)]="assignGroupId"
            [options]="groups"
            optionValueKey="group_id"
            optionLabelKey="name"
            [prefixOptions]="assignGroupPrefixOptions"
            placeholder="Choose group..."
          ></app-ui-select>
          <button type="button" class="btn-sm primary" [disabled]="!assignGroupId" (click)="assignSelectedToGroup()">Assign to Group</button>
          <button type="button" class="btn-sm primary" (click)="openBulkSchedule()">Bulk Schedule</button>
          <button type="button" class="btn-sm" (click)="selectedUsernames.clear()">Clear</button>
        </div>

        <div *ngIf="filteredIndividual.length === 0" class="empty-state">
          <p class="empty-msg">
            {{ search.trim() ? 'No individual students match your search.' : 'No individual students found in this organization.' }}
          </p>
          <app-reset-filter-button
            *ngIf="search.trim()"
            label="Clear Search"
            class="empty-reset-btn"
            (resetClicked)="search = ''"
          ></app-reset-filter-button>
        </div>

        <div class="list-grid" *ngIf="filteredIndividual.length > 0">
          <div class="item-card group-row" *ngFor="let s of filteredIndividual" (click)="openProfile(s.username)">
            <label class="sel-check" (click)="$event.stopPropagation()">
              <input type="checkbox" [checked]="selectedUsernames.has(s.username)" (change)="toggleSelect(s.username)" />
            </label>
            <div class="item-main">
              <div class="title-row">
                <strong>{{ s.name }} <small>({{ s.username }})</small></strong>
                <span class="pill" [class.ok]="s.face_registered">{{ s.face_registered ? 'Face ID Registered' : 'Face ID Pending' }}</span>
                <span class="pill danger" *ngIf="s.is_terminated">Terminated</span>
                <span
                  class="pill"
                  [class.ok]="s.schedule_summary?.has_schedule && s.schedule_summary?.slot_status === 'active'"
                  [class.danger]="s.schedule_summary?.slot_status === 'missed'"
                  *ngIf="s.schedule_summary as ss"
                >
                  {{ formatStudentScheduleBadge(ss) }}
                </span>
              </div>
              <span class="sub-line">
                {{ s.email }} &middot; Group: None &middot; Attempts: {{ s.attempts_taken }}/{{ s.max_attempts }}
                <ng-container *ngIf="s.schedule_summary?.has_schedule && s.schedule_summary?.start_time as st">
                  &middot; Slot: {{ st | date:'d MMM, h:mm a':'+0530' }} IST
                </ng-container>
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
                <button type="button" class="btn-sm" (click)="openGroupDetail(g, 'questions')">Questions</button>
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
            <div *ngIf="groupMembers.length === 0" class="empty-state">No students in this group yet.</div>

            <div class="list-grid" *ngIf="groupMembers.length > 0">
              <div class="item-card group-row" *ngFor="let s of groupMembers" (click)="openProfile(s.username)">
                <div class="item-main">
                  <div class="title-row">
                    <strong>{{ s.name }} <small>({{ s.username }})</small></strong>
                    <span class="pill" [class.ok]="s.face_registered">{{ s.face_registered ? 'Face ID Registered' : 'Face ID Pending' }}</span>
                    <span class="pill danger" *ngIf="s.is_terminated">Terminated</span>
                    <span
                      class="pill"
                      [class.ok]="s.schedule_summary?.has_schedule && s.schedule_summary?.slot_status === 'active'"
                      [class.danger]="s.schedule_summary?.slot_status === 'missed'"
                      *ngIf="s.schedule_summary as ss"
                    >
                      {{ formatStudentScheduleBadge(ss) }}
                    </span>
                  </div>
                  <span class="sub-line">
                    {{ s.email }} &middot; Attempts: {{ s.attempts_taken }}/{{ s.max_attempts }}
                    <ng-container *ngIf="s.schedule_summary?.has_schedule && s.schedule_summary?.start_time as st">
                      &middot; Slot: {{ st | date:'d MMM, h:mm a':'+0530' }} IST
                    </ng-container>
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
      (closed)="showGroupModal = false"
      (saved)="reloadAll()"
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
      [confirmLabel]="confirmLabel"
      [busyLabel]="confirmBusyLabel"
      [checkboxLabel]="confirmCheckboxLabel"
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
    .subtab { padding: 8px 16px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-secondary); font-weight: 600; cursor: pointer; &.active { background: var(--accent); color: #fff; border-color: var(--accent); } }
    .panel-top { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin-bottom: 14px; }
    .search-wrap { position: relative; flex: 1; min-width: 200px; display: flex; align-items: center; }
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
    .bulk-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 10px 14px; margin-bottom: 12px; border-radius: 10px; background: rgba(59,130,246,0.1); border: 1px solid rgba(59,130,246,0.3); font-size: 0.88rem; font-weight: 600; }
    .inline-select { min-width: 170px; width: auto; }
    .group-header { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; padding-bottom: 12px; border-bottom: 1px solid var(--border-color); }
    .group-title { flex: 1; min-width: 180px; h3 { margin: 0 0 2px; } }
    .list-grid { display: grid; gap: 10px; }
    .item-card { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; padding: 14px; border-radius: 10px; background: var(--bg-primary); border: 1px solid var(--border-color); &.group-row { cursor: pointer; transition: border-color 0.15s; &:hover { border-color: var(--accent); } } }
    .sel-check { display: flex; align-items: center; cursor: pointer; }
    .item-main { flex: 1; min-width: 220px; &.clickable { cursor: pointer; } }
    .title-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 4px; }
    .sub-line { font-size: 0.84rem; color: var(--text-secondary); display: block; }
    .topic-row { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 6px; }
    .topic-chip { font-size: 0.74rem; padding: 2px 8px; border-radius: 999px; background: var(--bg-secondary); border: 1px solid var(--border-color); color: var(--text-secondary); }
    .match-chip { font-size: 0.74rem; font-weight: 600; padding: 3px 9px; border-radius: 999px; background: rgba(59,130,246,0.14); border: 1px solid rgba(59,130,246,0.35); color: var(--accent); cursor: pointer; }
    .pill { font-size: 0.74rem; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: rgba(245,158,11,0.14); color: #f59e0b; &.ok { background: rgba(16,185,129,0.14); color: #10b981; } &.info { background: rgba(59,130,246,0.14); color: var(--accent); } &.danger { background: rgba(239,68,68,0.14); color: var(--danger); } }
    .item-actions { display: flex; flex-wrap: wrap; gap: 8px; }
    .btn-primary { padding: 10px 18px; border: none; border-radius: 8px; background: var(--accent); color: #fff; font-weight: 600; cursor: pointer; }
    .btn-secondary { padding: 10px 18px; border: 1px solid var(--border-color); border-radius: 8px; background: var(--bg-primary); color: var(--text-primary); font-weight: 600; cursor: pointer; }
    .btn-sm { padding: 6px 12px; border: 1px solid var(--border-color); border-radius: 7px; background: var(--bg-secondary); color: var(--text-primary); font-weight: 600; cursor: pointer; &.primary { background: var(--accent); color: #fff; border-color: var(--accent); } &.danger { border-color: rgba(239,68,68,0.35); color: var(--danger); } }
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

  subTab: 'individual' | 'groups' = 'individual';
  groupDetailTab: 'students' | 'questions' = 'students';
  search = '';
  groupSearch = '';
  groups: GroupRow[] = [];
  readonly assignGroupPrefixOptions: UiSelectOption[] = [{ value: '', label: 'Choose group...' }];
  selectedGroup: GroupRow | null = null;
  selectedUsernames = new Set<string>();
  assignGroupId = '';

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
  confirmLabel = 'Delete';
  confirmBusyLabel = 'Deleting...';
  confirmCheckboxLabel: string | null = null;
  confirmChecked = false;
  confirmBusy = false;
  actionMsg = '';
  actionErr = '';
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

  get filteredIndividual(): StudentRow[] {
    const q = this.search.trim().toLowerCase();
    if (!q) return this.individualStudents;
    return this.individualStudents.filter(
      (s) =>
        s.username.toLowerCase().includes(q) ||
        s.name.toLowerCase().includes(q) ||
        s.email.toLowerCase().includes(q)
    );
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

  toggleSelect(username: string): void {
    if (this.selectedUsernames.has(username)) {
      this.selectedUsernames.delete(username);
    } else {
      this.selectedUsernames.add(username);
    }
  }

  async assignSelectedToGroup(): Promise<void> {
    if (!this.assignGroupId || this.selectedUsernames.size === 0) return;
    await this.adminService.addGroupMembers(this.assignGroupId, Array.from(this.selectedUsernames));
    this.selectedUsernames.clear();
    this.assignGroupId = '';
    await this.reloadAll();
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

  formatStudentScheduleBadge(ss?: StudentRow['schedule_summary']): string {
    if (!ss || ss.slot_status === 'no_timetable' || ss.slot_status === 'consumed') return 'No Slot';
    const modeMap: Record<string, string> = {
      web_portal: 'Chrome',
      zoom: 'Zoom',
      google_meet: 'Meet',
      teams: 'Teams',
    };
    const m = modeMap[ss.conferencing_provider || 'web_portal'] || 'Chrome';
    if (ss.slot_status === 'missed') return `${m} · Missed`;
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
    this.confirmLabel = 'Delete';
    this.confirmBusyLabel = 'Deleting...';
    this.confirmCheckboxLabel = 'Also delete all students from this group?';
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

  askDeleteStudent(student: StudentRow): void {
    this.confirmTitle = 'Delete Student';
    this.confirmMessage = `Permanently delete "${student.name}" (${student.username})? This action cannot be undone.`;
    this.confirmLabel = 'Delete';
    this.confirmBusyLabel = 'Deleting...';
    this.confirmCheckboxLabel = null;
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
    this.confirmLabel = 'Yes, Reset';
    this.confirmBusyLabel = 'Resetting...';
    this.confirmCheckboxLabel = null;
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
      this.actionErr = e?.error?.detail || 'Action failed.';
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
