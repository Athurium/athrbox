"""OpenCode Go quota collector against a fake usage endpoint (fabricated data)."""
import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from hub import db, opencode, page

KEY = "oc-test-key-not-real"
NOW = datetime(2026, 12, 21, 6, 0, tzinfo=timezone.utc)
USAGE = {"usage": {"rolling": {"status": "ok", "percent": 30, "resetsAt": "2026-12-21T09:00:00.000Z"},
                   "weekly": {"status": "rate-limited", "percent": 100, "resetsAt": "2026-12-28T00:00:00.000Z"},
                   "monthly": {"status": "ok", "percent": 47, "resetsAt": "2026-12-21T19:27:44.000Z"}}}


class Fake:
    def __init__(self, status=200, body=USAGE):
        self.status, self.body, self.auth = status, body, []
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.auth.append(self.headers.get("Authorization"))
                data = json.dumps(fake.body).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_port}/inference/go/v1/usage"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class OpenCodeGoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "hub.sqlite"))
        self.env = mock.patch.dict(os.environ, {"OPENCODE_GO_KEY": KEY})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.conn.close()
        self.tmp.cleanup()

    def collect(self, fake):
        try:
            return opencode.collect(self.conn, {"opencode_go": {"url": fake.url}}, now=NOW)
        finally:
            fake.close()

    def quota(self):
        return self.conn.execute("SELECT account, agent, window, sampled_at, used_pct, resets_at FROM quota "
                                 "ORDER BY window").fetchall()

    def test_three_meters_become_5h_7d_30d_and_the_plan_is_go(self):
        fake = Fake()
        self.assertEqual(self.collect(fake), {"windows": 3})
        self.assertEqual(fake.auth, ["Bearer " + KEY])
        self.assertEqual(self.quota(), [
            ("a_opencode_go", "opencode", "30d", "2026-12-21T06:00:00Z", 47.0, "2026-12-21T19:27:44Z"),
            ("a_opencode_go", "opencode", "5h", "2026-12-21T06:00:00Z", 30.0, "2026-12-21T09:00:00Z"),
            ("a_opencode_go", "opencode", "7d", "2026-12-21T06:00:00Z", 100.0, "2026-12-28T00:00:00Z")])
        self.assertEqual(self.conn.execute("SELECT account, agent, plan FROM plans").fetchall(),
                         [("a_opencode_go", "opencode", "Go")])

    def test_no_key_is_skipped_without_a_request(self):
        with mock.patch.dict(os.environ, {"OPENCODE_GO_KEY": ""}):
            self.assertEqual(opencode.collect(self.conn, {}), {"skipped": "not configured"})
        self.assertEqual(self.quota(), [])

    def test_unreadable_meters_are_left_out_never_guessed(self):
        body = {"usage": {"rolling": {"percent": "30", "resetsAt": "2026-12-21T09:00:00Z"},
                          "weekly": {"percent": 140, "resetsAt": "2026-12-28T00:00:00Z"},
                          "monthly": {"percent": 47, "resetsAt": "soon"}}}
        with self.assertRaises(ValueError):
            self.collect(Fake(body=body))
        body["usage"]["weekly"]["percent"] = 12
        self.assertEqual(self.collect(Fake(body=body)), {"windows": 1})
        self.assertEqual([r[2] for r in self.quota()], ["7d"])

    def test_an_error_stores_nothing_and_never_shows_the_key(self):
        fake = Fake(status=500, body={"type": "error"})
        out = opencode.run(self.conn, {"opencode_go": {"url": fake.url}})
        fake.close()
        self.assertEqual(out, {"error": "HTTPError 500"})
        self.assertNotIn(KEY, json.dumps(out))
        self.assertEqual(self.quota(), [])

    def test_an_ended_plan_hides_the_quota_until_it_is_back(self):
        def shown():
            p = page.build(self.conn, {})
            return len([q for q in p["quota"] if q["agent"] == "opencode"]), [x["plan"] for x in p["plans"]]
        self.collect(Fake())
        for body in ({"error": {"type": "Blocked"}}, ["x"], {"error": None}):      # a 403 that is not about the plan
            fake = Fake(status=403, body=body)
            self.assertEqual(opencode.run(self.conn, {"opencode_go": {"url": fake.url}}), {"error": "HTTPError 403"})
            fake.close()
        self.assertEqual(shown(), (3, ["Go"]))
        ended = {"type": "error", "error": {"type": "EntitlementError", "message": "OpenCode Go subscription required."}}
        self.assertEqual(self.collect(Fake(status=403, body=ended)), {"skipped": "no Go plan"})
        self.assertEqual(shown(), (0, []))
        self.assertEqual(len(self.quota()), 3)                      # hidden, not deleted
        self.collect(Fake())
        self.assertEqual(shown(), (3, ["Go"]))

    def test_the_page_shows_the_hubs_opencode_account_instead_of_paseos(self):
        self.collect(Fake())
        self.conn.execute("INSERT INTO quota VALUES('a_paseo', 'opencode', '7d', '2026-12-21T05:59:00Z', 0, "
                          "'2026-12-28T00:00:00Z', 'rp-05')")
        self.conn.execute("INSERT INTO quota VALUES('a_claude', 'claude-code', '7d', '2026-12-21T05:59:00Z', 71, "
                          "'2026-12-21T13:00:00Z', 'rp-05')")
        self.conn.execute("INSERT INTO plans VALUES('a_paseo', 'opencode', 'Go', 1)")
        self.conn.commit()
        cfg = {"accounts": {"a_opencode_go": "O"}}
        p = page.build(self.conn, cfg)
        self.assertEqual(sorted({(q["account"], q["agent"]) for q in p["quota"]}),
                         [("O", "opencode"), ("a_claude", "claude-code")])
        self.assertEqual([x["account"] for x in p["plans"] if x["agent"] == "opencode"], ["O"])
        with mock.patch.dict(os.environ, {"OPENCODE_GO_KEY": ""}):    # no key: Paseo's account shows as before
            p = page.build(self.conn, cfg)
        self.assertIn(("a_paseo", "opencode"), {(q["account"], q["agent"]) for q in p["quota"]})


if __name__ == "__main__":
    unittest.main()
