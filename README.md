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

- `server/` is a small Java program that runs labukDB as an Arrow Flight server on 127.0.0.1:9448. It is **read-only**: SQL, a traced
  run and a memory reading, nothing that writes, merges, compacts or vacuums.
  `Watch.java` is a Java agent built with [Byte Buddy](https://bytebuddy.net): when labukDB starts, it wraps every method in labukDB's
  execution package that returns an Arrow table, and records its time, rows, memory and caller. So labukDB needs no change to be drawn
  as a graph. It is a stopgap until labukDB has its own `EXPLAIN ANALYZE`.
- `backend/` is Python (FastAPI) on 127.0.0.1:8330. labukDB and DuckDB read the same Parquet files with the same 512 MB limit.
  SQLite gets its own copy.
- `frontend/` is the web page (React, Vite).
- `data/` is made on first run: the sample and benchmark tables in `data/lab/` and the results in `data/results.db`. Delete it to start
  again; your library's tables are never copied there or changed.

## Running it

Windows, macOS or Linux (tested on Windows), with Python 3.13 and [uv](https://docs.astral.sh/uv/), Node.js, Java 17 and Maven.

1. In your labukDB checkout: `mvn install -DskipTests -pl labukdb-flight,labukdb-cli -am`
2. `cd server`, `mvn package`
3. `cd backend`, `uv venv --python 3.13 .venv`, `uv pip install -r requirements.txt`
4. `cd frontend`, `npm install`, `npm run build`
5. `python start.py`. It opens http://127.0.0.1:8330 when it is ready; Ctrl+C stops it.

After changing labukDB, close the Lab, run steps 1 and 2 again, then start it.

To test labukDB from the command line, the way CI would: `cd backend`, then `.venv/Scripts/python -m labukdb_lab.test` (Windows) or
`.venv/bin/python -m labukdb_lab.test`. It exits with 1 when anything is worse than `tests/baseline.json`. To add a test, add a record
to a file in `tests/sql`; [docs/TESTING.md](docs/TESTING.md) explains the format, the pass rules and the fuzzer. Take a line out of
`KNOWN` in `backend/labukdb_lab/lab.py` once labukDB has fixed it.

## Licence

Apache 2.0, see [LICENSE](LICENSE).
