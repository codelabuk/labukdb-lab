"""Test labukDB from the command line, the same way the web page does, and fail when it got worse.

    python -m labukdb_lab.test                     the SQL tests and the probes, judged against tests/baseline.json
    python -m labukdb_lab.test --fuzz 300          also 300 random queries (add --seed N to repeat a run, --save to keep findings as tests)
    python -m labukdb_lab.test --bench 100k        also the benchmark, failing when a query got much slower
    python -m labukdb_lab.test --heavy             also the probes that need the million-row table
    python -m labukdb_lab.test --update-baseline   accept this run: what it did becomes the bar for later runs
    python -m labukdb_lab.test --watch             test every new build of labukDB by itself, with a report in data/reports

Exit code 0 when the run passes the gate, 1 when something got worse, 2 when the tests could not run.
It starts its own labukDB on port 9450 (LABUKDB_LAB_PORT), so it can run while the web page is open.
"""
import argparse
import json
import os
import sys

os.environ.setdefault("LABUKDB_LAB_PORT", "9450")  # before engine is imported, which reads it

from . import engine as lake  # noqa: E402
from . import fuzz as fuzzer, lab, slt, suite  # noqa: E402
from .config import TESTS  # noqa: E402
from .store import connect, init  # noqa: E402

FOUND = lab.FOUND


def main(argv=None):
    a = argparse.ArgumentParser(prog="python -m labukdb_lab.test", description=__doc__.split("\n\n")[0])
    a.add_argument("--fuzz", type=int, metavar="N", help="also run N random queries against DuckDB and SQLite")
    a.add_argument("--seed", type=int, help="the fuzzer's seed, to repeat a run")
    a.add_argument("--save", action="store_true", help="add the fuzzer's findings to tests/sql/found.slt")
    a.add_argument("--bench", choices=list(lab.SIZES), help="also run the benchmark at this size and judge its times")
    a.add_argument("--heavy", action="store_true", help="also run the heavy probes")
    a.add_argument("--update-baseline", action="store_true", help="accept this run as the baseline")
    a.add_argument("--json", metavar="FILE", help="write the whole report as JSON")
    a.add_argument("--watch", action="store_true", help="wait for new builds of labukDB and test each one (Ctrl+C stops)")
    a.add_argument("-v", "--verbose", action="store_true", help="list every failing test, not only what changed")
    args = a.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")  # a Windows console cannot show every character of an error
    init()
    try:
        return keep_watching() if args.watch else run(args)
    except lake.Trouble as e:
        print(f"labukDB could not be tested: {e}", file=sys.stderr)
        return 2
    finally:
        lake.stop()


def run(args):
    say = print if args.verbose else (lambda text: None)
    print(f"labukDB built {lab.when_built()}. {len(suite.records())} SQL tests in {TESTS / 'sql'}.")
    report = lab.check(args.heavy, say)
    results, probes = report["results"], report["probes"]
    bench = None
    if args.bench and args.update_baseline:
        # The bar later runs are held to: the median of three runs, so one fast or slow run does not set it.
        print("Benchmark three times, to set the baseline from the median of each query")
        bench = {args.bench: lab.median_timings(args.bench, lambda text: print("  " + text), print)}
    elif args.bench:
        bench = {args.bench: timings(args.bench)}
        if any(x.startswith("Benchmark") for x in suite.gate(results, probes, bench)["fail"]):
            print("  Slower than the baseline; running the benchmark again to be sure, and keeping the faster time of each query")
            again = timings(args.bench)
            bench = {args.bench: {q: min((x for x in (ms, again.get(q)) if x is not None), default=None) for q, ms in bench[args.bench].items()}}
    verdict = suite.gate(results, probes, bench) | {"causes": report["gate"].get("causes", {})}
    found = None
    if args.fuzz:
        print(f"Fuzzing with {args.fuzz} random queries...")
        found = lab.fuzz(args.fuzz, args.seed, lambda text: print("  " + text))
        if args.save:
            saved = save(found)
            print(f"  {saved} new test{'s' * (saved != 1)} added to {FOUND}")

    if args.update_baseline:
        suite.save_baseline(results, probes, lab.build(), bench)
        verdict = suite.gate(results, probes, bench) | {"causes": report["gate"].get("causes", {})}
    show(results, probes, verdict, found, args.verbose)
    if args.update_baseline:
        print(f"Baseline updated: {suite.BASELINE}")
    if args.json:
        with open(args.json, "w", encoding="utf8") as f:
            json.dump({"gate": verdict, "tests": [{k: v for k, v in x.items() if k not in ("got", "expected")} for x in results],
                       "probes": probes, "bench": bench, "fuzz": found}, f, indent=2, default=str)
    return 0 if verdict["ok"] else 1


def keep_watching():
    """Test each new build of labukDB as it appears, until Ctrl+C."""
    import time
    import urllib.request
    from . import watch
    try:
        urllib.request.urlopen("http://127.0.0.1:8330/api/lab", timeout=2)
        print("The web Lab is running and tests new builds itself (see Overview). Close it to watch from here instead.")
        return 2
    except OSError:
        pass
    print(f"Watching for new builds of labukDB {watch.version()} in the local Maven repository. Ctrl+C stops.")
    tried = set()
    try:
        while True:
            what = watch.due()
            key = (what, watch.installed(), lab.build())
            if what and key not in tried:
                tried.add(key)
                print(f"\n{time.strftime('%H:%M')} {'New build of labukDB' if what == 'restart' else 'Build not tested yet'}: testing it")
                try:
                    r = watch.run_once(lambda text: print("  " + text))
                    g = r["gate"]
                    print(f"{'PASS' if g['ok'] else 'FAIL'}: {g['counts']['pass']} of {g['total']} pass. Report: {watch.REPORTS / (watch.last()['file'])}")
                except lake.Trouble as e:
                    print(f"Could not test it: {e}")
            time.sleep(20)
    except KeyboardInterrupt:
        return 0


def timings(size):
    return lab.timings(size, lambda text: print("  " + text), print)


def show(results, probes, verdict, found, verbose):
    c = verdict["counts"]
    print(f"\nSQL tests: {c['pass']} of {verdict['total']} pass | {c['wrong']} wrong answers | {c['crash']} crashes | {c['unsupported']} not supported")
    if verbose:
        for s in ("wrong", "crash", "unsupported"):
            for x in results:
                if suite.status(x["what"]) == s:
                    print(f"  {s:<11} {x['name']}: {x['what'][:140]}")
    print("Probes:")
    for p in probes:
        mark = {True: "pass", False: "FAIL", None: "skip"}[p["ok"]]
        print(f"  {mark}  {p['name']}: {p['what'][:150]}")
    if found:
        t = found["tally"]
        print(f"Fuzzing, seed {found['seed']}: {found['count']} queries | {t['ok']} right | {t['wrong']} wrong | {t['crash']} crashed | "
              f"{t['unsupported']} not supported | {t['skip']} without a reference")
        for f in found["findings"]:
            why = f.get("triage") or {}
            print(f"  {f['verdict']:<6} {f['sql']}\n         {f['what'][:150]}" + (f"\n         Triage: {why['summary']}" if why else ""))
    if verdict.get("causes"):
        print("Likely causes of the failing tests (found by triage):")
        for cause, names in verdict["causes"].items():
            print(f"  {cause} ({len(names)}): {', '.join(names)}")
    if verbose:
        for x in results:
            if x.get("triage"):
                print(f"  {x['name']}: {x['triage']['summary']}")
    print("Goals: " + " | ".join(f"{'yes' if ok else 'NO '} {g}" for g, ok in verdict["goals"].items()))
    for title, items in (("Better than the baseline", verdict["better"]), ("New tests that fail (not judged until in the baseline)", verdict["new"])):
        if items:
            print(f"{title}:\n" + "\n".join(f"  {x}" for x in items))
    if verdict["ok"]:
        print("\nPASS: nothing is worse than the baseline.")
    else:
        print("\nFAIL:\n" + "\n".join(f"  {x}" for x in verdict["fail"]))


def save(found):
    return lab.save_found(found)


if __name__ == "__main__":
    sys.exit(main())
