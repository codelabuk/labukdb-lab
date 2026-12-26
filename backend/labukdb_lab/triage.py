"""Why a query fails: the Lab tries changed versions of it and says which change makes labukDB's answer right.

This is the step a person used to do by hand after a test failed: drop the OFFSET and see, write 1 as 1.0 and see, run each condition of
the WHERE on its own and see. Each changed query is judged like a fuzzed one: by DuckDB and SQLite where the two agree, with rows
compared by position. The result names a likely cause, and failures with the same cause are grouped in the report.

It works on the text of the query, with simple patterns, so it is meant for the short queries of the tests and the fuzzer. A change it
cannot make, or whose answer DuckDB and SQLite do not agree on, is left out, not guessed.
"""
import re

from . import engine as lake
from .suite import timed

# name, what a passing version says about the cause (most specific first: the first that passes is the likely cause)
CAUSES = {
    "decimal": "a whole number compared with a decimal column",
    "offset": "OFFSET",
    "limit": "LIMIT",
    "having": "HAVING",
    "agg_distinct": "DISTINCT inside an aggregate",
    "distinct": "SELECT DISTINCT",
    "left": "LEFT JOIN",
    "order": "ORDER BY",
    "where": "the WHERE filter",
}
AGGREGATE = re.compile(r"\b(COUNT|SUM|AVG|MIN|MAX)\s*\(", re.I)


def values(rows):
    return [dict(enumerate(r.values())) for r in rows or []]


def outside_quotes(sql, change):
    """Apply change() to the parts of sql that are not inside '...'."""
    parts = re.split(r"('(?:[^']|'')*')", sql)
    return "".join(p if i % 2 else change(p) for i, p in enumerate(parts))


def to_decimal(sql):
    """Every whole-number literal written with a decimal point, except the counts after LIMIT and OFFSET."""
    def change(text):
        return re.sub(r"(?<![\w.])(-?\d+)(?![\w.])", lambda m: m[0] if re.search(r"\b(LIMIT|OFFSET)\s*$", text[:m.start()], re.I) else m[1] + ".0", text)
    return outside_quotes(sql, change)


def drop(sql, pattern):
    out = re.sub(pattern, "", sql, count=1, flags=re.I)
    return out if out != sql else None


CHANGES = {
    "decimal": lambda s: (lambda d: d if d != s else None)(to_decimal(s)),
    "offset": lambda s: drop(s, r"\s+OFFSET\s+\d+"),
    "limit": lambda s: drop(s, r"\s+LIMIT\s+\d+(\s+OFFSET\s+\d+)?"),
    "having": lambda s: drop(s, r"\s+HAVING\s+.+?(?=\s+ORDER BY|\s+LIMIT|$)"),
    "agg_distinct": lambda s: drop(s, r"(?<=\()\s*DISTINCT\s+"),
    "distinct": lambda s: drop(s, r"(?<=SELECT)\s+DISTINCT(?=\s)"),
    "left": lambda s: (lambda d: d if d != s else None)(re.sub(r"\bLEFT\s+JOIN\b", "JOIN", s, flags=re.I)),
    "order": lambda s: None if re.search(r"\bLIMIT\b", s, re.I) else drop(s, r"\s+ORDER BY\s+.+?(?=\s+LIMIT|$)"),
    "where": lambda s: drop(s, r"\s+WHERE\s+.+?(?=\s+GROUP BY|\s+HAVING|\s+ORDER BY|\s+LIMIT|$)"),
}

COMPARISON = re.compile(r"(?:(MIN|MAX)\s*\(\s*)?(?:(\w+)\.)?(\w+)\s*\)?\s*(=|<>|!=|<=|>=|<|>)\s*(-?\d+(?:\.\d+)?|'(?:[^']|'')*')")
IN_LIST = re.compile(r"(?:(\w+)\.)?(\w+)\s+IN\s*\(([^()]*)\)", re.I)


def tables(sql):
    """{alias or name: table} from the FROM and JOIN parts."""
    out = {}
    for m in re.finditer(r"\b(?:FROM|JOIN)\s+(\w+)(?:\s+(?:AS\s+)?(?!(?:WHERE|JOIN|LEFT|RIGHT|FULL|INNER|ON|GROUP|ORDER|LIMIT|HAVING|UNION)\b)(\w+))?", sql, re.I):
        out[m[2] or m[1]] = m[1]
        out[m[1]] = m[1]
    return out


def conditions(sql):
    """Each simple condition of the WHERE and HAVING, as a query of its own on one table: SELECT col FROM t WHERE condition."""
    names, out = tables(sql), []
    plain = sorted({t for t in names.values()})
    tail = re.split(r"\bWHERE\b|\bHAVING\b", sql, flags=re.I)[1:]
    for part in tail:
        part = re.split(r"\bGROUP BY\b|\bORDER BY\b|\bLIMIT\b", part, flags=re.I)[0]
        for m in COMPARISON.finditer(part):
            table = names.get(m[2]) if m[2] else (plain[0] if len(plain) == 1 else None)
            inside = not m[1] and re.search(r"\(\s*(DISTINCT\s+)?$", part[:m.start()], re.I)  # COUNT(slug) > 3 is not a condition on slug
            if table and not inside:
                out.append((f"{m[3]} {m[4]} {m[5]}", f"SELECT {m[3]} FROM {table} WHERE {m[3]} {m[4]} {m[5]}"))
        for m in IN_LIST.finditer(part):
            table = names.get(m[1]) if m[1] else (plain[0] if len(plain) == 1 else None)
            if table:
                out.append((f"{m[2]} IN ({m[3]})", f"SELECT {m[2]} FROM {table} WHERE {m[2]} IN ({m[3]})"))
    return list(dict.fromkeys(out))


class Triage:
    def __init__(self, c, duck, con, sqlite_ask):
        self.c, self.duck, self.con, self.sqlite_ask = c, duck, con, sqlite_ask

    def check(self, sql):
        """"pass", "fail", "error" (labukDB refused or crashed) or "unknown" (no reference) for one query."""
        d, s = timed(lambda: self.duck.ask(sql)), timed(lambda: self.sqlite_ask(self.con, sql))
        ordered = bool(re.search(r"\bORDER BY\b", sql, re.I))
        if d[2] or s[2] or not lake.same(values(d[0]), values(s[0]), ordered):
            return "unknown", None, d[0]
        mine, _, trouble = timed(lambda: lake.ask(self.c, sql))
        if trouble:
            return "error", trouble, d[0]
        return ("pass" if lake.same(values(mine), values(d[0]), ordered) else "fail"), mine, d[0]

    def __call__(self, sql, what=""):
        if what.startswith("Different column names, same values"):
            return {"cause": "column names", "summary": "The values are right; only the column names differ.", "tried": [], "alone": []}
        if what.startswith("Different columns:"):
            extra = "ORDER BY" if re.search(r"\bORDER BY\b", sql, re.I) else None
            if extra and self.check(drop(sql, r"\s+ORDER BY\s+.+?(?=\s+LIMIT|$)") or sql)[0] == "pass":
                return {"cause": "a column that is only in ORDER BY", "summary": "Right without ORDER BY: the column it sorts on is added to the answer.",
                        "tried": [{"change": "without ORDER BY", "result": "pass"}], "alone": []}
        first, mine, ref = self.check(sql)
        if first == "fail" and mine == [] and ref and len(ref) == 1 and AGGREGATE.search(sql) and not re.search(r"\bGROUP BY\b", sql, re.I):
            return {"cause": "an aggregate over no rows", "summary": "labukDB gives no row; an aggregate without GROUP BY must give one row even when nothing matches.",
                    "tried": [], "alone": []}
        if first == "fail" and (cells := null_as_zero(mine, ref, bool(re.search(r"\bORDER BY\b", sql, re.I)))):
            return {"cause": "0 given where NULL is right", "summary": f"Every difference is a 0 from labukDB where the answer is NULL ({cells} "
                    f"cell{'s' * (cells != 1)}): an aggregate over only NULL values, such as SUM, should be NULL.", "tried": [], "alone": []}
        tried = []
        for name, make in CHANGES.items():
            variant = make(sql)
            if variant:
                result = self.check(variant)[0]
                tried.append({"change": f"without {CAUSES[name]}" if name != "decimal" else "whole numbers written as decimals (1 as 1.0)",
                              "name": name, "sql": variant, "result": result})
        alone = []
        for text, query in conditions(sql):
            result, _, _ = self.check(query)
            entry = {"condition": text, "sql": query, "result": result}
            if result == "fail" and (fixed := CHANGES["decimal"](query)):
                entry["as decimal"] = self.check(fixed)[0]
            alone.append(entry)
        return {**explain(sql, tried, alone), "tried": tried, "alone": alone}


def null_as_zero(mine, ref, ordered):
    """How many cells differ only as 0 (labukDB) against NULL (the answer), when nothing else differs; 0 otherwise."""
    if not mine or not ref or len(mine) != len(ref):
        return 0
    rows = lambda rs: [list(r.values()) for r in rs]
    a, b = rows(mine), rows(ref)
    if not ordered:  # pair each row of the answer with a row of labukDB's that matches it in every cell that is not NULL
        pairs, left = [], list(a)
        for row in b:
            match = next((x for x in left if all(w is None or str(v) == str(w) or (isinstance(v, (int, float)) and isinstance(w, (int, float)) and abs(v - w) < 1e-9)
                                                 for v, w in zip(x, row))), None)
            if match is None:
                return 0
            left.remove(match)
            pairs.append((match, row))
    else:
        pairs = list(zip(a, b))
    count = 0
    for x, y in pairs:
        for v, w in zip(x, y):
            if w is None and v in (0, 0.0):
                count += 1
            elif not (v == w or (isinstance(v, (int, float)) and isinstance(w, (int, float)) and abs(v - w) < 1e-9)):
                return 0
    return count


def explain(sql, tried, alone):
    """The likely cause and one sentence about it, from what passed."""
    wrong_alone = [a for a in alone if a["result"] == "fail"]
    if wrong_alone:
        a = wrong_alone[0]
        if a.get("as decimal") == "pass":
            return {"cause": CAUSES["decimal"], "summary": f"\"{a['condition']}\" on its own gives a wrong answer, and a right one when the number is written "
                                                        f"with a decimal point: a decimal column is compared with a whole number."}
        return {"cause": f"the condition {a['condition']}", "summary": f"\"{a['condition']}\" on its own gives a wrong answer: {a['sql']}"}
    passing = [t for t in tried if t["result"] == "pass"]
    if passing:
        t = passing[0]
        others = ", ".join(x["change"] for x in passing[1:])
        return {"cause": CAUSES[t["name"]], "summary": f"Right {t['change']}." + (f" Also right {others}." if others else "")}
    if not any(t["result"] in ("pass", "fail") for t in tried):
        return {"cause": "unclear", "summary": "No change could be judged: labukDB refused the changed queries or DuckDB and SQLite disagreed on them."}
    return {"cause": "unclear", "summary": "No single change made it right; it needs a closer look."}


def group(items):
    """{cause: [names]} for a report, the biggest group first."""
    out = {}
    for name, t in items:
        if t:
            out.setdefault(t["cause"], []).append(name)
    return dict(sorted(out.items(), key=lambda kv: -len(kv[1])))
