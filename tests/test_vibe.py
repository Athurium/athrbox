"""Mistral Vibe sessions: only a running total is kept, so each scan records its growth."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from probe import logs, state


class VibeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "unified"
        self.conn = state.connect(Path(tmp.name) / "p.sqlite")
        self.addCleanup(self.conn.close)
        self.clock = 1_798_000_000

    def write(self, sid, usage, model="deepseek-v4-1-flash-1017"):
        f = self.root / sid / "listing-summary.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        self.clock += 60
        u = usage and dict(zip(("inputTokens", "outputTokens", "cachedInputTokens"), usage))
        f.write_text(json.dumps({"summary_version": 1, "entry": {
            "session_id": sid, "metadata": {"cwd": "/x", "active_model": model},
            "session": {"updatedAt": self.clock * 1000, "tokenUsage": u}}}))
        os.utime(f, (self.clock, self.clock))

    def scan(self):
        logs.scan(self.conn, [], [], vibe_roots=[self.root])
        return self.conn.execute("SELECT session, model, input, cache_read, output, round(cost, 6) FROM requests "
                                 "ORDER BY ts, id").fetchall()

    def test_growth_is_counted_once(self):
        ds, flash = "mistral-vibe/deepseek-v4-1-flash-1017", "mistral-vibe/mistral-5-0-flash"
        self.write("s1", (1000, 100, 400))
        first = [("s1", ds, 600, 400, 100, 0.000303)]
        self.assertEqual(self.scan(), first)
        self.assertEqual(self.scan(), first)                                # unchanged file
        self.write("s1", (1000, 100, 400))                                  # rewritten with the same total
        self.assertEqual(self.scan(), first)
        self.write("s1", (3000, 150, 2000), "mistral-5-0-flash")            # grew, on another model
        self.write("child", (50, 5, 0), "My Alias")                         # a subagent; an alias never leaves
        self.assertEqual(self.scan(), first + [("s1", flash, 400, 1600, 50, 0.000154), ("child", "other", 50, 0, 5, None)])

    def test_unreadable_and_empty_sessions_add_nothing(self):
        self.write("empty", None)
        (self.root / "bad").mkdir()
        for text in ("{", "[]", '{"entry": {"session_id": "bad", "metadata": {}, "session": {"updatedAt": "x"}}}'):
            (self.root / "bad" / "listing-summary.json").write_text(text)
            self.assertEqual(self.scan(), [])
        self.write("empty", (10, 1, 0))                                     # its first reply
        self.assertEqual(len(self.scan()), 1)


if __name__ == "__main__":
    unittest.main()
