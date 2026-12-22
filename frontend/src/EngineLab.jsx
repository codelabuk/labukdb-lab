import { useEffect, useMemo, useRef, useState } from 'react'
import { api, num, Pick, plural, Status, useApi, useJob, useKept } from './lib'
import { Flow, Plan } from './Flow'
import { diff, isOrdered } from './diff'

const ENGINES = [['labukdb', 'labukDB'], ['duckdb', 'DuckDB'], ['sqlite', 'SQLite']]
const NAME = Object.fromEntries(ENGINES)
const ABOUT = { library: "labuk-library's tables, read-only", sample: 'Sample, never changes', benchmark: "Benchmark, labuk-library's pages repeated" }
const TABS = [['query', 'Query'], ['bench', 'Benchmark'], ['checks', 'Harder SQL'], ['issues', 'Issues']]
const when = (s) => new Date(s * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' })
const lower = (s) => s[0].toLowerCase() + s.slice(1)
const ms = (x) => x == null ? '–' : `${x < 10 ? x.toFixed(1) : num(Math.round(x))} ms`

/** The open tab, kept in the address so a reload or a link lands on it. */
function useTab() {
  const read = () => { const h = location.hash.slice(1); return TABS.some(([k]) => k === h) ? h : 'query' }
  const [tab, set] = useState(read)
  useEffect(() => { const on = () => set(read()); addEventListener('hashchange', on); return () => removeEventListener('hashchange', on) }, [])
  return [tab, (k) => { history.replaceState(null, '', '#' + k); set(k) }]
}

export function EngineLab({ theme }) {
  const { data: d, error, reload } = useApi('/lab'), [wanted, setWanted] = useState(null), [tab, setTab] = useTab()
  const show = (sql) => { setTab('query'); setWanted({ sql }) }
  return <>
    <header className="bar">
      <div className="bar-in">
        <a className="brand" href="#query"><Mark />labukDB <span>Lab</span></a>
        <nav className="tabs" role="tablist" aria-label="Sections">{TABS.map(([k, name]) =>
          <button key={k} role="tab" id={`tab-${k}`} aria-selected={tab === k} aria-controls={`panel-${k}`} onClick={() => setTab(k)}>{name}
            {k === 'issues' && d?.issues.length > 0 && <em className="count">{d.issues.length}</em>}</button>)}</nav>
        {theme}
      </div>
    </header>
    <main className="page">
      {!d ? <Status error={error} /> : <>
        <ul className="chips" aria-label="What is in use">
          <li><b>labukDB</b> {d.build ? `built ${when(d.build)}` : 'not built'}</li>
          <li><b>DuckDB</b> {d.duckdb || 'not installed'}</li>
          <li title={d.library || undefined}><b>Library</b> {d.library ? `${d.library} (read-only)` : 'none: set a folder in lab.json'}</li>
        </ul>
        <Panel k="query" tab={tab} lede="Run SQL on labukDB, compare its answer with DuckDB and SQLite, or watch how it runs.">
          <Query tables={d.tables} done={reload} wanted={wanted} /></Panel>
        <Panel k="bench" tab={tab} lede="Times seven typical queries on labuk-library's book pages, repeated up to the size you pick.">
          <Bench d={d} reload={reload} show={show} /></Panel>
        <Panel k="checks" tab={tab} lede="A fixed set of queries on small sample tables that never change, so an issue goes away only when labukDB really answers it correctly.">
          <Checks done={reload} /></Panel>
        <Panel k="issues" tab={tab} lede={`${plural(d.issues.length, 'issue')} found by queries, ${num(d.known.length)} written down by hand.`}>
          <Issues d={d} reload={reload} /></Panel>
      </>}
    </main>
  </>
}

// Panels stay mounted when hidden, so a test result or a trace is still there after looking at another tab.
const Panel = ({ k, tab, lede, children }) => <section className="panel-tab" role="tabpanel" id={`panel-${k}`} aria-labelledby={`tab-${k}`} hidden={tab !== k}>
  <p className="lede">{lede}</p>{children}</section>

const Mark = () => <svg className="mark" viewBox="0 0 16 16" aria-hidden="true"><path d="M2 1h3v14H2zM6 1h3v14H6z" fill="currentColor" /><path d="M10 2l3-1 2 13-3 1z" fill="var(--brand)" /></svg>

function Query({ tables, done, wanted }) {
  const [sql, setSql] = useKept('lab-sql', 'SELECT grp, COUNT(slug) AS concepts, SUM(pages) AS pages FROM concepts GROUP BY grp ORDER BY grp')
  const [r, setR] = useState(null), [busy, setBusy] = useState(''), [fail, setFail] = useState(''), [ran, setRan] = useState(null), top = useRef()
  const start = (kind) => { setBusy(kind); setFail(''); setR(null); setRan(null) }
  const trace = (text = sql) => {
    start('trace')
    api('/lab/trace', 'POST', { sql: text }).then(setRan, x => setFail(x.message)).finally(() => setBusy(''))
  }
  useEffect(() => { if (wanted) { setSql(wanted.sql); trace(wanted.sql); top.current.scrollIntoView({ block: 'start' }) } }, [wanted])
  const ask = (compare) => {
    start(compare ? 'all' : 'one')
    api('/lab/query', 'POST', { sql, compare }).then(x => { setR({ ...x, sql }); if (x.wrong) done() }, x => setFail(x.message)).finally(() => setBusy(''))
  }
  const keys = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !busy) { e.preventDefault(); ask(e.shiftKey) } }
  return <form onSubmit={e => { e.preventDefault(); ask(false) }} className="write" ref={top}>
    <div className="editor">
      <textarea className="sql" aria-label="SQL" spellCheck={false} value={sql} onChange={e => setSql(e.target.value)} onKeyDown={keys} rows={5} />
      <div className="actions">
        <button className="main" disabled={!!busy}>{busy === 'one' ? 'Running…' : 'Run on labukDB'}</button>
        <button type="button" disabled={!!busy} onClick={() => ask(true)}>{busy === 'all' ? 'Running all three…' : 'Compare all three'}</button>
        <button type="button" disabled={!!busy} onClick={() => trace()}>{busy === 'trace' ? 'Watching it run…' : 'Show how it runs'}</button>
        <span className="hint"><kbd>Ctrl</kbd>+<kbd>Enter</kbd> runs, add <kbd>Shift</kbd> to compare</span>
      </div>
    </div>
    {fail && <p className="bad" role="alert">{fail}</p>}
    {r && <Answers r={r} />}
    {ran && <Ran r={ran} />}
    <details className="unfold"><summary>Tables you can use</summary>{Object.entries(ABOUT).map(([k, name]) => {
      const list = tables.filter(t => t.about === k)
      return list.length > 0 && <div key={k}><h3>{name}</h3>
        <ul className="names">{list.map(t => <li key={t.name}><code>{t.name}</code> <span>{t.columns.join(', ')}</span></li>)}</ul></div>
    })}
      <p className="meta">Only SELECT works here. The benchmark tables appear after you run a benchmark of that size.</p></details>
  </form>
}

/** The engines' answers side by side. When labukDB disagrees, the rows and cells that differ are marked on both sides. */
function Answers({ r }) {
  const [onlyDiff, setOnlyDiff] = useState(false)
  const marks = useMemo(() => {
    const lab = r.answers.labukdb, out = {}
    if (lab.error || !r.answers.sqlite) return out
    const ordered = isOrdered(r.sql), others = Object.keys(r.same)
    // labukDB is wrong only when it agrees with no one: then it is marked against DuckDB, or SQLite if DuckDB had no answer.
    const ref = others.some(e => r.same[e]) ? null : others.find(e => !r.answers[e].error)
    for (const e of others) {
      if (r.same[e] || r.answers[e].error) continue
      const d = diff(lab.rows, r.answers[e].rows, ordered)
      out[e] = { marks: d.theirs, extraCols: d.onlyTheirs, d, against: 'labukdb' }
      if (e === ref) out.labukdb = { marks: d.mine, extraCols: d.onlyMine, d, against: e }
    }
    return out
  }, [r])
  const shown = ENGINES.filter(([k]) => r.answers[k])
  const anyDiff = Object.values(marks).some(m => m.d.any)
  const capped = shown.some(([k]) => r.answers[k].total > r.answers[k].rows.length)
  return <div className="answers">
    {r.answers.sqlite && <Verdict r={r} />}
    {marks.labukdb?.d.any && <DiffSummary d={marks.labukdb.d} other={NAME[marks.labukdb.against]} capped={capped} />}
    {anyDiff && <label className="toggle"><input type="checkbox" checked={onlyDiff} onChange={e => setOnlyDiff(e.target.checked)} /> Show only rows that differ</label>}
    <div className={shown.length > 1 ? 'side' : ''}>{shown.map(([k, name]) =>
      <Answer key={k} engine={k} name={name} a={r.answers[k]} m={marks[k]} onlyDiff={onlyDiff} />)}</div>
  </div>
}

function DiffSummary({ d, other, capped }) {
  const parts = [
    d.counts.changed && `${plural(d.counts.changed, 'row')} with different values`,
    d.counts.onlyMine && `${plural(d.counts.onlyMine, 'row')} only labukDB has`,
    d.counts.onlyTheirs && `${plural(d.counts.onlyTheirs, 'row')} only ${other} has`,
    d.onlyMine.length && `column${d.onlyMine.length > 1 ? 's' : ''} ${d.onlyMine.join(', ')} only in labukDB`,
    d.onlyTheirs.length && `column${d.onlyTheirs.length > 1 ? 's' : ''} ${d.onlyTheirs.join(', ')} only in ${other}`,
  ].filter(Boolean)
  return <p className="diff-sum"><b>Against {other}:</b> {parts.join('; ')}.{capped && ' Only the first 200 rows of each answer are compared here.'}
    <span className="legend"><i className="k-changed" /> different value <i className="k-only" /> row only on this side</span></p>
}

function Verdict({ r }) {
  const others = Object.entries(r.same), agree = others.filter(([, ok]) => ok).map(([k]) => NAME[k]), not = others.filter(([, ok]) => !ok).map(([k]) => NAME[k])
  const [mark, text] = !others.length ? ['', r.answers.labukdb.error ? 'No engine could run it, so the query probably has a mistake.' : 'Only labukDB could run it, so there is nothing to compare with.']
    : !agree.length ? ['is-wrong', r.answers.labukdb.error ? `✗ ${not.join(' and ')} can run this and labukDB cannot. Added to the issues.` : `✗ labukDB's answer differs from ${not.join(' and ')}. Added to the issues.`]
      : not.length ? ['is-right', `✓ labukDB agrees with ${agree[0]}. ${not[0]} gives a different answer, so the two read this SQL differently.`]
        : ['is-right', agree.length > 1 ? '✓ All three gave the same answer.' : `✓ labukDB and ${agree[0]} gave the same answer.`]
  return <p role="status" className={`verdict ${mark}`}>{text}</p>
}

function Answer({ engine, name, a, m, onlyDiff }) {
  const cols = a.rows[0] ? Object.keys(a.rows[0]) : []
  const numeric = (c) => a.rows.every(x => x[c] == null || typeof x[c] === 'number')
  const rows = a.rows.map((x, i) => [x, i, m?.marks[i]]).filter(([, , k]) => !onlyDiff || !m || k)
  const other = NAME[m?.against]
  const label = (k) => k.kind === 'only' ? (engine === 'labukdb' ? `Only labukDB has this row` : `labukDB does not have this row`)
    : `Differs from ${other}'s row ${k.with + 1}`
  return <section className={`answer e-${engine}`} aria-label={`Answer from ${name}`}>
    <h3><span className="dot" />{name} <small>{a.error ? 'no answer' : `${plural(a.total, 'row')} · ${a.ms} ms`}</small></h3>
    {a.error && <p className="bad">{a.error}</p>}{!a.error && !a.total && <p className="meta">No rows matched.</p>}
    {cols.length > 0 && <div className="scroll"><table className="grid"><thead><tr><th className="n">#</th>{cols.map(c => <th key={c} className={[numeric(c) && 'num', m?.extraCols?.includes(c) && 'cell-diff'].filter(Boolean).join(' ') || undefined}>{c}</th>)}</tr></thead>
      <tbody>{rows.map(([x, i, k]) => <tr key={i} className={k ? `k-${k.kind}` : undefined} title={k ? label(k) : undefined}>
        <td className="n">{i + 1}</td>
        {cols.map(c => <td key={c} className={[numeric(c) && 'num', (k?.cells?.has(c) || m?.extraCols?.includes(c)) && 'cell-diff'].filter(Boolean).join(' ') || undefined}>{x[c] == null ? <span className="null">NULL</span> : String(x[c])}</td>)}</tr>)}</tbody></table></div>}
    {onlyDiff && m && !rows.length && <p className="meta">No differing rows on this side.</p>}
    {a.total > a.rows.length && <p className="meta">Showing the first {a.rows.length}.</p>}
  </section>
}

function Ran({ r }) {
  const [who, setWho] = useState('labukdb'), g = r[who], mine = who === 'labukdb'
  return <div className="ran"><Pick label="Engine" value={who} set={setWho} options={[['labukdb', 'labukDB'], ['duckdb', 'DuckDB']]} />
    {g.error && <p className="bad">{g.error}</p>}
    {mine && <p className="summary">{ms(g.ms)} in all. Before any data was read: {g.planning.map((p, i) => <span key={p.name}>{i > 0 && ', '}{p.slowest ? <b className="is-wrong">{lower(p.name)} {ms(p.ms)} (the slowest part)</b> : `${lower(p.name)} ${ms(p.ms)}`}</span>)}.
      {g.other >= 1 && ` ${ms(g.other)} went on everything else.`}{g.peak > 0 && ` It held up to ${(g.peak / 1048576).toFixed(1)} MB for this query.`}</p>}
    {g.nodes.length > 0 ? <Flow key={who} nodes={g.nodes} /> : !g.error && <p>No file had to be read, so there are no steps.</p>}
    <p className="meta">{mine ? 'Measured on the second run, so files may come from memory. Watching adds a little time.' : 'DuckDB adds up the time of all its threads, so its steps can take longer here than the query itself did.'} Pick a step to see its details.</p>
    {mine && g.plans.length > 0 && <details className="unfold"><summary>Logical plan, before and after labukDB improved it</summary>{g.plans.map((p, i) => <div className="side" key={i}><section><h3>Before</h3><Plan node={p.before} /></section><section><h3>After</h3><Plan node={p.after} /></section></div>)}</details>}
  </div>
}

function Bench({ d, reload, show }) {
  const [size, setSize] = useKept('lab-size', '100k'), job = useJob(reload)
  const [now, before] = d.runs[size] || []
  return <>
    <div className="actions"><Pick label="Rows" value={size} set={setSize} options={Object.entries(d.sizes).map(([k, n]) => [k, `${num(n)} rows`])} />
      <button className="main" disabled={job.busy} onClick={() => job.run('/lab/bench', { size })}>{job.busy ? 'Running…' : 'Run benchmark'}</button>
      <span role="status" className="meta">{job.busy && job.job.step}{job.job?.state === 'failed' && <span className="bad">{job.job.step}</span>}</span></div>
    {now ? <><div className="scroll"><table className="grid bench"><thead><tr><th>Query</th>{ENGINES.map(([k, n]) => <th key={k} className={`e-${k}`}><span className="dot" />{n}</th>)}<th>labukDB before</th></tr></thead>
      <tbody>{now.results.map(q => {
        const times = Object.values(q.ms).filter(x => x != null), best = Math.min(...times), most = Math.max(...times)
        const was = before?.results.find(x => x.name === q.name)?.ms.labukdb, lab = q.ms.labukdb, duck = q.ms.duckdb
        return <tr key={q.name}><th scope="row"><button type="button" className="plain-link" title={q.sql} onClick={() => show(q.sql)}>{q.name}</button>
          <small>{q.uses}{q.what && !q.error.labukdb && <b className="is-wrong"> ✗ wrong answer</b>}</small></th>
          {ENGINES.map(([k]) => <td key={k} className={`time e-${k}`}>{q.error[k] ? <b className="is-wrong" title={q.error[k]}>✗ failed</b> : <>
            <span className={q.ms[k] === best ? 'best' : undefined}>{ms(q.ms[k])}</span>
            {k === 'labukdb' && duck != null && lab != null && <small className={lab <= duck ? 'is-right' : 'is-wrong'}>{lab <= duck ? `${(duck / lab).toFixed(1)}× faster` : `${(lab / duck).toFixed(1)}× slower`} than DuckDB</small>}
            <i className="bar-t" style={{ width: `${(q.ms[k] / most) * 100}%` }} /></>}</td>)}
          <td className="time">{ms(was)}{was != null && lab != null && Math.abs(lab - was) / was > .1 && <small className={lab < was ? 'is-right' : 'is-wrong'}>{lab < was ? '▼' : '▲'} {Math.round(Math.abs(lab - was) / was * 100)}%</small>}</td></tr>
      })}</tbody></table></div>
      {now.results.filter(q => q.error.labukdb).map(q => <p className="bad" key={q.name}>{q.name}: {q.error.labukdb}</p>)}
      <p className="meta">Run {when(now.at)}. The fastest is in bold. Each time is the middle of several runs after one warm-up, and includes sending the rows to this app; labukDB runs as a separate program, which costs it a few milliseconds each time. After the warm-up labukDB takes decoded files from its own memory, while DuckDB reads and decodes them again. labukDB and DuckDB read the same Parquet files with the same memory limit; SQLite has its own copy. Pick a query to see how it runs.
        {before && ` "Before" is the run of ${when(before.at)}${before.build !== now.build ? ', with an earlier build of labukDB' : ', with the same build'}; a change of more than 10% is marked.`}</p></>
      : <p className="empty">No run at this size yet. A million rows takes about half a minute.</p>}</>
}

function Checks({ done }) {
  const [run, setRun] = useState(null), [busy, setBusy] = useState(false), [fail, setFail] = useState('')
  const test = () => { setBusy(true); setFail(''); api('/lab/check', 'POST', {}).then(r => { setRun(r); done() }, x => setFail(x.message)).finally(() => setBusy(false)) }
  const passed = run?.questions.filter(q => q.ok).length
  return <><div className="actions"><button className="main" disabled={busy} onClick={test}>{busy ? 'Running…' : 'Test labukDB'}</button></div>
    {fail && <p className="bad" role="alert">{fail}</p>}
    {run && <><div className="score" role="status"><b>{passed} <span>of {run.questions.length} passed</span></b>
      <div className="meter"><i style={{ width: `${passed / run.questions.length * 100}%` }} /></div>
      <span className={run.leaked ? 'is-wrong' : 'meta'}>{run.leaked ? `${num(run.leaked)} bytes of memory were not given back.` : 'No memory was left behind.'}</span></div>
      {[['Wrong answers', q => isWrong(q)], ['Not supported yet', q => !q.ok && !isWrong(q)], ['Passed', q => q.ok]].map(([name, pick]) => {
        const list = run.questions.filter(pick)
        return list.length > 0 && <details className="unfold" key={name} open={name === 'Wrong answers'}><summary>{name} <em className="count">{list.length}</em></summary><Asked list={list} /></details>
      })}</>}</>
}

// An error is safer than a wrong answer that nobody notices, so the two are kept apart.
const isWrong = (x) => /^Different|^Arrow memory/.test(x.what || '')

function Issues({ d, reload }) {
  const [fail, setFail] = useState('')
  const clear = (x) => api(`/lab/issues/${x.id}`, 'DELETE').then(reload, y => setFail(y.message))
  return <>{fail && <p className="bad" role="alert">{fail}</p>}
    {!d.issues.length && <p className="empty">No query has failed. Run the Harder SQL test to look for some.</p>}
    {[['Wrong answers', isWrong], ['Not supported yet', x => !isWrong(x)]].map(([name, pick]) => {
      const list = d.issues.filter(pick)
      return list.length > 0 && <details className="unfold" key={name} open><summary>{name} <em className="count">{list.length}</em></summary>
        <ul className="issues">{list.map(x => <li key={x.id}><b>{x.name}</b><p>{x.what}</p>{x.sql && <code>{x.sql}</code>}
          <small>{x.what.startsWith('Different') && `labukDB: ${x.labukdb.slice(0, 160)} Expected: ${x.sqlite.slice(0, 160)}. `}Seen {plural(x.times, 'time')}, last {when(x.last)}. <button onClick={() => clear(x)}>Clear</button></small></li>)}</ul></details>
    })}
    <details className="unfold"><summary>Written down by hand <em className="count">{d.known.length}</em></summary><ul className="issues">{d.known.map(x => <li key={x.name}><b>{x.name}</b><p>{x.what}</p></li>)}</ul></details></>
}

const Asked = ({ list }) => <ul className="issues">{list.map(q => <li key={q.name}><b><em className={q.ok ? 'is-right' : 'is-wrong'}>{q.ok ? '✓' : '✗'}</em> {q.name}</b>
  <small>{q.uses && q.uses + ', '}{plural(q.rows, 'row')}, {q.ms} ms</small>{q.what && <p>{q.what}</p>}<code>{q.sql}</code></li>)}</ul>
