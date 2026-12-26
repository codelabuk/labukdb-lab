# labukDB Lab

A test bench for [labukDB](https://github.com/codelabuk/labukDB), my Delta Lake and Iceberg engine. It runs the same SQL on labukDB,
DuckDB and SQLite and shows where labukDB is wrong, slow or missing a feature.

- **Query** labukDB alone, or compare all three engines' answers.
- **Show how it runs:** a graph of the steps labukDB took, with time, rows, files and memory for each, next to DuckDB's plan.
- **Tests:** 92 SQL tests with their answers in `tests/sql`, probes that measure labukDB itself, and a fuzzer that tries random
  queries. Each run is judged against a baseline and fails when anything got worse. See [docs/TESTING.md](docs/TESTING.md).
- **Issues:** every failure the Lab has seen, split into wrong answers, crashes and missing features, plus problems written down by hand.

It started as a tab in [labuk-library](https://github.com/codelabuk/labuk-library), my study app.

## Your tables

The Lab reads any folder of Delta tables, read-only: every subfolder with a `_delta_log` becomes a table you can query, under its folder
name. Put the folder in `lab.json`, which is not committed (copy `lab.example.json`), or in the `LABUKDB_LAB_LIBRARY` variable, and
restart the Lab:

```json
{ "library": "../labuk-library/data/lake" }
```

For labuk-library that gives its seven learning tables, and the benchmark is made from its `page_concepts` and `concepts` tables.
SQLite gets its own copy of each table in `data/lab/lab.db`, made from the Parquet files again whenever the table has a newer version.
Without a folder, only the `sample_*` tables are there and the benchmark is off.

## How it works

- The Lab runs **labukDB's own Arrow Flight server**, the jar labukDB ships (`labukdb-server-app/target/labukdb-server-app.jar`),
  on 127.0.0.1:9448, started with its defaults. Everything the Lab asks goes through labukDB's own actions (`sql`, `memory`), so their
  answers, their error replies and the address the server listens on are tested too. The Lab only reads: it never writes, merges,
  compacts or vacuums.
- `server/` builds only `Watch.java`, a Java agent made with [Byte Buddy](https://bytebuddy.net) and attached to labukDB's server when
  it starts. It wraps every method in labukDB's execution package that returns an Arrow table, and records its time, rows, memory and
  caller, so labukDB needs no change to be drawn as a graph. It adds two actions of its own, `lab.trace` and `lab.error` (the class of
  the exception behind a refused query), and stops labukDB when the Lab exits. It is a stopgap until labukDB has its own
  `EXPLAIN ANALYZE`.
- `backend/` is Python (FastAPI) on 127.0.0.1:8330. labukDB and DuckDB read the same Parquet files with the same 512 MB limit.
  SQLite gets its own copy.
- `frontend/` is the web page (React, Vite).
- `data/` is made on first run: the sample and benchmark tables in `data/lab/` and the results in `data/results.db`. Delete it to start
  again; your library's tables are never copied there or changed.

## Running it

Windows, macOS or Linux (tested on Windows), with Python 3.13 and [uv](https://docs.astral.sh/uv/), Node.js, Java 17 and Maven.

1. In your labukDB checkout, next to this one: `mvn install -DskipTests`. It makes the server jar the Lab runs. If your checkout is
   elsewhere, set `"server_jar"` in `lab.json` (or `LABUKDB_SERVER_JAR`) to that jar.
2. `cd server`, `mvn package`. This builds the Java agent; it only needs running again when `Watch.java` changes.
3. `cd backend`, `uv venv --python 3.13 .venv`, `uv pip install -r requirements.txt`
4. `cd frontend`, `npm install`, `npm run build`
5. `python start.py`. It opens http://127.0.0.1:8330 when it is ready; Ctrl+C stops it.

After changing labukDB, close the Lab, run steps 1 and 2 again, then start it.

To test labukDB from the command line, the way CI would: `cd backend`, then `.venv/Scripts/python -m labukdb_lab.test` (Windows) or
`.venv/bin/python -m labukdb_lab.test`. It exits with 1 when anything is worse than `tests/baseline.json`. To add a test, add a record
to a file in `tests/sql`; [docs/TESTING.md](docs/TESTING.md) explains the format, the pass rules and the fuzzer. Take a line out of
`KNOWN` in `backend/labukdb_lab/lab.py` once labukDB has fixed it.

The Lab also tests each new build by itself: after `mvn install` in labukDB, it restarts labukDB from the new jar, runs the tests and a fuzzing run,
works out the likely cause of each failure (triage), and writes a report to `data/reports/`. This happens while the web Lab is open,
or with `python -m labukdb_lab.test --watch` when it is not.

## Licence

Apache 2.0, see [LICENSE](LICENSE).
