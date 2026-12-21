"""The Paseo quota collector: its protocol against a fake daemon, and the mapping rules (CONTRACT
§1.1 "Paseo quota"). Nothing here talks to a real daemon."""
import base64
import hashlib
import json
import socket
import struct
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path

from probe import paseo

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
NOW = 1_893_456_000                      # 2030-01-01T00:00:00Z
TOKEN = base64.urlsafe_b64encode(b"\x11" * 32).decode()


def zulu(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(epoch))


def epoch(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


class FakeDaemon:
    """A one-shot Paseo daemon on a random port: it upgrades the connection and runs `script`.

    The script reads the client's frames with recv() and answers with send()/raw()/close(); what the
    probe actually sent stays on the daemon for the test to check."""

    def __init__(self, script, unix=None):
        self.script, self.errors = script, []
        self.hellos, self.requests, self.head = [], [], ""
        if unix:                                    # Paseo v0.22's owner socket
            self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.srv.bind(str(unix))
            self.port = 6767
        else:
            self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.srv.bind(("127.0.0.1", 0))
            self.port = None
        self.srv.listen(1)
        self.port = self.port or self.srv.getsockname()[1]
        self.thread = threading.Thread(target=self._run, daemon=True)

    @property
    def url(self):
        return f"ws://127.0.0.1:{self.port}/ws"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.thread.join(timeout=5)
        self.srv.close()

    # -- server side --------------------------------------------------------------------
    def _run(self):
        try:
            conn, _ = self.srv.accept()
        except OSError:
            return
        try:
            self._conn, self._buf = conn, self._handshake(conn)
            self.script(self)
        except Exception as e:                      # a broken script fails the test, it never hangs it
            self.errors.append(e)
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _handshake(self, conn):
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                raise AssertionError("the client closed during the upgrade")
            data += chunk
        head, rest = data.split(b"\r\n\r\n", 1)
        self.head = head.decode("latin-1")
        key = [line.split(":", 1)[1].strip() for line in self.head.split("\r\n")
               if line.lower().startswith("sec-websocket-key:")]
        accept = base64.b64encode(hashlib.sha1((key[0] + GUID).encode()).digest()).decode()
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode("ascii"))
        return rest

    def _take(self, n):
        while len(self._buf) < n:
            chunk = self._conn.recv(65536)
            if not chunk:
                raise EOFError("the client closed")
            self._buf += chunk
        head, self._buf = self._buf[:n], self._buf[n:]
        return head

    def _frame(self, opcode, payload):
        n = len(payload)
        if n < 126:
            head = bytearray([0x80 | opcode, n])
        elif n < 65536:
            head = bytearray([0x80 | opcode, 126]) + struct.pack("!H", n)
        else:
            head = bytearray([0x80 | opcode, 127]) + struct.pack("!Q", n)
        self._conn.sendall(bytes(head) + payload)

    def recv(self):
        """The next JSON message from the probe (a masked text frame)."""
        first, second = self._take(1)[0], self._take(1)[0]
        opcode, length = first & 0x0F, second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._take(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._take(8))[0]
        key = self._take(4) if second & 0x80 else b""
        data = self._take(length)
        if key:
            data = bytes(b ^ key[i % 4] for i, b in enumerate(data))
        if opcode == 0x8:
            raise EOFError("the probe closed")
        return json.loads(data)

    def send(self, obj):
        self._frame(0x1, json.dumps(obj).encode("utf-8"))

    def raw(self, payload):
        self._frame(0x1, payload)

    def close(self):
        self._frame(0x8, b"\x03\xe8")

    def drain(self, timeout=2.0):
        """Wait for the probe to close, so a refusal is observed and not raced by our own close."""
        self._conn.settimeout(timeout)
        try:
            while self._conn.recv(4096):
                pass
        except OSError:
            pass


def status(features, kind="status"):
    return {"type": "session", "message": {"type": kind, "payload": {"status": "running", "features": features}}}


def update(report):
    return {"type": "session", "message": {"type": "usage.list_reports.update",
                                           "payload": {"requestId": "req_athrBOX", "report": report}}}


def response(error=None):
    return {"type": "session", "message": {"type": "usage.list_reports.response",
                                           "payload": {"requestId": "req_athrBOX", "error": error}}}


def report(source, windows, fetched=NOW, plan=None, status_="available", problem=None, account="k1",
           report_id=None):
    body = {"status": status_}
    if status_ == "available":
        body["windows"] = [{"id": wid, "label": "Label", "shortLabel": "l", "usedPct": used,
                            "remainingPct": None if used is None else 100 - used, "resetsAt": reset, "tone": "ok"}
                           for wid, used, reset in windows]
    if plan is not None:
        body["planLabel"] = plan
    if problem is not None:
        body["problem"] = {"kind": problem}
    return {"id": report_id or f"{source}:{account}", "sourceId": source, "sourceLabel": "A Source",
            "account": {"label": "someone@example.org"}, "fetchedAt": zulu(fetched), "report": body}


def happy(reports):
    """A script that answers one usage request with `reports` and the terminator."""
    def script(d):
        d.hellos.append(d.recv())
        d.send(status({"usageSources": True}))
        d.requests.append(d.recv())
        for rep in reports:
            d.send(update(rep))
        d.send(response())
    return script


class PaseoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "local-credential").write_text(TOKEN + "\n", encoding="utf-8")
        self.warnings = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_daemon(self, script, now=NOW, deadline=None):
        with FakeDaemon(script) as d:
            original = paseo.DEADLINE
            if deadline is not None:
                paseo.DEADLINE = deadline
            try:
                out = paseo.collect({"paseo_home": str(self.home), "paseo_url": d.url}, now=now,
                                    warn=self.warnings.append)
            finally:
                paseo.DEADLINE = original
        self.assertFalse(d.errors, d.errors)
        self.assertNotIn(TOKEN, " ".join(self.warnings))
        self.assertNotIn("example.org", json.dumps(out))
        return out, d

    def test_the_collector_is_off_or_absent_without_a_word(self):
        self.assertEqual(paseo.collect({"paseo_home": ""}, now=NOW, warn=self.warnings.append), ([], []))
        self.assertEqual(paseo.collect({"paseo_home": str(self.home / "nope")}, now=NOW,
                                       warn=self.warnings.append), ([], []))
        self.assertEqual(self.warnings, [])

    def test_no_credential_is_one_warning_and_no_connection_attempt(self):
        empty = Path(self.tmp.name) / "installed"
        empty.mkdir()
        self.assertEqual(paseo.collect({"paseo_home": str(empty)}, now=NOW, warn=self.warnings.append), ([], []))
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("credential", self.warnings[0])

    def test_all_four_agents_map_to_the_contract_windows(self):
        reports = [
            report("claude", [("five_hour", 12.5, "2030-01-01T05:00:00Z"), ("weekly", 41, "2030-01-05T00:00:00Z")],
                   plan="Max 20x"),
            report("codex", [("five_hour", 3, "2030-01-01T04:00:00Z"), ("weekly", 61, "2030-01-06T00:00:00Z")]),
            report("opencode-go", [("rolling", 2.5, "2030-01-01T02:00:00Z"), ("weekly", 7, "2030-01-08T00:00:00Z"),
                                   ("monthly", 25.5, "2030-01-21T00:00:00Z")], plan="Go"),
            report("antigravity", [("gemini-5h", 17, "2030-01-01T01:00:00Z"),
                                   ("gemini-weekly", 93, "2030-01-04T00:00:00Z"),
                                   ("3p-weekly", 0, None), ("3p-5h", 0, None)]),
        ]
        (samples, plans), d = self.run_daemon(happy(reports))
        got = {(agent, window) for _a, agent, window, _p, _r, _s in samples}
        self.assertEqual(got, {("claude-code", "5h"), ("claude-code", "7d"), ("codex", "5h"), ("codex", "7d"),
                               ("opencode", "5h"), ("opencode", "7d"), ("opencode", "30d"),
                               ("antigravity", "5h"), ("antigravity", "7d")})
        self.assertEqual((len(samples), len(plans)), (9, 2))
        self.assertIn(("antigravity", "7d", 93.0), {(a, w, p) for _x, a, w, p, _r, _s in samples})
        weekly = [x for x in samples if x[1] == "claude-code" and x[2] == "7d"][0]
        self.assertEqual((weekly[3], weekly[4], weekly[5]), (41.0, epoch("2030-01-05T00:00:00Z"), NOW))
        self.assertEqual(plans[0][3], NOW)                       # seenAt: the daemon's fetch time
        self.assertEqual({p[2] for p in plans}, {"Max 20x", "Go"})
        self.assertEqual(d.requests, [{"type": "session",
                                       "message": {"type": "usage.list_reports.request", "requestId": "req_athrBOX"}}])
        self.assertEqual(d.hellos[0]["clientId"], "cid_athrBOX_probe")
        self.assertEqual(d.hellos[0]["clientType"], "cli")
        self.assertEqual(d.hellos[0]["auth"], {"kind": "localCredential", "token": TOKEN})
        self.assertNotIn("forceRefresh", json.dumps(d.requests))
        self.assertNotIn("agentId", json.dumps(d.requests))
        self.assertIn("Host: localhost:", d.head)

    def owner_daemon(self, script):
        sock = self.home / "owner.sock"
        (self.home / "paseo.pid").write_text(json.dumps({"pid": 1, "listen": "127.0.0.1:6767",
                                                         "ownerEndpoint": str(sock)}), encoding="utf-8")
        return FakeDaemon(script, unix=sock)

    def test_owner_socket_is_used_without_a_credential(self):
        (self.home / "local-credential").unlink()            # v0.22 writes none
        with self.owner_daemon(happy([report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")])])) as d:
            samples, _plans = paseo.collect({"paseo_home": str(self.home)}, now=NOW, warn=self.warnings.append)
        self.assertFalse(d.errors, d.errors)
        self.assertEqual([(a, w) for _x, a, w, _p, _r, _s in samples], [("claude-code", "7d")])
        self.assertNotIn("auth", d.hellos[0])
        self.assertEqual(d.hellos[0]["clientId"], "cid_athrBOX_probe")
        self.assertNotIn("forceRefresh", json.dumps(d.requests))

    def test_owner_socket_wins_over_a_stale_credential(self):
        with self.owner_daemon(happy([])) as d:              # a TCP daemon at paseo_url would not answer
            out = paseo.collect({"paseo_home": str(self.home), "paseo_url": "ws://127.0.0.1:9/ws"},
                                now=NOW, warn=self.warnings.append)
        self.assertEqual(out, ([], []))
        self.assertEqual(len(d.hellos), 1)
        self.assertNotIn("auth", d.hellos[0])
        self.assertNotIn(TOKEN, json.dumps(d.hellos))

    def test_a_dead_owner_socket_is_one_warning(self):
        (self.home / "paseo.pid").write_text(json.dumps({"ownerEndpoint": str(self.home / "gone.sock")}),
                                             encoding="utf-8")
        self.assertEqual(paseo.collect({"paseo_home": str(self.home)}, now=NOW, warn=self.warnings.append),
                         ([], []))
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("cannot reach", self.warnings[0])

    def test_extra_antigravity_accounts_are_antigravity_accounts_of_their_own(self):
        (samples, _plans), _d = self.run_daemon(happy([
            report("antigravity", [("gemini-weekly", 10, "2030-01-04T00:00:00Z")], account="k1"),
            report("antigravity-accounts", [("gemini-weekly", 20, "2030-01-04T00:00:00Z")], account="k2"),
            report("antigravity-accounts", [("gemini-5h", 30, "2030-01-01T01:00:00Z")], account="k3")]))
        self.assertEqual(sorted((a, w, p) for _x, a, w, p, _r, _s in samples),
                         [("antigravity", "5h", 30.0), ("antigravity", "7d", 10.0), ("antigravity", "7d", 20.0)])
        self.assertEqual(len({x[0] for x in samples}), 3)                   # three accounts, not one
        self.assertFalse(any("antigravity-accounts" in w for w in self.warnings), self.warnings)

    def test_unknown_source_is_skipped_and_never_fatal(self):
        (samples, _plans), _d = self.run_daemon(happy([
            report("copilot", [("premium_interactions", 0, "2030-02-01T00:00:00Z")]),
            report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")])]))
        self.assertEqual([(a, w) for _x, a, w, _p, _r, _s in samples], [("claude-code", "7d")])
        self.assertTrue(any("copilot" in w for w in self.warnings), self.warnings)

    def test_unavailable_states_are_an_honest_warning_not_a_sample(self):
        for state, problem in (("unavailable", "expired"), ("unavailable", "rejected"),
                               ("unavailable", "no_quota"), ("error", None), ("not_fetched", None)):
            self.warnings = []
            (samples, plans), _d = self.run_daemon(happy([report("claude", [], status_=state, problem=problem)]))
            self.assertEqual((samples, plans), ([], []), state)
            self.assertTrue(any(state in w and "claude-code" in w for w in self.warnings), self.warnings)
            if problem:
                self.assertTrue(any(problem in w for w in self.warnings), self.warnings)

    def test_a_report_fetched_longer_than_an_hour_ago_is_skipped(self):
        (samples, plans), _d = self.run_daemon(happy([
            report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")], fetched=NOW - 3601, plan="Pro")]))
        self.assertEqual((samples, plans), ([], []))
        self.assertTrue(any("older than an hour" in w for w in self.warnings), self.warnings)
        # exactly one hour old is still a sample
        (fresh, _p), _d = self.run_daemon(happy([
            report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")], fetched=NOW - 3600)]))
        self.assertEqual(len(fresh), 1)

    def test_hello_rejected_is_a_quiet_skip(self):
        def script(d):
            d.recv()
            d.send({"type": "hello.rejected", "reason": "unauthorized", "accepts": ["password"]})
            d.drain()
        (samples, plans), _d = self.run_daemon(script)
        self.assertEqual((samples, plans), ([], []))
        self.assertTrue(any("refused" in w for w in self.warnings), self.warnings)

    def test_a_daemon_without_usage_sources_fails_closed(self):
        for features in ({}, {"usageSources": False}, {"connectedHosts": True}):
            self.warnings = []
            def script(d, features=features):
                d.recv()
                d.send(status(features))
                d.drain()
            (samples, plans), d = self.run_daemon(script)
            self.assertEqual((samples, plans), ([], []), features)
            self.assertEqual(d.requests, [], features)           # never asked: a different API
            self.assertTrue(any("usage sources" in w for w in self.warnings), self.warnings)

    def test_a_server_info_envelope_also_opens_the_way(self):
        def script(d):
            d.recv()
            d.send(status({"usageSources": True}, kind="server_info"))
            d.requests.append(d.recv())
            d.send(update(report("claude", [("weekly", 5, "2030-01-05T00:00:00Z")])))
            d.send(response())
        (samples, _plans), _d = self.run_daemon(script)
        self.assertEqual([w for _a, _g, w, _p, _r, _s in samples], ["7d"])

    def test_an_error_terminator_makes_no_samples(self):
        def script(d):
            d.recv()
            d.send(status({"usageSources": True}))
            d.recv()
            d.send(response(error="Usage is off on this host."))
            d.drain()
        (samples, plans), _d = self.run_daemon(script)
        self.assertEqual((samples, plans), ([], []))
        self.assertTrue(any("could not list" in w for w in self.warnings), self.warnings)
        self.assertNotIn("Usage is off", " ".join(self.warnings))       # the daemon's text is not echoed

    def test_a_silent_daemon_hits_the_deadline(self):
        def script(d):
            d.recv()
            d.send(status({"usageSources": True}))
            d.recv()
            time.sleep(0.8)
        started = time.monotonic()
        (samples, plans), _d = self.run_daemon(script, deadline=0.35)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual((samples, plans), ([], []))
        self.assertTrue(any("skipped" in w for w in self.warnings), self.warnings)

    def test_malformed_frames_and_an_early_close_make_no_samples(self):
        def broken(d):
            d.recv()
            d.send(status({"usageSources": True}))
            d.recv()
            d.raw(b"not json at all")
            d.drain()
        (samples, plans), _d = self.run_daemon(broken)
        self.assertEqual((samples, plans), ([], []))
        self.assertTrue(any("not JSON" in w for w in self.warnings), self.warnings)

        def closed(d):
            d.recv()
            d.send(status({"usageSources": True}))
            d.recv()
            d.send(update(report("claude", [("weekly", 5, "2030-01-05T00:00:00Z")])))
            d.close()
        self.warnings = []
        (samples, plans), _d = self.run_daemon(closed)
        self.assertEqual((samples, plans), ([], []))                     # no terminator: nothing trusted

    def test_a_socket_that_is_not_there_is_one_warning(self):
        self.assertEqual(paseo.collect({"paseo_home": str(self.home), "paseo_url": "ws://127.0.0.1:9/ws"},
                                       now=NOW, warn=self.warnings.append), ([], []))
        self.assertEqual(len(self.warnings), 1)
        self.assertIn("cannot reach", self.warnings[0])

    # -- the account identifier ------------------------------------------------------------
    def fake_json(self, files):
        original = paseo._read_json
        paseo._read_json = lambda path: files.get(str(path), {})
        self.addCleanup(setattr, paseo, "_read_json", original)

    def test_the_daemon_account_becomes_the_tap_login_when_it_is_the_same_login(self):
        self.fake_json({"~/.claude.json": {"oauthAccount": {"accountUuid": "u-1", "organizationUuid": "o-1"}},
                        "~/.codex/auth.json": {"tokens": {"account_id": "acct-1"}}})
        (samples, _plans), _d = self.run_daemon(happy([
            report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")], account="u-1.o-1"),
            report("codex", [("weekly", 41, "2030-01-05T00:00:00Z")], account="acct-1")]))
        self.assertEqual({a for a, _g, _w, _p, _r, _s in samples}, {"u-1", "acct-1"})

    def test_another_login_keeps_the_daemons_own_opaque_id(self):
        self.fake_json({"~/.claude.json": {"oauthAccount": {"accountUuid": "u-1", "organizationUuid": "o-1"}}})
        (samples, _plans), _d = self.run_daemon(happy([
            report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")], account="u-2.o-2")]))
        self.assertEqual({a for a, *_ in samples}, {"claude:u-2.o-2"})
        self.assertNotIn("example.org", json.dumps(samples))

    def test_windows_outside_the_contract_and_unusable_numbers_are_skipped(self):
        (samples, _plans), _d = self.run_daemon(happy([
            report("claude", [("weekly", 41, "2030-01-05T00:00:00Z"),
                              ("weekly_model_fable_pro", 10, "2030-01-05T00:00:00Z"),
                              ("five_hour", None, "2030-01-01T05:00:00Z"),
                              ("weekly", 20, None)])]))
        self.assertEqual([w for _a, _g, w, _p, _r, _s in samples], ["7d"])
        self.assertTrue(any("outside the contract" in w for w in self.warnings), self.warnings)

    def test_percentages_are_kept_inside_a_bar(self):
        (samples, _plans), _d = self.run_daemon(happy([
            report("opencode-go", [("rolling", 140, "2030-01-01T02:00:00Z"),
                                   ("weekly", -3, "2030-01-08T00:00:00Z")])]))
        self.assertEqual(sorted(p for _a, _g, _w, p, _r, _s in samples), [0.0, 100.0])

    def test_a_report_without_an_id_or_fetch_time_is_skipped(self):
        bad = report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")])
        bad["id"] = ""
        bad2 = report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")])
        del bad2["fetchedAt"]
        (samples, plans), _d = self.run_daemon(happy([bad, bad2]))
        self.assertEqual((samples, plans), ([], []))
        self.assertTrue(any("no id or fetch time" in w for w in self.warnings), self.warnings)


class QuotaIntegrationTest(unittest.TestCase):
    """Paseo's samples and plans reach the report through probe/quota.py, beside the taps."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        (self.home / "local-credential").write_text(TOKEN + "\n", encoding="utf-8")
        self.warnings = []

    def tearDown(self):
        self.tmp.cleanup()

    def test_paseo_samples_sit_beside_the_tap_and_the_newer_plan_wins(self):
        from unittest import mock
        from probe import quota
        tap = self.home / "claude.jsonl"
        tap.write_text(json.dumps({"ts": NOW - 100, "sample": {"s": "c1", "r": {
            "seven_day": {"used_percentage": 20, "resets_at": epoch("2030-01-05T00:00:00Z")}}}}) + "\n",
            encoding="utf-8")
        login = {"oauthAccount": {"accountUuid": "u-1", "organizationUuid": "o-1", "planDisplayName": "Pro",
                                  "profileFetchedAt": (NOW - 500) * 1000}}
        read = lambda path: {"~/.claude.json": login}.get(str(path), {})
        reports = [report("claude", [("weekly", 41, "2030-01-05T00:00:00Z")], account="u-1.o-1", plan="Max 20x"),
                   report("opencode-go", [("rolling", 2, "2030-01-01T02:00:00Z"),
                                          ("weekly", 7, "2030-01-08T00:00:00Z"),
                                          ("monthly", 26, "2030-01-21T00:00:00Z")], plan="Go")]
        with FakeDaemon(happy(reports)) as d, mock.patch.object(quota, "_read_json", read), \
                mock.patch.object(paseo, "_read_json", read):
            cfg = {"codex_roots": [], "claude_quota_samples": [str(tap)], "paseo_home": str(self.home),
                   "paseo_url": d.url}
            samples, plans = quota.collect_with_plans(cfg, now=NOW, warn=self.warnings.append)
        self.assertFalse(d.errors, d.errors)
        code = quota.account_code("u-1", "athrBOX")
        claude = [s for s in samples if s["agent"] == "claude-code"]
        self.assertEqual({s["account"] for s in claude}, {code})          # the tap and Paseo share the account
        self.assertEqual(sorted((s["window"], s["usedPct"], s["sampledAt"]) for s in claude),
                         [("7d", 20.0, quota._zulu(NOW - 100)), ("7d", 41.0, quota._zulu(NOW))])  # both, newer last
        self.assertEqual(sorted((s["window"], s["usedPct"]) for s in samples if s["agent"] == "opencode"),
                         [("30d", 26.0), ("5h", 2.0), ("7d", 7.0)])
        plans_by_agent = {p["agent"]: (p["account"], p["plan"], p["seenAt"]) for p in plans}
        self.assertEqual(plans_by_agent["claude-code"], (code, "Max 20x", quota._zulu(NOW)))  # the newer sighting
        self.assertEqual(plans_by_agent["opencode"][1:], ("Go", quota._zulu(NOW)))
        self.assertNotIn("example.org", json.dumps([samples, plans]))


if __name__ == "__main__":
    unittest.main()
