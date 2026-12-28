"""OpenCode provider pricing, catalogue script and gate allowlist (stdlib unittest, no network)."""
import importlib.util
import json
import unittest
from pathlib import Path

from probe import pricing

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("opencode_prices", ROOT / "scripts" / "opencode_prices.py")
oc_prices = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(oc_prices)


def tokens(inp=0, out=0, cr=0, cw5=0, cw1=0):
    return {"input": inp, "output": out, "cache_read": cr, "cache_write5m": cw5, "cache_write1h": cw1}


class PricingTest(unittest.TestCase):
    def test_provider_prices_differ_and_bare_claude_fallback_still_works(self):
        t = tokens(1000, 100, 200)
        go = pricing.cost("opencode-go/glm-5.3", t)
        zen = pricing.cost("opencode/glm-5.3", t)
        self.assertAlmostEqual(go, (1000 * 1.4 + 100 * 4.4 + 200 * 0.26) / 1e6)
        self.assertAlmostEqual(zen, (1000 * 0.56 + 100 * 1.76 + 200 * 0.104) / 1e6)
        self.assertNotAlmostEqual(go, zen)
        small = tokens(1000)
        self.assertAlmostEqual(pricing.cost("claude-haiku-5-5", small), 1000 * 0.10 / 1e6)
        self.assertIsNone(pricing.cost("claude-code/claude-haiku-5-5", small))
        self.assertIsNone(pricing.cost("opencode-go/gpt-6-astra", small))
        self.assertIsNone(pricing.cost("unknown-provider/claude-haiku-5-5", small))

    def test_peak_multiplier_uses_request_utc_time(self):
        t = tokens(1_000_000)
        base = 0.15
        model = "opencode-go/deepseek-v4.1-flash"
        cases = {
            "2026-12-14T02:00:00Z": base * 2.0,      # Monday 02:00 UTC
            "2026-12-14T02:00:00z": base * 2.0,      # lowercase z accepted
            "2026-12-14T04:00:00Z": base,            # Monday 04:00 UTC: end is exclusive
            "2026-12-14T05:00:00Z": base,            # Monday 05:00 UTC
            "2026-12-14T06:00:00Z": base * 2.0,      # Monday 06:00 UTC
            "2026-12-19T02:00:00Z": base,            # Saturday 02:00 UTC
        }
        for ts, want in cases.items():
            with self.subTest(ts):
                self.assertAlmostEqual(pricing.cost(model, t, ts), want)
        self.assertAlmostEqual(pricing.cost(model, t), base)          # no timestamp: base price
        self.assertAlmostEqual(pricing.cost("opencode/deepseek-v4.1-flash", t, "2026-12-14T02:00:00Z"),
                               0.12)                                   # Zen has no UTC peak

    def test_direct_deepseek_calls_are_priced_at_the_official_rates(self):
        off, peak = "2026-12-28T10:52:15Z", "2026-12-28T09:59:59Z"     # Monday, either side of 10:00 UTC
        t = tokens(167, 57, 80896)
        self.assertAlmostEqual(pricing.cost("deepseek/deepseek-flash", t, off), 0.000301938)   # what OpenCode recorded
        self.assertAlmostEqual(pricing.cost("deepseek/deepseek-flash", t, peak), 0.000603876)
        self.assertAlmostEqual(pricing.cost("deepseek/deepseek-v4-pro", tokens(1_000_000, 1_000_000), off), 2.64)

    def test_free_model_costs_zero_and_is_not_unpriced(self):
        t = tokens(1000, 50, 200, 30, 7)
        for model in ("opencode-go/muse-ember-1.1-free", "opencode/muse-ember-1.1-free"):
            with self.subTest(model):
                cost = pricing.cost(model, t, "2026-12-14T02:00:00Z")
                self.assertIsNotNone(cost)
                self.assertEqual(cost, 0.0)

    def test_cache_writes_without_a_single_write_price_are_unpriced(self):
        write = tokens(1000, 0, 0, 1)
        self.assertIsNone(pricing.cost("opencode/glm-5.3", write))           # no write price published
        self.assertIsNone(pricing.cost("opencode-go/gpt-5.6-luna", write))   # per-TTL write left unpriced
        self.assertIsNotNone(pricing.cost("opencode-go/gpt-5.6-luna", tokens(1000, 0, 10)))
        self.assertAlmostEqual(pricing.cost("opencode-go/kimi-k3", tokens(0, 0, 0, 1_000_000)), 3.0)

    def test_context_gt_override_behaves_as_long_context(self):
        small = tokens(1000)
        big = tokens(200_000)
        model = "opencode-go/claude-haiku-5-5"
        self.assertAlmostEqual(pricing.cost(model, small), 1000 * 0.10 / 1e6)
        self.assertAlmostEqual(pricing.cost(model, big), 200_000 * 0.50 / 1e6)
        self.assertEqual(pricing.MODELS[model]["longContext"]["over"], 100000)

    def test_retired_contributor_model_keeps_its_operator_price(self):
        self.assertEqual(pricing.MODELS["opencode-go/muse-spark-1.3-contributor"],
                         {"input": 0.1, "output": 0.2, "cacheRead": 0.002, "cacheWrite5m": 0})

    def test_alibaba_and_unlisted_models_stay_unpriced(self):
        t = tokens(1000)
        self.assertIsNone(pricing.cost("alibaba-token-plan/glm-5.3", t))
        self.assertIsNone(pricing.cost("alibaba-token-plan/claude-haiku-5-5", t))
        self.assertIsNone(pricing.cost("opencode-go/muse-spark-1.2", t))     # Zen-only model
        self.assertNotIn("opencode-go/muse-spark-1.2", pricing.MODELS)
        self.assertNotIn("glm-5.3", pricing.MODELS)                  # OpenCode entries keep the provider


def chat(mid, inp=1, out=2, cache=None, ov_in=None, ov_out=None, multipliers=None, typ="chat"):
    inp_cfg = {"price": inp}
    if cache is not None:
        inp_cfg["cache"] = cache
    if ov_in is not None:
        inp_cfg["overrides"] = ov_in
    out_cfg = {"price": out}
    if ov_out is not None:
        out_cfg["overrides"] = ov_out
    cost = {"text": {"input": inp_cfg, "output": out_cfg}}
    if multipliers is not None:
        cost["multipliers"] = multipliers
    return {"id": mid, "type": typ, "cost": cost}


class CatalogueScriptTest(unittest.TestCase):
    def setUp(self):
        peak = [{"when": {
            "utc_days": {"in": ["mon", "tue", "wed", "thu", "fri"]},
            "any": [
                {"all": [{"utc_hours": {"gte": "01:00"}}, {"utc_hours": {"lt": "04:00"}}]},
                {"all": [{"utc_hours": {"gte": "06:00"}}, {"utc_hours": {"lt": "10:00"}}]},
            ]}, "factor": 2}]
        go = {"data": [
            chat("go-chat", 0.2, 1.0, {"read": 0.02, "write": 0.25}),
            chat("go-peak", 0.15, 0.6, {"read": 0.003}, multipliers=peak),
            chat("go-batch", 1, 2, multipliers=[{"when": {"batch": {"equals": True}},
                                                 "factor": {"text": 0.5}}]),
            chat("go-lc", 0.1, 0.5, {"read": 0.01, "write": 0.125},
                 ov_in=[{"when": {"context": {"gt": 100000}}, "price": 0.5,
                         "cache": {"read": 0.05, "write": 0.625}}],
                 ov_out=[{"when": {"context": {"gt": 100000}}, "price": 2.5}]),
            chat("go-bad-override", 1, 2,
                 ov_in=[{"when": {"context": {"gte": 100000}}, "price": 2}],
                 ov_out=[{"when": {"context": {"gte": 100000}}, "price": 3}]),
            chat("go-embed", 0.02, 0, typ="embedding"),
            chat("Bad Name", 1, 2),
            chat("x@y", 1, 2),
        ]}
        zen = {"data": [
            chat("zen-chat", 0.56, 1.76, {"read": 0.104}),
            chat("zen-ttl", 0.2, 1.2, {"read": 0.02, "write": {"5m": 0.25, "1h": 0.5}}),
            chat("muse-ember-1.1-free", 0, 0, {"read": 0}),
        ]}
        self.go, self.zen = go, zen
        self.existing = {"_note": "old note", "version": "old", "models": {
            "claude-opus-5": {"input": 5, "output": 25},
            "opencode-go/removed-model": {"input": 9},
            "opencode/old-removed": {"input": 8},
            "gemini-4-neon": {"input": 3, "output": 15},
        }}
        self.warn = []
        self.new = oc_prices.build_pricing(self.existing, go, zen, "2026-12-20", warn=self.warn.append)

    def test_existing_non_opencode_and_removed_models_are_kept(self):
        m = self.new["models"]
        self.assertEqual(m["claude-opus-5"], {"input": 5, "output": 25})
        self.assertEqual(m["gemini-4-neon"], {"input": 3, "output": 15})
        self.assertEqual(m["opencode-go/removed-model"], {"input": 9})
        self.assertEqual(m["opencode/old-removed"], {"input": 8})
        self.assertEqual(len(self.existing["models"]), 4)            # input document not mutated
        keys = list(m)
        self.assertEqual(keys[:2], ["claude-opus-5", "gemini-4-neon"])
        self.assertEqual(keys[2:], sorted(keys[2:]))                  # OpenCode entries sorted by key

    def test_invalid_catalogue_ids_are_skipped_and_reported(self):
        m = self.new["models"]
        self.assertNotIn("opencode-go/Bad Name", m)
        self.assertNotIn("opencode-go/x@y", m)
        self.assertTrue(any("Bad Name" in w and "invalid id" in w for w in self.warn))
        self.assertTrue(any("x@y" in w and "invalid id" in w for w in self.warn))

    def test_reversing_catalogue_lists_gives_identical_output(self):
        rev = oc_prices.build_pricing(
            self.existing,
            {"data": list(reversed(self.go["data"]))},
            {"data": list(reversed(self.zen["data"]))},
            "2026-12-20", warn=lambda message: None)
        self.assertEqual(json.dumps(self.new, ensure_ascii=False, indent=1),
                         json.dumps(rev, ensure_ascii=False, indent=1))

    def test_version_stays_when_only_model_order_changes(self):
        existing = {"_note": "old note", "version": "2026-12-01",
                    "models": dict(reversed(list(self.new["models"].items())))}
        same = oc_prices.build_pricing(existing, self.go, self.zen, "2027-01-01", warn=lambda message: None)
        self.assertEqual(same["version"], "2026-12-01")

    def test_chat_prices_and_per_ttl_cache_writes(self):
        m = self.new["models"]
        self.assertEqual(m["opencode-go/go-chat"],
                         {"input": 0.2, "output": 1.0, "cacheRead": 0.02, "cacheWrite5m": 0.25})
        self.assertEqual(m["opencode/zen-chat"], {"input": 0.56, "output": 1.76, "cacheRead": 0.104})
        self.assertEqual(m["opencode/zen-ttl"], {"input": 0.2, "output": 1.2, "cacheRead": 0.02})
        self.assertNotIn("opencode-go/go-embed", m)
        for provider in ("opencode-go", "opencode"):
            self.assertEqual(m[f"{provider}/muse-ember-1.1-free"],
                             {"input": 0, "output": 0, "cacheRead": 0,
                              "cacheWrite5m": 0, "cacheWrite1h": 0})

    def test_peak_and_unknown_multiplier_rules(self):
        m = self.new["models"]
        self.assertEqual(m["opencode-go/go-peak"]["peak"], {
            "days": ["mon", "tue", "wed", "thu", "fri"],
            "hours": [["01:00", "04:00"], ["06:00", "10:00"]], "factor": 2})
        self.assertEqual(m["opencode-go/go-batch"], {"input": 1, "output": 2})
        self.assertNotIn("peak", m["opencode-go/go-batch"])
        self.assertTrue(any("opencode-go/go-batch" in w and "multiplier[0] skipped" in w for w in self.warn))

    def test_context_gt_override_and_unsupported_override(self):
        m = self.new["models"]
        self.assertEqual(m["opencode-go/go-lc"]["longContext"], {
            "over": 100000, "input": 0.5, "cacheRead": 0.05, "cacheWrite5m": 0.625, "output": 2.5})
        self.assertNotIn("opencode-go/go-bad-override", m)
        self.assertTrue(any("opencode-go/go-bad-override" in w and "skipped" in w for w in self.warn))

    def test_minutes_accepts_24_00_only_and_rejects_after_24(self):
        self.assertEqual(oc_prices._minutes("24:00"), 1440)
        for bad in ("25:00", "24:01", "99:00", "12:60"):
            with self.subTest(bad):
                with self.assertRaises(ValueError):
                    oc_prices._minutes(bad)

    def test_version_note_and_diff_summary(self):
        self.assertEqual(self.new["version"], "2026-12-20")
        self.assertIn(oc_prices.GO_URL, self.new["_note"])
        self.assertIn(oc_prices.ZEN_URL, self.new["_note"])
        self.assertIn("2026-12-20", self.new["_note"])
        self.assertTrue(self.new["_note"].startswith("old note"))
        summary = oc_prices.diff_summary(self.existing["models"], self.new["models"])
        self.assertIn("opencode-go/go-chat", summary["added"])
        self.assertEqual(summary["removed"], [])
        self.assertIn("opencode-go/removed-model", self.new["models"])


if __name__ == "__main__":
    unittest.main()
