/* Where two engines' answers differ, row by row and cell by cell.
   It follows the backend's rule (lake.same): numbers are equal within a small tolerance, an empty value equals NULL, and
   without ORDER BY the rows may come in any order. */

const NUMBER = /^-?\d+(\.\d+)?(E-?\d+)?$/i

const norm = (v) => v == null || v === '' ? '' : typeof v === 'number' ? v : typeof v === 'string' && NUMBER.test(v) ? Number(v) : String(v)
const equal = (a, b) => typeof a === 'number' && typeof b === 'number'
  ? Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(a), Math.abs(b)) : a === b

/** True when the query's outermost part sorts its rows, the same test the backend uses. */
export const isOrdered = (sql) => /order\s+by/i.test(sql.split(')').pop())

/**
 * Compares `mine` (labukDB's rows) with `theirs` (another engine's).
 * Returns marks for each side: marks[i] is null for a row that matches, {kind: 'changed', cells: Set} for a row that matches a row
 * of the other side except in some cells, or {kind: 'only'} for a row the other side does not have.
 */
export function diff(mine, theirs, ordered) {
  const colsA = Object.keys(mine[0] || {}), colsB = Object.keys(theirs[0] || {})
  const shared = colsA.filter(c => colsB.includes(c))
  const out = {
    mine: mine.map(() => null), theirs: theirs.map(() => null),
    onlyMine: colsA.filter(c => !colsB.includes(c)), onlyTheirs: colsB.filter(c => !colsA.includes(c)),
  }
  const differing = (a, b) => shared.filter(c => !equal(norm(a[c]), norm(b[c])))
  const changed = (i, j, cells) => { out.mine[i] = { kind: 'changed', cells, with: j }; out.theirs[j] = { kind: 'changed', cells, with: i } }

  if (ordered) {
    for (let i = 0; i < Math.max(mine.length, theirs.length); i++) {
      if (i >= mine.length) out.theirs[i] = { kind: 'only' }
      else if (i >= theirs.length) out.mine[i] = { kind: 'only' }
      else {
        const cells = differing(mine[i], theirs[i])
        if (cells.length) changed(i, i, new Set(cells))
      }
    }
  } else {
    // Match equal rows first, ignoring order, then pair what is left with its closest row on the other side.
    const key = (r) => JSON.stringify(shared.map(c => { const v = norm(r[c]); return typeof v === 'number' ? +v.toPrecision(9) : v }))
    const waiting = new Map()
    theirs.forEach((r, j) => { const k = key(r); waiting.set(k, [...(waiting.get(k) || []), j]) })
    const leftMine = []
    mine.forEach((r, i) => { const free = waiting.get(key(r)); if (free?.length) free.shift(); else leftMine.push(i) })
    const leftTheirs = new Set([...waiting.values()].flat())
    for (const i of leftMine) {
      let best = null, fewest = Infinity
      for (const j of leftTheirs) {
        const n = differing(mine[i], theirs[j]).length
        if (n < fewest) { best = j; fewest = n }
      }
      if (best != null && fewest <= shared.length / 2) {
        leftTheirs.delete(best)
        changed(i, best, new Set(differing(mine[i], theirs[best])))
      } else out.mine[i] = { kind: 'only' }
    }
    for (const j of leftTheirs) out.theirs[j] = { kind: 'only' }
  }
  const count = (marks, kind) => marks.filter(m => m?.kind === kind).length
  out.counts = { changed: count(out.mine, 'changed'), onlyMine: count(out.mine, 'only'), onlyTheirs: count(out.theirs, 'only') }
  out.any = out.counts.changed + out.counts.onlyMine + out.counts.onlyTheirs + out.onlyMine.length + out.onlyTheirs.length > 0
  return out
}
