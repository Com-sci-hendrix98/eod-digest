import { useEffect, useState, type FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { Dashboard } from './Dashboard'
import { getAuthSession, getBatch, listBatches, logout, pasteBatch, uploadBatch, type AuthSession } from './api'
import type { Batch, BatchInfo } from './types'
import './style.css'

function App() {
  const [batches, setBatches] = useState<BatchInfo[]>([])
  const [batch, setBatch] = useState<Batch | null>(null)
  const [text, setText] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [mode, setMode] = useState<'paste' | 'upload'>('paste')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [auth, setAuth] = useState<AuthSession | null>(null)

  useEffect(() => {
    getAuthSession().then(async session => {
      setAuth(session)
      if (!session.authenticated) return
      const items = await listBatches()
      setBatches(items)
      if (items[0]) setBatch(await getBatch(items[0].id))
    }).catch(() => setError('Could not load the application. Check that the API is running.'))
  }, [])

  if (!auth && !error) return <main><p role="status">Checking sign-in…</p></main>
  if (!auth && error) return <main><p role="alert">{error}</p></main>
  if (auth?.auth_enabled && !auth.authenticated) return <main className="auth-gate">
    <div className="intro"><span className="eyebrow">PRIVATE WORKSPACE</span><h1>Sign in to EOD Digest</h1>
      <p>Use an approved organization account to access contractor updates.</p>
      <a className="secondary auth-link" href="/auth/login">Sign in</a></div>
  </main>

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy || (mode === 'paste' ? !text.trim() : !file)) return
    setBusy(true)
    setError('')
    try {
      const result = mode === 'paste' ? await pasteBatch(text) : await uploadBatch(file!)
      setBatch(result)
      setBatches(old => [{ id: result.id, created_at: result.created_at, count: result.rows.length, usage: result.usage }, ...old])
      setText('')
      setFile(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not process batch.')
    } finally { setBusy(false) }
  }

  async function selectBatch(id: string) {
    setBusy(true)
    setError('')
    try { setBatch(await getBatch(id)) }
    catch { setError('Could not load this batch.') }
    finally { setBusy(false) }
  }

  return <>
    <header className="masthead"><div className="brand"><span className="logo">E</span>
      <div><strong>EOD Digest</strong><small>Operations workspace</small></div></div>
      <div className="workspace-label">{auth?.email ?? 'Internal operations'}
        {auth?.auth_enabled && <button type="button" onClick={() => { logout().then(() => location.reload()).catch(() => setError('Could not sign out.')) }}>Sign out</button>}
      </div></header>
    <main>
      <div className="intro"><span className="eyebrow">OPERATIONS / DAILY REPORTING</span>
        <h1>End-of-day digest</h1><p>Turn daily contractor updates into a clear client-level view.</p></div>
      <section className="composer">
        <div className="section-heading"><div><span className="eyebrow">NEW BATCH</span><h2>Import updates</h2></div></div>
        <div className="tabs" role="group" aria-label="Import method">
          <button type="button" className={mode === 'paste' ? 'active' : ''} onClick={() => setMode('paste')}>Paste text</button>
          <button type="button" className={mode === 'upload' ? 'active' : ''} onClick={() => setMode('upload')}>Upload file</button>
        </div>
        <form onSubmit={submit}>
          {mode === 'paste' ? <><label htmlFor="updates">EOD updates</label>
            <textarea id="updates" value={text} maxLength={100000} onChange={e => setText(e.target.value)}
              placeholder={'Alex · Northstar\nWorked 6 hours. Completed onboarding. On track.\n\nSam · Northstar\nBlocked by client access.'} /></> :
            <><label htmlFor="file">UTF-8 text file</label><input id="file" type="file" accept=".txt,text/plain"
              onChange={e => setFile(e.target.files?.[0] ?? null)} /></>}
          <div className="form-footer"><span className="muted">Separate updates with a blank line.</span>
            <button className="primary" disabled={busy || (mode === 'paste' ? !text.trim() : !file)}>
              {busy ? 'Processing…' : 'Process batch'}</button></div>
        </form>
      </section>
      {error && <div className="error" role="alert">{error}</div>}
      {batches.length > 0 && <div className="history"><label htmlFor="history">Batch history</label>
        <select id="history" value={batch?.id ?? ''} disabled={busy} onChange={e => void selectBatch(e.target.value)}>
          {batches.map(b => <option key={b.id} value={b.id}>{new Date(b.created_at).toLocaleString()} · {b.count} updates</option>)}
        </select></div>}
      {batch ? <Dashboard batch={batch} onChanged={async () => setBatch(await getBatch(batch.id))} /> : <div className="empty">Your processed batches will appear here.</div>}
    </main>
  </>
}

createRoot(document.getElementById('root')!).render(<App />)
