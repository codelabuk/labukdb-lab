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

from . import flow
from . import engine as lake
from .config import DATA, LABUKDB, LIBRARY
from .store import connect, rows

HOME = DATA / "lab"
COPY = HOME / "lab.db"  # SQLite's copy of the sample and benchmark tables
SIZES = {"10k": 10_000, "100k": 100_000, "1m": 1_000_000}
ENGINES = ("labukdb", "duckdb", "sqlite")
NAMES = {"labukdb": "labukDB", "duckdb": "DuckDB", "sqlite": "SQLite"}
MEMORY = "512MB"  # the same limit labukDB is started with
BIG = [("id", "long"), ("slug", "string"), ("book_id", "long"), ("page", "long"), ("score", "double")]

# name, the parts of labukDB it uses, SQL. Table names get "sample_" in front.
CHECKS = [
    ("Days you read, without repeats", "SELECT DISTINCT", "SELECT DISTINCT day FROM reading_log"),
    ("Number of different books read", "COUNT(DISTINCT)", "SELECT COUNT(DISTINCT book_id) AS books FROM reading_log"),
    ("Concepts with a low average", "HAVING after a join", """SELECT t.slug, AVG(e.value) AS score FROM learning_events e JOIN card_topics t ON e.ref = t.card_id
        GROUP BY t.slug HAVING AVG(e.value) < 0.6"""),
    ("Subjects with many concepts", "HAVING", "SELECT grp, COUNT(slug) AS n FROM concepts GROUP BY grp HAVING COUNT(slug) > 3"),
    ("Only the latest answer", "window in a derived table", """SELECT ref, value FROM (SELECT ref, value, ROW_NUMBER() OVER (PARTITION BY ref ORDER BY event_id DESC) AS nth
        FROM learning_events WHERE kind = 'quiz_answer') AS x WHERE nth = 1"""),
    ("Different pages per concept", "DISTINCT in a derived table", """SELECT slug, COUNT(page) AS pages FROM (SELECT DISTINCT p.slug, p.book_id, p.page FROM reading_log r
        JOIN page_concepts p ON r.book_id = p.book_id AND r.page = p.page) AS x GROUP BY slug"""),
    ("Concepts you read about", "DISTINCT over a join", "SELECT DISTINCT p.slug FROM reading_log r JOIN page_concepts p ON r.book_id = p.book_id AND r.page = p.page"),
    ("Weak or fine", "CASE", "SELECT slug, CASE WHEN score < 0.6 THEN 'weak' ELSE 'fine' END AS state FROM mastery WHERE answers > 0"),
    ("Change from the day before", "LAG", "SELECT day, pages, LAG(pages) OVER (ORDER BY day) AS earlier FROM daily"),
    ("Counting no rows", "COUNT of nothing", "SELECT COUNT(event_id) AS n FROM learning_events WHERE event_id < 0"),
    ("Concepts without a question", "LEFT JOIN, IS NULL", "SELECT c.slug FROM concepts c LEFT JOIN card_topics t ON t.slug = c.slug WHERE t.card_id IS NULL"),
    ("Nothing to leave out", "NOT EXISTS, no matches inside", """SELECT c.slug FROM concepts c
        WHERE NOT EXISTS (SELECT m.slug FROM mastery m WHERE m.slug = c.slug AND m.touched = 5)"""),
    ("Short column names in a join", "names without a table", "SELECT grp, answers FROM concepts c JOIN mastery m ON c.slug = m.slug"),
    ("Every column", "SELECT *", "SELECT * FROM concepts"),
    ("Counting every row", "COUNT(*)", "SELECT COUNT(*) AS n FROM page_concepts"),
    ("Names that start with a word", "LIKE", "SELECT slug FROM concepts WHERE name LIKE 'Concept 1%'"),
    ("Not one of these subjects", "NOT IN", "SELECT slug FROM concepts WHERE grp NOT IN ('Spark', 'Kafka')"),
    ("Read or asked about", "UNION", "SELECT slug FROM mastery WHERE pages_read > 0 UNION SELECT slug FROM card_topics"),
    ("Concepts that share pages", "self join", """SELECT a.slug, COUNT(b.row_key) AS shared FROM page_concepts a JOIN page_concepts b ON a.book_id = b.book_id AND a.page = b.page
        WHERE a.slug = 'concept-1' GROUP BY a.slug"""),
    ("Most read books", "ORDER BY a count", "SELECT book_id, COUNT(page) AS pages FROM reading_log GROUP BY book_id ORDER BY pages DESC, book_id LIMIT 5"),
    ("Named steps", "WITH", "WITH busy AS (SELECT day, pages FROM daily WHERE pages > 1) SELECT day FROM busy"),
    # one SQL feature each
    ("Scalar arithmetic", "", "SELECT slug, pages * 2 + 1 AS x FROM concepts"),
    ("Column alias in order", "", "SELECT grp, SUM(pages) AS p FROM concepts GROUP BY grp ORDER BY p DESC, grp"),
    ("IS NULL", "", "SELECT slug FROM mastery WHERE score IS NULL"),
    ("IS NOT NULL", "", "SELECT slug FROM mastery WHERE score IS NOT NULL"),
    ("IN list", "", "SELECT slug FROM concepts WHERE grp IN ('Spark','Kafka')"),
    ("BETWEEN", "", "SELECT slug FROM concepts WHERE pages BETWEEN 20 AND 60"),
    ("OR", "", "SELECT slug FROM concepts WHERE grp = 'Spark' OR pages > 90"),
    ("Nested AND OR", "", "SELECT slug FROM concepts WHERE (grp = 'Spark' OR grp = 'Kafka') AND pages > 20"),
    ("Not equal", "", "SELECT slug FROM concepts WHERE grp <> 'Spark'"),
    ("NOT", "", "SELECT slug FROM concepts WHERE NOT grp = 'Spark'"),
    ("NOT LIKE", "", "SELECT slug FROM concepts WHERE name NOT LIKE 'Concept 1%'"),
    ("Column to column", "", "SELECT slug FROM mastery WHERE pages_read < answers"),
    ("No WHERE match", "", "SELECT slug FROM concepts WHERE pages > 99999"),
    ("SUM of nothing", "", "SELECT SUM(pages) AS s FROM concepts WHERE pages > 99999"),
    ("MIN MAX text", "", "SELECT MIN(slug) AS a, MAX(slug) AS b FROM concepts"),
    ("AVG skips null", "", "SELECT AVG(score) AS a, COUNT(score) AS n FROM mastery"),
    ("SUM DISTINCT", "", "SELECT SUM(DISTINCT book_id) AS s FROM reading_log"),
    ("Sum of expression", "", "SELECT SUM(pages * 2) AS s FROM concepts"),
    ("Group by two", "", "SELECT book_id, page, COUNT(row_key) AS n FROM reading_log GROUP BY book_id, page"),
    ("Group by null key", "", "SELECT score, COUNT(slug) AS n FROM mastery GROUP BY score"),
    ("Order by null", "", "SELECT slug, score FROM mastery ORDER BY score, slug"),
    ("OFFSET", "", "SELECT slug FROM concepts ORDER BY slug LIMIT 3 OFFSET 2"),
    ("Order by position", "", "SELECT slug, pages FROM concepts ORDER BY 2 DESC"),
    ("Order by hidden column", "", "SELECT slug FROM concepts ORDER BY pages DESC"),
    ("LEFT JOIN", "", "SELECT c.slug, t.card_id FROM concepts c LEFT JOIN card_topics t ON t.slug = c.slug"),
    ("RIGHT JOIN", "", "SELECT c.slug, t.card_id FROM card_topics t RIGHT JOIN concepts c ON t.slug = c.slug"),
    ("FULL JOIN", "", "SELECT c.slug, t.card_id FROM concepts c FULL JOIN card_topics t ON t.slug = c.slug"),
    ("CROSS JOIN", "", "SELECT c.slug, d.day FROM concepts c CROSS JOIN daily d"),
    ("Three table join", "", "SELECT c.grp, t.card_id, m.answers FROM concepts c JOIN card_topics t ON t.slug = c.slug JOIN mastery m ON m.slug = c.slug"),
    ("Join on null keys", "", "SELECT a.slug, b.slug AS other FROM mastery a JOIN mastery b ON a.score = b.score"),
    ("Join with WHERE", "", "SELECT c.slug, m.answers FROM concepts c JOIN mastery m ON c.slug = m.slug WHERE m.answers > 1 AND c.pages > 20"),
    ("Non-equal join", "", "SELECT a.slug, b.slug AS other FROM concepts a JOIN concepts b ON a.grp = b.grp AND a.pages < b.pages"),
    ("Column alias in a join", "", "SELECT c.slug AS s, m.answers AS a FROM concepts c JOIN mastery m ON c.slug = m.slug"),
    ("USING", "", "SELECT c.name, m.answers FROM concepts c JOIN mastery m USING (slug)"),
    ("IN subquery", "", "SELECT slug FROM concepts WHERE slug IN (SELECT slug FROM card_topics)"),
    ("NOT IN subquery", "", "SELECT slug FROM concepts WHERE slug NOT IN (SELECT slug FROM card_topics)"),
    ("EXISTS", "", "SELECT c.slug FROM concepts c WHERE EXISTS (SELECT t.slug FROM card_topics t WHERE t.slug = c.slug)"),
    ("Scalar subquery", "", "SELECT slug FROM concepts WHERE pages > (SELECT AVG(pages) FROM concepts)"),
    ("Subquery in FROM", "", "SELECT grp, n FROM (SELECT grp, COUNT(slug) AS n FROM concepts GROUP BY grp) AS x WHERE n > 1"),
    ("UNION ALL", "", "SELECT slug FROM card_topics UNION ALL SELECT slug FROM card_topics"),
    ("DISTINCT in a UNION branch", "", "SELECT DISTINCT grp FROM concepts UNION ALL SELECT grp FROM concepts"),
    ("INTERSECT", "", "SELECT slug FROM concepts INTERSECT SELECT slug FROM card_topics"),
    ("EXCEPT", "", "SELECT slug FROM concepts EXCEPT SELECT slug FROM card_topics"),
    ("RANK ties", "", "SELECT ref, RANK() OVER (ORDER BY value) AS r FROM learning_events WHERE kind = 'quiz_answer'"),
    ("Running sum", "", "SELECT day, SUM(pages) OVER (ORDER BY day) AS t FROM daily"),
    ("Moving window", "", "SELECT day, SUM(pages) OVER (ORDER BY day ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) AS t FROM daily"),
    ("LEAD", "", "SELECT day, LEAD(pages) OVER (ORDER BY day) AS t FROM daily"),
    ("NTILE", "", "SELECT slug, NTILE(3) OVER (ORDER BY slug) AS t FROM concepts"),
    ("Window over group", "", "SELECT grp, SUM(pages) AS p, RANK() OVER (ORDER BY SUM(pages) DESC) AS r FROM concepts GROUP BY grp"),
    ("ROLLUP", "", "SELECT grp, COUNT(slug) AS n FROM concepts GROUP BY ROLLUP(grp)"),
    ("UPPER", "", "SELECT UPPER(slug) AS u FROM concepts"),
    ("Concat", "", "SELECT slug || '-x' AS u FROM concepts"),
    ("COALESCE", "", "SELECT slug, COALESCE(score, 0) AS s FROM mastery"),
    ("CAST", "", "SELECT CAST(pages AS DOUBLE) AS s FROM concepts"),
    ("ROUND", "", "SELECT slug, ROUND(score, 1) AS s FROM mastery"),
    ("SUBSTR", "", "SELECT SUBSTR(day, 1, 7) AS m FROM daily"),
    ("Integer divide", "", "SELECT slug, pages / 4 AS q FROM concepts"),
    ("Modulo", "", "SELECT slug, pages % 3 AS q FROM concepts"),
    ("Constant", "", "SELECT 1 AS one FROM daily"),
    ("Text with a quote", "", "SELECT slug FROM concepts WHERE grp = 'it''s'"),
    ("Ampersand text", "", "SELECT slug FROM concepts WHERE grp = 'R & D'"),
    ("LIMIT 0 after ORDER BY", "", "SELECT slug, pages FROM concepts ORDER BY pages LIMIT 0"),
    ("Negative number", "", "SELECT slug FROM concepts WHERE pages > -1"),
    ("LIMIT 0", "", "SELECT slug FROM concepts LIMIT 0"),
]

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
    ("A join reads every column of both tables", "PushProjectIntoScan stops at a join, so columns the query never uses are decoded and copied."),
    ("ORDER BY with a small LIMIT sorts every row", "SortLimitOperator sorts all rows and then keeps a few. Keeping only the best few while reading would avoid it."),
    ("SQL is not offered over Flight", "Only the command line tool runs SQL, so other programs have to read its printed text."),
    ("The SQL parser is an optional dependency", "A project that adds labukDB gets NoClassDefFoundError until it adds jsqlparser itself."),
    ("Appends and merges leave commitInfo empty", "The table history does not show what ran or when."),
    ("The standard server listens on every network interface", "This app starts its own server on 127.0.0.1 instead."),
    ("A sort without LIMIT loads everything into memory", "Read in SpillableSortExecutor.java, not reproduced."),
    ("Spilling is decided by the number of files, not their size", "Read in the code, not reproduced."),
    ("There is no EXPLAIN ANALYZE", "labukDB cannot say how it ran a query, so this Lab watches it with a Java agent (Watch.java) to draw the steps."),
    ("The startup scripts print \"Unknown module: org.apache.arrow.memory.core\"", "bin/labukdb, bin/labukdb.bat and docs/USAGE.md pass --add-opens=java.base/java.nio=org.apache.arrow.memory.core,ALL-UNNAMED. "
     "With -jar, Arrow is on the classpath and that module does not exist; ALL-UNNAMED alone is enough. Harmless, but noisy."),
]

# Plain functions, so an error that calls one of them an aggregate is wrong.
SCALAR = {"UPPER", "LOWER", "SUBSTR", "SUBSTRING", "ROUND", "COALESCE", "ABS", "LENGTH", "TRIM", "CONCAT", "CAST", "NULLIF", "REPLACE"}
# labukDB refuses SQL it does not support with these. Any other exception is a crash: it should have answered, or said no clearly.
REFUSED = ("IllegalArgumentException", "UnsupportedOperationException")


def kind(what):
    """How bad a failure is: "wrong" (an answer that is silently wrong), "crash" or "unsupported"."""
    if re.match(r"Different|Arrow memory", what):
        return "wrong"
    if re.match(r"[\w.$]*(Exception|Error)\b", what) and not what.startswith(REFUSED) or what.startswith("No answer within"):
        return "crash"
    return "unsupported"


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
        "mastery": [{"slug": s, "pages_read": i % 3, "answers": i % 4, "score": i / 12 if i % 4 else None, "touched": int(i % 3 > 0)} for i, s in enumerate(slugs)]}


def made(name):
    return (HOME / "tables" / name / "_delta_log" / f"{0:020}.json").exists()


def ready(size=None, say=lambda text: None):
    """Make the sample tables, and the benchmark table of one size, unless they are there already."""
    HOME.mkdir(exist_ok=True)
    before = len(lake.extra())
    if not all(made(f"sample_{n}") for n in lake.TABLES):
        for name, items in sample().items():
            lay(f"sample_{name}", lake.TABLES[name][0], as_arrow(lake.TABLES[name][0], items))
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
            names = [d[0] for d in done.description]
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
        raise lake.Trouble("the part that watches labukDB is not built yet. Close the Lab, run 'mvn package' in server and start it again")
    with lake._lock:
        c = lake.client()
        timed(lambda: lake.ask(c, sql))
        out = {"labukdb": flow.labukdb(json.loads(lake.act(c, "trace", sql=sql)))}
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
    return {"library": str(LIBRARY) if lake.library() else None, "tables": tables(), "duckdb": duck, "build": build(), "issues": issues, "known": [{"name": n, "what": w} for n, w in KNOWN], "sizes": SIZES, "runs": runs, "checks": checks()} | past


def build():
    """When the labukDB in use was built."""
    jar = next((LABUKDB / "lib").glob("labukdb-core*.jar"), None)
    return jar.stat().st_mtime if jar else None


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
    """The harder queries as they are run: on the sample tables."""
    tables = r"\b(FROM|JOIN) (?=(" + "|".join(lake.TABLES) + r")\b)"
    return [{"name": n, "uses": u, "sql": flat(re.sub(tables, r"\1 sample_", s))} for n, u, s in CHECKS]


def history(con):
    """Past check runs: the latest one in full, the one to compare it with, and a count for each."""
    runs = [dict(r, questions=json.loads(r.pop("results"))) for r in rows(con, "select at, build, leaked, results from check_runs order by at desc limit 20")]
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


def check():
    """The harder queries on the sample tables. An issue goes away only when labukDB answers the query correctly."""
    ready()
    with connect() as con:
        join_copy(con)
        out, sqls = [], [x["sql"] for x in checks()]
        duck = Duck(*sqls)
        with lake._lock:
            c = lake.client()
            for (name, uses, _), sql in zip(CHECKS, sqls):
                got = {"labukdb": timed(lambda: lake.ask(c, sql)), "duckdb": timed(lambda: duck.ask(sql)), "sqlite": timed(lambda: sqlite_ask(con, sql))}
                what, _ = judge(sql, got)
                settle(con, name, sql, what, got)
                out.append({"name": name, "uses": uses, "sql": sql, "ok": not what, "what": what, "kind": what and kind(what), "rows": len(expected(got) or []), "ms": got["labukdb"][1]})
            leaked = int(lake.act(c, "memory"))
            joined = "SELECT c.slug, m.answers FROM sample_concepts c JOIN sample_mastery m ON c.slug = m.slug"
            names = timed(lambda: lake.header(c, joined))[0] or []
        settle(con, "Joined columns keep their table name", joined,
               f"labukDB names the columns {', '.join(names)}; other engines say {', '.join(n.rpartition('.')[2] for n in names)}. This Lab takes the table off itself."
               if any("." in n for n in names) else "", {"labukdb": (names, 0, ""), "sqlite": (["slug", "answers"], 0, "")})
        misnamed = sorted({m[1].upper() for q in out for m in [re.search(r"Unsupported aggregate function '(\w+)'", q["what"])] if m and m[1].upper() in SCALAR})
        settle(con, "Plain functions are called aggregates in errors", "",
               f"{', '.join(misnamed)} are refused as \"Unsupported aggregate function\", but they are ordinary functions, so the message points the wrong way." if misnamed else "",
               {"labukdb": (misnamed, 0, ""), "sqlite": ([], 0, "")})
        settle(con, "Memory still held after the queries", "", "Arrow memory was not given back when the queries finished" if leaked else "",
               {"labukdb": ({"bytes": leaked}, 0, ""), "sqlite": ({"bytes": 0}, 0, "")})
        con.execute("insert into check_runs(at, build, leaked, results) values(?,?,?,?)", (time.time(), build(), leaked, json.dumps(out)))
    return {"questions": out, "leaked": leaked}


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
