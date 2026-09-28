export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
  has_next: boolean;
  has_previous: boolean;
}

export interface Notebook {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
  updated_at: string;
}

/** A row of `GET /notebooks`, which is ordered by `last_active_at`: the newest chat
 *  activity in the notebook, or its creation time if it has no chat yet. */
export interface NotebookListItem extends Notebook {
  last_active_at: string;
}

export interface NotebookCreate {
  name: string;
  description?: string | null;
}

export type SourceStatus = "pending" | "processing" | "processed" | "failed";

export interface Source {
  id: string;
  notebook_id: string;
  content_hash: string;
  file_size_bytes: number;
  filename: string;
  // A web page's own title, recorded at fetch time; null for uploads and before the fetch.
  title?: string | null;
  source_type: string;
  status: SourceStatus;
  error_message: string | null;
  chunk_count: number;
  created_at: string;
  updated_at: string;
}

export interface IngestStatusPayload {
  notebook_id: string;
  sources: { id: string; status: SourceStatus; chunk_count: number; error_message: string | null; updated_at: string }[];
  counts: Record<SourceStatus, number>;
  in_progress: boolean;
}

export interface ChatSession {
  id: string;
  notebook_id: string;
  title: string | null;
  created_at: string;
  updated_at: string;
}

export interface HistoryCitation {
  ordinal: number;
  claim: string;
  confidence: number;
  verified: boolean;
  chunks: { chunk_id: string; source_id: string | null }[];
}

/** One attempt at a question — or, on a user turn, one edit of it (D41) — as the
 *  `‹ 2 / 3 ›` switcher needs it. Text is not carried: switching variant switches
 *  branch, so the transcript is refetched. */
export interface AnswerVariant {
  id: string;
  variant_index: number;
}

export interface ChatMessage {
  /** The answer's id on an assistant turn — what a retry and a variant switch name.
   *  The question's id on a user turn — what an edit and an edit switch name. */
  id: string;
  /** How deep in the conversation this turn sits. For display only: two branches
   *  both have a depth 3, so it is not an ordering key. The server returns the
   *  active branch already in order. */
  depth: number;
  role: string;
  content: string;
  model_name: string | null;
  stopped: boolean;
  citations: HistoryCitation[];
  created_at: string;
  // Answer attempts on an assistant turn, edits of the question on a user turn.
  variant_index?: number | null;
  variants?: AnswerVariant[];
  // Assistant turns only: the follow-up questions generated after this answer.
  suggested_questions?: string[];
  // Assistant turns only: the agent's tool calls, as their `tool` events left them.
  tool_calls?: ToolCall[];
}

/** GET /notebooks/{id}/starter-questions. `pending`: the worker is regenerating
 *  them (the questions are the previous set, possibly empty) — worth polling. */
export interface StarterQuestions {
  questions: string[];
  status: "ready" | "pending" | "off";
}

export interface AskResponse {
  thread_id: string;
  session_id: string;
}

// GET /notebooks/{id}/chunks — the passage behind a citation's chunk id.
export interface ChunkView {
  chunk_id: string;
  source_id: string;
  source_type: string;
  chunk_index: number;
  text: string;
  section_path: string[];
  page_number: number | null;
  url: string | null;
}

// GET /notebooks/{id}/usage and GET /me/usage. `cost_usd` is a string on the
// wire (NUMERIC in the ledger); parse it only to display or to compare.
export interface UsageFigures {
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: string;
  unpriced_calls: number;
}

export interface UsageWindow {
  since: string;
  until: string;
}

export interface OperationUsage extends UsageFigures {
  operation: string;
}

export interface NotebookUsageReport {
  notebook_id: string;
  window: UsageWindow;
  totals: UsageFigures;
  by_operation: OperationUsage[];
  // session_id null = chats since deleted, or calls made outside a chat
  by_session: (UsageFigures & { session_id: string | null; title: string | null })[];
}

export interface AccountUsageReport {
  window: UsageWindow;
  totals: UsageFigures;
  // notebook_id null = every notebook since deleted, in one bucket
  by_notebook: (UsageFigures & { notebook_id: string | null; name: string | null })[];
  by_operation: OperationUsage[];
}

// GET /me — who the current token is, read from `users` (role is never taken
// from the token itself, D17).
export interface Me {
  id: string;
  email: string;
  display_name: string | null;
  role: "user" | "admin";
  is_active: boolean;
}

// ── /admin/* ──────────────────────────────────────────────────────────────────

export interface UserRef {
  id: string;
  email: string;
}

export interface AdminUser {
  id: string;
  email: string;
  display_name: string | null;
  role: "user" | "admin";
  is_active: boolean;
  created_at: string;
  last_seen_at: string | null;
  notebook_count: number;
  cost_usd: string; // all time
}

export interface AdminNotebook {
  id: string;
  name: string;
  description: string | null;
  created_at: string;
  updated_at: string;
  owner: UserRef;
  source_count: number;
}

export type AdminGroupBy = "user" | "model" | "operation";

export interface AdminUsageReport {
  window: UsageWindow;
  group_by: AdminGroupBy;
  totals: UsageFigures;
  // key null under group_by=user = deleted accounts and calls no account made (eval, CLI)
  groups: (UsageFigures & { key: string | null; label: string | null })[];
}

export type AuditTarget = "user" | "notebook" | "source" | "chat_session";

export interface AdminAction {
  id: string;
  admin: UserRef;
  action: string;
  target_type: AuditTarget;
  target_id: string;
  target_owner: UserRef | null;
  detail: Record<string, unknown> | null;
  created_at: string;
}

export interface AuditLog {
  total: number;
  actions: AdminAction[];
}

// One agent tool call, merged from its `tool` events by `id`: `running` first
// (possibly twice — the second adds `input`), then `done` or `error` with `output`.
export interface ToolCall {
  id: string;
  name: string;
  // `stopped` only in history: the answer ended while the call was running.
  state: "running" | "done" | "error" | "stopped";
  input?: Record<string, unknown>;
  output?: {
    hits?: number;
    sources?: { index: number; source_id: string; chunk_id: string; text: string }[];
    text?: string;
  };
}
