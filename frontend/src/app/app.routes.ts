import { Routes } from '@angular/router';
import { guestGuard, roleGuard } from './guards/auth.guard';

export const routes: Routes = [
  {
    path: '',
    pathMatch: 'full',
    loadComponent: () => import('./pages/landing/landing.page').then((m) => m.LandingPage),
  },
  {
    path: 'login',
    canActivate: [guestGuard],
    loadComponent: () => import('./pages/login/login.page').then((m) => m.LoginPage),
  },
  {
    path: 'student',
    canActivate: [roleGuard(['student'])],
    loadComponent: () => import('./pages/student/student.page').then((m) => m.StudentPage),
  },
  {
    path: 'zoom-app',
    loadComponent: () => import('./pages/zoom-app/zoom-app.page').then((m) => m.ZoomAppPage),
  },
  {
    path: 'admin',
    canActivate: [roleGuard(['admin', 'super_admin'])],
    loadComponent: () => import('./pages/admin/admin.page').then((m) => m.AdminPage),
  },
  {
    path: 'super-admin',
    canActivate: [roleGuard(['super_admin'])],
    loadComponent: () => import('./pages/super-admin/super-admin.page').then((m) => m.SuperAdminPage),
  },
  { path: '**', redirectTo: '' },
];
