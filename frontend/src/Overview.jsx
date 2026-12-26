import { Head, isCrash, isWrong, num, plural, when } from './lib'

const median = (a) => { const s = [...a].sort((x, y) => x - y), m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2 }

/** labukDB's time over DuckDB's, for the benchmark queries both answered. */
function against(d, size) {
  const run = d.runs[size]?.[0] || Object.values(d.runs).find(r => r.length)?.[0]
  const ratios = run?.results.filter(q => q.ms.labukdb != null && q.ms.duckdb > 0 && !q.error.labukdb && !q.what).map(q => q.ms.labukdb / q.ms.duckdb) || []
  return ratios.length ? { x: median(ratios), n: ratios.length, at: run.at } : null
}

const Kpi = ({ label, value, of, note, tone }) => <section className="card kpi"><span>{label}</span><b>{value}{of != null && <small> / {of}</small>}</b><em className={tone}>{note}</em></section>

export function Overview({ d, size, go, open, all, checking, checkFail, bench }) {
  const last = d.last_check, runs = d.check_runs, now = runs.at(-1), speed = against(d, size)
  const was = new Map((d.previous_check?.questions || []).map(q => [q.name, q.ok]))
  const fixed = last?.questions.filter(q => q.ok && was.get(q.name) === false).map(q => q.name) || []
  const broke = last?.questions.filter(q => !q.ok && was.get(q.name) === true).map(q => q.name) || []
  const [latest, earlier] = d.runs[size] || []
  const slower = latest?.results.filter(q => { const b = earlier?.results.find(x => x.name === q.name)?.ms.labukdb, a = q.ms.labukdb; return a != null && b && (a - b) / b > .1 }).map(q => q.name) || []

  // Worst first: an answer that is silently wrong, then limits seen by hand, then features that fail loudly.
  const isUnsupported = (x) => !isWrong(x) && !isCrash(x)
  const failing = last ? last.questions.filter(q => !q.ok) : d.issues
  const mine = d.issues.filter(x => x.name === 'Your query' && isWrong(x))
  const fix = [
    ...failing.filter(isWrong).map(x => ({ tag: 'Wrong', tone: 'bad', name: x.name, why: x.what, sql: x.sql })),
    ...(last ? mine.map(x => ({ tag: 'Wrong', tone: 'bad', name: x.sql, why: x.what, sql: x.sql })) : []),
    ...failing.filter(isCrash).map(x => ({ tag: 'Crash', tone: 'warn', name: x.name, why: x.what, sql: x.sql })),
    // What an answer cannot show: memory left behind, values lost on the way, columns read for nothing
    ...(last?.probes || []).filter(p => p.ok === false).map(p => ({ tag: 'Probe', tone: p.name === 'Memory given back' ? 'bad' : 'warn', name: p.name, why: p.what })),
    // Found by fuzzing and not a test yet (a saved one is already in the list above)
    ...d.issues.filter(x => x.name.startsWith('Fuzzing') && !isUnsupported(x) && !d.checks.some(c => c.sql === x.sql))
      .map(x => ({ tag: isWrong(x) ? 'Wrong' : 'Crash', tone: isWrong(x) ? 'bad' : 'warn', name: x.name, why: x.what, sql: x.sql })),
    ...d.known.map(x => ({ tag: 'Known', tone: 'warn', name: x.name, why: x.what })),
  ]
  const unsupported = last?.questions.filter(q => !q.ok && !isWrong(q) && !isCrash(q)) || []

  return <>
    <Head title="Overview" sub="Is this build better than the last one?">
      <button type="button" className="btn main" disabled={checking || bench.busy} onClick={all}>{checking ? 'Running checks…' : bench.busy ? bench.job.step : d.library ? 'Run checks and benchmark' : 'Run all checks'}</button>
    </Head>
    {checkFail && <p className="bad" role="alert">{checkFail}</p>}
    <div className="kpis">
      <Kpi label="Checks passing" value={now ? now.passed : '–'} of={now?.total ?? d.checks.length}
        note={!now ? 'Not run yet' : d.previous_check ? `${fixed.length} fixed, ${broke.length} broken since ${when(d.previous_check.at)}` : 'First recorded run'} tone={broke.length ? 'is-wrong' : fixed.length ? 'is-right' : 'meta'} />
      <Kpi label="Wrong answers" value={now ? now.wrong : '–'} note="Silent errors: fix these first" tone={now?.wrong ? 'is-wrong' : 'meta'} />
      <Kpi label="Not supported" value={now ? now.unsupported : '–'} note={now?.crash ? `Fails loudly, safer. ${plural(now.crash, 'crash', 'crashes')} as well` : 'Fails loudly, so safer'} tone={now?.crash ? 'is-warn' : 'meta'} />
      <Kpi label="Time against DuckDB" value={speed ? `${speed.x.toFixed(1)}×` : '–'} note={speed ? `median of ${plural(speed.n, 'benchmark query', 'benchmark queries')}` : 'No benchmark run yet'} tone={speed && speed.x > 1 ? 'is-warn' : 'meta'} />
      <Kpi label="Memory left behind" value={last ? (last.leaked ? `${num(last.leaked)} B` : '0 B') : '–'} note={!last ? 'Not run yet' : last.leaked ? 'Not given back' : 'All Arrow buffers returned'} tone={last?.leaked ? 'is-wrong' : 'meta'} />
    </div>
    <Auto auto={d.auto} causes={d.last_check?.gate?.causes} />
    <div className="cols">
      <section className="card wide"><h2>Fix next, ranked by harm</h2>
        <ul className="fixes">{fix.map((f, i) => <li key={i}><button type="button" onClick={() => f.sql ? open(f.sql) : go('checks')}>
          <span className={`tag ${f.tone}`}>{f.tag}</span><span><b>{f.name}</b><small>{f.why}</small></span></button></li>)}</ul>
        {unsupported.length > 0 && <p className="meta">Then <button type="button" className="plain-link" onClick={() => go('checks')}>{plural(unsupported.length, 'check')} labukDB cannot run yet</button>.</p>}
      </section>
      <div className="stack">
        <section className="card"><h2>Passing checks by run</h2>
          {runs.length ? <div className="history">{runs.slice(-10).map(r => <div key={r.at} title={`${when(r.at)}: ${r.passed} of ${r.total}`}>
            <span>{r.passed}</span><i style={{ height: `${r.passed / r.total * 130}px` }} className={r === now ? 'now' : undefined} /><small>{new Date(r.at * 1000).toLocaleDateString([], { day: 'numeric', month: 'short' })}</small></div>)}</div>
            : <p className="meta">Run the checks to start the history.</p>}
        </section>
        <section className="card"><h2>{last && d.previous_check && d.previous_check.build === last.build ? 'Since the run before' : 'Since the last build'}</h2>
          {d.previous_check || earlier ? <>
            <p><b className="is-right">Fixed</b> · {fixed.join(', ') || 'nothing'}</p>
            <p><b className="is-wrong">Broke</b> · {broke.join(', ') || 'nothing'}</p>
            <p><b className="is-warn">Slower</b> · {slower.join(', ') || (earlier ? 'nothing' : 'needs two benchmark runs')}</p>
          </> : <p className="meta">Shows what changed once there are two runs.</p>}
        </section>
      </div>
    </div>
  </>
}

/** The Lab testing each new build of labukDB by itself, and the causes triage found. */
function Auto({ auto, causes }) {
  if (!auto) return null
  const l = auto.last
  return <section className="card auto"><h2>Automatic testing <small className="meta">{auto.on ? 'on: each new mvn install of labukDB is tested' : 'off ("watch": false in lab.json)'}</small></h2>
    {auto.due && <p className="is-warn">A new build is waiting; the Lab is testing it now or within 20 seconds.</p>}
    {l ? <p><b className={l.ok ? 'is-right' : 'is-wrong'}>{l.ok ? 'PASS' : 'FAIL'}</b> · labukDB built {when(l.build)}, tested {when(l.at)} · {l.counts.pass} of {l.total} pass · {plural(l.findings, 'new fuzzing finding')} · report <code>data/reports/{l.file}</code></p>
      : <p className="meta">No automatic run yet.</p>}
    {causes && Object.keys(causes).length > 0 && <><h3>Likely causes of the failing tests, found by triage</h3>
      <ul className="causes">{Object.entries(causes).map(([c, names]) => <li key={c}><b>{c}</b> <em className="count">{names.length}</em><small>{names.join(', ')}</small></li>)}</ul></>}
  </section>
}
