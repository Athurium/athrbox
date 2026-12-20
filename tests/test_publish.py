"""Publisher (S15) against a fake hub and a fake GitHub Git Data API. Fabricated data only."""
import base64
import contextlib
import io
import json
import re
import shutil
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from hub import blake3_py, publish

ROOT = Path(__file__).resolve().parent.parent
RT = ROOT / "tests" / "redteam" / "context"
PRIVATE = json.loads((ROOT / "schema" / "examples" / "page.private.json").read_text(encoding="utf-8"))


class FakeGitHub:
    """Just enough of /repos/{o}/{r}/git/... with in-memory objects."""
    def __init__(self):
        self.objs, self.refs, self.writes, self.n, self.fail = {}, {}, [], 0, None

    def new(self, obj):
        self.n += 1
        sha = f"{self.n:040x}"
        self.objs[sha] = obj
        return sha


def make_handler(gh, page):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj=None):
            body = b"" if obj is None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            p = self.path
            if p == "/page.json":
                return self._send(200, page)
            if not self.headers.get("Authorization", "").startswith("Bearer "):
                return self._send(401)
            rest = p.split("/git/", 1)[1]
            if rest.startswith("ref/heads/"):
                b = rest[len("ref/heads/"):]
                return self._send(200, {"object": {"sha": gh.refs[b]}}) if b in gh.refs else self._send(404)
            kind, sha = rest.split("/", 1)
            obj = gh.objs.get(sha)
            if kind == "commits":
                return self._send(200, {"tree": {"sha": obj["tree"]}})
            if kind == "trees":
                return self._send(200, {"tree": [dict(e, type="blob") for e in obj["tree"]]})
            return self._send(404)

        def _body(self):
            return json.loads(self.rfile.read(int(self.headers["Content-Length"])))

        def do_POST(self):
            rest, body = self.path.split("/git/", 1)[1], self._body()
            gh.writes.append(("POST", rest))
            if gh.fail == rest:
                return self._send(500)
            if rest == "blobs":
                data = base64.b64decode(body["content"])
                sha = publish.git_blob_sha(data)
                gh.objs.setdefault(sha, data)
                return self._send(201, {"sha": sha})
            if rest == "trees":
                return self._send(201, {"sha": gh.new({"tree": body["tree"]})})
            if rest == "commits":
                return self._send(201, {"sha": gh.new(body)})
            if rest == "refs":
                gh.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
                return self._send(201, {})
            return self._send(404)

        def do_PATCH(self):
            rest, body = self.path.split("/git/", 1)[1], self._body()
            gh.writes.append(("PATCH", rest))
            b = rest.removeprefix("refs/heads/")
            if b not in gh.refs or not body.get("force"):
                return self._send(422)
            gh.refs[b] = body["sha"]
            return self._send(200, {})
    return H


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.gh, PRIVATE))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        shutil.copy(RT / "terms.json", d / "terms.json")
        shutil.copy(RT / "public.toml", d / "public.toml")
        (d / "token").write_text("fake-token\n")
        self.env = {"ATHRBOX_PUBLISH_DIR": str(d), "ATHRBOX_PUBLISH_REPO": "o/r",
                    "ATHRBOX_PUBLISH_CNAME": "status.example.org", "ATHRBOX_PUBLISH_SOURCE": self.base + "/page.json"}

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def run_once(self, env=None):
        return publish.run_once(env or self.env, api=self.base)

    def tip_files(self, branch="gh-pages"):
        commit = self.gh.objs[self.gh.refs[branch]]
        return commit, {e["path"]: self.gh.objs[e["sha"]] for e in self.gh.objs[commit["tree"]]["tree"]}

    def test_disabled_without_token(self):
        (Path(self.tmp.name) / "token").unlink()
        self.assertEqual(self.run_once(), "disabled")
        self.assertEqual(self.gh.writes, [])

    def test_first_publish_creates_a_parentless_two_file_commit(self):
        self.assertEqual(self.run_once(), "published")
        commit, files = self.tip_files()
        self.assertEqual(commit["parents"], [])
        self.assertEqual(sorted(files), ["CNAME", "index.html"])
        self.assertEqual(files["CNAME"], b"status.example.org\n")
        self.assertIn(b"<html", files["index.html"][:500].lower())
        self.assertIn(("POST", "refs"), self.gh.writes)

    def test_unchanged_snapshot_writes_nothing_and_changes_force_replace(self):
        self.run_once()
        first = self.gh.refs["gh-pages"]
        self.gh.writes.clear()
        self.assertEqual(self.run_once(), "unchanged")
        self.assertEqual(self.gh.writes, [])
        env = dict(self.env, ATHRBOX_PUBLISH_CNAME="status2.example.org")
        self.assertEqual(self.run_once(env), "published")
        commit, files = self.tip_files()
        self.assertNotEqual(self.gh.refs["gh-pages"], first)
        self.assertEqual(commit["parents"], [])                      # still no history
        self.assertEqual(files["CNAME"], b"status2.example.org\n")
        self.assertIn(("PATCH", "refs/heads/gh-pages"), self.gh.writes)

    def test_gate_rejection_publishes_nothing(self):
        terms = json.loads((RT / "terms.json").read_text(encoding="utf-8"))
        leaked = terms["terms"][0]
        with mock.patch.object(publish, "bundle", lambda pub: f"<!doctype html><html><body>{leaked}</body></html>"):
            with self.assertRaises(publish.PublishError) as cm:
                self.run_once()
        self.assertIn("gate", str(cm.exception))
        self.assertNotIn(leaked, str(cm.exception))
        self.assertEqual(self.gh.writes, [])

    def test_code_word_count_is_logged_once_per_change_and_never_a_name(self):
        """A9b review L3: the publisher logs how many private names are exempt inside web/ code (count only), when there
        are any at start and again only when the count changes."""
        vp = publish._gate_module()
        counts = iter([0, 2, 2, 0])
        class G(vp.Gate):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.code_ok = set(range(1, next(counts) + 1))
        fake = types.SimpleNamespace(Gate=G)
        publish._CODE_WORDS_SEEN[0] = None
        self.addCleanup(publish._CODE_WORDS_SEEN.__setitem__, 0, None)
        lines = []
        with mock.patch.object(publish, "_gate_module", lambda: fake):
            for _ in range(4):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.run_once()
                lines.append(out.getvalue())
        self.assertEqual(lines[0], "")                                   # none at start: silent
        self.assertIn("publish gate: 2 private name(s) not searched inside web/ code", lines[1])
        self.assertEqual(lines[2], "")                                   # unchanged: silent
        self.assertIn("publish gate: 0 private name(s)", lines[3])
        terms = json.loads((RT / "terms.json").read_text(encoding="utf-8"))
        for t in terms["terms"]:
            self.assertNotIn(t.casefold(), "".join(lines).casefold())

    def test_settings_file_is_read(self):
        d = Path(self.tmp.name)
        (d / "settings.toml").write_text(f'repo = "o/r"\ncname = "file.example.org"\nsource = "{self.base}/page.json"\n')
        env = {"ATHRBOX_PUBLISH_DIR": str(d)}
        self.assertEqual(self.run_once(env), "published")
        self.assertEqual(self.tip_files()[1]["CNAME"], b"file.example.org\n")

    def test_failure_midway_leaves_the_branch_untouched(self):
        self.run_once()
        before = self.gh.refs["gh-pages"]
        self.gh.fail = "trees"
        with self.assertRaises(publish.PublishError):
            self.run_once(dict(self.env, ATHRBOX_PUBLISH_CNAME="other.example.org"))
        self.assertEqual(self.gh.refs["gh-pages"], before)
        self.assertNotIn("PATCH", [m for m, _ in self.gh.writes])

    def test_only_the_pages_branch_is_ever_written(self):
        for branch in ("develop", "Main", "gh-pages/../main", "heads/main", "refs/heads/main"):
            with self.assertRaises(publish.PublishError):
                self.run_once(dict(self.env, ATHRBOX_PUBLISH_BRANCH=branch))
        self.assertEqual(self.gh.writes, [])

    def test_logs_never_carry_the_token_or_the_ping_url(self):
        import contextlib
        import io
        d = Path(self.tmp.name)
        (d / "token").write_text("fake-token-SECRET123\n")
        (d / "ping_publish").write_text("not a url with secret-push-token\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(err):
            rc_ok = publish.main([], env=dict(self.env), api=self.base)
            (d / "ping_publish").write_text("http://127.0.0.1:1/push/secret-push-token\n")     # refused port
            rc_bad = publish.main([], env=dict(self.env, ATHRBOX_PUBLISH_BRANCH="develop"), api=self.base)
        out = err.getvalue()
        self.assertEqual((rc_ok, rc_bad), (0, 1), out)
        for secret in ("SECRET123", "secret-push-token"):
            self.assertNotIn(secret, out)
        self.assertIn("ping_publish is not a valid", out)
        self.assertIn("ping publish failed", out)

    def test_refuses_code_branches_and_missing_settings(self):
        for branch in ("main", "master"):
            with self.assertRaises(publish.PublishError):
                self.run_once(dict(self.env, ATHRBOX_PUBLISH_BRANCH=branch))
        with self.assertRaises(publish.PublishError):
            self.run_once({k: v for k, v in self.env.items() if k != "ATHRBOX_PUBLISH_CNAME"})
        self.assertEqual(self.gh.writes, [])

    def test_public_page_as_source_is_refused(self):
        pub = json.loads((ROOT / "schema" / "examples" / "page.public.json").read_text(encoding="utf-8"))
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.gh, pub))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(publish.PublishError):
                self.run_once(dict(self.env, ATHRBOX_PUBLISH_SOURCE=f"http://127.0.0.1:{srv.server_address[1]}/page.json"))
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(self.gh.writes, [])


def _ago(sec):
    from datetime import UTC, datetime
    return datetime.fromtimestamp(datetime.now(UTC).timestamp() - sec, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _page(*machines):
    return {"schema": "athrBOX.page/1", "view": "private",
            "machines": [{"id": f"m{i}", "online": on, "probeLastReport": last} for i, (on, last) in enumerate(machines)]}


class ProbeStaleTest(unittest.TestCase):
    """C9: ping_probes reports machines that are up but whose probe stopped. Fabricated pages, no network."""
    URL = "https://ping.example.org/ping/probe-secret-token"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        (self.d / "ping_probes").write_text(self.URL + "\n")
        self.env = {"ATHRBOX_PUBLISH_DIR": str(self.d)}

    def tearDown(self):
        self.tmp.cleanup()

    def push(self, page, env=None):
        """Run check_probes with the page; returns the list of (status, msg) pushed."""
        calls = []
        with mock.patch.object(publish, "fetch_private", return_value=page), \
                mock.patch.object(publish.urllib.request, "urlopen", side_effect=lambda r, **k: calls.append(r) or mock.MagicMock()):
            publish.check_probes(env or self.env)
        self.assertTrue(all(r.full_url in (self.URL, self.URL + "/fail") for r in calls))
        return [("down" if r.full_url.endswith("/fail") else "up", r.data.decode()) for r in calls]

    def test_stale_and_online_is_down_with_counts_only(self):
        got = self.push(_page((True, _ago(3600)), (True, _ago(60)), (True, None)))
        self.assertEqual(got, [("down", "stale probes: 1 of 2")])

    def test_offline_no_probe_and_fresh_are_not_counted(self):
        got = self.push(_page((False, _ago(10 * 3600)), (True, None), (None, _ago(7200)), (True, _ago(1700))))
        self.assertEqual(got, [("up", "probes ok (3)")])

    def test_unreadable_report_time_counts_as_stale_when_online(self):
        self.assertEqual(self.push(_page((True, "not a time"))), [("down", "stale probes: 1 of 1")])

    def test_no_machines_is_up(self):
        self.assertEqual(self.push(_page()), [("up", "probes ok (0)")])

    def test_threshold_setting(self):
        page = _page((True, _ago(2400)))
        self.assertEqual(self.push(page)[0][0], "down")                                   # default 1800
        self.assertEqual(self.push(page, dict(self.env, ATHRBOX_PUBLISH_PROBESTALE="3600"))[0][0], "up")
        (self.d / "settings.toml").write_text("probeStale = 3600\n")
        self.assertEqual(self.push(page)[0][0], "up")
        lim = publish.probe_stale_limit
        self.assertEqual([lim({}), lim({"probeStale": "60"}), lim({"probeStale": "999999"}),
                          lim({"probeStale": "x"}), lim({"probeStale": "2400"}), lim({"probeStale": "1e999"})],
                         [1800, 900, 86400, 1800, 2400, 1800])

    def test_missing_empty_or_invalid_file_sends_nothing(self):
        import contextlib
        import io
        (self.d / "ping_probes").unlink()
        self.assertEqual(self.push(_page((True, _ago(3600)))), [])
        (self.d / "ping_probes").write_text("\n")
        self.assertEqual(self.push(_page((True, _ago(3600)))), [])
        (self.d / "ping_probes").write_text("ftp://x/probe-secret-token\n")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.push(_page((True, _ago(3600)))), [])
        self.assertIn("ping_probes is not a valid", err.getvalue())
        self.assertNotIn("probe-secret-token", err.getvalue())

    def test_url_with_a_query_is_refused(self):
        """A Kuma-style URL would turn /fail into part of the query, so a failure would count as success."""
        import contextlib
        import io
        (self.d / "ping_probes").write_text(self.URL + "?status=up\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.push(_page((True, _ago(3600)))), [])

    def test_fetch_failure_pushes_nothing(self):
        calls = []
        with mock.patch.object(publish, "fetch_private", side_effect=publish.PublishError("cannot fetch")), \
                mock.patch.object(publish.urllib.request, "urlopen", side_effect=lambda u, **k: calls.append(u)):
            publish.check_probes(self.env)
        self.assertEqual(calls, [])

    def test_runs_when_publishing_is_disabled_and_never_logs_the_url(self):
        import contextlib
        import io
        (self.d / "ping_publish").write_text("https://ping.example.org/ping/publish-secret-token\n")
        calls, out = [], io.StringIO()
        page = _page((True, _ago(3600)))
        with mock.patch.object(publish, "fetch_private", return_value=page), \
                mock.patch.object(publish.urllib.request, "urlopen", side_effect=lambda u, **k: calls.append(u) or mock.MagicMock()), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = publish.main([], env=self.env)                                          # no token: disabled
        self.assertEqual(rc, 0)
        self.assertIn("publish: disabled", out.getvalue())
        self.assertEqual(len(calls), 1)                                                  # ping_probes only
        self.assertEqual(calls[0].full_url, self.URL + "/fail")
        self.assertEqual(calls[0].data, b"stale probes: 1 of 1")

        calls.clear()
        with mock.patch.object(publish, "fetch_private", return_value=page), \
                mock.patch.object(publish.urllib.request, "urlopen", side_effect=OSError(self.URL)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            publish.main([], env=dict(self.env, ATHRBOX_PUBLISH_PROBESTALE="x"))
        self.assertIn("ping probes failed", out.getvalue())
        for secret in ("probe-secret-token", "publish-secret-token"):
            self.assertNotIn(secret, out.getvalue())

    def test_runs_when_publishing_fails(self):
        import contextlib
        import io
        calls = []
        with mock.patch.object(publish, "run_once", side_effect=publish.PublishError("x")), \
                mock.patch.object(publish, "fetch_private", return_value=_page((True, _ago(60)))), \
                mock.patch.object(publish.urllib.request, "urlopen", side_effect=lambda u, **k: calls.append(u) or mock.MagicMock()), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = publish.main([], env=self.env)
        self.assertEqual(rc, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].data, b"probes ok (1)")

    def test_hub_timestamp_format_and_boundary(self):
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        last = (datetime.now(ZoneInfo("Asia/Tokyo")) - timedelta(seconds=3600)).isoformat(timespec="seconds")
        self.assertEqual(self.push(_page((True, last))), [("down", "stale probes: 1 of 1")])
        now = datetime(2026, 11, 17, 11, 0, tzinfo=ZoneInfo("Asia/Tokyo"))
        at = lambda sec: (now - timedelta(seconds=sec)).isoformat(timespec="seconds")
        self.assertEqual(publish.stale_probes(_page((True, at(1800))), now.timestamp(), 1800), (0, 1))   # age == limit
        self.assertEqual(publish.stale_probes(_page((True, at(1801))), now.timestamp(), 1800), (1, 1))

    def test_machines_built_by_hub_page(self):
        """online comes from hub.page: Beszel up + stale probe counts; Beszel down or stale does not."""
        from datetime import datetime, timezone
        from hub import db, page
        now = datetime(2026, 11, 17, 2, 0, tzinfo=timezone.utc)
        t = now.timestamp()
        conn = db.connect(self.d / "hub.sqlite")
        try:
            for m in ("up", "down", "gone", "fresh", "noprobe"):
                conn.execute("INSERT INTO machines(id, role, os, last_report) VALUES(?, 'dev', 'macos', ?)",
                             (m, None if m == "noprobe" else t - (60 if m == "fresh" else 3600)))
            conn.execute("INSERT INTO machine_state VALUES('up', 'up', 3600, ?)", (t - 30,))
            conn.execute("INSERT INTO machine_state VALUES('down', 'down', 3600, ?)", (t - 30,))
            conn.execute("INSERT INTO machine_state VALUES('gone', 'up', 3600, ?)", (t - 2 * 3600,))   # Beszel stale
            conn.execute("INSERT INTO machine_state VALUES('noprobe', 'up', 3600, ?)", (t - 30,))
            built = page.build(conn, {"tz": "Asia/Tokyo"}, now)
        finally:
            conn.close()
        online = {m["id"]: m["online"] for m in built["machines"]}
        self.assertEqual(online, {"up": True, "down": False, "gone": False, "fresh": True, "noprobe": True})
        self.assertEqual(publish.stale_probes(built, t, 1800), (1, 4))

    def test_non_utf8_url_file_is_ignored(self):
        import contextlib
        import io
        (self.d / "ping_probes").write_bytes(b"https://ping.example.org/\xff\xfe\n")
        (self.d / "ping_publish").write_bytes(b"\xff\xfe\n")
        calls = []
        with mock.patch.object(publish, "run_once", side_effect=publish.PublishError("x")), \
                mock.patch.object(publish, "fetch_private", return_value=_page((True, _ago(3600)))), \
                mock.patch.object(publish.urllib.request, "urlopen", side_effect=lambda u, **k: calls.append(u) or mock.MagicMock()), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = publish.main([], env=self.env)                                          # failing branch: no raise
        self.assertEqual((rc, calls), (1, []))

    def test_probe_check_failure_does_not_stop_publishing(self):
        import contextlib
        import io
        (self.d / "token").write_text("fake-token\n")
        out = io.StringIO()
        with mock.patch.object(publish, "run_once", return_value="published") as ro, \
                mock.patch.object(publish, "check_probes", side_effect=RuntimeError("boom")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = publish.main([], env=self.env)
        ro.assert_called_once()
        self.assertEqual(rc, 0)
        self.assertIn("probe check failed (RuntimeError)", out.getvalue())



class Blake3VectorsTest(unittest.TestCase):
    """Official BLAKE3 test vectors (https://github.com/BLAKE3-team/BLAKE3), embedded subset."""
    KEY = b"whats the Elvish word for friend"
    CONTEXT = "BLAKE3 2019-12-27 16:29:52 test vectors context"

    @staticmethod
    def payload(n):
        return bytes(i % 251 for i in range(n))

    def test_regular_vectors(self):
        vectors = [
            (0, "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262"),
            (1, "2d3adedff11b61f14c886e35afa036736dcd87a74d27b5c1510225d0f592e213"),
            (63, "e9bc37a594daad83be9470df7f7b3798297c3d834ce80ba85d6e207627b7db7b"),
            (1024, "42214739f095a406f3fc83deb889744ac00df831c10daa55189b5d121c855af7"),
            (1025, "d00278ae47eb27b34faecf67b4fe263f82d5412916c1ffd97c8cb7fb814b8444"),
            (2048, "e776b6028c7cd22a4d0ba182a8bf62205d2ef576467e838ed6f2529b85fba24a"),
            (102400, "bc3e3d41a1146b069abffad3c0d44860cf664390afce4d9661f7902e7943e085"),
        ]
        for n, expected in vectors:
            with self.subTest(n=n):
                self.assertEqual(blake3_py.blake3(self.payload(n)).hex(), expected)

    def test_keyed_and_derive_key_vectors(self):
        data = self.payload(2048)
        self.assertEqual(blake3_py.blake3(data, key=self.KEY).hex(),
                         "879cf1fa2ea0e79126cb1063617a05b6ad9d0b696d0d757cf053439f60a99dd1")
        self.assertEqual(blake3_py.blake3(data, derive_key_context=self.CONTEXT).hex(),
                         "7b2945cb4fef70885cc5d78a87bf6f6207dd901ff239201351ffac04e1088a23")

    def test_mode_arguments_are_exclusive(self):
        with self.assertRaises(ValueError):
            blake3_py.blake3(b"x", key=self.KEY, derive_key_context=self.CONTEXT)
        with self.assertRaises(ValueError):
            blake3_py.blake3(b"x", key=b"short")


class CloudflareHashTest(unittest.TestCase):
    def test_format_is_blake3_of_base64_plus_extension_truncated_to_32_hex(self):
        data = b"<html>fixture</html>"
        expected = blake3_py.blake3(base64.b64encode(data) + b"html").hex()[:32]
        self.assertEqual(publish.cloudflare_hash("index.html", data), expected)
        self.assertEqual(len(expected), 32)
        self.assertRegex(expected, r"^[0-9a-f]{32}$")

    def test_extension_and_bytes_both_matter(self):
        a = publish.cloudflare_hash("index.html", b"same")
        self.assertNotEqual(a, publish.cloudflare_hash("index.txt", b"same"))
        self.assertNotEqual(a, publish.cloudflare_hash("index.html", b"other"))

    def test_upload_buckets_respect_the_limits(self):
        items = [{"key": str(i), "value": ""} for i in range(publish.CF_MAX_FILES + 1)]
        sizes = [len(b) for b in publish._buckets(items)]
        self.assertEqual(sizes, [publish.CF_MAX_FILES, 1])
        with mock.patch.object(publish, "CF_MAX_BYTES", 100):
            buckets = list(publish._buckets([{"key": str(i), "value": "x" * 20} for i in range(5)]))
        self.assertGreater(len(buckets), 1)
        self.assertEqual(sum(len(b) for b in buckets), 5)


class DriverSettingsTest(unittest.TestCase):
    def test_github_is_the_default(self):
        self.assertEqual(publish.validate_settings({"repo": "o/r", "cname": "x.example.org"}), "github")

    def test_github_still_requires_repo_cname_and_gh_pages(self):
        for cfg in ({}, {"repo": "o/r"}, {"repo": "o/r", "cname": "x", "branch": "main"}):
            with self.subTest(cfg=cfg), self.assertRaises(publish.PublishError):
                publish.validate_settings(cfg)

    def test_cloudflare_requires_account_and_project(self):
        self.assertEqual(publish.validate_settings({"driver": "cloudflare", "account_id": "a", "project": "p"}),
                         "cloudflare")
        for cfg in ({"driver": "cloudflare"},
                    {"driver": "cloudflare", "account_id": "a"},
                    {"driver": "cloudflare", "project": "p"},
                    {"driver": "cloudflare", "account_id": "a/b", "project": "p"},
                    {"driver": "cloudflare", "account_id": "a", "project": "p", "api_token_env": "1BAD"}):
            with self.subTest(cfg=cfg), self.assertRaises(publish.PublishError):
                publish.validate_settings(cfg)

    def test_cloudflare_does_not_need_cname_and_unknown_drivers_are_refused(self):
        self.assertEqual(publish.validate_settings({"driver": "cloudflare", "account_id": "a", "project": "p",
                                                    "cname": "ignored.example.org"}), "cloudflare")
        with self.assertRaises(publish.PublishError):
            publish.validate_settings({"driver": "gitlab"})

    def test_settings_env_overrides_select_the_driver(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {"ATHRBOX_PUBLISH_DIR": tmp.name, "ATHRBOX_PUBLISH_DRIVER": "cloudflare",
               "ATHRBOX_PUBLISH_ACCOUNT_ID": "acc", "ATHRBOX_PUBLISH_PROJECT": "proj",
               "ATHRBOX_PUBLISH_API_TOKEN_ENV": "CF_TOKEN"}
        _, cfg = publish.settings(env)
        self.assertEqual((cfg["driver"], cfg["account_id"], cfg["project"], cfg["api_token_env"]),
                         ("cloudflare", "acc", "proj", "CF_TOKEN"))


class FakeCloudflare:
    """In-memory Cloudflare Pages Direct Upload endpoints, plus the hub's page.json."""
    def __init__(self):
        self.requests = []            # (method, path, Authorization, raw body)
        self.uploads = []             # parsed /pages/assets/upload arrays
        self.upserts = []             # parsed /pages/assets/upsert-hashes objects
        self.deployments = []         # (content-type, raw multipart body)
        self.have = set()             # hashes the stub already stores
        self.jwt = "short-lived-jwt"
        self.fail_deploy = False


def make_cf_handler(cf, page):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj=None):
            body = b"" if obj is None else json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _raw(self):
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def _record(self, method):
            raw = self._raw() if method == "POST" else b""
            cf.requests.append((method, self.path, self.headers.get("Authorization", ""), raw))
            return raw

        def do_GET(self):
            self._record("GET")
            if self.path == "/page.json":
                return self._send(200, page)
            if self.path == "/accounts/acc/pages/projects/proj/upload-token":
                return self._send(200, {"success": True, "result": {"jwt": cf.jwt}})
            return self._send(404)

        def do_POST(self):
            raw = self._record("POST")
            if self.path == "/pages/assets/check-missing":
                body = json.loads(raw)
                missing = [h for h in body["hashes"] if h not in cf.have]
                return self._send(200, {"success": True, "result": missing})
            if self.path == "/pages/assets/upload":
                bucket = json.loads(raw)
                cf.uploads.append(bucket)
                cf.have.update(item["key"] for item in bucket)
                return self._send(200, {"success": True, "result": None})
            if self.path == "/pages/assets/upsert-hashes":
                cf.upserts.append(json.loads(raw))
                return self._send(200, {"success": True, "result": None})
            if self.path == "/accounts/acc/pages/projects/proj/deployments":
                if cf.fail_deploy:
                    return self._send(500)
                cf.deployments.append((self.headers.get("Content-Type", ""), raw))
                return self._send(200, {"success": True, "result": {"url": "https://proj.pages.dev"}})
            return self._send(404)
    return H


def multipart_fields(content_type, body):
    boundary = content_type.split("boundary=", 1)[1].encode()
    out = {}
    for part in body.split(b"--" + boundary):
        part = part.strip(b"\r\n")
        if not part or part == b"--":
            continue
        head, _, value = part.partition(b"\r\n\r\n")
        name = re.search(rb'name="([^"]+)"', head).group(1).decode()
        out[name] = value.rstrip(b"\r\n")
    return out


class CloudflarePublishTest(unittest.TestCase):
    def setUp(self):
        self.cf = FakeCloudflare()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_cf_handler(self.cf, PRIVATE))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        shutil.copy(RT / "terms.json", self.d / "terms.json")
        shutil.copy(RT / "public.toml", self.d / "public.toml")
        self.env = {"ATHRBOX_PUBLISH_DIR": str(self.d), "ATHRBOX_PUBLISH_DRIVER": "cloudflare",
                    "ATHRBOX_PUBLISH_ACCOUNT_ID": "acc", "ATHRBOX_PUBLISH_PROJECT": "proj",
                    "CLOUDFLARE_TOKEN": "account-token", "ATHRBOX_PUBLISH_SOURCE": self.base + "/page.json"}

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.tmp.cleanup()

    def run_once(self, env=None):
        return publish.run_once(env or self.env, api=self.base)

    def paths(self):
        return [(m, p) for m, p, _, _ in self.cf.requests]

    def test_direct_upload_flow_order_auth_manifest_and_payload(self):
        self.assertEqual(self.run_once(), "published")
        self.assertEqual(self.paths(), [
            ("GET", "/page.json"),
            ("GET", "/accounts/acc/pages/projects/proj/upload-token"),
            ("POST", "/pages/assets/check-missing"),
            ("POST", "/pages/assets/upload"),
            ("POST", "/pages/assets/upsert-hashes"),
            ("POST", "/accounts/acc/pages/projects/proj/deployments"),
        ])
        auth = {}
        for method, path, authorization, _ in self.cf.requests:
            if path != "/page.json":
                auth[(method, path)] = authorization
        self.assertEqual(auth[("GET", "/accounts/acc/pages/projects/proj/upload-token")],
                         "Bearer account-token")
        for path in ("/pages/assets/check-missing", "/pages/assets/upload", "/pages/assets/upsert-hashes"):
            self.assertEqual(auth[("POST", path)], f"Bearer {self.cf.jwt}")       # JWT, not the account token
        self.assertEqual(auth[("POST", "/accounts/acc/pages/projects/proj/deployments")],
                         "Bearer account-token")

        raw_index = base64.b64decode(self.cf.uploads[0][0]["value"])
        self.assertIn(b"<html", raw_index[:500].lower())
        digest = publish.cloudflare_hash("index.html", raw_index)
        self.assertEqual(self.cf.uploads[0][0]["key"], digest)
        self.assertEqual(self.cf.uploads[0][0]["metadata"], {"contentType": "text/html"})
        self.assertIs(self.cf.uploads[0][0]["base64"], True)
        self.assertEqual(json.loads(self.cf.requests[2][3]), {"hashes": [digest]})
        self.assertEqual(self.cf.upserts, [{"hashes": [digest]}])

        content_type, body = self.cf.deployments[0]
        self.assertTrue(content_type.startswith("multipart/form-data; boundary="))
        fields = multipart_fields(content_type, body)
        self.assertEqual(json.loads(fields["manifest"]), {"/index.html": digest})
        self.assertNotIn("branch", fields)                                        # production deployment
        self.assertIn(PRIVATE["generatedAt"].encode(), fields["commit_message"])
        self.assertEqual(len(fields["commit_hash"]), 64)

        state = json.loads((self.d / publish.CF_MANIFEST_STATE).read_text(encoding="utf-8"))
        self.assertEqual(state, {"/index.html": digest})

    def test_unchanged_manifest_skips_every_cloudflare_call(self):
        self.assertEqual(self.run_once(), "published")
        before = len(self.cf.requests)
        self.assertEqual(self.run_once(), "unchanged")
        self.assertEqual(len(self.cf.requests), before + 1)                       # only page.json
        self.assertEqual(self.cf.requests[-1][1], "/page.json")
        self.assertEqual(len(self.cf.uploads), 1)

    def test_gate_rejection_happens_before_any_cloudflare_call(self):
        terms = json.loads((RT / "terms.json").read_text(encoding="utf-8"))
        leaked = terms["terms"][0]
        with mock.patch.object(publish, "bundle", lambda pub: f"<html>{leaked}</html>"):
            with self.assertRaises(publish.PublishError):
                self.run_once()
        self.assertEqual(self.paths(), [("GET", "/page.json")])
        self.assertEqual(self.cf.uploads, [])

    def test_disabled_without_the_token_env_variable_touches_nothing(self):
        env = {k: v for k, v in self.env.items() if k != "CLOUDFLARE_TOKEN"}
        self.assertEqual(self.run_once(env), "disabled")
        self.assertEqual(self.cf.requests, [])

    def test_api_token_env_setting_is_honored(self):
        (self.d / "settings.toml").write_text(
            'driver = "cloudflare"\naccount_id = "acc"\nproject = "proj"\n'
            'api_token_env = "CF_TOKEN"\nsource = "%s/page.json"\n' % self.base, encoding="utf-8")
        env = {"ATHRBOX_PUBLISH_DIR": str(self.d), "CF_TOKEN": "account-token",
               "CLOUDFLARE_TOKEN": "wrong-token"}
        self.assertEqual(self.run_once(env), "published")
        self.assertEqual(self.cf.requests[1][2], "Bearer account-token")
        self.assertNotIn("wrong-token", repr(self.cf.requests))

    def test_failed_deployment_leaves_no_state_so_the_next_run_retries(self):
        self.cf.fail_deploy = True
        with self.assertRaises(publish.PublishError):
            self.run_once()
        self.assertFalse((self.d / publish.CF_MANIFEST_STATE).exists())
        self.cf.fail_deploy = False
        self.assertEqual(self.run_once(), "published")

    def test_check_missing_skips_hashes_already_uploaded(self):
        self.run_once()
        first = self.cf.uploads[0][0]["key"]
        before = len(self.cf.requests)
        (self.d / publish.CF_MANIFEST_STATE).unlink()                             # simulate a lost state file
        self.assertEqual(self.run_once(), "published")
        later = [r for r in self.cf.requests[before:] if r[1] == "/pages/assets/check-missing"]
        self.assertEqual(len(later), 1)
        self.assertEqual(json.loads(later[0][3]), {"hashes": [first]})             # asked about the same hash
        self.assertEqual(len(self.cf.uploads), 1)                                 # but did not upload it again
        self.assertEqual(len(self.cf.deployments), 2)                             # the deployment still happened

    def test_gate_rejection_after_a_publish_does_not_destroy_the_state(self):
        self.run_once()
        state = json.loads((self.d / publish.CF_MANIFEST_STATE).read_text(encoding="utf-8"))
        terms = json.loads((RT / "terms.json").read_text(encoding="utf-8"))
        with mock.patch.object(publish, "bundle", lambda pub: f"<html>{terms['terms'][0]}</html>"):
            with self.assertRaises(publish.PublishError):
                self.run_once()
        self.assertEqual(json.loads((self.d / publish.CF_MANIFEST_STATE).read_text(encoding="utf-8")), state)


class CheckConfigTest(unittest.TestCase):

    """--check-config, as scripts/sync_publish.sh --apply runs it in the publisher container."""
    def run_check(self, name, data):
        import subprocess
        import sys
        return subprocess.run([sys.executable, "-m", "hub.publish", "--check-config", name], cwd=ROOT,
                              input=data, capture_output=True)

    def test_answers(self):
        for name, data, line, rc in [("public.toml", b'keywords = ["k"]\n', b"ok", 0),
                                     ("public.toml", b"zz = 1\nyy = 2\n", b"unknown keys: 2", 1),
                                     ("terms.json", b'{"terms": ["x"]}', b"ok", 0),
                                     ("terms.json", b"\xff\xfe", b"rejected", 1),
                                     ("public.toml", b"\xff\xfe not utf-8", b"rejected", 1),
                                     ("settings.toml", b'driver = "github"\nrepo = "o/r"\ncname = "x"\n', b"ok", 0),
                                     ("settings.toml", b'driver = "cloudflare"\naccount_id = "a"\nproject = "p"\n',
                                      b"ok", 0),
                                     ("settings.toml", b'driver = "cloudflare"\n', b"rejected", 1),
                                     ("settings.toml", b'driver = "gitlab"\n', b"rejected", 1),
                                     ("settings.toml", b"zz = 1\nyy = 2\n", b"unknown keys: 2", 1)]:
            with self.subTest(name=name, data=data):
                r = self.run_check(name, data)
                self.assertEqual((r.stdout.strip(), r.returncode), (line, rc))
                self.assertEqual(r.stderr, b"")


if __name__ == "__main__":
    unittest.main()
