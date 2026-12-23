import { Head, ms, num, Pick, when } from './lib'

export function Benchmark({ d, size, setSize, bench: job, runBench, explain }) {
  const [now, before] = d.runs[size] || []
  const max = now ? Math.max(...[now, before].filter(Boolean).flatMap(r => r.results.flatMap(q => [q.ms.labukdb, q.ms.duckdb, q.ms.sqlite])).filter(x => x != null), 1) : 1
  const at = (x) => `${2 + x / max * 96}%`
  const gap = now?.results.filter(q => q.ms.labukdb != null && q.ms.duckdb > 0 && !q.error.labukdb).sort((a, b) => b.ms.labukdb / b.ms.duckdb - a.ms.labukdb / a.ms.duckdb)[0]
  return <>
    <Head title="Benchmark" sub="Seven queries, the same Parquet files, the same 512 MB">
      <Pick label="Rows" value={size} set={setSize} options={Object.entries(d.sizes).map(([k, n]) => [k, `${num(n)} rows`])} />
      <button type="button" className="btn main" disabled={job.busy || !d.library} onClick={runBench}>{job.busy ? 'Running…' : 'Run benchmark'}</button>
    </Head>
    <p role="status" className="meta">{job.busy && job.job.step}{job.job?.state === 'failed' && <span className="bad">{job.job.step}</span>}
      {!d.library && "The benchmark is made from labuk-library's pages. Set its data/lake folder in lab.json."}</p>
    {!now ? <p className="empty">No run at this size yet. A million rows takes about half a minute.</p> : <>
      <div className="legend-bar"><span><i className="m-lab" /> labukDB now</span>{before && <span><i className="m-was" /> run before</span>}<span><i className="m-duck" /> DuckDB</span><span><i className="m-lite" /> SQLite</span><span className="meta">Left is faster</span></div>
      <div className="card scroll"><div className="dots">
        <div className="dot-row dot-head"><span>Query</span><span>0 to {ms(max)}</span><span>labukDB</span><span>vs DuckDB</span><span>Change</span></div>
        {now.results.map(q => {
          const lab = q.ms.labukdb, duck = q.ms.duckdb, lite = q.ms.sqlite, was = before?.results.find(x => x.name === q.name)?.ms.labukdb
          const change = lab != null && was ? (lab - was) / was : 0
          return <div className="dot-row" key={q.name}>
            <span><button type="button" className="plain-link" title={q.sql} onClick={() => explain(q.sql)}>{q.name}</button>
              <small>{q.uses}{q.error.labukdb ? <b className="is-wrong" title={q.error.labukdb}> ✗ failed</b> : q.what && <b className="is-wrong" title={q.what}> ✗ wrong answer</b>}</small></span>
            <span className="track" title={`labukDB ${ms(lab)}, DuckDB ${ms(duck)}, SQLite ${ms(lite)}${was != null ? `, before ${ms(was)}` : ''}`}>
              {lab != null && duck != null && <i className="join" style={{ left: at(Math.min(lab, duck)), width: `${Math.abs(lab - duck) / max * 96}%` }} />}
              {was != null && <i className="m-was" style={{ left: at(was) }} />}{lite != null && <i className="m-lite" style={{ left: at(lite) }} />}
              {duck != null && <i className="m-duck" style={{ left: at(duck) }} />}{lab != null && <i className="m-lab" style={{ left: at(lab) }} />}</span>
            <span>{ms(lab)}</span>
            <span className={lab != null && duck ? (lab <= duck ? 'is-right' : 'is-wrong') : ''}>{lab != null && duck ? `${(lab / duck).toFixed(1)}×` : '–'}</span>
            <span className={change > .1 ? 'is-wrong' : change < -.1 ? 'is-right' : 'meta'}>{Math.abs(change) > .1 ? `${change > 0 ? '▲' : '▼'} ${Math.round(Math.abs(change) * 100)}%` : '–'}</span>
          </div>
        })}
      </div></div>
      {gap && <p className="card gap"><b>Biggest gap:</b> {gap.name}, where labukDB takes {(gap.ms.labukdb / gap.ms.duckdb).toFixed(1)}× as long as DuckDB ({ms(gap.ms.labukdb)} against {ms(gap.ms.duckdb)}). <button type="button" className="plain-link" onClick={() => explain(gap.sql)}>See how it runs</button></p>}
      {now.results.filter(q => q.error.labukdb).map(q => <p className="bad" key={q.name}>{q.name}: {q.error.labukdb}</p>)}
      <p className="meta">Run {when(now.at)}{before && `, compared with ${when(before.at)}${before.build !== now.build ? ' (an earlier build of labukDB)' : ' (the same build)'}`}. Each time is the middle of several runs after one warm-up and includes sending the rows to this app. labukDB runs as a separate program, which costs it a few milliseconds each time, and after the warm-up it takes decoded files from its own memory while DuckDB decodes them again. Pick a query to see how it runs.</p>
    </>}
  </>
}
