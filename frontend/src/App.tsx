import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ApproveResult, Brief, Day, Me, OutboxState, QuestionMeta, Stop, Workspace } from './types'
import { APPS, PILOT, api, short, type AppKey } from './util'
import { AppView } from './apps'
import { ChiefPanel } from './chief'

/** Who is signed in decides everything shown: only their own questions, only what their access grant allows. */
export default function App() {
  const [me, setMe] = useState<Me | null | undefined>(undefined)
  useEffect(() => {
    api<Me>('/api/me').then(setMe).catch(() => setMe(null))
    const out = () => setMe(null)
    window.addEventListener('chief:logged-out', out)
    return () => window.removeEventListener('chief:logged-out', out)
  }, [])
  if (me === undefined) return <div className="login"><p className="hint">Loading…</p></div>
  if (me === null) return <Login onIn={setMe} />
  const logout = async () => { await fetch('/api/logout', { method: 'POST', credentials: 'same-origin' }); setMe(null) }
  if (me.questions === 0) return <NoTasks me={me} onLogout={logout} />
  return <Suite key={me.id} me={me} onLogout={logout} />
}

function Login({ onIn }: { onIn: (m: Me) => void }) {
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); setBusy(true); setErr('')
    try {
      const r = await fetch('/api/login', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ email, password }) })
      if (!r.ok) { setErr(r.status === 429 ? 'Too many attempts. Wait a few minutes.' : r.status === 503 ? 'The account database is unavailable.' : 'Wrong email or password.'); return }
      onIn(await api<Me>('/api/me'))
    } finally { setBusy(false) }
  }
  return (
    <div className="login">
      <form className="login-card" onSubmit={submit}>
        <div className="logo"><span className="mark">C</span> Chief <em>workspace</em></div>
        <p className="hint">Sign in with your Tamarind Works email. You see only your own questions, and only while you have access to the task's room.</p>
        <label>Email<input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        {err && <div className="error">{err}</div>}
        <button className="primary" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
      </form>
    </div>
  )
}

function NoTasks({ me, onLogout }: { me: Me; onLogout: () => void }) {
  return (
    <div className="login">
      <div className="login-card">
        <div className="logo"><span className="mark">C</span> Chief <em>workspace</em></div>
        <h2>{me.name} <small>{me.role}</small></h2>
        <p>No renewal questions are shared with you, so Chief shows no task details.</p>
        <p className="hint">Access comes from the task room's access records: only a person with a current grant sees a case. Other people's questions are never shown.</p>
        <button className="ghost" onClick={onLogout}>Sign out</button>
      </div>
    </div>
  )
}

function Suite({ me, onLogout }: { me: Me; onLogout: () => void }) {
  const [questions, setQuestions] = useState<QuestionMeta[]>([])
  const [qid, setQid] = useState(new URLSearchParams(location.search).get('q') ?? '')
  const [brief, setBrief] = useState<Brief | null>(null)
  const [ws, setWs] = useState<Workspace | null>(null)
  const [day, setDay] = useState<Day | null>(null)
  const [stops, setStops] = useState<Stop[]>([])
  const [outbox, setOutbox] = useState<OutboxState | null>(null)
  const [approval, setApproval] = useState<ApproveResult | null>(null)
  const [app, setApp] = useState<AppKey>((new URLSearchParams(location.search).get('app') as AppKey) ?? 'mail')
  const [focus, setFocus] = useState<string | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    api<QuestionMeta[]>('/api/questions').then((qs) => {
      setQuestions(qs)
      // the URL may name someone else's question: fall back to this person's own (pilot first)
      setQid((cur) => qs.some((q) => q.id === cur) ? cur : (qs.find((q) => q.id === PILOT) ?? qs[0])?.id ?? '')
    }).catch((e) => setError(String(e)))
    api<OutboxState>('/api/outbox').then(setOutbox)
  }, [])

  useEffect(() => {
    if (!qid || !questions.some((q) => q.id === qid)) return
    setApproval(null)
    setFocus(null)
    api<Brief>(`/api/brief/${qid}`).then(setBrief).catch((e) => setError(String(e)))
    api<Workspace>(`/api/workspace/${qid}`).then(setWs).catch(() => setWs(null))
    api<Day>(`/api/day/${qid}`).then(setDay).catch(() => setDay(null))
    api<Stop[]>(`/api/timeline/${qid}`).then(setStops).catch(() => setStops([]))
    const url = new URL(location.href)
    url.searchParams.set('q', qid)
    history.replaceState(null, '', url)
  }, [qid, questions])

  // Which app holds a record id, so evidence chips can open it.
  const where = useMemo(() => {
    const m = new Map<string, AppKey>()
    if (!ws?.granted) return m
    ws.mail.forEach((r) => m.set(r.id, 'mail'))
    ws.chat.forEach((r) => m.set(r.id, 'chat'))
    ws.docs.forEach((r) => m.set(r.id, 'docs'))
    ws.tasks.forEach((r) => m.set(r.id, 'tasks'))
    ws.reminders.forEach((r) => m.set(r.id, 'tasks'))
    ws.approvals.forEach((r) => m.set(r.id, 'approvals'))
    return m
  }, [ws])

  const open = useCallback((id: string) => {
    const target = where.get(id)
    if (target) { setApp(target); setFocus(id) }
  }, [where])

  const approve = useCallback(async () => {
    const r = await api<ApproveResult>(`/api/approve/${qid}`, { method: 'POST' })
    setApproval(r)
    setOutbox(r.outbox)
  }, [qid])

  const reset = async () => { setOutbox(await api<OutboxState>('/api/outbox/reset', { method: 'POST' })); setApproval(null) }

  const cases = useMemo(() => {
    const groups = new Map<string, QuestionMeta[]>()
    for (const q of questions) {
      const key = `${q.task}|${q.viewer_id}`
      groups.set(key, [...(groups.get(key) ?? []), q])
    }
    return [...groups.values()]
  }, [questions])

  const counts: Partial<Record<AppKey, number>> = ws?.granted ? {
    mail: ws.mail.length, chat: ws.chat.length, docs: ws.docs.length, tasks: ws.tasks.length,
    approvals: ws.approvals.length, outbox: outbox?.visible_reminders ?? 0,
  } : {}

  return (
    <div className="suite">
      <header className="bar">
        <div className="logo"><span className="mark">C</span> Chief <em>workspace</em></div>
        <div className="clockbar" aria-label="Clock stops">
          {stops.map((s) => (
            <button key={s.id} className={`tick ${s.id === qid ? 'on' : ''} ${s.granted ? s.buses ?? '' : 'denied'}`}
              onClick={() => setQid(s.id)} title={s.granted ? `${s.action} · ${s.state}` : 'no access'}>
              <b>{s.clock}</b>
              <span>{s.granted ? (s.leena_must_act ? 'act' : 'done') : '—'}</span>
            </button>
          ))}
        </div>
        <select className="case" value={qid} onChange={(e) => setQid(e.target.value)} aria-label="Case">
          {cases.map((g) => (
            <optgroup key={g[0].task + g[0].viewer_id} label={`Task ${g[0].task} · ${g[0].viewer}`}>
              {g.map((q) => <option key={q.id} value={q.id}>{short(q.at)} · {q.id}{q.id === PILOT ? ' (pilot)' : ''}</option>)}
            </optgroup>
          ))}
        </select>
        <div className="who" title={me.email}>{me.name}<small>{me.role} · <button className="link" onClick={onLogout}>sign out</button></small></div>
      </header>

      <nav className="rail">
        {APPS.map((a) => (
          <button key={a.key} className={app === a.key ? 'on' : ''} onClick={() => { setApp(a.key); setFocus(null) }}>
            <span className="g">{a.glyph}</span>
            <span className="l">{a.label}</span>
            {counts[a.key] ? <span className="n">{counts[a.key]}</span> : null}
          </button>
        ))}
      </nav>

      <main className="stage">
        {error && <div className="error">{error}</div>}
        <AppView app={app} brief={brief} ws={ws} day={day} stops={stops} qid={qid} focus={focus}
          outbox={outbox} onOpen={open} onCase={setQid} onReset={reset} />
      </main>

      <ChiefPanel brief={brief} approval={approval} onApprove={approve} onOpen={open} where={where}
        onEdit={() => { setApp('mail'); setFocus('__drafts') }} onHub={() => setApp('hub')}
        onOutbox={() => { api<OutboxState>('/api/outbox').then(setOutbox); setApp('outbox') }} />
    </div>
  )
}
