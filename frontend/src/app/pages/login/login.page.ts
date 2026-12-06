import { Component, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterModule } from '@angular/router';
import { AuthService } from '../../services/auth.service';
import { BrandService } from '../../services/brand.service';
import { ThemeService } from '../../services/theme.service';

export type LoginPortal = 'student' | 'admin';

@Component({
  selector: 'app-login',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterModule],
  templateUrl: './login.page.html',
  styleUrls: ['./login.page.scss'],
})
export class LoginPage {
  readonly brand = inject(BrandService);
  readonly theme = inject(ThemeService);
  private auth = inject(AuthService);
  private router = inject(Router);

  activePortal: LoginPortal = 'student';
  tenantId = '';
  username = '';
  password = '';
  showPassword = false;
  isLoading = false;
  errorMessage = '';

  selectPortal(portal: LoginPortal): void {
    this.activePortal = portal;
    this.errorMessage = '';
  }

  togglePassword(): void {
    this.showPassword = !this.showPassword;
  }

  async attemptLogin(): Promise<void> {
    const cleanTenant = this.tenantId.trim();
    const cleanUser = this.username.trim();
    if (!cleanTenant || !cleanUser || !this.password) {
      this.errorMessage = 'Please enter organization ID, username, and password.';
      return;
    }

    this.isLoading = true;
    this.errorMessage = '';

    try {
      const res = await this.auth.login(cleanUser, this.password, cleanTenant);
      if (this.activePortal === 'admin' && res.role !== 'admin' && res.role !== 'super_admin') {
        await this.auth.logout(false);
        this.errorMessage = 'Please use the Student tab for this account.';
        return;
      }
      if (this.activePortal === 'student' && res.role !== 'student') {
        await this.auth.logout(false);
        this.errorMessage = 'Please use the Company / Institution tab for this account.';
        return;
      }

      await this.router.navigateByUrl(this.auth.getHomeRoute());
    } catch (err: any) {
      if (err?.status === 401 || err?.status === 403 || err?.status === 429) {
        this.errorMessage = err.error?.detail || 'Invalid username or password.';
      } else if (err?.status === 422) {
        this.errorMessage = 'Please enter a valid username and organization ID.';
      } else {
        this.errorMessage = 'Unable to connect to the server. Please try again.';
      }
    } finally {
      this.isLoading = false;
    }
  }
}
