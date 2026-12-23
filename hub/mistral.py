"""Mistral Vibe quota (CONTRACT §1.1 "Mistral Vibe quota"): the hub polls Mistral's documented budget endpoint.

GET https://api.mistral.ai/v1/billing/budget with an API key from an env var (default MISTRAL_API_KEY)
answers `vibe_budget`: the monthly allowance, and in `windows` the shorter ones inside it (`week`, on
some plans `5h`). They become quota rows for one fixed account (ACCOUNT; give it a code in [accounts]).
`api_budget` is the pay-per-use API allowance, not the Vibe plan, and is not read.

While the key is set, the page shows this account's Vibe windows only, not the monthly one a probe
relays from Paseo (hub/page.py). Fail-closed and never logs the key, like hub/opencode.py.
"""
import os
from datetime import datetime, timezone

from . import ingest, monitors, opencode

URL = "https://api.mistral.ai/v1/billing/budget"
ACCOUNT = "a_mistral_vibe"
AGENT = "mistral-vibe"
WINDOWS = {"5h": "5h", "week": "7d", "month": "30d"}


def key(cfg):
    return os.environ.get((cfg.get("mistral") or {}).get("key_env", "MISTRAL_API_KEY")) or None


def collect(conn, cfg, now=None):
    k = key(cfg)
    if not k:
        return {"skipped": "not configured"}
    body = monitors._get((cfg.get("mistral") or {}).get("url", URL), {"Authorization": "Bearer " + k})
    budget = body.get("vibe_budget") if isinstance(body, dict) else None
    if not isinstance(budget, dict):
        raise ValueError("mistral: unexpected response")
    if budget.get("included") is False:             # a plan without Vibe: its 0% is not a quota
        raise ValueError("mistral: no Vibe allowance")
    sampled = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # The month comes from the budget itself: `windows` is an optional field and only repeats it.
    meters = [("month", budget.get("usage_percentage"), budget.get("reset_at"))]
    listed = budget.get("windows")
    meters += [(w.get("name"), w.get("usage_percentage"), w.get("resets_at"))
               for w in (listed if isinstance(listed, list) else []) if isinstance(w, dict) and w.get("name") != "month"]
    rows = []
    for name, pct, resets in meters:
        window = WINDOWS.get(name) if isinstance(name, str) else None
        if window is None or isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 <= pct <= 100:
            continue                                # a meter we cannot read is left out, never guessed
        try:
            reset = ingest._zulu(resets, "resets_at")
        except ingest.Rejected:                     # null: a window that starts with the next request
            continue
        rows.append((ACCOUNT, AGENT, window, sampled, float(pct), reset, None))
    if not rows:
        raise ValueError("mistral: no readable meter")
    with conn:
        conn.executemany("INSERT OR IGNORE INTO quota(account, agent, window, sampled_at, used_pct, resets_at, machine) "
                         "VALUES(?,?,?,?,?,?,?)", rows)
    return {"windows": len(rows)}


def run(conn, cfg):
    return opencode.run(conn, cfg, collect)
