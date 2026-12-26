# How the Lab tests labukDB

The Lab decides for itself whether a build of labukDB is better or worse than the last accepted one. The tests, their expected answers
and the rules for passing all live in this repository, so a verdict never depends on someone remembering what was wrong before.

One command runs everything and fails when something got worse:

```
cd backend
.venv/Scripts/python -m labukdb_lab.test            # Windows; .venv/bin/python on macOS and Linux
```

The web page's **Test labukDB** button runs the same tests and shows the same verdict.

## What is tested

| Layer | Where | What it finds | Reference for "right" |
|---|---|---|---|
| **SQL tests** | `tests/sql/*.slt` | Wrong answers, crashes and missing SQL, on queries chosen on purpose | The answer written in the file |
| **Probes** | `backend/labukdb_lab/suite.py` | What an answer cannot show: memory given back, columns read, column names, error messages, big joins | A measurement on labukDB itself |
| **Fuzzing** | `backend/labukdb_lab/fuzz.py` | Bugs nobody wrote a test for | DuckDB and SQLite, where both agree |
| **Benchmark** | `BENCH` in `lab.py` | A build that got slower | The baseline's times |

### SQL tests

Each test is a query on the `sample_` tables, which never change, and the answer it must give, in the
[sqllogictest](https://sqlite.org/sqllogictest/doc/trunk/about.wiki) format that SQLite, DuckDB and DataFusion use for their own tests:

```
# name: Subjects with many concepts
# uses: HAVING
# columns: grp|n
query TI rowsort
SELECT grp, COUNT(slug) AS n FROM sample_concepts GROUP BY grp HAVING COUNT(slug) > 3
----
Spark	5
Kafka	4
```

- `query` gives one letter per column (`I` whole number, `R` real number, `T` text) and `nosort` (rows must come in this order) or
  `rowsort` (any order).
- Values are separated by tabs. `NULL` is NULL and `(empty)` is an empty text.
- `# columns:` is the Lab's addition: the names the answer must have. Unnamed expressions such as `COUNT(slug)` are not checked,
  since every engine names them differently.
- Where the SQL standard allows two answers, a record lists the second after a line `---- also`. Two tests do: `Order by null` (where
  NULLs sort) and `Integer divide`.

The files are grouped by subject: `aggregates`, `basics`, `filters`, `functions`, `joins`, `ordering`, `sets`, `subqueries`, `windows`,
and `found`, the fuzzer's findings.

**Where the answers came from.** Each answer was made by running the query on DuckDB and SQLite and keeping their answer where they
agree. After that the file is the reference: a person reviews it, and no engine is asked again. A test where the two engines
disagreed says so in an `# answers:` line.

### Probes

| Probe | Passes when |
|---|---|
| Memory given back | labukDB's `memory` action reports nothing held after the SQL tests, and labukDB's log shows no query that leaked memory. Each query has its own allocator, closed when it ends; a leak there throws "Memory was leaked", which labukDB only prints, often attached to another error. Never allowed to fail, whatever the baseline says |
| Listens on this machine only by default | labukDB's server, started without an address, says it listens on 127.0.0.1 and does not answer on this machine's network address (bug #11) |
| Joined columns keep their table name | A join's columns come back as `slug`, not `c.slug` |
| Plain functions are called aggregates in errors | No refusal calls UPPER, ROUND, COALESCE and the like an "aggregate function" |
| A join reads only the columns it uses | The Java agent sees each Parquet read ask only for the columns the query needs |
| A join of a million rows does not run out of memory | Heavy, only with `--heavy`. See the limits below |

### Fuzzing

The fuzzer builds random queries from parts: columns, filters (`=`, `<>`, `<`, `>`, `IN`, `LIKE`, `AND`, `OR`), grouping with
`COUNT`/`SUM`/`MIN`/`MAX`/`AVG`, `HAVING`, `DISTINCT`, inner and left joins, `ORDER BY` every output column, `LIMIT` and `OFFSET`. It
uses values taken from the tables, so filters match rows.

About a third of the conditions use a literal of the wrong kind or at an edge on purpose, since that is where engines slip: a whole
number against a decimal column (`score > 0`), a decimal against a whole-number column (`pages = 3.5`), zero, a negative number, empty
text, text in another letter case, or with a trailing space. Such findings carry a feature like "whole number vs decimal column".

- A query is judged only when DuckDB and SQLite agree. Otherwise it counts as "without a reference".
- Answers are compared by position, not by column name: names are the SQL tests' job.
- Differences only in where NULLs sort are skipped, since the standard leaves that to each engine.
- A failing query is made as small as it can be while it still fails the same way. Findings are grouped by the features they use.
- The same `--seed` makes the same queries, so a finding can always be reproduced.

`--save` adds the findings to `tests/sql/found.slt` with DuckDB and SQLite's answer, which makes them permanent tests. Check each answer
before you trust it.

### Triage: why a test fails

A failing test says what is wrong, not why. For each wrong answer or crash, and each fuzzing finding, the Lab tries changed versions of
the query and reports which change makes labukDB's answer right. Each changed query is judged by DuckDB and SQLite, like a fuzzed one.

- **One change at a time:** whole numbers written as decimals (`1` as `1.0`), and without OFFSET, LIMIT, HAVING, `DISTINCT` inside an
  aggregate, `SELECT DISTINCT`, LEFT (as a plain JOIN), ORDER BY, or WHERE. The first change that gives the right answer is the likely cause.
- **Each condition alone:** every simple condition of the WHERE and HAVING is run on its own table (`SELECT score FROM sample_mastery
  WHERE score > 0`). A condition that is wrong on its own, and right once its number has a decimal point, points to the comparison itself.
- **Patterns:** no row where an aggregate without GROUP BY must give one; only 0 where NULL is right; values right but names different;
  a column that is only in ORDER BY added to the answer.

The causes are grouped, biggest first, in the command's output, on the Overview page and in each report, for example
"a whole number compared with a decimal column (4): …". Click a failing test on the Correctness page to see its own triage.
Triage works on the text of the query with simple patterns, so it suits short queries. When nothing can be judged it says "unclear".

## How a test result is classed

| Status | Meaning | Why it ranks there |
|---|---|---|
| `pass` | The answer matches | |
| `unsupported` | labukDB refused with `IllegalArgumentException` or `UnsupportedOperationException` | Fails loudly, so it is safe |
| `crash` | Any other exception, or no answer within a minute | labukDB neither answered nor said clearly that it cannot |
| `wrong` | An answer that differs from the reference | Silent: nobody notices unless they check. The worst |

From best to worst: `pass`, `unsupported`, `crash`, `wrong`.

## The gate: when a run passes

A run is judged against `tests/baseline.json`, the record of what the last accepted build did. **A run fails when anything is worse
than the baseline:**

1. A test is worse than its baseline status, for example `pass` to anything, or `unsupported` to `crash` or `wrong`.
2. A test in the baseline is no longer in `tests/sql`.
3. A probe that passed or was not measured in the baseline now fails. The memory probe fails the run every time.
4. With `--bench`, a query is more than 50% slower than the baseline **and** at least 5 ms slower. A query that looks slower is run
   again, and the faster time counts, because one machine is noisy. The baseline's own times are the median of three runs, made by
   `--update-baseline --bench`, so one unusually fast run cannot set the bar.

These do not fail a run, but are reported:

- **Better**: a test or probe that improved. Accept it with `--update-baseline`, so it cannot quietly get worse again.
- **New failing tests**: a test that is not in the baseline yet, such as a new fuzzer finding. It is judged once it is accepted.

**Goals**, shown on every run but not gating today: no wrong answers, no crashes, every probe passes. When labukDB reaches one, make it
a gate rule.

Exit codes: `0` passed, `1` something got worse, `2` the tests could not run (for example labukDB is not built).

## Everyday use

| You want to | Run |
|---|---|
| Check a new build of labukDB | `python -m labukdb_lab.test` |
| Also look for new bugs | `python -m labukdb_lab.test --fuzz 300` |
| Repeat a fuzzing run | `python -m labukdb_lab.test --fuzz 300 --seed 42` |
| Keep the fuzzer's findings as tests | add `--save` |
| Check speed too | `python -m labukdb_lab.test --bench 100k` |
| Include the million-row probe | add `--heavy` |
| Accept the current results as the new bar | add `--update-baseline`, or **Accept this build as the baseline** on the Correctness page |
| Keep the fuzzer's findings as tests, from the page | tick **Keep findings as tests** in the Fuzzing panel |
| See every failing test, with its triage | add `-v` |
| Test each new build by itself | `python -m labukdb_lab.test --watch` |
| Get a report for a script or CI | add `--json report.json` |

The command starts its own labukDB on port 9450 (set `LABUKDB_LAB_PORT` to change it), so it can run while the web page is open.

## Automatic runs on each new build

When `mvn install` in labukDB makes a new server jar (`labukdb-server-app/target/labukdb-server-app.jar`), the Lab notices within
20 seconds of it being written. It stops labukDB, starts it again from the new jar, then runs the SQL tests, probes, triage and 200
fuzzed queries with seed 1 (the same queries for every build). Nothing of the Lab is rebuilt, since it keeps no copy of labukDB. It also
tests a build no report covers yet.

- The web Lab does this in the background while it is open. The Overview page shows the last automatic run and the likely causes.
- Without the web Lab, run `python -m labukdb_lab.test --watch` and leave it open. Ctrl+C stops it.
- Each run writes `data/reports/<date-time>.md` for a person to read and `.json` for scripts. `data/reports/last.json` is the latest.
- An automatic run never changes the baseline and never saves fuzzing findings as tests: accepting results stays a person's decision.
- Turn it off with `"watch": false` in `lab.json`, or `LABUKDB_LAB_WATCH=0`.

**After fixing a bug in labukDB:** rebuild labukDB (see the README), run the tests, check that the fixed test shows under "Better",
then run again with `--update-baseline` and commit `tests/baseline.json` with the fix's commit noted in the message.

## Adding a test

1. Add a record to the right file in `tests/sql`. Use the `sample_` tables, and give `# name:` (unique) and `# uses:`.
2. Write the answer you expect. For a first draft, run the query in the Workbench with **Compare all three** and copy the answer
   DuckDB and SQLite agree on. Check it before you trust it.
3. Run `python -m labukdb_lab.test`. A new test that fails shows under "New failing tests" and does not fail the run.
4. Run with `--update-baseline` to make it part of the bar.

A test that should be in the suite and is not: any bug found by hand, any issue reported against labukDB, and anything the fuzzer
finds.

## In CI

The command needs labukDB built (see the README), Python with `backend/requirements.txt`, and Java 17. A job in labukDB's own
repository could run, after building:

```
python -m labukdb_lab.test --fuzz 200 --json lab-report.json
```

and fail the build on exit code 1. Use a fixed `--seed` in CI so a red build can be repeated locally, and change the seed on purpose
from time to time to cover new ground.

## What this does not cover yet

Stated plainly, so nobody reads more into a green run than it says:

- **The SQL tests are still chosen by people.** 92 tests do not cover all of SQL. The fuzzer widens this, but only over the grammar it
  knows, which is listed above.
- **External suites cannot run yet.** DuckDB's and DataFusion's `.slt` files make their own tables with `CREATE TABLE` and `INSERT`,
  and labukDB in the Lab is read-only over Delta tables. Running them needs a step that turns those statements into Delta tables first.
- **Two engines agreeing is not proof.** The fuzzer's reference is DuckDB and SQLite agreeing, so a mistake both make would be missed.
  The SQL tests' answers are reviewed, but they started the same way.
- **The out-of-memory case cannot be reproduced from outside.** The Lab's memory reading does not see labukDB's decoded-file cache, so
  the million-row probe cannot tell whether the cache was full. It reports "inconclusive" until labukDB reports its cache size.
- **Top-N sorting is not measured.** The Java agent sees an operator's rows in and out, but not whether it sorted everything. This
  needs EXPLAIN ANALYZE (plan v1, Q6) or a counter in labukDB.
- **Speed is judged on one machine.** The benchmark gate catches large slowdowns only. For performance work, compare repeated runs.
