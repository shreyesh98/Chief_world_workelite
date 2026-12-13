export const PILOT = 'x29e267e6f08b'

export const inr = (n: number) => 'INR ' + n.toLocaleString('en-IN')

export const short = (iso: string | null | undefined) => {
  if (!iso) return '—'
  const m = /T(\d{2}):(\d{2})/.exec(iso)
  if (!m) return iso
  const h = Number(m[1])
  return `${h % 12 || 12}:${m[2]} ${h < 12 ? 'am' : 'pm'}`
}

export const show = (v: unknown) =>
  v === null || v === undefined ? 'null' : Array.isArray(v) ? (v.length ? v.join(', ') : '[]') : String(v)

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { credentials: 'same-origin', ...init })
  if (res.status === 401) window.dispatchEvent(new Event('chief:logged-out'))
  if (!res.ok) throw new Error(`${res.status} ${path}`)
  return res.json()
}

/** POST a JSON body and read server-sent events (`data: {...}` blocks) as they arrive. */
export async function streamSSE(path: string, body: unknown, onEvent: (ev: any) => void): Promise<void> {
  const res = await fetch(path, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  if (res.status === 401) window.dispatchEvent(new Event('chief:logged-out'))
  if (!res.ok || !res.body) throw new Error(`${res.status} ${path}`)
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true })
    let cut
    while ((cut = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, cut)
      buf = buf.slice(cut + 2)
      const line = block.split('\n').find((l) => l.startsWith('data: '))
      if (line) onEvent(JSON.parse(line.slice(6)))
    }
  }
}

export const ACTION_LABEL: Record<string, string> = {
  request_hold: 'Send the HOLD request',
  review_price: 'Review the approved price',
  pause_contact: 'Supplier contact paused',
  escalate: 'Escalate: window missed',
  closed: 'Buses reserved',
}

export type AppKey = 'hub' | 'brief' | 'mail' | 'chat' | 'docs' | 'tasks' | 'approvals' | 'outbox' | 'quality'

export const APPS: { key: AppKey; label: string; glyph: string }[] = [
  { key: 'hub', label: 'Hub', glyph: '◎' },
  { key: 'brief', label: 'Brief', glyph: '✦' },
  { key: 'mail', label: 'Mail', glyph: '✉' },
  { key: 'chat', label: 'Chat', glyph: '❝' },
  { key: 'docs', label: 'Docs', glyph: '▤' },
  { key: 'tasks', label: 'Tasks', glyph: '☑' },
  { key: 'approvals', label: 'Sign-offs', glyph: '✓' },
  { key: 'outbox', label: 'Outbox', glyph: '⇪' },
  { key: 'quality', label: 'Quality', glyph: '◔' },
]
