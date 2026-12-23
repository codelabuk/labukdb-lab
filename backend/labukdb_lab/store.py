"""The Lab's own results: issues labukDB showed, check runs and benchmark runs. SQLite's copy of the tables is data/lab/lab.db."""
import sqlite3
from contextlib import contextmanager

from .config import DATA

DB = DATA / "results.db"
SCHEMA = """
create table if not exists engine_issues(id text primary key, name text, sql text, what text, labukdb text, sqlite text, first real, last real, times int);
create table if not exists lab_runs(id integer primary key, at real, size text, build real, results text);
create table if not exists check_runs(id integer primary key, at real, build real, leaked int, results text);
"""


@contextmanager
def connect():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def init():
    with connect() as con:
        con.execute("pragma journal_mode=wal")
        con.executescript(SCHEMA)
        have = {r["name"] for r in con.execute("pragma table_info(check_runs)")}
        for column in ("probes", "gate"):  # added later: the probes' results and the verdict against the baseline
            if column not in have:
                con.execute(f"alter table check_runs add column {column} text")


def rows(con, sql, *args):
    return [dict(r) for r in con.execute(sql, args)]
