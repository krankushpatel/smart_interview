import { ChangeDetectorRef, Component, NgZone, OnDestroy, OnInit, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { Subscription } from 'rxjs';
import { AdminService, QuestionRow, StudentRow } from '../../services/admin.service';
import { AuthService } from '../../services/auth.service';
import { RefreshService } from '../../services/refresh.service';
import { environment } from '../../../environments/environment';
import {
  AdminOverviewComponent,
  AdminSubmissionsComponent,
  AdminStudentsComponent,
  AdminQuestionsComponent,
  AdminLiveTrackingComponent,
  AdminBulkImportComponent,
  AdminSettingsComponent,
} from './components';

export type AdminTab =
  | 'overview'
  | 'submissions'
  | 'students'
  | 'questions'
  | 'live'
  | 'bulkimport'
  | 'settings';

@Component({
  selector: 'app-admin',
  standalone: true,
  imports: [
    CommonModule,
    AdminOverviewComponent,
    AdminSubmissionsComponent,
    AdminStudentsComponent,
    AdminQuestionsComponent,
    AdminLiveTrackingComponent,
    AdminBulkImportComponent,
    AdminSettingsComponent,
  ],
  templateUrl: './admin.page.html',
  styleUrls: ['./admin.page.scss'],
})
export class AdminPage implements OnInit, OnDestroy {
  readonly auth = inject(AuthService);
  private adminService = inject(AdminService);
  private refreshService = inject(RefreshService);
  private wsAuth = inject(AuthService);
  private ngZone = inject(NgZone);
  private cdr = inject(ChangeDetectorRef);
  private refreshSub?: Subscription;
  private livePollTimer: any = null;
  private livePollTick = 0;
  private liveWs: WebSocket | null = null;
  private liveWsReconnectTimer: any = null;
  private isDestroyed = false;
  private readonly handleVisibilityOrFocus = (): void => {
    if (document.visibilityState === 'visible' && !this.isDestroyed) {
      if (this.activeView === 'live') {
        void this.refreshLiveOnly();
      }
      this.connectLiveExamsWs();
    }
  };

  activeView: AdminTab = 'overview';
  studentsSubTab: 'individual' | 'groups' = 'individual';
  sidebarOpen = false;
  adminProfileName = '';
  adminPhotoPath = '';
  adminPhotoBroken = false;
  stats: any = {};
  selectedOverviewAttempt: string | number = 'latest';
  overviewAttemptLoading = false;
  highlightedSubmission: { username: string; attempt_number?: number; session_id?: string } | null = null;
  private overviewReqSeq = 0;
  submissions: any[] = [];
  students: StudentRow[] = [];
  questions: QuestionRow[] = [];
  categories: string[] = [];
  classes: string[] = [];
  liveExams: any[] = [];
  examSettings: any = {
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

  setView(view: string, keepHighlight = false): void {
    if (!keepHighlight) {
      this.highlightedSubmission = null;
    }
    if (view === 'students:groups') {
      this.activeView = 'students';
      this.studentsSubTab = 'groups';
    } else {
      this.activeView = view as AdminTab;
      if (this.activeView === 'students') {
        this.studentsSubTab = 'individual';
      }
    }
    this.sidebarOpen = false;
    if (this.activeView === 'live') {
      void this.refreshLiveOnly();
      this.startLivePolling();
    } else {
      this.stopLivePolling();
    }
  }

  onViewOverviewStudentSubmission(stu: { username: string; attempt_number?: number; session_id?: string }): void {
    this.highlightedSubmission = {
      username: stu.username,
      attempt_number: stu.attempt_number,
      session_id: stu.session_id,
    };
    this.setView('submissions', true);
  }

  getTitle(): string {
    const map: Record<AdminTab, string> = {
      overview: 'Overview',
      submissions: 'All Submissions',
      students: 'Students',
      questions: 'Question Bank',
      live: 'Live Tracking',
      bulkimport: 'Bulk Import',
      settings: 'Settings',
    };
    return map[this.activeView];
  }

  getSubtitle(): string {
    const map: Record<AdminTab, string> = {
      overview: 'Your organization at a glance. Track students, exams, and grading outcomes.',
      submissions: 'Review completed interviews, scores, proctoring logs, and recorded sessions.',
      students: 'Manage individual candidates, student groups, schedules, and exam attempts.',
      questions: 'Create, organize, and classify questions by topic, class, and difficulty.',
      live: 'Monitor active candidate interviews, camera feeds, and real-time alerts.',
      bulkimport: 'Import students and question banks in bulk using CSV or Excel templates.',
      settings: 'Manage interview options, time limits, recording preferences and evaluation settings.',
    };
    return map[this.activeView];
  }

  async ngOnInit(): Promise<void> {
    this.refreshSub = this.refreshService.refresh$.subscribe(() => {
      void this.loadAll();
    });
    await this.loadAll();
    this.connectLiveExamsWs();
    document.addEventListener('visibilitychange', this.handleVisibilityOrFocus);
    window.addEventListener('focus', this.handleVisibilityOrFocus);
  }

  ngOnDestroy(): void {
    this.isDestroyed = true;
    document.removeEventListener('visibilitychange', this.handleVisibilityOrFocus);
    window.removeEventListener('focus', this.handleVisibilityOrFocus);
    this.refreshSub?.unsubscribe();
    this.stopLivePolling();
    this.disconnectLiveExamsWs();
  }

  private startLivePolling(): void {
    this.stopLivePolling();
    this.livePollTick = 0;
    this.livePollTimer = setInterval(() => {
      if (this.activeView !== 'live') return;
      this.livePollTick++;
      const wsOpen = this.liveWs?.readyState === WebSocket.OPEN;
      // Poll every 5s when WS is closed, and safety-reconcile every 10s even when WS is open
      if (!wsOpen || this.livePollTick % 2 === 0) {
        void this.refreshLiveOnly();
      }
    }, 5000);
  }

  private connectLiveExamsWs(): void {
    if (this.isDestroyed) return;
    if (
      this.liveWs &&
      (this.liveWs.readyState === WebSocket.OPEN || this.liveWs.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }
    const token = this.wsAuth.getToken();
    if (!token) return;
    const tenantId = (this.wsAuth.getTenantId() || 'default').trim().toLowerCase();
    const wsUrl = `${environment.wsUrl}/ws/admin/live-exams?tenant_id=${encodeURIComponent(tenantId)}&token=${encodeURIComponent(token)}`;
    try {
      const ws = new WebSocket(wsUrl);
      this.liveWs = ws;
      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg?.type === 'live_exams_update' && Array.isArray(msg.exams)) {
            this.ngZone.run(() => {
              this.liveExams = msg.exams;
              this.stats = {
                ...(this.stats || {}),
                active_exams: typeof msg.count === 'number' ? msg.count : msg.exams.length,
              };
              this.cdr.detectChanges();
            });
          }
        } catch {}
      };
      ws.onclose = (ev) => {
        if (this.liveWs === ws) this.liveWs = null;
        if (this.isDestroyed || ev.code === 4401 || ev.code === 4403) return;
        this.liveWsReconnectTimer = setTimeout(() => {
          this.connectLiveExamsWs();
        }, 3000);
      };
      ws.onerror = () => {
        try {
          ws.close();
        } catch {}
      };
    } catch {}
  }

  private disconnectLiveExamsWs(): void {
    if (this.liveWsReconnectTimer) {
      clearTimeout(this.liveWsReconnectTimer);
      this.liveWsReconnectTimer = null;
    }
    if (this.liveWs) {
      this.liveWs.onmessage = null;
      this.liveWs.onclose = null;
      this.liveWs.onerror = null;
      try {
        this.liveWs.close();
      } catch {}
      this.liveWs = null;
    }
  }

  private stopLivePolling(): void {
    if (this.livePollTimer) {
      clearInterval(this.livePollTimer);
      this.livePollTimer = null;
    }
  }

  private async refreshLiveOnly(): Promise<void> {
    try {
      const [stats, live] = await Promise.all([
        this.adminService.getStats(this.selectedOverviewAttempt),
        this.adminService.getLiveExams(),
      ]);
      if (stats) this.stats = stats;
      const nextExams = live?.exams || [];
      this.liveExams = nextExams;
      this.stats = {
        ...(this.stats || {}),
        active_exams: nextExams.length,
      };
      this.cdr.markForCheck();
    } catch {}
  }

  async onOverviewAttemptChange(attempt: string | number): Promise<void> {
    const nextAttempt = attempt === null || attempt === undefined || attempt === '' ? 'latest' : attempt;
    this.selectedOverviewAttempt = nextAttempt;
    const seq = ++this.overviewReqSeq;
    this.overviewAttemptLoading = true;
    try {
      const stats = await this.adminService.getStats(nextAttempt);
      if (seq === this.overviewReqSeq && stats) {
        this.stats = stats;
      }
    } catch (err) {
      console.error('Failed to filter dashboard breakdown by attempt', err);
    } finally {
      if (seq === this.overviewReqSeq) {
        this.overviewAttemptLoading = false;
      }
    }
  }

  get adminDisplayName(): string {
    return this.adminProfileName || this.auth.getName();
  }

  get adminInitial(): string {
    return (this.adminDisplayName.trim().charAt(0) || 'A').toUpperCase();
  }

  get adminHeadPhotoUrl(): string {
    if (this.adminPhotoBroken) return '';
    const raw = this.adminPhotoPath || this.auth.getAdminPhotoPath();
    return raw ? this.auth.mediaUrl(raw) : '';
  }

  async loadAll(): Promise<void> {
    this.refreshService.setRefreshing(true);
    try {
      const [meRes, stats, subs, stu, q, cat, cls, live, setRes] = await Promise.all([
        this.adminService.getProfile().catch(() => null),
        this.adminService.getStats(this.selectedOverviewAttempt),
        this.adminService.getSubmissions(),
        this.adminService.getStudents(),
        this.adminService.getQuestions(),
        this.adminService.getCategories(),
        this.adminService.getClasses(),
        this.adminService.getLiveExams(),
        this.adminService.getExamSettings(),
      ]);
      if (meRes?.admin) {
        if (meRes.admin.name) this.adminProfileName = meRes.admin.name;
        const nextPhoto = String(meRes.admin.admin_photo_path || '').trim();
        if (nextPhoto !== this.adminPhotoPath) {
          this.adminPhotoBroken = false;
        }
        this.adminPhotoPath = nextPhoto;
        this.auth.setAdminPhotoPath(nextPhoto);
      }
      const maxAtt = Number(stats?.max_attempt ?? stats?.grade_breakdown?.max_attempt ?? 0);
      if (typeof this.selectedOverviewAttempt === 'number' && this.selectedOverviewAttempt > maxAtt) {
        this.selectedOverviewAttempt = 'latest';
        this.stats = (await this.adminService.getStats('latest')) || stats || {};
      } else {
        this.stats = stats || {};
      }
      this.submissions = subs.submissions || [];
      this.students = stu.students || [];
      this.questions = q.questions || [];
      this.categories = cat.categories || [];
      this.classes = cls.classes || [];
      this.liveExams = live.exams || [];
      if (setRes?.settings) this.examSettings = setRes.settings;
    } catch (err) {
      console.error('Failed to load admin console data', err);
    } finally {
      this.refreshService.setRefreshing(false);
    }
  }
}
