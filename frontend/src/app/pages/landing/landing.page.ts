import { Component, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpClient } from '@angular/common/http';
import { RouterModule } from '@angular/router';
import { lastValueFrom } from 'rxjs';
import { BrandService } from '../../services/brand.service';
import { ThemeService } from '../../services/theme.service';
import { environment } from '../../../environments/environment';

@Component({
  selector: 'app-landing',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterModule],
  templateUrl: './landing.page.html',
  styleUrls: ['./landing.page.scss'],
})
export class LandingPage {
  readonly brand = inject(BrandService);
  readonly theme = inject(ThemeService);
  private http = inject(HttpClient);

  showDemoModal = false;
  demoName = '';
  demoEmail = '';
  demoDescription = '';
  demoSubmitting = false;
  demoSuccess = '';
  demoError = '';

  openDemoModal(): void {
    this.showDemoModal = true;
    this.demoSuccess = '';
    this.demoError = '';
  }

  closeDemoModal(): void {
    this.showDemoModal = false;
  }

  async submitDemo(): Promise<void> {
    if (!this.demoName.trim() || !this.demoEmail.trim() || this.demoDescription.trim().length < 10) {
      this.demoError = 'Please enter your name, a valid email, and a short description (at least 10 characters).';
      return;
    }

    this.demoSubmitting = true;
    this.demoError = '';
    this.demoSuccess = '';

    try {
      const res = await lastValueFrom(
        this.http.post<{ success: boolean; message: string }>(`${environment.apiUrl}/demo/request`, {
          name: this.demoName.trim(),
          email: this.demoEmail.trim(),
          description: this.demoDescription.trim(),
        })
      );
      this.demoSuccess = res.message || 'Thank you! We will contact you within 48 hours.';
      this.demoName = '';
      this.demoEmail = '';
      this.demoDescription = '';
    } catch (err: any) {
      this.demoError = err?.error?.detail?.[0]?.msg || err?.error?.detail || 'Could not submit request. Please try again.';
    } finally {
      this.demoSubmitting = false;
    }
  }
}
