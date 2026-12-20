export type Status = 'on_track' | 'blocked' | 'absent'
export interface Extraction {
  contractor: string
  client: string
  hours: number | null
  tasks: string[]
  status: Status
  blockers: string[]
  timestamp: string | null
}
export interface Row {
  id: number
  original: string
  extraction: Extraction | null
  submitted_at: string | null
  received_at: string | null
  processed_at: string | null
  display_client: string | null
  ai_extraction: Extraction | null
  failure_details: Record<string, unknown> | null
  manual_corrections: ManualCorrection[]
  extraction_source: 'ai' | 'manual' | 'needs_review'
  needs_review: boolean
}
export interface ManualCorrection {
  id: number
  update_id: number
  extraction: Extraction
  corrected_at: string
  reviewer: string
  attribution: 'unauthenticated_local'
  authenticated: false
}
export interface ManualCorrectionInput { reviewer: string; extraction: Extraction }
export interface Batch {
  id: string
  created_at: string
  rows: Row[]
  usage: BatchUsage
}
export interface BatchInfo { id: string; created_at: string; count: number; usage: BatchUsage }
export interface BatchUsage {
  input_tokens: number | null
  output_tokens: number | null
  total_tokens: number | null
  cached_input_tokens: number | null
  reasoning_tokens: number | null
  models: string[]
  provider: string
  billing_tier: 'free' | 'paid' | 'unknown'
  attempt_count: number
  usage_status: 'complete' | 'partial' | 'unavailable'
  estimated_cost_usd: number | null
  cost_status: 'estimated' | 'free_tier' | 'unavailable'
  pricing_model: string | null
  pricing_source: string | null
  pricing_effective_date: string | null
  input_price_per_million: string | null
  output_price_per_million: string | null
  cached_input_price_per_million: string | null
}
export interface ClientSummary {
  client: string
  paragraph: string
  usable_update_count: number
  needs_review_count: number
}
export interface BatchClientSummaries { batch_id: string; clients: ClientSummary[] }
export interface RepeatedBlockerOccurrence {
  update_id: number
  batch_id: string
  contractor: string
  client: string
  blocker: string
}
export interface RepeatedBlocker { blocker: string; occurrence_count: number; occurrences: RepeatedBlockerOccurrence[] }
export interface RowRepeatedBlockers { update_id: number; blockers: RepeatedBlocker[] }
export interface BatchRepeatedBlockers { batch_id: string; rows: RowRepeatedBlockers[] }
