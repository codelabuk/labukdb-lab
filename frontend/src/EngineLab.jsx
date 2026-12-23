import { useEffect, useState } from 'react'
import { api, Status, useApi, useJob, useKept, when } from './lib'
import { Overview } from './Overview'
import { Workbench } from './Workbench'
import { Explain } from './Explain'
import { Correctness } from './Correctness'
import { Benchmark } from './Benchmark'

const TABS = [['overview', 'Overview'], ['query', 'Workbench'], ['explain', 'Explain'], ['checks', 'Correctness'], ['bench', 'Benchmark']]
const OLD = { issues: 'checks' }  // links from the earlier layout still land

/** The open screen, kept in the address so a reload or a link lands on it. */
function useTab() {
  const read = () => { const h = location.hash.slice(1); return OLD[h] || (TABS.some(([k]) => k === h) ? h : 'overview') }
  const [tab, set] = useState(read)
  useEffect(() => { const on = () => set(read()); addEventListener('hashchange', on); return () => removeEventListener('hashchange', on) }, [])
  return [tab, (k) => { history.replaceState(null, '', '#' + k); set(k); scrollTo(0, 0) }]
}

/** The frame around the five screens, and what they share: the query, its trace, and the slow jobs. */
export function EngineLab({ theme }) {
  const { data: d, error, reload } = useApi('/lab'), [tab, setTab] = useTab()
  const [sql, setSql] = useKept('lab-sql', 'SELECT grp, COUNT(slug) AS concepts, SUM(pages) AS pages FROM sample_concepts GROUP BY grp ORDER BY grp')
  const [wanted, setWanted] = useState(null)
  const [trace, setTrace] = useState({})
  const [checking, setChecking] = useState(false), [checkFail, setCheckFail] = useState('')
  const [size, setSize] = useKept('lab-size', '100k'), bench = useJob(reload)

  const open = (text) => { setSql(text); setWanted({ sql: text }); setTab('query') }
  const explain = (text = sql) => {
    setSql(text); setTab('explain'); setTrace({ sql: text, busy: true })
    api('/lab/trace', 'POST', { sql: text }).then(ran => setTrace({ sql: text, ran }), x => setTrace({ sql: text, fail: x.message }))
  }
  const check = () => {
    setChecking(true); setCheckFail('')
    return api('/lab/check', 'POST', {}).then(() => { reload(); return true }, x => { setCheckFail(x.message); return false }).finally(() => setChecking(false))
  }
  const runBench = () => bench.run('/lab/bench', { size })
  const all = () => check().then(ok => { if (ok && d.library) runBench() })
  const shared = { d, reload, sql, setSql, open, explain, check, checking, checkFail, size, setSize, bench, runBench }

  const broken = d?.last_check?.questions.filter(q => !q.ok).length
  return <div className="shell">
    <nav className="rail" aria-label="Screens">
      <a className="brand" href="#overview">labukDB <span>Lab</span></a>
      {TABS.map(([k, name]) => <button key={k} type="button" aria-current={tab === k ? 'page' : undefined} onClick={() => setTab(k)}>{name}
        {k === 'checks' && broken > 0 && <em className="count">{broken}</em>}</button>)}
      <div className="rail-foot">
        {d && <p title={d.library || undefined}>labukDB {d.build ? when(d.build) : 'not built'}<br />DuckDB {d.duckdb || 'not installed'}<br />
          {d.library ? 'library: read-only' : 'no library set'}</p>}
        {theme}
      </div>
    </nav>
    <main className="page">
      {!d ? <Status error={error} /> : TABS.map(([k]) =>
        // Screens stay mounted when hidden, so a result or a trace is still there after looking at another one.
        <section key={k} hidden={tab !== k} aria-label={TABS.find(t => t[0] === k)[1]}>
          {k === 'overview' && <Overview {...shared} all={all} go={setTab} />}
          {k === 'query' && <Workbench {...shared} wanted={wanted} />}
          {k === 'explain' && <Explain {...shared} trace={trace} />}
          {k === 'checks' && <Correctness {...shared} />}
          {k === 'bench' && <Benchmark {...shared} />}
        </section>)}
    </main>
  </div>
}
