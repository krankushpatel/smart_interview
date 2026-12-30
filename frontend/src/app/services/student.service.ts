import { Injectable, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { lastValueFrom, retry, throwError, timeout, timer } from 'rxjs';
import { environment } from '../../environments/environment';

const isTransientHttpError = (err: any): boolean => {
  const s = Number(err?.status ?? -1);
  return s === 0 || s === 408 || s === 429 || s === 502 || s === 503 || s === 504 || err?.name === 'TimeoutError';
};

@Injectable({ providedIn: 'root' })
export class StudentService {
  private http = inject(HttpClient);
  private base = `${environment.apiUrl}/student`;

  getExamStatus() {
    return lastValueFrom(this.http.get<any>(`${this.base}/exam-status`));
  }

  getSlotOptions(params?: { date?: string; provider?: string }) {
    const query: Record<string, string> = {};
    if (params?.date) query['date'] = params.date;
    if (params?.provider) query['provider'] = params.provider;
    return lastValueFrom(this.http.get<any>(`${this.base}/slot-options`, { params: query }));
  }

  bookSlot(payload: { conferencing_provider: string; start_time: string; end_time: string }) {
    return lastValueFrom(this.http.post<any>(`${this.base}/book-slot`, payload));
  }

  registerFace(payload: { face_descriptor?: number[]; face_descriptors?: number[][]; face_photo_b64?: string }) {
    return lastValueFrom(this.http.post<any>(`${this.base}/register-face`, payload));
  }

  verifyFace(payload: {
    face_descriptor?: number[];
    session_id?: string;
    context?: string;
    snapshot_b64?: string;
    confirm_strike?: boolean;
  }) {
    return lastValueFrom(this.http.post<any>(`${this.base}/verify-face`, payload));
  }

  enrollVoice(
    audioBlob: Blob,
    sessionId = '',
    meta?: {
      spokenTranscript?: string;
      studentName?: string;
      isMobile?: boolean;
      sttSource?: string;
    },
  ) {
    const fd = new FormData();
    fd.append('audio', audioBlob, 'voice_check.wav');
    if (sessionId) fd.append('session_id', sessionId);
    if (meta?.spokenTranscript) fd.append('spoken_transcript', meta.spokenTranscript);
    if (meta?.studentName) fd.append('student_name', meta.studentName);
    if (meta?.isMobile !== undefined) fd.append('is_mobile', meta.isMobile ? 'true' : 'false');
    if (meta?.sttSource) fd.append('stt_source', meta.sttSource);
    return lastValueFrom(this.http.post<any>(`${this.base}/enroll-voice`, fd).pipe(timeout(12000)));
  }

  getExamQuestions() {
    return lastValueFrom(this.http.get<any>(`${this.base}/exam-questions`));
  }

  startExam(
    totalQuestions: number,
    assignedQuestions?: Array<{ question_id: any; question?: string; category?: string }>,
  ) {
    return lastValueFrom(
      this.http.post<any>(`${this.base}/start-exam`, {
        total_questions: totalQuestions,
        assigned_questions: assignedQuestions,
      })
    );
  }

  submitAnswer(payload: {
    session_id: string;
    question_id: number;
    question_text: string;
    question_category: string;
    answer: string;
    answered_count: number;
    next_question_index: number;
    question_order?: number;
  }) {
    return lastValueFrom(
      this.http.post<any>(`${this.base}/submit-answer`, payload).pipe(
        timeout(12000),
        retry({
          count: 2,
          delay: (err, retryCount) => (isTransientHttpError(err) ? timer(700 * retryCount) : throwError(() => err)),
        }),
      )
    );
  }

  logProctorEvent(payload: {
    session_id: string;
    event_type: string;
    detail: string;
    event_id?: string;
    snapshot_b64?: string;
  }) {
    return lastValueFrom(this.http.post<any>(`${this.base}/proctor-event`, payload));
  }

  endExam(payload: { session_id: string; completed: boolean; termination_reason?: string }) {
    return lastValueFrom(
      this.http.post<any>(`${this.base}/end-exam`, payload).pipe(
        timeout(12000),
        retry({
          count: 1,
          delay: (err) => (isTransientHttpError(err) ? timer(600) : throwError(() => err)),
        }),
      )
    );
  }

  heartbeat(sessionId: string) {
    return lastValueFrom(this.http.post<any>(`${this.base}/heartbeat`, { session_id: sessionId }));
  }

  abandonExamKeepalive(sessionId: string, token: string | null): void {
    if (!sessionId || typeof fetch === 'undefined') return;
    try {
      const headers: Record<string, string> = { 'Content-Type': 'application/json' };
      if (token) headers['Authorization'] = `Bearer ${token}`;
      void fetch(`${this.base}/end-exam`, {
        method: 'POST',
        headers,
        body: JSON.stringify({ session_id: sessionId, completed: false, termination_reason: '' }),
        keepalive: true,
      }).catch(() => {});
    } catch {}
  }

  launchMeeting() {
    return lastValueFrom(this.http.post<any>(`${this.base}/launch-meeting`, {}));
  }

  getMeetingSessionStatus(sessionId: string) {
    return lastValueFrom(
      this.http.get<any>(`${this.base}/meeting-session-status/${encodeURIComponent(sessionId)}`)
    );
  }

  markMeetingJoinClicked(sessionId: string) {
    return lastValueFrom(
      this.http.post<any>(`${this.base}/meeting-join-clicked/${encodeURIComponent(sessionId)}`, {})
    );
  }

  getEvaluation(sessionId: string) {
    return lastValueFrom(this.http.get<any>(`${this.base}/evaluation/${encodeURIComponent(sessionId)}`));
  }

  uploadCameraRecording(sessionId: string, durationSec: number, blob: Blob) {
    const fd = new FormData();
    fd.append('session_id', sessionId);
    fd.append('duration_sec', String(Math.max(0, Math.round(durationSec))));
    fd.append('video', blob, `cam_${sessionId}.webm`);
    return lastValueFrom(this.http.post<any>(`${this.base}/upload-recording`, fd));
  }

  uploadScreenRecording(sessionId: string, durationSec: number, blob: Blob) {
    const fd = new FormData();
    fd.append('session_id', sessionId);
    fd.append('duration_sec', String(Math.max(0, Math.round(durationSec))));
    fd.append('video', blob, `screen_${sessionId}.webm`);
    return lastValueFrom(this.http.post<any>(`${this.base}/upload-screen-recording`, fd));
  }
}
