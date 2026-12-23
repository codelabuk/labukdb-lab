"""Turns what an engine did for one query into a graph of steps: [{id, name, ms, rows, from: [ids], ...}].

labukDB's steps come from Watch.java, which sees every operator with the Arrow tables that went in and came out. A table that one
step returns and another takes is an arrow in the graph. DuckDB reports its own tree with EXPLAIN ANALYZE."""
import json
import re
from pathlib import PureWindowsPath

NAMES = {"AggregateOperator": "Group and add up", "HashJoinOperator": "Join", "SortLimitOperator": "Sort", "WindowFunctionOperator": "Window",
         "RowDeduplicator": "Remove repeats", "ComputedColumnOperator": "Work out columns", "PredicateFilterOperator": "Filter",
         "SpillableSortExecutor": "Read and sort on disk", "projectColumns": "Pick the columns", "selectAndRename": "Pick the columns"}
PLANNING = {"SqlQueryTranslator": "Read the SQL", "RuleBasedOptimizer": "Improve the plan", "LogicalPlanExecutor": "Choose the files"}
READER, COMBINER = "ParquetToArrowReader", "CombinedQueryExecutor"


def covered(spans):
    """Time covered by spans that may overlap, because files are read in parallel."""
    total, reach = 0, None
    for a, b in sorted(spans):
        if reach is None or a > reach:
            total, reach = total + b - a, b
        elif b > reach:
            total, reach = total + b - reach, b
    return total


def words(name):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name.removesuffix("Operator").removesuffix("Executor")).capitalize()


def table_of(path):
    """The folder a file is in, leaving out partition folders such as kind=quiz_answer."""
    folders = [p for p in PureWindowsPath(path).parts[:-1] if "=" not in p]
    return folders[-1] if folders else path


def labukdb(raw):
    steps = {s["id"]: s for s in raw["steps"]}

    def head(s):  # one operator calling itself is one step
        while s["parent"] is not None and steps[s["parent"]]["type"] == s["type"] != "QueryCommand":
            s = steps[s["parent"]]
        return s
    inner, heads = {}, []
    for s in steps.values():
        h = head(s)
        inner.setdefault(h["id"], []).append(s)
        if h is s:
            heads.append(s)

    def above(s):  # the step of another kind around this one
        return None if s["parent"] is None else head(steps[s["parent"]])
    kids = {}
    for h in heads:
        if above(h):
            kids.setdefault(above(h)["id"], []).append(h)
    whole = {READER, "SpillableSortExecutor"}  # shown as one step, whatever they call

    def hidden(h):
        while (h := above(h)):
            if h["type"] in whole:
                return True
        return False
    planning, boxes, leaves = {}, [], []
    for h in heads:
        if h["type"] in PLANNING:
            planning.setdefault(PLANNING[h["type"]], []).append((h["start"], h["end"]))
        elif not hidden(h):
            (boxes if h["type"] == COMBINER or (kids.get(h["id"]) and h["type"] not in whole) else leaves).append(h)

    nodes, made, reads, joined, used = [], {}, {}, {}, set()
    scans = [s for s in raw["scans"] if s["first"]]

    def add(name, s, **more):
        n = {"id": len(nodes), "name": name, "code": f"{s['type']}.{s['method']}", "spans": [], "rowsIn": 0, "rows": 0, "bytes": 0, "held": s["held"],
             "given": s["given"], "called": s["called"], "error": s["error"], "from": [], "notes": []} | more
        nodes.append(n)
        return n

    def link(n, sources):
        for x in sources:
            if x["id"] != n["id"] and x["id"] not in n["from"]:
                n["from"].append(x["id"])
                used.add(x["id"])

    def combine(box, until):
        """The copy of all files into one table, which the executor makes itself between reading and the next step."""
        mine = [n for (b, _), n in reads.items() if b == box["id"]]
        if box["id"] in joined or not mine:
            return joined.get(box["id"])
        began = max(b for n in mine for _, b in n["spans"])
        if box["error"] and until >= box["end"]:
            return None
        if sum(n["files"] for n in mine) > 1 or until - began >= 1:
            n = add("Put the files together", box, given=[], spans=[(began, until)], rowsIn=sum(m["rows"] for m in mine), rows=sum(m["rows"] for m in mine), bytes=sum(m["bytes"] for m in mine))
            n["notes"].append(f"Copied {n['rows']:,} rows into one table before the next step could start.")
            link(n, mine)
        else:
            n = mine[0]
        joined[box["id"]] = n
        return n

    def close(before):
        for b in sorted((b for b in boxes if b["end"] <= before and not b.get("closed")), key=lambda b: b["end"]):
            b["closed"] = True
            last = combine(b, b["end"]) if b["type"] == COMBINER else None
            if b["out"] is not None and b["out"] not in made and last:
                made[b["out"]] = last

    def box_of(s):
        b = above(s)
        while b and b not in boxes:
            b = above(b)
        return b
    output = None
    for s in sorted(leaves, key=lambda s: s["start"]):
        close(s["start"])
        box, span = box_of(s), (s["start"], s["end"])
        if s["type"] == READER:
            table = table_of(s["given"][0]) if s["given"] else "table"
            key = (box["id"] if box else None, table)
            n = reads.get(key)
            if n is None:
                n = reads[key] = add(f"Read {table}", s, files=0, cached=0)
                at = next((x for x in scans if table_of(x["first"]) == table), None)
                if at:
                    scans.remove(at)
                    n["skipped"], n["total"] = at["skipped"], at["total"]
                    if at["skipped"]:
                        n["notes"].append(f"Skipped {at['skipped']} of {at['total']} files without opening them.")
                if not any(g.startswith("[") for g in s["given"][1:]):
                    n["notes"].append("Read every column of the table.")
            n["files"] += 1
            n["cached"] += not any("DecodedBatchCache.getOrDecode" in f for x in inner[s["id"]] for f in x["called"])
            n["rows"], n["bytes"], n["error"] = n["rows"] + max(s["rowsOut"], 0), n["bytes"] + s["bytesOut"], n["error"] or s["error"]
            n["spans"].append(span)
        elif s["method"] == "printRows":
            n = output = output or add("Return the rows", s, given=[])
            n["rowsIn"] += s["rowsIn"]
            n["rows"] = n["rowsIn"]
            n["spans"].append(span)
        else:
            name = NAMES.get(s["type"]) or NAMES.get(s["method"]) or words(s["method"] if s["type"] == "QueryCommand" else s["type"])
            n = add(name, s, spans=[span], rowsIn=s["rowsIn"], rows=max(s["rowsOut"], 0), bytes=s["bytesOut"])
            if s["type"] == "SortLimitOperator" and s["rowsIn"] > 100 and 0 <= s["rowsOut"] < s["rowsIn"] / 10:
                n["notes"].append(f"Sorted all {s['rowsIn']:,} rows to keep {s['rowsOut']:,}.")
        if s["type"] != READER:
            here = combine(box, s["start"]) if box and box["type"] == COMBINER else None
            for t in s["in"]:
                if t in made:
                    link(n, [made[t]])
                elif here:
                    link(n, [here])
                else:  # copied outside any operator: it must be what has finished and nobody took yet
                    free = [m for m in nodes if m["id"] not in used and m is not n and m["spans"] and m["spans"][0][0] < s["start"]]
                    link(n, free or [m for m in nodes if m["id"] < n["id"]][-1:])
                    if n["from"]:
                        made[t] = nodes[n["from"][-1]]
        if s["out"] is not None and s["type"] != READER:
            made[s["out"]] = n
    close(float("inf"))
    for n in nodes:
        if n.get("cached"):
            n["notes"].append(f"{'All' if n['cached'] == n['files'] else n['cached']} of {n['files']} files came from labukDB's memory, not from disk." if n["files"] > 1 else "The file came from labukDB's memory, not from disk.")
    spans = [x for n in nodes for x in n["spans"]] + [x for v in planning.values() for x in v]
    for n in nodes:
        n["at"] = round(min((a for a, _ in n["spans"]), default=0), 2)  # when the step began, for the timeline
        n["ms"] = covered(n.pop("spans"))
    plan = [{"name": k, "ms": covered(v), "at": round(min(a for a, _ in v), 2)} for k, v in planning.items()]
    return finish(nodes, raw["ms"], plan) | {"planning": plan, "other": max(raw["ms"] - covered(spans), 0), "plans": raw["plans"], "peak": raw["peak"], "error": raw.get("error")}


DUCK = {"HASH_JOIN": "Join", "HASH_GROUP_BY": "Group and add up", "PERFECT_HASH_GROUP_BY": "Group and add up", "UNGROUPED_AGGREGATE": "Add up", "TOP_N": "Keep the top rows",
        "ORDER_BY": "Sort", "PROJECTION": "Work out columns", "FILTER": "Filter", "WINDOW": "Window", "STREAMING_LIMIT": "Limit", "LIMIT": "Limit", "UNION": "Union"}


def duckdb(text, sql_tables):
    raw, nodes = json.loads(text), []

    def walk(op):
        below = [i for c in op.get("children", []) for i in walk(c)]
        kind = op.get("type") or op.get("name", "")
        if kind in ("RESULT_COLLECTOR", "EXPLAIN_ANALYZE", ""):
            return below
        about = {k: ", ".join(v) if isinstance(v, list) else str(v) for k, v in (op.get("extra_info") or {}).items()}
        name = DUCK.get(kind) or words(kind.replace("_", " ").title().replace(" ", ""))
        if "SCAN" in kind:
            files = " ".join(about.values())
            name = "Read " + next((t for t in sorted(sql_tables, key=len, reverse=True) if f"/{t}/" in files.replace("\\", "/")), "table")
        took, rows = sum(nodes[i]["rows"] for i in below), op.get("intermediate_rows", 0)
        if kind == "UNION":  # DuckDB does not count these
            rows = took
        if kind == "PROJECTION" and op.get("timing", 0) < 1e-4 and len(below) == 1:  # only renames columns
            return below
        guess = about.pop("Estimated Cardinality", None)
        n = {"id": len(nodes), "name": name, "code": kind, "ms": op.get("timing", 0) * 1000, "rows": rows, "bytes": op.get("intermediate_size_bytes", 0),
             "rowsIn": took, "from": below, "notes": [f"DuckDB expected {int(guess):,} rows."] if guess and guess.isdigit() else [],
             "given": [f"{k}: {v[:300]}" for k, v in about.items() if v], "called": [], "error": None}
        nodes.append(n)
        return [n["id"]]
    for op in raw.get("operator") or raw.get("children") or []:
        walk(op)
    return finish(nodes, None)


def finish(nodes, ms, planning=()):
    slow = max([*nodes, *planning], key=lambda n: n["ms"], default=None)
    for n in [*nodes, *planning]:
        n["slowest"] = n is slow and n["ms"] > 0
        n["ms"] = round(n["ms"], 2)
    return {"nodes": nodes, "ms": ms and round(ms, 1)}
