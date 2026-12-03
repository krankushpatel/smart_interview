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
  access_token: string;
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
  private readonly USERNAME_KEY = 'username';
  private readonly NAME_KEY = 'name';
  private readonly EMAIL_KEY = 'email';
  private readonly TENANT_KEY = 'tenant_id';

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
    sessionStorage.setItem(this.USERNAME_KEY, res.username);
    sessionStorage.setItem(this.NAME_KEY, res.name);
    sessionStorage.setItem(this.TENANT_KEY, res.tenant_id);
    if (res.email) sessionStorage.setItem(this.EMAIL_KEY, res.email);
    return res;
  }

  async verifyWithServer(): Promise<boolean> {
    const token = this.getToken();
    if (!token) return false;
    try {
      await lastValueFrom(this.http.get(`${environment.apiUrl}/auth/me`));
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

  getUsername(): string | null {
    return this.decodePayload()?.sub ?? sessionStorage.getItem(this.USERNAME_KEY);
  }

  getTenantId(): string {
    return this.decodePayload()?.tenant_id ?? sessionStorage.getItem(this.TENANT_KEY) ?? 'default';
  }

  getName(): string {
    return sessionStorage.getItem(this.NAME_KEY) || this.getUsername() || 'User';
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
