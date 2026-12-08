import { Injectable, Injector, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Router } from '@angular/router';
import { lastValueFrom, timeout } from 'rxjs';
import { environment } from '../../environments/environment';

export type UserRole = 'super_admin' | 'admin' | 'student';

export interface LoginResponse {
  success: boolean;
  username: string;
  name: string;
  role: UserRole;
  tenant_id: string;
  session_id: string;
  email?: string;
  admin_photo_path?: string;
  access_token: string;
  media_token?: string;
  token_type: string;
}

interface JwtPayload {
  sub?: string;
  role?: string;
  tenant_id?: string;
  sid?: string;
  exp?: number;
}

@Injectable({ providedIn: 'root' })
export class AuthService {
  private readonly TOKEN_KEY = 'access_token';
  private readonly MEDIA_TOKEN_KEY = 'media_token';
  private readonly USERNAME_KEY = 'username';
  private readonly NAME_KEY = 'name';
  private readonly EMAIL_KEY = 'email';
  private readonly TENANT_KEY = 'tenant_id';
  private readonly ADMIN_PHOTO_KEY = 'admin_photo_path';
  private mediaTokenPromise: Promise<string | null> | null = null;

  private injector = inject(Injector);

  constructor(private http: HttpClient) {}

  async login(username: string, password: string, tenantId = 'default'): Promise<LoginResponse> {
    const res = await lastValueFrom(
      this.http.post<LoginResponse>(`${environment.apiUrl}/auth/login`, {
        username: username.trim(),
        password,
        tenant_id: (tenantId || 'default').trim().toLowerCase(),
      })
    );

    sessionStorage.setItem(this.TOKEN_KEY, res.access_token);
    if (res.media_token) {
      sessionStorage.setItem(this.MEDIA_TOKEN_KEY, res.media_token);
    }
    sessionStorage.setItem(this.USERNAME_KEY, res.username);
    sessionStorage.setItem(this.NAME_KEY, res.name);
    sessionStorage.setItem(this.TENANT_KEY, res.tenant_id);
    if (res.email) sessionStorage.setItem(this.EMAIL_KEY, res.email);
    if (res.admin_photo_path) {
      sessionStorage.setItem(this.ADMIN_PHOTO_KEY, res.admin_photo_path);
    } else {
      sessionStorage.removeItem(this.ADMIN_PHOTO_KEY);
    }
    return res;
  }

  async verifyWithServer(): Promise<boolean> {
    const token = this.getToken();
    if (!token) return false;
    try {
      await lastValueFrom(this.http.get(`${environment.apiUrl}/auth/me`));
      if (!this.getMediaToken()) {
        await this.ensureMediaToken();
      }
      return true;
    } catch {
      this.clearLocalSession();
      return false;
    }
  }

  async logout(redirectToLogin = true): Promise<void> {
    const token = this.getToken();
    if (token) {
      try {
        await lastValueFrom(this.http.post(`${environment.apiUrl}/auth/logout`, {}).pipe(timeout(4000)));
      } catch {
        // Ignore network/timeout errors during logout; clear local session regardless
      }
    }
    this.clearLocalSession();
    if (typeof document !== 'undefined' && document.fullscreenElement) {
      try {
        await document.exitFullscreen?.();
      } catch {}
    }
    if (redirectToLogin) {
      const router = this.injector.get(Router);
      if (!router.url.startsWith('/login')) {
        await router.navigateByUrl('/login', { replaceUrl: true });
      }
    }
  }

  clearLocalSession(): void {
    sessionStorage.clear();
  }

  getToken(): string | null {
    return sessionStorage.getItem(this.TOKEN_KEY);
  }

  getMediaToken(): string | null {
    return sessionStorage.getItem(this.MEDIA_TOKEN_KEY);
  }

  async ensureMediaToken(): Promise<string | null> {
    const cached = this.getMediaToken();
    if (cached) return cached;
    if (!this.getToken()) return null;
    if (!this.mediaTokenPromise) {
      this.mediaTokenPromise = lastValueFrom(
        this.http.get<{ media_token?: string }>(`${environment.apiUrl}/auth/media-token`).pipe(timeout(4000))
      )
        .then((res) => {
          const tok = res?.media_token || null;
          if (tok) sessionStorage.setItem(this.MEDIA_TOKEN_KEY, tok);
          return tok;
        })
        .catch(() => null)
        .finally(() => {
          this.mediaTokenPromise = null;
        });
    }
    return this.mediaTokenPromise;
  }

  mediaUrl(rawPath?: string | null): string {
    const raw = String(rawPath || '').trim();
    if (!raw) return '';
    if (raw.startsWith('data:') || raw.startsWith('blob:')) return raw;
    let url = '';
    if (raw.startsWith('http://') || raw.startsWith('https://')) {
      url = raw;
    } else if (raw.startsWith('/uploads/')) {
      url = `${environment.apiUrl}${raw}`;
    } else if (raw.startsWith('/')) {
      url = `${environment.apiUrl}${raw}`;
    } else {
      url = `${environment.apiUrl}/uploads/${raw.replace(/^\/+/, '')}`;
    }
    if (!url.includes('/uploads/')) return url;
    const mt = this.getMediaToken();
    if (!mt || url.includes('mt=')) return url;
    return `${url}${url.includes('?') ? '&' : '?'}mt=${encodeURIComponent(mt)}`;
  }

  getUsername(): string | null {
    return this.decodePayload()?.sub ?? sessionStorage.getItem(this.USERNAME_KEY);
  }

  getTenantId(): string {
    return this.decodePayload()?.tenant_id ?? sessionStorage.getItem(this.TENANT_KEY) ?? 'default';
  }

  getName(): string {
    return sessionStorage.getItem(this.NAME_KEY) || this.getUsername() || 'User';
  }

  getAdminPhotoPath(): string {
    return sessionStorage.getItem(this.ADMIN_PHOTO_KEY) || '';
  }

  setAdminPhotoPath(path?: string | null): void {
    const cleaned = String(path || '').trim();
    if (cleaned) {
      sessionStorage.setItem(this.ADMIN_PHOTO_KEY, cleaned);
    } else {
      sessionStorage.removeItem(this.ADMIN_PHOTO_KEY);
    }
  }

  getRole(): UserRole | null {
    const role = this.decodePayload()?.role;
    return role === 'super_admin' || role === 'admin' || role === 'student' ? role : null;
  }

  getHomeRoute(): string {
    const role = this.getRole();
    if (role === 'super_admin') return '/super-admin';
    if (role === 'admin') return '/admin';
    return '/student';
  }

  isLoggedIn(): boolean {
    const payload = this.decodePayload();
    if (!payload?.sub || !payload?.role || !payload?.sid || !payload?.tenant_id) return false;
    if (payload.exp && Date.now() >= payload.exp * 1000) {
      this.clearLocalSession();
      return false;
    }
    return true;
  }

  private decodePayload(): JwtPayload | null {
    const token = this.getToken();
    if (!token) return null;
    try {
      const parts = token.split('.');
      if (parts.length !== 3) return null;
      const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
      return JSON.parse(atob(base64)) as JwtPayload;
    } catch {
      return null;
    }
  }
}
