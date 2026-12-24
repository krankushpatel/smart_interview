import { Component, HostListener, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpClient } from '@angular/common/http';
import { RouterModule } from '@angular/router';
import { lastValueFrom } from 'rxjs';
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
    if (this.demoSubmitting) return;
    this.showDemoModal = false;
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.showDemoModal && !this.demoSubmitting) {
      this.closeDemoModal();
    }
  }

  private isValidEmailFormat(email: string): boolean {
    const cleaned = String(email || '').trim();
    return /^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$/.test(cleaned);
  }

  get isDemoNameTooShort(): boolean {
    const len = this.demoName.trim().length;
    return len > 0 && len < 2;
  }

  get isDemoEmailInvalid(): boolean {
    const trimmed = this.demoEmail.trim();
    return trimmed.length > 0 && !this.isValidEmailFormat(trimmed);
  }

  get demoDescriptionLength(): number {
    return this.demoDescription.trim().length;
  }

  get isDemoDescriptionTooShort(): boolean {
    const len = this.demoDescriptionLength;
    return len > 0 && len < 10;
  }

  get isDemoSubmitDisabled(): boolean {
    return (
      this.demoSubmitting ||
      this.demoName.trim().length < 2 ||
      !this.isValidEmailFormat(this.demoEmail) ||
      this.demoDescriptionLength < 10
    );
  }

  async submitDemo(): Promise<void> {
    if (this.demoSubmitting) return;
    if (
      this.demoName.trim().length < 2 ||
      !this.isValidEmailFormat(this.demoEmail) ||
      this.demoDescriptionLength < 10
    ) {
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
