import { useState } from 'react'
import { api, Copy, Head, isCrash, isWrong, num, plural, useJob, when } from './lib'

const LOOK = { w: ['✗', 'Wrong answer'], c: ['!', 'Crash'], u: ['○', 'Not supported'], p: ['✓', 'Passed'], n: ['·', 'Not run yet'] }
const state = (q) => !q ? 'n' : q.ok ? 'p' : isWrong(q) ? 'w' : isCrash(q) ? 'c' : 'u'

export function Correctness({ d, reload, open, explain, check, checking, checkFail }) {
  const [filter, setFilter] = useState('all'), [picked, setPicked] = useState(null), [fail, setFail] = useState('')
  const ran = new Map((d.last_check?.questions || []).map(q => [q.name, q]))
  const list = d.checks.map((c, i) => ({ ...c, n: i + 1, q: ran.get(c.name), s: state(ran.get(c.name)) }))
  const count = (s) => list.filter(c => c.s === s).length
  const sel = list.find(c => c.name === picked) || list.find(c => c.s === 'w') || list.find(c => c.s === 'c') || list.find(c => c.s === 'u') || list[0]
  const issue = d.issues.find(x => x.name === sel.name)
  const others = d.issues.filter(x => !d.checks.some(c => c.name === x.name))
  const clear = (x) => api(`/lab/issues/${x.id}`, 'DELETE').then(reload, y => setFail(y.message))
  const report = (x) => [`## ${x.name}`, x.what, '```sql\n' + x.sql + '\n```', x.issue && isWrong(x) && `labukDB: ${x.issue.labukdb.slice(0, 400)}\nExpected: ${x.issue.sqlite.slice(0, 400)}`].filter(Boolean).join('\n\n')

  return <>
    <Head title="Correctness" sub={d.last_check ? `Last run ${when(d.last_check.at)}` : 'Harder SQL on small sample tables that never change'}>
      <button type="button" className="btn main" disabled={checking} onClick={check}>{checking ? 'Running…' : 'Test labukDB'}</button>
    </Head>
    {(checkFail || fail) && <p className="bad" role="alert">{checkFail || fail}</p>}
    {d.last_check?.leaked > 0 && <p className="bad">{num(d.last_check.leaked)} bytes of memory were not given back.</p>}
    <Gate d={d} reload={reload} />
    <div className="filters" role="group" aria-label="Show">{[['all', `All ${list.length}`], ['w', `✗ Wrong ${count('w')}`], ['c', `! Crash ${count('c')}`], ['u', `○ Unsupported ${count('u')}`], ['p', `✓ Passed ${count('p')}`]].map(([k, text]) =>
      <button key={k} type="button" aria-pressed={k === filter} onClick={() => setFilter(k)}>{text}</button>)}</div>
    <div className="cols">
      <section className="card wide"><h2>Every check, one tile each</h2>
        <div className="tiles">{list.map(c => <button key={c.name} type="button" title={c.name} aria-label={`${c.n}. ${c.name}: ${LOOK[c.s][1]}`} aria-pressed={c === sel}
          className={`t-${c.s}${filter !== 'all' && filter !== c.s ? ' dim' : ''}`} onClick={() => setPicked(c.name)}><span>{LOOK[c.s][0]}</span>{c.n}</button>)}</div>
        {filter !== 'all' && <ul className="matches">{list.filter(c => c.s === filter).map(c => <li key={c.name}><button type="button" className="plain-link" onClick={() => setPicked(c.name)}>{c.n}. {c.name}</button></li>)}</ul>}
      </section>
      <aside className="card detail" aria-label="Selected check">
        <span className={`t-label t-${sel.s}`}>{LOOK[sel.s][0]} {LOOK[sel.s][1]} · check {sel.n}</span>
        <h2>{sel.name}</h2>
        {sel.uses && <p className="meta">Exercises: {sel.uses}</p>}
        <pre>{sel.sql}</pre>
        {sel.q?.what && <p className="bad">{sel.q.what}</p>}
        {sel.q?.triage && <p className="triage"><b>Likely cause: {sel.q.triage.cause}.</b> {sel.q.triage.summary}</p>}
        {sel.s === 'w' && issue && <dl><dt>labukDB</dt><dd>{issue.labukdb.slice(0, 300)}</dd><dt>Expected</dt><dd>{issue.sqlite.slice(0, 300)}</dd></dl>}
        {sel.q && <p className="meta">{plural(sel.q.rows, 'row')} expected · {sel.q.ms} ms on labukDB</p>}
        <div className="actions"><button type="button" className="btn main" onClick={() => open(sel.sql)}>Open in Workbench</button>
          <button type="button" className="btn" onClick={() => explain(sel.sql)}>Explain</button>
          <Copy text={report({ ...sel, what: sel.q?.what || '', issue })}>Copy as issue</Copy></div>
      </aside>
    </div>
    <div className="cols">
      <Probes probes={d.last_check?.probes || []} />
      <Fuzz reload={reload} open={open} />
    </div>
    {others.length > 0 && <details className="unfold" open><summary>Found outside the checks: your queries and the Lab's own tests <em className="count">{others.length}</em></summary>
      <ul className="issues">{others.map(x => <li key={x.id}><b>{isWrong(x) ? '✗' : isCrash(x) ? '!' : '○'} {x.name}</b><p>{x.what}</p>{x.sql && <code>{x.sql}</code>}
        <small>{x.what.startsWith('Different') && `labukDB: ${x.labukdb.slice(0, 160)} Expected: ${x.sqlite.slice(0, 160)}. `}Seen {plural(x.times, 'time')}, last {when(x.last)}.</small>
        <div className="actions">{x.sql && <button type="button" className="btn small" onClick={() => open(x.sql)}>Open in Workbench</button>}<button type="button" className="btn small" onClick={() => clear(x)}>Clear</button></div></li>)}</ul></details>}
    <details className="unfold"><summary>Known limits, written down by hand <em className="count">{d.known.length}</em></summary><ul className="issues">{d.known.map(x => <li key={x.name}><b>{x.name}</b><p>{x.what}</p></li>)}</ul></details>
  </>
}


/** The verdict on the last run: worse than the baseline or not. The same verdict the test command gives. */
function Gate({ d, reload }) {
  const g = d.last_check?.gate, b = d.baseline, job = useJob(reload), [size, setSize] = useState('100k')
  const accept = () => window.confirm('Make this build of labukDB the baseline? Every later run is judged against what it does now: '
    + 'its wrong answers and crashes stop counting as new, and its benchmark times become the speed bar.') && job.run('/lab/accept', { bench: size || null })
  if (!d.last_check) return null
  if (!g) return <p className="meta">This run was made before runs were judged against a baseline. Run the tests again.</p>
  return <section className={`card gate ${g.ok ? 'ok' : 'no'}`} role="status" aria-label="Verdict">
    <b className="verdict-word">{g.ok ? 'PASS' : 'FAIL'}</b>
    <div><p>{g.ok ? 'Nothing is worse than the baseline' : `${plural(g.fail.length, 'thing')} worse than the baseline`}{b ? `, accepted ${b.at} with ${b.tests} tests` : ''}.
      {' '}{g.counts.pass} of {g.total} pass · {g.counts.wrong} wrong · {g.counts.crash} {g.counts.crash === 1 ? 'crash' : 'crashes'} · {g.counts.unsupported} not supported.</p>
      {g.fail.length > 0 && <ul>{g.fail.map(x => <li key={x}>{x}</li>)}</ul>}
      {g.better.length > 0 && <p className="is-right">Better: {g.better.join('; ')}.</p>}
      {g.new.length > 0 && <p className="meta">{plural(g.new.length, 'new test')} failing, not judged until accepted into the baseline.</p>}
      <div className="actions">
        <label className="field">Benchmark <select value={size} onChange={e => setSize(e.target.value)} disabled={job.busy}>
          <option value="100k">100,000 rows, 3 runs</option><option value="10k">10,000 rows, 3 runs</option><option value="1m">1,000,000 rows, 3 runs</option>
          <option value="">Keep the baseline's times</option></select></label>
        <button type="button" className="btn" disabled={job.busy} onClick={accept}>{job.busy ? 'Accepting…' : 'Accept this build as the baseline'}</button>
      </div>
      {job.busy && <p className="meta" role="status">{job.job.step}</p>}
      {job.job?.state === 'failed' && <p className="bad">{job.job.step}</p>}
      {job.job?.state === 'done' && <p className="is-right">Baseline written ({job.job.accept?.baseline?.tests} tests). Commit <code>tests/baseline.json</code> to keep it.</p>}
    </div>
  </section>
}

const Probes = ({ probes }) => <section className="card wide"><h2>Probes <small className="meta">measured on labukDB itself, not answers</small></h2>
  {probes.length ? <ul className="probes">{probes.map(p => <li key={p.name}>
    <b className={p.ok === true ? 'is-right' : p.ok === false ? 'is-wrong' : 'meta'}>{p.ok === true ? '✓' : p.ok === false ? '✗' : '–'} {p.name}</b><small>{p.what}</small></li>)}</ul>
    : <p className="meta">Run the tests to measure them.</p>}</section>

/** Random queries compared with DuckDB and SQLite, to find what no test asks. */
function Fuzz({ reload, open }) {
  const [count, setCount] = useState(200), [seed, setSeed] = useState(''), [keep, setKeep] = useState(false), job = useJob(reload), r = job.job?.fuzz
  return <section className="card stack-2"><h2>Fuzzing</h2>
    <p className="meta">Random queries on the sample tables, compared with DuckDB and SQLite. The same seed makes the same queries.</p>
    <div className="actions">
      <label className="field">Queries <input type="number" min="10" max="2000" step="50" value={count} onChange={e => setCount(+e.target.value)} /></label>
      <label className="field">Seed <input inputMode="numeric" placeholder="random" value={seed} onChange={e => setSeed(e.target.value.replace(/\D/g, ''))} /></label>
      <label className="field check"><input type="checkbox" checked={keep} onChange={e => setKeep(e.target.checked)} /> Keep findings as tests</label>
      <button type="button" className="btn main" disabled={job.busy} onClick={() => job.run('/lab/fuzz', { count, seed: seed === '' ? null : +seed, save: keep })}>{job.busy ? 'Fuzzing…' : 'Fuzz labukDB'}</button>
    </div>
    {job.busy && <p className="meta" role="status">{job.job.step}</p>}
    {job.job?.state === 'failed' && <p className="bad">{job.job.step}</p>}
    {r && <>
      <p>Seed {r.seed}: {r.count} queries · <b className="is-right">{r.tally.ok} right</b> · <b className={r.tally.wrong ? 'is-wrong' : ''}>{r.tally.wrong} wrong</b> · {r.tally.crash} crashed · {r.tally.unsupported} not supported · {r.tally.skip} without a reference</p>
      {r.findings.length > 0 ? <ul className="issues">{r.findings.map(f => <li key={f.sql}><b>{f.verdict === 'wrong' ? '✗' : '!'} {f.features.join(', ')}</b><p>{f.what}</p><code>{f.sql}</code>
        <div className="actions"><button type="button" className="btn small" onClick={() => open(f.sql)}>Open in Workbench</button></div></li>)}</ul>
        : <p className="meta">No new kind of failure found.</p>}
      <p className="meta">Each finding is also an issue below.{r.saved != null ? ` ${plural(r.saved, 'new test')} added to tests/sql/found.slt.` : ' Tick "Keep findings as tests" to add them to tests/sql/found.slt.'}</p>
    </>}
  </section>
}
