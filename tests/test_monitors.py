"""Monitor collectors against fake Beszel / Uptimepage / Docker APIs (fabricated data)."""
import copy
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from hub import db, monitors

S1, S2, SX = "a" * 15, "b" * 15, "c" * 15
BASE_ROUTES = {
    "/api/collections/users/auth-with-password": {"token": "tk"},
    "/api/collections/systems/records": {"items": [
        {"id": S1, "name": "home-box", "status": "up", "info": {"u": 3600}},
        {"id": S2, "name": "vm-box", "status": "up", "info": {"u": 60}},
        {"id": SX, "name": "unlisted-box", "status": "up", "info": {"u": 1}}], "totalPages": 1},
    "/api/collections/system_stats/records": {"items": [
        {"created": "2026-11-17 01:00:00.000Z", "stats": {"cpu": 12.5, "m": 16, "mu": 8, "d": 500, "du": 100}}],
        "totalPages": 1},
    "/api/collections/container_stats/records": {"items": [{"stats": [{"n": "web", "c": 1.5, "m": 256}]}]},
    "/containers/json": [{"Names": ["/web"], "State": "running"}, {"Names": ["/loop"], "State": "restarting"},
                         {"Id": "0123456789abcdef", "State": "exited"}],
    "/redirect": None,
}


class Fake(BaseHTTPRequestHandler):
    routes = BASE_ROUTES
    seen = []
    fail = set()

    def log_message(self, *a):
        pass

    def address_string(self):
        return "local"

    def _reply(self):
        u = urllib.parse.urlparse(self.path)
        Fake.seen.append((u.path, urllib.parse.parse_qs(u.query)))
        if u.path in Fake.fail:
            self.send_response(500)
            self.end_headers()
            return
        if u.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://198.51.100.1/steal")
            self.end_headers()
            return
        if u.path.startswith("/api/collections/") and "auth-with-password" not in u.path \
                and self.headers.get("Authorization") != "tk":
            self.send_response(401)
            self.end_headers()
            return
        body = Fake.routes.get(u.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            self.rfile.read(n)
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _reply


class MonitorsTest(unittest.TestCase):
    def setUp(self):
        Fake.routes, Fake.seen, Fake.fail = copy.deepcopy(BASE_ROUTES), [], set()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(Path(self.tmp.name) / "hub.sqlite")
        os.environ["FAKE_BESZEL_PW"] = "pw"
        self.cfg = {"beszel": {"url": self.url, "user": "u", "password_env": "FAKE_BESZEL_PW",
                               "map": {"home-box": "C", "vm-box": "V"}},
                    "docker": {"url": self.url, "machine": "V"}}

    def tearDown(self):
        os.environ.pop("FAKE_BESZEL_PW", None)
        self.conn.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()

    def q(self, sql):
        return self.conn.execute(sql).fetchall()

    def test_collect_all(self):
        out = monitors.collect(self.conn, self.cfg)
        self.assertEqual(sorted(out), ["beszel", "docker", "uptimepage"])     # every source still registered
        self.assertEqual(out["beszel"]["unmapped"], 1)
        self.assertEqual(db.get(self.conn, "beszel.unmapped"), "1")
        self.assertEqual(sorted(r[0] for r in self.q("SELECT machine FROM machine_state")), ["C", "V"])
        self.assertEqual(self.q("SELECT cpu, mem_used FROM machine_stats WHERE machine='C'"), [(12.5, 8 * 1024 ** 3)])
        # the same container name on two machines stays two rows
        self.assertEqual(sorted(self.q("SELECT machine, name, mem FROM container_stats")),
                         [("C", "web", 256 * 1024 ** 2), ("V", "web", 256 * 1024 ** 2)])
        self.assertEqual(dict(self.q("SELECT name, status FROM container_state")),
                         {"web": "up", "loop": "down", "0123456789ab": "down"})
        self.assertNotIn("unlisted-box", json.dumps(self.q("SELECT * FROM machine_state")))
        # the Beszel queries really filter what we expect
        stat_q = [q for p, q in Fake.seen if p == "/api/collections/system_stats/records"]
        hist_q = [q for q in stat_q if "type='20m'" in q["filter"][0]]
        now_q = [q for q in stat_q if "type='1m'" in q["filter"][0]]
        self.assertEqual(len(hist_q) + len(now_q), len(stat_q))       # nothing but 20m history and 1m "now"
        self.assertTrue(all("created>'" in q["filter"][0] for q in stat_q))
        self.assertEqual(len(now_q), 2)                                # one latest-1m query per mapped system
        self.assertTrue(all(q["sort"] == ["-created"] and q["perPage"] == ["1"] for q in now_q))
        cur = json.loads(db.get(self.conn, "beszel.now"))
        self.assertEqual(sorted(cur), ["C", "V"])
        self.assertEqual((cur["C"]["cpu"], cur["C"]["mu"], cur["C"]["m"]), (12.5, 8 * 1024 ** 3, 16 * 1024 ** 3))
        self.assertEqual(cur["C"]["t"], "2026-11-17T01:00:00Z")
        cont_q = [q for p, q in Fake.seen if p == "/api/collections/container_stats/records"]
        self.assertTrue(all("type='1m'" in q["filter"][0] and "created>'" in q["filter"][0] for q in cont_q))
        self.assertNotIn(SX, json.dumps(stat_q))                      # unmapped system never queried

    def test_disappeared_things_are_removed(self):
        monitors.collect(self.conn, self.cfg)
        Fake.routes["/containers/json"] = [{"Names": ["/web"], "State": "running"}]
        Fake.routes["/api/collections/systems/records"]["items"] = Fake.routes["/api/collections/systems/records"]["items"][:1]
        monitors.collect(self.conn, self.cfg)
        self.assertEqual([r[0] for r in self.q("SELECT name FROM monitors")], [])   # none configured
        self.assertEqual([r[0] for r in self.q("SELECT name FROM container_state")], ["web"])
        self.assertEqual([r[0] for r in self.q("SELECT machine FROM machine_state")], ["C"])

    def test_renamed_docker_machine_leaves_no_rows_behind(self):
        monitors.collect(self.conn, self.cfg)
        self.cfg["docker"]["machine"] = "D"
        monitors.collect(self.conn, self.cfg)
        self.assertEqual({r[0] for r in self.q("SELECT machine FROM container_state")}, {"D"})

    def test_one_failing_source_keeps_its_old_data_and_does_not_stop_others(self):
        monitors.collect(self.conn, self.cfg)
        Fake.fail = {"/api/collections/system_stats/records"}
        Fake.routes["/containers/json"] = [{"Names": ["/new"], "State": "running"}]
        out = monitors.collect(self.conn, self.cfg)
        self.assertIn("error", out["beszel"])
        self.assertNotIn("FAKE", json.dumps(out))                    # no credentials or env names in output
        self.assertEqual(len(self.q("SELECT * FROM machine_state")), 2)   # Beszel data kept, not half-written
        self.assertEqual([r[0] for r in self.q("SELECT name FROM container_state")], ["new"])  # Docker still ran

    def test_uptimepage(self):
        ids = [f"{n}0000000-0000-0000-0000-000000000000" for n in range(1, 6)]
        item = lambda i, kind="http", on=True: {"id": ids[i], "name": f"m{i}", "enabled": on, "check": {"type": kind}}
        Fake.routes["/api/v1/targets"] = {"items": [item(0), item(1), item(2, "heartbeat"), item(3, on=False),
                                                    item(4)], "has_more": False}
        for i, results in enumerate((["up"], ["error"], [], None, ["degraded"])):
            if results is None:
                continue
            Fake.routes[f"/api/v1/targets/{ids[i]}/results"] = {"items": [{"status": s} for s in results]}
            Fake.routes[f"/api/v1/targets/{ids[i]}/uptime"] = {"uptime_pct": None if not results else 99.927}
        cfg = {"uptimepage": {"url": self.url, "token_env": "FAKE_BESZEL_PW", "machine": "V"}}
        self.assertEqual(monitors.uptimepage(self.conn, cfg), {"monitors": 5})
        got = [tuple(r)[1:] for r in self.q("SELECT * FROM monitors ORDER BY name")]
        self.assertEqual(got, [("m0", "V", "up", 99.93), ("m1", "V", "down", 99.93), ("m2", "V", "pending", None),
                               ("m3", "V", "paused", None), ("m4", "V", "unknown", 99.93)])
        Fake.fail = {"/api/v1/targets"}                       # a failing run keeps the old rows
        self.assertIn("error", monitors.collect(self.conn, cfg)["uptimepage"])
        self.assertEqual(len(self.q("SELECT * FROM monitors")), 5)
        self.assertEqual(monitors.uptimepage(self.conn, {}), {"skipped": "not configured"})

    def test_redirects_are_not_followed(self):
        with self.assertRaises(Exception):
            monitors._get(self.url + "/redirect", {"Authorization": "tk"})


if __name__ == "__main__":
    unittest.main()
