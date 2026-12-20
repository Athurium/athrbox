#!/usr/bin/env python3
"""Fetch the OpenCode Go and Zen catalogues and update probe/pricing.json.

Run by hand; the probe never uses the network. Standard library only.

Entries are stored as `opencode-go/<id>` and `opencode/<id>` under "models" so the probe can
price the same model id differently per provider. Existing non-OpenCode entries are never
modified or removed, and an OpenCode entry whose model leaves a catalogue is kept.

Translation rules:
- chat models only;
- text.input.price -> input, text.output.price -> output,
  text.input.cache.read -> cacheRead;
- a numeric text.input.cache.write -> cacheWrite5m (the probe records OpenCode cache writes as
  5m); a per-TTL write object is left unpriced (no cacheWrite* key);
- a context.gt override list becomes the existing longContext object when input and output
  overrides share one threshold and cover every priced token kind; otherwise that model is
  skipped and reported;
- the UTC day/hour multiplier shape used by the Go catalogue becomes
  "peak": {"days": [...], "hours": [[start, end], ...], "factor": N} (matched against the
  request's UTC timestamp, end exclusive). Any other multiplier rule is skipped and reported;
  the model's base price is still written;
- muse-ember-1.1-free is $0 for both opencode-go/ and opencode/.

    python3 scripts/opencode_prices.py [--check]
"""
import argparse
import json
import math
import re
import sys
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRICE_PATH = ROOT / "probe" / "pricing.json"
GO_URL = "https://opencode.ai/inference/go/v1/models"
ZEN_URL = "https://opencode.ai/zen/v1/models"
FREE_FOR_BOTH = "muse-ember-1.1-free"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
HHMM = re.compile(r"^(\d{2}):([0-5]\d)$")
MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.\-]{0,60}")
OPEN_NOTE_MARK = " OpenCode catalogues:"


class SkipModel(ValueError):
    """The catalogue shape of one model cannot be translated safely."""


def _day_str(day):
    if isinstance(day, (date, datetime)):
        return day.strftime("%Y-%m-%d")
    return str(day)


def _is_price(v):
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(v) and v >= 0)


def _price(v, what):
    if not _is_price(v):
        raise SkipModel(f"{what} is not a finite non-negative price")
    return v


def _cache_fields(cache, base):
    """Add cacheRead / cacheWrite5m to base from one catalogue cache object."""
    if cache is None:
        return
    if not isinstance(cache, dict):
        raise SkipModel("cache is not an object")
    if "read" in cache:
        base["cacheRead"] = _price(cache["read"], "cache.read")
    if "write" in cache:
        write = cache["write"]
        if _is_price(write):
            base["cacheWrite5m"] = write
        elif isinstance(write, dict):
            pass                         # per-TTL write prices: the probe cannot tell them apart
        else:
            raise SkipModel("cache.write is neither a price nor a per-TTL object")


def _parse_when(ov, where):
    if not isinstance(ov, dict):
        raise SkipModel(f"{where} override is not an object")
    when = ov.get("when")
    if (not isinstance(when, dict) or set(when) != {"context"}
            or not isinstance(when["context"], dict) or set(when["context"]) != {"gt"}):
        raise SkipModel(f"{where} override condition is not context.gt")
    over = when["context"]["gt"]
    if not _is_price(over) or over <= 0:
        raise SkipModel(f"{where} override threshold is not a positive number")
    return over


def _parse_override(ov, side, where):
    over = _parse_when(ov, where)
    keys = set(ov)
    allowed = {"when", "price"} | ({"cache"} if side == "input" else set())
    if keys - allowed or "price" not in ov:
        raise SkipModel(f"{where} override has an unsupported shape")
    fields = {"input" if side == "input" else "output": _price(ov["price"], f"{where}.price")}
    if side == "input":
        _cache_fields(ov.get("cache"), fields)
    return over, fields


def _long_context(input_cfg, output_cfg):
    lists = []
    for side, cfg in (("input", input_cfg), ("output", output_cfg)):
        ov = cfg.get("overrides")
        if ov is None:
            continue
        if not isinstance(ov, list):
            raise SkipModel(f"{side} overrides is not a list")
        if ov:
            lists.append((side, ov))
    if not lists:
        return None
    if len(lists) != 2:
        raise SkipModel("overrides do not cover both input and output")
    by_side = dict(lists)
    thresholds, fields = set(), {}
    for side in ("input", "output"):
        for i, ov in enumerate(by_side[side]):
            over, vals = _parse_override(ov, side, f"{side}.overrides[{i}]")
            thresholds.add(over)
            for k, v in vals.items():
                if k in fields:
                    raise SkipModel(f"duplicate override price for {k}")
                fields[k] = v
    if len(thresholds) != 1:
        raise SkipModel("overrides have more than one context.gt threshold")
    return {"over": thresholds.pop(), **fields}


def _minutes(s):
    if not isinstance(s, str):
        raise ValueError("hour is not a string")
    m = HHMM.fullmatch(s)
    if not m:
        raise ValueError("hour is not HH:MM")
    h, mi = int(m.group(1)), int(m.group(2))
    if h > 24 or (h == 24 and mi != 0):
        raise ValueError("hour is not HH:MM")
    return h * 60 + mi


def _parse_peak(rule):
    """Translate the Go UTC day/hour multiplier shape; raise ValueError on any other shape."""
    if not isinstance(rule, dict) or set(rule) != {"when", "factor"}:
        raise ValueError("multiplier is not {when, factor}")
    factor = rule["factor"]
    if not _is_price(factor) or factor <= 0:
        raise ValueError("factor is not a positive number")
    when = rule["when"]
    if not isinstance(when, dict) or set(when) != {"utc_days", "any"}:
        raise ValueError("when is not utc_days + any")
    ud = when["utc_days"]
    if not isinstance(ud, dict) or set(ud) != {"in"} or not isinstance(ud["in"], list) or not ud["in"]:
        raise ValueError("utc_days is not {in: [...]}")
    days = ud["in"]
    if any(not isinstance(d, str) or d not in DAYS for d in days) or len(set(days)) != len(days):
        raise ValueError("utc_days has an invalid day")
    branches = when["any"]
    if not isinstance(branches, list) or not branches:
        raise ValueError("when.any is not a non-empty list")
    hours = []
    for branch in branches:
        if not isinstance(branch, dict) or set(branch) != {"all"}:
            raise ValueError("any branch is not {all: [...]}")
        constraints = branch["all"]
        if not isinstance(constraints, list) or len(constraints) != 2:
            raise ValueError("any branch is not one gte/lt hour pair")
        bounds = {}
        for c in constraints:
            if not isinstance(c, dict) or set(c) != {"utc_hours"} or not isinstance(c["utc_hours"], dict):
                raise ValueError("hour constraint has an unsupported shape")
            uh = c["utc_hours"]
            if len(uh) != 1:
                raise ValueError("hour constraint has an unsupported shape")
            op, val = next(iter(uh.items()))
            if op not in ("gte", "lt") or op in bounds:
                raise ValueError("hour constraint is not one gte/lt pair")
            try:
                bounds[op] = _minutes(val)
            except ValueError as e:
                raise ValueError(str(e)) from None
        if set(bounds) != {"gte", "lt"} or bounds["gte"] >= bounds["lt"]:
            raise ValueError("hour interval is empty or reversed")
        start, end = constraints[0]["utc_hours"], constraints[1]["utc_hours"]
        # keep the original strings in the same order as the catalogue
        start = next(iter(start.values()))
        end = next(iter(end.values()))
        if start > end:
            start, end = end, start
        hours.append([start, end])
    return {"days": list(days), "hours": hours, "factor": factor}


def _convert(model, key, warn):
    """One catalogue model -> pricing.json entry, or None when it is not a priceable chat model."""
    if not isinstance(model, dict) or model.get("type") != "chat":
        return None
    cost = model.get("cost")
    if not isinstance(cost, dict):
        raise SkipModel("chat model has no cost object")
    text = cost.get("text")
    if not isinstance(text, dict):
        raise SkipModel("chat model has no text cost")
    inp, out = text.get("input"), text.get("output")
    if not isinstance(inp, dict) or not isinstance(out, dict):
        raise SkipModel("chat model has no text input/output cost")
    if "unit" in inp or "unit" in out:
        raise SkipModel("text price has a unit, not a per-token price")
    entry = {
        "input": _price(inp.get("price"), "input.price"),
        "output": _price(out.get("price"), "output.price"),
    }
    _cache_fields(inp.get("cache"), entry)

    lc = _long_context(inp, out)
    if lc is not None:
        if set(lc) - {"over"} != set(entry):
            raise SkipModel("context.gt override does not cover the same token kinds as the base price")
        entry["longContext"] = lc

    mult = cost.get("multipliers")
    if mult is not None:
        if not isinstance(mult, list):
            raise SkipModel("multipliers is not a list")
        peak = None
        for i, rule in enumerate(mult):
            try:
                parsed = _parse_peak(rule)
            except ValueError as e:
                warn(f"{key}: multiplier[{i}] skipped ({e})")
                continue
            if peak is not None:
                warn(f"{key}: extra peak multiplier[{i}] skipped")
                continue
            peak = parsed
        if peak is not None:
            entry["peak"] = peak
    return entry


def _catalogue_items(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ValueError("catalogue payload has no data list")
    return payload["data"]


def build_pricing(existing, go_payload, zen_payload, day, warn=None):
    """Return the merged pricing document without modifying `existing` in place."""
    warn = warn or (lambda message: print(f"warning: {message}", file=sys.stderr))
    existing = existing if isinstance(existing, dict) else {}
    old_models = existing.get("models") if isinstance(existing.get("models"), dict) else {}
    models = dict(old_models)
    for provider, payload in (("opencode-go", go_payload), ("opencode", zen_payload)):
        for model in _catalogue_items(payload):
            mid = model.get("id") if isinstance(model, dict) else None
            if not isinstance(mid, str) or not MODEL_ID.fullmatch(mid):
                shown = repr(mid)[:80] if isinstance(mid, str) else type(mid).__name__
                warn(f"{provider}: model id {shown} skipped (invalid id)")
                continue
            key = f"{provider}/{mid}"
            try:
                entry = _convert(model, key, warn)
            except SkipModel as e:
                warn(f"{key}: model skipped ({e})")
                continue
            if entry is not None:
                models[key] = entry

    # Owner decision: this model is free on both providers, even though only Zen lists it.
    zero = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite5m": 0, "cacheWrite1h": 0}
    models[f"opencode-go/{FREE_FOR_BOTH}"] = dict(zero)
    models[f"opencode/{FREE_FOR_BOTH}"] = dict(zero)

    # Deterministic output: existing non-OpenCode entries keep their order, then every OpenCode
    # entry (new, updated or kept from an older catalogue) is sorted by key.
    def is_opencode(key):
        return isinstance(key, str) and (key.startswith("opencode-go/") or key.startswith("opencode/"))

    ordered = {}
    for key, value in old_models.items():
        if not is_opencode(key):
            ordered[key] = value
    for key in sorted(k for k in models if is_opencode(k)):
        ordered[key] = models[key]
    models = ordered

    day_s = _day_str(day)
    old_version = existing.get("version")
    version = old_version if old_version and models == old_models else day_s
    base_note = existing.get("_note") if isinstance(existing.get("_note"), str) else (
        "USD per million tokens. A model missing here, or a token kind with no price, makes the "
        "request unpriced (costUsd null) — never guessed.")
    if OPEN_NOTE_MARK in base_note:
        base_note = base_note.split(OPEN_NOTE_MARK, 1)[0]
    note = (base_note.rstrip()
            + f"{OPEN_NOTE_MARK} opencode-go/<id> from {GO_URL} and opencode/<id> from {ZEN_URL}, "
            f"queried {day_s}. 'peak' applies the catalogue's UTC day/hour multiplier (end "
            "exclusive); muse-ember-1.1-free is $0 for both providers. Generated by "
            "scripts/opencode_prices.py.")
    return {"_note": note, "version": version, "models": models}


def diff_summary(old_models, new_models):
    added = sorted(set(new_models) - set(old_models))
    changed = sorted(k for k in set(new_models) & set(old_models) if new_models[k] != old_models[k])
    unchanged = len(set(new_models) & set(old_models)) - len(changed)
    removed = sorted(set(old_models) - set(new_models))
    return {"added": added, "changed": changed, "unchanged": unchanged, "removed": removed}


def fetch(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "athrBOX-opencode-prices/1"})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Update OpenCode model entries in probe/pricing.json")
    ap.add_argument("--check", action="store_true", help="print the diff summary without writing")
    ap.add_argument("--out", default=str(PRICE_PATH), help="pricing.json path (default: probe/pricing.json)")
    ap.add_argument("--go-url", default=GO_URL)
    ap.add_argument("--zen-url", default=ZEN_URL)
    args = ap.parse_args(argv)
    path = Path(args.out)
    existing = json.loads(path.read_text(encoding="utf-8"))
    new = build_pricing(existing, fetch(args.go_url), fetch(args.zen_url),
                        datetime.now(timezone.utc).date())
    summary = diff_summary(existing.get("models") or {}, new["models"])
    print(f"pricing version {existing.get('version')} -> {new['version']}")
    print(f"models added {len(summary['added'])}, changed {len(summary['changed'])}, "
          f"unchanged {summary['unchanged']}, removed {len(summary['removed'])}")
    for label in ("added", "changed", "removed"):
        if summary[label]:
            print(f"  {label}: {', '.join(summary[label])}")
    if args.check:
        print("check: not written")
        return 0
    path.write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
