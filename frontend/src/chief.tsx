import { useEffect, useRef, useState } from 'react'
import type { AgentInfo, ApproveResult, Brief, ChatResult, Evidence, Proposal, TraceStep } from './types'
import { ACTION_LABEL, api, inr, short, streamSSE, type AppKey } from './util'

type Topic = 'overview' | 'agreement' | 'price' | 'approval' | 'followup' | 'next' | 'day'

// Offline answers come straight from the engine; agent answers come from the Gemini + LangGraph run.
type Turn =
  | { kind: 'engine'; topic: Topic; ask: string }
  | { kind: 'agent'; ask: string; res?: ChatResult; error?: string; resumed?: ChatResult; live?: { text: string; steps: TraceStep[] } }

const SUGGEST = [
  'Did we actually reserve the buses?',
  'Is 8% the full increase?',
  'What did the VP approve, and on which version?',
  'Which Kavya should we trust?',
  'What did “done” mean here?',
  'Prepare the reminder and the supplier draft',
]

type Props = {
  brief: Brief | null
  approval: ApproveResult | null
  where: Map<string, AppKey>
  onApprove: () => void
  onOpen: (id: string) => void
  onEdit: () => void
  onHub: () => void
  onOutbox: () => void
}

export function ChiefPanel({ brief, approval, where, onApprove, onOpen, onEdit, onOutbox }: Props) {
  const [info, setInfo] = useState<AgentInfo | null>(null)
  const [model, setModel] = useState('')
  const [turns, setTurns] = useState<Turn[]>([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const end = useRef<HTMLDivElement>(null)

  useEffect(() => {
    api<AgentInfo>('/api/agent').then((i) => { setInfo(i); setModel(i.default) }).catch(() => setInfo(null))
  }, [])
  useEffect(() => {
    if (brief) setTurns([{ kind: 'engine', topic: 'overview', ask: brief.question.text }])
  }, [brief])
  useEffect(() => { end.current?.scrollIntoView({ behavior: 'smooth', block: 'end' }) }, [turns, approval, busy])

  const agentOn = !!info?.available && !!brief?.access.granted
  const asked = useRef(false)
  useEffect(() => {
    // Deep link: ?ask=<question> sends one question once the agent is ready.
    const q = new URLSearchParams(location.search).get('ask')
    if (q && agentOn && model && !asked.current && turns.length === 1) { asked.current = true; send(q) }
  }) // eslint-disable-line react-hooks/exhaustive-deps

  const send = async (message: string) => {
    if (!brief || !message.trim() || busy) return
    const history = turns.flatMap((t) => t.kind === 'agent' && t.res
      ? [{ role: 'user', text: t.ask }, { role: 'model', text: t.res.answer }] : [])
    const idx = turns.length
    setTurns((t) => [...t, { kind: 'agent', ask: message }])
    setText('')
    setBusy(true)
    const patch = (f: (x: Extract<Turn, { kind: 'agent' }>) => Partial<Extract<Turn, { kind: 'agent' }>>) =>
      setTurns((t) => t.map((x, i) => (i === idx && x.kind === 'agent' ? { ...x, ...f(x) } : x)))
    try {
      // Streamed: graph steps and answer tokens appear as they happen; 'final' carries the checked result.
      await streamSSE(`/api/chat/stream/${brief.question.id}`, { message, history, model }, (ev) => {
        if (ev.type === 'token') patch((x) => ({ live: { text: (x.live?.text ?? '') + ev.text, steps: x.live?.steps ?? [] } }))
        else if (ev.type === 'reset') patch((x) => ({ live: { text: '', steps: x.live?.steps ?? [] } }))
        else if (ev.type === 'step') patch((x) => ({ live: { text: x.live?.text ?? '', steps: [...(x.live?.steps ?? []), ev] } }))
        else if (ev.type === 'final') patch(() => ({ res: ev.result as ChatResult, live: undefined }))
        else if (ev.type === 'error') patch(() => ({ error: ev.error }))
      })
    } catch (e) {
      patch(() => ({ error: String(e) }))
    } finally { setBusy(false) }
  }

  const decide = async (idx: number, thread: string, decision: 'approve' | 'reject') => {
    const resumed = await api<ChatResult>(`/api/chat/resume/${thread}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ decision }),
    })
    setTurns((t) => t.map((x, i) => (i === idx && x.kind === 'agent' ? { ...x, resumed } : x)))
  }

  return (
    <aside className="chief">
      <div className="chief-head">
        <span className="mark">C</span>
        <div className="grow"><b>Chief</b><small>{agentOn ? 'Agent · RAG · LangGraph' : 'Offline engine'} · {brief?.question.clock ?? '…'}</small></div>
        {info?.available && (
          <select className="model" value={model} onChange={(e) => setModel(e.target.value)} title="auto: small model for short questions, big model for big ones">
            {info.models.map((m) => <option key={m} value={m}>{m === 'auto' ? `auto (${info.tiers?.small ?? 'small'} / ${info.tiers?.big ?? 'big'})` : m}</option>)}
          </select>
        )}
      </div>

      <div className="chief-body">
        {brief && turns.map((t, i) => (
          <div key={i} className="turn">
            <div className="bubble me">{t.ask}</div>
            {t.kind === 'engine' && <>
              <Answer topic={t.topic} brief={brief} where={where} onOpen={onOpen} />
              {t.topic === 'overview' && <div className="engine-note">Instant answer from the offline engine{agentOn ? '. Ask anything below and the agent will dig in.' : '.'}</div>}
            </>}
            {t.kind === 'agent' && !t.res && !t.error && <Live live={t.live} where={where} onOpen={onOpen} />}
            {t.kind === 'agent' && t.error && <div className="bubble chief-says denied">Agent error: {t.error}</div>}
            {t.kind === 'agent' && t.res && (
              <AgentAnswer res={t.res} resumed={t.resumed} where={where} onOpen={onOpen} onOutbox={onOutbox}
                onDecide={(d) => decide(i, t.res!.thread, d)} />
            )}
          </div>
        ))}

        {!agentOn && brief?.access.granted && brief.drafts && (brief.drafts.internal_reminder || brief.drafts.supplier || brief.graded.next?.reminder === 'cancel') && (
          <ApprovalCard brief={brief} approval={approval} onApprove={onApprove} onEdit={onEdit} />
        )}
        <div ref={end} />
      </div>

      {agentOn ? (
        <>
          <div className="chips">
            {SUGGEST.map((c) => <button key={c} disabled={busy} onClick={() => send(c)}>{c}</button>)}
          </div>
          <form className="ask-box" onSubmit={(e) => { e.preventDefault(); send(text) }}>
            <textarea rows={2} value={text} placeholder={`Ask Chief about this renewal, as ${brief?.question.viewer.name ?? ''} at ${brief?.question.clock ?? ''}…`}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(text) } }} />
            <button className="primary" disabled={busy || !text.trim()}>Ask</button>
          </form>
        </>
      ) : (
        <div className="chips">
          {brief?.access.granted && (['agreement', 'price', 'approval', 'followup', 'next'] as Topic[]).map((k) => (
            <button key={k} onClick={() => setTurns((t) => [...t, { kind: 'engine', topic: k, ask: ENGINE_ASK[k] }])}>{ENGINE_ASK[k]}</button>
          ))}
        </div>
      )}
      <div className="chief-foot">
        {info && !info.available && <>Agent off: {info.key_name} not found in .env. </>}
        Chief asks before anything is recorded. Nothing is ever sent.
      </div>
    </aside>
  )
}

const ENGINE_ASK: Record<string, string> = {
  agreement: 'Which agreement applies?', price: 'What is the real increase?', approval: 'What did the VP approve?',
  followup: 'What did “done” mean?', next: 'Who needs to do what before five?',
}

function Live({ live, where, onOpen }: { live?: { text: string; steps: TraceStep[] }; where: Map<string, AppKey>; onOpen: (id: string) => void }) {
  const last = live?.steps[live.steps.length - 1]
  return (
    <div className="bubble chief-says thinking">
      {live?.text ? <Rich text={live.text} where={where} onOpen={onOpen} /> : <><span className="dot" /><span className="dot" /><span className="dot" /></>}
      <div className="live-step">{last ? `${NODE_LABEL[last.node] ?? last.node}: ${last.detail}` : 'gate → rewrite → route → retrieve → agent → verify'}{live?.text ? ' · checking…' : ''}</div>
    </div>
  )
}

const NODE_LABEL: Record<string, string> = {
  gate: 'Access gate', rewrite: 'Query rewrite', route: 'Model route', cache: 'Cache', retrieve: 'Retrieve (RAG)', agent: 'Agent (Gemini)', tools: 'Tool', verify: 'Verify', propose: 'Ask a person', act: 'Act (simulated)',
}

function AgentAnswer({ res, resumed, where, onOpen, onDecide, onOutbox }: {
  res: ChatResult; resumed?: ChatResult; where: Map<string, AppKey>; onOpen: (id: string) => void
  onDecide: (d: 'approve' | 'reject') => void; onOutbox: () => void
}) {
  const trace = (resumed ?? res).trace
  const result = resumed?.result
  return (
    <div className={`bubble chief-says ${res.granted ? '' : 'denied'}`}>
      <Rich text={res.answer} where={where} onOpen={onOpen} />
      {res.granted && <Meta res={res} />}
      {res.verified && (
        <div className={`checked ${res.verified.ok ? '' : 'warn'}`}>
          {res.verified.ok ? '✓ Verified: ' + res.verified.checks.join(' · ')
            : '⚠ The agent’s reply failed the check (' + res.verified.checks.join('; ') + '). Showing the engine’s answer instead.'}
        </div>
      )}
      <details className="trace">
        <summary>How Chief worked · {trace.length} steps{res.model ? ` · ${res.model}` : ''}</summary>
        <ol>
          {trace.map((s, i) => (
            <li key={i} className={`n-${s.node}`}>
              <b>{NODE_LABEL[s.node] ?? s.node}</b> {s.detail}{s.ms ? <em> · {(s.ms / 1000).toFixed(1)}s</em> : null}
              {s.ids && s.ids.length > 0 && <div className="ids">{s.ids.map((id) => <button key={id} className="src" disabled={!where.has(id)} onClick={() => onOpen(id)}>{id.slice(0, 7)}</button>)}</div>}
            </li>
          ))}
        </ol>
        {Object.keys(res.timings ?? {}).length > 0 && <Timings t={(resumed ?? res).timings} />}
      </details>
      {res.waiting_for_approval && res.proposal && !result && <ProposalCard p={res.proposal} onDecide={onDecide} />}
      {result && (
        <div className="ap-done">
          {result.recorded ? <>
            <div className="ap-status">{result.outcome?.duplicate ? 'Same event seen before: nothing new created.' : result.outcome?.changes.join(' · ')}</div>
            <div className="ap-sub">Chief re-read the outbox</div>
            <ul className="checks">{result.checks?.map((c, i) => <li key={i} className={c.ok ? 'ok' : 'bad'}>{c.ok ? '✓' : '✗'} {c.text}</li>)}</ul>
            <button className="ghost" onClick={onOutbox}>Open outbox</button>
          </> : <div className="ap-status">{result.text}</div>}
        </div>
      )}
    </div>
  )
}

function ProposalCard({ p, onDecide }: { p: Proposal; onDecide: (d: 'approve' | 'reject') => void }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="approval">
      <div className="ap-head">The graph is paused. Record these for review?</div>
      <ul>
        {p.reminder && <li><span className="tag">Reminder · {p.reminder_operation}</span> to {p.reminder.to_name}{p.ring ? ` at ${short(p.ring)}` : ''}{p.reminder.surface_now ? ' · overdue, show now' : ''}</li>}
        {!p.reminder && p.reminder_operation === 'cancel' && <li><span className="tag">Reminder · cancel</span> the buses are handled; stop the live reminder</li>}
        {p.supplier_draft && <li><span className="tag">Draft</span> “{p.supplier_draft.subject}” to {p.supplier_draft.to}, capacity only</li>}
        {p.privacy_block && <li className="bad">Supplier draft withheld: {p.privacy_block}</li>}
      </ul>
      {open && <div className="drafts-peek">
        {p.reminder && <pre>{p.reminder.body}</pre>}
        {p.supplier_draft && <pre>{p.supplier_draft.body}</pre>}
      </div>}
      <div className="ap-btns">
        <button className="primary" onClick={() => onDecide('approve')}>Approve</button>
        <button onClick={() => onDecide('reject')}>Reject</button>
        <button className="link" onClick={() => setOpen(!open)}>{open ? 'Hide' : 'Read'} drafts</button>
      </div>
    </div>
  )
}

// Light markdown: headings, bullets, **bold**, `code`, and [record ids] as clickable chips.
function Rich({ text, where, onOpen }: { text: string; where: Map<string, AppKey>; onOpen: (id: string) => void }) {
  const inline = (s: string, key: number) => {
    const out: React.ReactNode[] = []
    const re = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]*x[0-9a-f]{12}[^\]]*\])/g
    let last = 0, m: RegExpExecArray | null, n = 0
    while ((m = re.exec(s))) {
      if (m.index > last) out.push(s.slice(last, m.index))
      const tok = m[0]
      if (tok.startsWith('**')) out.push(<b key={n++}>{tok.slice(2, -2)}</b>)
      else if (tok.startsWith('`')) out.push(<code key={n++}>{tok.slice(1, -1)}</code>)
      else {
        const ids = tok.match(/x[0-9a-f]{12}/g) ?? []
        out.push(<span key={n++} className="cites">{ids.map((id) => (
          <button key={id} className="src" disabled={!where.has(id)} onClick={() => onOpen(id)} title={id}>{id.slice(0, 7)}</button>
        ))}</span>)
      }
      last = m.index + tok.length
    }
    if (last < s.length) out.push(s.slice(last))
    return <span key={key}>{out}</span>
  }
  const blocks: React.ReactNode[] = []
  let list: React.ReactNode[] = []
  const flush = () => { if (list.length) { blocks.push(<ul key={blocks.length} className="rich-ul">{list}</ul>); list = [] } }
  text.split('\n').forEach((raw, i) => {
    const line = raw.trimEnd()
    if (/^\s*[-*]\s+/.test(line)) { list.push(<li key={i}>{inline(line.replace(/^\s*[-*]\s+/, ''), i)}</li>); return }
    flush()
    if (!line.trim()) return
    if (/^#{1,4}\s/.test(line)) blocks.push(<h4 key={i}>{inline(line.replace(/^#+\s/, ''), i)}</h4>)
    else blocks.push(<p key={i}>{inline(line, i)}</p>)
  })
  flush()
  return <div className="rich">{blocks}</div>
}

function Sources({ items, where, onOpen }: { items: Evidence[]; where: Map<string, AppKey>; onOpen: (id: string) => void }) {
  if (!items.length) return null
  return (
    <div className="sources">
      <span>Read {items.length} record{items.length > 1 ? 's' : ''}</span>
      {items.map((e, i) => (
        <button key={i} className="src" disabled={!where.has(e.id)} onClick={() => onOpen(e.id)} title={e.claim}>
          {e.table} · {e.id.slice(0, 7)}
        </button>
      ))}
    </div>
  )
}

function Answer({ topic, brief, where, onOpen }: { topic: Topic; brief: Brief; where: Map<string, AppKey>; onOpen: (id: string) => void }) {
  if (!brief.access.granted) {
    return <div className="bubble chief-says denied">I can't answer this for {brief.question.viewer.name ?? 'this viewer'}: {brief.access.reason}. I show no task details.</div>
  }
  const h = brief.headline!, g = brief.graded, step = (k: string) => brief.steps?.find((s) => s.key === k)
  const ev = (k: string) => step(k)?.evidence ?? []
  const rej = (k: string) => step(k)?.rejected ?? []

  let body: React.ReactNode
  let used: Evidence[] = []
  let skipped = 0
  switch (topic) {
    case 'overview':
      used = ['followup', 'price', 'next'].flatMap(ev)
      skipped = brief.steps?.reduce((n, s) => n + s.rejected.length, 0) ?? 0
      body = (<>
        <p className={`verdict-line ${h.buses.status}`}><b>{h.buses.text.split('. ')[0]}.</b> {h.buses.text.split('. ').slice(1).join('. ')}</p>
        <p><b>Real yearly increase{brief.price_table ? `: ${brief.price_table.percent.toFixed(2)}%` : ''}.</b> {h.price.text}</p>
        <p><b>{brief.responsible?.name}</b> is responsible now ({brief.responsible?.why}). Next: <b>{ACTION_LABEL[h.action]}</b>. {h.action_text}</p>
      </>)
      break
    case 'agreement': {
      const a = brief.agreement!, p = brief.price_table
      used = ev('agreement'); skipped = rej('agreement').length
      body = <p>Start from the task's source: <b>{a.title}</b>, schedule <b>{a.lot}</b>. Riders in effect: {g.agreement?.riders && (g.agreement.riders as string[]).length ? (g.agreement.riders as string[]).join(', ') : 'none'}.
        Only offers from <b>{a.sender}</b> count, and the HOLD goes to <b>{a.desk}</b>.{p && <> Signed {inr(p.original)}/yr; paying {inr(p.current)}/yr today.</>}</p>
      break
    }
    case 'price': {
      const p = brief.price_table
      used = ev('price'); skipped = rej('price').length
      body = p ? <p>Against what we pay today ({inr(p.current)}), the latest valid offer is {inr(p.offer_annual)} a year: <b>+{inr(p.increase)} ({p.percent.toFixed(2)}%)</b>. One-time charges are kept out of the yearly figure; year one comes to {inr(p.year_one)}.</p>
        : <p>No valid supplier quote is on record at this time.</p>
      break
    }
    case 'approval': {
      const d = brief.approval_detail!
      used = ev('approval'); skipped = rej('approval').length
      body = <p>VP {d.vp_person?.name ?? '—'}: <b>{d.vp_decision ?? 'no sign-off on this quote'}</b>. Finance {d.finance_person?.name ?? '—'}: <b>{d.finance_decision ?? 'no sign-off on this quote'}</b>.
        Over the limit: <b>{String(g.approval?.over_limit ?? '—')}</b>, cleared: <b>{String(g.approval?.cleared ?? false)}</b>.
        {d.instruction ? <> Latest VP instruction: “{d.instruction}”{g.approval?.paused ? ' (supplier contact is paused).' : '.'}</> : ' No VP instruction on this task.'}</p>
      break
    }
    case 'followup': {
      const f = g.followup!
      used = ev('followup'); skipped = rej('followup').length
      body = <p>Owner when the emails went out: <b>{brief.responsible?.name}</b> ({brief.responsible?.why}). Follow-up is <b>{String(f.state)}</b>.
        {f.receipt ? <> Delivery record {String(f.receipt)} shows the HOLD reached the desk.</> : <> No delivered email from the owner or lead to {brief.agreement?.desk} starts with “HOLD {brief.agreement?.lot} / ”. A “Done” in chat is not a delivery record.</>}</p>
      break
    }
    case 'next': {
      const n = g.next!
      used = ev('next'); skipped = rej('next').length
      body = <p><b>{ACTION_LABEL[n.action]}.</b> {h.action_text} Reminder: <b>{n.reminder}</b>{n.ring ? ` · rings ${short(n.ring)} for ${brief.drafts?.internal_reminder?.to_name ?? brief.responsible?.name}` : ''}. {h.minutes_left > 0 ? `${h.minutes_left} min to the ${short(h.cutoff)} cut-off.` : ''}</p>
      break
    }
    case 'day':
      body = <p>I've opened <b>Start my day</b> in Hub: every case you ask about, sorted into Needs you, Slipping and Handled at {brief.question.clock}.</p>
  }
  return (
    <div className="bubble chief-says">
      {body}
      <Sources items={used} where={where} onOpen={onOpen} />
      {topic !== 'day' && <div className="checked">✓ Checked against records up to {brief.question.clock}{skipped ? ` · ${skipped} look-alike record${skipped > 1 ? 's' : ''} rejected` : ''}</div>}
    </div>
  )
}

function ApprovalCard({ brief, approval, onApprove, onEdit }: { brief: Brief; approval: ApproveResult | null; onApprove: () => void; onEdit: () => void }) {
  const r = brief.drafts!.internal_reminder, s = brief.drafts!.supplier, op = brief.graded.next!.reminder
  return (
    <div className="approval">
      <div className="ap-head">Record these for review?</div>
      <ul>
        {r && <li><span className="tag">Reminder · {op}</span> to {r.to_name}{r.ring ? ` at ${short(r.ring)}` : ''}{r.surface_now ? ' · overdue, show now' : ''}</li>}
        {!r && op === 'cancel' && <li><span className="tag">Reminder · cancel</span> the buses are handled; stop the live reminder</li>}
        {s && <li><span className="tag">Draft</span> “{s.subject}” to {s.to}, capacity only</li>}
        {brief.drafts!.privacy_block && <li className="bad">Supplier draft withheld: {brief.drafts!.privacy_block}</li>}
      </ul>
      {!approval && (
        <div className="ap-btns">
          <button className="primary" onClick={onApprove}>Approve</button>
          <button onClick={onEdit}>Edit</button>
        </div>
      )}
      {approval && (
        <div className="ap-done">
          <div className="ap-status">{approval.outcome.duplicate ? 'Same event seen before: nothing new created.' : approval.outcome.changes.join(' · ') || 'Recorded: no change needed.'}</div>
          <div className="ap-sub">Chief re-read the outbox</div>
          <ul className="checks">{approval.checks.map((c, i) => <li key={i} className={c.ok ? 'ok' : 'bad'}>{c.ok ? '✓' : '✗'} {c.text}</li>)}</ul>
          <button className="ghost" onClick={onApprove}>Replay same event</button>
        </div>
      )}
    </div>
  )
}

function Meta({ res }: { res: ChatResult }) {
  const rw = res.rewrite ?? {}
  return (
    <div className="meta-row">
      <div className="mr-line">
        {res.tier && <span className={`pill tier-${res.tier}`} title={res.route ?? ''}>{res.tier} · {res.model_used ?? ''}</span>}
        {res.cache_hit && <span className="pill ok">{res.cache} cache</span>}
        {res.total_ms !== null && <span className={`pill ${res.within_budget ? '' : 'warn'}`} title={`budget ${res.budget_ms} ms`}>{res.total_ms >= 1000 ? `${(res.total_ms / 1000).toFixed(1)} s` : `${res.total_ms} ms`}</span>}
        {res.ttft_ms !== null && <span className="pill">first word {res.ttft_ms} ms</span>}
        <span className="pill">{res.llm_calls} model call{res.llm_calls === 1 ? '' : 's'}</span>
        {res.tokens && res.tokens.input > 0 && <span className="pill">{res.tokens.input} in / {res.tokens.output} out tokens</span>}
        {res.verified?.fallback && <span className="pill warn">engine answer</span>}
        {res.tools_backend.length > 0 && <span className="pill">tools via {res.tools_backend.join(' + ')}</span>}
        {(rw.intents ?? []).map((i) => <span key={i} className="pill step">{i}</span>)}
      </div>
      {rw.standalone_question && rw.mode?.startsWith('model') && <div className="mr-rw">Rewritten: “{rw.standalone_question}”</div>}
      {res.trace_url && <div className="mr-rw"><a href={res.trace_url} target="_blank" rel="noreferrer">Open trace in Langfuse ↗</a></div>}
      {res.degraded.length > 0 && <div className="mr-deg">⚠ Degraded: {res.degraded.join(' · ')}</div>}
    </div>
  )
}

function Timings({ t }: { t: Record<string, number> }) {
  const total = Object.values(t).reduce((a, b) => a + b, 0) || 1
  return (
    <div className="timings">
      {Object.entries(t).map(([k, v]) => (
        <div key={k} className="tm-row"><span>{k}</span><div className="tm-bar"><i style={{ width: `${Math.max(2, (v / total) * 100)}%` }} /></div><b>{v} ms</b></div>
      ))}
    </div>
  )
}
