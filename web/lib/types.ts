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

export interface ChatMessage {
  id: string;
  position: number;
  role: string;
  content: string;
  model_name: string | null;
  stopped: boolean;
  citations: HistoryCitation[];
  created_at: string;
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
