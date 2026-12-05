import { Component, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { HttpClient } from '@angular/common/http';
import { RouterModule } from '@angular/router';
import { lastValueFrom } from 'rxjs';
import { BrandService } from '../../services/brand.service';
import { ThemeService } from '../../services/theme.service';
import { environment } from '../../../environments/environment';

export interface WorkflowNode {
  id: string;
  step?: string;
  title: string;
  badge?: string;
  summary: string;
  children?: WorkflowNode[];
}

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

  readonly workflowTree: WorkflowNode = {
    id: 'root',
    title: 'Fully Automated Interview Process',
    badge: 'Secure & Private',
    summary: 'Every stage runs end-to-end inside isolated tenant boundaries with zero manual coordination.',
    children: [
      {
        id: 'gate',
        step: '01',
        title: 'Identity Verification & Scheduling',
        badge: 'Safe & Secure',
        summary: 'Verifies candidate identity, active exam window, and biometric enrollment before entry.',
        children: [
          {
            id: 'gate-schedule',
            title: 'Session Time Log',
            summary: 'Tracks the exact join and exit times for every candidate or batch.',
          },
          {
            id: 'gate-biometrics',
            title: 'Face & Voice Verification',
            summary: 'Captures a brief facial scan and voice sample to verify the candidate.',
          },
        ],
      },
      {
        id: 'delivery',
        step: '02',
        title: 'Interactive Interview Formats',
        badge: 'Multiple Ways',
        summary: 'Supports browser-native proctoring as well as concurrent live video meeting bots.',
        children: [
          {
            id: 'delivery-browser',
            title: 'Browser Self-Exam Workspace',
            summary: 'Full-screen locked room with webcam preview, screen capture, and question timers.',
          },
          {
            id: 'delivery-bot',
            title: 'Parallel AI Meeting Interviews',
            summary: 'Runs separate, isolated sessions across Zoom, Google Meet, and MS Teams at the same time.',
          },
        ],
      },
      {
        id: 'proctoring',
        step: '03',
        title: 'Real-Time Transcripts & Monitoring',
        badge: 'Real-Time',
        summary: 'Streams speech transcription and multi-modal integrity checks throughout the session.',
        children: [
          {
            id: 'proctoring-stt',
            title: 'Instant Voice-to-Text',
            summary: 'Captures spoken responses in real time with low-latency transcript streaming.',
          },
          {
            id: 'proctoring-av',
            title: 'Face & Multi-Speaker Monitor',
            summary: 'Continuously detects the candidate and alerts on multiple faces or multiple voices.',
          },
          {
            id: 'proctoring-admin',
            title: 'Live Screen & Activity Monitoring',
            summary: 'Alerts on browser tab changes, keeps the window in fullscreen, and provides live admin viewing.',                                 
          },
        ],
      },  
      {
        id: 'evaluation',
        step: '04',
        title: 'Instant AI Grading & Reports',
        badge: 'Detailed Insights',
        summary: 'Scores answers against structured rubrics and compiles downloadable candidate reports.',
        children: [
          {
            id: 'eval-llm',
            title: 'Smart Grading with Gemini',
            summary: 'Evaluates technical correctness, completeness, and clarity with automatic fallback.',
          },
          {
            id: 'eval-guard',
            title: 'Smart Answer Filtering',
            summary: 'Automatically detects blank, skipped, or repetitive responses before grading to ensure fair scoring.',
          },
          {
            id: 'eval-pdf',
            title: 'Instant Scorecard & Report',
            summary: 'Provides detailed topic feedback, Pass/Excellent ratings, and one-click report export.',
          },
        ],
      },
    ],
  };

  private expandedNodeIds = new Set<string>(['root']);
  selectedNodeId = '';

  isExpanded(id: string): boolean {
    return id === 'root' || this.expandedNodeIds.has(id);
  }

  toggleNode(node: WorkflowNode): void {
    if (node.id === 'root') return;
    this.selectedNodeId = node.id;
    if (!node.children?.length) return;
    if (this.expandedNodeIds.has(node.id)) {
      this.expandedNodeIds.delete(node.id);
    } else {
      this.expandedNodeIds.add(node.id);
    }
  }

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
