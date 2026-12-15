import { Component, OnDestroy, OnInit, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpClient } from '@angular/common/http';
import { Subscription, lastValueFrom } from 'rxjs';
import { environment } from '../../../environments/environment';
import { AuthService } from '../../services/auth.service';
import { BrandService } from '../../services/brand.service';
import { RefreshService } from '../../services/refresh.service';
import { UiSelectComponent, UiSelectOption } from '../../components/ui-select/ui-select.component';
import { UiNumberInputComponent } from '../../components/ui-number-input/ui-number-input.component';

interface DemoReplyRow {
  subject: string;
  message: string;
  sent_at: string;
  sent_by?: string;
}

interface DemoRequestRow {
  id: string;
  name: string;
  email: string;
  description: string;
  status: string;
  created_at: string;
  updated_at?: string;
  last_replied_at?: string;
  replies?: DemoReplyRow[];
}

interface TenantRow {
  tenant_id: string;
  org_name: string;
  org_type: string;
  admin_username: string;
  admin_name?: string;
  admin_email: string;
  admin_photo_path?: string;
  max_concurrent_bots: number;
  is_active?: boolean;
  created_at?: string;
  updated_at?: string;
}

interface BotSummary {
  active_bots: number;
  total_allotted_bots: number;
  pool_max_concurrent: number;
  active_organizations: number;
  worker_online: boolean;
}

@Component({
  selector: 'app-super-admin',
  standalone: true,
  imports: [CommonModule, FormsModule, UiSelectComponent, UiNumberInputComponent],
  templateUrl: './super-admin.page.html',
  styleUrls: ['./super-admin.page.scss'],
})
export class SuperAdminPage implements OnInit, OnDestroy {
  readonly auth = inject(AuthService);
  readonly brand = inject(BrandService);
  private refreshService = inject(RefreshService);
  private http = inject(HttpClient);
  private refreshSub?: Subscription;

  readonly demoStatusOptions: UiSelectOption[] = [
    { value: 'contacted', label: 'Accepted', dotColor: '#10b981' },
    { value: 'rejected', label: 'Rejected', dotColor: '#ef4444' },
  ];
  readonly singleSessionOptions: UiSelectOption[] = [
    { value: false, label: 'Off - Allow multiple tabs / devices' },
    { value: true, label: 'On - Force 1 active login per user' },
  ];
  readonly sttProviderOptions: UiSelectOption[] = [
    { value: 'deepgram', label: 'Deepgram' },
    { value: 'whisper', label: 'Whisper' },
  ];
  readonly deepgramModelOptions: string[] = ['nova-3', 'nova-2'];
  readonly botProviderOptions: UiSelectOption[] = [{ value: 'self_hosted', label: 'Self-Hosted Bot' }];
  readonly botBrowserModeOptions: UiSelectOption[] = [
    { value: true, label: 'Headless - Run in background (Recommended)' },
    { value: false, label: 'Visible - Show browser window' },
  ];
  readonly zoomBotJoinModeOptions: UiSelectOption[] = [
    { value: false, label: 'Guest - Join via guest link (Default)' },
    { value: true, label: 'Host - Join as meeting host' },
  ];
  readonly orgTypeOptions: UiSelectOption[] = [
    { value: 'company', label: 'Company' },
    { value: 'college', label: 'College' },
    { value: 'institute', label: 'Institute' },
    { value: 'other', label: 'Other' },
  ];
  readonly orgActiveOptions: UiSelectOption[] = [
    { value: true, label: 'Active (Enabled)' },
    { value: false, label: 'Inactive (All Logins & Interviews Stopped)' },
  ];

  activeTab: 'overview' | 'company' | 'settings' = 'overview';
  sidebarOpen = false;
  demoRequests: DemoRequestRow[] = [];
  demoFilterTab: 'new_request' | 'contacted' | 'rejected' | 'all' = 'new_request';
  tenants: TenantRow[] = [];
  publicConfig: any = null;
  botSummary: BotSummary = {
    active_bots: 0,
    total_allotted_bots: 0,
    pool_max_concurrent: 5,
    active_organizations: 0,
    worker_online: false,
  };
  botSummaryLoaded = false;
  activeUsersCount = 0;
  loading = false;

  // Platform Settings (editable overrides + API Keys)
  platformSettings: any = {
    app_name: 'Interview Platform',
    app_logo_path: 'assets/brand/Interviewer.png',
    gemini_model: 'gemini-2.5-flash',
    gemini_model_fallback: 'gemini-2.0-flash',
    openrouter_model: 'meta-llama/llama-3.3-70b-instruct:free',
    openrouter_model_fallback: 'google/gemma-3-27b-it:free',
    stt_provider: 'deepgram',
    deepgram_model: 'nova-3',
    deepgram_language: 'en',
    bot_name: 'AI Interviewer',
    bot_provider: 'self_hosted',
    bot_max_concurrent: 5,
    bot_headless: true,
    bot_silence_timeout_sec: 25,
    bot_warn_before_sec: 60,
    bot_candidate_wait_timeout_sec: 300,
    zoom_bot_join_as_host: false,
    single_session_per_user: false,
    demo_notify_email: '',
    gemini_api_key: '',
    openrouter_api_key: '',
    deepgram_api_key: '',
    smtp_host: 'smtp.gmail.com',
    smtp_port: '587',
    from_email: '',
    smtp_user: '',
    smtp_password: '',
    public_base_url: '',
    ngrok_domain: '',
    ngrok_authtoken: '',
    zoom_account_id: '',
    zoom_client_id: '',
    zoom_client_secret: '',
    zoom_video_sdk_key: '',
    zoom_video_sdk_secret: '',
    google_meet_client_id: '',
    google_meet_client_secret: '',
    google_meet_refresh_token: '',
    google_meet_bot_sessions: [] as any[],
    teams_tenant_id: '',
    teams_client_id: '',
    teams_client_secret: '',
    teams_organizer_user_id: '',
    custom_providers: [] as any[],
  };
  showKeys: Record<string, boolean> = {};
  clearSecrets: Record<string, boolean> = {};
  secretsStatus: any = {};
  secretsLoaded = false;
  savingSettings = false;
  zoomTesting = false;
  zoomTestResult: { success: boolean; message: string } | null = null;
  googleMeetTesting = false;
  googleMeetTestResult: { success: boolean; message: string } | null = null;
  uploadingMeetSession = false;
  testingMeetSessionId: string | null = null;
  meetSessionMsg: { success: boolean; message: string } | null = null;
  teamsTesting = false;
  teamsTestResult: { success: boolean; message: string } | null = null;
  smtpTesting = false;
  smtpTestResult: { success: boolean; message: string } | null = null;
  ngrokChecking = false;
  ngrokOnline = false;
  ngrokStatusMsg = '';
  uploadingLogo = false;
  showLogoPreview = false;
  logoPreviewUrl = '';
  showAddApiModal = false;
  newProviderDisplay = '';
  newProviderApiKey = '';
  newProviderModel = '';
  newProviderFallback = '';
  newProviderErr = '';
  settingsMsg = '';
  settingsErr = '';

  get logoFilename(): string {
    const raw = (this.platformSettings.app_logo_path || '').split('?')[0];
    const parts = raw.split('/');
    return parts[parts.length - 1] || 'Interviewer.png';
  }

  // Demo Reply Modal
  showDemoReplyModal = false;
  replyTargetReq: DemoRequestRow | null = null;
  replySubject = '';
  replyMessage = '';
  replyMarkContacted = true;
  replySending = false;
  replyErr = '';
  demoActionMsg = '';
  demoActionIsError = false;
  demoActionOnlyInNewRequest = false;
  private demoActionTimer?: ReturnType<typeof setTimeout>;
  expandedReplies: Record<string, boolean> = {};

  // Demo Status Confirmation & Rejected Bulk Delete
  demoStatusDraft: Record<string, string> = {};
  confirmDemoTarget: DemoRequestRow | null = null;
  confirmDemoNextStatus = '';
  confirmDemoBusy = false;
  confirmDemoErr = '';
  selectedRejectedDemoIds = new Set<string>();
  showDeleteRejectedModal = false;
  deletingRejectedDemos = false;
  deleteRejectedErr = '';

  // Create Company / College modal form
  showCreateTenantModal = false;
  tenantId = '';
  orgName = '';
  orgType: 'company' | 'college' | 'institute' | 'other' = 'company';
  adminUsername = '';
  adminName = '';
  adminEmail = '';
  adminPassword = '';
  showCreateAdminPassword = false;
  maxConcurrentBots = 5;
  createPhotoFile: File | null = null;
  createPhotoPreview = '';
  creating = false;
  createErr = '';
  tenantActionMsg = '';
  tenantActionErr = '';
  brokenTenantPhotos: Record<string, boolean> = {};

  // Edit Company / College modal form
  showEditTenantModal = false;
  editTenantId = '';
  editOrgName = '';
  editOrgType: 'company' | 'college' | 'institute' | 'other' = 'company';
  editMaxConcurrentBots = 5;
  editIsActive = true;
  editAdminUsername = '';
  editAdminName = '';
  editAdminEmail = '';
  editAdminPassword = '';
  showEditAdminPassword = false;
  editPhotoFile: File | null = null;
  editPhotoPreview = '';
  editExistingPhotoPath = '';
  editRemovePhoto = false;
  savingTenant = false;
  editTenantErr = '';

  get activeTenantsCount(): number {
    return this.tenants.filter((t) => t.is_active !== false).length;
  }

  get inactiveTenantsCount(): number {
    return this.tenants.length - this.activeTenantsCount;
  }

  get displayedAllottedBots(): number {
    if (this.botSummaryLoaded) {
      return this.botSummary.total_allotted_bots;
    }
    return this.tenants
      .filter((t) => t.is_active !== false)
      .reduce((sum, t) => sum + Number(t.max_concurrent_bots || 0), 0);
  }

  private normalizeDemoStatus(status?: string): string {
    const cleaned = String(status || 'pending').trim().toLowerCase();
    return cleaned === 'converted' || cleaned === 'accepted' ? 'contacted' : cleaned || 'pending';
  }

  get pendingDemosCount(): number {
    return this.demoRequests.filter((r) => this.normalizeDemoStatus(r.status) === 'pending').length;
  }

  get newDemoRequestsCount(): number {
    return this.demoRequests.filter((r) => this.normalizeDemoStatus(r.status) === 'pending').length;
  }

  get contactedDemoRequestsCount(): number {
    return this.demoRequests.filter((r) => this.normalizeDemoStatus(r.status) === 'contacted').length;
  }

  get rejectedDemoRequestsCount(): number {
    return this.demoRequests.filter((r) => this.normalizeDemoStatus(r.status) === 'rejected').length;
  }

  get filteredDemoRequests(): DemoRequestRow[] {
    switch (this.demoFilterTab) {
      case 'new_request':
        return this.demoRequests.filter((r) => this.normalizeDemoStatus(r.status) === 'pending');
      case 'contacted':
        return this.demoRequests.filter((r) => this.normalizeDemoStatus(r.status) === 'contacted');
      case 'rejected':
        return this.demoRequests.filter((r) => this.normalizeDemoStatus(r.status) === 'rejected');
      case 'all':
      default:
        return this.demoRequests;
    }
  }

  getDemoStatusLabel(status: string): string {
    switch (this.normalizeDemoStatus(status)) {
      case 'pending':
        return 'New Request';
      case 'contacted':
        return 'Accepted';
      case 'rejected':
        return 'Rejected';
      default:
        return status || 'New Request';
    }
  }

  async ngOnInit(): Promise<void> {
    this.refreshSub = this.refreshService.refresh$.subscribe(() => {
      void this.refreshAll();
    });
    await this.refreshAll();
  }

  ngOnDestroy(): void {
    this.refreshSub?.unsubscribe();
    if (this.demoActionTimer) {
      clearTimeout(this.demoActionTimer);
    }
  }

  private clearDemoActionMsg(): void {
    if (this.demoActionTimer) {
      clearTimeout(this.demoActionTimer);
      this.demoActionTimer = undefined;
    }
    this.demoActionMsg = '';
    this.demoActionIsError = false;
    this.demoActionOnlyInNewRequest = false;
  }

  private setDemoActionMsg(
    msg: string,
    opts: { onlyInNewRequest?: boolean; durationMs?: number; isError?: boolean } = {}
  ): void {
    if (this.demoActionTimer) {
      clearTimeout(this.demoActionTimer);
      this.demoActionTimer = undefined;
    }
    this.demoActionMsg = msg;
    this.demoActionIsError = Boolean(opts.isError);
    this.demoActionOnlyInNewRequest = Boolean(opts.onlyInNewRequest);
    if (opts.durationMs && opts.durationMs > 0) {
      this.demoActionTimer = setTimeout(() => {
        this.demoActionMsg = '';
        this.demoActionIsError = false;
        this.demoActionOnlyInNewRequest = false;
        this.demoActionTimer = undefined;
      }, opts.durationMs);
    }
  }

  async refreshAll(): Promise<void> {
    this.loading = true;
    this.refreshService.setRefreshing(true);
    try {
      const [demosRes, tenantsRes, cfgRes, botRes, saSettingsRes, statsRes] = await Promise.all([
        lastValueFrom(this.http.get<{ requests: DemoRequestRow[] }>(`${environment.apiUrl}/api/super-admin/demo-requests`)),
        lastValueFrom(this.http.get<{ tenants: TenantRow[] }>(`${environment.apiUrl}/api/super-admin/tenants`)),
        lastValueFrom(this.http.get<any>(`${environment.apiUrl}/config/public`)).catch(() => null),
        lastValueFrom(this.http.get<BotSummary & { success: boolean }>(`${environment.apiUrl}/api/super-admin/bots/summary`)).catch(() => null),
        lastValueFrom(this.http.get<any>(`${environment.apiUrl}/api/super-admin/settings`)).catch(() => null),
        lastValueFrom(this.http.get<{ active_users?: number }>(`${environment.apiUrl}/api/super-admin/stats`)).catch(() => null),
      ]);
      this.demoRequests = (demosRes.requests || []).map((r) => ({
        ...r,
        status: this.normalizeDemoStatus(r.status),
      }));
      const validRejectedIds = new Set(
        this.demoRequests.filter((r) => this.isDemoRejected(r)).map((r) => r.id)
      );
      for (const id of Array.from(this.selectedRejectedDemoIds)) {
        if (!validRejectedIds.has(id)) {
          this.selectedRejectedDemoIds.delete(id);
        }
      }
      this.tenants = tenantsRes.tenants || [];
      this.publicConfig = cfgRes;
      this.activeUsersCount = statsRes?.active_users ?? 0;
      if (botRes?.success) {
        this.botSummary = {
          active_bots: Number(botRes.active_bots || 0),
          total_allotted_bots: Number(botRes.total_allotted_bots || 0),
          pool_max_concurrent: Number(botRes.pool_max_concurrent || 5),
          active_organizations: Number(botRes.active_organizations || 0),
          worker_online: Boolean(botRes.worker_online),
        };
        this.botSummaryLoaded = true;
      }
      if (saSettingsRes?.settings) {
        this.platformSettings = { ...this.platformSettings, ...saSettingsRes.settings };
        this.clearSecrets = {};
        if (this.platformSettings.app_name) {
          this.brand.updateAppName(this.platformSettings.app_name);
        }
      }
      if (saSettingsRes?.secrets_status) {
        this.secretsStatus = saSettingsRes.secrets_status;
        this.secretsLoaded = true;
      }
    } catch (err) {
      console.error('Failed to load super admin data', err);
    } finally {
      this.loading = false;
      this.refreshService.setRefreshing(false);
    }
  }

  isSecretMissing(
    secretKey: 'gemini_api_key' | 'deepgram_api_key' | 'openrouter_api_key' | 'smtp_password'
  ): boolean {
    if (!this.secretsLoaded) return false;
    const typed = String(this.platformSettings?.[secretKey] || '').trim();
    if (typed) return false;
    const serverHas = Boolean(this.secretsStatus?.[secretKey]);
    const cleared = Boolean(this.clearSecrets?.[secretKey]);
    return !(serverHas && !cleared);
  }

  isFieldMissing(key: 'smtp_user'): boolean {
    if (!this.secretsLoaded) return false;
    return !String(this.platformSettings?.[key] || '').trim();
  }

  get isMeetSessionMissing(): boolean {
    if (!this.secretsLoaded) return false;
    return !this.secretsStatus?.google_meet_bot_session_configured;
  }

  isDemoNewRequest(req: DemoRequestRow | null | undefined): boolean {
    return this.normalizeDemoStatus(req?.status) === 'pending';
  }

  isDemoRejected(req: DemoRequestRow | null | undefined): boolean {
    return this.normalizeDemoStatus(req?.status) === 'rejected';
  }

  demoDropdownValue(req: DemoRequestRow): string {
    return this.demoStatusDraft[req.id] ?? '';
  }

  get visibleRejectedDemoRequests(): DemoRequestRow[] {
    return this.filteredDemoRequests.filter((r) => this.isDemoRejected(r));
  }

  get allVisibleRejectedSelected(): boolean {
    const rej = this.visibleRejectedDemoRequests;
    return rej.length > 0 && rej.every((r) => this.selectedRejectedDemoIds.has(r.id));
  }

  get someVisibleRejectedSelected(): boolean {
    const rej = this.visibleRejectedDemoRequests;
    if (rej.length === 0) return false;
    const count = rej.filter((r) => this.selectedRejectedDemoIds.has(r.id)).length;
    return count > 0 && count < rej.length;
  }

  toggleRejectedDemoSelection(id: string): void {
    if (this.selectedRejectedDemoIds.has(id)) {
      this.selectedRejectedDemoIds.delete(id);
    } else {
      this.selectedRejectedDemoIds.add(id);
    }
  }

  toggleSelectAllRejected(event: Event): void {
    const checked = (event.target as HTMLInputElement).checked;
    for (const r of this.visibleRejectedDemoRequests) {
      if (checked) this.selectedRejectedDemoIds.add(r.id);
      else this.selectedRejectedDemoIds.delete(r.id);
    }
  }

  onDemoDropdownPicked(req: DemoRequestRow, nextStatus: string): void {
    const normalizedNext = this.normalizeDemoStatus(nextStatus);
    if (!this.isDemoNewRequest(req) || normalizedNext === 'pending') {
      delete this.demoStatusDraft[req.id];
      return;
    }
    this.demoStatusDraft[req.id] = normalizedNext;
    this.confirmDemoTarget = req;
    this.confirmDemoNextStatus = normalizedNext;
    this.confirmDemoErr = '';
  }

  cancelDemoStatusChange(): void {
    if (this.confirmDemoBusy) return;
    if (this.confirmDemoTarget) {
      delete this.demoStatusDraft[this.confirmDemoTarget.id];
    }
    this.confirmDemoTarget = null;
    this.confirmDemoNextStatus = '';
    this.confirmDemoErr = '';
  }

  async confirmDemoStatusChange(): Promise<void> {
    if (!this.confirmDemoTarget || !this.confirmDemoNextStatus || this.confirmDemoBusy) return;
    const target = this.confirmDemoTarget;
    const nextStatus = this.confirmDemoNextStatus;
    this.confirmDemoBusy = true;
    this.confirmDemoErr = '';
    this.clearDemoActionMsg();
    try {
      const res = await lastValueFrom(
        this.http.patch<{ success: boolean; status?: string }>(
          `${environment.apiUrl}/api/super-admin/demo-requests/${target.id}`,
          { status: nextStatus }
        )
      );
      target.status = this.normalizeDemoStatus(res?.status || nextStatus);
      delete this.demoStatusDraft[target.id];
      this.confirmDemoTarget = null;
      this.confirmDemoNextStatus = '';
      this.setDemoActionMsg(
        `Marked "${target.name}" as ${this.getDemoStatusLabel(target.status)}.`,
        { onlyInNewRequest: true, durationMs: 2000, isError: target.status === 'rejected' }
      );
    } catch (err: any) {
      this.confirmDemoErr = err?.error?.detail || 'Failed to update demo request status.';
    } finally {
      this.confirmDemoBusy = false;
    }
  }

  askDeleteSelectedRejectedDemos(): void {
    if (this.selectedRejectedDemoIds.size === 0) return;
    this.deleteRejectedErr = '';
    this.showDeleteRejectedModal = true;
  }

  cancelDeleteRejectedDemos(): void {
    if (this.deletingRejectedDemos) return;
    this.showDeleteRejectedModal = false;
    this.deleteRejectedErr = '';
  }

  async confirmDeleteRejectedDemos(): Promise<void> {
    const ids = Array.from(this.selectedRejectedDemoIds);
    if (ids.length === 0 || this.deletingRejectedDemos) return;
    this.deletingRejectedDemos = true;
    this.deleteRejectedErr = '';
    this.clearDemoActionMsg();
    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; deleted_count: number }>(
          `${environment.apiUrl}/api/super-admin/demo-requests/bulk-delete`,
          { request_ids: ids }
        )
      );
      const deletedSet = new Set(ids);
      this.demoRequests = this.demoRequests.filter((r) => !(deletedSet.has(r.id) && this.isDemoRejected(r)));
      this.selectedRejectedDemoIds.clear();
      this.showDeleteRejectedModal = false;
      const cnt = Number(res?.deleted_count ?? ids.length);
      this.setDemoActionMsg(
        `Deleted ${cnt} rejected demo request${cnt === 1 ? '' : 's'}.`,
        { durationMs: 4000 }
      );
    } catch (err: any) {
      this.deleteRejectedErr = err?.error?.detail || 'Failed to delete selected rejected demo requests.';
    } finally {
      this.deletingRejectedDemos = false;
    }
  }

  openDemoReplyModal(req: DemoRequestRow): void {
    this.replyTargetReq = req;
    const appTitle = (this.platformSettings.app_name || this.brand.appName || 'AI Interview Platform').trim();
    this.replySubject = `Re: Your Demo Request - ${appTitle}`;
    this.replyMessage = `Hello ${req.name},\n\n`;
    this.replyMarkContacted = this.isDemoNewRequest(req);
    this.replyErr = '';
    this.showDemoReplyModal = true;
  }

  closeDemoReplyModal(): void {
    if (this.replySending) return;
    this.showDemoReplyModal = false;
    this.replyTargetReq = null;
    this.replyErr = '';
  }

  toggleReplyHistory(reqId: string): void {
    this.expandedReplies[reqId] = !this.expandedReplies[reqId];
  }

  async sendDemoReply(): Promise<void> {
    if (!this.replyTargetReq) return;
    this.replyErr = '';
    this.clearDemoActionMsg();
    const subject = this.replySubject.trim();
    const message = this.replyMessage.trim();
    if (subject.length < 2 || message.length < 2) {
      this.replyErr = 'Please enter both a subject and message.';
      return;
    }

    this.replySending = true;
    try {
      const target = this.replyTargetReq;
      const res = await lastValueFrom(
        this.http.post<{
          success: boolean;
          status: string;
          replies: DemoReplyRow[];
          last_replied_at: string;
        }>(`${environment.apiUrl}/api/super-admin/demo-requests/${target.id}/reply`, {
          subject,
          message,
          mark_contacted: this.replyMarkContacted,
        })
      );
      target.status = this.normalizeDemoStatus(res.status);
      target.replies = res.replies || [];
      target.last_replied_at = res.last_replied_at;
      this.expandedReplies[target.id] = true;
      this.showDemoReplyModal = false;
      this.replyTargetReq = null;
      this.setDemoActionMsg(`Reply sent to ${target.email}.`, { durationMs: 4000 });
    } catch (err: any) {
      this.replyErr = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Failed to send reply email.';
    } finally {
      this.replySending = false;
    }
  }

  openCreateTenantModal(): void {
    this.tenantId = '';
    this.orgName = '';
    this.orgType = 'company';
    this.adminUsername = '';
    this.adminName = '';
    this.adminEmail = '';
    this.adminPassword = '';
    this.showCreateAdminPassword = false;
    this.maxConcurrentBots = 5;
    this.createPhotoFile = null;
    this.createPhotoPreview = '';
    this.createErr = '';
    this.showCreateTenantModal = true;
  }

  closeCreateTenantModal(): void {
    if (this.creating) return;
    this.showCreateTenantModal = false;
    this.createPhotoFile = null;
    this.createPhotoPreview = '';
    this.createErr = '';
  }

  tenantInitial(primary?: string, fallback?: string): string {
    const ch = (primary || fallback || 'A').trim().charAt(0);
    return (ch || 'A').toUpperCase();
  }

  tenantPhotoUrl(t: TenantRow): string {
    if (!t?.admin_photo_path || this.brokenTenantPhotos[t.tenant_id]) return '';
    return this.auth.mediaUrl(t.admin_photo_path);
  }

  onTenantPhotoError(tenantId: string): void {
    this.brokenTenantPhotos[tenantId] = true;
  }

  get editDisplayedPhotoUrl(): string {
    if (this.editPhotoPreview) return this.editPhotoPreview;
    if (!this.editRemovePhoto && this.editExistingPhotoPath && !this.brokenTenantPhotos[this.editTenantId]) {
      return this.auth.mediaUrl(this.editExistingPhotoPath);
    }
    return '';
  }

  onHeadPhotoSelected(event: Event, mode: 'create' | 'edit'): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;

    const extOk = /\.(png|jpe?g|webp)$/i.test(file.name) || ['image/png', 'image/jpeg', 'image/webp'].includes(file.type);
    if (!extOk) {
      const msg = 'Please select a PNG, JPG, or WEBP profile photo.';
      if (mode === 'create') this.createErr = msg;
      else this.editTenantErr = msg;
      return;
    }
    if (file.size > 2 * 1024 * 1024) {
      const msg = 'Profile photo must be under 2 MB.';
      if (mode === 'create') this.createErr = msg;
      else this.editTenantErr = msg;
      return;
    }

    if (mode === 'create') this.createErr = '';
    else this.editTenantErr = '';

    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = typeof reader.result === 'string' ? reader.result : '';
      if (mode === 'create') {
        this.createPhotoFile = file;
        this.createPhotoPreview = dataUrl;
      } else {
        this.editPhotoFile = file;
        this.editPhotoPreview = dataUrl;
        this.editRemovePhoto = false;
      }
    };
    reader.readAsDataURL(file);
  }

  clearHeadPhoto(mode: 'create' | 'edit'): void {
    if (mode === 'create') {
      this.createPhotoFile = null;
      this.createPhotoPreview = '';
    } else {
      this.editPhotoFile = null;
      this.editPhotoPreview = '';
      this.editRemovePhoto = true;
    }
  }

  private async uploadTenantAdminPhoto(tenantId: string, file: File): Promise<void> {
    const fd = new FormData();
    fd.append('file', file);
    await lastValueFrom(
      this.http.post(`${environment.apiUrl}/api/super-admin/tenants/${encodeURIComponent(tenantId)}/admin-photo`, fd)
    );
  }

  private isValidEmailFormat(email: string): boolean {
    const cleaned = String(email || '').trim();
    return /^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$/.test(cleaned);
  }

  get isCreateTenantIdMissing(): boolean {
    return this.tenantId.trim().length < 2;
  }

  get isCreateOrgNameMissing(): boolean {
    return this.orgName.trim().length < 2;
  }

  get isCreateAdminUsernameMissing(): boolean {
    return this.adminUsername.trim().length < 2;
  }

  get isCreateAdminNameMissing(): boolean {
    return this.adminName.trim().length < 2;
  }

  get isCreateAdminEmailMissing(): boolean {
    return !this.isValidEmailFormat(this.adminEmail);
  }

  get isCreateAdminEmailFormatInvalid(): boolean {
    const trimmed = this.adminEmail.trim();
    return trimmed.length > 0 && !this.isValidEmailFormat(trimmed);
  }

  get isCreateAdminPasswordMissing(): boolean {
    return this.adminPassword.length < 6;
  }

  get isCreateBotsInvalid(): boolean {
    const botsNum = Number(this.maxConcurrentBots);
    return !Number.isFinite(botsNum) || botsNum < 1 || botsNum > 50;
  }

  get hasMissingCreateMandatoryFields(): boolean {
    return (
      this.isCreateTenantIdMissing ||
      this.isCreateOrgNameMissing ||
      this.isCreateAdminUsernameMissing ||
      this.isCreateAdminNameMissing ||
      this.isCreateAdminEmailMissing ||
      this.isCreateAdminPasswordMissing ||
      this.isCreateBotsInvalid
    );
  }

  get createFormValidationMsg(): string {
    const otherMissing =
      this.isCreateTenantIdMissing ||
      this.isCreateOrgNameMissing ||
      this.isCreateAdminUsernameMissing ||
      this.isCreateAdminNameMissing ||
      this.adminEmail.trim().length === 0 ||
      this.isCreateAdminPasswordMissing ||
      this.isCreateBotsInvalid;
    const badEmail = this.isCreateAdminEmailFormatInvalid;
    if (otherMissing && badEmail) {
      return 'Please fill in all mandatory fields marked with * (password minimum 6 characters) and enter a valid admin email address.';
    }
    if (badEmail) {
      return 'Please enter a valid admin email address (e.g. hr@acme.com).';
    }
    if (otherMissing) {
      return 'Please fill in all mandatory fields marked with * (password minimum 6 characters) before creating.';
    }
    return '';
  }

  async createTenant(): Promise<void> {
    this.tenantActionMsg = '';
    this.tenantActionErr = '';
    this.createErr = '';
    if (this.hasMissingCreateMandatoryFields) {
      this.createErr = this.createFormValidationMsg;
      return;
    }

    this.creating = true;
    try {
      const tid = this.tenantId.trim().toLowerCase();
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; tenant: TenantRow }>(`${environment.apiUrl}/api/super-admin/tenants`, {
          tenant_id: tid,
          org_name: this.orgName.trim(),
          org_type: this.orgType,
          admin_username: this.adminUsername.trim(),
          admin_name: (this.adminName || this.orgName).trim(),
          admin_email: this.adminEmail.trim(),
          admin_password: this.adminPassword,
          max_concurrent_bots: this.maxConcurrentBots,
        })
      );

      let photoWarn = '';
      if (this.createPhotoFile) {
        try {
          await this.uploadTenantAdminPhoto(res.tenant.tenant_id || tid, this.createPhotoFile);
          delete this.brokenTenantPhotos[res.tenant.tenant_id || tid];
        } catch (photoErr: any) {
          photoWarn = photoErr?.error?.detail || 'Profile photo upload failed (you can retry via Edit).';
        }
      }

      this.showCreateTenantModal = false;
      this.createPhotoFile = null;
      this.createPhotoPreview = '';
      this.tenantActionMsg = `Created "${res.tenant.org_name}" (Org ID: ${res.tenant.tenant_id}, Admin: ${res.tenant.admin_username})`;
      if (photoWarn) {
        this.tenantActionErr = `Organization created, but ${photoWarn}`;
      }
      await this.refreshAll();
    } catch (err: any) {
      this.createErr = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Failed to create organization.';
    } finally {
      this.creating = false;
    }
  }

  openEditTenantModal(t: TenantRow): void {
    this.editTenantId = t.tenant_id;
    this.editOrgName = t.org_name || '';
    const allowedTypes = ['company', 'college', 'institute', 'other'];
    this.editOrgType = (allowedTypes.includes(t.org_type) ? t.org_type : 'company') as
      | 'company'
      | 'college'
      | 'institute'
      | 'other';
    this.editMaxConcurrentBots = Number(t.max_concurrent_bots || 5);
    this.editIsActive = t.is_active !== false;
    this.editAdminUsername = t.admin_username || '';
    this.editAdminName = t.admin_name || t.org_name || '';
    this.editAdminEmail = t.admin_email || '';
    this.editAdminPassword = '';
    this.showEditAdminPassword = false;
    this.editPhotoFile = null;
    this.editPhotoPreview = '';
    this.editExistingPhotoPath = t.admin_photo_path || '';
    this.editRemovePhoto = false;
    this.editTenantErr = '';
    this.showEditTenantModal = true;
  }

  closeEditTenantModal(): void {
    if (this.savingTenant) return;
    this.showEditTenantModal = false;
    this.editPhotoFile = null;
    this.editPhotoPreview = '';
    this.editTenantErr = '';
  }

  get isEditOrgNameMissing(): boolean {
    return this.editOrgName.trim().length < 2;
  }

  get isEditAdminUsernameMissing(): boolean {
    return this.editAdminUsername.trim().length < 2;
  }

  get isEditAdminNameMissing(): boolean {
    return this.editAdminName.trim().length < 2;
  }

  get isEditAdminEmailMissing(): boolean {
    return !this.isValidEmailFormat(this.editAdminEmail);
  }

  get isEditAdminEmailFormatInvalid(): boolean {
    const trimmed = this.editAdminEmail.trim();
    return trimmed.length > 0 && !this.isValidEmailFormat(trimmed);
  }

  get isEditBotsInvalid(): boolean {
    const botsNum = Number(this.editMaxConcurrentBots);
    return !Number.isFinite(botsNum) || botsNum < 1 || botsNum > 50;
  }

  get hasMissingEditMandatoryFields(): boolean {
    return (
      this.isEditOrgNameMissing ||
      this.isEditAdminUsernameMissing ||
      this.isEditAdminNameMissing ||
      this.isEditAdminEmailMissing ||
      this.isEditBotsInvalid
    );
  }

  get editFormValidationMsg(): string {
    const otherMissing =
      this.isEditOrgNameMissing ||
      this.isEditAdminUsernameMissing ||
      this.isEditAdminNameMissing ||
      this.editAdminEmail.trim().length === 0 ||
      this.isEditBotsInvalid;
    const badEmail = this.isEditAdminEmailFormatInvalid;
    if (otherMissing && badEmail) {
      return 'Please fill in all mandatory fields marked with * and enter a valid admin email address.';
    }
    if (badEmail) {
      return 'Please enter a valid admin email address (e.g. hr@acme.com).';
    }
    if (otherMissing) {
      return 'Please fill in all mandatory fields marked with * before saving.';
    }
    return '';
  }

  async saveTenantEdits(): Promise<void> {
    this.editTenantErr = '';
    this.tenantActionMsg = '';
    this.tenantActionErr = '';
    if (this.hasMissingEditMandatoryFields) {
      this.editTenantErr = this.editFormValidationMsg;
      return;
    }
    const botsNum = Number(this.editMaxConcurrentBots);
    if (this.editAdminPassword && this.editAdminPassword.length < 6) {
      this.editTenantErr = 'New admin password must be at least 6 characters (or leave blank to keep current).';
      return;
    }

    this.savingTenant = true;
    try {
      const payload: Record<string, any> = {
        org_name: this.editOrgName.trim(),
        org_type: this.editOrgType,
        max_concurrent_bots: Math.round(botsNum),
        is_active: this.editIsActive,
        admin_username: this.editAdminUsername.trim(),
        admin_name: this.editAdminName.trim(),
        admin_email: this.editAdminEmail.trim(),
      };
      if (this.editAdminPassword) {
        payload['admin_password'] = this.editAdminPassword;
      }

      const res = await lastValueFrom(
        this.http.patch<{ success: boolean; tenant: TenantRow }>(
          `${environment.apiUrl}/api/super-admin/tenants/${encodeURIComponent(this.editTenantId)}`,
          payload
        )
      );

      let photoWarn = '';
      if (this.editPhotoFile) {
        try {
          await this.uploadTenantAdminPhoto(this.editTenantId, this.editPhotoFile);
          delete this.brokenTenantPhotos[this.editTenantId];
        } catch (photoErr: any) {
          photoWarn = photoErr?.error?.detail || 'Profile photo update failed.';
        }
      } else if (this.editRemovePhoto && this.editExistingPhotoPath) {
        try {
          await lastValueFrom(
            this.http.delete(`${environment.apiUrl}/api/super-admin/tenants/${encodeURIComponent(this.editTenantId)}/admin-photo`)
          );
          delete this.brokenTenantPhotos[this.editTenantId];
        } catch (photoErr: any) {
          photoWarn = photoErr?.error?.detail || 'Could not remove existing profile photo.';
        }
      }

      this.showEditTenantModal = false;
      this.editPhotoFile = null;
      this.editPhotoPreview = '';
      this.tenantActionMsg = `Updated "${res.tenant.org_name}" (${res.tenant.is_active !== false ? 'Active' : 'Inactive'}).`;
      if (photoWarn) {
        this.tenantActionErr = photoWarn;
      }
      await this.refreshAll();
    } catch (err: any) {
      this.editTenantErr = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Failed to update organization.';
    } finally {
      this.savingTenant = false;
    }
  }

  toggleKey(field: string): void {
    this.showKeys[field] = !this.showKeys[field];
  }

  toggleClearSecret(field: string): void {
    const next = !this.clearSecrets[field];
    this.clearSecrets[field] = next;
    if (next && field in this.platformSettings) {
      this.platformSettings[field] = '';
    }
  }

  async testZoomConnection(): Promise<void> {
    this.zoomTesting = true;
    this.zoomTestResult = null;
    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; message: string }>(`${environment.apiUrl}/api/super-admin/zoom/test`, {
          zoom_account_id: this.platformSettings.zoom_account_id,
          zoom_client_id: this.platformSettings.zoom_client_id,
          zoom_client_secret: this.platformSettings.zoom_client_secret,
        })
      );
      this.zoomTestResult = { success: true, message: res.message || 'Connected!' };
    } catch (err: any) {
      this.zoomTestResult = { success: false, message: err?.error?.detail || 'Zoom connection failed.' };
    } finally {
      this.zoomTesting = false;
    }
  }

  async testGoogleMeetConnection(): Promise<void> {
    this.googleMeetTesting = true;
    this.googleMeetTestResult = null;
    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; message: string }>(`${environment.apiUrl}/api/super-admin/google-meet/test`, {
          google_meet_client_id: this.platformSettings.google_meet_client_id,
          google_meet_client_secret: this.platformSettings.google_meet_client_secret,
          google_meet_refresh_token: this.platformSettings.google_meet_refresh_token,
        })
      );
      this.googleMeetTestResult = { success: true, message: res.message || 'Connected!' };
    } catch (err: any) {
      this.googleMeetTestResult = { success: false, message: err?.error?.detail || 'Google Meet connection failed.' };
    } finally {
      this.googleMeetTesting = false;
    }
  }

  async onGoogleMeetSessionSelected(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;

    this.uploadingMeetSession = true;
    this.meetSessionMsg = null;
    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await lastValueFrom(
        this.http.post<any>(`${environment.apiUrl}/api/super-admin/google-meet/bot-sessions`, fd)
      );
      if (Array.isArray(res?.sessions)) {
        this.platformSettings.google_meet_bot_sessions = res.sessions;
      }
      if (res?.secrets_status) {
        this.secretsStatus = res.secrets_status;
      }
      const label = res?.session?.label || file.name;
      this.meetSessionMsg = { success: true, message: `Uploaded "${label}" cleanly. Click Test Bot Session to verify.` };
    } catch (err: any) {
      this.meetSessionMsg = {
        success: false,
        message: err?.error?.detail || 'Failed to upload Google Meet session JSON.',
      };
    } finally {
      this.uploadingMeetSession = false;
      input.value = '';
    }
  }

  async removeGoogleMeetSession(sessionId: string): Promise<void> {
    this.meetSessionMsg = null;
    try {
      const res = await lastValueFrom(
        this.http.delete<any>(`${environment.apiUrl}/api/super-admin/google-meet/bot-sessions/${encodeURIComponent(sessionId)}`)
      );
      if (Array.isArray(res?.sessions)) {
        this.platformSettings.google_meet_bot_sessions = res.sessions;
      }
      if (res?.secrets_status) {
        this.secretsStatus = res.secrets_status;
      }
      this.meetSessionMsg = { success: true, message: sessionId === 'all' ? 'Cleared all Google Meet bot sessions.' : 'Session removed.' };
    } catch (err: any) {
      this.meetSessionMsg = { success: false, message: err?.error?.detail || 'Failed to remove session.' };
    }
  }

  async testGoogleMeetBotSession(sessionId?: string): Promise<void> {
    const key = sessionId || '__default__';
    this.testingMeetSessionId = key;
    this.meetSessionMsg = null;
    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; signed_in: boolean; message: string }>(
          `${environment.apiUrl}/api/super-admin/google-meet/bot-sessions/test`,
          { session_id: sessionId || '' }
        )
      );
      this.meetSessionMsg = { success: true, message: res.message || 'Google Meet bot session is signed in!' };
    } catch (err: any) {
      this.meetSessionMsg = {
        success: false,
        message: err?.error?.detail || 'Google Meet bot session check failed.',
      };
    } finally {
      this.testingMeetSessionId = null;
    }
  }

  async testTeamsConnection(): Promise<void> {
    this.teamsTesting = true;
    this.teamsTestResult = null;
    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; message: string }>(`${environment.apiUrl}/api/super-admin/teams/test`, {
          teams_tenant_id: this.platformSettings.teams_tenant_id,
          teams_client_id: this.platformSettings.teams_client_id,
          teams_client_secret: this.platformSettings.teams_client_secret,
          teams_organizer_user_id: this.platformSettings.teams_organizer_user_id,
        })
      );
      this.teamsTestResult = { success: true, message: res.message || 'Connected!' };
    } catch (err: any) {
      this.teamsTestResult = { success: false, message: err?.error?.detail || 'Teams connection failed.' };
    } finally {
      this.teamsTesting = false;
    }
  }

  async testSmtpConnection(): Promise<void> {
    this.smtpTesting = true;
    this.smtpTestResult = null;
    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; message: string }>(`${environment.apiUrl}/api/super-admin/smtp/test`, {
          smtp_host: this.platformSettings.smtp_host || 'smtp.gmail.com',
          smtp_port: Number(this.platformSettings.smtp_port || 587),
          smtp_user: this.platformSettings.smtp_user,
          smtp_password: this.platformSettings.smtp_password,
          from_email: this.platformSettings.from_email,
          test_to_email: this.platformSettings.demo_notify_email || this.platformSettings.smtp_user,
        })
      );
      this.smtpTestResult = { success: true, message: res.message || 'SMTP verified!' };
    } catch (err: any) {
      this.smtpTestResult = { success: false, message: err?.error?.detail || 'SMTP test failed.' };
    } finally {
      this.smtpTesting = false;
    }
  }

  async checkNgrokTunnel(): Promise<void> {
    this.ngrokChecking = true;
    this.ngrokStatusMsg = '';
    try {
      const res = await lastValueFrom(
        this.http.get<{ tunnel_online: boolean; active_url: string; configured_public_url: string }>(
          `${environment.apiUrl}/api/super-admin/ngrok/status`
        )
      );
      this.ngrokOnline = Boolean(res.tunnel_online);
      this.ngrokStatusMsg = res.tunnel_online
        ? `Tunnel ONLINE: ${res.active_url}`
        : `Tunnel Offline locally - Emails use configured URL: ${res.configured_public_url}`;
    } catch {
      this.ngrokOnline = false;
      this.ngrokStatusMsg = 'Could not query local Ngrok agent (port 4040).';
    } finally {
      this.ngrokChecking = false;
    }
  }

  openLogoPreview(): void {
    const base = (this.platformSettings.app_logo_path || 'assets/brand/Interviewer.png').split('?')[0];
    this.logoPreviewUrl = `${base}?t=${Date.now()}`;
    this.showLogoPreview = true;
  }

  openAddApiModal(): void {
    this.newProviderDisplay = '';
    this.newProviderApiKey = '';
    this.newProviderModel = '';
    this.newProviderFallback = '';
    this.newProviderErr = '';
    this.showAddApiModal = true;
  }

  async addCustomProvider(): Promise<void> {
    this.newProviderErr = '';
    if (this.newProviderDisplay.trim().length < 2 || this.newProviderApiKey.trim().length < 4 || this.newProviderModel.trim().length < 2) {
      this.newProviderErr = 'Please enter Display Name, API Key, and Model Name.';
      return;
    }
    const item = {
      id: `custom_${Date.now()}`,
      display_name: this.newProviderDisplay.trim(),
      api_key: this.newProviderApiKey.trim(),
      model_name: this.newProviderModel.trim(),
      fallback_model: this.newProviderFallback.trim(),
      base_url: '',
    };
    this.platformSettings.custom_providers = [...(this.platformSettings.custom_providers || []), item];
    this.showAddApiModal = false;
    await this.saveSettings();
  }

  async removeCustomProvider(id: string): Promise<void> {
    this.platformSettings.custom_providers = (this.platformSettings.custom_providers || []).filter((p: any) => p.id !== id);
    await this.saveSettings();
  }

  async onLogoSelected(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    if (!file) return;

    this.uploadingLogo = true;
    this.settingsMsg = '';
    this.settingsErr = '';
    try {
      const fd = new FormData();
      fd.append('file', file);
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; filename: string; logo_path: string }>(
          `${environment.apiUrl}/api/super-admin/logo`,
          fd
        )
      );
      this.platformSettings.app_logo_path = res.logo_path;
      this.brand.updateLogo(res.logo_path);
      this.settingsMsg = `Logo updated to "${res.filename}" (old logo deleted).`;
    } catch (err: any) {
      this.settingsErr = err?.error?.detail || 'Failed to upload logo.';
    } finally {
      this.uploadingLogo = false;
      input.value = '';
    }
  }

  async saveSettings(): Promise<void> {
    this.savingSettings = true;
    this.settingsMsg = '';
    this.settingsErr = '';
    try {
      const clearList = Object.keys(this.clearSecrets).filter((k) => this.clearSecrets[k]);
      const { google_meet_bot_sessions: _gmSessions, ...restSettings } = this.platformSettings;
      const payload = {
        ...restSettings,
        gemini_model: String(this.platformSettings.gemini_model ?? '').trim(),
        gemini_model_fallback: String(this.platformSettings.gemini_model_fallback ?? '').trim(),
        bot_headless: this.platformSettings.bot_headless === true || this.platformSettings.bot_headless === 'true',
        zoom_bot_join_as_host:
          this.platformSettings.zoom_bot_join_as_host === true ||
          this.platformSettings.zoom_bot_join_as_host === 'true',
        single_session_per_user:
          this.platformSettings.single_session_per_user === true ||
          this.platformSettings.single_session_per_user === 'true',
        clear_secrets: clearList,
      };
      const res = await lastValueFrom(
        this.http.put<any>(`${environment.apiUrl}/api/super-admin/settings`, payload)
      );
      if (res?.settings) {
        this.platformSettings = { ...this.platformSettings, ...res.settings };
      }
      if (res?.secrets_status) {
        this.secretsStatus = res.secrets_status;
      }
      this.brand.updateAppName(this.platformSettings.app_name);
      this.clearSecrets = {};
      this.settingsMsg = res?.message || 'Platform settings saved successfully.';
    } catch (err: any) {
      this.settingsErr = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Failed to save settings.';
    } finally {
      this.savingSettings = false;
    }
  }
}
