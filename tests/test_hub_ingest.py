"""Hub ingest rules (CONTRACT §1.1) and the HTTP endpoint, on fabricated reports."""
import copy
import gzip
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

from hub import db, ingest, server

NOW = datetime(2026, 11, 17, 2, 0, tzinfo=timezone.utc)


def tok(n):
    return {"input": n, "output": n, "cacheRead": n, "cacheWrite": n, "reasoning": 0}


def report(rows, frm="2026-11-13T00:00:00Z", to="2026-11-17T02:00:00Z", **extra):
    rep = {"schema": "athrBOX.probe/1", "machine": "A", "probeVersion": "0.1.0",
           "usage": {"range": {"from": frm, "to": to},
                     "rows": [{"hourStart": h, "agent": "claude-code", "model": "claude-opus-5-5", "project": "p_x",
                               "requests": n, "unpricedRequests": 0, "tokens": tok(n), "costUsd": n / 100}
                              for h, n in rows],
                     "sessions": [{"hourStart": rows[0][0], "agent": "claude-code", "project": "p_x", "count": 1}] if rows else []},
           "projects": {"p_x": {"name": "demo", "remote": None}}}
    rep.update(extra)
    return rep


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "hub.sqlite")
        self.conn.execute("INSERT INTO machines(id) VALUES('A')")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def hours(self):
        return dict(self.conn.execute("SELECT hour, SUM(requests) FROM usage GROUP BY hour"))

    def test_range_is_replaced_not_added(self):
        ingest.apply(self.conn, "A", report([("2026-11-17T01:00:00Z", 10)]), NOW)
        ingest.apply(self.conn, "A", report([("2026-11-17T01:00:00Z", 12)]), NOW)
        self.assertEqual(self.hours(), {"2026-11-17T01:00:00Z": 12})
        self.assertEqual(self.conn.execute("SELECT SUM(count) FROM sessions").fetchone()[0], 1)

    def test_antigravity_rows_are_accepted_and_unknown_agents_are_not(self):
        rep = report([("2026-11-17T01:00:00Z", 3)])
        for r in rep["usage"]["rows"] + rep["usage"]["sessions"]:
            r["agent"] = "antigravity"
        rep["usage"]["rows"][0]["model"] = "gemini-4-neon"
        ingest.apply(self.conn, "A", rep, NOW)
        self.assertEqual(self.conn.execute("SELECT agent, model, requests FROM usage").fetchall(),
                         [("antigravity", "gemini-4-neon", 3)])
        rep["usage"]["rows"][0]["agent"] = "gemini"
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", rep, NOW)

    def test_quota_windows_are_the_contract_ones(self):
        rep = report([("2026-11-17T01:00:00Z", 1)])
        for window in ("5h", "7d", "30d"):
            rep["quota"] = [{"account": "a_1", "agent": "opencode", "window": window, "usedPct": 4.5,
                             "resetsAt": "2026-11-21T00:00:00Z", "sampledAt": "2026-11-17T01:00:00Z"}]
            ingest.apply(self.conn, "A", rep, NOW)
        self.assertEqual({w for (w,) in self.conn.execute("SELECT window FROM quota")}, {"5h", "7d", "30d"})
        rep["quota"][0]["window"] = "1d"                                   # outside the contract
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", rep, NOW)

    def test_plans_keep_the_newest_observation_and_drop_odd_labels(self):
        rep = report([("2026-11-17T01:00:00Z", 1)])
        rep["plans"] = [{"account": "a_1", "agent": "codex", "plan": "Plus", "seenAt": "2026-11-12T00:00:00Z"},
                        {"account": "a_2", "agent": "claude-code", "plan": "<b>x</b>"}]
        ingest.apply(self.conn, "A", rep, NOW)
        plan = lambda: self.conn.execute("SELECT account, agent, plan FROM plans").fetchall()
        self.assertEqual(plan(), [("a_1", "codex", "Plus")])
        rep["plans"] = [{"account": "a_1", "agent": "codex", "plan": "Pro", "seenAt": "2026-11-16T00:00:00Z"}]
        ingest.apply(self.conn, "A", rep, NOW)
        # another machine reports later but last saw the plan in an older transcript: the newer observation stays
        rep["plans"] = [{"account": "a_1", "agent": "codex", "plan": "Plus", "seenAt": "2026-11-12T00:00:00Z"}]
        ingest.apply(self.conn, "A", rep, NOW + timedelta(minutes=15))
        self.assertEqual(plan(), [("a_1", "codex", "Pro")])
        del rep["plans"]                                                           # omitted: no news, nothing cleared
        ingest.apply(self.conn, "A", rep, NOW + timedelta(minutes=30))
        self.assertEqual(plan(), [("a_1", "codex", "Pro")])
        # no or an odd seenAt (an old probe): now; a seenAt in the future counts as now
        rep["plans"] = [{"account": "a_1", "agent": "codex", "plan": "Team", "seenAt": "2099-01-01T00:00:00Z"}]
        ingest.apply(self.conn, "A", rep, NOW)
        rep["plans"] = [{"account": "a_1", "agent": "codex", "plan": "Plus", "seenAt": "9999-12-31T23:59:59-01:00"}]
        ingest.apply(self.conn, "A", rep, NOW + timedelta(minutes=40))           # out of range: now, not a rejected report
        rep["plans"] = [{"account": "a_1", "agent": "codex", "plan": "Plus", "seenAt": "yesterday"}]
        ingest.apply(self.conn, "A", rep, NOW + timedelta(minutes=45))
        self.assertEqual(plan(), [("a_1", "codex", "Plus")])

    def test_old_hours_do_not_shrink_but_recent_ones_may(self):
        ingest.apply(self.conn, "A", report([("2026-11-13T05:00:00Z", 100), ("2026-11-17T01:00:00Z", 10)]), NOW)
        ingest.apply(self.conn, "A", report([("2026-11-13T05:00:00Z", 40), ("2026-11-17T01:00:00Z", 5)]), NOW)
        self.assertEqual(self.hours(), {"2026-11-13T05:00:00Z": 100, "2026-11-17T01:00:00Z": 5})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM warnings WHERE kind='shrink'").fetchone()[0], 1)

    def test_rebaseline_needs_newer_probe_or_manual_window(self):
        ingest.apply(self.conn, "A", report([("2026-11-13T05:00:00Z", 100)]), NOW)
        r = report([("2026-11-13T05:00:00Z", 40)])
        r["usage"]["rebaseline"] = True
        ingest.apply(self.conn, "A", r, NOW)                      # same probe version: refused
        self.assertEqual(self.hours()["2026-11-13T05:00:00Z"], 100)
        r2 = copy.deepcopy(r)
        r2["probeVersion"] = "0.2.0"
        ingest.apply(self.conn, "A", r2, NOW)                     # newer probe: accepted
        self.assertEqual(self.hours()["2026-11-13T05:00:00Z"], 40)

    def test_rejects_mismatched_machine_undeclared_project_and_bad_hours(self):
        bad = report([("2026-11-17T01:00:00Z", 1)])
        bad["machine"] = "B"
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", bad, NOW)
        bad = report([("2026-11-17T01:00:00Z", 1)], projects={})
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", bad, NOW)
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", report([("2026-11-17T01:30:00Z", 1)]), NOW)
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", report([("2026-11-20T01:00:00Z", 1)]), NOW)
        self.assertEqual(self.hours(), {})                        # nothing half-applied

    def test_git_snapshot_replaces_per_project(self):
        g = lambda hashes: {"git": [{"project": "p_x", "remote": False, "commits": [
            {"t": "2026-11-16T00:00:00Z", "hash": h, "branch": "main", "title": "t", "pushed": False} for h in hashes]}]}
        ingest.apply(self.conn, "A", report([], **g(["a" * 40, "b" * 40])), NOW)
        ingest.apply(self.conn, "A", report([], **g(["c" * 40])), NOW)  # rebased: a, b are gone
        self.assertEqual([r[0] for r in self.conn.execute("SELECT hash FROM commits")], ["c" * 40])


    def test_file_counts_are_optional_and_a_github_list_wins(self):
        """S17 R09: nFiles from a probe lands in commit_files; an old probe without it still works;
        a list fetched from GitHub is not overwritten by a later probe count."""
        g = lambda commits: {"git": [{"project": "p_x", "remote": False, "commits": commits}]}
        c = lambda h, **kw: {"t": "2026-11-16T00:00:00Z", "hash": h, "branch": "main", "title": "t", "pushed": True, **kw}
        ingest.apply(self.conn, "A", report([], **g([c("a" * 40, nFiles=3), c("b" * 40), c("d" * 40, nFiles=0)])), NOW)
        self.assertEqual(dict(self.conn.execute("SELECT hash, n FROM commit_files")), {"a" * 40: 3, "d" * 40: 0})
        self.conn.execute("UPDATE commit_files SET n=9, files='[{\"s\": \"M\", \"p\": \"x.md\"}]', fetched=1 WHERE hash=?", ("a" * 40,))
        ingest.apply(self.conn, "A", report([], **g([c("a" * 40, nFiles=4), c("d" * 40, nFiles=2)])), NOW)
        self.assertEqual(dict(self.conn.execute("SELECT hash, n FROM commit_files")), {"a" * 40: 9, "d" * 40: 2})
        ingest.apply(self.conn, "A", report([], **g([c("a" * 40, nFiles=12)])), NOW)      # larger than the list: raises n
        self.assertEqual(self.conn.execute("SELECT n FROM commit_files WHERE hash=?", ("a" * 40,)).fetchone()[0], 12)
        for bad in (-1, "3", 2.5, True):
            with self.subTest(bad), self.assertRaises(ingest.Rejected):
                ingest.apply(self.conn, "A", report([], **g([c("e" * 40, nFiles=bad)])), NOW)
        ingest.apply(self.conn, "A", report([], **g([c("f" * 40, nFiles=None, files=["a.md"], extra=1)])), NOW)   # unknown keys ignored
        self.assertIsNone(self.conn.execute("SELECT n FROM commit_files WHERE hash=?", ("f" * 40,)).fetchone())



class HardeningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "hub.sqlite")
        self.conn.execute("INSERT INTO machines(id) VALUES('A')")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def bad(self, mutate):
        rep = report([("2026-11-17T01:00:00Z", 3)])
        mutate(rep)
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", rep, NOW)

    def test_hostile_values_are_rejected_not_crashing(self):
        row = lambda rep: rep["usage"]["rows"][0]
        self.bad(lambda r: row(r).__setitem__("requests", 10 ** 30))
        self.bad(lambda r: row(r).__setitem__("requests", -1))
        self.bad(lambda r: row(r).__setitem__("requests", True))
        self.bad(lambda r: row(r).__setitem__("hourStart", 12))
        self.bad(lambda r: row(r).__setitem__("costUsd", float("nan")))
        self.bad(lambda r: row(r).__setitem__("model", {"x": 1}))
        self.bad(lambda r: r["usage"]["range"].__setitem__("from", "2026-11-13T00:30:00Z"))
        self.bad(lambda r: r["usage"]["range"].__setitem__("from", "2026-11-13T00:00:00"))   # no timezone
        self.bad(lambda r: r["usage"]["range"].__setitem__("to", "2099-01-01T00:00:00Z"))
        self.bad(lambda r: r["projects"].__setitem__("p_x", "string"))
        with self.assertRaises(ingest.Rejected):
            ingest.apply(self.conn, "A", [1], NOW)

    def test_duplicate_keys_are_summed(self):
        rep = report([("2026-11-17T01:00:00Z", 3), ("2026-11-17T01:00:00Z", 4)])
        ingest.apply(self.conn, "A", rep, NOW)
        self.assertEqual(self.conn.execute("SELECT requests FROM usage").fetchone()[0], 7)

    def test_project_key_must_match_remote_and_owner(self):
        self.bad(lambda r: r["projects"].__setitem__("p_x", {"name": "x", "remote": "github.com/a/public"}))
        ok = report([])
        key = ingest.project_key("github.com/a/b")
        ok["projects"] = {key: {"name": "b", "remote": "github.com/a/b"}}
        ingest.apply(self.conn, "A", ok, NOW)
        self.conn.execute("INSERT INTO machines(id) VALUES('B')")
        other = report([])
        other["machine"] = "B"
        with self.assertRaises(ingest.Rejected):                 # p_x (remote-less) belongs to A
            ingest.apply(self.conn, "A", report([]), NOW)
            ingest.apply(self.conn, "B", other, NOW)

    def test_gzip_bomb_is_refused(self):
        import zlib
        bomb = gzip.compress(b"0" * (server.MAX_JSON + 10))
        with self.assertRaises(server.TooLarge):
            server.gunzip_bounded(bomb)
        self.assertEqual(server.gunzip_bounded(gzip.compress(b'{"a":1}')), b'{"a":1}')
        with self.assertRaises((ValueError, zlib.error)):
            server.gunzip_bounded(gzip.compress(b"x" * 100)[:20])


class HttpTest(unittest.TestCase):
    def test_token_required_and_gzip_accepted(self):
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(Path(d) / "hub.sqlite")
            conn.execute("INSERT INTO machines(id, token_sha) VALUES('A', ?)", (server.token_sha("secret-a"),))
            conn.commit()
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(server.Hub(conn)))
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            url = f"http://127.0.0.1:{httpd.server_address[1]}/ingest"
            body = gzip.compress(json.dumps(report([("2026-11-17T01:00:00Z", 3)])).encode())

            def post(token):
                req = urllib.request.Request(url, data=body, method="POST", headers={
                    "Authorization": f"Bearer {token}", "Content-Encoding": "gzip"})
                try:
                    with urllib.request.urlopen(req, timeout=10) as r:
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read())

            self.assertEqual(post("wrong")[0], 401)
            code, res = post("secret-a")
            self.assertEqual(code, 200, res)
            self.assertEqual(res["rows"], 1)
            httpd.shutdown()
            httpd.server_close()
            conn.close()


if __name__ == "__main__":
    unittest.main()
