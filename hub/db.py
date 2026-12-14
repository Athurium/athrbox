"""The hub's sqlite store. One file inside the deploy volume (default ~/.athrBOX/hub.sqlite)."""
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = "5"   # bump on any change to an existing table; an older database refuses to open (no silent breakage).
                       # A new table (CREATE TABLE IF NOT EXISTS) needs no bump: a live database just gains it.
                       # v5 drops the removed device-list table: a v4 database could keep stale rows of it.

SCHEMA = """
CREATE TABLE IF NOT EXISTS machines (
  id TEXT PRIMARY KEY, token_sha TEXT UNIQUE, role TEXT, os TEXT, label TEXT,
  last_report REAL, probe_version TEXT, rebaseline_until REAL
);
CREATE TABLE IF NOT EXISTS usage (
  machine TEXT, hour TEXT, agent TEXT, model TEXT, project TEXT,
  requests INTEGER, unpriced INTEGER, input INTEGER, output INTEGER, cache_read INTEGER,
  cache_write INTEGER, reasoning INTEGER, cost REAL,
  PRIMARY KEY (machine, hour, agent, model, project)
);
CREATE INDEX IF NOT EXISTS usage_hour ON usage(hour);
CREATE TABLE IF NOT EXISTS sessions (
  machine TEXT, hour TEXT, agent TEXT, project TEXT, count INTEGER,
  PRIMARY KEY (machine, hour, agent, project)
);
-- visibility NULL means "not checked yet" and is treated as private everywhere.
-- owner: the machine a remote-less project belongs to.
CREATE TABLE IF NOT EXISTS projects (
  key TEXT PRIMARY KEY, name TEXT, remote TEXT, visibility TEXT, checked REAL, owner TEXT
);
CREATE TABLE IF NOT EXISTS quota (
  account TEXT, agent TEXT, window TEXT, sampled_at TEXT, used_pct REAL, resets_at TEXT, machine TEXT,
  PRIMARY KEY (account, agent, window, sampled_at)
);
-- Subscription plan per quota account (CONTRACT §1.1 "Plans"). Added without a schema bump, like
-- commit_files. seen: when a probe observed it (epoch); the newest observation wins, not the last report.
CREATE TABLE IF NOT EXISTS plans (account TEXT, agent TEXT, plan TEXT, seen REAL, PRIMARY KEY (account, agent));
CREATE TABLE IF NOT EXISTS runtimes (
  machine TEXT, agent TEXT, version TEXT, processes INTEGER, active INTEGER, reported REAL,
  PRIMARY KEY (machine, agent)
);
CREATE TABLE IF NOT EXISTS jobs (
  machine TEXT, name TEXT, last_run TEXT, last_success TEXT, ok INTEGER, reported REAL,
  PRIMARY KEY (machine, name)
);
-- Commits from every source. One row per (source, hash, machine); machine is '' for github
-- and gitea. The page dedups by hash with priority github > gitea > local (CONTRACT §2.1).
CREATE TABLE IF NOT EXISTS commits (
  source TEXT, hash TEXT, machine TEXT, t TEXT, repo TEXT, remote TEXT, project TEXT, branch TEXT,
  title TEXT, url TEXT, pushed INTEGER, private INTEGER,
  PRIMARY KEY (source, hash, machine)
);
CREATE INDEX IF NOT EXISTS commits_t ON commits(t);
-- Files per commit hash (S17 R09). Added without a schema bump: CREATE TABLE IF NOT EXISTS lets
-- a live database just gain it. n: file count (probe report or GitHub); files: JSON list of
-- {"s": "M|A|R|D", "p": path} from GitHub's single-commit endpoint, at most 50, or NULL;
-- fetched: when GitHub was asked (NULL = not yet). A GitHub list wins over a probe count.
CREATE TABLE IF NOT EXISTS commit_files (hash TEXT PRIMARY KEY, n INTEGER, files TEXT, fetched REAL);
CREATE TABLE IF NOT EXISTS machine_state (machine TEXT PRIMARY KEY, status TEXT, uptime INTEGER, updated REAL);
CREATE TABLE IF NOT EXISTS machine_stats (
  machine TEXT, t TEXT, cpu REAL, mem_used REAL, mem_total REAL, disk_used REAL, disk_total REAL,
  PRIMARY KEY (machine, t)
);
-- One table per source; each source replaces its table after a successful run.
CREATE TABLE IF NOT EXISTS container_stats (machine TEXT, name TEXT, cpu REAL, mem REAL, PRIMARY KEY (machine, name));
CREATE TABLE IF NOT EXISTS container_state (machine TEXT, name TEXT, status TEXT, PRIMARY KEY (machine, name));
CREATE TABLE IF NOT EXISTS monitors (id TEXT PRIMARY KEY, name TEXT, machine TEXT, status TEXT, uptime24 REAL);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS warnings (t REAL, machine TEXT, kind TEXT, detail TEXT);
"""


def _enable_wal(conn, wait=30.0):
    """Switch to WAL, retrying while another opener holds the lock. Changing the journal mode
    needs an exclusive lock and SQLite answers "database is locked" at once instead of waiting
    for the busy timeout, so two processes opening a fresh file together (the container starts
    `collect all` and `serve` at the same moment) would make one of them exit."""
    delay, waited = 0.02, 0.0
    while True:
        try:
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode.lower() == "wal":
                return
            # Losing the race can also show up as the old mode being returned: retry until the deadline.
            if waited >= wait:
                raise sqlite3.OperationalError(f"journal_mode is {mode}, not wal")
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) and "busy" not in str(e) or waited >= wait:
                raise
        time.sleep(delay)
        waited += delay
        delay = min(delay * 2, 0.5)


def connect(path):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    _enable_wal(conn)
    conn.execute("PRAGMA synchronous=NORMAL")
    fresh = not conn.execute("SELECT 1 FROM sqlite_master WHERE name='kv'").fetchone()
    conn.executescript(SCHEMA)
    v = get(conn, "schema_version")
    if fresh or v is None and not conn.execute("SELECT 1 FROM machines").fetchone():
        put(conn, "schema_version", SCHEMA_VERSION)
        conn.commit()
    elif v != SCHEMA_VERSION:
        raise SystemExit(f"hub database schema {v} != {SCHEMA_VERSION}; migrate or start from a new database")
    return conn


def get(conn, k, default=None):
    row = conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row[0] if row else default


def put(conn, k, v):
    conn.execute("INSERT INTO kv(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
