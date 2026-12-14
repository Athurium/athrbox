"""OpenCode: one SQLite database in probe/logs.py and its runtime in probe/local.py, on fabricated data.

    python3 -m unittest discover -s tests
"""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from probe import local, logs, state

# 2026-11-30T01:02:03.250Z, as the milliseconds the CLI stores
T = int(datetime(2026, 11, 30, 1, 2, 3, 250_000, tzinfo=timezone.utc).timestamp() * 1000)


def msg(mid, ts=T, session="ses_1", typ="assistant", model="muse-ember-1.1-free", inp=1000, out=50,
        cr=200, cw=30, think=7, tokens=True, data=None):
    """One session_message row: an assistant message with the JSON the real CLI writes."""
    if data is None:
        d = {"time": {"created": ts}, "agent": "build",
             "model": {"id": model, "providerID": "opencode-go", "variant": "default"},
             "content": [], "cost": 0,
             "tokens": {"input": inp, "output": out, "reasoning": think,
                        "cache": {"read": cr, "write": cw}} if tokens else None}
        data = json.dumps(d)
    return (mid, session, typ, 0, ts, ts, data)


def oc_db(path, messages, sessions=(("ses_1", "/tmp/nowhere/proj"),), wal=False):
    db = sqlite3.connect(path)
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE session_v2 (id text PRIMARY KEY, directory text, "
               "time_created integer, time_updated integer)")
    db.execute("CREATE TABLE session_message (id text PRIMARY KEY, session_id text, type text, "
               "seq integer, time_created integer, time_updated integer, data text)")
    db.executemany("INSERT INTO session_v2 VALUES(?,?,0,0)", sessions)
    db.executemany("INSERT INTO session_message VALUES(?,?,?,?,?,?,?)", messages)
    db.commit()
    return db


class OpenCodeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.conn = state.connect(self.root / "state.sqlite")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def scan(self, path, warn=None):
        stats = {"files": 0, "read": 0, "bytes": 0, "rows": 0}
        logs.scan_opencode(self.conn, path, stats, warn=(warn if warn is not None else []).append)
        return stats

    def req(self, rid):
        cur = self.conn.execute("SELECT * FROM requests WHERE id=?", (rid,))
        row = cur.fetchone()
        return dict(zip([c[0] for c in cur.description], row)) if row else None

    def test_rows_are_the_assistant_messages_that_carry_tokens(self):
        path = self.root / "opencode.db"
        oc_db(path, [msg("m1"),
                     msg("m2", typ="user"),                       # not a model call
                     msg("m3", tokens=False),                     # no tokens object: skipped
                     msg("m4", model="gpt-6-astra", session="ses_gone")]).close()
        self.assertEqual(self.scan(path)["rows"], 2)
        r = self.req("o:m1")
        self.assertEqual((r["agent"], r["model"], r["ts"], r["session"], r["cwd"]),
                         ("opencode", "muse-ember-1.1-free", "2026-11-30T01:02:03.250Z", "ses_1",
                          "/tmp/nowhere/proj"))
        self.assertEqual((r["input"], r["output"], r["cache_read"], r["cache_write5m"],
                          r["cache_write1h"], r["reasoning"]), (1000, 50, 200, 30, 0, 7))
        self.assertIsNone(r["cost"])                                 # muse-ember has no published price
        gone = self.req("o:m4")                                      # its session row is gone
        self.assertIsNone(gone["cwd"])
        self.assertAlmostEqual(gone["cost"], (1000 * 10 + 50 * 50 + 200 * 1.0 + 30 * 12.5) / 1e6)

    def test_unchanged_database_is_not_read_again_and_a_write_is_read_whole(self):
        path = self.root / "opencode.db"
        db = oc_db(path, [msg("m1")], wal=True)                      # kept open, like the CLI
        before = sorted(p.name for p in self.root.iterdir())
        self.assertEqual(self.scan(path)["rows"], 1)
        self.assertEqual(self.scan(path)["read"], 0)                 # unchanged: not copied again
        db.execute("INSERT INTO session_message VALUES(?,?,?,?,?,?,?)", msg("m2"))
        db.commit()
        self.assertEqual(self.scan(path)["rows"], 2)                 # the whole database again, upserted
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 2)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), before)
        db.close()

    def test_odd_rows_skip_the_row_never_the_scan(self):
        path = self.root / "opencode.db"
        oc_db(path, [msg("ok"),
                     msg("bad", data='{"tokens": nope}'),          # not JSON
                     msg("list", data='{"time": {"created": 1}, "tokens": []}'),
                     msg("notime", ts=None),                        # no created time
                     msg("huge", inp=2 ** 64 - 1),                  # corrupt count
                     msg("other", model="Bad Model <x>")]).close()
        self.assertEqual(self.scan(path)["rows"], 2)
        ids = {r[0] for r in self.conn.execute("SELECT id FROM requests")}
        self.assertEqual(ids, {"o:ok", "o:other"})
        self.assertEqual(self.req("o:other")["model"], "other")

    def test_unreadable_file_warns_once_and_is_not_copied_again(self):
        path = self.root / "opencode.db"
        path.write_bytes(b"not sqlite at all")
        warned = []
        stats = self.scan(path, warned)
        self.assertEqual((stats["files"], stats["rows"]), (1, 0))
        self.assertEqual([w.split()[0] for w in warned], ["opencode:"])
        self.scan(path, warned)
        self.assertEqual(len(warned), 1)                             # unchanged: no second warning

    def test_scan_wires_the_database_in_and_missing_file_is_quiet(self):
        path = self.root / "opencode.db"
        oc_db(path, [msg("m1")]).close()
        stats = logs.scan(self.conn, [], [], opencode_db=path)
        self.assertEqual((stats["files"], stats["read"], stats["rows"]), (1, 1, 1))
        stats = logs.scan(self.conn, [], [], opencode_db=self.root / "absent.db")
        self.assertEqual(stats["rows"], 0)                           # no database: nothing to do

    def test_scan_stores_db_and_wal_state_under_its_own_agent(self):
        path = self.root / "opencode.db"
        oc_db(path, [msg("m1")], wal=True).close()
        self.scan(path)
        row = self.conn.execute("SELECT agent, mtime, size FROM files WHERE path=?", (str(path),)).fetchone()
        mtime, size = logs._db_stat(path)[1:]
        self.assertEqual(row, ("opencode", mtime, size))

    def test_the_runtime_looks_at_the_database_not_at_a_roots_glob(self):
        self.assertEqual(local.AGENTS["opencode"], ("opencode", ["opencode", "--version"]))
        self.assertNotIn("opencode", local.ROOTS)                    # else the DB would go to the antigravity scanner
        path = self.root / "opencode.db"
        oc_db(path, []).close()
        old = time.time() - 3600
        os.utime(path, (old, old))
        self.assertEqual(local._recent_db(path, 600), 0)
        wal = Path(str(path) + "-wal")
        wal.write_bytes(b"")
        self.assertEqual(local._recent_db(path, 600), 1)             # the log is written first
        self.assertEqual(local._recent_db(self.root / "absent.db", 600), 0)
        self.assertEqual(local._recent_db("", 600), 0)


if __name__ == "__main__":
    unittest.main()
