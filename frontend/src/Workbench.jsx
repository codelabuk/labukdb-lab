import { useEffect, useMemo, useRef, useState } from 'react'
import { api, Copy, Head, plural, useKept } from './lib'
import { diff, isOrdered } from './diff'

const ENGINES = [['labukdb', 'labukDB'], ['duckdb', 'DuckDB'], ['sqlite', 'SQLite']]
const NAME = Object.fromEntries(ENGINES)
const ABOUT = { sample: 'Sample, never changes', library: "labuk-library, read-only", benchmark: 'Benchmark' }
const WORDS = /('(?:[^']|'')*'?)|\b(SELECT|FROM|WHERE|GROUP|BY|ORDER|HAVING|LIMIT|OFFSET|JOIN|LEFT|RIGHT|FULL|INNER|CROSS|ON|USING|AS|AND|OR|NOT|IN|IS|NULL|LIKE|BETWEEN|EXISTS|UNION|ALL|INTERSECT|EXCEPT|DISTINCT|CASE|WHEN|THEN|ELSE|END|WITH|OVER|PARTITION|ROWS|ASC|DESC)\b|\b(COUNT|SUM|AVG|MIN|MAX|ROW_NUMBER|RANK|DENSE_RANK|LAG|LEAD|NTILE|UPPER|COALESCE|CAST|ROUND|SUBSTR)\b|\b(\d+(?:\.\d+)?)\b/gi

/** The SQL with colours, drawn behind the text box that holds it. */
function paint(sql) {
  const out = []
  let at = 0
  for (const m of sql.matchAll(WORDS)) {
    out.push(sql.slice(at, m.index), <span key={m.index} className={m[1] ? 's-text' : m[2] ? 's-key' : m[3] ? 's-fn' : 's-num'}>{m[0]}</span>)
    at = m.index + m[0].length
  }
  out.push(sql.slice(at), '\n')
  return out
}

function Editor({ sql, set, onKeyDown }) {
  const back = useRef(), lines = sql.split('\n').length
  return <div className="code">
    <div className="gutter" aria-hidden="true">{Array.from({ length: Math.max(lines, 5) }, (_, i) => <span key={i}>{i + 1}</span>)}</div>
    <div className="code-area">
      <pre ref={back} aria-hidden="true">{paint(sql)}</pre>
      <textarea aria-label="SQL" spellCheck={false} wrap="off" rows={Math.max(lines, 5)} value={sql} onChange={e => set(e.target.value)} onKeyDown={onKeyDown}
        onScroll={e => { back.current.scrollLeft = e.target.scrollLeft; back.current.scrollTop = e.target.scrollTop }} />
    </div>
  </div>
}

function Catalog({ tables, put, past, open }) {
  const [find, setFind] = useState(''), [shown, setShown] = useState('')
  const q = find.trim().toLowerCase()
  const hit = (t) => !q || t.name.includes(q) || t.columns.some(c => c.toLowerCase().includes(q))
  return <aside className="catalog" aria-label="Tables and history">
    <input type="search" aria-label="Filter tables and columns" placeholder="Filter tables and columns" value={find} onChange={e => setFind(e.target.value)} />
    {Object.entries(ABOUT).map(([k, name]) => {
      const list = tables.filter(t => t.about === k && hit(t))
      return list.length > 0 && <div key={k}><h3>{name}</h3>{list.map(t => {
        const isOpen = shown === t.name || (q && t.columns.some(c => c.toLowerCase().includes(q)))
        return <div key={t.name} className={isOpen ? 'table open' : 'table'}>
          <button type="button" aria-expanded={!!isOpen} onClick={() => setShown(shown === t.name ? '' : t.name)}>{t.name}</button>
          {isOpen && <>{t.columns.map((c, i) => <div className="column" key={c}><span>{c}</span><span>{t.types?.[i]}</span></div>)}
            <button type="button" className="use" onClick={() => put(`SELECT ${t.columns.join(', ')}\nFROM ${t.name}\nLIMIT 50`)}>Query this table</button></>}
        </div>
      })}</div>
    })}
    <p className="meta">Benchmark tables appear after a benchmark of that size.</p>
    {past.length > 0 && <div><h3>History</h3>{past.map(h => <button type="button" className="past" key={h.sql} title={h.sql} onClick={() => open(h.sql)}>
      <span className={h.ok ? 'is-right' : 'is-wrong'}>{h.ok ? '✓' : '✗'}</span> {h.sql.replace(/\s+/g, ' ')}</button>)}</div>}
  </aside>
}

export function Workbench({ d, reload, sql, setSql, explain, wanted }) {
  const [compare, setCompare] = useKept('lab-compare', true)
  const [past, setPast] = useKept('lab-history', [])
  const [r, setR] = useState(null), [busy, setBusy] = useState(false), [fail, setFail] = useState('')
  const run = (text = sql, all = compare) => {
    setBusy(true); setFail(''); setR(null)
    const keep = (ok) => setPast(p => [{ sql: text, ok }, ...p.filter(h => h.sql !== text)].slice(0, 12))
    api('/lab/query', 'POST', { sql: text, compare: all }).then(x => {
      setR({ ...x, sql: text }); keep(!x.wrong && !x.answers.labukdb.error); if (x.wrong) reload()
    }, x => { setFail(x.message); keep(false) }).finally(() => setBusy(false))
  }
  // A query sent here from another screen runs at once, against all three.
  useEffect(() => { if (wanted) { setCompare(true); run(wanted.sql, true) } }, [wanted])
  const keys = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !busy) { e.preventDefault(); run() } }
  const load = (text) => { setSql(text); setR(null); setFail('') }

  return <>
    <Head title="Workbench" sub="Run SQL and check the answer">
      <div className="pick" role="group" aria-label="Run on">
        <button type="button" aria-pressed={!compare} onClick={() => setCompare(false)}>labukDB only</button>
        <button type="button" aria-pressed={compare} onClick={() => setCompare(true)}>Compare 3 engines</button>
      </div>
    </Head>
    <div className="bench-area">
      <Catalog tables={d.tables} put={load} past={past} open={load} />
      <div className="work">
        <div className="editor">
          <Editor sql={sql} set={setSql} onKeyDown={keys} />
          <div className="actions">
            <button type="button" className="btn main" disabled={busy} onClick={() => run()}>{busy ? 'Running…' : '▶ Run'}</button>
            <button type="button" className="btn" onClick={() => explain()}>Explain</button>
            <span className="hint"><kbd>Ctrl</kbd>+<kbd>Enter</kbd> runs · SELECT only</span>
          </div>
        </div>
        {fail && <p className="bad" role="alert">{fail}</p>}
        {r ? <Answers r={r} explain={explain} /> : !fail && !busy && <p className="empty">Results appear here. With all three engines, any cell where labukDB differs is marked.</p>}
      </div>
    </div>
  </>
}

/** The engines' answers side by side. When labukDB disagrees, the rows and cells that differ are marked on both sides. */
function Answers({ r, explain }) {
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
  const repro = [`SQL:\n${r.sql}`, ...shown.map(([k, name]) => { const a = r.answers[k]; return `${name}: ${a.error || `${a.total} rows, first ${JSON.stringify(a.rows.slice(0, 5))}`}` })].join('\n\n')
  return <div className="answers">
    {r.answers.sqlite && <Verdict r={r} />}
    {marks.labukdb?.d.any && <DiffSummary d={marks.labukdb.d} other={NAME[marks.labukdb.against]} capped={capped} />}
    {anyDiff && <label className="toggle"><input type="checkbox" checked={onlyDiff} onChange={e => setOnlyDiff(e.target.checked)} /> Show only rows that differ</label>}
    <div className={shown.length > 1 ? 'side' : ''}>{shown.map(([k, name]) =>
      <Answer key={k} engine={k} name={name} a={r.answers[k]} m={marks[k]} onlyDiff={onlyDiff} />)}</div>
    <div className="actions next"><button type="button" className="btn" onClick={() => explain(r.sql)}>{r.wrong ? 'Find the step that went wrong' : 'See how it ran'}</button><Copy text={repro}>Copy repro</Copy></div>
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
    : !agree.length ? ['is-wrong', r.answers.labukdb.error ? `✗ ${not.join(' and ')} can run this and labukDB cannot. Saved to Correctness.` : `✗ labukDB's answer differs from ${not.join(' and ')}. Saved to Correctness.`]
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
