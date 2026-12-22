"""Qoder transcripts: prompt size from context_usage_ratio, split into input and cacheRead."""
import json
import tempfile
import unittest
from pathlib import Path

from probe import logs, state


def rec(rid, ratio, model="dfmodel"):
    return json.dumps({"type": "assistant", "timestamp": "2026-12-21T22:51:13.958Z", "sessionId": "s", "cwd": "/x",
                       "message": {"id": "m" + rid, "model": model, "usage": {
                           "input_tokens": 0, "output_tokens": 0, "request_id": rid, "context_usage_ratio": ratio}}}) + "\n"


class QoderTest(unittest.TestCase):
    def test_split_resets_and_incremental_reads(self):
        with tempfile.TemporaryDirectory() as d:
            conn = state.connect(Path(d) / "p.sqlite")
            self.addCleanup(conn.close)
            f = Path(d) / "q" / "s.jsonl"
            f.parent.mkdir()
            f.write_text(rec("1", 0.041916) + rec("2", 0.050404))
            logs.scan(conn, [], [], qoder_roots=[f.parent])
            with f.open("a") as fh:                       # read later: the previous prompt is remembered
                fh.write(rec("3", 0.06) + rec("4", 0.02) + rec("5", 0.03, "kmodel_latest")
                         + rec("6", 0.04, "new_code") + rec("7", None) + rec("8", 7))
            logs.scan(conn, [], [], qoder_roots=[f.parent])
            self.assertEqual(conn.execute("SELECT id, agent, model, input, cache_read, output, round(cost, 6) FROM requests ORDER BY id").fetchall(), [
                ("q:1", "qoder", "qoder/deepseek-v4.1-flash-1214", 41916, 0, 0, 0.012575),
                ("q:2", "qoder", "qoder/deepseek-v4.1-flash-1214", 8488, 41916, 0, 0.002798),
                ("q:3", "qoder", "qoder/deepseek-v4.1-flash-1214", 9596, 50404, 0, 0.003181),
                ("q:4", "qoder", "qoder/deepseek-v4.1-flash-1214", 20000, 0, 0, 0.006),      # compacted
                ("q:5", "qoder", "qoder/kimi-k3.1-pro", 30000, 0, 0, 0.06),            # another model, priced
                ("q:6", "qoder", "other", 40000, 0, 0, None)])


if __name__ == "__main__":
    unittest.main()
