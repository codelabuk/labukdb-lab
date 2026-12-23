import { useState } from 'react'
import { Head, ms, Pick } from './lib'
import { Flow, Plan } from './Flow'

const lower = (s) => s[0].toLowerCase() + s.slice(1)

/** When each step ran. Only labukDB's steps carry a start time; DuckDB's are drawn by length alone. */
function Timeline({ rows }) {
  const end = Math.max(...rows.map(x => (x.at ?? 0) + x.ms), .001)
  return <section className="card"><h2>Timeline</h2>{rows.map((x, i) => <div className="lane" key={i}>
    <span title={x.name}>{x.name}</span>
    <i><b className={x.slowest ? 'slow' : x.planning ? 'planning' : undefined} style={{ left: `${(x.at ?? 0) / end * 100}%`, width: `${x.ms / end * 100}%` }} /></i>
    <small>{ms(x.ms)}</small></div>)}</section>
}

export function Explain({ sql, explain, open, trace }) {
  const [who, setWho] = useState('labukdb'), g = trace.ran?.[who], mine = who === 'labukdb'
  const rows = g ? [...(mine ? g.planning.map(p => ({ ...p, planning: true })) : []), ...g.nodes].sort((a, b) => (a.at ?? 0) - (b.at ?? 0)) : []
  const text = trace.sql || sql
  return <>
    <Head title="Explain" sub="Where the time and the rows go">
      {g && <Pick label="Engine" value={who} set={setWho} options={[['labukdb', 'labukDB'], ['duckdb', 'DuckDB']]} />}
      <button type="button" className="btn" onClick={() => open(text)}>Open in Workbench</button>
      <button type="button" className="btn main" disabled={trace.busy} onClick={() => explain(sql)}>{trace.busy ? 'Watching it run…' : 'Trace the query'}</button>
    </Head>
    <pre className="card query">{text}</pre>
    {trace.fail && <p className="bad" role="alert">{trace.fail}</p>}
    {!g && !trace.busy && !trace.fail && <p className="empty">Trace a query to see each step labukDB took, with its time, rows, files and memory.</p>}
    {g && <div className="ran">
      {g.error && <p className="bad">{g.error}</p>}
      {mine && <p>{ms(g.ms)} in all. Before any data was read: {g.planning.map((p, i) => <span key={p.name}>{i > 0 && ', '}{p.slowest ? <b className="is-wrong">{lower(p.name)} {ms(p.ms)} (the slowest part)</b> : `${lower(p.name)} ${ms(p.ms)}`}</span>)}.
        {g.other >= 1 && ` ${ms(g.other)} went on everything else.`}{g.peak > 0 && ` It held up to ${(g.peak / 1048576).toFixed(1)} MB.`}</p>}
      {g.nodes.length > 0 ? <><div className="steps"><Flow key={who + text} nodes={g.nodes} /></div>{mine && <Timeline rows={rows} />}</> : !g.error && <p className="meta">No file had to be read, so there are no steps.</p>}
      <p className="meta">{mine ? 'Measured on the second run, so files may come from memory. Watching adds a little time.' : 'DuckDB adds up the time of all its threads, so its steps can take longer here than the query itself did.'} Pick a step to see its details.</p>
      {mine && g.plans.length > 0 && <details className="unfold"><summary>Logical plan, before and after labukDB improved it</summary>{g.plans.map((p, i) => <div className="side" key={i}><section><h3>Before</h3><Plan node={p.before} /></section><section><h3>After</h3><Plan node={p.after} /></section></div>)}</details>}
    </div>}
  </>
}
