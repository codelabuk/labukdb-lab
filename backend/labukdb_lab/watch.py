"""Test every new build of labukDB without being asked.

The Lab runs the server jar labukDB ships (labukdb-server-app/target/labukdb-server-app.jar). When `mvn install` in labukDB makes a new
one, the Lab notices, restarts labukDB from it, runs the SQL tests, the probes, triage and a fuzzing run with a fixed seed, and writes a
report to data/reports/. Nothing of the Lab is rebuilt: it never copies labukDB's code.

The web Lab does this in the background while it is open. `python -m labukdb_lab.test --watch` does it when the web Lab is not running.
Turn it off with "watch": false in lab.json, or LABUKDB_LAB_WATCH=0.
"""
import json
import time

from . import engine as lake
from . import lab
from .config import DATA, SERVER_JAR

REPORTS = DATA / "reports"
FUZZ, SEED = 200, 1  # the same queries every time, so two builds are compared on the same ground
QUIET = 20  # seconds the jar must be left alone before it counts: Maven writes it in pieces


def installed():
    """When the server jar on disk was built, or None."""
    return SERVER_JAR.stat().st_mtime if SERVER_JAR.exists() else None


def last():
    try:
        return json.loads((REPORTS / "last.json").read_text("utf8"))
    except FileNotFoundError:
        return None


def due():
    """What to do now: "restart" (the running server is older than the jar on disk), "test" (a build no report covers) or None."""
    new = installed()
    if not new or time.time() - new < QUIET:
        return None
    if lake.started_from and abs(lake.started_from - new) > 1:
        return "restart"
    done = last()
    if done is None or abs(done["build"] - new) > 1:
        return "test"
    return None


def restart(say):
    """Stop labukDB, so the next question starts it from the new jar. On Windows the running server holds the old jar open."""
    with lake._lock:
        say("Stopping labukDB, to start it from the new build")
        lake.stop()
        lake._server = None
        lake.started_from = None


def run_once(say=lambda text: None, fuzz=FUZZ, seed=SEED):
    """Rebuild if needed, then test the build and write a report. Returns the report."""
    if due() == "restart":
        restart(say)
    started = time.time()
    say("Running the SQL tests, probes and triage")
    report = lab.check(False, say)
    say(f"Fuzzing with {fuzz} queries, seed {seed}")
    found = lab.fuzz(fuzz, seed, say)
    verdict = report["gate"]
    out = {"at": started, "build": lab.build(), "seconds": round(time.time() - started), "gate": verdict,
           "failing": [{k: x.get(k) for k in ("name", "file", "sql", "what", "kind", "triage")} for x in report["results"] if not x["ok"]],
           "probes": report["probes"], "fuzz": {k: found[k] for k in ("seed", "count", "tally")} | {"findings": [
               {k: f.get(k) for k in ("verdict", "sql", "what", "features", "triage")} for f in found["findings"]]}}
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(started))
    (REPORTS / f"{stamp}.json").write_text(json.dumps(out, indent=2, default=str), "utf8")
    (REPORTS / f"{stamp}.md").write_text(markdown(out), "utf8")
    (REPORTS / "last.json").write_text(json.dumps({"at": started, "build": out["build"], "file": f"{stamp}.md", "ok": verdict["ok"],
                                                   "counts": verdict["counts"], "total": verdict["total"], "causes": verdict.get("causes", {}),
                                                   "better": verdict["better"], "fail": verdict["fail"], "findings": len(found["findings"])}, indent=2), "utf8")
    say(f"Report written: {REPORTS / (stamp + '.md')}")
    return out


def when(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else "never"


def markdown(r):
    """The report, for a person to read."""
    g, c = r["gate"], r["gate"]["counts"]
    lines = [f"# labukDB Lab report, {when(r['at'])}", "",
             f"labukDB built {when(r['build'])}. Tested automatically in {r['seconds']} s.", "",
             f"**{'PASS' if g['ok'] else 'FAIL'}**: {'nothing is worse than the baseline' if g['ok'] else 'something is worse than the baseline'}.",
             f"{c['pass']} of {g['total']} SQL tests pass, {c['wrong']} wrong answers, {c['crash']} crashes, {c['unsupported']} not supported.", ""]
    for title, items in (("Worse than the baseline", g["fail"]), ("Better than the baseline", g["better"]), ("New tests that fail", g["new"])):
        if items:
            lines += [f"## {title}", ""] + [f"- {x}" for x in items] + [""]
    if g.get("causes"):
        lines += ["## Likely causes of the failing tests", "", "Found by triage: the Lab changed each failing query until it gave the right answer.", ""]
        for cause, names in g["causes"].items():
            lines.append(f"- **{cause}** ({len(names)}): {', '.join(names)}")
        lines.append("")
    if r["failing"]:
        lines += ["## Failing tests", ""]
        for x in r["failing"]:
            t = x.get("triage") or {}
            lines += [f"### {x['name']} ({x['kind']})", "", f"`{x['sql']}`", "", x["what"]] + ([f"", f"Triage: {t['summary']}"] if t else []) + [""]
    f = r["fuzz"]
    lines += ["## Fuzzing", "", f"Seed {f['seed']}, {f['count']} queries: {f['tally']['ok']} right, {f['tally']['wrong']} wrong, {f['tally']['crash']} crashed, "
              f"{f['tally']['unsupported']} not supported, {f['tally']['skip']} without a reference.", ""]
    for x in f["findings"]:
        t = x.get("triage") or {}
        lines += [f"- **{x['verdict']}**, {', '.join(x['features'])}: `{x['sql']}`", f"  {x['what']}" + (f" Triage: {t['summary']}" if t else "")]
    lines += ["", "## Probes", ""] + [f"- {'pass' if p['ok'] else 'FAIL' if p['ok'] is False else 'skip'}: {p['name']}. {p['what']}" for p in r["probes"]]
    return "\n".join(lines) + "\n"
