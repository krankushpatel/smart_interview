import { Injectable, signal } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { lastValueFrom } from 'rxjs';
import { environment } from '../../environments/environment';

@Injectable({ providedIn: 'root' })
export class BrandService {
  private readonly _appName = signal(environment.appName);
  private readonly _logoPath = signal(environment.logoPath);
  private readonly _faviconPath = signal(environment.faviconPath);

  get appName(): string {
    return this._appName();
  }

  get logoPath(): string {
    return this._logoPath();
  }

  get faviconPath(): string {
    return this._faviconPath();
  }

  updateAppName(newName?: string | null): void {
    const cleaned = String(newName || '').trim();
    if (!cleaned) return;
    this._appName.set(cleaned);
    this.applyDocumentBranding();
  }

  updateLogo(newPath: string, bustCache = true): void {
    const cleaned = String(newPath || '').trim();
    if (!cleaned) return;
    const base = cleaned.split('?')[0];
    const next = bustCache ? `${base}?v=${Date.now()}` : base;
    this._logoPath.set(next);
    this._faviconPath.set(next);
    this.applyDocumentBranding();
  }

  async syncFromServer(http: HttpClient): Promise<void> {
    try {
      const cfg = await lastValueFrom(
        http.get<{ app_name?: string; logo_path?: string }>(`${environment.apiUrl}/config/public`)
      );
      if (cfg?.app_name && cfg.app_name.trim() && cfg.app_name.trim() !== this._appName()) {
        this.updateAppName(cfg.app_name);
      }
      if (cfg?.logo_path) {
        const currentBase = this._logoPath().split('?')[0];
        if (cfg.logo_path.split('?')[0] !== currentBase) {
          this.updateLogo(cfg.logo_path, true);
        }
      }
    } catch {
      // Keep build-time environment fallback if server config is temporarily unavailable
    }
  }

  applyDocumentBranding(): void {
    if (typeof document === 'undefined') return;
    document.title = this._appName();
    const favicon = document.getElementById('app-favicon') as HTMLLinkElement | null;
    if (favicon) {
      favicon.href = this._faviconPath();
    }
  }
}
