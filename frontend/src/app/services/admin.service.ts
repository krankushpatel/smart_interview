import { Injectable, inject } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { lastValueFrom } from 'rxjs';
import { environment } from '../../environments/environment';

export interface DifficultyCounts {
  Easy: number;
  Medium: number;
  Hard: number;
}

const EXAM_PLATFORM_LABELS: Record<string, string> = {
  web_portal: 'Web Portal',
  web: 'Web Portal',
  portal: 'Web Portal',
  chrome: 'Web Portal',
  zoom: 'Zoom Meeting',
  zoom_meeting: 'Zoom Meeting',
  google_meet: 'Google Meet',
  meet: 'Google Meet',
  gmeet: 'Google Meet',
  teams: 'Microsoft Teams',
  microsoft_teams: 'Microsoft Teams',
  ms_teams: 'Microsoft Teams',
};

export function formatExamPlatformLabel(platform?: string): string {
  const clean = String(platform || 'web_portal').trim().toLowerCase();
  return EXAM_PLATFORM_LABELS[clean] || 'Web Portal';
}

export interface QuestionAvailability {
  total: number;
  easy: number;
  medium: number;
  hard: number;
  selection_mode?: string;
  active_categories?: string[];
}

export interface StudentRow {
  username: string;
  name: string;
  email: string;
  class_name?: string;
  group_id?: string | null;
  group_name?: string | null;
  max_attempts: number;
  attempts_taken: number;
  is_terminated?: boolean;
  face_registered?: boolean;
  voice_registered?: boolean;
  face_photo_path?: string;
  preferred_categories?: string[];
  total_questions?: number | null;
  question_timer_sec?: number | null;
  difficulty_counts?: DifficultyCounts;
  schedule_summary?: {
    has_schedule: boolean;
    slot_status: string;
    booked_by?: string;
    conferencing_provider?: string;
    start_time?: string;
    end_time?: string;
    is_active?: boolean;
  };
  created_at?: string;
  tenant_id: string;
}

export interface CategoryOption {
  name: string;
  class_names: string[];
  is_org_wide?: boolean;
  in_group?: boolean;
}

export interface StudentProfileResponse {
  success: boolean;
  profile: StudentRow;
  schedule: TimetableRow | null;
  schedule_state?: string;
  schedule_selection_mode?: string;
  history: any[];
  available_categories: string[];
  category_options?: CategoryOption[];
  effective_settings?: {
    total_questions: number;
    question_timer_sec?: number;
    selected_categories: string[];
    difficulty_counts?: DifficultyCounts;
    has_student_question_override?: boolean;
    has_student_timer_override?: boolean;
    source?: string;
  };
  question_availability?: QuestionAvailability;
}

export interface GroupSettings {
  allow_typing: boolean;
  question_timer_sec: number;
  total_questions: number;
  max_attempts: number;
  selected_categories: string[];
  difficulty_counts?: DifficultyCounts;
}

export interface GroupRow {
  group_id: string;
  name: string;
  description: string;
  topics: string[];
  students: string[];
  student_count: number;
  settings?: GroupSettings;
  created_at?: string;
  tenant_id: string;
}

export interface QuestionRow {
  question_id: number;
  question: string;
  category: string;
  difficulty: 'Easy' | 'Medium' | 'Hard';
  keywords: string[];
  class_name: string;
  group_id?: string | null;
  group_name?: string | null;
  excluded_group_ids?: string[];
  image_url?: string | null;
  hide_from_student?: boolean;
  send_text_only_to_ai?: boolean;
}

export interface OrgTimetable {
  timezone: string;
  working_days: number[];
  start_time: string;
  end_time: string;
  advance_booking_days: number;
  portal_max_duration_minutes: number;
  slot_gap_minutes: number;
}

export interface TimetableRow {
  target_id: string;
  start_time: string;
  end_time: string;
  topics: string[];
  is_active: boolean;
  conferencing_provider?: 'web_portal' | 'zoom' | 'google_meet' | 'teams';
  meeting_link?: string;
  meeting_links?: string[];
  use_auto_create_room?: boolean;
  auto_create_room?: boolean;
  send_email?: boolean;
  booked_by?: string;
  slot_status?: string;
  slot_state?: string;
  source?: string;
}

@Injectable({ providedIn: 'root' })
export class AdminService {
  private http = inject(HttpClient);
  private base = `${environment.apiUrl}/api/admin`;

  getProfile() {
    return lastValueFrom(
      this.http.get<{
        success: boolean;
        admin: { username?: string; name?: string; email?: string; tenant_id?: string; admin_photo_path?: string };
      }>(`${this.base}/me`)
    );
  }

  getStats(attempt: string | number = 'latest') {
    const clean = String(attempt ?? 'latest').trim() || 'latest';
    return lastValueFrom(
      this.http.get<any>(`${this.base}/dashboard-stats?attempt=${encodeURIComponent(clean)}`)
    );
  }

  getStudents() {
    return lastValueFrom(this.http.get<{ students: StudentRow[] }>(`${this.base}/students`));
  }

  createStudent(payload: {
    name: string;
    email: string;
    group_id?: string | null;
    send_email?: boolean;
  }) {
    return lastValueFrom(
      this.http.post<{
        success: boolean;
        student: StudentRow;
        generated_credentials: { username: string; password: string };
        email_sent: boolean;
      }>(`${this.base}/students`, payload)
    );
  }

  getStudentProfile(username: string) {
    return lastValueFrom(
      this.http.get<StudentProfileResponse>(`${this.base}/students/${encodeURIComponent(username)}/profile`)
    );
  }

  updateStudent(
    username: string,
    payload: {
      name?: string;
      email?: string;
      max_attempts?: number;
      is_terminated?: boolean;
      reset_face_id?: boolean;
      reset_voice_id?: boolean;
      reset_attempts?: boolean;
      group_id?: string | null;
      preferred_categories?: string[];
      total_questions?: number;
      difficulty_counts?: DifficultyCounts;
      clear_question_override?: boolean;
      question_timer_sec?: number;
      clear_timer_override?: boolean;
    }
  ) {
    return lastValueFrom(
      this.http.put<{ success: boolean; student: StudentRow }>(
        `${this.base}/students/${encodeURIComponent(username)}`,
        payload
      )
    );
  }

  getGroups() {
    return lastValueFrom(this.http.get<{ groups: GroupRow[] }>(`${this.base}/batches`));
  }

  createGroup(payload: { name: string; description: string; topics: string[] }) {
    return lastValueFrom(this.http.post<{ group: GroupRow }>(`${this.base}/batches`, payload));
  }

  updateGroup(groupId: string, payload: { name: string; description: string; topics: string[] }) {
    return lastValueFrom(this.http.put<{ group: GroupRow }>(`${this.base}/batches/${encodeURIComponent(groupId)}`, payload));
  }

  saveGroupSettings(groupId: string, payload: GroupSettings) {
    return lastValueFrom(
      this.http.put<{ success: boolean; settings: GroupSettings }>(
        `${this.base}/batches/${encodeURIComponent(groupId)}/settings`,
        payload
      )
    );
  }

  resetGroupSettings(groupId: string) {
    return lastValueFrom(
      this.http.delete<{ success: boolean }>(`${this.base}/batches/${encodeURIComponent(groupId)}/settings`)
    );
  }

  deleteGroup(groupId: string, deleteStudents = false) {
    const qs = deleteStudents ? '?delete_students=true' : '';
    return lastValueFrom(this.http.delete(`${this.base}/batches/${encodeURIComponent(groupId)}${qs}`));
  }

  addGroupMembers(groupId: string, usernames: string[]) {
    return lastValueFrom(
      this.http.post(`${this.base}/batches/${encodeURIComponent(groupId)}/members`, { usernames })
    );
  }

  removeGroupMember(groupId: string, username: string) {
    return lastValueFrom(
      this.http.delete(`${this.base}/batches/${encodeURIComponent(groupId)}/members/${encodeURIComponent(username)}`)
    );
  }

  resetStudent(username: string) {
    return lastValueFrom(this.http.post(`${this.base}/students/${encodeURIComponent(username)}/reset`, {}));
  }

  deleteStudent(username: string) {
    return lastValueFrom(this.http.delete(`${this.base}/students/${encodeURIComponent(username)}`));
  }

  bulkDeleteStudents(usernames: string[]) {
    return lastValueFrom(
      this.http.post<{ success: boolean; deleted_count: number; deleted_usernames: string[]; not_found?: string[] }>(
        `${this.base}/students/bulk-delete`,
        { usernames }
      )
    );
  }

  getQuestions(groupId?: string | null) {
    const qs = groupId ? `?group_id=${encodeURIComponent(groupId)}` : '';
    return lastValueFrom(this.http.get<{ questions: QuestionRow[] }>(`${this.base}/questions${qs}`));
  }

  createQuestion(payload: FormData) {
    return lastValueFrom(this.http.post<{ question: QuestionRow }>(`${this.base}/questions`, payload));
  }

  updateQuestion(questionId: number, payload: FormData) {
    return lastValueFrom(this.http.put<{ question: QuestionRow }>(`${this.base}/questions/${questionId}`, payload));
  }

  deleteQuestion(questionId: number) {
    return lastValueFrom(this.http.delete(`${this.base}/questions/${questionId}`));
  }

  removeQuestionFromGroup(questionId: number, groupId: string) {
    return lastValueFrom(
      this.http.post<{ success: boolean; question: QuestionRow }>(
        `${this.base}/questions/${questionId}/remove-from-group`,
        { group_id: groupId }
      )
    );
  }

  getQuestionAvailability(payload: {
    group_id?: string | null;
    selected_categories: string[];
    student_username?: string | null;
  }) {
    return lastValueFrom(
      this.http.post<{ success: boolean } & QuestionAvailability>(`${this.base}/questions/availability`, payload)
    );
  }

  getCategories() {
    return lastValueFrom(this.http.get<{ categories: string[] }>(`${this.base}/categories`));
  }

  getScopedCategories(groupId?: string | null) {
    const qs = groupId ? `?group_id=${encodeURIComponent(groupId)}` : '';
    return lastValueFrom(this.http.get<{ categories: CategoryOption[] }>(`${this.base}/categories/scoped${qs}`));
  }

  addCategory(name: string) {
    return lastValueFrom(this.http.post(`${this.base}/categories`, { name }));
  }

  getClasses() {
    return lastValueFrom(this.http.get<{ classes: string[] }>(`${this.base}/classes`));
  }

  addClass(name: string) {
    return lastValueFrom(this.http.post(`${this.base}/classes`, { name }));
  }

  getTimetables() {
    return lastValueFrom(this.http.get<{ timetables: TimetableRow[] }>(`${this.base}/timetable`));
  }

  getTimetable(targetId: string) {
    return lastValueFrom(
      this.http.get<{ success: boolean; timetable: TimetableRow | null }>(
        `${this.base}/timetable/${encodeURIComponent(targetId)}`
      )
    );
  }

  saveTimetable(payload: TimetableRow) {
    return lastValueFrom(this.http.post(`${this.base}/timetable`, payload));
  }

  saveBulkTimetable(payload: {
    usernames: string[];
    start_time: string;
    end_time: string;
    topics: string[];
    is_active: boolean;
    conferencing_provider: string;
    meeting_link?: string;
    meeting_links?: string[];
    use_auto_create_room?: boolean;
    send_email?: boolean;
  }) {
    return lastValueFrom(this.http.post(`${this.base}/timetable/bulk-set`, payload));
  }

  deleteTimetable(targetId: string) {
    return lastValueFrom(this.http.delete(`${this.base}/timetable/${encodeURIComponent(targetId)}`));
  }

  getExamSettings() {
    return lastValueFrom(this.http.get<{ settings: any }>(`${this.base}/exam-settings`));
  }

  saveExamSettings(payload: any) {
    return lastValueFrom(this.http.put<any>(`${this.base}/exam-settings`, payload));
  }

  resetExamSettings() {
    return lastValueFrom(this.http.delete<any>(`${this.base}/exam-settings`));
  }

  getSubmissions() {
    return lastValueFrom(this.http.get<{ submissions: any[] }>(`${this.base}/submissions`));
  }

  getLiveExams() {
    return lastValueFrom(this.http.get<{ exams: any[] }>(`${this.base}/live-exams`));
  }

  getLiveProctorLogs(username: string, sessionId?: string) {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '';
    return lastValueFrom(
      this.http.get<{ logs: any[] }>(`${this.base}/live-exams/${encodeURIComponent(username)}/logs${qs}`)
    );
  }

  terminateLiveExam(username: string) {
    return lastValueFrom(this.http.post(`${this.base}/live-exams/${encodeURIComponent(username)}/terminate`, {}));
  }

  sendLiveProctorMessage(username: string, message: string) {
    const fd = new FormData();
    fd.append('message', message);
    return lastValueFrom(
      this.http.post<any>(`${this.base}/live-exams/${encodeURIComponent(username)}/talk-message`, fd)
    );
  }

  getAttemptDetails(username: string, sessionId: string) {
    return lastValueFrom(
      this.http.get<any>(`${this.base}/attempts/${encodeURIComponent(username)}/${encodeURIComponent(sessionId)}`)
    );
  }

  reEvaluateAttempt(username: string, sessionId: string) {
    const fd = new FormData();
    fd.append('username', username);
    fd.append('session_id', sessionId);
    return lastValueFrom(this.http.post<any>(`${this.base}/evaluation/re-evaluate`, fd));
  }

  bulkImportStudents(file: File, groupId?: string | null) {
    const fd = new FormData();
    fd.append('file', file);
    const qs = groupId ? `?group_id=${encodeURIComponent(groupId)}` : '';
    return lastValueFrom(this.http.post<any>(`${this.base}/bulk-import/students${qs}`, fd));
  }

  bulkImportQuestions(file: File, groupId?: string | null) {
    const fd = new FormData();
    fd.append('file', file);
    const qs = groupId ? `?group_id=${encodeURIComponent(groupId)}` : '';
    return lastValueFrom(this.http.post<any>(`${this.base}/bulk-import/questions${qs}`, fd));
  }

  downloadBulkTemplate(kind: 'students' | 'questions') {
    return lastValueFrom(
      this.http.get(`${this.base}/bulk-import/templates/${kind}`, { responseType: 'blob' })
    );
  }
}
