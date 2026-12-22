import { useState } from 'react'

/* Draws the steps of one query as a graph. It knows nothing about this app: give it
   [{id, name, ms, rows, rowsIn, from: [ids], slowest, notes, code, called, given, error}] and it can live anywhere, labukDB included. */

const W = 196, H = 78, GAP = 54, ROW = 22
const num = (n) => Number(n || 0).toLocaleString()
const time = (x) => x < 10 ? `${x.toFixed(x < 1 ? 2 : 1)} ms` : `${num(Math.round(x))} ms`
const size = (b) => b < 1024 ? `${b} bytes` : b < 1048576 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1048576).toFixed(1)} MB`

function place(nodes) {
  const by = Object.fromEntries(nodes.map(n => [n.id, n])), depth = {}
  const deep = (n) => depth[n.id] ??= n.from.length ? 1 + Math.max(...n.from.map(i => deep(by[i]))) : 0
  nodes.forEach(deep)
  // A table that is only needed late sits next to the step that takes it.
  for (const n of nodes) if (!n.from.length) { const next = nodes.filter(m => m.from.includes(n.id)); if (next.length) depth[n.id] = Math.min(...next.map(m => depth[m.id])) - 1 }
  const cols = []
  for (const n of nodes) (cols[depth[n.id]] ??= []).push(n)
  const tall = Math.max(...cols.map(c => c?.length || 0)), at = {}
  cols.forEach((c, x) => {
    const pull = (n) => { const next = nodes.filter(m => n.from.includes(m.id) && at[m.id]); return next.length ? next.reduce((s, m) => s + at[m.id].y, 0) / next.length : n.id }
    c.sort((a, b) => pull(a) - pull(b)).forEach((n, y) => { at[n.id] = { x: x * (W + GAP) + 3, y: (y + (tall - c.length) / 2) * (H + ROW) + 3 } })
  })
  return { at, width: cols.length * (W + GAP) - GAP + 6, height: tall * (H + ROW) - ROW + 6 }
}

export function Flow({ nodes }) {
  const [on, setOn] = useState(() => (nodes.find(n => n.error) || nodes.find(n => n.slowest) || nodes[0]).id)
  const { at, width, height } = place(nodes), most = Math.max(...nodes.map(n => n.ms), .001), n = nodes.find(x => x.id === on)
  return <><div className="flow" role="group" aria-label="Steps of this query, in the order the rows move"><div style={{ width, height }}>
    <svg width={width} height={height} aria-hidden="true"><defs><marker id="tip" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M1 1 7 4 1 7" /></marker></defs>
      {nodes.flatMap(b => b.from.map(i => { const a = at[i], c = at[b.id], x = a.x + W, y = a.y + H / 2, z = c.y + H / 2, mid = (x + c.x) / 2
        return <path key={`${i}-${b.id}`} markerEnd="url(#tip)" d={`M${x} ${y}C${mid} ${y} ${mid} ${z} ${c.x - 2} ${z}`} /> }))}</svg>
    {nodes.map(x => <button key={x.id} type="button" className={x.slowest ? 'slow' : ''} aria-pressed={x.id === on} onClick={() => setOn(x.id)} style={{ left: at[x.id].x, top: at[x.id].y, width: W, height: H }}>
      <b title={x.name}>{x.name}</b><span className={x.slowest || x.error ? 'is-wrong' : ''}>{x.error ? '✗ failed here' : time(x.ms) + (x.slowest ? ', slowest' : '')}</span><span>{num(x.rows)} {x.rows === 1 ? 'row' : 'rows'} out</span>
      <i style={{ width: `${x.ms / most * 100}%` }} /></button>)}</div></div>
    <section className="step" aria-label={`Details of ${n.name}`}><h3>{n.name}</h3>
      {n.error && <p className="bad">{n.error}</p>}{n.notes.map(x => <p key={x}>{x}</p>)}
      <dl><dt>Time</dt><dd>{time(n.ms)}</dd>
        <dt>Rows</dt><dd>{n.from.length > 0 && `${num(n.rowsIn)} in, `}{num(n.rows)} out{n.bytes > 0 && `, ${size(n.bytes)}`}</dd>
        {n.files > 0 && <><dt>Files</dt><dd>{n.files} read{n.total != null && ` of ${n.total}`}</dd></>}
        {n.held > 0 && <><dt>Memory held after it</dt><dd>{size(n.held)}</dd></>}
        <dt>Code</dt><dd>{n.called.length > 1 ? n.called.map((c, i) => <code key={i}>{i > 0 && 'called from '}{c}</code>) : <code>{n.called[0] || n.code}</code>}</dd>
        {n.given.length > 0 && <><dt>Told to</dt><dd>{n.given.map((g, i) => <code key={i}>{g}</code>)}</dd></>}</dl></section></>
}

export const Plan = ({ node }) => <ul className="plan"><li><b>{node.name}</b>{Object.entries(node.about).map(([k, v]) => <small key={k}>{k}: {v}</small>)}{node.below.map((x, i) => <Plan key={i} node={x} />)}</li></ul>
