export type Status =
  "answered" | "blank" | "missing" | "ambiguous" | "illegible" | "crossed_out";
export interface MathInput {
  name: string;
  value: string;
  question_id?: string | null;
  answer_label?: string | null;
}
export interface MathCheck {
  mode: "value" | "method" | "calculation";
  answer_label?: string | null;
  expected_value?: string | null;
  expressions: string[];
  inputs: MathInput[];
  abs_tol: string;
  rel_tol: string;
  units?: string | null;
}
export interface Criterion {
  math_check?: MathCheck | null;
  id: string;
  description: string;
  max_points: string;
  increment?: string;
}
export interface Question {
  id: string;
  type: string;
  prompt?: string;
  reference_answer?: string | null;
  depends_on?: string[];
  policy?: {
    show_work: boolean;
    follow_through: boolean;
    alternative_methods: boolean;
    require_units: boolean;
  };
  max_points: string;
  criteria: Criterion[];
  expected?: {
    choice?: string;
    value?: string;
    abs_tol?: string;
    rel_tol?: string;
  };
}
export interface Rubric {
  source?: {
    document_id: string;
    ai_request_id?: string | null;
    gap_resolutions?: Record<string, string>;
    sha256: string;
    reviewed: boolean;
    references: (SourceRange & { question_id: string })[];
  } | null;
  schema_version?: string;
  max_points: string;
  questions: Question[];
  unresolved_flags?: string[];
}
export interface RubricVersion {
  id: string;
  revision: number;
  version_no: number;
  state: string;
  rubric: Rubric;
}
export interface Course {
  revision?: number;
  id: string;
  title: string;
}
export interface Submission {
  grading_run_id?: string | null;
  id: string;
  pseudonym: string;
  status: string;
  revision: number;
  rubric_version_id: string;
}
export interface Assignment {
  kind?: "assignment" | "exam";
  revision?: number;
  visual_grading_supported?: boolean;
  automatic_grading_supported?: boolean;
  id: string;
  title: string;
  status: string;
  max_points: string;
  course_id: string;
  budget_limit_usd: string;
  run_budget_limit_usd?: string;
  live_grading_enabled?: boolean;
  math_verification_supported?: boolean;
  batch_intake_supported?: boolean;
  background_grading_supported?: boolean;
  local_backup_supported?: boolean;
  recovery_read_only?: boolean;
  recovery_copy_id?: string | null;
  grading_worker_enabled?: boolean;
  intake_worker_enabled?: boolean;
  max_upload_bytes?: number;
  intake_max_batch_bytes?: number;
  openai_model?: string;
}
export interface AutomaticExam {
  label_revision?: number;
  total?: string | null;
  provisional_points?: string | null;
  max_points?: string;
  unresolved_maximum?: string;
  grading_style?: "normal" | "lenient";
  routing_policy?: "legacy" | "selective-v1" | "selective-v2";
  id: string;
  document_id: string;
  pseudonym: string;
  status: string;
  submission_id: string | null;
  run_id: string | null;
  error_code: string | null;
  spend_cap_usd: string;
  known_cost_usd: string;
  held_cost_usd: string;
}
export interface Detail extends Assignment {
  rubrics: RubricVersion[];
  submissions: Submission[];
}
export interface Answer {
  question_id: string;
  status: Status;
  text: string;
}
export interface Fixtures {
  rubric: Rubric;
  submission: { pseudonym: string; answers: Answer[] };
}
export interface Score {
  evaluation_status?: string;
  description?: string;
  maximum_marks?: string;
  assessment?: {
    manual_override?: boolean;
    subquestion_id: string | null;
    observed_status: Status;
    observed_answer: string | null;
    observed_working: string[];
    alternative_readings: string[];
    inferred_interpretation: string | null;
    expected_answer: string | null;
    recognition: string;
    structure: string;
    grading: string;
    requires_review: boolean;
    flags: string[];
  } | null;
  id: string;
  points: string | null;
  reason: string;
  evidence: {
    file_id: string;
    sha256: string;
    page: number;
    excerpt?: string;
    source_image_id?: string | null;
    image_sha256?: string | null;
    quote_verified?: boolean | null;
  }[];
}
export interface QuestionGrade {
  coding?: {
    language: string;
    execution: string;
    syntax?: { line: number | null; message: string } | null;
    tests: {
      criterion_id: string;
      passed: number;
      total: number;
      status: string;
      outcomes: { status: string }[];
    }[];
  };
  routing_policy?: "legacy" | "selective-v1" | "selective-v2";
  approved_context?: Question;
  grading_strategy?: string;
  resolved_points?: string;
  unresolved_maximum?: string;
  question_id: string;
  max_points: string;
  answer_text: string;
  answer_status: Status;
  source?: {
    preparation?: Preparation;
    original_references?: OriginalReference[];
    kind?: string;
    document_id?: string;
    page_count?: number;
    references?: SourceReference[];
    flags?: string[];
    transcriptions?: {
      id: string;
      status: string;
      reason: string;
      ai_request_id: string | null;
    }[];
  };
  state: string;
  points: string | null;
  criteria: Score[];
  review: { id: string; revision: number; reason: string } | null;
  attempts: {
    id: string;
    provider: string;
    model: string;
    result: {
      criteria: Score[];
      math_verification?: MathVerification[];
      provider_proposal?: Score[] | null;
    };
  }[];
}
export interface Grades extends Submission {
  grading_style?: "normal" | "lenient";
  routing_policy?: "legacy" | "selective-v1" | "selective-v2";
  cost?: {
    by_model?: {
      model: string;
      known_cost_usd: string;
      held_cost_usd: string;
      calls: number;
    }[];
    known_cost_usd: string;
    held_cost_usd: string;
    cost_basis: string;
    shared_rubric_setup_included: boolean;
  };
  assignment_id?: string;
  visual_grading_enabled?: boolean;
  provisional_points?: string;
  resolved_maximum?: string;
  unresolved_maximum?: string;
  grading_readiness?: {
    reason: string;
    readable_answers: number;
    document_id: string;
    prepared_document_id: string | null;
    can_prepare: boolean;
  } | null;
  questions: QuestionGrade[];
  total: string | null;
  max_points: string;
  run_id: string | null;
  simulated: boolean;
}
export interface Run {
  mode?: string;
  id: string;
  status: string;
  actual_cost_usd: string | null;
  cost_basis?: string;
  reserved_cost_usd?: string;
  unreconciled_calls?: number;
  simulated: boolean;
}

export interface SourceRange {
  page: number;
  start: number;
  end: number;
}
export interface SourceReference {
  page: number;
  text_start: number;
  text_end: number;
  bbox: [number, number, number, number] | null;
  excerpt: string;
}
export interface PDFPage {
  number: number;
  width: number;
  height: number;
  rotation: number;
  text: string;
  flags: string[];
  lines: { start: number; end: number; text: string; bbox: number[] }[];
}
export interface MappedAnswer {
  question_id: string;
  status: Status;
  ranges: SourceRange[];
  transcription_ids?: string[];
}
export interface PreparedPage {
  document_id: string;
  page: number;
  rotation: 0 | 90 | 180 | 270;
}
export interface OriginalPage extends PreparedPage {
  file_id: string;
  sha256: string;
  mime: string;
}
export interface Preparation {
  pages: OriginalPage[];
}
export interface OriginalReference extends OriginalPage {
  bbox: BoundingBox | null;
  excerpt: string;
}
export interface PDFDocument {
  answer_revision_of?: string | null;
  recognition_job?: RecognitionJob | null;
  checked_readings?: ConfirmedTranscription[];
  reading_suggestions?: TranscriptionRequest[];
  reading_failures?: {
    id: string;
    question_id: string;
    page: number;
    error_code: string | null;
  }[];
  identical_read_upload?: {
    document_id: string;
    reading_count: number;
    additional_answers?: { question_id: string; page: number }[];
  } | null;
  preparation?: Preparation | null;
  source_mime?: string;
  transcription_supported?: boolean;
  vision_enabled?: boolean;
  vision_model?: string;
  transcription_request_limit_usd?: string;
  id: string;
  revision: number;
  state: string;
  sha256: string;
  rubric_version_id: string;
  extraction: { pages: PDFPage[]; flags: string[] };
  mapping_flags: string[];
  suggested_answers: MappedAnswer[];
  questions: { id: string; max_points: string }[];
  submission_id: string | null;
}

export interface RecognitionJob {
  id: string;
  document_id: string;
  status: "QUEUED" | "PROCESSING" | "REVIEW_REQUIRED" | "FAILED" | "CANCELLED";
  revision: number;
  spend_cap_usd: string;
  known_cost_usd: string;
  held_cost_usd: string;
  budget_used_usd: string;
  provider_call_count: number;
  error_code: string | null;
  progress: {
    completed_pages: number;
    page_count: number;
    page_index: number;
    phase: "layout" | "read";
    tier: number;
    flags: { page: number; code: string; question_id?: string }[];
  };
}

async function checked(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<Response> {
  const response = await fetch(`/api/v1${path}`, {
    method,
    headers:
      body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return requireSuccess(response);
}

async function requireSuccess(response: Response): Promise<Response> {
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    const detail = error?.detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail
              .map(
                (d: { loc: (string | number)[]; msg: string }) =>
                  `${d.loc.slice(1).join(".")}: ${d.msg}`,
              )
              .join("; ")
          : `Request failed (${response.status})`,
    );
  }
  return response;
}

export const DOCX_MIME =
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document";

export const api = {
  approvedCSV: async (assignmentId: string): Promise<Blob> =>
    (
      await checked(`/assignments/${assignmentId}/approved-grades.csv`, "GET")
    ).blob(),
  uploadRubric: async (
    path: string,
    file: File,
    token: string,
  ): Promise<RubricImport> => {
    const response = await requireSuccess(
      await fetch(`/api/v1${path}`, {
        method: "POST",
        headers: {
          "Content-Type":
            /\.txt$/i.test(file.name) || file.type === "text/plain"
              ? "text/plain"
              : "application/pdf",
          "Idempotency-Key": token,
        },
        body: file,
      }),
    );
    return response.json();
  },
  uploadBackup: async (file: File, token: string): Promise<LocalBackup> => {
    const response = await requireSuccess(
      await fetch("/api/v1/local-backups/import", {
        method: "POST",
        headers: {
          "Content-Type": "application/zip",
          "Idempotency-Key": token,
        },
        body: file,
      }),
    );
    return response.json();
  },
  uploadDocument: async (
    path: string,
    file: File,
    token: string,
  ): Promise<PDFDocument> => {
    const mime =
      file.type ||
      (/\.docx$/i.test(file.name)
        ? DOCX_MIME
        : /\.png$/i.test(file.name)
          ? "image/png"
          : /\.jpe?g$/i.test(file.name)
            ? "image/jpeg"
            : "application/pdf");
    const response = await requireSuccess(
      await fetch(`/api/v1${path}`, {
        method: "POST",
        headers: { "Content-Type": mime, "Idempotency-Key": token },
        body: file,
      }),
    );
    return response.json();
  },
  uploadPDF: async <T = PDFDocument>(
    path: string,
    file: File,
    token: string,
  ): Promise<T> => {
    const response = await requireSuccess(
      await fetch(`/api/v1${path}`, {
        method: "POST",
        headers: {
          "Content-Type": "application/pdf",
          "Idempotency-Key": token,
        },
        body: file,
      }),
    );
    return response.json();
  },
  json: async <T>(path: string, method = "GET", body?: unknown): Promise<T> =>
    (await checked(path, method, body)).json(),
  csv: async (path: string, body: unknown): Promise<Blob> =>
    (await checked(path, "POST", body)).blob(),
};

export const key = () => crypto.randomUUID();
export const readable = (value: string) =>
  value.toLowerCase().replaceAll("_", " ");

export interface RubricImport {
  current_proposal?: RubricImport["proposal"];
  source_mime?: string;
  ai_enabled?: boolean;
  ai_model?: string;
  ai_request_limit_usd?: string;
  id: string;
  sha256: string;
  extraction: { pages: PDFPage[]; flags: string[] };
  proposal: {
    rubric: Rubric | null;
    references: (SourceRange & { question_id: string })[];
    flags: string[];
    review_notes: string[];
  };
}

export interface RubricAIProposal {
  draft: Rubric;
  references: (SourceRange & { question_id: string })[];
  citations: (SourceRange & {
    question_id: string;
    criterion_id: string | null;
    quote: string;
  })[];
  gaps: { id: string; question_id: string | null; description: string }[];
  pages: { source_id: string; disposition: string }[];
  review_notes: string[];
}
export interface RubricAIRequest {
  id: string;
  import_id: string;
  model: string;
  status: string;
  proposal: RubricAIProposal | null;
  error_code: string | null;
  actual_cost_usd: string | null;
  reserved_cost_usd: string;
  unreconciled_calls: number;
}

export type BoundingBox = [number, number, number, number];
export interface ConfirmedTranscription {
  id: string;
  document_id: string;
  question_id: string;
  page: number;
  bbox: BoundingBox;
  text: string;
  status: Status;
  ai_request_id: string | null;
  reason: string;
}
export interface TranscriptionRequest {
  id: string;
  document_id: string;
  question_id: string;
  page: number;
  bbox: BoundingBox;
  model: string;
  status: string;
  error_code: string | null;
  actual_cost_usd: string | null;
  reserved_cost_usd: string;
  proposal: {
    text: string;
    status: Status;
    notes: string;
    uncertainties: { quote: string; description: string }[];
    flags: string[];
  } | null;
}

export interface MathVerification {
  criterion_id: string;
  mode: string;
  outcome: "pass" | "fail" | "review";
  observed: string | null;
  expected: string | null;
  expression: string | null;
  reason: string;
  route: "reference" | "follow_through";
  inputs: {
    name: string;
    value: string;
    question_id: string | null;
    evidence: Score["evidence"];
  }[];
  evidence: Score["evidence"];
}

export interface IntakeJob {
  id: string;
  client_key: string;
  display_name: string;
  pseudonym: string;
  expected_size: number;
  revision: number;
  status: string;
  stage: string;
  review_stage: string;
  document_id: string | null;
  submission_id: string | null;
  attempt_count: number;
  error_code: string | null;
  error_message: string | null;
  attempts?: {
    number: number;
    status: string;
    error_code: string | null;
    created_at: string;
    finished_at: string | null;
  }[];
}
export interface IntakeBatch {
  id: string;
  rubric_version_id: string;
  status: string;
  counts: Record<string, number>;
  jobs: IntakeJob[];
  extraction_finished: number;
  worker_enabled: boolean;
}

export interface GradingJob {
  id: string;
  submission_id: string;
  pseudonym: string;
  revision: number;
  status: string;
  submission_status: string;
  attempt_count: number;
  recovery_count: number;
  error_code: string | null;
  error_message: string | null;
  attempts?: {
    number: number;
    status: string;
    error_code: string | null;
    created_at: string;
    finished_at: string | null;
  }[];
}
export interface BackgroundRun extends Run {
  revision: number;
  mode: "background_offline";
  submission_ids: string[];
  jobs: GradingJob[];
  counts: Record<string, number>;
  finished: number;
  worker_enabled: boolean;
}

export interface LocalBackup {
  id: string;
  kind: "created" | "imported" | "recovery_copy";
  status: "READY" | "FAILED" | "PREPARING";
  created_at: string;
  snapshot_at?: string;
  schema_revision?: string;
  row_counts?: Record<string, number>;
  file_count?: number;
  file_bytes?: number;
  size_bytes?: number;
  preview_command?: string;
}
export interface BackupCatalog {
  backups: LocalBackup[];
  copies: LocalBackup[];
  max_archive_bytes: number;
}
