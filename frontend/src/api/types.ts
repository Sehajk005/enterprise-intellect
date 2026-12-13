/** Wire types mirroring backend/app/schemas/auth.py and schemas/common.py. */
export interface TokenOut {
  access_token: string;
  expires_in: number;
}

export type Role = "user" | "admin";

export interface Me {
  id: string;
  email: string;
  role: Role;
  organization_id: string;
  organization_name: string;
  passkey_set: boolean;
  must_change_password: boolean;
}

export interface ErrorEnvelope {
  error: {
    code: string;
    message: string;
    request_id: string;
    details: Record<string, unknown>;
  };
}

export interface LoginIn {
  email: string;
  password: string;
}

export interface SignupIn {
  invite_code: string;
  email: string;
  password: string;
  password_confirm: string;
}

export interface SignupOut {
  id: string;
  email: string;
  role: Role;
}

export interface PasskeyIn {
  passkey: string;
}

export interface InviteIn {
  expires_in_days: number;
}

export interface InviteOut {
  code: string;
  expires_at: string;
}

export interface AdminTokenOut {
  admin_token: string;
  expires_in: number;
}

export type DocumentStatus = "pending" | "processing" | "ready" | "failed";
export type KbCategory = "HR" | "IT" | "Finance" | "Legal" | "General";

/** Mirrors backend/app/schemas/documents.py DocumentOut (never a hash, path or owner id). */
export interface DocumentOut {
  id: string;
  filename: string;
  scope: "kb" | "personal";
  status: DocumentStatus;
  error_message: string | null;
  category: string | null;
  effective_date: string | null;
  version: number;
  page_count: number | null;
  uploaded_by_email: string | null;
  chat_id: string | null;
  created_at: string;
}

export interface SummaryOut {
  summary: string;
  cached: boolean;
  prompt_version: string;
}
export interface KeyPoint {
  point: string;
  page: number | null;
  section: string | null;
}
export interface KeyPointsOut {
  points: KeyPoint[];
  cached: boolean;
  prompt_version: string;
}
/** GET /documents/{id}; the cache fields are optional because retry writes a plain DocumentOut. */
export interface DocumentDetailOut extends DocumentOut {
  summary?: SummaryOut | null;
  key_points?: KeyPointsOut | null;
}

export interface DocumentListOut {
  items: DocumentOut[];
  total: number;
  page: number;
  page_size: number;
}

export interface AdminUploadInput {
  file: File;
  category: KbCategory;
  /** "YYYY-MM-DD" from <input type="date">; omitted when empty. */
  effectiveDate?: string;
  /** Set only on a re-send from the duplicate dialog. */
  onConflict?: OnConflict;
  /** Used only with onConflict "keep_both". */
  newFilename?: string;
  /** Name the file part is sent under. Set only by a row Replace: the server matches Replace by name. */
  filename?: string;
}

export type OnConflict = "replace" | "keep_both";
export type DuplicateAction = "replace" | "keep_both" | "cancel";

/** Mirrors backend/app/schemas/documents.py DuplicateConflict (409 details). */
export interface DuplicateConflict {
  kind: "duplicate_name" | "duplicate_identical";
  existing: DocumentOut;
  allowed_actions: DuplicateAction[];
  suggested_filename: string | null;
}

export interface AdminDocumentFilters {
  q?: string;
  category?: KbCategory;
  status?: DocumentStatus;
  page: number;
}

export type ChatMode = "kb" | "upload";

/** Mirrors backend/app/schemas/chats.py ChatSummaryOut. */
export interface ChatSummary {
  id: string;
  mode: ChatMode;
  title: string;
  document_id: string | null;
  document_status: string | null;
  updated_at: string; // ISO 8601
}

/** Mirrors backend/app/schemas/common.py Citation. */
export interface Citation {
  document_id: string;
  filename: string;
  page: number | null;
  section: string | null;
  chunk_index: number;
  score: number;
}

export type MessageStatus = "complete" | "not_found" | "error";

/** Mirrors backend/app/schemas/chats.py MessageOut. */
export interface MessageOut {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: MessageStatus;
  citations: Citation[];
  created_at: string;
}

/** Mirrors backend/app/schemas/chats.py ChatDetailOut. */
export interface ChatDetail extends ChatSummary {
  messages: MessageOut[];
}

/** One parsed SSE event of POST /chats/{id}/messages (Backend Schema §7). */
export type ChatStreamEvent =
  | { type: "meta"; message_id: string; rewritten_query: string | null }
  | { type: "token"; text: string }
  | { type: "done"; message: MessageOut }
  | { type: "error"; code: string; message: string };

export interface PersonalUploadInput {
  file: File;
  /** Set only on a re-send from the duplicate dialog. */
  onConflict?: OnConflict;
  /** Used only with onConflict "keep_both". */
  newFilename?: string;
}
