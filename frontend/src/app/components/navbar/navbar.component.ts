import { Component, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { Router, RouterModule } from '@angular/router';
import { BrandService } from '../../services/brand.service';
import { ThemeService } from '../../services/theme.service';
import { AuthService } from '../../services/auth.service';
import { RefreshService } from '../../services/refresh.service';

@Component({
  selector: 'app-navbar',
  standalone: true,
  imports: [CommonModule, RouterModule],
  template: `
    <header class="global-navbar">
      <div class="nav-row">
        <a class="nav-brand" [routerLink]="brandLink" (click)="menuOpen = false">
          <img [src]="brand.logoPath" [alt]="brand.appName" class="nav-logo" />
          <span class="nav-title">{{ brand.appName }}</span>
        </a>

        <!-- Desktop Navigation -->
        <nav class="nav-desktop">
          <ng-container *ngIf="isLandingPage">
            <a href="#about" class="nav-link">About</a>
            <a href="#exam-methods" class="nav-link">Exam Methods</a>
            <a href="#evaluation" class="nav-link">Evaluation</a>
            <a href="#features" class="nav-link">Features</a>
          </ng-container>

          <button
            type="button"
            class="icon-theme-btn"
            (click)="refresh.trigger()"
            [disabled]="refresh.isRefreshing()"
            aria-label="Refresh Page Data"
            title="Refresh"
          >
            <svg [class.spin]="refresh.isRefreshing()" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"></path>
              <path d="M21 3v5h-5"></path>
              <path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"></path>
              <path d="M8 16H3v5"></path>
            </svg>
          </button>

          <button
            type="button"
            class="icon-theme-btn"
            (click)="theme.toggle()"
            [attr.aria-label]="theme.theme() === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode'"
            [title]="theme.theme() === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode'"
          >
            <svg *ngIf="theme.theme() === 'dark'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="12" cy="12" r="4"></circle>
              <path d="M12 2v2"></path><path d="M12 20v2"></path>
              <path d="m4.93 4.93 1.41 1.41"></path><path d="m17.66 17.66 1.41 1.41"></path>
              <path d="M2 12h2"></path><path d="M20 12h2"></path>
              <path d="m6.34 17.66-1.41 1.41"></path><path d="m19.07 4.93-1.41 1.41"></path>
            </svg>
            <svg *ngIf="theme.theme() === 'light'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"></path>
            </svg>
          </button>

          <ng-container *ngIf="!auth.isLoggedIn()">
            <a *ngIf="!isLoginPage" routerLink="/login" class="btn-nav-primary">Login</a>
            <a *ngIf="isLoginPage" routerLink="/" class="btn-nav-outline">Home</a>
          </ng-container>

          <ng-container *ngIf="auth.isLoggedIn()">
            <span class="user-pill">{{ auth.getName() }} ({{ auth.getRole() }})</span>
            <button type="button" class="btn-nav-danger" (click)="logout()">Logout</button>
          </ng-container>
        </nav>

        <!-- Mobile Right Controls: Theme Icon + Hamburger -->
        <div class="nav-mobile-controls">
          <button
            type="button"
            class="icon-theme-btn"
            (click)="refresh.trigger()"
            [disabled]="refresh.isRefreshing()"
            aria-label="Refresh Page Data"
            title="Refresh"
          >
            <svg [class.spin]="refresh.isRefreshing()" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"></path>
              <path d="M21 3v5h-5"></path>
              <path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"></path>
              <path d="M8 16H3v5"></path>
            </svg>
          </button>

          <button
            type="button"
            class="icon-theme-btn"
            (click)="theme.toggle()"
            [attr.aria-label]="theme.theme() === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode'"
          >
            <svg *ngIf="theme.theme() === 'dark'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="12" cy="12" r="4"></circle>
              <path d="M12 2v2"></path><path d="M12 20v2"></path>
              <path d="m4.93 4.93 1.41 1.41"></path><path d="m17.66 17.66 1.41 1.41"></path>
              <path d="M2 12h2"></path><path d="M20 12h2"></path>
              <path d="m6.34 17.66-1.41 1.41"></path><path d="m19.07 4.93-1.41 1.41"></path>
            </svg>
            <svg *ngIf="theme.theme() === 'light'" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"></path>
            </svg>
          </button>

          <button
            type="button"
            class="hamburger-btn"
            (click)="menuOpen = !menuOpen"
            aria-label="Toggle Menu"
          >
            <svg *ngIf="!menuOpen" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <line x1="3" y1="6" x2="21" y2="6"></line>
              <line x1="3" y1="12" x2="21" y2="12"></line>
              <line x1="3" y1="18" x2="21" y2="18"></line>
            </svg>
            <svg *ngIf="menuOpen" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <line x1="18" y1="6" x2="6" y2="18"></line>
              <line x1="6" y1="6" x2="18" y2="18"></line>
            </svg>
          </button>
        </div>
      </div>

      <!-- Mobile Dropdown Drawer -->
      <div class="mobile-drawer" *ngIf="menuOpen">
        <ng-container *ngIf="isLandingPage">
          <a href="#about" class="drawer-link" (click)="menuOpen = false">About</a>
          <a href="#exam-methods" class="drawer-link" (click)="menuOpen = false">Exam Methods</a>
          <a href="#evaluation" class="drawer-link" (click)="menuOpen = false">Evaluation</a>
          <a href="#features" class="drawer-link" (click)="menuOpen = false">Features</a>
        </ng-container>

        <ng-container *ngIf="!auth.isLoggedIn()">
          <a *ngIf="!isLoginPage" routerLink="/login" class="btn-nav-primary drawer-btn" (click)="menuOpen = false">Login</a>
          <a *ngIf="isLoginPage" routerLink="/" class="btn-nav-outline drawer-btn" (click)="menuOpen = false">Home</a>
        </ng-container>

        <ng-container *ngIf="auth.isLoggedIn()">
          <div class="drawer-user">{{ auth.getName() }} ({{ auth.getRole() }})</div>
          <button type="button" class="btn-nav-danger drawer-btn" (click)="logout()">Logout</button>
        </ng-container>
      </div>
    </header>
  `,
  styles: [`
    .global-navbar {
      border-bottom: 1px solid var(--border-color);
      background: var(--bg-nav);
      position: sticky;
      top: 0;
      z-index: 100;
      backdrop-filter: blur(10px);
    }
    .nav-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 12px 28px;
      gap: 12px;
    }
    .nav-brand {
      display: flex;
      align-items: center;
      gap: 10px;
      text-decoration: none;
      min-width: 0;
    }
    .nav-logo {
      height: 34px;
      width: auto;
      object-fit: contain;
      flex-shrink: 0;
    }
    .nav-title {
      font-size: 1.05rem;
      font-weight: 700;
      color: var(--text-primary);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .nav-desktop {
      display: flex;
      align-items: center;
      gap: 16px;
    }
    .nav-mobile-controls {
      display: none;
      align-items: center;
      gap: 10px;
    }
    .nav-link {
      color: var(--text-secondary);
      text-decoration: none;
      font-size: 0.9rem;
      font-weight: 500;
    }
    .nav-link:hover { color: var(--text-primary); }
    .icon-theme-btn, .hamburger-btn {
      width: 38px;
      height: 38px;
      border-radius: 50%;
      border: 1px solid var(--border-color);
      background: var(--bg-secondary);
      color: var(--text-primary);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      cursor: pointer;
      flex-shrink: 0;
    }
    .hamburger-btn { border-radius: 9px; }
    .spin { animation: spin360 0.8s linear infinite; }
    @keyframes spin360 { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
    .btn-nav-primary {
      background: var(--accent);
      color: #ffffff;
      padding: 9px 20px;
      border-radius: 8px;
      text-decoration: none;
      font-weight: 600;
      font-size: 0.9rem;
      text-align: center;
    }
    .btn-nav-primary:hover { background: var(--accent-hover); }
    .btn-nav-outline {
      border: 1px solid var(--border-color);
      color: var(--text-primary);
      padding: 8px 18px;
      border-radius: 8px;
      text-decoration: none;
      font-weight: 600;
      font-size: 0.9rem;
      text-align: center;
    }
    .user-pill {
      font-size: 0.84rem;
      font-weight: 600;
      color: var(--text-secondary);
      background: var(--bg-elevated);
      padding: 6px 12px;
      border-radius: 999px;
      border: 1px solid var(--border-color);
    }
    .btn-nav-danger {
      background: var(--danger);
      color: #ffffff;
      border: none;
      padding: 8px 16px;
      border-radius: 8px;
      font-weight: 600;
      font-size: 0.88rem;
      cursor: pointer;
    }
    .mobile-drawer {
      display: none;
      flex-direction: column;
      gap: 10px;
      padding: 12px 20px 18px;
      border-top: 1px solid var(--border-color);
      background: var(--bg-secondary);
    }
    .drawer-link {
      color: var(--text-primary);
      text-decoration: none;
      padding: 8px 4px;
      font-weight: 500;
      border-bottom: 1px solid var(--border-color);
    }
    .drawer-user {
      font-size: 0.88rem;
      color: var(--text-secondary);
      padding: 4px 0;
    }
    .drawer-btn {
      width: 100%;
      display: block;
    }
    @media (max-width: 768px) {
      .nav-row { padding: 10px 16px; }
      .nav-desktop { display: none; }
      .nav-mobile-controls { display: flex; }
      .mobile-drawer { display: flex; }
    }
  `],
})
export class NavbarComponent {
  readonly brand = inject(BrandService);
  readonly theme = inject(ThemeService);
  readonly auth = inject(AuthService);
  readonly refresh = inject(RefreshService);
  private router = inject(Router);
  menuOpen = false;

  get isLandingPage(): boolean {
    const url = this.router.url.split('#')[0].split('?')[0];
    return url === '/' || url === '';
  }

  get isLoginPage(): boolean {
    return this.router.url.startsWith('/login');
  }

  get brandLink(): string {
    if (this.auth.isLoggedIn()) {
      return this.auth.getHomeRoute();
    }
    return '/';
  }

  async logout(): Promise<void> {
    this.menuOpen = false;
    await this.auth.logout();
    await this.router.navigateByUrl('/login');
  }
}
