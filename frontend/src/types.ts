export type Graded = {
  q: string
  agreement: Record<string, unknown> | null
  price: Record<string, unknown> | null
  approval: Record<string, unknown> | null
  followup: Record<string, unknown> | null
  next: { action: string; reminder: string; ring: string | null; ledger: string | null } | null
}

export type Evidence = { step: string; id: string; table: string; claim: string }
export type Rejected = { step: string; id: string; table: string; reason: string }
export type Person = { id: string; name?: string; role?: string; email?: string }

export type Brief = {
  question: { id: string; org: string; at: string; clock: string; text: string; task: string; viewer: { id: string; name: string | null; role: string | null } }
  graded: Graded
  access: { granted: boolean; reason?: string }
  headline?: {
    buses: { status: 'reserved' | 'not_reserved' | 'expired'; text: string }
    price: { text: string }
    action: string
    action_text: string
    minutes_left: number
    cutoff: string
  }
  responsible?: Person & { why: string; lead: Person | null }
  agreement?: { title: string; lot: string; desk: string; buses: number; hold_until: string; sender: string }
  price_table?: {
    original: number; current: number; offer_annual: number; increase: number; percent: number; year_one: number
    rider_lines: { rider: string; series: string; standby: number; credit: number }[]
    recurring: { item: string; annual: number; counted: boolean }[]
    one_time: { item: string; amount: number; counted: boolean }[]
    limit_bps: number | null; year_one_limit: number | null
  } | null
  approval_detail?: { vp_decision: string | null; finance_decision: string | null; vp_person: Person | null; finance_person: Person | null; instruction: string | null }
  steps?: { key: string; title: string; values: Record<string, unknown> | null; evidence: Evidence[]; rejected: Rejected[] }[]
  tempting?: { id: string; table: string; looks_like: string; reality: string }[]
  drafts?: {
    internal_reminder: { to: string; to_name: string; ring: string | null; surface_now: boolean; operation: string; body: string; status: string } | null
    supplier: { from: string; to: string; subject: string; body: string; status: string } | null
    privacy_block: string | null
  }
}

export type Stop = {
  id: string; clock: string; at: string; granted: boolean; action: string | null; state: string | null
  buses: string | null; leena_must_act: boolean
  changes: { group: string; field: string; label: string; from: unknown; to: unknown }[]
}

export type QuestionMeta = { id: string; at: string; task: string; text: string; viewer: string; viewer_role: string | null; viewer_id: string }

export type OutboxState = {
  reminders: { task: string; to_name: string; ring: string | null; state: string; version: number; operation: string }[]
  visible_reminders: number
  drafts: { id: string; to: string; subject: string }[]
  events_applied: number
  log: { event: string; result: string }[]
  sent: number
}

export type ChiefMark = { kind: 'used' | 'rejected' | 'tempting'; note: string }
type Rec = { id: string; at: string; clock: string; chief?: ChiefMark }
export type MailRec = Rec & { thread: string; sender: string; to: string; subject: string; body: string; delivery: string; files?: string[]; sender_name: string | null; to_name: string | null }
export type ChatRec = Rec & { writer: string; text: string; link?: string; writer_name: string | null; writer_role?: string | null }
export type DocRec = Rec & { kind: string; title: string; author?: string | null; docket?: string; parent?: string | null; status?: string; effective?: string; access_ends?: string; series?: string; text: string }
export type TaskRec = Rec & { source?: string; origin?: string; owner?: string; due?: string; title: string; summary?: string; owner_name: string | null; is_this_task: boolean }
export type ApprovalRec = Rec & {
  kind?: 'handoff' | 'policy'; quote?: string; by?: string; decision?: string; by_name?: string | null; by_role?: string | null
  task?: string; to?: string; status?: string; to_name?: string | null
  vp?: string; finance?: string; max_bps?: number; year_one_limit?: number; note?: string; vp_name?: string | null; finance_name?: string | null
}
export type ReminderRec = Rec & { task: string; owner: string; due: string; status: string; owner_name: string | null }
export type Workspace = { granted: boolean; reason?: string; mail: MailRec[]; chat: ChatRec[]; docs: DocRec[]; tasks: TaskRec[]; approvals: ApprovalRec[]; reminders: ReminderRec[] }

export type DayItem = { qid: string; task: string; clock: string; title: string; action: string; buses: string; minutes_left: number; owner: string | null; because: string }
export type Day = { viewer: string; clock: string; columns: { needs_you: DayItem[]; slipping: DayItem[]; handled: DayItem[] } }

export type Check = { ok: boolean; text: string }
export type ApproveResult = { outcome: { event: string; duplicate: boolean; changes: string[] }; outbox: OutboxState; checks: Check[] }

export type AgentInfo = {
  available: boolean; models: string[]; default: string; embedding: string; key_name: string; rewrite_model: string
  tools: 'mcp' | 'local'; mcp_up: boolean; mcp_error: string | null; breakers: Record<string, string>
  cache: { exact_entries: number; hits: { exact: number; semantic: number }; misses: number; semantic: string; error: string | null; distance_threshold: number }
  tiers: Record<string, string>; budget_ms: number; tracing: { langfuse: boolean; error: string | null }
}
export type TraceStep = { node: string; detail: string; ids?: string[]; ms?: number }
export type Proposal = {
  action: string; reminder_operation: string; ring: string | null
  reminder: { to: string; to_name: string; ring: string | null; body: string; operation: string; surface_now: boolean } | null
  supplier_draft: { from: string; to: string; subject: string; body: string } | null
  privacy_block: string | null
}
export type ChatResult = {
  thread: string; answer: string; granted: boolean; model: string | null
  verified: { ok: boolean; fallback: boolean; checks: string[] } | null
  trace: TraceStep[]; citations: { id: string; table: string }[]
  proposal: Proposal | null; waiting_for_approval: boolean
  model_used: string | null; cache_hit: boolean; degraded: string[]; timings: Record<string, number>
  llm_calls: number; total_ms: number | null; tools_backend: string[]
  tier: 'small' | 'big' | null; route: string | null; cache: 'exact' | 'semantic' | 'miss' | null
  tokens: { input: number; output: number; thinking: number }; prompt: string | null
  budget_ms: number; within_budget: boolean; ttft_ms: number | null; trace_url: string | null
  rewrite: { standalone_question?: string; search_query?: string; intents?: string[]; wants_action?: boolean; mode?: string }
  result: { recorded: boolean; text?: string; outcome?: { duplicate: boolean; changes: string[] }; checks?: Check[]; outbox?: OutboxState } | null
}

export type EvalRow = {
  qid: string; clock: string; kind: string; message: string; repeat: boolean; correct: boolean; expected: string
  grounded: boolean; fallback: boolean; routed: boolean; intents: string[]; rewrite_mode: string | null
  cache_hit: boolean; ms: number; llm_calls: number; model_used: string | null; degraded: string[]; answer: string
  cache?: string | null; tier?: string | null; ttft_ms?: number | null; tokens?: { input: number; output: number } | null
}
export type EvalReport = {
  model: string; tools: string; data: string; at: string
  summary: { cases: number; accuracy: number; grounded_rate: number; fallback_rate: number; routing_recall: number
    latency_ms_p50: number | null; latency_ms_p95: number | null; avg_llm_calls: number | null; cache_hit_ms: number | null; degraded_cases: number
    within_budget?: number; ttft_ms_p50?: number | null; avg_input_tokens?: number | null; avg_output_tokens?: number | null
    tiers?: Record<string, number>; cache_hits?: Record<string, number>; prompt?: string | null }
  rows: EvalRow[]
}

export type Me = { id: string; org: string; name: string; email: string; role: string; questions: number }
