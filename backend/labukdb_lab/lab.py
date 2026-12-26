"""labukDB Lab: labukDB next to DuckDB and SQLite, to test it, time it and find what to improve.

labukDB and DuckDB read the very same Parquet files. SQLite has its own copy of the rows. All data comes from this library, except
the small `sample_` tables: they never change, so a check that starts to pass means labukDB changed and not the data."""
import json
import re
import shutil
import sqlite3
import statistics
import threading
import time
import uuid
from contextlib import closing
from decimal import Decimal

from . import flow, fuzz as fuzzer, suite, triage
from . import engine as lake
from .config import DATA, LABUKDB, LIBRARY, SERVER_JAR, TESTS
from .store import connect, rows
from .suite import kind

HOME = DATA / "lab"
COPY = HOME / "lab.db"  # SQLite's copy of the sample and benchmark tables
SIZES = {"10k": 10_000, "100k": 100_000, "1m": 1_000_000}
ENGINES = ("labukdb", "duckdb", "sqlite")
NAMES = {"labukdb": "labukDB", "duckdb": "DuckDB", "sqlite": "SQLite"}
MEMORY = "512MB"  # the same limit labukDB is started with
BIG = [("id", "long"), ("slug", "string"), ("book_id", "long"), ("page", "long"), ("score", "double")]

# The SQL tests are not here: they are files in tests/sql, with their answers (see suite.py and docs/TESTING.md).

# name, the part of an engine it measures, SQL
BENCH = [
    ("Add up a column", "full scan", "SELECT COUNT(id) AS n, SUM(page) AS s FROM {t}"),
    ("Find a few rows", "filter", "SELECT id, page FROM {t} WHERE page = 77 AND score > 0.9"),
    ("Average per concept", "group by", "SELECT slug, COUNT(id) AS n, AVG(score) AS a FROM {t} GROUP BY slug"),
    ("Different pages", "distinct", "SELECT DISTINCT book_id, page FROM {t}"),
    ("Top ten", "sort with a limit", "SELECT id, score FROM {t} ORDER BY score DESC, id LIMIT 10"),
    ("Rows per subject", "join", "SELECT c.grp, COUNT(p.id) AS n FROM {t} p JOIN lab_concepts c ON p.slug = c.slug GROUP BY c.grp"),
    ("Rank inside a concept", "window", "SELECT id, ROW_NUMBER() OVER (PARTITION BY slug ORDER BY score DESC, id) AS nth FROM {t} WHERE book_id = 3"),
]

# Not visible to a query, so written down by hand. Take a line out once it is fixed.
KNOWN = [
    ("Large queries run out of memory once the decoded batch cache is full", "DecodedBatchCache keeps up to 256 MB counted by getBufferSize, but Arrow reserves more than that, and the process has 512 MB. With a full cache a join of a million rows failed 6 times out of 6; with an empty one, never."),
    ("ORDER BY with a small LIMIT sorts every row", "SortLimitOperator sorts all rows and then keeps a few. Keeping only the best few while reading would avoid it."),
    ("The server module cannot be used as a Maven dependency", "labukdb-server-app's shade plugin installs a dependency-reduced POM with every dependency removed, so a "
     "project that depends on it gets no labukDB classes. createDependencyReducedPom=false in its pom.xml would fix it. Found 26 Dec, when the Lab "
     "moved to labukDB's own server; the Lab now runs the shaded jar instead."),
    ("The server hides crashes as bad requests", "MaintenanceFlightProducer sends an IllegalStateException, an engine fault such as \"Memory was leaked\", "
     "as INVALID_ARGUMENT with the message alone, the same as a refused query. A client cannot tell a crash from \"not supported\". The Lab asks "
     "its Java agent for the real exception class."),
    ("The server cannot be stopped cleanly", "LabukDbServerApp has no stop action and does not watch its input, so a program that starts it, like "
     "labuk-library, can only kill it, and labukDB's shutdown hook does not run on Windows. The Lab's agent stops it on a closed input."),
    ("The SQL parser is an optional dependency", "A project that adds labukDB gets NoClassDefFoundError until it adds jsqlparser itself. docs/USAGE.md now says so (25 Dec), but the dependency is still optional."),
    ("Spilling is decided by the number of files, not their size", "Read in the code, not reproduced."),
    ("The decoded batch cache cannot be measured from outside", "The Lab's memory reading shows 0 MB after every benchmark table is decoded, so the cache's size is invisible and the out-of-memory probe cannot tell whether the cache was full."),
    ("There is no EXPLAIN ANALYZE", "labukDB cannot say how it ran a query, so this Lab watches it with a Java agent (Watch.java) to draw the steps."),
    ("The startup scripts print \"Unknown module: org.apache.arrow.memory.core\"", "bin/labukdb, bin/labukdb.bat and docs/USAGE.md pass --add-opens=java.base/java.nio=org.apache.arrow.memory.core,ALL-UNNAMED. "
     "With -jar, Arrow is on the classpath and that module does not exist; ALL-UNNAMED alone is enough. Harmless, but noisy."),
]



# ---------- tables

def lay(name, columns, table, parts=1):
    """Write one Delta table: Parquet files and a log with a single version."""
    import pyarrow.parquet as pq
    final, root = HOME / "tables" / name, HOME / "tables" / f".{name}"
    shutil.rmtree(root, ignore_errors=True)
    (root / "_delta_log").mkdir(parents=True)
    now = int(time.time() * 1000)
    schema = {"type": "struct", "fields": [{"name": n, "type": t, "nullable": True, "metadata": {}} for n, t in columns]}
    log = [{"commitInfo": {"timestamp": now, "operation": "WRITE", "operationParameters": {}}}, {"protocol": {"minReaderVersion": 1, "minWriterVersion": 2}},
           {"metaData": {"id": str(uuid.uuid4()), "format": {"provider": "parquet", "options": {}}, "schemaString": json.dumps(schema),
                         "partitionColumns": [], "configuration": {}, "createdTime": now}}]
    total = table.num_rows
    for i in range(parts):
        at, to = total * i // parts, total * (i + 1) // parts
        f = root / f"part-{i}.parquet"
        piece = table.slice(at, to - at)
        pq.write_table(piece, f, compression="snappy")
        log.append({"add": {"path": f.name, "partitionValues": {}, "size": f.stat().st_size, "modificationTime": now, "dataChange": True, "stats": stats(piece)}})
    (root / "_delta_log" / f"{0:020}.json").write_text("\n".join(map(json.dumps, log)) + "\n", "utf8", newline="\n")
    names = [n for n, _ in columns]
    with closing(sqlite3.connect(COPY, timeout=30)) as con, con:
        con.execute(f"drop table if exists {name}")
        con.execute(f"create table {name}({', '.join(names)})")
        for batch in table.to_batches(50_000):
            con.executemany(f"insert into {name} values({','.join('?' * len(names))})", zip(*(batch.column(n).to_pylist() for n in names)))
    shutil.rmtree(final, ignore_errors=True)
    root.rename(final)  # last, so a table that exists is complete


def stats(table):
    """The smallest and largest value of every column, which lets labukDB skip files as it does for its own."""
    import pyarrow.compute as pc
    ends = {n: pc.min_max(table[n]).as_py() for n in table.column_names}
    return json.dumps({"numRecords": table.num_rows, "minValues": {n: e["min"] for n, e in ends.items() if e["min"] is not None},
                       "maxValues": {n: e["max"] for n, e in ends.items() if e["max"] is not None}, "nullCount": {n: table[n].null_count for n in ends}})


def as_arrow(columns, items):
    import pyarrow as pa
    kinds = {"long": pa.int64(), "double": pa.float64(), "string": pa.string()}
    return pa.table({n: pa.array([r[n] for r in items], kinds[t]) for n, t in columns})


def sample():
    """Invented rows, the same on every computer, with repeats, gaps and empty values where engines tend to slip."""
    slugs = [f"concept-{i}" for i in range(1, 13)]
    groups = ["Spark"] * 5 + ["Kafka"] * 4 + ["Python"] * 2 + ["R & D"]
    read = [(1 + i % 4, 1 + i * i % 9, f"2026-01-{1 + i // 5:02}") for i in range(30)]
    read = list(dict.fromkeys(read))
    pages = [(slugs[(b * p) % 12], b, p) for b in range(1, 6) for p in range(1, 13)] + [("concept-1", b, p) for b in range(1, 3) for p in range(1, 5)]
    pages = list(dict.fromkeys(pages))
    kinds = [("quiz_answer", f"card-{i % 7}", (i % 3) / 2) if i % 4 else ("book_read", str(i % 5), None) for i in range(40)]
    days = sorted({d for _, _, d in read})
    return {
        "learning_events": [{"event_id": i + 1, "ts": 1767225600000 + i * 3600000, "day": f"2026-01-{1 + i // 8:02}", "ref": r, "title": f"Event {i}", "value": v, "kind": k}
                            for i, (k, r, v) in enumerate(kinds)],
        "reading_log": [{"row_key": f"{b}:{p}:{d}", "day": d, "book_id": b, "page": p} for b, p, d in read],
        "card_topics": [{"card_id": f"card-{i}", "slug": slugs[i % 5], "source": "book" if i % 2 else "repo"} for i in range(7)],
        "page_concepts": [{"row_key": f"{s}:{b}:{p}", "slug": s, "book_id": b, "page": p} for s, b, p in pages],
        "concepts": [{"slug": s, "name": f"Concept {i + 1}", "grp": groups[i], "pages": 10 * i} for i, s in enumerate(slugs)],
        "daily": [{"day": d, "pages": 1 + i % 3, "answers": i, "correct": i / 2} for i, d in enumerate(days)],
        "mastery": [{"slug": s, "pages_read": i % 3, "answers": i % 4, "score": i / 12 if i % 4 else None, "touched": int(i % 3 > 0)} for i, s in enumerate(slugs)],
        "edges": [{"id": i + 1, "txt": t, "n": n} for i, (t, n) in enumerate([("a | b", 1.5), ("NULL", None), (None, 0.0), ("", -2.0), ("  spaced  ", 1e-7),
                                                                               ("12", 12.0), ("plain", 3.0)])],
        "nothing": []}


def made(name):
    return (HOME / "tables" / name / "_delta_log" / f"{0:020}.json").exists()


def ready(size=None, say=lambda text: None):
    """Make the sample tables, and the benchmark table of one size, unless they are there already."""
    HOME.mkdir(exist_ok=True)
    before = len(lake.extra())
    if not all(made(f"sample_{n}") for n in lake.TABLES):
        for name, items in sample().items():
            lay(f"sample_{name}", lake.TABLES[name][0], as_arrow(lake.TABLES[name][0], items), 1 if items else 0)
    if size and not (made(f"lab_{size}") and made("lab_concepts")):
        import numpy as np
        import pyarrow as pa
        mine = lake.library()
        if not {"page_concepts", "concepts"} <= mine.keys():
            raise lake.Trouble("The benchmark is made from labuk-library's pages. Set its data/lake folder in lab.json (see README.md)")
        say(f"Making the table with {SIZES[size]:,} rows")
        source = read_delta(mine["page_concepts"], ["slug", "book_id", "page"]).sort_by([("slug", "ascending"), ("book_id", "ascending"), ("page", "ascending")])
        if not source.num_rows:
            raise lake.Trouble("There are no books in the library yet, so there is nothing to build the benchmark from")
        if not made("lab_concepts"):
            lay("lab_concepts", [("slug", "string"), ("grp", "string")], read_delta(mine["concepts"], ["slug", "grp"]))
        n = SIZES[size]
        real = source.take(pa.array(np.arange(n) * 7919 % source.num_rows))  # the library's pages again and again, shuffled the same way every time
        table = pa.table({"id": pa.array(np.arange(n)), "slug": real["slug"], "book_id": real["book_id"], "page": real["page"],
                          "score": pa.array(np.arange(n) * 6151 % 1000 / 1000)}).combine_chunks()
        lay(f"lab_{size}", BIG, table, 4)
    if len(lake.extra()) != before:
        lake.catalog()


def tables():
    def table(name, root, about):
        columns = lake.schema(root)[0]
        return {"name": name, "columns": [c for c, _ in columns], "types": [str(t) for _, t in columns], "about": about}

    out = [table(n, r, "library") for n, r in sorted(lake.library().items())]
    for name, root in sorted(lake.extra().items()):
        out.append(table(name, root, "sample" if name.startswith("sample_") else "benchmark"))
    return out


def read_delta(root, columns):
    """Some columns of a table's live files, without partition columns."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    parts = [pq.read_table(root / path, columns=columns) for path in lake.live(root)]
    return pa.concat_tables(parts) if parts else pa.table({c: pa.array([], pa.string()) for c in columns})


def mirror(sql):
    """SQLite's copy of the library tables a query names, made again whenever a table has a newer version."""
    import pyarrow.parquet as pq
    words = set(re.findall(r"\w+", sql.lower()))
    with closing(sqlite3.connect(COPY, timeout=30)) as con, con:
        con.execute("create table if not exists copied(name text primary key, version int)")
        for name, root in lake.library().items():
            v = lake.version(root)
            if name not in words or con.execute("select 1 from copied where name=? and version=?", (name, v)).fetchone():
                continue
            columns, parts = lake.schema(root)
            names = [n for n, _ in columns]
            con.execute(f"drop table if exists {name}")
            con.execute(f"create table {name}({', '.join(names)})")
            for path, values in lake.live(root).items():
                given = json.loads(values)  # partition columns live in the log, not in the file
                data = pq.read_table(root / path, columns=[n for n in names if n not in parts]).to_pydict()
                count = len(next(iter(data.values()), []))
                cols = [data[n] if n not in parts else [given.get(n)] * count for n in names]
                con.executemany(f"insert into {name} values({','.join('?' * len(names))})", zip(*cols))
            con.execute("insert or replace into copied values(?,?)", (name, v))


# ---------- the engines

class Duck:
    """DuckDB in memory, seeing only the tables a query names and no other file."""

    def __init__(self, *queries):
        try:
            import duckdb
        except ImportError as e:
            raise lake.Trouble("DuckDB is not installed. Run the install step in README.md again.") from e
        self.con = duckdb.connect(config={"memory_limit": MEMORY, "autoinstall_known_extensions": "false", "autoload_known_extensions": "false"})
        words = set(re.findall(r"\w+", " ".join(queries).lower()))
        self.con.execute(f"set allowed_directories=[{', '.join(quote(p.as_posix() + '/') for p in [HOME, LIBRARY] if p)}]")
        self.con.execute("set enable_external_access=false")
        for name, root in lake.places().items():
            if name in words:
                self.con.execute(f"create view {name} as {self.view(name, root)}")
        self.con.execute("set lock_configuration=true")

    @staticmethod
    def view(name, root):
        """The live files of one Delta table, taken from its log."""
        columns, by = lake.schema(root)
        by = by[0] if by else None
        parts = {}
        for path, values in lake.live(root).items():
            parts.setdefault(values, []).append(quote((root / path).as_posix()))
        if not parts:
            kinds = {"long": "bigint", "double": "double", "string": "varchar"}
            return "select " + ", ".join(f"null::{kinds[t]} as {n}" for n, t in columns) + " where false"
        return " union all ".join(f"select {', '.join(f'{quote(json.loads(v)[by])} as {by}' if n == by else n for n, _ in columns) if columns else '*'} "
                                  f"from read_parquet([{', '.join(files)}], hive_partitioning=false)" for v, files in parts.items())

    def ask(self, sql, limit=20):
        stop = threading.Timer(limit, self.con.interrupt)
        stop.start()
        try:
            done = self.con.execute(sql)
            names = self.names = [d[0] for d in done.description]  # kept, as an answer with no rows does not show them
            return [dict(zip(names, (float(v) if isinstance(v, Decimal) else v for v in r))) for r in done.fetchall()]
        finally:
            stop.cancel()


def flat(sql):
    return " ".join(sql.split())


def quote(text):
    return "'" + str(text).replace("'", "''") + "'"


def sqlite_ask(con, sql, limit=20):
    con.execute("pragma query_only=1")
    end = time.monotonic() + limit
    con.set_progress_handler(lambda: time.monotonic() > end, 100_000)
    try:
        return rows(con, sql)
    finally:
        con.set_progress_handler(None, 0)
        con.execute("pragma query_only=0")


def timed(run):
    t, items, trouble = time.perf_counter(), None, ""
    try:
        items = run()
    except Exception as e:  # an engine refusing a query is a result here
        trouble = str(e)[:600] or type(e).__name__
    return items, round((time.perf_counter() - t) * 1000, 1), trouble


def judge(sql, got):
    """What is wrong with labukDB's answer. It is right when it equals the answer of either other engine."""
    items, _, trouble = got["labukdb"]
    others = {e: got[e][0] for e in ("duckdb", "sqlite") if e in got and got[e][0] is not None}
    if not others:
        return "", {}
    ordered = "order by" in sql.lower().rsplit(")", 1)[-1]
    equal = {e: items is not None and lake.same(items, other, ordered) for e, other in others.items()}
    if any(equal.values()):
        return "", equal
    if trouble:
        return trouble, equal
    # The same values under other column names, such as an alias that was ignored, is a different fault from wrong rows.
    values = lambda r: [dict(zip(range(len(x)), x.values())) for x in r]
    named = next((e for e, o in others.items() if items and o and list(items[0]) != list(o[0]) and lake.same(values(items), values(o), ordered)), None)
    if named:
        return f"Different column names, same values: labukDB says {', '.join(items[0])} where {NAMES[named]} says {', '.join(others[named][0])}", equal
    return f"Different answers: {len(items)} rows from labukDB, " + ", ".join(f"{len(o)} from {NAMES[e]}" for e, o in others.items()), equal


def trace(sql):
    """How labukDB and DuckDB ran one query, step by step. A first run warms both up."""
    sql = sql.strip().rstrip(";")
    if not re.match(r"(?i)(select|with)\b", sql):
        raise ValueError("Only SELECT queries can be run here.")
    ready()
    if not (LABUKDB / "labuk-watch.jar").exists():
        raise lake.Trouble("the part that watches labukDB is not built yet. Close the Lab, run 'mvn package' in server (it builds the Java agent) and start it again")
    with lake._lock:
        c = lake.client()
        timed(lambda: lake.ask(c, sql))
        out = {"labukdb": flow.labukdb(json.loads(lake.act(c, "lab.trace", sql=sql)))}
    try:
        duck = Duck(sql)
        duck.ask(sql)
        out["duckdb"] = flow.duckdb(duck.ask("explain (analyze, format json) " + sql)[0]["explain_value"], lake.places()) | {"error": None}
    except Exception as e:
        out["duckdb"] = {"nodes": [], "error": str(e)[:600]}
    return out


def expected(got):
    return next((got[e][0] for e in ("duckdb", "sqlite") if e in got and got[e][0] is not None), None)


def join_copy(con):
    if COPY.exists():
        con.execute("attach ? as lab", (str(COPY),))


# ---------- what the page asks for

def look():
    ready()
    try:
        import duckdb
        duck = duckdb.__version__
    except ImportError:
        duck = None
    with connect() as con:
        runs = {s: [r | {"results": json.loads(r["results"])} for r in rows(con, "select at, build, results from lab_runs where size=? order by at desc limit 2", s)] for s in SIZES}
        issues = [x | {"kind": kind(x["what"])} for x in rows(con, "select * from engine_issues order by last desc")]
        past = history(con)
    return {"library": str(LIBRARY) if lake.library() else None, "tables": tables(), "duckdb": duck, "build": build(), "issues": issues, "known": [{"name": n, "what": w} for n, w in KNOWN], "sizes": SIZES, "runs": runs, "checks": checks(), "baseline": base_info(), "auto": auto_info()} | past


def auto_info():
    """The last automatic run, and whether one is coming."""
    from . import watch
    from .config import WATCH
    return {"on": WATCH, "last": watch.last(), "due": WATCH and bool(watch.due())}


def base_info():
    b = suite.baseline()
    return b and {"at": b["at"], "build": b["build"], "tests": len(b["tests"])}


def when_built():
    b = build()
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(b)) if b else "never"


def build():
    """When the labukDB in use was built: the server jar the running server started from, or else the one on disk."""
    if lake.started_from:
        return lake.started_from
    return SERVER_JAR.stat().st_mtime if SERVER_JAR.exists() else None


def query(sql, compare):
    """A question typed by the person, for labukDB alone or for all three."""
    sql = sql.strip().rstrip(";")
    if not re.match(r"(?i)(select|with)\b", sql):
        raise ValueError("Only SELECT queries can be run here.")
    ready()
    with connect() as con:
        if compare:
            mirror(sql)
            join_copy(con)
        with lake._lock:
            c = lake.client()  # started first, so its time is only the query's
            got = {"labukdb": timed(lambda: lake.ask(c, sql))}
        if compare:
            try:
                duck = Duck(sql)
                got["duckdb"] = timed(lambda: duck.ask(sql))
            except Exception as e:
                got["duckdb"] = (None, 0, str(e)[:600])
            got["sqlite"] = timed(lambda: sqlite_ask(con, sql))
        what, equal = judge(sql, got)
        if what:
            lake.note(con, "Your query", sql, what, got["labukdb"][0], expected(got))
        return {"answers": {e: {"rows": (r or [])[:200], "total": len(r or []), "ms": ms, "error": bad} for e, (r, ms, bad) in got.items()},
                "same": equal, "wrong": what}


def checks():
    """The SQL tests, from tests/sql."""
    return [{"name": r.name, "uses": r.uses, "sql": r.sql, "file": r.file} for r in suite.records()]


def history(con):
    """Past check runs: the latest one in full, the one to compare it with, and a count for each."""
    runs = [dict(r, questions=json.loads(r.pop("results")), probes=json.loads(r.pop("probes") or "[]"), gate=json.loads(r.pop("gate") or "null"))
            for r in rows(con, "select at, build, leaked, results, probes, gate from check_runs order by at desc limit 20")]
    counts = []
    for r in reversed(runs):
        q = r["questions"]
        kinds = [kind(x["what"]) for x in q if not x["ok"]]
        passed, wrong, crash = sum(x["ok"] for x in q), kinds.count("wrong"), kinds.count("crash")
        counts.append({"at": r["at"], "build": r["build"], "total": len(q), "passed": passed, "wrong": wrong, "crash": crash, "unsupported": len(q) - passed - wrong - crash})
    last = runs[0] if runs else None
    # The last run of an earlier build says what this build changed; with only one build, the run before.
    before = next((r for r in runs[1:] if r["build"] != last["build"]), runs[1] if len(runs) > 1 else None) if last else None
    return {"last_check": last, "previous_check": before, "check_runs": counts}


def recheck(c, say=lambda text: None):
    """Queries typed in the Workbench and fuzzing findings stay issues until they are asked again. Each test run asks them again, judged
    like a fuzzed query, and removes the ones labukDB now answers right. Returns the names of those removed."""
    with connect() as con:
        old = rows(con, "select id, name, sql from engine_issues where (name = 'Your query' or name like 'Fuzzing%') and sql != ''")
    if not old:
        return []
    say(f"Asking {len(old)} earlier Workbench and fuzzing issues again")
    gone = []
    with connect() as tcon:
        join_copy(tcon)
        try:
            judge = fuzzer.Judge(c, Duck(*[x["sql"] for x in old]), tcon, sqlite_ask)
        except Exception:  # a table one of them used is gone: leave them as they are
            return []
        for x in old:
            verdict, what, _, _ = judge(x["sql"])
            # right now, or different only where NULLs sort, which the standard leaves to each engine
            if verdict == "ok" or (verdict == "skip" and what.startswith("Only where NULLs")):
                gone.append(x)
    if gone:
        with connect() as con:
            con.executemany("delete from engine_issues where id is ? and name = ? and sql = ?", [(x["id"], x["name"], x["sql"]) for x in gone])
    return [f"{x['name']}: {x['sql']}" for x in gone]


def check(heavy=False, say=lambda text: None):
    """The SQL tests and the probes on labukDB, judged against the baseline. The web page and `python -m labukdb_lab.test` both run this."""
    ready()
    with lake._lock:
        c = lake.client()
        results = suite.run_tests(c, say=say)
        leaked = lake.memory(c)
        probes = suite.run_probes(c, results, heavy, say)
        bad = [x for x in results if x["kind"] in ("wrong", "crash")]
        if bad:  # why each one fails: the Lab tries changed versions of the query
            say(f"Triage of {len(bad)} failing tests")
            with connect() as tcon:
                join_copy(tcon)
                why = triage.Triage(c, Duck(*[x["sql"] for x in bad]), tcon, sqlite_ask)
                for x in bad:
                    x["triage"] = why(x["sql"], x["what"])
        cleared = recheck(c, say)
    verdict = suite.gate(results, probes)
    verdict["causes"] = triage.group([(x["name"], x.get("triage")) for x in results])
    with connect() as con:
        for x in results:
            settle(con, x["name"], x["sql"], x["what"], {"labukdb": (x["got"], 0, ""), "sqlite": (x["expected"], 0, "")})
        for p in probes:
            if p["ok"] is not None:
                settle(con, p["name"], "", "" if p["ok"] else p["what"], {"labukdb": (p["what"], 0, ""), "sqlite": ("", 0, "")})
        con.execute("delete from engine_issues where name='Memory still held after the queries'")  # the probe's old name
        out = [{k: v for k, v in x.items() if k not in ("got", "expected")} for x in results]
        con.execute("insert into check_runs(at, build, leaked, results, probes, gate) values(?,?,?,?,?,?)",
                    (time.time(), build(), leaked, json.dumps(out), json.dumps(probes), json.dumps(verdict)))
    return {"questions": out, "leaked": leaked, "probes": probes, "gate": verdict, "results": results, "cleared": cleared}


def fuzz(count=200, seed=None, say=lambda text: None):
    """Random queries on the sample tables, compared with DuckDB and SQLite. A finding becomes an issue named after what it uses."""
    ready()
    with connect() as con:
        join_copy(con)
        duck = Duck(*fuzz_tables())
        with lake._lock:
            c = lake.client()
            found = fuzzer.run(c, duck, con, sqlite_ask, count, seed, say)
        for f in found["findings"]:
            lake.note(con, f"Fuzzing: {', '.join(f['features'])}", f["sql"], f["what"], f["got"] or [], f["expected"] or [])
    return found


def fuzz_tables():
    return [f"select * from sample_{n}" for n in lake.TABLES]


def settle(con, name, sql, what, got):
    if what:
        lake.note(con, name, sql, what, got["labukdb"][0], expected(got))
    else:
        con.execute("delete from engine_issues where name=?", (name,))


def bench(size, say):
    """Time every engine on the same rows: one run to warm up, then the middle one of several."""
    ready(size, say)
    sqls = [s.format(t=f"lab_{size}") for _, _, s in BENCH]
    times, results = 3 if size == "1m" else 7, []
    with connect() as con:
        join_copy(con)
        duck = Duck(*sqls)
        for i, ((name, uses, _), sql) in enumerate(zip(BENCH, sqls)):
            say(f"{i + 1} of {len(BENCH)}: {name}")
            ms, got = {e: [] for e in ENGINES}, {}
            for turn in range(times + 1):
                with lake._lock:  # let go in between, so other pages do not wait for the whole benchmark
                    c = lake.client()
                    run = {"labukdb": lambda: lake.ask(c, sql), "duckdb": lambda: duck.ask(sql), "sqlite": lambda: sqlite_ask(con, sql)}
                    for e in ENGINES:
                        if turn and got[e][2]:
                            continue  # it failed the first time
                        got[e] = timed(run[e])
                        if turn:
                            ms[e].append(got[e][1])
            what, _ = judge(sql, got)
            title = f"Benchmark, {SIZES[size]:,} rows: {name}"
            settle(con, title, sql, what, got)
            con.commit()
            results.append({"name": name, "uses": uses, "sql": sql, "what": what, "rows": len(expected(got) or []),
                            "ms": {e: round(statistics.median(ms[e]), 1) if ms[e] and not got[e][2] else None for e in ENGINES},
                            "error": {e: got[e][2] for e in ENGINES if got[e][2]}})
        con.execute("insert into lab_runs(at, size, build, results) values(?,?,?,?)", (time.time(), size, build(), json.dumps(results)))
    return {}


def clear_issue(key):
    with connect() as con:
        con.execute("delete from engine_issues where id=?", (key,))


# ---------- accepting a build, and keeping fuzzing findings: the web page and `python -m labukdb_lab.test` share these

FOUND = TESTS / "sql" / "found.slt"


def timings(size, say=lambda text: None, tell=lambda text: None):
    """labukDB's time for each benchmark query, from a new benchmark run."""
    tell(f"Benchmark at {SIZES[size]:,} rows...")
    bench(size, say)
    with connect() as con:
        last = json.loads(con.execute("select results from lab_runs where size=? order by at desc limit 1", (size,)).fetchone()[0])
    return {q["name"]: q["ms"]["labukdb"] for q in last}


def median_timings(size, say=lambda text: None, tell=lambda text: None):
    """The bar later runs are held to: the median of three runs, so one fast or slow run does not set it."""
    three = []
    for turn in range(3):
        say(f"Benchmark run {turn + 1} of 3")
        three.append(timings(size, say, tell))
    mid = lambda xs: sorted(xs)[len(xs) // 2] if xs else None
    return {q: mid([t[q] for t in three if t.get(q) is not None]) for q in three[0]}


def accept(size=None, say=lambda text: None):
    """Run the tests and probes (and the benchmark three times, when a size is given), then make what this build did the baseline:
    the bar every later run is judged against. A person decides to do this; nothing in the Lab does it by itself."""
    report = check(False, say)
    timed_ = {size: median_timings(size, say)} if size else None
    say("Writing the baseline")
    suite.save_baseline(report["results"], report["probes"], build(), timed_)
    verdict = suite.gate(report["results"], report["probes"], timed_) | {"causes": report["gate"].get("causes", {})}
    return {"baseline": base_info(), "gate": verdict}


def save_found(found):
    """Each new finding as a test in tests/sql/found.slt, with DuckDB and SQLite's answer, unless that query is a test already."""
    from . import slt
    have = {r.sql for r in suite.records()}
    new = [fuzzer.as_record(f, found["seed"]) for f in found["findings"] if f["sql"] not in have and f.get("expected") is not None]
    if new:
        head = "" if FOUND.exists() else ("# labukDB Lab tests found by the fuzzer. Each was a wrong answer or a crash when it was found.\n"
                                          "# Check the answer before trusting it: it came from DuckDB and SQLite.\n\n")
        with open(FOUND, "a", encoding="utf8", newline="\n") as f:
            f.write(head + "\n".join(slt.write(r) for r in new) + "\n")
    return len(new)
