import { api } from './client';
import type {
  AdminUser, ApprovalRecord, DocumentItem, FeedbackOverview, ProcessingJob,
  PublicationHistoryResponse, PublicationPreview, ReviewCase, ReviewListResponse,
  StatisticsOverview, WebReviewSummary,
} from '../types';

export async function loginAdmin(username: string, password: string) {
  const form = new URLSearchParams();
  form.append('username', username);
  form.append('password', password);
  const { data } = await api.post('/auth/login', form, {
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
  });
  return data as { access_token: string; token_type: string };
}

export async function getProfile() {
  const { data } = await api.get<AdminUser>('/auth/me');
  return data;
}

export async function listDocuments(offset = 0, limit = 20) {
  const { data } = await api.get<DocumentItem[]>('/admin/documents', { params: { offset, limit } });
  return data;
}

export async function getDocument(documentId: string) {
  const { data } = await api.get<DocumentItem>(`/admin/documents/${documentId}`);
  return data;
}

export async function createDocument(payload: { title: string; category: string; source_type: string; scope_type: string; version_no?: number; document_number?: string | null; source_url?: string | null; }) {
  const { data } = await api.post<DocumentItem>('/admin/documents', payload);
  return data;
}

export async function patchDocument(documentId: string, payload: Record<string, unknown>) {
  const { data } = await api.patch<DocumentItem>(`/admin/documents/${documentId}`, payload);
  return data;
}

export async function uploadDocumentFile(documentId: string, file: File) {
  const form = new FormData();
  form.append('file', file);
  const { data } = await api.post(`/admin/documents/${documentId}/upload`, form);
  return data;
}

export async function queueDocument(documentId: string) {
  const { data } = await api.post<ProcessingJob>(`/admin/documents/${documentId}/process`);
  return data;
}

export async function activateDocument(documentId: string) {
  const { data } = await api.post(`/admin/documents/${documentId}/activate`);
  return data;
}

export async function deactivateDocument(documentId: string) {
  const { data } = await api.post(`/admin/documents/${documentId}/deactivate`);
  return data;
}

export async function archiveDocument(documentId: string) {
  const { data } = await api.post(`/admin/documents/${documentId}/archive`);
  return data;
}

export async function getProcessingJob(jobId: string) {
  const { data } = await api.get<ProcessingJob>(`/admin/processing-jobs/${jobId}`);
  return data;
}

export async function getStatisticsOverview(days = 30) {
  const { data } = await api.get<StatisticsOverview>('/admin/statistics/overview', { params: { days } });
  return data;
}

export async function getFeedbackOverview(days = 30) {
  const { data } = await api.get<FeedbackOverview>('/admin/statistics/feedback/overview', { params: { days } });
  return data;
}

export async function getWebReviewSummary() {
  const { data } = await api.get<WebReviewSummary>('/admin/web-review/summary');
  return data;
}

export async function listReviewCases(status = 'pending', limit = 50) {
  const { data } = await api.get<ReviewListResponse>('/admin/web-review/cases', { params: { status, limit } });
  return data;
}

export async function getReviewCase(caseId: string) {
  const { data } = await api.get<{ case: ReviewCase; approval?: ApprovalRecord | null; version_approval?: ApprovalRecord | null }>(`/admin/web-review/cases/${caseId}`);
  return data;
}

export async function markReviewCase(caseId: string, status: string, note = '') {
  const { data } = await api.post(`/admin/web-review/cases/${caseId}/mark`, { status, note });
  return data;
}

export async function approveIngest(caseId: string, payload: ImportApprovalPayload) {
  const { data } = await api.post(`/admin/web-review/cases/${caseId}/approve-ingest`, payload);
  return data;
}

export async function approveVersion(caseId: string, payload: VersionApprovalPayload) {
  const { data } = await api.post(`/admin/web-review/cases/${caseId}/approve-version`, payload);
  return data;
}

export async function listApprovals(state = 'all', limit = 50) {
  const { data } = await api.get<{ items: ApprovalRecord[] }>('/admin/web-review/approvals', { params: { state, limit } });
  return data.items;
}

export async function listVersionApprovals(state = 'all', limit = 50) {
  const { data } = await api.get<{ items: ApprovalRecord[] }>('/admin/web-review/version-approvals', { params: { state, limit } });
  return data.items;
}

export async function publicationPreview(documentId: string) {
  const { data } = await api.get<PublicationPreview>(`/admin/rag-publication/${documentId}/preview`);
  return data;
}

export async function publishDocument(documentId: string, payload: PublishDocumentPayload) {
  const { data } = await api.post(`/admin/rag-publication/${documentId}/publish`, payload);
  return data;
}

export async function withdrawDocument(documentId: string, reviewer_note: string) {
  const { data } = await api.post(`/admin/rag-publication/${documentId}/withdraw`, { reviewer_note });
  return data;
}

export async function getPublicationHistory(documentId: string) {
  const { data } = await api.get<PublicationHistoryResponse>(`/admin/rag-publication/${documentId}/history`);
  return data;
}

export async function getDocumentVersions(documentId: string) {
  const { data } = await api.get<{ source_url: string; items: {document_id:string;version_no:number;replaces_document_id:string|null;status:string;scope_type:string;is_active:boolean}[] }>(`/admin/rag-publication/${documentId}/versions`);
  return data;
}


export interface ImportApprovalPayload {
  confirmed_checked_original: boolean;
  confirmed_no_personal_data: boolean;
  confirmed_official_source: boolean;
  reviewer_note: string;
}
export interface VersionApprovalPayload extends ImportApprovalPayload {
  confirmed_compared_previous_version: boolean;
  confirmed_version_change_required: boolean;
}
export interface ScopeRulePayload {
  academic_year?: string | null;
  cohort?: string | null;
  major_group?: string | null;
  description?: string | null;
}
export interface PublishDocumentPayload {
  scope_type: 'general' | 'specific';
  scope_rules: ScopeRulePayload[];
  confirmed_read_extracted_content: boolean;
  confirmed_no_private_data: boolean;
  confirmed_validity_and_scope: boolean;
  reviewer_note: string;
  replace_previous_active: boolean;
}

export interface DailyStatistics {
  date: string;
  questions: number;
  assistant_responses: number;
  answered: number;
  insufficient_context: number;
  needs_clarification: number;
  errors: number;
}

export interface UnansweredItem {
  conversation_id: string;
  question_message_id: string;
  assistant_message_id: string;
  question: string;
  assistant_answer: string;
  asked_at: string;
  answered_at: string;
}

export interface LowRatedItem {
  feedback_id: string;
  conversation_id: string;
  assistant_message_id: string;
  question_message_id?: string | null;
  question?: string | null;
  assistant_answer: string;
  answer_status?: string | null;
  rating: number;
  comment?: string | null;
  feedback_created_at: string;
}

export async function getDailyStatistics(days = 30) {
  const { data } = await api.get<DailyStatistics[]>('/admin/statistics/daily', { params: { days } });
  return data;
}

export async function getUnanswered(days = 30, offset = 0, limit = 20) {
  const { data } = await api.get<{ total: number; offset: number; limit: number; items: UnansweredItem[] }>('/admin/statistics/unanswered', { params: { days, offset, limit } });
  return data;
}

export async function getLowRated(days = 30, maxRating = 2, offset = 0, limit = 20) {
  const { data } = await api.get<{ total: number; offset: number; limit: number; max_rating: number; items: LowRatedItem[] }>('/admin/statistics/feedback/low-rated', {
    params: { days, max_rating: maxRating, offset, limit },
  });
  return data;
}

/** Verify Portal PDF source and explicit applicability. */
export interface PortalVerifyPayload {
  scope_type: 'general' | 'specific';
  scope_rules: ScopeRulePayload[];
  reviewer_note: string;
  issued_at: string | null;
  effective_from: string | null;
  effective_to: string | null;
  confirmed_against_original: boolean;
}

export async function verifyPortalOCR(documentId: string, payload: PortalVerifyPayload) {
  const { data } = await api.post<{ document_id: string; status: string; is_active: boolean; scope_type: string }>(
    `/admin/documents/${documentId}/verify-portal-ocr`, payload,
  );
  return data;
}

/** Paginated union of ingest and version approvals for the requested hour window. */
export async function getApprovalActivity(hours = 24, offset = 0, limit = 30, kind: 'all' | 'ingest' | 'version' = 'all') {
  const { data } = await api.get<ApprovalActivityResponse>('/admin/web-review/approval-activity', {
    params: { hours, offset, limit, kind },
  });
  return data;
}

export interface ApprovalActivityItem {
  approval_kind: 'ingest' | 'version';
  case_id: string;
  state: string;
  document_id: string | null;
  approved_at_utc: string;
  updated_at_utc: string;
  attempt_count: number;
  last_error: string | null;
  file_name: string;
  file_kind: string;
  source: string;
  detection_kind: string;
  article_url: string;
  attachment_url: string;
  document_title: string | null;
  document_status: string | null;
  is_active: boolean | null;
  scope_type: string | null;
  latest_job_id: string | null;
  latest_job_status: string | null;
  latest_job_error: string | null;
  chunks: number;
  active_chunks: number;
}

export interface ApprovalActivityResponse {
  total: number;
  offset: number;
  limit: number;
  hours: number;
  kind: 'all' | 'ingest' | 'version';
  items: ApprovalActivityItem[];
}


/** Review immutable-source metadata without changing bytes or version chain. */
export interface ReviewedMetadata {
  document_id: string;
  status: string;
  is_active: boolean;
  title: string;
  document_number: string | null;
  issued_at: string | null;
  effective_from: string | null;
  effective_to: string | null;
  scope_type: 'unknown' | 'general' | 'specific';
  scope_rules: ScopeRulePayload[];
}
export interface MetadataReviewPayload {
  title: string;
  document_number: string | null;
  issued_at: string | null;
  effective_from: string | null;
  effective_to: string | null;
  scope_type: 'unknown' | 'general' | 'specific';
  scope_rules: ScopeRulePayload[];
  reviewer_note: string;
  confirmed_against_original: boolean;
}
export async function getReviewedMetadata(documentId: string) {
  const {data} = await api.get<ReviewedMetadata>(`/admin/documents/${documentId}/review-metadata`);
  return data;
}
export async function saveReviewedMetadata(documentId: string, payload: MetadataReviewPayload) {
  const {data} = await api.post(`/admin/documents/${documentId}/review-metadata`, payload);
  return data;
}
export async function getMetadataHistory(documentId: string) {
  const {data} = await api.get<{items:{action:string;reviewer_note:string;approved_by:string;created_at:string}[]}>(`/admin/documents/${documentId}/metadata-history`);
  return data;
}
export async function refreshBlockedHtml(caseId: string) {
  const {data} = await api.post<{new_case_id:string;new_case:boolean;detection_kind:string}>(`/admin/web-review/cases/${caseId}/refresh-html`);
  return data;
}

export async function retryBlockedHtml(caseId: string) {
  const {data} = await api.post<{case_id:string; state:string; message:string}>(`/admin/web-review/approvals/${caseId}/retry-blocked-html`);
  return data;
}
