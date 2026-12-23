"""OpenCode Go quota (CONTRACT §1.1 "OpenCode Go quota"): the hub polls Go's documented usage endpoint.

GET https://opencode.ai/inference/go/v1/usage with the Go key from an env var (default
OPENCODE_GO_KEY) answers one meter per limit: `rolling` (the 5-hour limit), `weekly` and `monthly`,
each {status, percent, resetsAt}. They become quota rows for one fixed account (ACCOUNT; give it a code
in [accounts]) plus the plan "Go", which a successful answer implies (keys without Go get HTTP 403).

While the key is set, the page shows this account's OpenCode windows and plan only, not the ones a
probe relays from Paseo (hub/page.py), so one subscription never shows as two accounts.

Fail-closed: no key means skipped; an HTTP error, a timeout or an unexpected shape stores nothing
(the previous samples stay). Only OpenCode's own "no Go plan" answer (HTTP 403, EntitlementError) removes
the stored plan, and the page then hides this account's quota until a plan answers again. The key is never logged; errors are reported by type and status only.
"""
import json
import os
import urllib.error
from datetime import datetime, timezone

from . import ingest, monitors

URL = "https://opencode.ai/inference/go/v1/usage"
ACCOUNT = "a_opencode_go"
PLAN = "Go"
WINDOWS = {"rolling": "5h", "weekly": "7d", "monthly": "30d"}


def key(cfg):
    o = cfg.get("opencode_go") or {}
    return os.environ.get(o.get("key_env", "OPENCODE_GO_KEY")) or None


def collect(conn, cfg, now=None):
    k = key(cfg)
    if not k:
        return {"skipped": "not configured"}
    try:
        body = monitors._get((cfg.get("opencode_go") or {}).get("url", URL), {"Authorization": "Bearer " + k})
    except urllib.error.HTTPError as e:
        if not _no_plan(e):
            raise
        with conn:
            conn.execute("DELETE FROM plans WHERE account=? AND agent='opencode'", (ACCOUNT,))
        return {"skipped": "no Go plan"}
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        raise ValueError("opencode: unexpected response")
    now = now or datetime.now(timezone.utc)
    sampled = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    for name, window in WINDOWS.items():
        m = usage.get(name)
        pct = m.get("percent") if isinstance(m, dict) else None
        if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0 <= pct <= 100:
            continue                                # a meter we cannot read is left out, never guessed
        try:
            reset = ingest._zulu(m.get("resetsAt"), "resetsAt")
        except ingest.Rejected:
            continue
        rows.append((ACCOUNT, "opencode", window, sampled, float(pct), reset, None))
    if not rows:
        raise ValueError("opencode: no readable meter")
    with conn:
        conn.executemany("INSERT OR IGNORE INTO quota(account, agent, window, sampled_at, used_pct, resets_at, machine) "
                         "VALUES(?,?,?,?,?,?,?)", rows)
        conn.execute("INSERT INTO plans(account, agent, plan, seen) VALUES(?,?,?,?) ON CONFLICT(account, agent) "
                     "DO UPDATE SET plan=excluded.plan, seen=excluded.seen", (ACCOUNT, "opencode", PLAN, now.timestamp()))
    return {"windows": len(rows)}


def _no_plan(e):
    """True only for OpenCode's own answer; a proxy or firewall can send a 403 too."""
    if e.code != 403:
        return False
    with e:
        try:
            return json.loads(e.read())["error"]["type"] == "EntitlementError"
        except (ValueError, KeyError, TypeError):
            return False


def run(conn, cfg, collect=collect):
    """collect() (this source's, or hub/mistral.py's), but a failure is one line with no secret in it and never stops the other sources."""
    try:
        return collect(conn, cfg)
    except Exception as e:
        conn.rollback()
        if hasattr(e, "close"):                     # an HTTPError holds the response open
            e.close()
        return {"error": type(e).__name__ + (f" {e.code}" if isinstance(getattr(e, "code", None), int) else "")}
