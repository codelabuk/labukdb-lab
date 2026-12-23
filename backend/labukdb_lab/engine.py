"""Starting labukDB and asking it SQL, read-only. Taken from labuk-library's lake.py: only the parts the Lab uses."""
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from urllib.parse import unquote

from .config import DATA, LABUKDB, LIBRARY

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
    import pyarrow.flight as flight
    global _server
    if not (LABUKDB / "classes" / "LocalServer.class").exists() or not list((LABUKDB / "lib").glob("labukdb-cli*.jar")):
        raise Trouble("labukDB needs to be built again. Run 'mvn package' in server (see README.md)")
    if _server is None or _server.poll() is not None:
        home = DATA / "labukdb-home"
        (home / ".labukdb").mkdir(parents=True, exist_ok=True)
        catalog()
        out = open(log(), "w", encoding="utf8")
        watch = LABUKDB / "labuk-watch.jar"  # sees labukDB's operators run
        # Arrow is on the classpath, so it is in the unnamed module: naming org.apache.arrow.memory.core only prints a warning.
        _server = subprocess.Popen(
            ["java", *([f"-javaagent:{watch}"] if watch.exists() else []), "--add-opens=java.base/java.nio=ALL-UNNAMED", "-Xmx512m",
             f"-Duser.home={home}", "-cp", os.pathsep.join([str(LABUKDB / "classes"), str(LABUKDB / "lib" / "*")]),
             "LocalServer", str(PORT)],
            stdin=subprocess.PIPE, stdout=out, stderr=out, cwd=DATA)
        for _ in range(120):
            if "labukdb ready" in log().read_text("utf8", "replace"):
                break
            if _server.poll() is not None:
                raise Trouble(f"labukDB stopped while starting; see {log()}")
            time.sleep(0.25)
    return flight.FlightClient(f"grpc://127.0.0.1:{PORT}")


def stop():
    if _server and _server.poll() is None:
        _server.stdin.close()
        try:
            _server.wait(8)
        except subprocess.TimeoutExpired:
            _server.kill()


def said(e):
    """The useful part of a Flight error."""
    return re.split(r"\. gRPC client debug context|\. Detail: ", str(e))[0].removeprefix("Flight returned internal error, with message: ")[:500]


def act(c, kind, **body):
    import pyarrow.flight as flight
    try:
        return b"".join(r.body.to_pybytes() for r in c.do_action(flight.Action(kind, json.dumps(body).encode()), flight.FlightCallOptions(timeout=60))).decode("utf8")
    except flight.FlightTimedOutError as e:  # it is still busy with this one, so the next question gets a new server
        _server.kill()
        raise Trouble("No answer within a minute, so labukDB was stopped. It starts again by itself.") from e
    except flight.FlightError as e:
        raise Trouble(said(e)) from e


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


def header(c, sql):
    """The column names exactly as labukDB prints them."""
    lines = act(c, "sql", sql=sql).replace("\r\n", "\n").rstrip("\n").split("\n")
    at = next((i for i, l in enumerate(lines) if i and re.fullmatch(r"-{3,}", l)), None)
    return lines[at - 1].split(" | ") if at else []


def ask(c, sql, version=None):
    """Run SQL in labukDB. Its command line tool prints a heading, a rule and the rows."""
    body = {"sql": sql} | ({"version": version} if version is not None else {})
    lines = act(c, "sql", **body).replace("\r\n", "\n").rstrip("\n").split("\n")
    count = re.fullmatch(r"(\d+) row\(s\)", lines[-1])
    at = next((i for i, l in enumerate(lines) if i and re.fullmatch(r"-{3,}", l)), None)
    if not count or (at is None and int(count[1])):
        raise Trouble("The answer could not be read: " + " ".join(lines)[:300])
    if at is None:
        return []
    names, out = plain(lines[at - 1].split(" | ")), []
    for l in lines[at + 1:at + 1 + int(count[1])]:
        cells = l.split(" | ")
        if len(cells) != len(names):
            raise Trouble(f"A row has {len(cells)} values for {len(names)} columns: {l[:200]}")
        out.append(dict(zip(names, map(cell, cells))))
    return out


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


