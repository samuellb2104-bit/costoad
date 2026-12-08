export interface DocumentUploadResponse {
  id: string;
  status: string;
  original_filename: string;
  storage_path: string;
  company_id: string;
}

export interface DocumentListItem {
  id: string;
  original_filename: string;
  status: string;
  document_type: string | null;
  vendor_id: string | null;
  expense_category_id: string | null;
  confidence_score: number | null;
  total_amount: number | null;
  currency: string | null;
  document_date: string | null;
  created_at: string;
  amount_warnings: string[];
}

export interface DocumentClassifyResponse extends DocumentListItem {
  // Other documents of the same vendor that had no category and received this one.
  category_propagated_count: number;
}

export interface DocumentListResponse {
  items: DocumentListItem[];
  total: number;
}

export interface DocumentBatchExtractResponse {
  batch_id: string | null;
  submitted_document_ids: string[];
  skipped_document_ids: string[];
}

export interface DocumentExtractionRead {
  id: string;
  document_id: string;
  extraction_method: string;
  provider_name: string | null;
  raw_text: string | null;
  extracted_data: Record<string, unknown>;
  confidence_score: number | null;
  is_final: boolean;
}

export interface VendorRead {
  id: string;
  company_id: string;
  name: string;
  tax_id: string | null;
  document_count: number;
}

export interface ExpenseCategoryRead {
  id: string;
  company_id: string;
  name: string;
}

export interface ExpenseSummaryRow {
  document_id: string;
  document_date: string | null;
  vendor_id: string | null;
  vendor_name: string | null;
  expense_category_id: string | null;
  expense_category_name: string | null;
  currency: string | null;
  total_amount: number | null;
  tax_amount: number | null;
}

export interface ExpenseCategoryTotal {
  expense_category_id: string | null;
  expense_category_name: string;
  total_amount: number;
  document_count: number;
}

export interface VendorTotal {
  vendor_id: string | null;
  vendor_name: string;
  total_amount: number;
  document_count: number;
}

export interface DuplicateDocument {
  id: string;
  original_filename: string;
  document_type: string | null;
  status: string;
  vendor_id: string | null;
  vendor_name: string | null;
  total_amount: number;
  currency: string | null;
  document_date: string | null;
  created_at: string;
}

export interface DuplicateGroup {
  confidence: "alta" | "media" | "baja";
  reasons: string[];
  total_amount: number;
  currency: string | null;
  possible_overcount: number;
  documents: DuplicateDocument[];
}

export interface DuplicateReviewResponse {
  groups: DuplicateGroup[];
  scanned_document_count: number;
  date_window_days: number;
}

export interface ExpenseSummaryResponse {
  rows: ExpenseSummaryRow[];
  totals_by_category: ExpenseCategoryTotal[];
  totals_by_vendor: VendorTotal[];
  grand_total: number;
  document_count: number;
}

export interface MeRead {
  user_id: string;
  email: string;
  full_name: string;
  member_role: string;
  company_name: string;
  can_manage_team: boolean;
}

export type MemberRole = "member" | "owner";

export interface TeamMemberRead {
  user_id: string;
  email: string;
  full_name: string;
  member_role: string;
  status: "active" | "pending" | "unknown";
  invited_at: string | null;
  last_sign_in_at: string | null;
  is_current_user: boolean;
}
