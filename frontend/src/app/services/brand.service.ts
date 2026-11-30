import { Injectable, signal } from '@angular/core';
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

  updateLogo(newPath: string): void {
    const busted = `${newPath}?v=${Date.now()}`;
    this._logoPath.set(busted);
    this._faviconPath.set(busted);
    this.applyDocumentBranding();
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
