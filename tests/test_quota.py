"""Quota sampling rules on fabricated samples."""
import json
import tempfile
import unittest
from pathlib import Path

from probe import quota


class QuotaTest(unittest.TestCase):
    def test_stale_lower_sample_does_not_lower_the_window(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            rows = [(100, 6), (200, 3), (300, 6), (400, 7)]            # an idle session reports 3% late
            p.write_text("".join(json.dumps({"ts": t, "sample": {"s": "x", "r": {
                "seven_day": {"used_percentage": v, "resets_at": 999_999}}}}) + "\n" for t, v in rows))
            out = quota.claude_samples([p], since=0)
            self.assertEqual([x[2] for x in out], [6.0, 7.0])
            self.assertTrue(all(x[1] == "7d" for x in out))

    def test_new_window_starts_fresh(self):
        s = [(1, "5h", 80.0, 1000.0), (2, "5h", 5.0, 20000.0)]
        self.assertEqual([x[2] for x in quota._envelope(s)], [80.0, 5.0])

    # --- a reset inside a window: usage falls, the reset time stays ---------------------------------

    R = 999_999.0

    def env(self, rows):
        return [(x[0], x[2]) for x in quota._envelope([(t, "7d", float(v), self.R, *sid) for t, v, *sid in rows])]

    def test_low_news_that_lasts_is_a_reset(self):
        # a shows the fall and a minute later still reports low; b (idle) repeats the old value and is not read
        rows = [(100, 97, "a"), (110, 98, "b"), (120, 99, "a"), (200, 0, "a"), (210, 98, "b"), (300, 1, "a"),
                (330, 2, "c"), (340, 2, "b"), (350, 3, "b"), (360, 2, "a")]
        self.assertEqual(self.env(rows), [(100, 97.0), (110, 98.0), (120, 99.0), (210, 99.0), (300, 1.0), (340, 2.0),
                                          (350, 3.0), (360, 3.0)])

    def test_waking_session_showing_an_old_number_for_a_second_is_not_a_reset(self):
        # seen in real samples: c wakes on 11 while the account is at 18 and reports 18 a second later;
        # two sessions doing it at once make two low values in a row, still within the minute
        rows = [(100, 12, "c"), (110, 13, "d"), (200, 18, "a"), (210, 17, "a"), (220, 18, "a"),
                (1000, 11, "c"), (1001, 10, "d"), (1002, 18, "c"), (1003, 18, "d"), (1100, 19, "a")]
        self.assertEqual(self.env(rows), [(100, 12.0), (110, 13.0), (200, 18.0), (1100, 19.0)])

    def test_doubt_belongs_to_the_session_that_raised_it(self):
        # b showed a low number once and went quiet; hours later c wakes on an old number and corrects it.
        # Two low values from two sessions, any time apart, are not a reset.
        rows = [(0, 18, "a"), (5, 18, "b"), (6, 18, "c"), (100, 11, "b"), (7200, 12, "c"), (7201, 18, "c"), (7300, 19, "c")]
        self.assertEqual(self.env(rows), [(0, 18.0), (7300, 19.0)])

    def test_after_a_reset_a_session_from_before_it_must_last_to_be_believed(self):
        # o was last heard before the reset. Its high news is an old number (it corrects it a second later);
        # n, also from before, really reports a higher value twice, a minute apart
        rows = [(10, 99, "a"), (11, 99, "o"), (12, 90, "n"), (20, 0, "a"), (80, 1, "a"), (200, 97, "o"), (201, 1, "o"),
                (300, 30, "n"), (400, 31, "n"), (500, 32, "a")]
        self.assertEqual(self.env(rows), [(10, 99.0), (20, 99.0), (80, 1.0), (400, 31.0), (500, 32.0)])

    def test_low_values_seconds_apart_are_not_a_reset(self):
        # one session showing two old numbers within the minute, then the current one
        rows = [(100, 18, "a"), (110, 17, "c"), (1000, 11, "c"), (1005, 10, "c"), (1010, 18, "c"), (1100, 19, "a")]
        self.assertEqual(self.env(rows), [(100, 18.0), (1100, 19.0)])

    def test_after_a_reset_a_session_joins_the_new_run_with_news_near_it(self):
        # o comes from before the reset; once it has reported a value near the new maximum it is believed at once
        rows = [(10, 99, "a"), (11, 99, "o"), (20, 0, "a"), (80, 1, "a"), (200, 2, "o"), (300, 40, "o")]
        self.assertEqual(self.env(rows), [(10, 99.0), (20, 99.0), (80, 1.0), (200, 2.0), (300, 40.0)])

    def test_news_near_the_maximum_ends_the_doubt(self):
        # a low value, then news at the maximum, then a low value more than a minute after the first: no reset
        rows = [(100, 50, "a"), (110, 49, "b"), (200, 30, "b"), (230, 51, "a"), (300, 29, "b"), (310, 52, "a")]
        self.assertEqual(self.env(rows), [(100, 50.0), (230, 51.0), (310, 52.0)])

    def test_new_session_after_the_reset_is_followed_however_late_the_old_one_wakes(self):
        # the usual case: the user resets and starts a new session; its first number is not news, the next two are
        rows = [(100, 99, "a"), (1000, 1, "c"), (3000, 10, "c"), (5000, 20, "c"), (5100, 20, "a"), (6000, 30, "c"), (9000, 45, "c")]
        self.assertEqual(self.env(rows), [(100, 99.0), (3000, 99.0), (5000, 20.0), (6000, 30.0), (9000, 45.0)])

    def test_idle_session_with_news_after_the_reset_counts(self):
        # b sat at 50 while the account went to 99; after the reset it reports 48: below 99, though not below its own 50
        rows = [(10, 50, "b"), (20, 99, "a"), (200, 48, "b"), (300, 60, "b"), (400, 62, "b")]
        self.assertEqual(self.env(rows), [(10, 50.0), (20, 99.0), (200, 99.0), (300, 60.0), (400, 62.0)])

    def test_first_samples_and_repeats_never_lower_the_window(self):
        # resumed sessions open on old numbers, any number of them, and repeat them for minutes: no reset
        rows = [(100, 60, "a"), (200, 30, "x"), (250, 30, "x"), (300, 61, "z"), (400, 25, "y"), (500, 10), (600, 9)]      # last two: no id
        self.assertEqual(self.env(rows), [(100, 60.0), (300, 61.0), (600, 61.0)])

    def test_after_a_reset_only_news_is_read(self):
        # numbers from before the reset keep arriving: sessions opening on 98 (two of them, the same number),
        # one repeating it, a sample without a session id, and one waking on 97 for a second. None is taken.
        rows = [(100, 99, "a"), (110, 99, "o"), (200, 0, "a"), (300, 3, "a"), (400, 98, "n"), (410, 98, "m"), (420, 98, "n"), (430, 98),
                (440, 97, "o"), (441, 3, "o"), (500, 4, "a"), (510, 4, "n"), (600, 5, "a")]
        self.assertEqual(self.env(rows), [(100, 99.0), (200, 99.0), (300, 3.0), (500, 4.0), (600, 5.0)])

    def test_after_a_reset_a_jump_from_a_session_of_the_new_run_is_taken_at_once(self):
        # used on another machine: a's next news is far above. a was heard after the reset, so it is not an old number
        rows = [(100, 99, "a"), (200, 0, "a"), (300, 3, "a"), (1000, 40, "a"), (1100, 41, "a"), (1200, 42, "a")]
        self.assertEqual(self.env(rows), [(100, 99.0), (200, 99.0), (300, 3.0), (1000, 40.0), (1100, 41.0), (1200, 42.0)])

    def test_before_any_reset_a_first_sample_or_a_jump_raises_the_window_at_once(self):
        rows = [(100, 20, "a"), (200, 55, "n"), (300, 70), (400, 90, "a")]         # used elsewhere overnight; no id; news
        self.assertEqual(self.env(rows), [(100, 20.0), (200, 55.0), (300, 70.0), (400, 90.0)])

    def test_two_resets_in_one_window(self):
        rows = [(100, 80, "a"), (200, 0, "a"), (300, 1, "a"), (400, 40, "a"), (500, 41, "a"), (600, 0, "a"), (700, 2, "a")]
        self.assertEqual(self.env(rows), [(100, 80.0), (200, 80.0), (300, 1.0), (400, 40.0), (500, 41.0), (600, 41.0), (700, 2.0)])

    def test_one_point_a_second_and_the_newer_wins(self):
        # the hub keeps the first row it gets for a second: the point after the reset must be the one sent
        rows = [(100, 99, "a"), (200, 0, "a"), (300.2, 99, "b"), (300.7, 1, "a")]
        self.assertEqual(self.env(rows), [(100, 99.0), (300.7, 1.0)])

    def test_windows_do_not_mix(self):
        s = [(100, "7d", 90.0, self.R, "a"), (110, "5h", 10.0, 5000.0, "a"), (120, "5h", 12.0, 5000.0, "a"), (130, "7d", 91.0, self.R, "a")]
        self.assertEqual([(x[1], x[2]) for x in quota._envelope(s)], [("7d", 90.0), ("5h", 10.0), ("5h", 12.0), ("7d", 91.0)])

    def test_claude_samples_follow_a_reset(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            rows = [(100, "x", 99), (200, "y", 99), (300, "x", 0), (400, "y", 99), (500, "x", 6), (600, "x", 7)]
            p.write_text("".join(json.dumps({"ts": t, "sample": {"s": sid, "r": {
                "seven_day": {"used_percentage": v, "resets_at": 999_999}}}}) + "\n" for t, sid, v in rows))
            self.assertEqual([x[2] for x in quota.claude_samples([p], since=0)], [99.0, 99.0, 6.0, 7.0])   # the second 99 closes the old run

    def test_codex_transcript_is_one_session(self):
        with tempfile.TemporaryDirectory() as d:
            for name, rows in (("a.jsonl", [("2026-11-17T01:00:00Z", 90), ("2026-11-17T03:00:00Z", 2), ("2026-11-17T04:00:00Z", 8), ("2026-11-17T05:00:00Z", 9)]),
                               ("b.jsonl", [("2026-11-17T03:30:00Z", 90)])):
                (Path(d) / name).write_text("".join(json.dumps({"timestamp": ts, "payload": {"rate_limits": {"secondary": {
                    "window_minutes": 10080, "used_percent": v, "resets_at": 1_900_000_000}}}}) + "\n" for ts, v in rows))
            self.assertEqual([x[2] for x in quota.codex_samples([d], since=0)], [90.0, 90.0, 8.0, 9.0])     # b.jsonl repeats 90 and is not read

    def test_plan_labels_are_generic_and_checked(self):
        for raw, want in (("pro", "Pro"), ("self_serve_business_x", "Business X"), ("Ultra", "Ultra"),
                          ("team_plus", "Team Plus"), (None, None), (7, None), ("", None), ("a<b>", None),
                          ("x" * 60, "X" + "x" * 39), ("unknown", None)):
            self.assertEqual(quota.plan_label(raw), want, raw)

    def test_codex_plan_is_the_newest_one_named(self):
        with tempfile.TemporaryDirectory() as d:
            rows = [("2026-11-17T01:00:00Z", "plus"), ("2026-11-17T03:00:00Z", "pro"), ("2026-11-17T04:00:00Z", None)]
            (Path(d) / "a.jsonl").write_text("".join(json.dumps({"timestamp": ts, "payload": {"rate_limits": {
                "plan_type": pt, "primary": {"window_minutes": 300, "used_percent": 1, "resets_at": 1_900_000_000}}}}) + "\n"
                for ts, pt in rows))
            raw, plan = quota._codex_scan([d], since=0)
            self.assertEqual((len(raw), plan[1]), (3, "pro"))
            self.assertEqual(quota._zulu(plan[0]), "2026-11-17T03:00:00Z")      # when it was seen, for the hub to compare
            self.assertEqual(quota._codex_scan([d], since=2_000_000_000), ([], (0, None)))

    def test_collect_sends_a_plan_only_for_a_known_account(self):
        with tempfile.TemporaryDirectory() as home:
            Path(home, ".claude.json").write_text(json.dumps({"oauthAccount": {
                "accountUuid": "u-1", "emailAddress": "someone@example.org", "planDisplayName": "Pro",
                "profileFetchedAt": 1_700_000_000_000}}))
            old = quota._read_json
            quota._read_json = lambda path: old(str(path).replace("~", home, 1))
            try:
                q, plans = quota.collect_with_plans({"codex_roots": [home], "paseo_home": ""}, now=1_800_000_000)
            finally:
                quota._read_json = old
            self.assertEqual(q, [])
            self.assertEqual(plans, [{"account": quota.account_code("u-1", "athrBOX"), "agent": "claude-code", "plan": "Pro",
                                      "seenAt": "2023-11-14T22:13:20Z"}])
            self.assertNotIn("example.org", json.dumps(plans))
            for odd in (1e20, float("inf"), 2.6e14, -5, True, "x"):            # an odd fetch time never stops the push
                Path(home, ".claude.json").write_text(json.dumps({"oauthAccount": {
                    "accountUuid": "u-1", "planDisplayName": "Pro", "profileFetchedAt": odd}}))
                quota._read_json = lambda path: old(str(path).replace("~", home, 1))
                try:
                    _, plans = quota.collect_with_plans({"codex_roots": [home], "paseo_home": ""}, now=1_800_000_000)
                finally:
                    quota._read_json = old
                self.assertEqual(plans[0]["seenAt"], "2027-01-15T08:00:00Z", odd)

    def agy_file(self, d, rows):
        p = Path(d) / "antigravity_quota.jsonl"
        p.write_text("".join(json.dumps({"ts": ts, "sample": smp}) + "\n" for ts, smp in rows) + "not json\n")
        return p

    def test_antigravity_tap_samples_windows_plan_and_account(self):
        q = lambda f5, fw: {"gemini-5h": {"remaining_fraction": f5, "reset_time": "2030-01-01T05:00:00Z"},
                            "gemini-weekly": {"remaining_fraction": fw, "reset_time": "2030-01-07T00:00:00Z"},
                            "3p-5h": {"remaining_fraction": 0.5, "reset_time": "2030-01-01T05:00:00Z"},
                            "3p-weekly": {"remaining_fraction": 1, "reset_time": "1970-01-01T00:00:00Z"}}
        t0 = 1_893_456_000      # 2030-01-01T00:00:00Z
        with tempfile.TemporaryDirectory() as d:
            p = self.agy_file(d, [
                (t0, {"s": "c1", "a": "h_old", "p": "Old Plan", "q": q(0.1, 0.1)}),           # an earlier login: dropped
                (t0 + 60, {"s": "c1", "a": "h_new", "p": "Pro", "q": q(1, 0.95665425)}),
                (t0 + 120, {"s": "c1", "a": "h_new", "q": q(0.75, 0.9)}),                      # no plan in this one
                (t0 + 180, {"s": "", "a": "h_new", "p": "Pro", "q": {"gemini-5h": {"remaining_fraction": 2, "reset_time": "2030-01-01T05:00:00Z"},
                                                                     "gemini-weekly": {"remaining_fraction": 0.5, "reset_time": "soon"}}}),
            ])
            raw, acct, plan = quota.antigravity_samples([p, Path(d) / "missing.jsonl"], since=0, now=t0 + 1000)
            self.assertEqual(acct, "h_new")
            self.assertEqual(plan, (t0 + 180, "Pro"))
            self.assertEqual(sorted((t - t0, w, u) for t, w, u, _r, _s in raw),
                             [(60, "5h", 0), (60, "7d", 4.33), (120, "5h", 25.0), (120, "7d", 10.0)])     # 3p buckets, odd values skipped
            self.assertEqual(quota.antigravity_samples([p], since=t0 + 1000, now=t0 + 1000), ([], None, (0, None)))

    def test_antigravity_plan_and_windows_reach_the_report(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.agy_file(d, [(1_893_456_000, {"a": "h1", "p": "Google AI Pro", "q": {
                "gemini-weekly": {"remaining_fraction": 0.5, "reset_time": "2030-01-07T00:00:00Z"}}})])
            q, plans = quota.collect_with_plans({"codex_roots": [], "paseo_home": "", "antigravity_quota_samples": [str(p)]}, now=1_893_456_100)
            agy = [x for x in q if x["agent"] == "antigravity"]
            self.assertEqual([(x["account"], x["window"], x["usedPct"]) for x in agy], [(quota.account_code("h1", "athrBOX"), "7d", 50.0)])
            self.assertIn({"account": quota.account_code("h1", "athrBOX"), "agent": "antigravity", "plan": "Google AI Pro",
                           "seenAt": "2030-01-01T00:00:00Z"}, plans)

    def test_antigravity_tap_records_without_the_email_and_passes_input_through(self):
        import os, shutil, subprocess
        path = os.environ.get("PATH", "")
        if not (shutil.which("jq", path=path) and (shutil.which("shasum", path=path) or shutil.which("sha256sum", path=path))):
            self.skipTest("the tap needs jq and shasum")
        tap = Path(__file__).resolve().parent.parent / "scripts" / "agy-statusline-tap.sh"
        def inp(unused_reset, frac=0.5):
            return json.dumps({"conversation_id": "c1", "email": "someone@example.org", "plan_tier": "Google AI Pro",
                               "quota": {"gemini-5h": {"remaining_fraction": 1, "reset_time": unused_reset, "reset_in_seconds": 9},
                                         "gemini-weekly": {"remaining_fraction": frac, "reset_time": "2030-01-07T00:00:00Z"}}})
        with tempfile.TemporaryDirectory() as d:
            env = {"PATH": path, "ATHRBOX_DATA": d, "ATHRBOX_TAP_SYNC": "1"}
            # an unused bucket's reset time moves every call: not news; a changed fraction is
            for x in (inp("2030-01-01T05:00:00Z"), inp("2030-01-01T05:00:07Z"), inp("2030-01-01T05:00:09Z", 0.4)):
                out = subprocess.run(["sh", str(tap), "cat"], input=x, capture_output=True, text=True, env=env, timeout=20)
                self.assertEqual(out.stdout, x)
            lines = (Path(d) / "antigravity_quota.jsonl").read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertNotIn("example.org", "".join(lines) + (Path(d) / ".antigravity_quota.last").read_text())
            self.assertNotIn("reset_in_seconds", lines[0])
            raw, acct, plan = quota.antigravity_samples([Path(d) / "antigravity_quota.jsonl"], since=0)
            self.assertRegex(acct, r"^[0-9a-f]{64}$")
            self.assertEqual((plan[1], sorted(r[2] for r in raw if r[1] == "7d")), ("Google AI Pro", [50.0, 60.0]))

    def test_antigravity_odd_times_never_stop_the_report_or_pin_the_account(self):
        t0 = 1_893_456_000
        good = {"a": "h_real", "p": "Pro", "q": {"gemini-weekly": {"remaining_fraction": 0.5, "reset_time": "2030-01-07T00:00:00Z"}}}
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "antigravity_quota.jsonl"
            p.write_text(json.dumps({"ts": t0, "sample": good}) + "\n"
                         + '{"ts": Infinity, "sample": {"a": "h_x", "p": "Ultra", "q": {}}}\n'
                         + json.dumps({"ts": 1e20, "sample": {"a": "h_y", "p": "Ultra", "q": {}}}) + "\n"
                         + json.dumps({"ts": 99_999_999_999, "sample": {"a": "h_z", "p": "Ultra", "q": {}}}) + "\n"
                         + json.dumps({"ts": t0 + 60, "sample": {"a": "h_real", "q": good["q"]}}) + "\n")
            q, plans = quota.collect_with_plans({"codex_roots": [], "paseo_home": "", "antigravity_quota_samples": [str(p)]}, now=t0 + 100)
            code = quota.account_code("h_real", "athrBOX")
            self.assertEqual({x["account"] for x in q if x["agent"] == "antigravity"}, {code})
            self.assertIn({"account": code, "agent": "antigravity", "plan": "Pro", "seenAt": "2030-01-01T00:00:00Z"}, plans)

    def test_antigravity_plan_belongs_to_the_newest_account(self):
        with tempfile.TemporaryDirectory() as d:
            p = self.agy_file(d, [(100, {"a": "h_old", "p": "Ultra", "q": {}}), (200, {"a": "h_new", "q": {}})])
            self.assertEqual(quota.antigravity_samples([p], since=0, now=300), ([], "h_new", (0, None)))

    def test_account_code_is_salted_and_short(self):
        a = quota.account_code("user-123", "salt1")
        self.assertRegex(a, r"^a_[0-9a-f]{8}$")
        self.assertNotEqual(a, quota.account_code("user-123", "salt2"))


if __name__ == "__main__":
    unittest.main()
