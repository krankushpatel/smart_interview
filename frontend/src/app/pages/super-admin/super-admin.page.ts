import { Component, OnDestroy, OnInit, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpClient } from '@angular/common/http';
import { Subscription, lastValueFrom } from 'rxjs';
import { environment } from '../../../environments/environment';
import { AuthService } from '../../services/auth.service';
import { BrandService } from '../../services/brand.service';
import { RefreshService } from '../../services/refresh.service';

interface DemoRequestRow {
  id: string;
  name: string;
  email: string;
  description: string;
  status: string;
  created_at: string;
}

interface TenantRow {
  tenant_id: string;
  org_name: string;
  org_type: string;
  admin_username: string;
  admin_email: string;
  max_concurrent_bots: number;
  created_at?: string;
}

@Component({
  selector: 'app-super-admin',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './super-admin.page.html',
  styleUrls: ['./super-admin.page.scss'],
})
export class SuperAdminPage implements OnInit, OnDestroy {
  readonly auth = inject(AuthService);
  readonly brand = inject(BrandService);
  private refreshService = inject(RefreshService);
  private http = inject(HttpClient);
  private refreshSub?: Subscription;

  activeTab: 'overview' | 'company' | 'settings' = 'overview';
  sidebarOpen = false;
  demoRequests: DemoRequestRow[] = [];
  tenants: TenantRow[] = [];
  publicConfig: any = null;
  healthInfo: any = null;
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
    custom_providers: [] as any[],
  };
  showKeys: Record<string, boolean> = {};
  secretsStatus: any = {};
  savingSettings = false;
  zoomTesting = false;
  zoomTestResult: { success: boolean; message: string } | null = null;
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

  // Create Company / College form
  tenantId = '';
  orgName = '';
  orgType: 'company' | 'college' | 'institute' | 'other' = 'company';
  adminUsername = '';
  adminName = '';
  adminEmail = '';
  adminPassword = '';
  maxConcurrentBots = 5;
  creating = false;
  createMsg = '';
  createErr = '';

  get pendingDemosCount(): number {
    return this.demoRequests.filter((r) => r.status === 'pending').length;
  }

  async ngOnInit(): Promise<void> {
    this.refreshSub = this.refreshService.refresh$.subscribe(() => {
      void this.refreshAll();
    });
    await this.refreshAll();
  }

  ngOnDestroy(): void {
    this.refreshSub?.unsubscribe();
  }

  async refreshAll(): Promise<void> {
    this.loading = true;
    this.refreshService.setRefreshing(true);
    try {
      const [demosRes, tenantsRes, cfgRes, healthRes, saSettingsRes] = await Promise.all([
        lastValueFrom(this.http.get<{ requests: DemoRequestRow[] }>(`${environment.apiUrl}/api/super-admin/demo-requests`)),
        lastValueFrom(this.http.get<{ tenants: TenantRow[] }>(`${environment.apiUrl}/api/super-admin/tenants`)),
        lastValueFrom(this.http.get<any>(`${environment.apiUrl}/config/public`)).catch(() => null),
        lastValueFrom(this.http.get<any>(`${environment.apiUrl}/health`)).catch(() => null),
        lastValueFrom(this.http.get<any>(`${environment.apiUrl}/api/super-admin/settings`)).catch(() => null),
      ]);
      this.demoRequests = demosRes.requests || [];
      this.tenants = tenantsRes.tenants || [];
      this.publicConfig = cfgRes;
      this.healthInfo = healthRes;
      if (saSettingsRes?.settings) {
        this.platformSettings = { ...this.platformSettings, ...saSettingsRes.settings };
      }
      if (saSettingsRes?.secrets_status) {
        this.secretsStatus = saSettingsRes.secrets_status;
      }
    } catch (err) {
      console.error('Failed to load super admin data', err);
    } finally {
      this.loading = false;
      this.refreshService.setRefreshing(false);
    }
  }

  async updateDemoStatus(req: DemoRequestRow, status: string): Promise<void> {
    try {
      await lastValueFrom(
        this.http.patch(`${environment.apiUrl}/api/super-admin/demo-requests/${req.id}`, { status })
      );
      req.status = status;
    } catch (err) {
      console.error('Failed to update demo status', err);
    }
  }

  async createTenant(): Promise<void> {
    this.createMsg = '';
    this.createErr = '';
    if (!this.tenantId.trim() || !this.orgName.trim() || !this.adminUsername.trim() || !this.adminEmail.trim() || this.adminPassword.length < 6) {
      this.createErr = 'Fill all fields (password minimum 6 characters).';
      return;
    }

    this.creating = true;
    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; tenant: TenantRow }>(`${environment.apiUrl}/api/super-admin/tenants`, {
          tenant_id: this.tenantId.trim().toLowerCase(),
          org_name: this.orgName.trim(),
          org_type: this.orgType,
          admin_username: this.adminUsername.trim(),
          admin_name: (this.adminName || this.orgName).trim(),
          admin_email: this.adminEmail.trim(),
          admin_password: this.adminPassword,
          max_concurrent_bots: this.maxConcurrentBots,
        })
      );
      this.createMsg = `Created "${res.tenant.org_name}" (Organization ID: ${res.tenant.tenant_id}, Admin: ${res.tenant.admin_username})`;
      this.tenantId = '';
      this.orgName = '';
      this.adminUsername = '';
      this.adminName = '';
      this.adminEmail = '';
      this.adminPassword = '';
      await this.refreshAll();
    } catch (err: any) {
      this.createErr = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Failed to create organization.';
    } finally {
      this.creating = false;
    }
  }

  toggleKey(field: string): void {
    this.showKeys[field] = !this.showKeys[field];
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
        : `Tunnel Offline locally — Emails use configured URL: ${res.configured_public_url}`;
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
      const payload = {
        ...this.platformSettings,
        gemini_model: String(this.platformSettings.gemini_model ?? '').trim(),
        gemini_model_fallback: String(this.platformSettings.gemini_model_fallback ?? '').trim(),
        bot_headless: this.platformSettings.bot_headless === true || this.platformSettings.bot_headless === 'true',
        single_session_per_user:
          this.platformSettings.single_session_per_user === true ||
          this.platformSettings.single_session_per_user === 'true',
      };
      const res = await lastValueFrom(
        this.http.put<any>(`${environment.apiUrl}/api/super-admin/settings`, payload)
      );
      if (res?.settings) {
        this.platformSettings = { ...this.platformSettings, ...res.settings };
      }
      this.settingsMsg = res?.message || 'Platform settings saved successfully.';
    } catch (err: any) {
      this.settingsErr = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Failed to save settings.';
    } finally {
      this.savingSettings = false;
    }
  }
}
