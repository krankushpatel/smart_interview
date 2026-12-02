import { Injectable, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { lastValueFrom } from 'rxjs';
import { environment } from '../../environments/environment';

@Injectable({ providedIn: 'root' })
export class StudentService {
  private http = inject(HttpClient);
  private base = `${environment.apiUrl}/student`;

  getExamStatus() {
    return lastValueFrom(this.http.get<any>(`${this.base}/exam-status`));
  }

  registerFace(payload: { face_descriptor?: number[]; face_descriptors?: number[][]; face_photo_b64?: string }) {
    return lastValueFrom(this.http.post<any>(`${this.base}/register-face`, payload));
  }

  verifyFace(payload: { face_descriptor?: number[]; session_id?: string; context?: string; snapshot_b64?: string }) {
    return lastValueFrom(this.http.post<any>(`${this.base}/verify-face`, payload));
  }

  enrollVoice(audioBlob: Blob, sessionId = '') {
    const fd = new FormData();
    fd.append('audio', audioBlob, 'voice_check.wav');
    if (sessionId) fd.append('session_id', sessionId);
    return lastValueFrom(this.http.post<any>(`${this.base}/enroll-voice`, fd));
  }

  getExamQuestions() {
    return lastValueFrom(this.http.get<any>(`${this.base}/exam-questions`));
  }

  startExam(totalQuestions: number) {
    return lastValueFrom(this.http.post<any>(`${this.base}/start-exam`, { total_questions: totalQuestions }));
  }

  submitAnswer(payload: {
    session_id: string;
    question_id: number;
    question_text: string;
    question_category: string;
    answer: string;
    answered_count: number;
    next_question_index: number;
  }) {
    return lastValueFrom(this.http.post<any>(`${this.base}/submit-answer`, payload));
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
    return lastValueFrom(this.http.post<any>(`${this.base}/end-exam`, payload));
  }

  launchMeeting() {
    return lastValueFrom(this.http.post<any>(`${this.base}/launch-meeting`, {}));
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
