export type DocumentStatus = 'pending' | 'processing' | 'ready' | 'failed' | 'archived';

export interface AdminUser {
  id: string;
  username: string;
  role: string;
  is_active: boolean;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
}

export interface DocumentItem {
  id: string;
  title: string;
  document_number?: string | null;
  category: string;
  source_type: 'pdf' | 'docx' | 'pptx' | 'url' | 'text';
  source_url?: string | null;
  issued_at?: string | null;
  effective_from?: string | null;
  effective_to?: string | null;
  scope_type: 'general' | 'specific' | 'unknown';
  version_no: number;
  replaces_document_id?: string | null;
  status: DocumentStatus;
  is_active: boolean;
  created_by?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ProcessingJob {
  id: string;
  document_id: string;
  requested_by?: string | null;
  job_type: string;
  status: string;
  error_message?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface WebReviewSummary {
  review_inbox: Record<string, number>;
  ingest_approvals: Record<string, number>;
  version_approvals?: Record<string, number>;
}

export interface ReviewCase {
  case_id: string;
  source: string;
  article_url?: string;
  article_title?: string;
  file_kind: string;
  file_name: string;
  detection_kind: string;
  review_status: 'pending' | 'reviewed' | 'dismissed' | 'resolved';
  seen_count: number;
  reviewer_note?: string | null;
  attachment_url?: string | null;
  sha256?: string | null;
  document_id?: string | null;
  first_seen_utc?: string | null;
  last_seen_utc?: string | null;
}

export interface ReviewListResponse {
  counts: Record<string, number>;
  items: ReviewCase[];
}

export interface ApprovalRecord {
  case_id: string;
  state: string;
  approved_by: string;
  reviewer_note: string;
  document_id?: string | null;
  outcome?: string | null;
  attempt_count: number;
  last_error?: string | null;
  approved_at_utc: string;
  updated_at_utc: string;
}

export interface ConversationSession {
  conversation_id: string;
  access_token: string;
  expires_at: string;
}

export interface Citation {
  chunk_id: string;
  document_id: string;
  document_title: string;
  document_number?: string | null;
  version_no: number;
  page_number?: number | null;
  section_reference?: string | null;
  relevance_score?: number | null;
  source_url?: string | null;
  video_url?: string | null;
}

export interface ChatResponse {
  conversation_id: string;
  user_message_id: string;
  assistant_message_id: string;
  answer: string;
  answer_status: 'answered' | 'insufficient_context' | 'needs_clarification' | 'error';
  as_of?: string | null;
  model_name?: string | null;
  response_time_ms: number;
  sources: Citation[];
}

export interface MessageHistoryItem {
  message_id: string;
  role: 'user' | 'assistant';
  content: string;
  answer_status?: string | null;
  created_at: string;
  sources: Citation[];
  rating?: number | null;
  as_of?: string | null;
}

export interface StatisticsOverview {
  days: number;
  from_utc: string;
  questions: number;
  assistant_responses: number;
  answered: number;
  insufficient_context: number;
  needs_clarification: number;
  errors: number;
  other_statuses: number;
  average_response_time_ms?: number | null;
  legacy_unlinked_responses: number;
}

export interface FeedbackOverview {
  days?: number | null;
  from_utc?: string | null;
  rated_answers: number;
  average_rating?: number | null;
  rating_distribution: Record<string, number>;
  low_rating_max: number;
  low_rated_count: number;
  commented_feedback: number;
}

export interface PublicationPreview {
  document_id: string;
  title: string;
  source_url: string;
  version_no: number;
  replaces_document_id?: string | null;
  status: string;
  scope_type: string;
  is_active: boolean;
  readiness: {
    job_id?: string | null;
    chunks: number;
    embeddings: number;
    blocking_reasons: string[];
  };
  sample_chunks: { chunk_index: number; content: string }[];
  attachment?: { url: string; name: string } | null;
  note: string;
}

export interface PublicationHistoryResponse {
  items: {
    action: string;
    reviewer_note: string;
    scope_type?: string | null;
    approved_by: string;
    previous_document_id?: string | null;
    created_at: string;
  }[];
}
