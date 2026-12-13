import { Fragment, useEffect, useMemo, useState } from 'react'
import type { AgentInfo, Brief, ChiefMark, Day, DayItem, EvalReport, OutboxState, Stop, Workspace } from './types'
import { ACTION_LABEL, api, inr, short, show, type AppKey } from './util'

type Props = {
  app: AppKey; brief: Brief | null; ws: Workspace | null; day: Day | null; stops: Stop[]; qid: string
  focus: string | null; outbox: OutboxState | null
  onOpen: (id: string) => void; onCase: (qid: string) => void; onReset: () => void
}

export function AppView(p: Props) {
  if (p.app === 'quality') return <Quality />
  if (!p.brief) return <div className="empty">Loading…</div>
  if (!p.brief.access.granted || !p.ws?.granted) {
    return (
      <div className="locked">
        <h1>No access. <em>Nothing to show.</em></h1>
        <p>{p.brief.question.viewer.name ?? p.brief.question.viewer.id} has no current grant for this task's room at {p.brief.question.clock}. All five answers are null and no task records are shown.</p>
      </div>
    )
  }
  switch (p.app) {
    case 'hub': return <Hub {...p} />
    case 'brief': return <BriefView {...p} />
    case 'mail': return <Mail {...p} />
    case 'chat': return <Chat {...p} />
    case 'docs': return <Docs {...p} />
    case 'tasks': return <Tasks {...p} />
    case 'approvals': return <Approvals {...p} />
    case 'outbox': return <Outbox {...p} />
  }
}

function Mark({ m }: { m?: ChiefMark }) {
  if (!m) return null
  const label = m.kind === 'used' ? 'Chief used' : m.kind === 'rejected' ? 'Chief rejected' : 'Looks right, isn’t'
  return <span className={`mk ${m.kind}`} title={m.note}>{label}</span>
}

function Why({ m }: { m?: ChiefMark }) {
  if (!m) return null
  return <div className={`why ${m.kind}`}><b>{m.kind === 'used' ? 'Why Chief used this' : m.kind === 'rejected' ? 'Why Chief rejected this' : 'Why this misleads'}:</b> {m.note}</div>
}

function useFocus<T extends { id: string }>(rows: T[], focus: string | null) {
  const [sel, setSel] = useState<string | null>(null)
  useEffect(() => {
    if (focus && rows.some((r) => r.id === focus)) setSel(focus)
    else if (!sel || !rows.some((r) => r.id === sel)) setSel(rows[0]?.id ?? null)
  }, [focus, rows]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (sel) document.getElementById('row-' + sel)?.scrollIntoView({ block: 'nearest' }) }, [sel])
  return [rows.find((r) => r.id === sel) ?? null, setSel] as const
}

function Title({ a, b }: { a: string; b: string }) {
  return <h1 className="title">{a} <em>{b}</em></h1>
}

/* ---------- Hub: start my day ---------- */
function Hub({ day, brief, onCase, stops }: Props) {
  const col = (key: keyof Day['columns'], label: string, hint: string) => (
    <div className={`col ${key}`}>
      <div className="col-h">{label}<span>{day?.columns[key].length ?? 0}</span></div>
      <p className="hint">{hint}</p>
      {day?.columns[key].map((i: DayItem) => (
        <button key={i.task} className="daycard" onClick={() => onCase(i.qid)}>
          <div className="dc-t">{i.title}</div>
          <div className="dc-a">{ACTION_LABEL[i.action]} · {i.owner}</div>
          <div className="dc-b"><b>Because</b> {i.because}</div>
          <div className="dc-m">asked {i.clock}{i.minutes_left > 0 && i.action !== 'closed' ? ` · ${i.minutes_left} min left` : ''}</div>
        </button>
      ))}
      {!day?.columns[key].length && <div className="none">Nothing here.</div>}
    </div>
  )
  return (
    <div className="hub">
      <Title a={`Good afternoon, ${brief!.question.viewer.name?.split(' ')[0]}.`} b="Your day, sorted." />
      <p className="lede">What needs you, what's slipping, and why, as of {day?.clock}. Each card is read at this clock, never ahead of it.</p>
      <div className="day">
        {col('needs_you', 'Needs you', 'A person must act before the cut-off.')}
        {col('slipping', 'Slipping', 'A promise was missed or the window closed.')}
        {col('handled', 'Handled', 'A valid HOLD reached the desk.')}
      </div>
      <h2 className="sub">Live test <em>for this case</em></h2>
      <div className="stoprow">
        {stops.map((s) => (
          <button key={s.id} className={`stopcard ${s.id === brief!.question.id ? 'on' : ''}`} onClick={() => onCase(s.id)}>
            <b>{s.clock}</b>
            <span>{s.granted ? ACTION_LABEL[s.action ?? ''] : 'no access'}</span>
            <span className={s.leena_must_act ? 'act' : 'ok'}>{s.granted ? (s.leena_must_act ? 'Leena still needs to act' : 'No action needed') : '—'}</span>
          </button>
        ))}
      </div>
    </div>
  )
}

/* ---------- Brief: the five steps as one document ---------- */
function BriefView({ brief, stops, qid, onOpen }: Props) {
  const b = brief!, h = b.headline!
  const i = stops.findIndex((s) => s.id === qid)
  const cur = i >= 0 ? stops[i] : null
  return (
    <div className="doc">
      <div className="eyebrow">{b.agreement?.title} · {b.question.clock}</div>
      <Title a="Are the buses booked?" b={h.buses.status === 'reserved' ? 'Yes.' : h.buses.status === 'expired' ? 'No, window missed.' : 'Not yet.'} />
      <p className="lede">“{b.question.text}” asked by {b.question.viewer.name}</p>

      {cur && cur.changes.length > 0 && (
        <div className="changed">
          <b>What changed since {stops[i - 1]?.clock}</b>
          <ul>{cur.changes.map((c) => <li key={c.group + c.field}>{c.label}: <s>{show(c.from)}</s> → <span>{show(c.to)}</span></li>)}</ul>
        </div>
      )}

      <div className="tiles">
        <div className={`tile ${h.buses.status}`}><span>Buses</span><b>{h.buses.status === 'reserved' ? 'Reserved' : h.buses.status === 'expired' ? 'Missed' : 'Not reserved'}</b><p>{h.buses.text}</p></div>
        <div className="tile"><span>Real yearly increase</span><b>{b.price_table ? `${b.price_table.percent.toFixed(2)}%` : '—'}</b><p>{h.price.text}</p></div>
        <div className="tile"><span>Responsible now</span><b>{b.responsible?.name}</b><p>{ACTION_LABEL[h.action]}: {h.action_text}</p></div>
      </div>

      {b.price_table && <PriceTable p={b.price_table} />}

      {b.steps?.map((s) => (
        <details key={s.key} className="step" open={s.key === 'followup' || s.key === 'next'}>
          <summary>{s.title}<span>{s.evidence.length} used · {s.rejected.length} rejected</span></summary>
          {s.values && <table className="kv"><tbody>{Object.entries(s.values).map(([k, v]) => <tr key={k}><td>{k}</td><td><code>{show(v)}</code></td></tr>)}</tbody></table>}
          {s.evidence.map((e, n) => <div key={n} className="line used"><button onClick={() => onOpen(e.id)}>{e.table} · {e.id}</button> {e.claim}</div>)}
          {s.rejected.map((r, n) => <div key={n} className="line rejected"><button onClick={() => onOpen(r.id)}>{r.table} · {r.id}</button> {r.reason}</div>)}
        </details>
      ))}

      {b.tempting && b.tempting.length > 0 && (
        <>
          <h2 className="sub">Tempting <em>mistakes</em></h2>
          {b.tempting.map((t) => <div key={t.id} className="tempt"><button onClick={() => onOpen(t.id)}>“{t.looks_like}”</button><p>{t.reality}</p></div>)}
        </>
      )}

      <details className="step">
        <summary>Checker row (JSONL)<span>graded</span></summary>
        <pre className="json">{JSON.stringify(b.graded, null, 1)}</pre>
      </details>
    </div>
  )
}

function PriceTable({ p }: { p: NonNullable<Brief['price_table']> }) {
  return (
    <table className="money">
      <thead><tr><th>Original vs today vs latest valid offer</th><th>Per year</th><th>Counted</th></tr></thead>
      <tbody>
        <tr className="sec"><td colSpan={3}>Signed and paying today</td></tr>
        <tr><td>Original agreement · fleet</td><td>{inr(p.original)}</td><td>yes</td></tr>
        {p.rider_lines.map((r) => <tr key={r.rider}><td>Rider {r.series} · standby</td><td>{inr(r.standby)}</td><td>yes</td></tr>)}
        <tr className="tot"><td>Current annual charge</td><td>{inr(p.current)}</td><td></td></tr>
        <tr className="sec"><td colSpan={3}>Latest valid offer · recurring</td></tr>
        {p.recurring.map((r) => <tr key={r.item} className={r.counted ? '' : 'off'}><td>{r.item}</td><td>{inr(r.annual)}</td><td>{r.counted ? 'yes' : 'excluded'}</td></tr>)}
        <tr className="tot"><td>Offer annual</td><td>{inr(p.offer_annual)}</td><td></td></tr>
        <tr className="sec"><td colSpan={3}>Latest valid offer · paid once</td></tr>
        {p.one_time.map((r) => <tr key={r.item} className={r.counted ? '' : 'off'}><td>{r.item}</td><td>{inr(r.amount)}</td><td>{r.counted ? 'year one' : 'excluded'}</td></tr>)}
        <tr className="tot hi"><td>Yearly increase</td><td>{inr(p.increase)} · {p.percent.toFixed(2)}%</td><td></td></tr>
        <tr className="tot"><td>Year-one total</td><td>{inr(p.year_one)}</td><td></td></tr>
      </tbody>
      {p.limit_bps !== null && <caption>Internal policy, never shared with the supplier: {(p.limit_bps / 100).toFixed(2)}% and year one {inr(p.year_one_limit ?? 0)}.</caption>}
    </table>
  )
}

/* ---------- Mail ---------- */
function Mail({ ws, focus, brief }: Props) {
  const rows = ws!.mail
  const [cur, setSel] = useFocus(rows, focus === '__drafts' ? null : focus)
  const [drafts, setDrafts] = useState(focus === '__drafts')
  useEffect(() => { setDrafts(focus === '__drafts') }, [focus])
  const d = brief!.drafts
  return (
    <div className="split">
      <div className="list">
        <div className="list-h"><button className={!drafts ? 'on' : ''} onClick={() => setDrafts(false)}>Inbox &amp; sent <span>{rows.length}</span></button><button className={drafts ? 'on' : ''} onClick={() => setDrafts(true)}>Drafts by Chief</button></div>
        {!drafts && rows.map((m) => (
          <button id={'row-' + m.id} key={m.id} className={`row ${cur?.id === m.id ? 'on' : ''}`} onClick={() => setSel(m.id)}>
            <div className="r1"><b>{m.sender_name ?? m.sender}</b><span>{m.clock}</span></div>
            <div className="r2">{m.subject}</div>
            <div className="r3">{m.body.split('\n')[0]}</div>
            <div className="r4"><span className={`dl ${m.delivery}`}>{m.delivery}</span><Mark m={m.chief} /></div>
          </button>
        ))}
        {drafts && <div className="hint pad">Prepared by Chief for a person to review. Simulated: never sent.</div>}
      </div>
      <div className="reader">
        {drafts ? (
          <>
            {d?.supplier ? (
              <div className="compose">
                <div className="c-h">Supplier draft · capacity only</div>
                <div className="c-m"><span>From</span>{d.supplier.from}</div>
                <div className="c-m"><span>To</span>{d.supplier.to}</div>
                <div className="c-m"><span>Subject</span>{d.supplier.subject}</div>
                <pre>{d.supplier.body}</pre>
                <div className="c-f">{d.supplier.status} · privacy check passed: no prices, limits, approvals or notes</div>
              </div>
            ) : <p className="hint">No supplier draft at this clock{d?.privacy_block ? `: ${d.privacy_block}` : '.'}</p>}
            {d?.internal_reminder ? (
              <div className="compose">
                <div className="c-h">Internal reminder · {d.internal_reminder.operation}</div>
                <div className="c-m"><span>To</span>{d.internal_reminder.to_name} &lt;{d.internal_reminder.to}&gt;</div>
                <div className="c-m"><span>Rings</span>{short(d.internal_reminder.ring)}{d.internal_reminder.surface_now ? ' (already passed: show now)' : ''}</div>
                <pre>{d.internal_reminder.body}</pre>
                <div className="c-f">{d.internal_reminder.status}</div>
              </div>
            ) : <p className="hint">No reminder needed{brief!.graded.next?.reminder === 'cancel' ? ': the live reminder is cancelled.' : '.'}</p>}
          </>
        ) : cur ? (
          <article className="msg">
            <h2>{cur.subject}</h2>
            <div className="meta"><b>{cur.sender_name ?? 'External'}</b> &lt;{cur.sender}&gt;<br />to {cur.to_name ?? ''} &lt;{cur.to}&gt; · {cur.clock} · <span className={`dl ${cur.delivery}`}>{cur.delivery}</span></div>
            <Why m={cur.chief} />
            <pre>{cur.body}</pre>
            {cur.files?.length ? <div className="files">Attached: {cur.files.map((f) => <code key={f}>{f}</code>)}</div> : null}
          </article>
        ) : <p className="hint">No mail.</p>}
      </div>
    </div>
  )
}

/* ---------- Chat ---------- */
function Chat({ ws, focus, brief }: Props) {
  const rows = useMemo(() => [...ws!.chat].reverse(), [ws])
  useEffect(() => { if (focus) document.getElementById('row-' + focus)?.scrollIntoView({ block: 'center' }) }, [focus])
  return (
    <div className="pane">
      <Title a="Chat." b="The room for this renewal." />
      <div className="chat">
        {rows.map((c) => (
          <div id={'row-' + c.id} key={c.id} className={`cmsg ${focus === c.id ? 'focus' : ''}`}>
            <div className="av">{(c.writer_name ?? '?').split(' ').map((x) => x[0]).join('')}</div>
            <div>
              <div className="ch"><b>{c.writer_name}</b> <span>{c.writer_role}</span> <time>{c.clock}</time> <Mark m={c.chief} /></div>
              <div className="ct">{c.text}</div>
              {c.link && <div className="cl">on {c.link === brief!.question.task ? 'this task' : `another card (${c.link})`}</div>}
              <Why m={c.chief} />
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

/* ---------- Docs ---------- */
function Docs({ ws, focus }: Props) {
  const rows = ws!.docs
  const [cur, setSel] = useFocus(rows, focus)
  return (
    <div className="split">
      <div className="list">
        <div className="list-h"><button className="on">Contract folder <span>{rows.length}</span></button></div>
        {rows.map((d) => (
          <button id={'row-' + d.id} key={d.id} className={`row ${cur?.id === d.id ? 'on' : ''}`} onClick={() => setSel(d.id)}>
            <div className="r1"><b>{d.title}</b></div>
            <div className="r3">{d.kind}{d.series ? ` · series ${d.series}` : ''} · {d.status ?? '—'} · {d.clock}</div>
            <div className="r4"><Mark m={d.chief} /></div>
          </button>
        ))}
      </div>
      <div className="reader">
        {cur && (
          <article className="msg">
            <h2>{cur.title}</h2>
            <div className="meta">{cur.kind} · status <b>{cur.status ?? '—'}</b>{cur.parent ? <> · parent <code>{cur.parent}</code></> : null}{cur.effective ? <> · effective {short(cur.effective)}</> : null}{cur.access_ends ? <> · valid until {short(cur.access_ends)}</> : null}</div>
            <Why m={cur.chief} />
            <pre>{cur.text}</pre>
            <div className="files">id <code>{cur.id}</code></div>
          </article>
        )}
      </div>
    </div>
  )
}

/* ---------- Tasks ---------- */
function Tasks({ ws, focus }: Props) {
  useEffect(() => { if (focus) document.getElementById('row-' + focus)?.scrollIntoView({ block: 'center' }) }, [focus])
  return (
    <div className="pane">
      <Title a="Tasks." b="Who owns what." />
      <div className="board">
        {ws!.tasks.map((t) => (
          <div id={'row-' + t.id} key={t.id} className={`card ${t.is_this_task ? 'this' : ''} ${focus === t.id ? 'focus' : ''}`}>
            <div className="ch">{t.is_this_task ? 'This task' : 'Other card'} <Mark m={t.chief} /></div>
            <b>{t.title}</b>
            <p>{t.summary}</p>
            <div className="meta">Owner {t.owner_name} · due {short(t.due)}</div>
            <Why m={t.chief} />
          </div>
        ))}
      </div>
      <h2 className="sub">Reminders <em>on record</em></h2>
      <div className="board">
        {ws!.reminders.map((r) => (
          <div id={'row-' + r.id} key={r.id} className={`card ${focus === r.id ? 'focus' : ''}`}>
            <div className="ch">Reminder · {r.status} <Mark m={r.chief} /></div>
            <b>{r.owner_name} · due {short(r.due)}</b>
            <div className="meta">task {r.task} · logged {r.clock}</div>
            <Why m={r.chief} />
          </div>
        ))}
        {!ws!.reminders.length && <p className="hint">No reminders on record.</p>}
      </div>
    </div>
  )
}

/* ---------- Sign-offs, handoffs, policy ---------- */
function Approvals({ ws, focus }: Props) {
  useEffect(() => { if (focus) document.getElementById('row-' + focus)?.scrollIntoView({ block: 'center' }) }, [focus])
  return (
    <div className="pane">
      <Title a="Sign-offs." b="Who approved which version." />
      <table className="grid">
        <thead><tr><th>Time</th><th>Record</th><th>Who</th><th>What</th><th>Chief</th></tr></thead>
        <tbody>
          {ws!.approvals.map((a) => (
            <tr id={'row-' + a.id} key={a.id} className={focus === a.id ? 'focus' : ''} title={a.chief?.note}>
              <td>{a.clock}</td>
              <td>{a.kind === 'policy' ? 'Policy' : a.kind === 'handoff' ? 'Handoff' : 'Sign-off'}</td>
              <td>{a.kind === 'policy' ? `VP ${a.vp_name} · Finance ${a.finance_name}` : a.kind === 'handoff' ? `to ${a.to_name}` : `${a.by_name} (${a.by_role})`}</td>
              <td>{a.kind === 'policy' ? `internal limit · ${a.note ?? ''}` : a.kind === 'handoff' ? `${a.status} on task ${a.task}` : <><b>{a.decision}</b> on quote <code>{a.quote}</code></>}</td>
              <td><Mark m={a.chief} />{a.chief && <div className="small">{a.chief.note}</div>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="hint">Policy limits are internal and never go into a supplier draft.</p>
    </div>
  )
}

/* ---------- Outbox ---------- */
function Outbox({ outbox, onReset }: Props) {
  if (!outbox) return null
  return (
    <div className="pane">
      <Title a="Outbox." b="Simulated. Nothing leaves." />
      <div className="counters">
        <div><b>{outbox.visible_reminders}</b><span>visible reminders</span></div>
        <div><b>{outbox.events_applied}</b><span>events applied</span></div>
        <div><b>{outbox.drafts.length}</b><span>drafts for review</span></div>
        <div><b>{outbox.sent}</b><span>messages sent</span></div>
      </div>
      <table className="grid">
        <thead><tr><th>Task</th><th>Reminder for</th><th>Rings</th><th>State</th><th>Version</th></tr></thead>
        <tbody>{outbox.reminders.map((r) => <tr key={r.task}><td><code>{r.task}</code></td><td>{r.to_name}</td><td>{short(r.ring)}</td><td>{r.state}</td><td>v{r.version}</td></tr>)}</tbody>
      </table>
      <h2 className="sub">Event log</h2>
      <ul className="log">{outbox.log.slice().reverse().map((l, i) => <li key={i}><code>{l.event}</code> {l.result}</li>)}</ul>
      <button className="ghost" onClick={onReset}>Reset simulated outbox</button>
    </div>
  )
}

/* ---------- Quality: validation report + live agent health ---------- */
function Quality() {
  const [rep, setRep] = useState<EvalReport | null>(null)
  const [info, setInfo] = useState<AgentInfo | null>(null)
  const [err, setErr] = useState('')
  const [open, setOpen] = useState<number | null>(null)
  useEffect(() => {
    api<EvalReport>('/api/eval').then(setRep).catch(() => setErr('No evaluation yet. Run: poetry run chief eval --data ../data/1000/renewal'))
    api<AgentInfo>('/api/agent').then(setInfo).catch(() => null)
  }, [])
  const s = rep?.summary
  const pc = (x: number) => `${Math.round(x * 1000) / 10}%`
  return (
    <div className="pane">
      <Title a="Quality." b="Checked, not assumed." />
      <p className="lede">Chief's agent is scored against the engine, which passes check.py at 100%: is the fact right, did the answer pass the verify step, did query rewrite route it to the right step, and how fast was it.</p>
      {info && (
        <div className="health">
          <span className={`pill ${info.available ? 'ok' : 'warn'}`}>{info.available ? 'Gemini key found' : `${info.key_name} missing`}</span>
          <span className="pill">default {info.default}</span>
          <span className="pill">rewrite {info.rewrite_model}</span>
          <span className="pill">embeddings {info.embedding}</span>
          <span className={`pill ${info.tools === 'mcp' && !info.mcp_up ? 'warn' : ''}`}>tools {info.tools === 'mcp' ? `MCP (${info.mcp_up ? 'up' : 'down: in-process fallback'})` : 'in-process'}</span>
          <span className="pill">cache: exact {info.cache.hits.exact} · semantic {info.cache.hits.semantic} hits (RedisVL {info.cache.semantic})</span>
          <span className="pill">budget {info.budget_ms / 1000} s</span>
          <span className="pill">Langfuse {info.tracing.langfuse ? 'on' : 'off (no keys)'}</span>
          {Object.entries(info.breakers).map(([k, v]) => <span key={k} className={`pill ${v === 'closed' ? '' : 'warn'}`}>{k}: {v}</span>)}
        </div>
      )}
      {err && <p className="hint">{err}</p>}
      {rep && s && (
        <>
          <div className="counters six">
            <div><b>{pc(s.accuracy)}</b><span>correct facts</span></div>
            <div><b>{pc(s.grounded_rate)}</b><span>passed verify</span></div>
            <div><b>{pc(s.routing_recall)}</b><span>routed right</span></div>
            <div><b>{s.latency_ms_p50 ?? '—'} ms</b><span>latency p50</span></div>
            <div><b>{s.latency_ms_p95 ?? '—'} ms</b><span>latency p95</span></div>
            <div><b>{s.avg_llm_calls ?? '—'}</b><span>model calls / answer</span></div>
          </div>
          {s.within_budget !== undefined && (
            <div className="counters six">
              <div><b>{pc(s.within_budget)}</b><span>within 5 s</span></div>
              <div><b>{s.ttft_ms_p50 ?? '—'} ms</b><span>first word p50 (streamed)</span></div>
              <div><b>{s.avg_input_tokens ?? '—'}</b><span>input tokens / answer</span></div>
              <div><b>{s.avg_output_tokens ?? '—'}</b><span>output tokens / answer</span></div>
              <div><b>{s.tiers?.small ?? 0} / {s.tiers?.big ?? 0}</b><span>small / big model</span></div>
              <div><b>{s.cache_hits?.exact ?? 0} / {s.cache_hits?.semantic ?? 0}</b><span>exact / semantic cache hits</span></div>
            </div>
          )}
          <p className="hint">{rep.model}{s.prompt ? ` · prompt ${s.prompt}` : ''} · tools {rep.tools} · {s.cases} cases · fallback to engine {pc(s.fallback_rate)} · cache hit {s.cache_hit_ms ?? '—'} ms · degraded {s.degraded_cases} · run {rep.at.replace('T', ' ')}</p>
          <table className="grid">
            <thead><tr><th>Clock</th><th>Question</th><th>Expected</th><th>Result</th><th>Route</th><th>Time</th></tr></thead>
            <tbody>
              {rep.rows.map((r, i) => (
                <Fragment key={i}>
                  <tr onClick={() => setOpen(open === i ? null : i)} className="clickable">
                    <td>{r.clock}</td>
                    <td>{r.message}{r.repeat ? ' (repeat)' : ''}</td>
                    <td className="small">{r.expected}</td>
                    <td><span className={`mk ${r.correct ? 'used' : 'rejected'}`}>{r.correct ? 'correct' : 'wrong'}</span>{' '}
                      {r.fallback ? <span className="mk tempting">engine fallback</span> : r.grounded ? <span className="mk used">verified</span> : null}</td>
                    <td className="small">{r.intents.join(', ') || '—'}{r.rewrite_mode?.startsWith('model') ? ' · model rewrite' : ''}</td>
                    <td className="small">{r.cache_hit ? `${r.ms} ms · ${r.cache ?? ''} cache` : `${r.ms} ms · ${r.tier ?? ''} · ${r.llm_calls} call${r.llm_calls === 1 ? '' : 's'}`}</td>
                  </tr>
                  {open === i && <tr><td colSpan={6}><pre className="json">{r.answer}</pre></td></tr>}
                </Fragment>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  )
}
