"""The Lab's test system: run the SQL tests and the probes on labukDB, and judge the run against the baseline.

Three kinds of test, all defined in this repository (see docs/TESTING.md):
- SQL tests, tests/sql/*.slt: a query and the answer it must give. The file is the reference, not another engine.
- Probes: things a query's answer cannot show, measured on labukDB itself: memory given back, columns read, names, error messages.
- The fuzzer (fuzz.py): random queries compared with DuckDB and SQLite, to find what nobody wrote a test for.

A run passes when nothing got worse than the baseline (tests/baseline.json), the record of what the accepted build of labukDB did.
"""
import json
import re
import time

from . import engine as lake
from . import flow, slt
from .config import TESTS

STATUSES = ("pass", "unsupported", "crash", "wrong")  # best to worst
# labukDB refuses SQL it does not support with these. Any other exception is a crash: it should have answered, or said no clearly.
REFUSED = ("IllegalArgumentException", "UnsupportedOperationException")
# Plain functions, so an error that calls one of them an aggregate is wrong.
SCALAR = {"UPPER", "LOWER", "SUBSTR", "SUBSTRING", "ROUND", "COALESCE", "ABS", "LENGTH", "TRIM", "CONCAT", "CAST", "NULLIF", "REPLACE"}
BASELINE = TESTS / "baseline.json"
SLOWER = 1.5, 5.0  # a benchmark query fails the gate when it is 50% slower than the baseline and at least 5 ms slower, after a second run


def kind(what):
    """How bad a failure is: "wrong" (an answer that is silently wrong), "crash" or "unsupported"."""
    if re.match(r"Different|Arrow memory", what):
        return "wrong"
    if re.match(r"[\w.$]*(Exception|Error)\b", what) and not what.startswith(REFUSED) or what.startswith("No answer within"):
        return "crash"
    return "unsupported"


def status(what):
    return kind(what) if what else "pass"


def records():
    return slt.load(TESTS / "sql")


def timed(run):
    t, items, trouble = time.perf_counter(), None, ""
    try:
        items = run()
    except Exception as e:  # an engine refusing a query is a result here
        trouble = str(e)[:600] or type(e).__name__
    return items, round((time.perf_counter() - t) * 1000, 1), trouble


# ---------- SQL tests

def run_tests(c, recs=None, say=lambda text: None):
    """Every SQL test on labukDB. Returns one result per test, in file order."""
    out = []
    for i, r in enumerate(recs or records()):
        say(f"{i + 1}: {r.name}")
        rows, ms, trouble = timed(lambda: lake.ask(c, r.sql))
        what = trouble or slt.compare(r, rows)
        expected = [dict(zip(r.columns or range(len(x)), x)) for x in r.answers[0]]
        out.append({"name": r.name, "uses": r.uses, "file": r.file, "sql": r.sql, "ok": not what, "what": what, "kind": what and kind(what),
                    "rows": len(r.answers[0]), "ms": ms, "got": rows, "expected": expected})
    return out


# ---------- probes

def probe_memory(c, results):
    held = int(lake.act(c, "memory"))
    return held == 0, f"Arrow memory was not given back when the queries finished: {held:,} bytes still held" if held else f"All Arrow memory given back after {len(results)} queries"


def probe_names(c, results):
    sql = "SELECT c.slug, m.answers FROM sample_concepts c JOIN sample_mastery m ON c.slug = m.slug"
    names = lake.header(c, sql)
    plain = [n.rpartition(".")[2] for n in names]
    if names != plain:
        return False, f"labukDB names the columns of a join {', '.join(names)}; other engines say {', '.join(plain)}. This Lab takes the table off itself."
    return True, "Joined columns are named without their table"


def probe_errors(c, results):
    named = sorted({m[1].upper() for x in results for m in [re.search(r"Unsupported aggregate function '(\w+)'", x["what"])] if m and m[1].upper() in SCALAR})
    if named:
        return False, f"{', '.join(named)} are refused as \"Unsupported aggregate function\", but they are ordinary functions, so the message points the wrong way."
    return True, "No ordinary function is called an aggregate in an error"


def probe_pruning(c, results):
    """A join should read only the columns the query uses. The Java agent sees which columns each file read asked for."""
    sql = "SELECT c.grp, m.answers FROM sample_concepts c JOIN sample_mastery m ON c.slug = m.slug"
    need = {"sample_concepts": {"grp", "slug"}, "sample_mastery": {"slug", "answers"}}
    if not (lake.LABUKDB / "labuk-watch.jar").exists():
        return None, "Skipped: the Java agent is not built (mvn package in server)"
    raw = json.loads(lake.act(c, "trace", sql=sql))
    if raw.get("error"):
        return False, f"The query failed: {raw['error']}"
    extra = {}
    for s in raw["steps"]:
        if s["type"].endswith("ParquetToArrowReader") and s["given"]:
            table = flow.table_of(s["given"][0])
            asked = next((g for g in s["given"][1:] if g.startswith("[")), None)
            cols = {x.strip() for x in asked.strip("[]").split(",")} if asked else {"every column"}
            if table in need and cols - need[table]:
                extra.setdefault(table, set()).update(cols - need[table])
    if extra:
        return False, "A join reads columns the query never uses: " + "; ".join(f"{t}: {', '.join(sorted(v))}" for t, v in sorted(extra.items()))
    return True, "A join reads only the columns it uses"


def probe_big_join(c, results):
    """The out-of-memory case: a join of a million rows, run until labukDB's cache of decoded files is full."""
    if not (lake.places().keys() >= {"lab_1m", "lab_concepts"}):
        return None, "Skipped: needs the million-row benchmark table (run the benchmark at 1,000,000 rows once)"
    sql = "SELECT c.grp, COUNT(p.id) AS n FROM lab_1m p JOIN lab_concepts c ON p.slug = c.slug GROUP BY c.grp"
    # Fill the cache first: every column of every benchmark table decoded, which is what a day of use leaves behind.
    for t in sorted(n for n in lake.places() if re.fullmatch(r"lab_\d+[km]", n)):
        _, _, trouble = timed(lambda: lake.ask(c, f"SELECT COUNT(id) AS n, SUM(page) AS p, SUM(book_id) AS b, MAX(score) AS s, MIN(slug) AS m FROM {t}"))
        if trouble:
            return False, f"Reading all of {t} to fill the cache failed: {trouble[:300]}"
    held = int(lake.act(c, "memory")) / 1048576
    for turn in range(4):
        _, _, trouble = timed(lambda: lake.ask(c, sql))
        if trouble:
            return False, f"A join of a million rows failed on run {turn + 1} of 4, with {held:.0f} MB held by the cache before it: {trouble[:300]}"
    if held < 64:  # the memory reading sees only the server's own allocator, not always the cache's
        return None, (f"Inconclusive: the join ran 4 times, but the Lab could see only {held:.0f} MB held, so it cannot tell whether the cache "
                      "was full. Reproducing the out-of-memory case needs labukDB to report its cache size.")
    return True, f"A join of a million rows ran 4 times in a row, with {held:.0f} MB held by the cache before it (the process has 512 MB)"


# name, function, heavy (only with --heavy: it takes long or needs the big tables)
PROBES = [
    ("Memory given back", probe_memory, False),
    ("Joined columns keep their table name", probe_names, False),
    ("Plain functions are called aggregates in errors", probe_errors, False),
    ("A join reads only the columns it uses", probe_pruning, False),
    ("A join of a million rows does not run out of memory", probe_big_join, True),
]


def run_probes(c, results, heavy=False, say=lambda text: None):
    out = []
    for name, run, big in PROBES:
        if big and not heavy:
            out.append({"name": name, "ok": None, "what": "Skipped: a heavy probe, run with --heavy"})
            continue
        say(f"Probe: {name}")
        try:
            ok, what = run(c, results)
        except Exception as e:  # a probe that cannot run is reported, not fatal
            ok, what = False, f"The probe could not run: {str(e)[:300]}"
        out.append({"name": name, "ok": ok, "what": what})
    return out


# ---------- judging a run

def baseline():
    try:
        return json.loads(BASELINE.read_text("utf8"))
    except FileNotFoundError:
        return None


def save_baseline(results, probes, build, bench=None):
    old = baseline() or {}
    data = {"about": "What the accepted build of labukDB did. A run fails when anything is worse than this. Written by: python -m labukdb_lab.test --update-baseline",
            "at": time.strftime("%Y-%m-%d %H:%M"), "build": build,
            "tests": {x["name"]: status(x["what"]) for x in results},
            "probes": {p["name"]: p["ok"] for p in probes if p["ok"] is not None} or old.get("probes", {}),
            "bench": bench if bench is not None else old.get("bench", {})}
    for p in probes:  # a skipped probe keeps what the baseline knew
        if p["ok"] is None and p["name"] in old.get("probes", {}):
            data["probes"][p["name"]] = old["probes"][p["name"]]
    BASELINE.write_text(json.dumps(data, indent=2) + "\n", "utf8", newline="\n")
    return data


def gate(results, probes, bench=None, base=None):
    """The verdict on a run. Failures fail the gate; improvements and new failing tests are reported but do not."""
    base = base if base is not None else baseline()
    rank = {s: i for i, s in enumerate(STATUSES)}
    now = {x["name"]: status(x["what"]) for x in results}
    fail, better, new = [], [], []
    if base is None:
        fail.append("There is no baseline yet. Look at the results, then accept them with --update-baseline.")
        base = {"tests": {}, "probes": {}, "bench": {}}
    for name, s in now.items():
        was = base["tests"].get(name)
        if was is None:
            if s != "pass":
                new.append(f"{name}: {s}")
        elif rank[s] > rank[was]:
            fail.append(f"{name}: was {was}, now {s}")
        elif rank[s] < rank[was]:
            better.append(f"{name}: was {was}, now {s}")
    for name in base["tests"].keys() - now.keys():
        fail.append(f"{name}: in the baseline but no longer in tests/sql")
    for p in probes:
        was = base["probes"].get(p["name"])
        if p["name"] == "Memory given back" and p["ok"] is False:
            fail.append(f"Probe {p['name']}: {p['what']}")  # never allowed, whatever the baseline says
        elif p["ok"] is False and was is not False:
            fail.append(f"Probe {p['name']}: {p['what']}")
        elif p["ok"] is True and was is False:
            better.append(f"Probe {p['name']}: now passes")
    for size, run in (bench or {}).items():
        for q, ms in run.items():
            was = base.get("bench", {}).get(size, {}).get(q)
            if was and ms is not None and ms > was * SLOWER[0] and ms - was > SLOWER[1]:
                fail.append(f"Benchmark {size}, {q}: {ms} ms, was {was} ms")
            elif was and ms is None:
                fail.append(f"Benchmark {size}, {q}: failed, was {was} ms")
    counts = {s: list(now.values()).count(s) for s in STATUSES}
    return {"ok": not fail, "fail": fail, "better": better, "new": new, "counts": counts, "total": len(now),
            "goals": {"No wrong answers": counts["wrong"] == 0, "No crashes": counts["crash"] == 0,
                      "Every probe passes": all(p["ok"] is not False for p in probes)}}
