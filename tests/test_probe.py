"""Unit tests for the probe's parsing rules (PLAN §4), on fabricated transcripts only.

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

from probe import logs, pricing, projects, report, state


def claude(mid, out, ts="2026-11-16T10:00:00.000Z", session="s1", cwd="/tmp/nowhere", **usage):
    u = {"input_tokens": 10, "output_tokens": out, "cache_read_input_tokens": 1000,
         "cache_creation_input_tokens": 200,
         "cache_creation": {"ephemeral_5m_input_tokens": 50, "ephemeral_1h_input_tokens": 150}}
    u.update(usage)
    return {"type": "assistant", "timestamp": ts, "sessionId": session, "cwd": cwd, "requestId": "req_" + mid,
            "message": {"id": mid, "model": "claude-opus-5-5", "usage": u}}


def codex_file(session, records):
    head = [{"type": "session_meta", "timestamp": "2026-11-16T00:00:00Z",
             "payload": {"id": session, "session_id": session, "cwd": "/tmp/nowhere"}},
            {"type": "turn_context", "timestamp": "2026-11-16T00:00:01Z", "payload": {"model": "gpt-6-astra"}}]
    return head + records


def tur(resp, ts, inp=1000, cached=900, out=50, reasoning=10):
    return {"type": "token_usage_record", "timestamp": ts,
            "payload": {"response_id": resp, "usage": {"input_tokens": inp, "cached_input_tokens": cached,
                                                        "cache_write_input_tokens": 0, "output_tokens": out,
                                                        "reasoning_output_tokens": reasoning}}}


# --- Antigravity: a made-up conversation database in the layout probe/logs.py documents
def _v(n):
    out = bytearray()
    while True:
        b, n = n & 0x7F, n >> 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def pb(*fields):
    """fields: (number, int | bytes | str) pairs, encoded as varint or length-delimited."""
    out = b""
    for f, v in fields:
        if isinstance(v, int):
            out += _v(f << 3) + _v(v)
        else:
            v = v.encode() if isinstance(v, str) else v
            out += _v(f << 3 | 2) + _v(len(v)) + v
    return out


def agy_gen(rid, step, name="gemini-4-neon", inp=1000, out=300, cr=5000, think=120,
            root="root-1", display="Gemini 4 Neon (High)"):
    use = pb((2, inp), (3, out), (5, cr), (6, 24), (7, "resp-" + rid), (9, think), (10, out - think)) if (inp or out or cr) else b""
    kv = [("request_id", rid), ("last_step_index", str(step)), ("root_cascade_id", root), ("cascade_id", "c")]
    gen = [(3, 1532), (4, use), (19, name) if name else (21, display)] + [(20, pb((1, k), (2, v))) for k, v in kv]
    return pb((1, pb(*gen)))


def agy_db(path, gens, steps, uri="file:///tmp/nowhere/proj", wal=False):
    db = sqlite3.connect(path)
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE trajectory_metadata_blob (id text, data blob)")
    db.execute("CREATE TABLE steps (idx integer PRIMARY KEY, metadata blob)")
    db.execute("CREATE TABLE gen_metadata (idx integer PRIMARY KEY, data blob)")
    db.execute("INSERT INTO trajectory_metadata_blob VALUES('main', ?)", (pb((1, pb((1, uri), (2, uri)))),))
    db.executemany("INSERT INTO steps VALUES(?, ?)", [(i, pb((1, pb((1, sec), (2, 250_000_000))))) for i, sec in steps.items()])
    db.executemany("INSERT INTO gen_metadata VALUES(?, ?)", list(enumerate(gens)))
    db.commit()
    return db


class ProbeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "claude").mkdir()
        (self.root / "codex").mkdir()
        self.conn = state.connect(self.root / "state.sqlite")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def write(self, rel, records, born_delay=0.0):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if born_delay:
            time.sleep(born_delay)
        p.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        return p

    def scan(self):
        return logs.scan(self.conn, [self.root / "claude"], [self.root / "codex"])

    def req(self, rid):
        cur = self.conn.execute("SELECT * FROM requests WHERE id=?", (rid,))
        cols = [c[0] for c in cur.description]
        row = cur.fetchone()
        return dict(zip(cols, row)) if row else None

    # --- Claude -------------------------------------------------------------------
    def test_duplicate_lines_count_once(self):
        self.write("claude/p/a.jsonl", [claude("m1", 5), claude("m1", 5), claude("m1", 5)])
        self.scan()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 1)

    def test_largest_output_wins_across_files_and_owner_is_oldest_file(self):
        self.write("claude/p/orig.jsonl", [claude("m1", 7, session="orig")])
        # A resumed transcript replays a mid-stream snapshot (smaller output) under a new session.
        self.write("claude/p/resumed.jsonl", [claude("m1", 3, session="resumed")], born_delay=1.1)
        self.scan()
        r = self.req("c:m1")
        self.assertEqual(r["output"], 7)
        self.assertEqual(r["session"], "orig")

    def test_cache_split_and_cost(self):
        self.write("claude/p/a.jsonl", [claude("m1", 100)])
        self.scan()
        r = self.req("c:m1")
        self.assertEqual((r["cache_write5m"], r["cache_write1h"]), (50, 150))
        expect = (10 * 4 + 100 * 20 + 1000 * 0.20 + 50 * 5 + 150 * 8) / 1e6
        self.assertAlmostEqual(r["cost"], expect, places=12)

    def test_advisor_iteration_counted_separately_under_its_model(self):
        rec = claude("m1", 30, iterations=[
            {"type": "message", "input_tokens": 5, "output_tokens": 10},
            {"type": "advisor_message", "model": "claude-fable-5-1", "input_tokens": 1000, "output_tokens": 99,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
            {"type": "message", "input_tokens": 5, "output_tokens": 20}])
        self.write("claude/p/a.jsonl", [rec])
        self.scan()
        self.assertEqual(self.req("c:m1")["output"], 30)
        adv = self.req("c:m1#advisor_message1")
        self.assertEqual((adv["model"], adv["input"], adv["output"]), ("claude-fable-5-1", 1000, 99))

    def test_fast_mode_model_and_unpriced_cache(self):
        self.write("claude/p/a.jsonl", [claude("m1", 10, speed="fast")])
        self.scan()
        r = self.req("c:m1")
        self.assertEqual(r["model"], "claude-opus-5-5:fast")
        self.assertIsNone(r["cost"])            # fast-mode cache prices are not published

    def test_incremental_read_skips_partial_line(self):
        p = self.root / "claude/p/a.jsonl"
        p.parent.mkdir(parents=True)
        line = json.dumps(claude("m1", 5)) + "\n"
        p.write_text(line + json.dumps(claude("m2", 5))[:40], encoding="utf-8")
        self.scan()
        self.assertIsNotNone(self.req("c:m1"))
        self.assertIsNone(self.req("c:m2"))
        p.write_text(line + json.dumps(claude("m2", 5)) + "\n", encoding="utf-8")
        os.utime(p, None)
        self.scan()
        self.assertIsNotNone(self.req("c:m2"))

    # --- Codex --------------------------------------------------------------------
    def test_codex_input_excludes_cached_and_fork_dedups(self):
        recs = [tur("r1", "2026-11-16T01:00:00Z"), tur("r2", "2026-11-16T01:05:00Z")]
        self.write("codex/a.jsonl", codex_file("t1", recs))
        self.write("codex/fork.jsonl", codex_file("t2", recs[:1] + [tur("r3", "2026-11-16T02:00:00Z")]))
        self.scan()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM requests WHERE agent='codex'").fetchone()[0], 3)
        r = self.req("x:r1")
        self.assertEqual((r["input"], r["cache_read"], r["output"], r["reasoning"], r["model"]),
                         (100, 900, 50, 10, "gpt-6-astra"))

    def test_codex_old_format_uses_last_token_usage_not_totals(self):
        ev = lambda ts, total, last: {"type": "event_msg", "timestamp": ts, "payload": {
            "type": "token_count", "info": {"total_token_usage": {"input_tokens": total, "output_tokens": total},
                                             "last_token_usage": {"input_tokens": last, "output_tokens": 1}}}}
        self.write("codex/old.jsonl", codex_file("t9", [ev("2026-11-16T01:00:00Z", 100, 100),
                                                         ev("2026-11-16T01:01:00Z", 250, 150)]))
        self.scan()
        total = self.conn.execute("SELECT SUM(input) FROM requests WHERE agent='codex'").fetchone()[0]
        self.assertEqual(total, 250)

    # --- report -------------------------------------------------------------------
    def test_report_sessions_count_once_and_rows_by_hour(self):
        self.write("claude/p/a.jsonl", [claude("m1", 5, ts="2026-11-16T10:10:00Z"),
                                        claude("m2", 5, ts="2026-11-16T11:20:00Z")])
        self.scan()
        body = report.usage(self.conn, "A", days=3, now=datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc))
        self.assertEqual([r["hourStart"] for r in body["usage"]["rows"]],
                         ["2026-11-16T10:00:00Z", "2026-11-16T11:00:00Z"])
        self.assertEqual(sum(s["count"] for s in body["usage"]["sessions"]), 1)
        refs = {r["project"] for r in body["usage"]["rows"]}
        self.assertTrue(refs <= set(body["projects"]))
        self.assertNotIn("/tmp", json.dumps(body))         # no paths leave the machine


    # --- Antigravity -------------------------------------------------------------------
    def agy_scan(self):
        return logs.scan(self.conn, [], [], antigravity_roots=[self.root / "agy"])

    def test_antigravity_rows_tokens_model_time_place_and_session(self):
        (self.root / "agy").mkdir()
        t = int(datetime(2026, 11, 30, 1, 2, 3, tzinfo=timezone.utc).timestamp())
        gens = [agy_gen("r-0", 0, name="gemini-4-hydrogen-tiered-xhigh"),
                agy_gen("r-1", 4, name=None),                         # display name only
                agy_gen("r-2", 4, inp=0, out=0, cr=0),                 # a call that never returned
                b"\xff\xff\xff",                                    # not a protobuf
                agy_gen("r-3", 9)]                                     # step 9 is missing: no time
        db = agy_db(self.root / "agy" / "sub-1.db", gens, {0: t, 4: t + 60})
        db.close()
        stats = self.agy_scan()
        self.assertEqual(stats["rows"], 2)
        r = self.req("g:r-0")
        self.assertEqual((r["agent"], r["model"], r["ts"], r["session"], r["cwd"]),
                         ("antigravity", "gemini-4-hydrogen", "2026-11-30T01:02:03.250Z", "root-1", "/tmp/nowhere/proj"))
        self.assertEqual((r["input"], r["output"], r["cache_read"], r["cache_write5m"], r["reasoning"]), (1000, 300, 5000, 0, 120))
        self.assertAlmostEqual(r["cost"], (1000 * 1.5 + 300 * 7.5 + 5000 * 0.075) / 1e6)
        self.assertEqual(self.req("g:r-1")["model"], "gemini-4-neon")
        self.assertIsNone(self.req("g:r-2"))

    def test_antigravity_claude_effort_levels_and_aliases_are_priced(self):
        (self.root / "agy").mkdir()
        t = int(datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc).timestamp())
        names = {"r-0": ("claude-opus-5-5-high", "claude-opus-5-5"),
                 "r-1": ("claude-sonnet-5-5-medium", "claude-sonnet-5-5"),
                 "r-2": ("gemini-pro-orchestrator-neon", "gemini-pro-orchestrator-neon"),
                 "r-3": ("gemini-4-helium", "gemini-4-helium"),
                 "r-4": ("gemini-4-neon-high", "gemini-4-neon-high")}      # only Claude ids lose a suffix
        db = agy_db(self.root / "agy" / "s.db", [agy_gen(rid, 0, name=n) for rid, (n, _) in names.items()], {0: t})
        db.close()
        self.agy_scan()
        for rid, (_, model) in names.items():
            self.assertEqual(self.req("g:" + rid)["model"], model)
        for rid in ("r-0", "r-1", "r-2", "r-3"):
            self.assertIsNotNone(self.req("g:" + rid)["cost"], rid)
        self.assertAlmostEqual(self.req("g:r-2")["cost"], (1000 * 3 + 300 * 15 + 5000 * 0.15) / 1e6)
        self.assertIsNone(self.req("g:r-4")["cost"])

    def test_antigravity_reads_the_log_of_a_live_database_and_leaves_its_folder_alone(self):
        (self.root / "agy").mkdir()
        t = int(datetime(2026, 11, 30, 1, 0, tzinfo=timezone.utc).timestamp())
        db = agy_db(self.root / "agy" / "live.db", [agy_gen("r-0", 0)], {0: t}, wal=True)   # kept open, like agy
        before = sorted(p.name for p in (self.root / "agy").iterdir())
        self.assertIn("live.db-wal", before)
        self.assertEqual(self.agy_scan()["rows"], 1)
        self.assertEqual(self.agy_scan()["read"], 0)                    # unchanged: not read again
        db.execute("INSERT INTO gen_metadata VALUES(1, ?)", (agy_gen("r-1", 0),))
        db.commit()
        self.assertEqual(self.agy_scan()["rows"], 2)                    # whole database again, upserts
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0], 2)
        self.assertEqual(sorted(p.name for p in (self.root / "agy").iterdir()), before)
        db.close()

    def test_antigravity_odd_values_skip_a_row_or_a_file_never_the_scan(self):
        (self.root / "agy").mkdir()
        t = 1_790_000_000
        gens = [agy_gen("ok", 0),
                agy_gen("huge", 0, inp=2 ** 64 - 1),                  # int64 -1 / sentinel
                agy_gen("far", 0, root="r" * 300)]                     # long ids are cut, not refused
        db = agy_db(self.root / "agy" / "a.db", gens, {0: t, 1: 10 ** 15}, uri="file://[x/proj")
        db.executemany("INSERT INTO gen_metadata VALUES(?, ?)", [
            (10, agy_gen("bigidx", "99999999999999999999")),           # overflows SQLite's integer
            (11, agy_gen("time", 1)),                                  # step 1 is far in the future
            (12, "text, not a blob"), (13, 42), (14, agy_gen("idx", "x"))])
        db.execute("INSERT INTO steps VALUES(2, 7)")
        db.execute("INSERT INTO gen_metadata VALUES(15, ?)", (agy_gen("intmeta", 2),))
        db.commit()
        db.close()
        (self.root / "agy" / "notes.db").write_bytes(b"not sqlite at all")
        sqlite3.connect(self.root / "agy" / "other.db").execute("CREATE TABLE x(a)").connection.close()
        warned = []
        stats = {"files": 0, "read": 0, "bytes": 0, "rows": 0}
        logs.scan_antigravity(self.conn, [self.root / "agy"], stats, warn=warned.append)
        ids = {r[0] for r in self.conn.execute("SELECT id FROM requests")}
        self.assertEqual(ids, {"g:ok", "g:far"})
        self.assertIsNone(self.req("g:ok")["cwd"])
        self.assertEqual(len(self.req("g:far")["session"]), 200)
        self.assertEqual(sorted(w.split()[1] for w in warned), ["notes.db", "other.db"])
        stats = {"files": 0, "read": 0, "bytes": 0, "rows": 0}
        logs.scan_antigravity(self.conn, [self.root / "agy"], stats, warn=warned.append)
        self.assertEqual((stats["read"], len(warned)), (0, 2))       # odd files are not copied again

    def test_antigravity_model_ids_are_checked(self):
        gen = logs._pb(logs._pb1(logs._pb(agy_gen("m", 0, name="Some <b>free</b> text")), 1, bytes))
        self.assertEqual(logs._agy_model(gen), "other")

    def test_antigravity_windows_workspace_uri(self):
        (self.root / "agy").mkdir()
        agy_db(self.root / "agy" / "w.db", [agy_gen("r-0", 0)], {0: 1_790_000_000},
               uri="file:///C:/work/My%20Project").close()
        self.agy_scan()
        self.assertEqual(self.req("g:r-0")["cwd"], "C:\\work\\My Project")


class UnitTest(unittest.TestCase):
    def test_deleted_folder_keeps_its_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = state.connect(Path(tmp) / "probe.sqlite")
            self.addCleanup(conn.close)
            gone, there = str(Path(tmp) / "gone"), str(Path(tmp) / "there")
            os.mkdir(there)
            saved = ("p_0123456789ab", "repo", "github.com/o/repo")
            for cwd in (gone, there):                   # both are due for a recheck (checked = 0)
                conn.execute("INSERT INTO projects VALUES(?,?,?,?,0)", (cwd, *saved))
            self.assertEqual(projects.resolve(conn, gone, "A"), saved)
            self.assertEqual(projects.resolve(conn, there, "A")[0], projects.OTHER)     # still rechecked

    def test_normalize_remote(self):
        n = projects.normalize_remote
        self.assertEqual(n("https://user:tok@Example.COM:443/owner/repo.git"), "example.com/owner/repo")
        self.assertEqual(n("git@github.com:owner/repo.git"), "github.com/owner/repo")
        self.assertEqual(n("ssh://git@gitea.example.org:2222/team/app.git"), "gitea.example.org/team/app")
        self.assertEqual(n("git@work-gh:owner/repo", {"work-gh": "github.com"}), "github.com/owner/repo")

    def test_pricing_long_context_and_unknown(self):
        small = {"input": 1000, "output": 0, "cache_read": 0, "cache_write5m": 0, "cache_write1h": 0}
        big = dict(small, input=200_000)
        self.assertAlmostEqual(pricing.cost("claude-haiku-5-5", small), 1000 * 0.10 / 1e6)
        self.assertAlmostEqual(pricing.cost("claude-haiku-5-5", big), 200_000 * 0.50 / 1e6)
        self.assertIsNone(pricing.cost("made-up-model", small))

    def test_base_model(self):
        self.assertEqual(logs._base_model("claude-haiku-4-5-20251001"), "claude-haiku-4-5")
        self.assertEqual(logs._base_model("arn:aws:bedrock:us-east-1:123:inference-profile/x"), "x")
        self.assertEqual(logs._base_model(None), "other")


if __name__ == "__main__":
    unittest.main()
