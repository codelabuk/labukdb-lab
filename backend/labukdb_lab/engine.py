"""Starting labukDB and asking it SQL, read-only. Taken from labuk-library's lake.py: only the parts the Lab uses."""
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from urllib.parse import unquote

from .config import DATA, LABUKDB, LIBRARY, SERVER_JAR

PORT = int(os.environ.get("LABUKDB_LAB_PORT", 9448))  # labuk-library's own server uses 9447; the test command uses 9450, so all can run at once


def log():
    """Where labukDB's server writes, one file per port so two servers do not write over each other."""
    return DATA / ("labukdb.log" if PORT == 9448 else f"labukdb-{PORT}.log")
# The sample tables' columns, the key labuk-library merges on, and the partition column. The same as labuk-library's tables.
TABLES = {
    "learning_events": ([("event_id", "long"), ("ts", "long"), ("day", "string"), ("ref", "string"), ("title", "string"), ("value", "double"), ("kind", "string")], None, "kind"),
    "reading_log": ([("row_key", "string"), ("day", "string"), ("book_id", "long"), ("page", "long")], "row_key", None),
    "card_topics": ([("card_id", "string"), ("slug", "string"), ("source", "string")], "card_id", None),
    "page_concepts": ([("row_key", "string"), ("slug", "string"), ("book_id", "long"), ("page", "long")], "row_key", None),
    "concepts": ([("slug", "string"), ("name", "string"), ("grp", "string"), ("pages", "long")], "slug", None),
    "daily": ([("day", "string"), ("pages", "long"), ("answers", "long"), ("correct", "double")], "day", None),
    "mastery": ([("slug", "string"), ("pages_read", "long"), ("answers", "long"), ("score", "double"), ("touched", "long")], "slug", None),
    # Text an answer sent as text can lose: the separator " | " inside a value, the word NULL, a real NULL, empty text, spaces.
    "edges": ([("id", "long"), ("txt", "string"), ("n", "double")], "id", None),
    # A table with no rows and no files: one side of a join is empty, the case labukDB's anyEmpty short cut handles (bug #3).
    "nothing": ([("slug", "string"), ("answers", "long")], None, None),
}
_server = None
_lock = threading.RLock()


class Trouble(RuntimeError):
    """labukDB could not do something. The text is what it said."""


# ---------- the server


def extra():
    """The Lab's own tables, by name."""
    return {p.parents[1].name: p.parents[1] for p in (DATA / "lab" / "tables").glob("[!.]*/_delta_log/%020d.json" % 0)}


def library():
    """The configured folder's Delta tables, by name. Read-only."""
    if not LIBRARY or not LIBRARY.is_dir():
        return {}
    return {p.parents[1].name: p.parents[1] for p in LIBRARY.glob("[!.]*/_delta_log/%020d.json" % 0)}


def places():
    return library() | extra()


def schema(root):
    """([(column, type)], [partition columns]), from the table's own log."""
    meta = None
    for f in sorted((root / "_delta_log").glob("*.json")):
        for line in f.read_text("utf8").splitlines():
            if line.strip() and (m := json.loads(line).get("metaData")):
                meta = m
    return [(x["name"], x["type"]) for x in json.loads(meta["schemaString"])["fields"]], meta.get("partitionColumns") or []


def version(root):
    return max(int(f.stem) for f in (root / "_delta_log").glob("*.json"))


def catalog():
    """labukDB's own catalog, so a query can use the table names. It is read again for every query."""
    f = DATA / "labukdb-home" / ".labukdb" / "catalog.json"
    if f.parent.exists():
        f.write_text(json.dumps({n: str(p) for n, p in places().items()}), "utf8")


def client():
    """A connection to labukDB's own Flight server (LabukDbServerApp, from the jar labukDB ships), started here if it is not running.
    It runs with its default address, so the Lab also sees where it listens. The Java agent watches its operators for Explain, and
    stops the server when the Lab exits."""
    import pyarrow.flight as flight
    global _server
    if not SERVER_JAR.exists():
        raise Trouble(f"labukDB's server jar is missing: {SERVER_JAR}. Run 'mvn install -DskipTests' in labukDB, "
                      "or set server_jar in lab.json")
    if _server is None or _server.poll() is not None:
        home = DATA / "labukdb-home"
        (home / ".labukdb").mkdir(parents=True, exist_ok=True)
        catalog()
        out = open(log(), "w", encoding="utf8")
        watch = LABUKDB / "labuk-watch.jar"  # sees labukDB's operators run; built by 'mvn package' in server
        # Arrow is on the classpath, so it is in the unnamed module: naming org.apache.arrow.memory.core only prints a warning.
        global started_from
        started_from = SERVER_JAR.stat().st_mtime
        _server = subprocess.Popen(
            ["java", *([f"-javaagent:{watch}=stdin"] if watch.exists() else []), "--add-opens=java.base/java.nio=ALL-UNNAMED", "-Xmx512m",
             f"-Duser.home={home}", "-jar", str(SERVER_JAR), str(PORT)],
            stdin=subprocess.PIPE, stdout=out, stderr=out, cwd=DATA)
        for _ in range(240):
            if "labukdb listening on" in log().read_text("utf8", "replace"):
                break
            if _server.poll() is not None:
                raise Trouble(f"labukDB stopped while starting; see {log()}")
            time.sleep(0.25)
        else:
            raise Trouble(f"labukDB did not start within a minute; see {log()}")
    return flight.FlightClient(f"grpc://127.0.0.1:{PORT}")


started_from = None  # when the server jar the running server started from was built


def listening():
    """The address labukDB said it listens on, from its own start-up line, such as grpc+tcp://127.0.0.1:9448."""
    m = re.search(r"labukdb listening on (\S+)", log().read_text("utf8", "replace"))
    return m[1] if m else None


def stop():
    if _server and _server.poll() is None:
        _server.stdin.close()  # the agent then exits, and labukDB's shutdown hook closes the server
        try:
            _server.wait(8)
        except subprocess.TimeoutExpired:
            _server.kill()


def said(e):
    """The useful part of a Flight error."""
    text = re.split(r"\. gRPC client debug context|\. Detail: ", str(e))[0]
    return re.sub(r"^Flight returned [\w ]+ error, with message: ", "", text)[:500]


def act(c, kind, **body):
    """One action. When labukDB's SQL fails, the agent says which exception it was: labukDB's server sends an IllegalArgumentException
    or IllegalStateException with its message alone, and the Lab needs the class to tell a refusal from a crash."""
    import pyarrow as pa
    import pyarrow.flight as flight
    try:
        return b"".join(r.body.to_pybytes() for r in c.do_action(flight.Action(kind, json.dumps(body).encode()), flight.FlightCallOptions(timeout=60))).decode("utf8")
    except flight.FlightTimedOutError as e:  # it is still busy with this one, so the next question gets a new server
        _server.kill()
        raise Trouble("No answer within a minute, so labukDB was stopped. It starts again by itself.") from e
    except (flight.FlightError, pa.ArrowException) as e:
        message = said(e)
        if kind in ("sql", "lab.trace"):
            try:
                real = json.loads(b"".join(r.body.to_pybytes() for r in c.do_action(flight.Action("lab.error", b"{}"))))["error"]
                if real and message in real:
                    message = real
                elif real and not re.match(r"[\w.$]*(Exception|Error)\b", message):
                    message = real
            except Exception:  # no agent: keep labukDB's own message
                pass
        raise Trouble(message) from e


def memory(c):
    """Bytes held by the Flight server's Arrow allocator, from labukDB's "memory" action."""
    return int(json.loads(act(c, "memory"))["allocatedBytes"])


# ---------- asking

def cell(text):
    if text == "NULL":
        return None
    if re.fullmatch(r"-?\d{1,18}", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+(E-?\d+)?", text):
        return float(text)
    return text


def plain(names):
    """Columns of a joined table come back as "t.slug"; every other engine calls that column "slug". The table is taken off only where
    that leaves the name unique: a self join's "a.slug" and "b.slug" would otherwise become one column, and one value would be lost."""
    short = [n.rpartition(".")[2] for n in names]
    return [s if short.count(s) == 1 else n for n, s in zip(names, short)]


def result(c, sql, version=None):
    """labukDB's "sql" action: its SqlResult, {"columnNames": [...], "rows": [[text, ...], ...]}."""
    body = {"sql": sql} | ({"version": version} if version is not None else {})
    out = json.loads(act(c, "sql", **body))
    if not isinstance(out, dict) or "rows" not in out:
        raise Trouble("The answer could not be read: " + str(out)[:300])
    return out


def header(c, sql):
    """The column names exactly as labukDB gives them."""
    return result(c, sql)["columnNames"] or []


def ask(c, sql, version=None):
    """Run SQL in labukDB's Flight server. Each value comes as text (labukDB's SqlResult), so numbers and NULL are read back here."""
    out = result(c, sql, version)
    names, rows = plain(out["columnNames"] or []), []
    for r in out["rows"] or []:
        if len(r) != len(names):
            raise Trouble(f"A row has {len(r)} values for {len(names)} columns: {' | '.join(map(str, r))[:200]}")
        rows.append(dict(zip(names, map(cell, r))))
    return rows


def same(a, b, ordered):
    """Equal answers, allowing for floating point and, without ORDER BY, for any order.
    Numbers are compared with a tolerance, not rounded: 0.5039375 and 0.5039374999999999 round to different sixth decimals."""
    import math

    def tidy(r):
        seen = {k: cell(v) if isinstance(v, str) else v for k, v in r.items()}  # the print-out does not say which numbers were text
        return tuple((k, float(v) if isinstance(v, (int, float)) else "" if v is None else str(v)) for k, v in sorted(seen.items()))

    def close(x, y):
        return len(x) == len(y) and all(k == j and (math.isclose(v, w, rel_tol=1e-9, abs_tol=1e-9) if isinstance(v, float) and isinstance(w, float) else v == w)
                                        for (k, v), (j, w) in zip(x, y))
    a, b = [tidy(r) for r in a], [tidy(r) for r in b]
    if len(a) != len(b):
        return False
    if not ordered:  # sort on a coarse key, so values a hair apart land in the same place
        key = lambda r: repr(tuple((k, round(v, 4) if isinstance(v, float) else v) for k, v in r))
        a, b = sorted(a, key=key), sorted(b, key=key)
    return all(close(x, y) for x, y in zip(a, b))


def note(con, name, sql, what, mine, theirs):
    key = hashlib.sha1(f"{name}|{sql if name == 'Your query' else ''}".encode()).hexdigest()[:12]
    short = lambda x: json.dumps(x, default=str)[:1500]
    con.execute("""insert into engine_issues values(?,?,?,?,?,?,?,?,1) on conflict(id) do update set
        last=excluded.last, times=times+1, what=excluded.what, sql=excluded.sql, labukdb=excluded.labukdb, sqlite=excluded.sqlite""",
                (key, name, sql, what[:600], short(mine), short(theirs), time.time(), time.time()))


def live(root):
    """{file: its partition as JSON}: the files that make up a table now, read from its own log."""
    live = {}
    for f in sorted((root / "_delta_log").glob("*.json")):
        for line in f.read_text("utf8").splitlines():
            a = json.loads(line) if line.strip() else {}
            if a.get("add"):
                live[unquote(a["add"]["path"])] = json.dumps(a["add"].get("partitionValues") or {}, sort_keys=True)
            elif a.get("remove"):
                live.pop(unquote(a["remove"]["path"]), None)
    return live


