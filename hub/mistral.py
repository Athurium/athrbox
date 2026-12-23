"""Mistral Vibe quota (CONTRACT §1.1 "Mistral Vibe quota"): the hub polls Mistral's documented budget endpoint.

GET https://api.mistral.ai/v1/billing/budget with an API key from an env var (default MISTRAL_API_KEY)
answers `vibe_budget`: the monthly allowance, and in `windows` the shorter ones inside it (`week`, on
some plans `5h`). They become quota rows for one fixed account (ACCOUNT; give it a code in [accounts]).
`api_budget` is the plan's separate monthly allowance for direct API calls, not Vibe usage: window `api-30d`.
GET /v1/billing/subscription names the plan (PLANS).

While the key is set, the page shows this account's Vibe windows only, not the monthly one a probe
relays from Paseo (hub/page.py). Fail-closed and never logs the key, like hub/opencode.py.
"""
import os
from datetime import datetime, timezone

from . import ingest, monitors, opencode

URL = "https://api.mistral.ai/v1/billing/budget"
ACCOUNT = "a_mistral_vibe"
AGENT = "mistral-vibe"
WINDOWS = {"5h": "5h", "week": "7d", "month": "30d", "api_month": "api-30d"}
# Mistral's plan codes under the names it sells them by, as in Vibe's own code (3.2.8); another code is not shown.
PLANS = {"FREE": "Free", "INDIVIDUAL": "Pro", "MAX": "Max", "EDU": "Student", "TEAM": "Team"}


def key(cfg):
    return os.environ.get((cfg.get("mistral") or {}).get("key_env", "MISTRAL_API_KEY")) or None


def collect(conn, cfg, now=None):
    k = key(cfg)
    if not k:
        return {"skipped": "not configured"}
    url, auth = (cfg.get("mistral") or {}).get("url", URL), {"Authorization": "Bearer " + k}
    body = monitors._get(url, auth)
    budget = body.get("vibe_budget") if isinstance(body, dict) else None
    if not isinstance(budget, dict):
        raise ValueError("mistral: unexpected response")
    now = now or datetime.now(timezone.utc)
    sampled = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    # The month comes from the budget itself: `windows` is an optional field and only repeats it.
    # A budget the plan does not include is left out: its 0% is not a quota.
    meters = [(name, b.get("usage_percentage"), b.get("reset_at"))
              for name, b in (("month", budget), ("api_month", body.get("api_budget")))
              if isinstance(b, dict) and b.get("included") is not False]
    listed = budget.get("windows") if budget.get("included") is not False else None
    meters += [(w.get("name"), w.get("usage_percentage"), w.get("resets_at"))
               for w in (listed if isinstance(listed, list) else []) if isinstance(w, dict) and w.get("name") in ("week", "5h")]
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
    return {"windows": len(rows), **opencode.run(conn, cfg, lambda *_: _plan(conn, url, auth, now))}


def _plan(conn, url, auth, now):
    """Store the plan name. Run on its own after the quota is saved: a failure here never costs a sample."""
    body = monitors._get(url.rsplit("/", 1)[0] + "/subscription", auth)
    code = body.get("plan_name") if isinstance(body, dict) else None
    plan = PLANS.get(code) if isinstance(code, str) else None
    if plan is None:
        raise ValueError("mistral: unknown plan")
    with conn:
        conn.execute("INSERT INTO plans(account, agent, plan, seen) VALUES(?,?,?,?) ON CONFLICT(account, agent) "
                     "DO UPDATE SET plan=excluded.plan, seen=excluded.seen", (ACCOUNT, AGENT, plan, now.timestamp()))
    return {"plan": plan}


def run(conn, cfg):
    return opencode.run(conn, cfg, collect)
