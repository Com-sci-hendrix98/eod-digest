import { useEffect, useState, type FormEvent } from 'react'
import { getClientSummaries, getRepeatedBlockers, saveManualCorrection } from './api'
import type { Batch, Extraction, RepeatedBlocker, Row, RowRepeatedBlockers, Status } from './types'

const labels: Record<Status, string> = { blocked: 'Blocked', absent: 'Absent', on_track: 'On track' }
const priority: Record<Status, number> = { blocked: 0, absent: 1, on_track: 2 }

function UpdateCard({ row, repeatedBlockers, onChanged }: {
  row: Row; repeatedBlockers: RepeatedBlocker[]; onChanged: () => Promise<void>
}) {
  const e = row.extraction
  const statusAudit = row.failure_details?.category === 'status_normalized' ? row.failure_details : null
  const [editing, setEditing] = useState(false)
  const [reviewer, setReviewer] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const [draft, setDraft] = useState({ contractor: '', client: '', hours: '', tasks: '', status: '' as Status | '', blockers: '' })

  function startEditing() {
    const current = row.extraction
    setDraft({
      contractor: current?.contractor ?? '', client: current?.client ?? '',
      hours: current?.hours == null ? '' : String(current.hours),
      tasks: current?.tasks.join('\n') ?? '', status: current?.status ?? '',
      blockers: current?.blockers.join('\n') ?? '',
    })
    setReviewer('')
    setError('')
    setEditing(true)
  }

  async function submitCorrection(event: FormEvent) {
    event.preventDefault()
    if (saving) return
    const hours = draft.hours.trim() === '' ? null : Number(draft.hours)
    if (hours !== null && !Number.isFinite(hours)) {
      setError('Hours must be a number between 0 and 24.')
      return
    }
    if (!draft.status) {
      setError('Choose a status.')
      return
    }
    setSaving(true)
    setError('')
    try {
      const extraction: Extraction = {
        contractor: draft.contractor,
        client: draft.client,
        hours,
        tasks: draft.tasks.split('\n').map(value => value.trim()).filter(Boolean),
        status: draft.status,
        blockers: draft.blockers.split('\n').map(value => value.trim()).filter(Boolean),
        timestamp: row.submitted_at,
      }
      await saveManualCorrection(row.id, { reviewer, extraction })
      setEditing(false)
      await onChanged()
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not save the correction.')
    } finally { setSaving(false) }
  }

  return <article className="update" aria-label={`Update for ${e?.contractor ?? 'unidentified contractor'}`}>
    <div className="update-top">
      <div>
        <h4>{e?.contractor ?? 'Unidentified contractor'}</h4>
        <span className="muted">{e?.hours != null ? e.hours + ' hours' : 'Hours not provided'}
          {row.submitted_at ? ' · ' + row.submitted_at : ''}</span>
      </div>
      <div className="review-state">
        <span role="status" className={'badge ' + (row.extraction_source === 'manual' ? 'manual' : (e?.status ?? 'review'))}>
          {row.extraction_source === 'manual' ? `Manually corrected · ${labels[e!.status]}` : e ? labels[e.status] + (statusAudit ? ' · validated' : ' · AI extracted') : 'Needs review'}
        </span>
        {statusAudit && <small>AI status validation: {String(statusAudit.model_status)} → {String(statusAudit.effective_status)}</small>}
        {row.extraction_source === 'manual' && <small>Locally recorded; reviewer is not authenticated</small>}
      </div>
    </div>

    {e && <div className="details">
      <div><h5>Completed tasks</h5>{e.tasks.length ? <ul>{e.tasks.map((t, i) => <li key={i}>{t}</li>)}</ul> : <p className="muted">None recorded</p>}</div>
      <div><h5>Blockers</h5>{e.blockers.length ? <ul>{e.blockers.map((t, i) => {
        const repeated = repeatedBlockers.find(item => item.blocker === t)
        return <li key={i}>{t}{repeated && <details className="repeated-blocker">
          <summary>Recurring across {repeated.occurrence_count} updates</summary>
          <ul>{repeated.occurrences.map((occurrence, index) => <li key={`${occurrence.update_id}-${index}`}>
            {occurrence.contractor} · {occurrence.client} · batch {occurrence.batch_id}: {occurrence.blocker}
          </li>)}</ul>
        </details>}</li>
      })}</ul> : <p className="muted">None reported</p>}</div>
    </div>}

    <details><summary>View original update</summary><pre>{row.original}</pre></details>
    {row.ai_extraction && (row.extraction_source === 'manual' || statusAudit) &&
      <details><summary>{statusAudit ? 'Original model extraction before status validation' : 'Original AI extraction'}</summary>
        <pre>{statusAudit && typeof statusAudit.raw_model_response === 'string'
          ? statusAudit.raw_model_response : JSON.stringify(row.ai_extraction, null, 2)}</pre></details>}
    {row.failure_details && !statusAudit && <details className="failure-details">
      <summary>Extraction failure details</summary><pre>{JSON.stringify(row.failure_details, null, 2)}</pre>
    </details>}

    {row.manual_corrections.length > 0 && <section className="correction-history" aria-label="Correction history">
      <h5>Correction history</h5>
      {row.manual_corrections.map((correction, index) => <details key={correction.id}>
        <summary>{index === row.manual_corrections.length - 1 ? 'Latest correction' : `Correction ${index + 1}`} · {new Date(correction.corrected_at).toLocaleString()} · {correction.reviewer} (unverified)</summary>
        <pre>{JSON.stringify(correction.extraction, null, 2)}</pre>
      </details>)}
    </section>}

    {!editing &&
      <button type="button" className="secondary review-button" onClick={startEditing}>
        {row.extraction_source === 'manual' ? 'Add another correction' : row.needs_review ? 'Review and correct' : 'Correct extraction'}
      </button>}

    {editing && <form className="review-form" onSubmit={submitCorrection}>
      <h5>Manual extraction correction</h5>
      <p className="muted">This correction is stored locally. The reviewer name is not authenticated.</p>
      <label>Reviewer name<input required maxLength={120} value={reviewer} onChange={event => setReviewer(event.target.value)} /></label>
      <div className="review-fields">
        <label>Contractor<input required maxLength={200} value={draft.contractor} onChange={event => setDraft({ ...draft, contractor: event.target.value })} /></label>
        <label>Client<input required maxLength={200} value={draft.client} onChange={event => setDraft({ ...draft, client: event.target.value })} /></label>
        <label>Hours<input type="number" min="0" max="24" step="any" value={draft.hours} onChange={event => setDraft({ ...draft, hours: event.target.value })} /></label>
        <label>Status<select required value={draft.status} onChange={event => setDraft({ ...draft, status: event.target.value as Status | '' })}>
          <option value="">Choose status</option><option value="on_track">On track</option><option value="blocked">Blocked</option><option value="absent">Absent</option>
        </select></label>
        <label>Completed tasks (one per line)<textarea rows={3} value={draft.tasks} onChange={event => setDraft({ ...draft, tasks: event.target.value })} /></label>
        <label>Blockers (one per line)<textarea rows={3} value={draft.blockers} onChange={event => setDraft({ ...draft, blockers: event.target.value })} /></label>
      </div>
      {error && <div className="error" role="alert">{error}</div>}
      <div className="review-actions">
        <button type="button" className="secondary" disabled={saving} onClick={() => setEditing(false)}>Cancel</button>
        <button type="submit" className="primary" disabled={saving}>{saving ? 'Saving…' : 'Save correction'}</button>
      </div>
    </form>}
  </article>
}

export function Dashboard({ batch, onChanged }: { batch: Batch; onChanged: () => Promise<void> }) {
  const [repeatedRows, setRepeatedRows] = useState<RowRepeatedBlockers[]>([])
  const [repeatedError, setRepeatedError] = useState('')
  const [summaries, setSummaries] = useState<{ client: string; paragraph: string; needs_review_count: number }[] | null>(null)
  const [summaryLoading, setSummaryLoading] = useState(false)
  const [summaryError, setSummaryError] = useState('')
  const [copiedClient, setCopiedClient] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    let active = true
    setRepeatedError('')
    getRepeatedBlockers(batch.id).then(result => {
      if (active) setRepeatedRows(result.rows)
    }).catch(() => {
      if (active) setRepeatedError('Recurring blocker indicators could not be loaded.')
    })
    return () => { active = false }
  }, [batch.id, revision])

  async function generateSummaries() {
    setSummaryLoading(true)
    setSummaryError('')
    setCopiedClient('')
    try {
      const result = await getClientSummaries(batch.id)
      setSummaries(result.clients)
    } catch {
      setSummaryError('Client summaries could not be generated. Please try again.')
    } finally { setSummaryLoading(false) }
  }

  async function refreshAfterCorrection() {
    await onChanged()
    setSummaries(null)
    setSummaryError('')
    setRevision(value => value + 1)
  }

  async function copySummary(client: string, paragraph: string) {
    try {
      await navigator.clipboard.writeText(paragraph)
      setCopiedClient(client)
    } catch {
      setSummaryError('Clipboard access was unavailable. Select and copy the summary text instead.')
    }
  }

  const counts = { blocked: 0, absent: 0, on_track: 0 }
  const groups = new Map<string, Row[]>()
  for (const row of batch.rows) {
    const e = row.extraction
    if (e) counts[e.status]++
    const client = row.display_client ?? e?.client ?? 'Needs review'
    groups.set(client, [...(groups.get(client) ?? []), row])
  }
  const repeatedByUpdate = new Map(repeatedRows.map(item => [item.update_id, item.blockers]))
  return <section>
    <div className="section-heading"><div><span className="eyebrow">BATCH OVERVIEW</span><h2>Daily summary</h2></div>
      <span className="muted">{new Date(batch.created_at).toLocaleString()}</span></div>
    <section className="client-summaries" aria-label="Client-ready summaries">
      <div className="section-heading"><div><span className="eyebrow">CLIENT COMMUNICATION</span><h2>Client-ready summaries</h2></div>
        <button type="button" className="primary" disabled={summaryLoading} onClick={() => void generateSummaries()}>
          {summaryLoading ? 'Generating…' : 'Generate client summaries'}
        </button></div>
      {summaryError && <div className="error" role="alert">{summaryError}</div>}
      {summaries?.map(item => <article className="client-summary" key={item.client}>
        <div><h3>{item.client}</h3><p>{item.paragraph}</p>
          {item.needs_review_count > 0 && <small>{item.needs_review_count} update{item.needs_review_count === 1 ? '' : 's'} excluded pending review.</small>}</div>
        <button type="button" className="secondary" onClick={() => void copySummary(item.client, item.paragraph)}>
          {copiedClient === item.client ? 'Copied' : 'Copy summary'}
        </button>
      </article>)}
    </section>
    <section className="usage-card" aria-label="Batch AI usage">
      <div><span className="eyebrow">BATCH COST TRACKING</span><h2>AI usage</h2></div>
      <p>{batch.usage.usage_status === 'complete' ? 'Complete provider-reported usage' : batch.usage.usage_status === 'partial' ? 'Partial provider-reported usage' : 'Provider usage unavailable'}</p>
      <dl className="usage-totals">
        <div><dt>Input tokens</dt><dd>{batch.usage.input_tokens ?? '—'}</dd></div>
        <div><dt>Output tokens</dt><dd>{batch.usage.output_tokens ?? '—'}</dd></div>
        <div><dt>Total tokens</dt><dd>{batch.usage.total_tokens ?? '—'}</dd></div>
        <div><dt>Reasoning tokens</dt><dd>{batch.usage.reasoning_tokens ?? '—'}</dd></div>
        <div><dt>Extraction attempts</dt><dd>{batch.usage.attempt_count}</dd></div>
      </dl>
      <p className="usage-cost">{batch.usage.cost_status === 'free_tier'
        ? `Configured Gemini Free-tier token charge: $${(batch.usage.estimated_cost_usd ?? 0).toFixed(8)} USD`
        : batch.usage.estimated_cost_usd === null
          ? 'Estimated cost unavailable: pricing is not configured for all reported usage.'
          : `Configured rate estimate: $${batch.usage.estimated_cost_usd.toFixed(8)} USD`}</p>
      <p className="muted">Provider: {batch.usage.provider} · Billing tier: {batch.usage.billing_tier}</p>
      {batch.usage.models.length > 0 && <p className="muted">Models: {batch.usage.models.join(', ')}</p>}
      {batch.usage.pricing_source && <small>Pricing source: <a href={batch.usage.pricing_source} target="_blank" rel="noreferrer">configured source</a>
        {batch.usage.pricing_effective_date && ` · effective ${batch.usage.pricing_effective_date}`}</small>}
    </section>
    {repeatedError && <div className="error" role="status">{repeatedError}</div>}
    <div className="stats">
      {([['Total updates', batch.rows.length, 'total'], ['Blocked', counts.blocked, 'blocked'],
        ['Absent', counts.absent, 'absent'], ['On track', counts.on_track, 'on_track']] as const).map(([label, count, style]) =>
        <div className={'stat ' + style} key={label}><span>{label}</span><strong>{count}</strong></div>)}
    </div>
    <div className="section-heading"><div><span className="eyebrow">CLIENT BREAKDOWN</span><h2>Contractor updates</h2></div></div>
    {[...groups.entries()].map(([client, rows]) => <section className="group" key={client} aria-label={`${client} updates`}>
      <div className="group-heading"><h3>{client}</h3><span className="muted">{rows.length} update{rows.length === 1 ? '' : 's'}</span></div>
      {[...rows].sort((a, b) => (a.extraction ? priority[a.extraction.status] : 3) -
        (b.extraction ? priority[b.extraction.status] : 3)).map(row => <UpdateCard key={row.id} row={row}
          repeatedBlockers={repeatedByUpdate.get(row.id) ?? []} onChanged={refreshAfterCorrection} />)}
    </section>)}
  </section>
}
