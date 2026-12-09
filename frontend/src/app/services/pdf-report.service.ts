import { Injectable } from '@angular/core';

@Injectable({ providedIn: 'root' })
export class PdfReportService {
  /** Open a clean, print-ready Evaluation Report window (Save as PDF / Print). */
  downloadAttemptReport(opts: {
    studentName: string;
    username: string;
    email: string;
    tenantId: string;
    attemptNumber: number;
    score: number | string;
    decision: string;
    summary: string;
    questions: Array<{ question: string; answer: string; score?: number; feedback?: string }>;
  }): void {
    const rowsHtml = (opts.questions || [])
      .map(
        (q, idx) => `
        <div class="qa">
          <div class="q-head"><strong>Q${idx + 1}. ${this.esc(q.question)}</strong>
            ${q.score !== undefined ? `<span class="q-score">${q.score}/100</span>` : ''}
          </div>
          <p class="ans"><strong>Answer:</strong> ${this.esc(q.answer || '-')}</p>
          ${q.feedback ? `<p class="fb"><strong>AI Feedback:</strong> ${this.esc(q.feedback)}</p>` : ''}
        </div>`
      )
      .join('');

    const html = `<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Evaluation Report - ${this.esc(opts.studentName)}</title>
  <style>
    body { font-family: Arial, sans-serif; color: #0f172a; padding: 28px; max-width: 820px; margin: 0 auto; }
    .hdr { display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #1e3a8a; padding-bottom: 14px; margin-bottom: 18px; }
    h1 { margin: 0 0 4px; font-size: 20px; color: #1e3a8a; }
    .meta { font-size: 13px; color: #475569; }
    .score-box { text-align: right; }
    .score { font-size: 26px; font-weight: 800; color: #1e3a8a; }
    .badge { display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; background: #e2e8f0; }
    .summary { background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 12px 14px; margin-bottom: 18px; font-size: 13px; }
    .qa { border: 1px solid #e2e8f0; border-radius: 8px; padding: 12px 14px; margin-bottom: 10px; page-break-inside: avoid; }
    .q-head { display: flex; justify-content: space-between; gap: 10px; margin-bottom: 6px; font-size: 14px; }
    .q-score { font-weight: 700; color: #2563eb; white-space: nowrap; }
    .ans, .fb { margin: 4px 0; font-size: 13px; color: #334155; }
    .fb { color: #1d4ed8; }
  </style>
</head>
<body>
  <div class="hdr">
    <div>
      <h1>Interview Evaluation Report</h1>
      <div class="meta"><strong>${this.esc(opts.studentName)}</strong> (@${this.esc(opts.username)}) &middot; ${this.esc(opts.email)}</div>
      <div class="meta">Organization: ${this.esc(opts.tenantId)} &middot; Attempt #${opts.attemptNumber}</div>
    </div>
    <div class="score-box">
      <div class="score">${opts.score}/100</div>
      <span class="badge">${this.esc(opts.decision)}</span>
    </div>
  </div>
  ${opts.summary ? `<div class="summary"><strong>AI Summary:</strong> ${this.esc(opts.summary)}</div>` : ''}
  <h3>Question &amp; Answer Breakdown</h3>
  ${rowsHtml || '<p class="meta">No individual question responses recorded.</p>'}
  <script>window.onload = () => { window.print(); };</script>
</body>
</html>`;

    const win = window.open('', '_blank', 'width=900,height=700');
    if (win) {
      win.document.open();
      win.document.write(html);
      win.document.close();
    }
  }

  private esc(val: string): string {
    return String(val || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
}
