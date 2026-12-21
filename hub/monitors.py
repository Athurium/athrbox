"""Machine and service status (PLAN §1 "Machines and services"): Beszel, Uptimepage and a read-only
Docker API (docker-socket-proxy). All read-only; credentials come from env vars.

Each source owns its own table and replaces it completely after a successful run, so things that
disappear (a removed container, an unmapped system) disappear here too. A
failing source is rolled back and leaves its previous data; it never stops the other sources.

Machine codes: Beszel systems are kept only when `[beszel.map]` gives them a code, so real host
names of unmapped systems never enter the store. Service and monitor names are stored
as-is in this private store; the public export masks them (CONTRACT §3; S10/S11 acceptance).

History: Beszel's 20-minute buckets for the last 25 hours (the page shows 24 hours).
"""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import db

UTC = timezone.utc
GIB, MIB = 1024 ** 3, 1024 ** 2
DOCKER_STATE = {"running": "up", "exited": "down", "dead": "down", "restarting": "down", "paused": "paused",
                "created": "unknown", "removing": "unknown"}
PB_ID = re.compile(r"[a-z0-9]{15}")
UP_ID = re.compile(r"[0-9a-fA-F-]{36}")
# "degraded" has no equivalent in CONTRACT: neither up nor down is claimed
UP_STATUS = {"up": "up", "down": "down", "error": "down"}
FRESH = timedelta(minutes=5)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: they would carry the Authorization header to another host."""

    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _get(url, headers=None, data=None, timeout=20):
    h = {"User-Agent": "athrBOX-hub", "Accept": "application/json", **(headers or {})}
    if data is not None:
        data = json.dumps(data).encode("utf-8")
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if data is not None else "GET")
    with _OPENER.open(req, timeout=timeout) as r:
        body = json.loads(r.read() or b"null")
    if body is None:
        raise ValueError("empty response")
    return body


def _pb_time(dt):
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")


def _zulu_from_pb(s):
    """PocketBase time '2026-11-17 06:00:00.123Z' -> ISO Z."""
    return datetime.fromisoformat(s.replace(" ", "T").replace("Z", "+00:00")).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pb_list(base, coll, auth, **params):
    """All records of a PocketBase collection query, following pagination."""
    page, out = 1, []
    while True:
        q = urllib.parse.urlencode({"perPage": 200, "page": page, **params})
        res = _get(f"{base}/api/collections/{coll}/records?{q}", auth)
        out += res.get("items") or []
        total = int(res.get("totalPages") or 1)
        if page >= total:
            return out
        if page >= 50:
            raise OverflowError(f"{coll}: more than 50 pages")   # fail loudly rather than truncate
        page += 1


# ------------------------------------------------------------------------------ Beszel
def beszel(conn, cfg):
    b = cfg.get("beszel") or {}
    pw = os.environ.get(b.get("password_env", "BESZEL_PASSWORD"))
    if not b.get("url") or not pw:
        return {"skipped": "not configured"}
    base = b["url"].rstrip("/")
    token = None
    for coll in ("users", "_superusers"):
        try:
            token = _get(f"{base}/api/collections/{coll}/auth-with-password",
                         data={"identity": b["user"], "password": pw})["token"]
            break
        except urllib.error.HTTPError:
            continue
    if not token:
        raise PermissionError("beszel login failed")
    auth = {"Authorization": token}
    mapping = b.get("map", {})
    now = datetime.now(UTC)
    since = _pb_time(now - timedelta(hours=25))
    state, stats, containers, unmapped, current = [], [], [], 0, {}
    for s in _pb_list(base, "systems", auth):
        code = mapping.get(s.get("name"))
        if not code or not PB_ID.fullmatch(str(s.get("id"))):
            unmapped += 1                       # never store unmapped real host names
            continue
        info = s.get("info") or {}
        state.append((code, s.get("status"), info.get("u"), time.time()))
        for rec in _pb_list(base, "system_stats", auth, sort="created",
                            filter=f"system='{s['id']}' && type='20m' && created>'{since}'"):
            st = rec.get("stats") or {}
            g = lambda k: None if st.get(k) is None else st[k] * GIB
            stats.append((code, _zulu_from_pb(rec["created"]), st.get("cpu"), g("mu"), g("m"), g("du"), g("d")))
        # Current values: the latest 1-minute record (the 20m series above only feeds the 24h history and
        # lags up to 20 minutes; a new system has no 20m record for its first 20 minutes).
        last = _get(f"{base}/api/collections/system_stats/records?" + urllib.parse.urlencode({
            "perPage": 1, "sort": "-created",
            "filter": f"system='{s['id']}' && type='1m' && created>'{_pb_time(now - FRESH)}'"}), auth).get("items") or []
        if last:
            st = last[0].get("stats") or {}
            g = lambda k: None if st.get(k) is None else st[k] * GIB
            current[code] = {"t": _zulu_from_pb(last[0]["created"]), "cpu": st.get("cpu"),
                             "mu": g("mu"), "m": g("m"), "du": g("du"), "d": g("d")}
        latest = _get(f"{base}/api/collections/container_stats/records?" + urllib.parse.urlencode({
            "perPage": 1, "sort": "-created",
            "filter": f"system='{s['id']}' && type='1m' && created>'{_pb_time(now - FRESH)}'"}), auth).get("items") or []
        for c in (latest[0].get("stats") or []) if latest else []:
            if c.get("n"):
                containers.append((code, c["n"], c.get("c"), None if c.get("m") is None else c["m"] * MIB))
    with conn:
        conn.execute("DELETE FROM machine_state")
        conn.executemany("INSERT INTO machine_state VALUES(?,?,?,?)", state)
        conn.execute("DELETE FROM machine_stats")
        conn.executemany("INSERT OR REPLACE INTO machine_stats VALUES(?,?,?,?,?,?,?)", stats)
        conn.execute("DELETE FROM container_stats")
        conn.executemany("INSERT OR REPLACE INTO container_stats VALUES(?,?,?,?)", containers)
        db.put(conn, "beszel.now", json.dumps(current))     # kv, not a table: no schema change
        db.put(conn, "beszel.unmapped", str(unmapped))      # a count only: the page warns, never a name
    return {"systems": len(state), "unmapped": unmapped, "points": len(stats), "current": len(current),
            "containers": len(containers)}


# ------------------------------------------------------------------------------ Uptimepage
def uptimepage(conn, cfg):
    """Read-only (scope targets:read): the monitor list, then each monitor's latest result and 24 h uptime."""
    u = cfg.get("uptimepage") or {}
    token = os.environ.get(u.get("token_env", "UPTIMEPAGE_TOKEN"))
    if not u or not token:
        return {"skipped": "not configured"}
    base = u.get("url", "https://app.uptimepage.dev").rstrip("/") + "/api/v1/targets"
    auth = {"Authorization": "Bearer " + token}
    if u.get("org"):
        auth["X-Uptimepage-Org"] = u["org"]
    res = _get(f"{base}?limit=200", auth)
    if res.get("has_more"):
        raise OverflowError("uptimepage: more than 200 monitors")   # fail loudly rather than truncate
    rows = []
    for m in res["items"]:
        mid = str(m["id"])
        if not UP_ID.fullmatch(mid):
            raise ValueError("uptimepage: unexpected monitor id")
        status, ratio = "paused", None
        if m.get("enabled"):
            last = _get(f"{base}/{mid}/results?limit=1", auth)["items"]
            if last:
                status = UP_STATUS.get(last[0].get("status"), "unknown")
            else:   # a heartbeat that was never pinged has no results
                status = "pending" if (m.get("check") or {}).get("type") == "heartbeat" else "unknown"
            ratio = _get(f"{base}/{mid}/uptime", auth).get("uptime_pct")
        rows.append((mid, m.get("name") or mid, u.get("machine"), status, None if ratio is None else round(ratio, 2)))
    with conn:
        conn.execute("DELETE FROM monitors")
        conn.executemany("INSERT OR REPLACE INTO monitors VALUES(?,?,?,?,?)", rows)
    return {"monitors": len(rows)}


# ------------------------------------------------------------------------------ Docker (read-only proxy)
def docker(conn, cfg):
    d = cfg.get("docker") or {}
    if not d.get("url") or not d.get("machine"):
        return {"skipped": "not configured (needs url and machine)"}
    rows = []
    for c in _get(d["url"].rstrip("/") + "/containers/json?all=1"):
        name = ((c.get("Names") or [None])[0] or "").lstrip("/") or str(c.get("Id", ""))[:12] or "?"
        rows.append((d["machine"], name, DOCKER_STATE.get(c.get("State"), "unknown")))
    with conn:
        conn.execute("DELETE FROM container_state")     # one [docker] source: a renamed machine leaves no rows behind
        conn.executemany("INSERT OR REPLACE INTO container_state VALUES(?,?,?)", rows)
    return {"containers": len(rows)}


def collect(conn, cfg):
    out = {}
    for name, fn in (("beszel", beszel), ("uptimepage", uptimepage), ("docker", docker)):
        try:
            out[name] = fn(conn, cfg)
        except Exception as e:                     # one source never stops the others
            conn.rollback()
            out[name] = {"error": type(e).__name__}
    return out
