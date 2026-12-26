"""Random queries, to find the bugs nobody wrote a test for.

Each query is built from parts (columns, filters, grouping, a join, sorting, a limit) over the sample tables, with values taken from
the tables themselves so filters match some rows. labukDB's answer is compared with DuckDB's and SQLite's; only where those two agree
is there a reference. A query labukDB gets wrong, or crashes on, is made as small as it can be while it still fails, and can be kept
as a test in tests/sql/found.slt. The same seed makes the same queries, so a finding can be reproduced.
"""
import random
import re

from . import engine as lake
from . import slt
from .suite import kind, timed

# The sample tables' columns and the keys they can be joined on.
COLUMNS = {f"sample_{n}": dict(c) for n, (c, _, _) in lake.TABLES.items() if n != "nothing"}  # an empty table has no values to pick
JOINS = [("sample_concepts", "sample_mastery", ["slug"]), ("sample_concepts", "sample_page_concepts", ["slug"]),
         ("sample_concepts", "sample_card_topics", ["slug"]), ("sample_reading_log", "sample_page_concepts", ["book_id", "page"]),
         ("sample_card_topics", "sample_learning_events", None)]  # card_id = ref
OPS = ["=", "<>", "<", ">", "<=", ">="]
AGGS = ["COUNT", "SUM", "MIN", "MAX", "AVG"]


class Maker:
    def __init__(self, duck, seed):
        self.rand, self.values = random.Random(seed), {}
        for table, cols in COLUMNS.items():
            for col in cols:
                self.values[(table, col)] = [r["v"] for r in duck.ask(f"SELECT DISTINCT {col} AS v FROM {table} WHERE {col} IS NOT NULL ORDER BY 1 LIMIT 25")]

    def literal(self, table, col):
        v = self.rand.choice(self.values[(table, col)] or [0])
        return f"'{v}'" if isinstance(v, str) else repr(v)

    def edge(self, table, col):
        """A literal of the wrong kind or at an edge, where engines tend to slip: (literal, what it tests)."""
        v, kind_ = self.rand.choice(self.values[(table, col)] or [0]), COLUMNS[table][col]
        if kind_ == "double":
            return self.rand.choice([(str(int(v)) if isinstance(v, (int, float)) else "1", "whole number vs decimal column"),
                                     ("0", "whole number vs decimal column"), ("1", "whole number vs decimal column"), ("-1", "negative number")])
        if kind_ == "long":
            return self.rand.choice([(f"{v}.5", "decimal vs whole-number column"), (f"{v}.0", "decimal vs whole-number column"),
                                     ("0", "zero"), ("-1", "negative number")])
        v = str(v)
        return self.rand.choice([("''", "empty text"), (f"'{v.upper()}'" if v.upper() != v else f"'{v.lower()}'", "other letter case"),
                                 (f"'{v} '", "trailing space")])

    def predicate(self, sources):
        alias, table = self.rand.choice(sources)
        col, kind_ = self.rand.choice(list(COLUMNS[table].items()))
        ref = f"{alias}.{col}" if alias else col
        roll = self.rand.random()
        if kind_ == "string" and roll < .2:
            v = self.rand.choice(self.values[(table, col)] or ["a"])
            return f"{ref} LIKE '{v[:max(1, len(v) // 2)]}%'", "like"
        edgy = self.rand.random() < .35  # about a third of conditions use a literal of the wrong kind or at an edge
        if roll < .35:
            items, tags = set(), {"in"}
            for _ in range(3):
                if edgy and not items:
                    lit, tag = self.edge(table, col)
                    items.add(lit)
                    tags.add(tag)
                else:
                    items.add(self.literal(table, col))
            return f"{ref} IN ({', '.join(sorted(items))})", tuple(sorted(tags))
        op = self.rand.choice(OPS)
        if edgy:
            lit, tag = self.edge(table, col)
            return f"{ref} {op} {lit}", (f"compare {op}", tag)
        return f"{ref} {op} {self.literal(table, col)}", f"compare {op}"

    def make(self):
        """A query as parts: render() writes it, and shrink() takes parts away."""
        r = self.rand
        if r.random() < .35:
            left, right, keys = r.choice(JOINS)
            on = " AND ".join(f"a.{k} = b.{k}" for k in keys) if keys else "a.card_id = b.ref"
            sources = [("a", left), ("b", right)]
            frm, how = f"{left} a {r.choice(['JOIN', 'JOIN', 'LEFT JOIN'])} {right} b ON {on}", "join"
            how = "left join" if "LEFT" in frm else how
        else:
            table = r.choice(list(COLUMNS))
            sources, frm, how = [(None, table)], table, None
        cols = [(a, t, c) for a, t in sources for c in COLUMNS[t]]
        ref = lambda a, c: f"{a}.{c}" if a else c
        p = {"from": frm, "features": [how] if how else [], "where": [], "join_or": r.random() < .25}
        for _ in range(r.choice([0, 1, 1, 2, 3])):
            text, feature = self.predicate(sources)
            p["where"].append((text, feature))
        if r.random() < .4:  # grouped
            keys = r.sample(cols, r.choice([1, 1, 2]))
            numeric = [x for x in cols if COLUMNS[x[1]][x[2]] in ("long", "double")]
            aggs = []
            for _ in range(r.choice([1, 2])):
                fn = r.choice(AGGS if numeric else ["COUNT", "MIN", "MAX"])
                a, t, c = r.choice(numeric if fn in ("SUM", "AVG") else cols)
                aggs.append((f"{fn}({'DISTINCT ' if fn == 'COUNT' and r.random() < .2 else ''}{ref(a, c)})", fn.lower()))
            p["select"] = [(ref(a, c), f"k{i}", None) for i, (a, t, c) in enumerate(keys)] + [(e, f"v{i}", f) for i, (e, f) in enumerate(aggs)]
            p["group"] = [ref(a, c) for a, t, c in keys]
            if r.random() < .2:
                e, f = aggs[0]
                p["having"] = f"{e} > {r.choice([0, 1, 2])}"
        else:
            picked = r.sample(cols, min(len(cols), r.choice([1, 2, 3])))
            p["select"] = [(ref(a, c), f"c{i}", None) for i, (a, t, c) in enumerate(picked)]
            p["distinct"] = r.random() < .15
        if r.random() < .5:
            p["order"] = r.random() < .5  # descending
            if r.random() < .5:
                p["limit"] = r.choice([0, 1, 3, 5])
                if r.random() < .25:
                    p["offset"] = r.choice([1, 2])
        return p


def render(p):
    sel = ", ".join(f"{e} AS {n}" for e, n, _ in p["select"])
    sql = f"SELECT {'DISTINCT ' if p.get('distinct') else ''}{sel} FROM {p['from']}"
    if p["where"]:
        sql += " WHERE " + (" OR " if p["join_or"] else " AND ").join(t for t, _ in p["where"])
    if p.get("group"):
        sql += " GROUP BY " + ", ".join(p["group"])
    if p.get("having"):
        sql += " HAVING " + p["having"]
    if "order" in p:  # every output column, so the order, and so a LIMIT, has one right answer
        sql += " ORDER BY " + ", ".join(f"{e}{' DESC' if p['order'] else ''}" for e, _, _ in p["select"])
        if "limit" in p:
            sql += f" LIMIT {p['limit']}"
            if "offset" in p:
                sql += f" OFFSET {p['offset']}"
    return sql


def features(p):
    """What a query uses, to tell one finding from another."""
    out = set(p["features"]) | {t for _, f in p["where"] for t in (f if isinstance(f, tuple) else (f,))} | {f for _, _, f in p["select"] if f}
    out |= {k for k in ("distinct", "having", "offset") if p.get(k)}
    if p.get("group"):
        out.add("group by")
    if "order" in p:
        out.add("order by")
    if "limit" in p:
        out.add(f"limit {0 if p['limit'] == 0 else 'n'}")
    if len(p["where"]) > 1:
        out.add("or" if p["join_or"] else "and")
    return frozenset(out)


def smaller(p):
    """Every query one step smaller than p."""
    def copy(**change):
        return {**p, **change}
    for i in range(len(p["where"])):
        yield copy(where=p["where"][:i] + p["where"][i + 1:])
    for k in ("having", "offset", "distinct"):
        if p.get(k):
            yield {x: v for x, v in p.items() if x != k}
    if "limit" in p:
        yield {x: v for x, v in p.items() if x not in ("limit", "offset")}
    if "order" in p and "limit" not in p:
        yield {x: v for x, v in p.items() if x != "order"}
    if len(p["select"]) > 1:
        for i, (e, n, f) in enumerate(p["select"]):
            rest = p["select"][:i] + p["select"][i + 1:]
            if p.get("group") and f is None:  # a grouping column goes from GROUP BY too, but one must stay
                if len(p["group"]) > 1:
                    yield copy(select=rest, group=[g for g in p["group"] if g != e])
            elif not (p.get("having") and f and e in p["having"]):
                yield copy(select=rest)


def values(rows):
    """Rows by position, not by name: column names are the SQL tests' job, and one known bug (aliases in a join) would hide the rest."""
    return [dict(enumerate(r.values())) for r in rows or []]


def nulls_only(a, b):
    """True when two answers have the same rows, and the same order apart from rows that hold a NULL."""
    full = lambda rows: [r for r in rows if None not in r.values()]
    return lake.same(a, b, False) and lake.same(full(a), full(b), True)


class Judge:
    def __init__(self, c, duck, con, sqlite_ask):
        self.c, self.duck, self.con, self.sqlite_ask = c, duck, con, sqlite_ask

    def nulls_first(self, sql, mine):
        """True when labukDB's answer is DuckDB's with NULLs sorted first, as PostgreSQL does for DESC. With a LIMIT this changes which rows
        are kept, not only their order."""
        head, _, tail = sql.partition(" ORDER BY ")
        keys, limit, rest = tail.partition(" LIMIT ")
        again = timed(lambda: self.duck.ask(f"{head} ORDER BY {', '.join(k + ' NULLS FIRST' for k in keys.split(', '))}{limit}{rest}"))
        return not again[2] and lake.same(values(mine), values(again[0]), True)

    def __call__(self, sql):
        """("ok" | "skip" | "unsupported" | "wrong" | "crash", what, labukDB rows, reference rows)."""
        d, s = timed(lambda: self.duck.ask(sql)), timed(lambda: self.sqlite_ask(self.con, sql))
        self.names = getattr(self.duck, "names", [])
        ordered = " ORDER BY " in sql
        if d[2] or s[2] or not lake.same(values(d[0]), values(s[0]), ordered):
            return "skip", "DuckDB and SQLite do not agree, so there is no reference", None, None
        mine, _, trouble = timed(lambda: lake.ask(self.c, sql))
        if trouble:
            k = kind(trouble)
            return ("unsupported" if k == "unsupported" else "crash"), trouble, None, d[0]
        if lake.same(values(mine), values(d[0]), ordered):
            return "ok", "", mine, d[0]
        if ordered and (nulls_only(values(mine), values(d[0])) or self.nulls_first(sql, mine)):
            return "skip", "Only where NULLs sort differs, which the SQL standard leaves to each engine", mine, d[0]
        rec = slt.Record("fuzz", sql, sort="nosort" if ordered else "rowsort", answers=[slt.answer(d[0])[1]])
        return "wrong", slt.compare(rec, mine) or f"Different answers: {len(mine)} rows from labukDB, {len(d[0])} from DuckDB and SQLite", mine, d[0]


def shrink(p, judge, verdict):
    """The smallest query, by taking parts away, that still fails the same way."""
    tries = 0
    while tries < 60:
        for q in smaller(p):
            tries += 1
            if judge(render(q))[0] == verdict:
                p = q
                break
        else:
            return p
    return p


def run(c, duck, con, sqlite_ask, count=200, seed=None, say=lambda text: None):
    """count random queries. Returns findings, one per distinct kind of failure, and how the others went."""
    seed = random.randrange(1_000_000) if seed is None else seed
    from .triage import Triage
    maker, judge, why = Maker(duck, seed), Judge(c, duck, con, sqlite_ask), Triage(c, duck, con, sqlite_ask)
    seen, findings, tally = set(), [], {"ok": 0, "skip": 0, "unsupported": 0, "wrong": 0, "crash": 0}
    for i in range(count):
        p = maker.make()
        verdict, what, _, _ = judge(render(p))
        tally[verdict] += 1
        if verdict in ("wrong", "crash"):
            small = shrink(p, judge, verdict)
            key = (verdict, features(small), re.sub(r"\d+", "#", judge(render(small))[1])[:80] if verdict == "crash" else "")
            if key not in seen:
                seen.add(key)
                v, what, mine, ref = judge(render(small))
                findings.append({"verdict": v, "sql": render(small), "what": what, "features": sorted(features(small)), "from": render(p),
                                 "expected": ref, "got": mine, "columns": judge.names, "triage": why(render(small), what)})
                say(f"query {i + 1}: {v}: {render(small)}")
    return {"seed": seed, "count": count, "tally": tally, "findings": findings}


def as_record(f, seed):
    """A finding as a test for tests/sql/found.slt."""
    names, rows = slt.answer(f["expected"] or [])
    names = names or f.get("columns") or []
    types = "".join(slt.kind([r[n] for r in f["expected"] or []]) for n in names)
    return slt.Record(f"Found by fuzzing: {', '.join(f['features'])}", f["sql"], types, "nosort" if " ORDER BY " in f["sql"] else "rowsort",
                      "fuzz", names or None, [rows], {"found": f"seed {seed}, labukDB said: {f['what'][:200]}"})
