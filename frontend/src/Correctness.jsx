import { useState } from 'react'
import { api, Copy, Head, isCrash, isWrong, num, plural, when } from './lib'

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
        {sel.s === 'w' && issue && <dl><dt>labukDB</dt><dd>{issue.labukdb.slice(0, 300)}</dd><dt>Expected</dt><dd>{issue.sqlite.slice(0, 300)}</dd></dl>}
        {sel.q && <p className="meta">{plural(sel.q.rows, 'row')} expected · {sel.q.ms} ms on labukDB</p>}
        <div className="actions"><button type="button" className="btn main" onClick={() => open(sel.sql)}>Open in Workbench</button>
          <button type="button" className="btn" onClick={() => explain(sel.sql)}>Explain</button>
          <Copy text={report({ ...sel, what: sel.q?.what || '', issue })}>Copy as issue</Copy></div>
      </aside>
    </div>
    {others.length > 0 && <details className="unfold" open><summary>Found outside the checks: your queries and the Lab's own tests <em className="count">{others.length}</em></summary>
      <ul className="issues">{others.map(x => <li key={x.id}><b>{isWrong(x) ? '✗' : isCrash(x) ? '!' : '○'} {x.name}</b><p>{x.what}</p>{x.sql && <code>{x.sql}</code>}
        <small>{x.what.startsWith('Different') && `labukDB: ${x.labukdb.slice(0, 160)} Expected: ${x.sqlite.slice(0, 160)}. `}Seen {plural(x.times, 'time')}, last {when(x.last)}.</small>
        <div className="actions">{x.sql && <button type="button" className="btn small" onClick={() => open(x.sql)}>Open in Workbench</button>}<button type="button" className="btn small" onClick={() => clear(x)}>Clear</button></div></li>)}</ul></details>}
    <details className="unfold"><summary>Known limits, written down by hand <em className="count">{d.known.length}</em></summary><ul className="issues">{d.known.map(x => <li key={x.name}><b>{x.name}</b><p>{x.what}</p></li>)}</ul></details>
  </>
}
