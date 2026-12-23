import { useCallback, useEffect, useRef, useState } from 'react'

export async function api(path, method = 'GET', body) {
  const r = await fetch('/api' + path, {
    method, headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `The library returned an error (${r.status}).`)
  return data
}

export function useApi(path) {
  const [state, set] = useState({ path: null })
  const load = useCallback(() => {
    if (!path) return
    let live = true
    api(path).then(data => live && set({ path, data }), e => live && set({ path, error: e.message }))
    return () => { live = false }
  }, [path])
  useEffect(load, [load])
  const fresh = state.path === path
  return { data: fresh ? state.data : undefined, error: fresh ? state.error : undefined, reload: load }
}

/** A choice remembered in this browser. */
export function useKept(key, initial) {
  const [v, set] = useState(() => { try { return JSON.parse(localStorage.getItem(key)) ?? initial } catch { return initial } })
  useEffect(() => localStorage.setItem(key, JSON.stringify(v)), [key, v])
  return [v, set]
}

export const num = (n) => Number(n || 0).toLocaleString()
export const plural = (n, one, many = one + 's') => `${num(n)} ${n === 1 ? one : many}`

export const Pick = ({ label, value, set, options }) => <div className="pick" role="group" aria-label={label}>{options.map(([v, text]) =>
  <button key={v} type="button" aria-pressed={v === value} onClick={() => set(v)}>{text}</button>)}</div>

export const Status = ({ error, children = 'Loading…' }) =>
  <p className={error ? 'status bad' : 'status'} role="status">{error || children}</p>

/** Start slow work on the server and follow it until it ends. `done` hears the finished job. */
export function useJob(done) {
  const [job, setJob] = useState(null)
  const finish = useRef(done); finish.current = done
  useEffect(() => {
    if (!job || !['queued', 'running'].includes(job.state)) return
    const t = setTimeout(() => api(`/jobs/${job.id}`).then(j => { setJob({ ...job, ...j }); if (j.state === 'done' || j.state === 'failed') finish.current?.(j) },
      e => setJob({ ...job, state: 'failed', step: e.message })), 1000)
    return () => clearTimeout(t)
  }, [job])
  const run = (path, body = {}, about = {}) => {
    setJob({ ...about, state: 'starting', step: 'Starting' })
    api(path, 'POST', body).then(j => setJob({ ...about, ...j }), e => setJob({ ...about, state: 'failed', step: e.message }))
  }
  return { job, run, busy: !!job && !['done', 'failed'].includes(job.state) }
}

export const when = (s) => new Date(s * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })
export const ms = (x) => x == null ? '–' : `${x < 10 ? x.toFixed(1) : num(Math.round(x))} ms`

// An error is safer than a wrong answer that nobody notices, so the two are kept apart. A crash is in between: labukDB neither
// answered nor said clearly that it cannot. The server sends `kind`; older check runs do not have it, so it is worked out the same way.
const REFUSED = /^(IllegalArgumentException|UnsupportedOperationException)\b/
export const kindOf = (x) => x.kind || (/^Different|^Arrow memory/.test(x.what || '') ? 'wrong'
  : (/^[\w.$]*(Exception|Error)\b/.test(x.what || '') && !REFUSED.test(x.what)) || /^No answer within/.test(x.what || '') ? 'crash' : 'unsupported')
export const isWrong = (x) => kindOf(x) === 'wrong'
export const isCrash = (x) => kindOf(x) === 'crash'

export const copy = (text) => navigator.clipboard?.writeText(text)

/** A button that copies, and says that it did. */
export function Copy({ text, children }) {
  const [done, set] = useState(false)
  return <button type="button" className="btn" onClick={() => copy(text).then(() => { set(true); setTimeout(() => set(false), 1500) })}>{done ? 'Copied' : children}</button>
}

export const Head = ({ title, sub, children }) => <header className="head"><div><h1>{title}</h1><p>{sub}</p></div><div className="head-side">{children}</div></header>
