"""Quota samples for athrBOX.probe/1 `quota` (CONTRACT §1, §1.1 "Quota").

Claude: the statusline tap (scripts/statusline-tap.sh) appends the statusline's
`rate_limits` to a JSONL file. Codex: token_count events in its transcripts carry
`rate_limits`. Antigravity: its statusline tap (scripts/agy-statusline-tap.sh) appends
the `quota` buckets and `plan_tier`. Paseo: the locally running daemon's cached usage
reports (probe/paseo.py) add the windows of every agent it follows, OpenCode included.
Idle sessions report stale (lower) values, and usage only grows within
one reset window, so each window is reported as a running maximum.

The exception is a reset inside a window (the user resets the limit by hand: usage falls,
the reset time stays). A session that reports a value different from its own last one has
news; when one session has such news well below the maximum twice, a minute or more apart,
the window was reset and the maximum starts again there (see _envelope).
"""
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import paseo

UTC = timezone.utc
CLAUDE_WINDOWS = {"five_hour": "5h", "seven_day": "7d"}
CODEX_WINDOWS = {300: "5h", 10080: "7d"}
# Gemini models only; the "3p-5h" / "3p-weekly" buckets (third-party models in Antigravity) would share
# the (account, agent, window) key, so they are not read.
AGY_WINDOWS = {"gemini-5h": "5h", "gemini-weekly": "7d"}


def _zulu(epoch):
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def account_code(raw, salt):
    """Salted hash of an account identifier; the identifier itself never leaves the machine."""
    if not raw:
        return "a_unknown"
    return "a_" + hashlib.sha256(f"{salt}\0{raw}".encode("utf-8")).hexdigest()[:8]


def _read_json(path):
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def claude_account():
    oa = _read_json("~/.claude.json").get("oauthAccount") or {}
    return oa.get("accountUuid") or oa.get("organizationUuid")


_PLAN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .+-]{0,39}")


def plan_label(raw):
    """A plan code as a short display name, or None: "self_serve_business_x" -> "Business X". Generic on
    purpose (no marketing names are made up); only letters, digits, space, '.', '+', '-' pass."""
    if not isinstance(raw, str):
        return None
    words = [w for w in re.split(r"[_\s]+", raw.strip()) if w]
    if words[:2] == ["self", "serve"]:
        words = words[2:]
    s = " ".join(w if any(c.isupper() for c in w) else w.capitalize() for w in words)[:40].strip()
    return s if _PLAN.fullmatch(s) and s.lower() not in ("unknown", "none", "null") else None


def claude_plan():
    """(plan, seen epoch or None): the plan Claude Code shows for the login (only these keys are read;
    oauthAccount also holds the e-mail and names): its display name, else the organisation type without
    "claude_". seen: when Claude Code last fetched the profile (profileFetchedAt, epoch ms)."""
    oa = _read_json("~/.claude.json").get("oauthAccount") or {}
    org = oa.get("organizationType")
    fetched = oa.get("profileFetchedAt")
    ok = isinstance(fetched, (int, float)) and not isinstance(fetched, bool) and 0 < fetched / 1000 < time.time() + 86400
    seen = fetched / 1000 if ok else None       # odd (inf, wrong unit, far future): unknown, never a crash
    return (plan_label(oa.get("planDisplayName")) or plan_label(org[7:] if isinstance(org, str)
                                                                and org.startswith("claude_") else org)), seen


def codex_account():
    return (_read_json("~/.codex/auth.json").get("tokens") or {}).get("account_id")


DROP = 5            # points that count as far from the maximum: less is two sessions reporting a moment apart
HOLD = 60           # seconds a far value must last: a session that wakes shows an old number for a second or two


def _envelope(samples):
    """samples: (sampledAt epoch, window, usedPct, resetsAt epoch[, session]). Per (window, resetsAt): a running
    maximum, the points where it rises, and its last point.

    A reset inside the window is read from "news" only: a session reporting a value different from its own last
    one. News DROP or more below the maximum puts that session in doubt; when the same session has news that low
    again HOLD seconds or more later, and nobody had news that was not low in between, the window was reset: the
    old run is closed on its last point and the maximum starts again from that value. (One low value is not
    enough: a waking session first shows a number from earlier, then corrects it.)
    Every other sample (a session's first, a repeat, one without a session id) can only raise the maximum, and
    after a reset is not read at all, as it may be a number from before the reset. After a reset, news far above
    the maximum is taken at once from a session already heard in the new run, and from any other session only
    once it has lasted HOLD seconds in the same way."""
    out, st = [], {}
    for t, w, pct, reset, *rest in sorted(samples, key=lambda x: x[:4]):
        sid = rest[0] if rest else None
        k = (w, round(reset / 60))                     # reset times jitter by seconds
        z = st.setdefault(k, {"best": -1, "last": None, "prev": {}, "reset": False, "doubt": {}, "run": set()})
        prev = z["prev"].get(sid) if sid else None
        if sid:
            z["prev"][sid] = pct
        take = False
        if prev is None or pct == prev:                # not news: raise only, and only while no reset was seen
            take = not z["reset"] and pct > z["best"]
        else:
            side = (0 if z["best"] < 0 else -1 if pct <= z["best"] - DROP
                    else 1 if z["reset"] and sid not in z["run"] and pct >= z["best"] + DROP else 0)
            if not side:
                z["doubt"], take = {}, pct > z["best"]
                z["run"].add(sid)
            elif z["doubt"].get(sid, (0, 0))[0] != side:
                z["doubt"][sid] = (side, t)
            elif t - z["doubt"][sid][1] >= HOLD:       # it lasted: the window was reset (or, after one, really is that high)
                if side < 0:
                    out.append(z["last"])              # the last point before the fall
                    z.update(reset=True, run=set())
                z["doubt"], z["best"], take = {}, -1, True
                z["run"].add(sid)
        if take:
            z["best"] = pct
            out.append((t, w, pct, reset))
        if z["best"] >= 0:
            z["last"] = (t, w, z["best"], reset)
    out += [z["last"] for z in st.values() if z["last"]]
    # one point per reported second and window (the hub keeps the first it gets): the later one wins
    return sorted({(int(t), w): (t, w, pct, reset) for t, w, pct, reset in sorted(set(out))}.values())


def claude_samples(paths, since):
    raw = []
    for p in paths:
        p = Path(p).expanduser()
        if not p.exists():
            continue
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                    ts = float(rec["ts"])
                    rl = rec["sample"]["r"]
                    sid = rec["sample"].get("s") if isinstance(rec["sample"].get("s"), str) else None
                except (ValueError, KeyError, TypeError):
                    continue
                if ts < since or not isinstance(rl, dict):
                    continue
                for key, w in CLAUDE_WINDOWS.items():
                    v = rl.get(key)
                    if isinstance(v, dict) and isinstance(v.get("used_percentage"), (int, float)) \
                            and isinstance(v.get("resets_at"), (int, float)):
                        raw.append((ts, w, float(v["used_percentage"]), float(v["resets_at"]), sid))
    return _envelope(raw)


def codex_samples(roots, since):
    return _envelope(_codex_scan(roots, since)[0])


def _codex_scan(roots, since):
    """(raw samples, (epoch, plan_type) of the newest rate_limits that names one, or (0, None))."""
    raw, plan = [], (0, None)
    for root in roots:
        root = Path(root).expanduser()
        if not root.is_dir():
            continue
        for f in root.rglob("*.jsonl"):
            try:
                if f.stat().st_mtime < since:
                    continue
            except OSError:
                continue
            with open(f, "rb") as fh:
                for line in fh:
                    if b'"rate_limits"' not in line:
                        continue
                    try:
                        rec = json.loads(line)
                        rl = rec["payload"]["rate_limits"]
                        ts = _epoch(rec["timestamp"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if ts < since or not isinstance(rl, dict):
                        continue
                    if isinstance(rl.get("plan_type"), str) and ts >= plan[0]:
                        plan = (ts, rl["plan_type"])
                    for slot in ("primary", "secondary"):
                        v = rl.get(slot)
                        if not isinstance(v, dict):
                            continue
                        w = CODEX_WINDOWS.get(v.get("window_minutes"))
                        if w and isinstance(v.get("used_percent"), (int, float)) and isinstance(v.get("resets_at"), (int, float)):
                            raw.append((ts, w, float(v["used_percent"]), float(v["resets_at"]), str(f)))      # one transcript = one session
    return raw, plan


def antigravity_samples(paths, since, now=None):
    """(raw samples, account hash or None, (epoch, plan_tier)) from the Antigravity tap. Only the samples and the
    plan of the newest account are kept (a login switch would mix two accounts). A bucket whose reset time is not
    after the sample (the 1970 placeholder of an unused bucket) is no window. A line dated more than a day ahead
    (a clock that was wrong, or a corrupt line) is skipped, so it cannot pin the account or plan."""
    limit = (now or time.time()) + 86400
    rows, acct, plans = [], (0, None), {}
    for p in paths:
        p = Path(p).expanduser()
        if not p.exists():
            continue
        with open(p, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                    ts = float(rec["ts"])
                    smp = rec["sample"]
                    q = smp.get("q") or {}
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                if not since <= ts <= limit or not isinstance(q, dict):
                    continue
                a = smp.get("a") if isinstance(smp.get("a"), str) and smp.get("a") else None
                sid = smp.get("s") if isinstance(smp.get("s"), str) and smp.get("s") else None
                if a and ts >= acct[0]:
                    acct = (ts, a)
                if a and isinstance(smp.get("p"), str) and ts >= plans.get(a, (0,))[0]:
                    plans[a] = (ts, smp["p"])
                for key, w in AGY_WINDOWS.items():
                    v = q.get(key)
                    if not isinstance(v, dict):
                        continue
                    f = v.get("remaining_fraction")
                    try:
                        reset = _epoch(v["reset_time"])
                    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                        continue
                    if isinstance(f, (int, float)) and not isinstance(f, bool) and 0 <= f <= 1 and reset > ts:
                        rows.append((a, (ts, w, round((1 - f) * 100, 2), reset, sid)))
    raw = [r for a, r in rows if a == acct[1]]
    return raw, acct[1], plans.get(acct[1], (0, None))


def collect(cfg, days=8, now=None):
    return collect_with_plans(cfg, days, now)[0]


def collect_with_plans(cfg, days=8, now=None, warn=None):
    """(quota samples, plans). plans: one {"account", "agent", "plan", "seenAt"} per agent whose plan is
    known here (CONTRACT §1.1 "Plans"); Antigravity's comes from its statusline tap. seenAt: when the
    plan was observed (Codex: its transcript line; Claude: the profile fetch, else now), so that between
    machines the newest observation wins, not the last report.

    Paseo's cached reports add their own samples and plans beside these (CONTRACT §1.1 "Paseo quota"):
    every sample keeps the time the daemon fetched it, so the hub's latest-sample rule lets the fresher
    source win without any precedence here. `warn` receives one human line per skipped reason."""
    now = now if now is not None else time.time()
    since = now - days * 86400
    salt = cfg.get("account_salt", "athrBOX")
    raw, (codex_seen, codex_plan) = _codex_scan(cfg["codex_roots"], since)
    agy_raw, agy_account, (agy_seen, agy_plan) = antigravity_samples(cfg.get("antigravity_quota_samples", []), since, now)
    out, plans = [], {}
    for agent, account, samples, (plan, seen) in (
            ("claude-code", claude_account(), claude_samples(cfg.get("claude_quota_samples", []), since), claude_plan()),
            ("codex", codex_account(), _envelope(raw), (plan_label(codex_plan), codex_seen)),
            ("antigravity", agy_account, _envelope(agy_raw), (plan_label(agy_plan), agy_seen))):
        code = account_code(account, salt)
        out += [{"account": code, "agent": agent, "window": w, "usedPct": pct,
                 "resetsAt": _zulu(reset), "sampledAt": _zulu(t)} for t, w, pct, reset in samples]
        if plan and account:
            plans[code, agent] = (seen if seen is not None else float(now), plan)
    rows = {(r["account"], r["agent"], r["window"], r["sampledAt"]): r for r in out}
    paseo_samples, paseo_plans = paseo.collect(cfg, now=now, warn=warn)
    for account, agent, window, pct, reset, sampled in paseo_samples:
        try:
            row = {"account": account_code(account, salt), "agent": agent, "window": window, "usedPct": pct,
                   "resetsAt": _zulu(reset), "sampledAt": _zulu(sampled)}
        except (OverflowError, ValueError, OSError):            # a daemon with an odd clock never stops the push
            continue
        rows[row["account"], agent, window, row["sampledAt"]] = row
    for account, agent, plan, seen in paseo_plans:
        label = plan_label(plan)
        if label and account:
            code = account_code(account, salt)
            if seen >= plans.get((code, agent), (0, ""))[0]:     # between sources the newer sighting wins
                plans[code, agent] = (seen, label)
    return list(rows.values()), _plan_rows(plans, now)


def _plan_rows(plans, now):
    """The plans envelope, one row per (account, agent); an odd observation time becomes now (a bad
    clock never stops the push)."""
    rows, fallback = [], _zulu(now)
    for (code, agent), (seen, label) in sorted(plans.items()):
        try:
            at = _zulu(seen)
        except (OverflowError, ValueError, OSError):
            at = fallback
        rows.append({"account": code, "agent": agent, "plan": label, "seenAt": at})
    return rows
