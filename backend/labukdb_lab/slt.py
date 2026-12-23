"""The Lab's tests as files, in the sqllogictest format that SQLite, DuckDB and DataFusion use for their own tests.

One record is a query and the answer it must give:

    # name: Subjects with many concepts
    # uses: HAVING
    # columns: grp|n
    query TI rowsort
    SELECT grp, COUNT(slug) AS n FROM sample_concepts GROUP BY grp HAVING COUNT(slug) > 3
    ----
    Kafka	4
    Spark	5

`query` gives one letter per column (I whole number, R real number, T text) and how rows are compared: `nosort` in the given order,
`rowsort` in any order. Values are separated by tabs; NULL is NULL and an empty text is (empty). The lines starting with `#` are the
Lab's own additions and other runners skip them: `name` and `uses` describe the test, `columns` are the names the answer must have.
Where SQL engines may rightly differ, a record can list another accepted answer after a line `---- also`.

The answer in the file is the reference. It was written by running the query on DuckDB and SQLite and keeping their answer where
they agree; after that a person reviews it, and the file, not another engine, says what is right.
"""
import math
import re
from pathlib import Path

ALSO = "---- also"


class Record:
    def __init__(self, name, sql, types="", sort="nosort", uses="", columns=None, answers=None, notes=None, file=None):
        self.name, self.sql, self.types, self.sort, self.uses = name, sql, types, sort, uses
        self.columns, self.answers, self.notes, self.file = columns, answers if answers is not None else [], notes or {}, file

    @property
    def ordered(self):
        return self.sort == "nosort"


# ---------- values

def text(v):
    """One value as the file writes it."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return str(int(v))
    if isinstance(v, float):
        return "NULL" if math.isnan(v) else format(v, ".12g")
    v = str(v)
    return "(empty)" if v == "" else v.replace("\t", " ").replace("\n", " ")


def kind(values):
    """I, R or T for one column, from its values."""
    seen = [v for v in values if v is not None]
    if seen and all(isinstance(v, int) and not isinstance(v, bool) for v in seen):
        return "I"
    if seen and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in seen):
        return "R"
    return "T"


def number(s):
    try:
        return float(s)
    except ValueError:
        return None


def equal(a, b):
    """Two values as text. Numbers are equal within a small tolerance, so 0.5039375 and 0.5039374999999999 are the same."""
    if a == b:
        return True
    x, y = number(a), number(b)
    return x is not None and y is not None and math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-9)


# ---------- reading and writing

def read(path):
    records, lines, i, notes = [], Path(path).read_text("utf8").splitlines(), 0, {}
    while i < len(lines):
        line = lines[i].rstrip()
        if m := re.fullmatch(r"#\s*([\w-]+):\s*(.*)", line):
            notes[m[1]] = m[2]
        elif line.startswith("query"):
            parts = line.split()
            sorts = ("nosort", "rowsort", "valuesort")
            types = parts[1] if len(parts) > 1 and parts[1] not in sorts else ""
            sort = next((x for x in parts[1:] if x in sorts), "nosort")
            sql = []
            i += 1
            while i < len(lines) and lines[i].rstrip() != "----":
                sql.append(lines[i])
                i += 1
            answers, rows = [], []
            i += 1
            while i < len(lines) and lines[i].strip() and not lines[i].startswith(("#", "query")):
                if lines[i].rstrip() == ALSO:
                    answers.append(rows)
                    rows = []
                else:
                    rows.append(lines[i].split("\t"))
                i += 1
            answers.append(rows)
            records.append(Record(notes.pop("name", f"{Path(path).stem} {len(records) + 1}"), "\n".join(sql).strip(), types, sort, notes.pop("uses", ""),
                                  notes.pop("columns").split("|") if "columns" in notes else None, answers, dict(notes), Path(path).name))
            notes = {}
            continue
        i += 1
    return records


def write(record):
    """One record as text, ready to add to a file."""
    out = [f"# name: {record.name}"]
    if record.uses:
        out.append(f"# uses: {record.uses}")
    out += [f"# {k}: {v}" for k, v in record.notes.items()]
    if record.columns:
        out.append(f"# columns: {'|'.join(record.columns)}")
    out += [f"query {record.types} {record.sort}", record.sql, "----"]
    for n, rows in enumerate(record.answers):
        if n:
            out.append(ALSO)
        out += ["\t".join(r) for r in rows]
    return "\n".join(out) + "\n"


def load(folder):
    """Every record of every .slt file in a folder, files in name order."""
    return [r for f in sorted(Path(folder).glob("*.slt")) for r in read(f)]


def answer(rows):
    """Engine rows (a list of dicts) as (column names, rows as text)."""
    names = list(rows[0]) if rows else []
    return names, [[text(v) for v in r.values()] for r in rows]


# ---------- comparing

def compare(record, rows):
    """What is wrong with labukDB's rows for a record, or "" when they match one of its answers."""
    names, got = answer(rows)
    wanted = record.answers[0]
    width = len(record.types) or (len(wanted[0]) if wanted else len(names))
    if got and len(got[0]) != width:
        named = f" ({', '.join(names)})" if names else ""
        return f"Different columns: labukDB gives {len(got[0])}{named}, the answer has {width}" + (f" ({', '.join(record.columns)})" if record.columns else "")
    worst = ""
    for want in record.answers:
        why = rows_differ(got, want, record.ordered)
        if not why:
            worst = ""
            break
        worst = worst or why
    if worst:
        return worst
    # Names are checked only where the query gives them: "COUNT(slug)" without AS is named differently by every engine.
    if record.columns and names:
        bad = [(g, w) for g, w in zip(names, record.columns) if "(" not in w and g.lower() != w.lower()]
        if bad:
            return f"Different column names, same values: labukDB says {', '.join(names)} where the answer says {', '.join(record.columns)}"
    return ""


def rows_differ(got, want, ordered):
    if len(got) != len(want):
        return f"Different answers: {len(got)} rows from labukDB, {len(want)} expected"
    if not ordered:
        got, want = sorted(got, key=sortable), sorted(want, key=sortable)
    for i, (g, w) in enumerate(zip(got, want)):
        for j, (a, b) in enumerate(zip(g, w)):
            if not equal(a, b):
                return f"Different answers: row {i + 1}, column {j + 1} is {a} from labukDB, {b} expected" + ("" if ordered else " (rows compared in any order)")
    return ""


def sortable(row):
    """A sort key that puts numbers that are nearly equal in the same place."""
    return [(0, f"{round(n, 6):024.6f}") if (n := number(v)) is not None and math.isfinite(n) else (1, v) for v in row]
