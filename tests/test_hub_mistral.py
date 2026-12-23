"""Mistral Vibe quota collector against a fake budget endpoint (fabricated data)."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from hub import db, mistral, page
from tests.test_hub_opencode import Fake

KEY = "mistral-test-key-not-real"
NOW = datetime(2026, 12, 23, 6, 0, tzinfo=timezone.utc)


def budget(**over):
    return {"plan_name": "INDIVIDUAL", "vibe_budget": {      # the fake answers every path with this one body
        "usage_percentage": 0.5, "included": True, "reset_at": "2027-01-22T00:00:00Z", "windows": [
            {"name": "month", "usage_percentage": 0.5, "resets_at": "2027-01-22T00:00:00Z"},
            {"name": "week", "usage_percentage": 12.5, "resets_at": "2026-12-29T09:00:00Z"}], **over},
        "api_budget": {"usage_percentage": 77, "reset_at": "2027-01-22T00:00:00Z", "windows": []}}


class MistralTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = db.connect(str(Path(tmp.name) / "hub.sqlite"))
        self.addCleanup(self.conn.close)
        env = mock.patch.dict(os.environ, {"MISTRAL_API_KEY": KEY})
        env.start()
        self.addCleanup(env.stop)

    def collect(self, body):
        fake = Fake(body=body)
        self.addCleanup(fake.close)
        out = mistral.collect(self.conn, {"mistral": {"url": fake.url}}, now=NOW)
        self.assertEqual(set(fake.auth), {"Bearer " + KEY})
        return out

    def quota(self):
        return self.conn.execute("SELECT account, agent, window, used_pct, resets_at FROM quota ORDER BY window").fetchall()

    def test_vibe_and_api_allowances_are_kept_apart(self):
        self.assertEqual(self.collect(budget()), {"windows": 3, "plan": "Pro"})
        self.assertEqual(self.conn.execute("SELECT account, agent, plan FROM plans").fetchall(),
                         [("a_mistral_vibe", "mistral-vibe", "Pro")])
        self.assertEqual(self.quota(), [
            ("a_mistral_vibe", "mistral-vibe", "30d", 0.5, "2027-01-22T00:00:00Z"),
            ("a_mistral_vibe", "mistral-vibe", "7d", 12.5, "2026-12-29T09:00:00Z"),
            ("a_mistral_vibe", "mistral-vibe", "api-30d", 77.0, "2027-01-22T00:00:00Z")])
        self.assertEqual({q["window"] for q in page.build(self.conn, {})["quota"]}, {"7d", "30d", "api-30d"})

    def test_unreadable_windows_are_left_out(self):
        self.assertEqual(self.collect(budget(windows=[
            {"name": "week", "usage_percentage": 0, "resets_at": None},          # starts with the next request
            {"name": "5h", "usage_percentage": "3", "resets_at": "2026-12-23T09:00:00Z"},
            {"name": "fortnight", "usage_percentage": 3, "resets_at": "2026-12-29T09:00:00Z"},
            {"name": "api_month", "usage_percentage": 3, "resets_at": "2026-12-29T09:00:00Z"},      # our own name
            {"name": ["week"], "usage_percentage": 3, "resets_at": "2026-12-29T09:00:00Z"}, "week"])), {"windows": 2, "plan": "Pro"})
        self.assertEqual([r[2] for r in self.quota()], ["30d", "api-30d"])

    def test_an_unknown_plan_never_costs_the_quota(self):
        for code in ("NEW_PLAN", None, ["MAX"]):
            self.assertEqual(self.collect({**budget(), "plan_name": code}), {"windows": 3, "error": "ValueError"})
        self.assertEqual(len(self.quota()), 3)
        self.assertEqual(self.conn.execute("SELECT * FROM plans").fetchall(), [])

    def test_allowances_the_plan_lacks_or_no_key_store_nothing(self):
        with self.assertRaises(ValueError):
            self.collect({**budget(included=False), "api_budget": {"usage_percentage": 0, "included": False,
                                                                   "reset_at": "2027-01-22T00:00:00Z"}})
        with mock.patch.dict(os.environ, {"MISTRAL_API_KEY": ""}):
            self.assertEqual(mistral.run(self.conn, {}), {"skipped": "not configured"})
        self.assertEqual(self.quota(), [])

    def test_a_refused_key_is_reported_without_the_key(self):
        fake = Fake(status=401, body={"detail": "Unauthorized"})
        self.addCleanup(fake.close)
        out = mistral.run(self.conn, {"mistral": {"url": fake.url}})
        self.assertEqual(out, {"error": "HTTPError 401"})
        self.assertNotIn(KEY, json.dumps(out))

    def test_the_page_hides_paseos_copy_only_while_the_key_is_set(self):
        self.collect(budget())
        self.conn.execute("INSERT INTO quota VALUES('a_paseo', 'mistral-vibe', '30d', '2026-12-23T05:59:00Z', 0.4, "
                          "'2027-01-22T00:00:00Z', 'rp-05')")
        self.conn.commit()
        accounts = lambda: {q["account"] for q in page.build(self.conn, {})["quota"]}
        self.assertEqual(accounts(), {"a_mistral_vibe"})
        with mock.patch.dict(os.environ, {"MISTRAL_API_KEY": ""}):
            self.assertIn("a_paseo", accounts())


if __name__ == "__main__":
    unittest.main()
