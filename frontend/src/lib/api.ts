import { useAuth } from "./auth";

const BASE = "/api";

// ---- types (mirror the backend schemas) ----
export type PiiMode = "OFF" | "TRANSCRIPT" | "TRANSCRIPT_AND_RECORDING";
export interface Portfolio {
  id: string;
  name: string;
  created_at: string;
  my_role: string | null; // caller's role here: ADMIN / SUPERVISOR / AGENT
  /** Admin-set redaction level. Applies to calls processed after it is changed. */
  pii_mode: PiiMode;
  /** false = the process makes no transcript; the AI audits from the recording. Which
   *  models a process uses is admin-only (getProcessSettings). */
  transcribes: boolean;
}
export interface ProcessingChoice {
  value: string;
  label: string;
  description: string;
  default: boolean;
  /** AI models only: the intelligence levels this model offers. */
  thinking_levels?: string[] | null;
}
export interface ProcessingChoices {
  transcription: ProcessingChoice[];
  ai_models: ProcessingChoice[];
  thinking_levels: ProcessingChoice[];
}
export interface PortfolioSettings {
  pii_mode?: PiiMode;
  transcription_model?: string;
  ai_model?: string;
  thinking_level?: string;
}
/** A process's settings and the choices: the admin Settings page, the one place model
 *  names are shown. */
export interface ProcessSettings {
  portfolio_id: string;
  name: string;
  pii_mode: PiiMode;
  transcription_model: string;
  ai_model: string;
  thinking_level: string;
  choices: ProcessingChoices;
}
/** The transcription choice meaning "no transcript: the AI audits the recording directly". */
export const NO_TRANSCRIPTION = "none";
export interface Agent {
  id: string;
  portfolio_id: string;
  name: string;
  external_ref: string | null;
  created_at: string;
}
export interface Call {
  id: string;
  agent_id: string;
  /** Uploader's file name. null for calls registered before it was captured — show the id. */
  original_filename: string | null;
  duration_sec: number | null;
  batch_id: string | null;
  status: string | null;
  last_error: string | null;
  report_id: string | null;
  option: string | null;
  created_at: string;
  completed_at: string | null;
  /** The short QA audit, when the call was scored against a scorecard. */
  has_audit: boolean;
  audit_score: number | null;
  audit_passed: boolean | null;
  audit_hrd_failed: number | null;
  audit_hrd_total: number | null;
  /** Recording + transcript removed by retention (results are kept). */
  media_purged: boolean;
}
export interface ReportItem {
  id: string;
  checklist_item_id: string;
  section: string;
  text: string;
  answer: "PASS" | "FAIL" | "NA" | null;
  raw_answer: string | null;
  options: string[] | null;
  answer_type: string | null;
  is_subjective: boolean;
  confidence: number | null;
  evidence_quote: string | null;
  evidence_offset_sec: number | null;
  comment: string | null;
  decided_by: string | null;
  needs_human_review: boolean;
  user_note: string | null;
}
export interface ReportObjection {
  text: string;
  category: string | null;
  cleared: boolean;
}
export interface Report {
  id: string;
  call_id: string;
  /** The recording this report came from. null for calls predating filename capture. */
  original_filename: string | null;
  checklist_id: string | null;
  option: string | null;
  agent_name: string | null;
  flagged_for_review: boolean;
  flag_reason: string | null;
  narrative: Record<string, unknown> | null;
  items: ReportItem[];
  objections: ReportObjection[];
  /** Audited straight from the recording (no transcription): nothing to download. */
  no_transcript?: boolean;
}
export interface PresignItem {
  filename: string;
  key: string;
  upload_url: string;
}
export interface PresignResponse {
  bucket: string;
  expires_in: number;
  uploads: PresignItem[];
}
export interface ChecklistItemModel {
  id?: string;
  section: string;
  text: string;
  answer_type: "PASS_FAIL" | "PASS_FAIL_NA" | "CHOICE" | "TEXT";
  options: string[] | null;
  is_subjective: boolean;
  risk: "NORMAL" | "ELEVATED" | "CRITICAL";
  guidance: string | null;
  rubric_slice?: string | null;
  sort_order?: number;
}
export interface ChecklistSummary {
  id: string;
  name: string;
  is_default: boolean;
  version: number;
  status: string;
  updated_at: string | null;
}
export interface KbDocument {
  id: string;
  filename: string | null;
  page_count: number | null;
  sha256: string;
  created_at: string;
  /** "PDF", "Word", "Excel", ... — null for a type the AI cannot read. */
  kind: string | null;
  /** false = added before upload checks existed and of a type the AI can't read: left out
   *  of every request until it is replaced. */
  ai_readable: boolean;
}
/** Per-file outcome of a knowledge-base upload. */
export interface KbUploadResult {
  added: KbDocument[];
  rejected: { filename: string; reason: string }[];
  warnings: string[];
}
export interface ActivityEntry {
  actor: string;
  action: string;
}
export interface ObjectionLogEntry {
  call_id: string;
  created_at: string;
  text: string;
  agent: string | null;
  cleared: boolean;
  original_filename: string | null;
}
export interface TranscriptLogEntry {
  call_id: string;
  agent_name: string | null;
  created_at: string;
  original_filename: string | null;
  duration_sec: number | null;
}
export interface TranscriptTurn {
  /** Diarization label ("A", "B"). */
  speaker: string;
  /** "Agent" / "Customer" when known, otherwise "Speaker A". */
  role: string;
  is_agent: boolean;
  start_sec: number;
  end_sec: number;
  text: string;
}
export interface CallTranscript {
  call_id: string;
  original_filename: string | null;
  agent_name: string | null;
  uploaded_at: string;
  duration_sec: number | null;
  speakers_named: boolean;
  turns: TranscriptTurn[];
}
export interface PortfolioUser {
  id: string;
  email: string;
  name: string;
  role: string;
}
export interface LifecycleEntry {
  call_id: string;
  batch_id: string | null;
  option: string | null;
  folder: string | null;
  state: string | null;
  attempts: number;
  uploaded_at: string | null;
  report_at: string | null;
}
export interface LifecycleStep {
  step: string;
  ok: boolean;
  at?: string | null;
  detail?: string;
}
export interface LifecycleError {
  stage: string;
  attempt: number;
  fatal: boolean;
  error_class: string;
  message: string | null;
  traceback: string | null;
  at: string;
}
export interface LifecycleDetail {
  call_id: string;
  portfolio_id: string;
  batch_id: string | null;
  folder: string | null;
  agent_name: string | null;
  option: string;
  state: string | null;
  attempts: number;
  last_error: string | null;
  agents: string[];
  steps: LifecycleStep[];
  errors: LifecycleError[];
}
export interface AgentSnapshot {
  agent: string;
  calls: number;
  passes: number;
  fails: number;
  critical_fails: number;
  calls_fail_gt_pass: number;
  worst_report_id: string | null;
}
export interface FailedItem {
  text: string;
  section: string;
  risk: string;
  agents_failed: number;
  calls_failed: number;
}
export interface WorstCall {
  call_id: string;
  report_id: string;
  agent: string;
  fails: number;
  critical: number;
  flagged: boolean;
  needs_review: boolean;
}
export interface ChecklistSummary {
  total_calls: number;
  agents: number;
  clean: number;
  need_review: number;
  critical_fails: number;
  failed_processing: number;
  missing_agent_name: number;
  per_agent: AgentSnapshot[];
  top_failed_items: FailedItem[];
  worst_calls: WorstCall[];
}
export interface AgentPrompt {
  id: string;
  agent: string;
  portfolio_id: string | null;
  agent_id: string | null;
  name: string;
  content: string;
  in_use: boolean;
  created_at: string;
  updated_at: string;
}
export interface ReportTemplate {
  id: string;
  portfolio_id: string | null;
  agent_id: string | null;
  name: string;
  content: string;
  in_use: boolean;
  created_at: string;
  updated_at: string;
}
export interface OutputSchema {
  id: string;
  agent: string;
  portfolio_id: string | null;
  agent_id: string | null;
  name: string;
  content: Record<string, unknown>;
  in_use: boolean;
  created_at: string;
  updated_at: string;
}
// Binding scope: { } = global, { portfolioId } = portfolio-wide, { portfolioId, agentId } = folder.
export interface Scope {
  portfolioId?: string | null;
  agentId?: string | null;
}
export interface ChecklistDetail extends ChecklistSummary {
  items: ChecklistItemModel[];
}

// ---- QA scorecards, stored audits, dashboard, insights ----
export type Severity = "HRD" | "MRD" | "LRD";
export type ScoringType = "OBJECTIVE" | "SUBJECTIVE";
export type AuditOutcome = "YES" | "NO" | "PARTIAL" | "NA" | "NON_AUDITABLE";
export interface ScorecardItemModel {
  id?: string;
  text: string;
  weight: number;
  severity: Severity;
  scoring: ScoringType;
  /** false = cannot be judged from a recording (CRM notes, dispositions); never scored. */
  auditable: boolean;
  /** false = monitor only: the AI judges it and it is shown, but it is never scored. */
  scored?: boolean;
  guidance: string | null;
}
/** How a call is categorised (Right party, Third party, ...). The AI goes by the description. */
export interface CallTypeModel {
  name: string;
  description: string;
}
/** The call-type filter value for calls that fitted none of the process's types. */
export const NOT_CLASSIFIED = "__none__";
/** A tracked metric: an outcome the AI records on every call. Never scored. */
export interface MetricModel {
  id?: string | null;
  text: string;
  /** What counts as achieved, and when the metric does not apply to a call. */
  guidance: string | null;
  /** The reasons the AI chooses from when it was not achieved ("Other" is always on offer). */
  reasons: string[];
}
export interface ScorecardSummary {
  id: string;
  family_id: string;
  name: string;
  version: number;
  in_use: boolean;
  pass_threshold: number;
  item_count: number;
  total_weight: number;
  hrd_count: number;
  monitor_count: number;
  metric_count: number;
  /** Plain-language notes about the process that the AI reads next to the items. */
  process_brief: string | null;
  /** A call has been scored with this version — the next edit publishes a new version. */
  used: boolean;
  created_at: string;
  updated_at: string;
}
export interface ScorecardDetail extends ScorecardSummary {
  items: ScorecardItemModel[];
  metrics: MetricModel[];
  call_types: CallTypeModel[];
}
export interface ScorecardTemplate {
  key: string;
  name: string;
  group: string;
  pass_threshold: number;
  process_brief: string | null;
  items: ScorecardItemModel[];
  metrics: MetricModel[];
  call_types: CallTypeModel[];
}
export interface ScorecardInput {
  name: string;
  pass_threshold: number;
  process_brief?: string | null;
  items: ScorecardItemModel[];
  metrics?: MetricModel[];
  call_types?: CallTypeModel[];
  in_use?: boolean | null;
}
export interface AuditRow {
  call_id: string;
  agent_id: string;
  agent_name: string | null;
  original_filename: string | null;
  uploaded_at: string;
  audited_at: string;
  duration_sec: number | null;
  option: string | null;
  report_id: string | null;
  media_purged: boolean;
  scorecard_name: string | null;
  scorecard_version: number | null;
  /** null = nothing on the scorecard could be scored for this call. */
  score_pct: number | null;
  passed: boolean | null;
  pass_threshold: number;
  points_awarded: number;
  points_possible: number;
  hrd_total: number;
  hrd_failed: number;
  hrd_fail_pct: number | null;
  call_outcome: string | null;
  executive_summary: string | null;
  objection_count: number;
  /** null = fitted none of the process's call types ("Not classified"). */
  call_type: string | null;
  /** The AI flagged at least one item for a person to confirm. */
  needs_review?: boolean;
}
// Admin: which Gemini service runs the AI steps (Gemini API or Vertex AI, and where).
export type AiBackend = "developer" | "vertex";
export interface AiProviderState {
  backend: AiBackend; // chosen (by an admin, else the server's default)
  location: string;
  in_use: { backend: AiBackend; location: string } | null; // differs when the chosen one has no key
  chosen_by_admin: boolean;
  updated_by: string | null;
  updated_at: string | null;
  available: Record<AiBackend, boolean>; // which services have a key on the server
  vertex_project: string | null;
  locations: string[];
}

export interface AiCosts {
  days: number;
  since: string | null;
  prices_checked: string;
  totals: {
    cost: number;
    call_cost: number;
    transcription_cost: number;
    ai_cost: number;
    other_cost: number;
    saved: number;
    requests: number;
    calls: number;
    audio_minutes: number;
    cost_per_call: number | null;
    transcription_per_call: number | null;
    ai_per_call: number | null;
    cost_per_minute: number | null;
    calls_with_audio_length: number;
    input_tokens: number;
    cached_tokens: number;
    output_tokens: number;
    thinking_tokens: number;
    cache_hit_pct: number | null;
    saved_pct: number | null;
  };
  by_process: {
    portfolio_id: string | null;
    name: string | null;
    calls: number;
    audio_minutes: number;
    cost: number;
    cost_per_call: number | null;
    cost_per_minute: number | null;
    saved: number;
    cache_hit_pct: number | null;
  }[];
  by_step: {
    step: string;
    provider: string;
    requests: number;
    cost: number;
    input_tokens: number;
    cached_tokens: number;
    output_tokens: number;
    thinking_tokens: number;
  }[];
  by_model: { model: string; thinking_level: string | null; requests: number; cost: number }[];
  recent_calls: {
    call_id: string;
    filename: string | null;
    process: string | null;
    processed_at: string;
    audio_minutes: number | null;
    transcription_cost: number;
    ai_cost: number;
    cost: number;
    saved: number;
    cache_hit_pct: number | null;
    ai_model: string | null;
    thinking_level: string | null;
    transcription_model: string | null;
  }[];
}
export interface AuditImprove {
  issue: string;
  instead: string;
}
export interface AuditObjection {
  objection: string;
  category: string;
  handling: "WELL" | "PARTIAL" | "FAILED";
  agent_did: string;
  missing: string;
  rebuttal: string;
  /** Where in the recording it was raised and answered (null on older audits). */
  start_sec?: number | null;
  end_sec?: number | null;
}
export interface AuditItem {
  id: string;
  text: string;
  weight: number;
  severity: Severity;
  scoring: ScoringType;
  auditable: boolean;
  /** false = monitor only (judged, never scored). */
  scored: boolean;
  outcome: AuditOutcome;
  awarded: number;
  possible: number;
  evidence_quote: string | null;
  /** Where the evidence starts and ends in the recording (end is null on older audits). */
  evidence_offset_sec: number | null;
  evidence_end_sec?: number | null;
  /** false = the quote is not word for word in the transcript. */
  quote_verified?: boolean | null;
  reason: string | null;
  /** The AI couldn't reach a confident outcome: a person should confirm it. */
  needs_review?: boolean;
  review_reason?: string | null;
}
/** One tracked metric on one call. Empty list for viewers who may not see insights. */
export interface AuditMetric {
  id: string;
  text: string;
  outcome: AuditOutcome;
  reason_category: string | null;
  reason: string | null;
  evidence_quote: string | null;
  evidence_offset_sec: number | null;
  evidence_end_sec?: number | null;
  quote_verified?: boolean | null;
}
export interface AuditDetail extends AuditRow {
  /** What on the call decided its call type. */
  call_type_reason: string | null;
  did_well: string[];
  improve: AuditImprove[];
  objections: AuditObjection[];
  items: AuditItem[];
  metrics: AuditMetric[];
}
export interface AuditKpis {
  calls: number;
  scored: number;
  avg_score: number | null;
  passed: number;
  pass_rate: number | null;
  hrd_failed_calls: number;
  hrd_failed_items: number;
  hrd_total_items: number;
  hrd_fail_pct: number | null;
}
export interface AgentKpis extends AuditKpis {
  agent_id: string | null;
  agent_name: string | null;
}
export interface TrendPoint extends AuditKpis {
  day: string;
}
export interface CallTypeCount {
  /** null = the calls that fitted no call type. */
  name: string | null;
  description: string | null;
  count: number;
  /** One of the process's current call types (listed even at zero). */
  configured: boolean;
}
export interface AuditStats extends AuditKpis {
  agents: AgentKpis[];
  trend: TrendPoint[];
  /** Every call in scope by call type; ignores the call-type filter. */
  call_types: CallTypeCount[];
}
export interface MissedItem {
  text: string;
  severity: Severity;
  monitor_only: boolean;
  no: number;
  partial: number;
  scored: number;
  miss_rate: number | null;
}
export interface ObjectionStat {
  category: string;
  count: number;
  well: number;
  partial: number;
  failed: number;
  example: string;
  rebuttal: string;
}
export interface MetricExample {
  call_id: string;
  original_filename: string | null;
  agent_name: string | null;
  uploaded_at: string;
  detail: string;
}
export interface MetricStat {
  text: string;
  guidance: string | null;
  /** Calls the metric applied to (achieved + missed). */
  applied: number;
  achieved: number;
  missed: number;
  not_applicable: number;
  rate: number | null;
  reasons: { reason: string; count: number; examples: MetricExample[] }[];
  agents: {
    agent_name: string | null;
    applied: number;
    achieved: number;
    rate: number | null;
    reasons: { reason: string; count: number }[];
  }[];
}
export interface Insights {
  stats: AuditStats;
  metrics: MetricStat[];
  missed_items: MissedItem[];
  objections: ObjectionStat[];
  coaching: AuditImprove[];
  outcomes: { outcome: string; count: number }[];
  calls_considered: number;
  calls_total: number;
}
export interface AskTurn {
  role: "user" | "assistant";
  text: string;
}
export interface AskAnswer {
  answer: string;
  calls_considered: number;
  calls_total: number;
  scope: string;
  ai: boolean;
}
/** The filter shared by the dashboard table, its KPI tiles, the export and insights. */
/** One objection raised on an audited call, with how it was handled. */
export interface ObjectionLogRow {
  call_id: string;
  original_filename: string | null;
  agent_name: string | null;
  uploaded_at: string;
  score_pct: number | null;
  category: string;
  objection: string;
  handling: string;
  agent_did: string;
  missing: string;
  rebuttal: string;
}

/** What applying the current scorecard to past calls did (or, as a preview, would do). */
export interface ReapplyResult {
  scorecard_name: string;
  scorecard_version: number;
  dry_run: boolean;
  total: number;
  current: number;
  rescored: number;
  queued: number;
  /** Of `queued`: only the new or changed entries go to the AI; other answers are kept. */
  queued_partial: number;
  unaudited: number;
  unavailable: number;
  busy: number;
}

export interface AuditFilters {
  days?: number | null;
  dateFrom?: string | null;
  dateTo?: string | null;
  agentId?: string | null;
  result?: string | null;
  q?: string | null;
  /** A call type's name, or NOT_CLASSIFIED. */
  callType?: string | null;
  sort?: string;
  dir?: "asc" | "desc";
}

function auditQuery(f: AuditFilters, page?: PageOpts, extra?: Record<string, string>): string {
  const q = new URLSearchParams();
  if (f.days != null) q.set("days", String(f.days));
  else {
    if (f.dateFrom) q.set("date_from", f.dateFrom);
    if (f.dateTo) q.set("date_to", f.dateTo);
    // So "today" means the viewer's today, not UTC's.
    if (f.dateFrom || f.dateTo) q.set("tz_offset", String(new Date().getTimezoneOffset()));
  }
  if (f.agentId) q.set("agent_id", f.agentId);
  if (f.result) q.set("result", f.result);
  if (f.q) q.set("q", f.q);
  if (f.callType) q.set("call_type", f.callType);
  if (f.sort) q.set("sort", f.sort);
  if (f.dir) q.set("dir", f.dir);
  if (page?.limit != null) q.set("limit", String(page.limit));
  if (page?.offset != null) q.set("offset", String(page.offset));
  for (const [k, v] of Object.entries(extra ?? {})) q.set(k, v);
  const out = q.toString();
  return out ? `?${out}` : "";
}

class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function rawFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const token = useAuth.getState().token;
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string>),
  };
  if (token) headers.Authorization = `Bearer ${token}`;
  const resp = await fetch(`${BASE}${path}`, { ...init, headers });
  if (resp.status === 401) {
    useAuth.getState().logout();
    throw new ApiError(401, "unauthorized");
  }
  if (!resp.ok) {
    const text = await resp.text();
    throw new ApiError(resp.status, text || resp.statusText);
  }
  return resp;
}

async function req<T>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await rawFetch(path, init);
  if (resp.status === 204) return undefined as T;
  return (await resp.json()) as T;
}

export interface PageOpts {
  limit?: number;
  offset?: number;
}
export interface Paged<T> {
  items: T[];
  total: number;
}

function pageQuery(p?: PageOpts): string {
  const q = new URLSearchParams();
  if (p?.limit != null) q.set("limit", String(p.limit));
  if (p?.offset != null) q.set("offset", String(p.offset));
  const s = q.toString();
  return s ? `?${s}` : "";
}

// Paginated list: items come from the body, the total from the X-Total-Count header.
async function reqPaged<T>(path: string): Promise<Paged<T>> {
  const resp = await rawFetch(path);
  const items = (await resp.json()) as T[];
  const total = Number(resp.headers.get("X-Total-Count") ?? items.length);
  return { items, total };
}

export const api = {
  // Readiness probe (unauthenticated). Throws on network failure or non-200 (DB/API down),
  // which the app uses to show a graceful "service unavailable" page instead of empty states.
  health: async (): Promise<{ status: string }> => {
    const resp = await fetch(`${BASE}/readyz`);
    if (!resp.ok) throw new ApiError(resp.status, "service not ready");
    return (await resp.json()) as { status: string };
  },

  devLogin: (email: string, asAdmin: boolean, role?: string) =>
    req<{ access_token: string }>("/auth/dev-login", {
      method: "POST",
      body: JSON.stringify({ email, as_admin: asAdmin, role: role ?? null }),
    }),
  login: (email: string, password: string) =>
    req<{ access_token: string }>("/auth/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),

  listPortfolios: async (page?: PageOpts): Promise<Paged<Portfolio> & { isOrgAdmin: boolean }> => {
    const resp = await rawFetch(`/portfolios${pageQuery(page)}`);
    const items = (await resp.json()) as Portfolio[];
    const total = Number(resp.headers.get("X-Total-Count") ?? items.length);
    const isOrgAdmin = resp.headers.get("X-Is-Org-Admin") === "true";
    return { items, total, isOrgAdmin };
  },
  createPortfolio: (name: string) =>
    req<Portfolio>("/portfolios", { method: "POST", body: JSON.stringify({ name }) }),
  renamePortfolio: (pid: string, name: string) =>
    req<Portfolio>(`/portfolios/${pid}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  deletePortfolio: (pid: string) => req<void>(`/portfolios/${pid}`, { method: "DELETE" }),
  // Super-admin only (compliance control). Takes effect for calls processed afterwards.
  setPiiMode: (pid: string, pii_mode: PiiMode) =>
    req<Portfolio>(`/portfolios/${pid}/pii-mode`, {
      method: "PATCH",
      body: JSON.stringify({ pii_mode }),
    }),
  // Super-admin only: PII level, transcription model and AI model. Omitted fields are kept;
  // each applies to calls processed afterwards. 409 = a combination that cannot work.
  getProcessSettings: (pid: string) => req<ProcessSettings>(`/portfolios/${pid}/settings`),
  updatePortfolioSettings: (pid: string, settings: PortfolioSettings) =>
    req<ProcessSettings>(`/portfolios/${pid}/settings`, {
      method: "PATCH",
      body: JSON.stringify(settings),
    }),
  // Per-portfolio user accounts (super admin).
  listPortfolioUsers: (pid: string) => req<PortfolioUser[]>(`/portfolios/${pid}/users`),
  createPortfolioUser: (pid: string, email: string, password: string, role: string) =>
    req<PortfolioUser>(`/portfolios/${pid}/users`, {
      method: "POST",
      body: JSON.stringify({ email, password, role }),
    }),
  deletePortfolioUser: (pid: string, userId: string) =>
    req<void>(`/portfolios/${pid}/users/${userId}`, { method: "DELETE" }),

  listAgents: (pid: string, page?: PageOpts) =>
    reqPaged<Agent>(`/portfolios/${pid}/agents${pageQuery(page)}`),
  renameAgent: (pid: string, aid: string, name: string) =>
    req<Agent>(`/portfolios/${pid}/agents/${aid}`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  deleteAgent: (pid: string, aid: string) =>
    req<void>(`/portfolios/${pid}/agents/${aid}`, { method: "DELETE" }),
  createAgent: (pid: string, name: string) =>
    req<Agent>(`/portfolios/${pid}/agents`, {
      method: "POST",
      body: JSON.stringify({ name }),
    }),

  presign: (pid: string, aid: string, filenames: string[]) =>
    req<PresignResponse>(`/portfolios/${pid}/agents/${aid}/uploads:presign`, {
      method: "POST",
      body: JSON.stringify({ files: filenames.map((filename) => ({ filename })) }),
    }),
  // The object key is a UUID, so the original file name is echoed back from the presign step —
  // otherwise the call has no human-readable link to the file that was uploaded.
  registerCalls: (pid: string, aid: string, items: { key: string; filename?: string }[]) =>
    req<{ batch_id: string; calls: Call[] }>(`/portfolios/${pid}/agents/${aid}/calls`, {
      method: "POST",
      body: JSON.stringify({ items }),
    }),
  // Server-side upload proxy: bytes go browser → API → R2 (no bucket CORS needed). The
  // request fails loudly if a file doesn't land, instead of silently registering an
  // un-transcribable call. The whole batch carries one processing OPTION + checklist/KB choice.
  //
  // ONE FILE PER REQUEST. Sending the whole selection in a single multipart body made the
  // request as large as the sum of the files, which a CDN in front of the API rejects with a
  // 413 well before the API's own per-file limit applies (Cloudflare caps a request body at
  // 100 MB on Free/Pro; four 45 MB recordings is already ~176 MB). Uploading one at a time
  // keeps every request the size of its largest single file. The first response creates the
  // batch and the rest join it via batch_id, so an upload is still one batch downstream.
  uploadRecordings: async (
    pid: string,
    aid: string,
    files: File[],
    opts?: {
      option?: string;
      checklistId?: string | null;
      kbDocIds?: string[] | null;
      onProgress?: (done: number, total: number, current: string) => void;
    },
  ) => {
    const token = useAuth.getState().token;
    let batchId: string | null = null;
    const calls: Call[] = [];

    for (const [i, f] of files.entries()) {
      opts?.onProgress?.(i, files.length, f.name);
      const form = new FormData();
      form.append("files", f, f.name);
      form.append("option", opts?.option ?? "QUICK_AUDIT");
      if (opts?.checklistId) form.append("checklist_id", opts.checklistId);
      if (opts?.kbDocIds && opts.kbDocIds.length)
        form.append("kb_doc_ids", opts.kbDocIds.join(","));
      if (batchId) form.append("batch_id", batchId);

      const resp = await fetch(`${BASE}/portfolios/${pid}/agents/${aid}/recordings`, {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: form,
      });
      if (!resp.ok) {
        const text = await resp.text();
        // Name the file that failed — with per-file requests the rest of the batch is already
        // queued, so a bare "upload failed" would leave the user unsure of what landed.
        throw new ApiError(resp.status, text || `${resp.statusText} (${f.name})`);
      }
      const body = (await resp.json()) as { batch_id: string; calls: Call[] };
      batchId = batchId ?? body.batch_id;
      calls.push(...body.calls);
    }

    opts?.onProgress?.(files.length, files.length, "");
    return { batch_id: batchId ?? "", calls };
  },
  listCalls: (pid: string, aid: string, page?: PageOpts) =>
    reqPaged<Call>(`/portfolios/${pid}/agents/${aid}/calls${pageQuery(page)}`),
  // Per-portfolio in-flight upload headroom (max 10 processing at once).
  getUploadQuota: (pid: string) =>
    req<{ max: number; in_flight: number; remaining: number }>(
      `/portfolios/${pid}/upload-quota`,
    ),
  // Removes the call + its recording and transcript from R2 (server-side).
  deleteCall: (pid: string, aid: string, callId: string) =>
    req<void>(`/portfolios/${pid}/agents/${aid}/calls/${callId}`, { method: "DELETE" }),

  getReport: (reportId: string) => req<Report>(`/reports/${reportId}`),
  saveReport: (reportId: string) =>
    req<void>(`/reports/${reportId}/save`, { method: "POST" }),
  updateNote: (itemId: string, note: string) =>
    req<void>(`/report-items/${itemId}/note`, {
      method: "PATCH",
      body: JSON.stringify({ note }),
    }),
  // Override the report's agent name (auditor-supplied; replaces the auto-extracted one).
  updateAgentName: (reportId: string, agentName: string) =>
    req<void>(`/reports/${reportId}/agent-name`, {
      method: "PATCH",
      body: JSON.stringify({ agent_name: agentName }),
    }),
  submitVerification: (reportId: string, judgement: string, notes: string) =>
    req<unknown>(`/reports/${reportId}/verification`, {
      method: "POST",
      body: JSON.stringify({ judgement, notes }),
    }),
  downloadRecording: (reportId: string) =>
    req<{ url: string; expires_in: number }>(`/reports/${reportId}/recording:download`),
  // Presigned URL for the rendered HTML report artifact in the R2 reports bucket.
  downloadReport: (reportId: string) =>
    req<{ url: string; expires_in: number }>(`/reports/${reportId}/report:download`),
  // Presigned URL for the rendered PDF (Chromium-generated, stored in R2).
  downloadReportPdf: (reportId: string) =>
    req<{ url: string; expires_in: number }>(`/reports/${reportId}/report.pdf:download`),
  // Individual report (feedback | checklist | ideal) as standalone HTML (no PDF page-cutoff).
  downloadSectionHtml: (reportId: string, section: string) =>
    downloadBlob(`/reports/${reportId}/section.html?section=${section}`, `${section}_report.html`),
  // Raw transcript (.txt) for this report's call — download only, no in-app preview.
  downloadReportTranscript: (reportId: string) =>
    downloadBlob(`/reports/${reportId}/transcript.txt`, "transcript.txt"),

  listChecklists: (pid: string) => req<ChecklistSummary[]>(`/portfolios/${pid}/checklists`),
  getChecklist: (pid: string, cid: string) =>
    req<ChecklistDetail>(`/portfolios/${pid}/checklists/${cid}`),
  // Create a brand-new checklist in a portfolio (does NOT overwrite the default). Used by the
  // "Add new checklist" flow, fanned out across the selected portfolios.
  createChecklist: (pid: string, name: string, items: ChecklistItemModel[]) =>
    req<ChecklistDetail>(`/portfolios/${pid}/checklists`, {
      method: "POST",
      body: JSON.stringify({ name, items }),
    }),
  updateChecklist: (pid: string, cid: string, name: string, items: ChecklistItemModel[]) =>
    req<ChecklistDetail>(`/portfolios/${pid}/checklists/${cid}`, {
      method: "PUT",
      body: JSON.stringify({ name, items }),
    }),
  // Rename this portfolio's checklist (local — other portfolios' copies are untouched).
  renameChecklist: (pid: string, cid: string, name: string) =>
    req<ChecklistSummary>(`/portfolios/${pid}/checklists/${cid}/rename`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),
  // Delete a checklist (ADMIN only; soft-delete — reports judged against it stay intact).
  deleteChecklist: (pid: string, cid: string) =>
    req<void>(`/portfolios/${pid}/checklists/${cid}`, { method: "DELETE" }),
  // Merged checklist CSV (all calls judged under this checklist) — fetched with auth then
  // triggered as a browser download.
  downloadChecklistCsv: async (pid: string, cid: string, filename: string) => {
    const token = useAuth.getState().token;
    const resp = await fetch(`${BASE}/portfolios/${pid}/checklists/${cid}/export.csv`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!resp.ok) throw new ApiError(resp.status, (await resp.text()) || resp.statusText);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  },
  // Checklist CSV for just one upload batch (the per-batch download affordance).
  downloadBatchCsv: async (pid: string, batchId: string) => {
    const token = useAuth.getState().token;
    const resp = await fetch(`${BASE}/portfolios/${pid}/batches/${batchId}/checklist.csv`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!resp.ok) throw new ApiError(resp.status, (await resp.text()) || resp.statusText);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `batch_${batchId.slice(0, 8)}_checklist.csv`;
    a.click();
    URL.revokeObjectURL(url);
  },
  // Parse an uploaded .txt (Everest checklist format) into editable items for the builder.
  // Throws ApiError(422) when the file doesn't match the format.
  parseChecklistTxt: async (
    pid: string,
    file: File,
  ): Promise<{ name: string | null; items: ChecklistItemModel[] }> => {
    const form = new FormData();
    form.append("file", file, file.name);
    const token = useAuth.getState().token;
    const resp = await fetch(`${BASE}/portfolios/${pid}/checklists/parse`, {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: form,
    });
    if (!resp.ok) throw new ApiError(resp.status, (await resp.text()) || resp.statusText);
    return (await resp.json()) as { name: string | null; items: ChecklistItemModel[] };
  },
  // Download a checklist as a portable JSON definition (round-trips with importChecklistJson).
  exportChecklistJson: (pid: string, cid: string, filename: string) =>
    downloadBlob(`/portfolios/${pid}/checklists/${cid}/export.json`, filename),
  // Read a .json checklist into editable items for the builder. Like the .txt parser this does
  // not save — the user reviews it and presses Save. ApiError(422) carries the reason.
  importChecklistJson: async (
    pid: string,
    file: File,
  ): Promise<{ name: string | null; items: ChecklistItemModel[] }> => {
    const form = new FormData();
    form.append("file", file, file.name);
    const token = useAuth.getState().token;
    const resp = await fetch(`${BASE}/portfolios/${pid}/checklists/import-json`, {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: form,
    });
    if (!resp.ok) throw new ApiError(resp.status, (await resp.text()) || resp.statusText);
    return (await resp.json()) as { name: string | null; items: ChecklistItemModel[] };
  },

  // Knowledge base (supervisor/super-admin only — gated server-side by KB_MANAGE)
  listKb: (pid: string) => req<KbDocument[]>(`/portfolios/${pid}/kb`),
  uploadKb: async (pid: string, files: File[]) => {
    const form = new FormData();
    for (const f of files) form.append("files", f, f.name);
    const token = useAuth.getState().token;
    const resp = await fetch(`${BASE}/portfolios/${pid}/kb/upload`, {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: form,
    });
    if (!resp.ok) throw new ApiError(resp.status, (await resp.text()) || resp.statusText);
    return (await resp.json()) as KbUploadResult;
  },
  deleteKb: (pid: string, docId: string) =>
    req<void>(`/portfolios/${pid}/kb/${docId}`, { method: "DELETE" }),
  // Rename a KB document's display name (local to this portfolio's copy).
  renameKbDoc: (pid: string, docId: string, name: string) =>
    req<KbDocument>(`/portfolios/${pid}/kb/${docId}/rename`, {
      method: "PATCH",
      body: JSON.stringify({ name }),
    }),

  getActivity: () => req<ActivityEntry[]>("/admin/activity"),

  // AI cost dashboard (admin). days=0 = all time.
  getAiCosts: (days: number) => req<AiCosts>(`/admin/ai-costs?days=${days}`),
  getAiProvider: () => req<AiProviderState>(`/admin/ai-provider`),
  setAiProvider: (backend: AiBackend, location: string) =>
    req<AiProviderState>(`/admin/ai-provider`, {
      method: "PUT",
      body: JSON.stringify({ backend, location }),
    }),
  // Call lifecycle / observability (super admin).
  getLifecycle: (portfolio?: string) =>
    req<LifecycleEntry[]>(`/admin/lifecycle${portfolio ? `?portfolio=${portfolio}` : ""}`),
  getLifecycleDetail: (callId: string) =>
    req<LifecycleDetail>(`/admin/lifecycle/${callId}`),

  // Objection log (append-only) + CSV.
  getObjectionLog: (pid: string) => req<ObjectionLogEntry[]>(`/portfolios/${pid}/objection-log`),
  downloadObjectionCsv: (pid: string) =>
    downloadBlob(`/portfolios/${pid}/objection-log.csv`, "objection_log.csv"),

  // Transcript log (append-only) + per-call .txt download.
  getTranscriptLog: (pid: string) => req<TranscriptLogEntry[]>(`/portfolios/${pid}/transcripts`),
  getTranscript: (pid: string, callId: string) =>
    req<CallTranscript>(`/portfolios/${pid}/calls/${callId}/transcript`),
  downloadTranscript: (pid: string, callId: string, kind: "html" | "txt" = "txt", name?: string) =>
    downloadBlob(
      `/portfolios/${pid}/calls/${callId}/transcript.${kind}`,
      name ?? `transcript_${callId.slice(0, 8)}.${kind}`,
    ),

  // Batch smoke summary — checklist triage (JSON, in-app) + CSV; feedback summary (HTML).
  getChecklistSummary: (pid: string, bid: string) =>
    req<ChecklistSummary>(`/portfolios/${pid}/batches/${bid}/checklist-summary`),
  downloadChecklistSummaryCsv: (pid: string, bid: string) =>
    downloadBlob(
      `/portfolios/${pid}/batches/${bid}/checklist-summary.csv`,
      `batch_${bid.slice(0, 8)}_summary.csv`,
    ),
  downloadFeedbackSummaryHtml: (pid: string, bid: string) =>
    downloadBlob(
      `/portfolios/${pid}/batches/${bid}/feedback-summary.html`,
      `batch_${bid.slice(0, 8)}_feedback.html`,
    ),

  // Agent Studio (super admin) — prompt bodies + output report templates, scoped per
  // (portfolio, folder). Scope is encoded as query/body params; omitting both = the global tier.
  listPrompts: (agent?: string, scope: Scope = {}) =>
    req<AgentPrompt[]>(`/admin/prompts${_scopeQuery({ agent, ...scope })}`),
  promptDefaults: () => req<Record<string, string>>("/admin/prompts/defaults"),
  createPrompt: (agent: string, name: string, content: string, scope: Scope = {}) =>
    req<AgentPrompt>("/admin/prompts", {
      method: "POST",
      body: JSON.stringify({
        agent, name, content,
        portfolio_id: scope.portfolioId ?? null, agent_id: scope.agentId ?? null,
      }),
    }),
  activatePrompt: (id: string) =>
    req<AgentPrompt>(`/admin/prompts/${id}/activate`, { method: "POST" }),
  deactivatePrompt: (id: string) =>
    req<void>(`/admin/prompts/${id}/deactivate`, { method: "POST" }),
  deletePrompt: (id: string) => req<void>(`/admin/prompts/${id}`, { method: "DELETE" }),

  // Report templates (deterministic HTML layout), same scoping.
  templateFields: () => req<Record<string, unknown>>("/admin/report-templates/fields"),
  listTemplates: (scope: Scope = {}) =>
    req<ReportTemplate[]>(`/admin/report-templates${_scopeQuery(scope)}`),
  createTemplate: (name: string, content: string, scope: Scope = {}) =>
    req<ReportTemplate>("/admin/report-templates", {
      method: "POST",
      body: JSON.stringify({
        name, content,
        portfolio_id: scope.portfolioId ?? null, agent_id: scope.agentId ?? null,
      }),
    }),
  activateTemplate: (id: string) =>
    req<ReportTemplate>(`/admin/report-templates/${id}/activate`, { method: "POST" }),
  deactivateTemplate: (id: string) =>
    req<void>(`/admin/report-templates/${id}/deactivate`, { method: "POST" }),
  deleteTemplate: (id: string) =>
    req<void>(`/admin/report-templates/${id}`, { method: "DELETE" }),

  // Output schemas (custom Structured Outputs) per stage, same scoping.
  outputSchemaDefaults: () =>
    req<Record<string, Record<string, unknown>>>("/admin/output-schemas/defaults"),
  listOutputSchemas: (agent: string, scope: Scope = {}) =>
    req<OutputSchema[]>(`/admin/output-schemas${_scopeQuery({ agent, ...scope })}`),
  createOutputSchema: (
    agent: string,
    name: string,
    content: Record<string, unknown>,
    scope: Scope = {},
  ) =>
    req<OutputSchema>("/admin/output-schemas", {
      method: "POST",
      body: JSON.stringify({
        agent, name, content,
        portfolio_id: scope.portfolioId ?? null, agent_id: scope.agentId ?? null,
      }),
    }),
  activateOutputSchema: (id: string) =>
    req<OutputSchema>(`/admin/output-schemas/${id}/activate`, { method: "POST" }),
  deactivateOutputSchema: (id: string) =>
    req<void>(`/admin/output-schemas/${id}/deactivate`, { method: "POST" }),
  deleteOutputSchema: (id: string) =>
    req<void>(`/admin/output-schemas/${id}`, { method: "DELETE" }),

  // ---- QA scorecards ----
  listScorecards: (pid: string) => req<ScorecardSummary[]>(`/portfolios/${pid}/scorecards`),
  listScorecardTemplates: (pid: string) =>
    req<ScorecardTemplate[]>(`/portfolios/${pid}/scorecard-templates`),
  getScorecard: (pid: string, sid: string) =>
    req<ScorecardDetail>(`/portfolios/${pid}/scorecards/${sid}`),
  createScorecard: (pid: string, body: ScorecardInput) =>
    req<ScorecardDetail>(`/portfolios/${pid}/scorecards`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  // May return a NEW id: a scorecard that has scored calls is versioned, never edited in place.
  updateScorecard: (pid: string, sid: string, body: ScorecardInput) =>
    req<ScorecardDetail>(`/portfolios/${pid}/scorecards/${sid}`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),
  setScorecardInUse: (pid: string, sid: string, on: boolean) =>
    req<ScorecardDetail>(`/portfolios/${pid}/scorecards/${sid}/in-use`, {
      method: "POST",
      body: JSON.stringify({ on }),
    }),
  deleteScorecard: (pid: string, sid: string) =>
    req<void>(`/portfolios/${pid}/scorecards/${sid}`, { method: "DELETE" }),

  // ---- stored audits / dashboard ----
  listAudits: (pid: string, f: AuditFilters, page?: PageOpts) =>
    reqPaged<AuditRow>(`/portfolios/${pid}/audits${auditQuery(f, page)}`),
  getAuditStats: (pid: string, f: AuditFilters) =>
    req<AuditStats>(`/portfolios/${pid}/audits/stats${auditQuery({ ...f, sort: undefined, dir: undefined })}`),
  exportScorecardWorkbook: (pid: string, f: AuditFilters) =>
    downloadBlob(`/portfolios/${pid}/audits/export.xlsx${auditQuery(f)}`, "qa_scorecard.xlsx"),
  listAuditObjections: (pid: string, f: AuditFilters) =>
    req<ObjectionLogRow[]>(
      `/portfolios/${pid}/audits/objections${auditQuery({
        days: f.days, dateFrom: f.dateFrom, dateTo: f.dateTo, agentId: f.agentId,
      })}`,
    ),
  exportObjections: (pid: string, f: AuditFilters) =>
    downloadBlob(
      `/portfolios/${pid}/audits/objections.csv${auditQuery({ ...f, sort: undefined, dir: undefined })}`,
      "qa_objections.csv",
    ),
  reapplyScorecard: (
    pid: string,
    f: AuditFilters,
    o: { dryRun: boolean; includeUnaudited: boolean },
  ) =>
    req<ReapplyResult>(`/portfolios/${pid}/audits/reapply`, {
      method: "POST",
      body: JSON.stringify({
        dry_run: o.dryRun,
        include_unaudited: o.includeUnaudited,
        days: f.days ?? null,
        date_from: f.days == null ? f.dateFrom ?? null : null,
        date_to: f.days == null ? f.dateTo ?? null : null,
        tz_offset: new Date().getTimezoneOffset(),
        agent_id: f.agentId ?? null,
        result: f.result ?? null,
        q: f.q ?? null,
        call_type: f.callType ?? null,
      }),
    }),
  exportAudits: (pid: string, f: AuditFilters, detail: "summary" | "items") =>
    downloadBlob(
      `/portfolios/${pid}/audits/export.csv${auditQuery(f, undefined, { detail })}`,
      detail === "items" ? "qa_audits_items.csv" : "qa_audits.csv",
    ),
  getCallAudit: (pid: string, callId: string) =>
    req<AuditDetail>(`/portfolios/${pid}/calls/${callId}/audit`),
  downloadCallRecording: (pid: string, callId: string) =>
    req<{ url: string; expires_in: number }>(
      `/portfolios/${pid}/calls/${callId}/recording:download`,
    ),

  // ---- insights ----
  getInsights: (pid: string, f: AuditFilters) =>
    req<Insights>(
      `/portfolios/${pid}/insights${auditQuery({
        days: f.days, dateFrom: f.dateFrom, dateTo: f.dateTo, agentId: f.agentId,
      })}`,
    ),
  askInsights: (pid: string, question: string, f: AuditFilters, history: AskTurn[]) =>
    req<AskAnswer>(`/portfolios/${pid}/insights/ask`, {
      method: "POST",
      body: JSON.stringify({
        question,
        days: f.days ?? null,
        date_from: f.days == null ? f.dateFrom ?? null : null,
        date_to: f.days == null ? f.dateTo ?? null : null,
        tz_offset: new Date().getTimezoneOffset(),
        agent_id: f.agentId ?? null,
        history,
      }),
    }),
};

// Build a ?portfolio_id=&agent_id=&agent= query from a scope (omits empty values).
function _scopeQuery(p: { agent?: string; portfolioId?: string | null; agentId?: string | null }): string {
  const q = new URLSearchParams();
  if (p.agent) q.set("agent", p.agent);
  if (p.portfolioId) q.set("portfolio_id", p.portfolioId);
  if (p.agentId) q.set("agent_id", p.agentId);
  const s = q.toString();
  return s ? `?${s}` : "";
}

// Fetch an authed file response and trigger a browser download.
async function downloadBlob(path: string, filename: string): Promise<void> {
  const token = useAuth.getState().token;
  const resp = await fetch(`${BASE}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!resp.ok) throw new ApiError(resp.status, (await resp.text()) || resp.statusText);
  const url = URL.createObjectURL(await resp.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export { ApiError };
