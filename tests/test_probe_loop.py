"""probe push --every: the resident loop used under launchd KeepAlive (runbook install-probe.md §4)."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from probe import __main__ as cli


class Stop(Exception):
    pass


def fake_sleep(limit):
    calls = []

    def sleep(s):
        calls.append(s)
        if len(calls) >= limit:
            raise Stop
    return sleep, calls


class PushEveryTest(unittest.TestCase):
    def test_each_cycle_runs_a_fresh_push_then_sleeps(self):
        sleep, slept = fake_sleep(2)
        run = mock.Mock(return_value=mock.Mock(returncode=0))
        with self.assertRaises(Stop), mock.patch("sys.stderr"):
            cli.push_every(["push", "--days", "3"], 900, run=run, sleep=sleep)
        self.assertEqual(slept, [900, 900])
        self.assertEqual(run.call_count, 2)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd, [sys.executable, "-m", "probe", "push", "--days", "3"])
        self.assertEqual(run.call_args.kwargs["cwd"], Path(cli.__file__).resolve().parents[1])

    def test_failed_or_unstartable_push_still_waits_the_full_interval(self):
        sleep, slept = fake_sleep(3)
        run = mock.Mock(side_effect=[mock.Mock(returncode=1), OSError("gone"), mock.Mock(returncode=0)])
        with self.assertRaises(Stop), mock.patch("sys.stderr"):
            cli.push_every(["push"], 900, run=run, sleep=sleep)
        self.assertEqual(slept, [900, 900, 900])

    def test_the_log_carries_a_time_per_cycle_and_why_a_push_failed(self):
        sleep, _ = fake_sleep(3)
        run = mock.Mock(side_effect=[mock.Mock(returncode=0), FileNotFoundError(2, "No such file", "x"),
                                     mock.Mock(returncode=4)])
        with self.assertRaises(Stop), mock.patch("sys.stderr") as err, \
                mock.patch.object(cli, "_stamp", return_value="2026-12-08T13:00:00+09:00"), \
                mock.patch.object(cli.sys, "executable", "/nonexistent/python"):
            cli.push_every(["push"], 900, run=run, sleep=sleep)
        log = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertEqual(log.count("--- 2026-12-08T13:00:00+09:00\n"), 3)
        self.assertIn("push could not start: FileNotFoundError (errno 2); missing now: python\n", log)
        self.assertIn("2026-12-08T13:00:00+09:00 push exited 4\n", log)
        self.assertNotIn("push exited 0", log)
        self.assertNotIn("/nonexistent", log)

    def test_the_cycle_time_is_written_before_the_push_starts(self):
        sleep, _ = fake_sleep(1)
        events = []
        run = mock.Mock(side_effect=lambda *a, **k: events.append("run") or mock.Mock(returncode=0))
        with self.assertRaises(Stop), mock.patch("sys.stderr") as err:
            err.write.side_effect = lambda t: events.append("log") if t.startswith("---") else None
            cli.push_every(["push"], 900, run=run, sleep=sleep)
        self.assertEqual(events, ["log", "run"])

    def test_an_unstartable_push_with_both_paths_present_says_nothing_is_missing(self):
        sleep, _ = fake_sleep(1)
        run = mock.Mock(side_effect=PermissionError(13, "denied"))
        with self.assertRaises(Stop), mock.patch("sys.stderr") as err:
            cli.push_every(["push"], 900, run=run, sleep=sleep)
        self.assertIn("PermissionError (errno 13); missing now: nothing\n",
                      "".join(c.args[0] for c in err.write.call_args_list))

    def test_a_log_that_cannot_be_written_never_ends_the_loop(self):
        sleep, slept = fake_sleep(2)
        run = mock.Mock(side_effect=[OSError(5, "io"), mock.Mock(returncode=1)])
        with self.assertRaises(Stop), mock.patch("sys.stderr") as err:
            err.write.side_effect = OSError(28, "No space left on device")
            cli.push_every(["push"], 900, run=run, sleep=sleep)
        self.assertEqual((slept, run.call_count), ([900, 900], 2))

    def test_a_hung_push_is_stopped_after_one_interval_and_the_loop_goes_on(self):
        import subprocess
        sleep, slept = fake_sleep(2)
        run = mock.Mock(side_effect=[subprocess.TimeoutExpired("probe", 900), mock.Mock(returncode=0)])
        with self.assertRaises(Stop), mock.patch("sys.stderr") as err:
            cli.push_every(["push"], 900, run=run, sleep=sleep)
        self.assertEqual(slept, [900, 900])
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.kwargs["timeout"], 900)
        self.assertIn("longer than 900 s", "".join(c.args[0] for c in err.write.call_args_list))

    def test_main_builds_the_child_command_without_the_loop_flag(self):
        with mock.patch.object(cli, "push_every") as pe, mock.patch("sys.stderr"):
            cli.main(["--config", "cfg.toml", "push", "--days", "5", "--every", "900"])
        argv, seconds = pe.call_args.args
        self.assertEqual(seconds, 900)
        self.assertEqual(argv, ["--config", str(Path("cfg.toml").resolve()), "push", "--days", "5"])
        self.assertNotIn("--every", argv)

    def test_main_refuses_a_short_interval_and_a_repeated_rebaseline(self):
        for extra in (["--every", "10"], ["--every", "900", "--rebaseline"]):
            with mock.patch.object(cli, "push_every") as pe, mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                cli.main(["push", *extra])
            pe.assert_not_called()

    def test_each_finished_push_tells_the_alert_whether_the_hub_was_unreachable(self):
        import subprocess
        sleep, _ = fake_sleep(5)
        sleep, _ = fake_sleep(8)
        run = mock.Mock(side_effect=[mock.Mock(returncode=cli.EXIT_UNREACHABLE), mock.Mock(returncode=cli.EXIT_REFUSED),
                                     subprocess.TimeoutExpired("probe", 900), OSError("gone"), mock.Mock(returncode=1),
                                     mock.Mock(returncode=2), mock.Mock(returncode=-9), mock.Mock(returncode=0)])
        alert = mock.Mock()
        with self.assertRaises(Stop), mock.patch("sys.stderr"):
            cli.push_every(["push"], 900, run=run, sleep=sleep, alert=alert)
        # a hung, unstartable or crashed push (1, 2, a signal) says nothing about the hub
        self.assertEqual([c.args[0] for c in alert.outcome.call_args_list], [True, False, False])

    def test_an_alert_that_raises_never_ends_the_loop(self):
        sleep, slept = fake_sleep(2)
        run = mock.Mock(return_value=mock.Mock(returncode=cli.EXIT_UNREACHABLE))
        alert = mock.Mock(); alert.outcome.side_effect = RuntimeError("boom")
        with self.assertRaises(Stop), mock.patch("sys.stderr") as err:
            cli.push_every(["push"], 900, run=run, sleep=sleep, alert=alert)
        self.assertEqual((slept, run.call_count), ([900, 900], 2))
        self.assertIn("alert error: RuntimeError", "".join(c.args[0] for c in err.write.call_args_list))


class HubAlertTest(unittest.TestCase):
    def make(self, after=2, ok=True):
        post = mock.Mock(return_value=ok)
        return cli.HubAlert("https://alerts.example/topic", "dev-x", 900, after=after, post=post), post

    def test_alerts_once_after_enough_misses_then_once_when_back(self):
        a, post = self.make()
        with mock.patch("sys.stderr"):
            a.outcome(True)
            post.assert_not_called()
            a.outcome(True)
            a.outcome(True)
            self.assertEqual(post.call_count, 1)
            url, title, text, prio = post.call_args.args
            self.assertEqual((url, prio), ("https://alerts.example/topic", "high"))
            self.assertIn("unreachable", title)
            self.assertIn("dev-x", text)
            self.assertIn("about 30 min", text)
            a.outcome(False)
            self.assertEqual(post.call_count, 2)
            self.assertIn("again", post.call_args.args[1])
            self.assertIn("about 45 min", post.call_args.args[2])
            a.outcome(False)
            self.assertEqual(post.call_count, 2)

    def test_a_single_miss_says_nothing(self):
        a, post = self.make()
        with mock.patch("sys.stderr"):
            for down in (True, False, True, False):
                a.outcome(down)
        post.assert_not_called()

    def test_an_alert_that_could_not_be_sent_is_tried_again_and_no_all_clear_follows_it(self):
        a, post = self.make(ok=False)
        with mock.patch("sys.stderr"):
            a.outcome(True); a.outcome(True); a.outcome(True)
            self.assertEqual(post.call_count, 2)
            a.outcome(False)
        self.assertEqual(post.call_count, 2)

    def test_an_all_clear_that_could_not_be_sent_is_tried_again(self):
        a, post = self.make()
        with mock.patch("sys.stderr"):
            a.outcome(True); a.outcome(True)
            post.side_effect = [False, True]
            a.outcome(False)
            a.outcome(False)
            a.outcome(False)
        titles = [c.args[1] for c in post.call_args_list]
        self.assertEqual(len(titles), 3)
        self.assertTrue(all("again" in t for t in titles[1:]))
        self.assertIn("about 30 min", post.call_args_list[2].args[2])

    def test_after_is_at_least_one(self):
        a, post = self.make(after=0)
        with mock.patch("sys.stderr"):
            a.outcome(True)
        self.assertEqual(post.call_count, 1)


class HubAlertConfigTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp())

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir)

    def write(self, toml, url=None):
        if url is not None:
            (self.dir / "alert.url").write_text(url + "\n", encoding="utf-8")
        cfg = self.dir / "probe.toml"
        cfg.write_text(toml.replace("DIR", self.dir.as_posix()), encoding="utf-8")
        return str(cfg)

    def test_no_alert_file_configured_means_no_alert(self):
        self.assertIsNone(cli.hub_alert(self.write('machine = "m"\n'), 900))
        self.assertIsNone(cli.hub_alert(None, 900))

    def test_reads_the_url_and_settings(self):
        cfg = self.write('machine = "m"\nhub_alert_url_file = "DIR/alert.url"\nhub_alert_after = 3\n',
                         "https://alerts.example/t")
        a = cli.hub_alert(cfg, 600)
        self.assertEqual((a.url, a.machine, a.seconds, a.after), ("https://alerts.example/t", "m", 600, 3))

    def test_a_missing_or_odd_alert_setting_turns_the_alert_off_without_stopping_the_loop(self):
        cases = [('hub_alert_url_file = "DIR/missing"\n', None),
                 ('hub_alert_url_file = "DIR/alert.url"\n', "not a url"),
                 ('hub_alert_url_file = "DIR/alert.url"\n', "http://alerts.example/plain"),
                 ('hub_alert_url_file = "DIR/alert.url"\nhub_alert_after = "x"\n', "https://alerts.example/t"),
                 ("this is = = not toml", None)]
        for toml, url in cases:
            with self.subTest(toml=toml), mock.patch("sys.stderr") as err:
                self.assertIsNone(cli.hub_alert(self.write(toml, url), 900))
                out = "".join(c.args[0] for c in err.write.call_args_list)
                self.assertIn("hub alert off", out)
                self.assertNotIn("alerts.example", out)

    def test_main_passes_the_alert_to_the_loop(self):
        cfg = self.write('hub_alert_url_file = "DIR/alert.url"\n', "https://alerts.example/t")
        with mock.patch.object(cli, "push_every") as pe:
            cli.main(["--config", cfg, "push", "--every", "900"])
        self.assertIsInstance(pe.call_args.kwargs["alert"], cli.HubAlert)


class PostAlertTest(unittest.TestCase):
    def test_a_failed_post_returns_false_and_does_not_print_the_url(self):
        import urllib.error
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")), \
                mock.patch("sys.stderr") as err:
            self.assertFalse(cli.post_alert("https://alerts.example/secret-topic", "t", "x", "high"))
        out = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("alert not sent", out)
        self.assertNotIn("secret-topic", out)

    def test_posts_text_with_title_and_priority(self):
        resp = mock.MagicMock(); resp.__enter__.return_value.status = 200
        with mock.patch("urllib.request.urlopen", return_value=resp) as op:
            self.assertTrue(cli.post_alert("https://alerts.example/t", "Title", "body", "high"))
        req = op.call_args.args[0]
        self.assertEqual((req.full_url, req.get_method(), req.data), ("https://alerts.example/t", "POST", b"body"))
        self.assertEqual((req.get_header("Priority"), req.get_header("Title"), req.get_header("Tags")),
                         ("high", "Title", "athrBOX"))
        self.assertTrue(req.get_header("Content-type").startswith("text/plain"))


class PushExitCodeTest(unittest.TestCase):
    def test_unreachable_hub_and_a_refusal_have_their_own_exit_codes(self):
        import http.client
        import io
        import urllib.error
        args = mock.Mock(days=1, rebaseline=False)
        cfg = {"hub_token_file": __file__, "hub_url": "https://hub.example"}
        cases = [(urllib.error.URLError("timed out"), cli.EXIT_UNREACHABLE),
                 (TimeoutError(), cli.EXIT_UNREACHABLE),
                 (http.client.RemoteDisconnected("gone"), cli.EXIT_UNREACHABLE),
                 (urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b"no")), cli.EXIT_REFUSED)]
        for exc, want in cases:
            with self.subTest(exc=type(exc).__name__), mock.patch.object(cli, "cmd_scan"), \
                    mock.patch.object(cli, "build_report", return_value={}), \
                    mock.patch("urllib.request.urlopen", side_effect=exc), mock.patch("sys.stderr"), \
                    self.assertRaises(SystemExit) as cm:
                cli.cmd_push(None, cfg, args)
            self.assertEqual(cm.exception.code, want)


class PushPangolinHeadersTest(unittest.TestCase):
    TOKENS = "tok-id-1\ntok-secret-2\n"

    def _push_with(self, cfg, args):
        import io
        import urllib.request
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["req"] = req
            return io.BytesIO(b'{"ok": true}')

        with mock.patch.object(cli, "cmd_scan"), mock.patch.object(cli, "build_report", return_value={}), \
                mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            with tempfile.TemporaryDirectory() as td:
                pfile = Path(td) / "pangolin.tokens"
                pfile.write_text(self.TOKENS, encoding="utf-8")
                cfg = dict(cfg, pangolin_token_file=str(pfile))
                cli.cmd_push(None, cfg, args)
        return captured["req"]

    def test_push_sends_access_token_headers_alongside_bearer(self):
        args = mock.Mock(days=1, rebaseline=False)
        cfg = {"hub_token_file": __file__, "hub_url": "https://ingest.example"}
        req = self._push_with(cfg, args)
        self.assertEqual(req.get_header("P-access-token-id"), "tok-id-1")
        self.assertEqual(req.get_header("P-access-token"), "tok-secret-2")
        self.assertTrue(req.get_header("Authorization").startswith("Bearer "))

    def test_push_without_pangolin_file_sends_only_bearer(self):
        import urllib.request
        import io
        args = mock.Mock(days=1, rebaseline=False)
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["req"] = req
            return io.BytesIO(b'{"ok": true}')

        cfg = {"hub_token_file": __file__, "hub_url": "https://hub.example"}
        with mock.patch.object(cli, "cmd_scan"), mock.patch.object(cli, "build_report", return_value={}), \
                mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
            cli.cmd_push(None, cfg, args)
        self.assertIsNone(captured["req"].get_header("P-access-token-id"))
        self.assertTrue(captured["req"].get_header("Authorization").startswith("Bearer "))

    def test_malformed_pangolin_file_exits_with_an_error(self):
        args = mock.Mock(days=1, rebaseline=False)
        with tempfile.TemporaryDirectory() as td:
            pfile = Path(td) / "pangolin.tokens"
            pfile.write_text("only-one-line\n", encoding="utf-8")
            cfg = {"hub_token_file": __file__, "hub_url": "https://ingest.example",
                   "pangolin_token_file": str(pfile)}
            with mock.patch.object(cli, "cmd_scan"), mock.patch.object(cli, "build_report", return_value={}), \
                    mock.patch("sys.stderr"), self.assertRaises(SystemExit) as cm:
                cli.cmd_push(None, cfg, args)
        self.assertIsInstance(cm.exception.code, str)


if __name__ == "__main__":
    unittest.main()
