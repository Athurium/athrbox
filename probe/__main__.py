"""athrBOX-probe command line.

    python -m probe [--config FILE] scan               # update the local request cache
    python -m probe [--config FILE] report [--days N]  # print a athrBOX.probe/1 report (usage part)
    python -m probe [--config FILE] daily [--days N]   # local-time daily totals, for checking by hand
    python -m probe [--config FILE] push [--days N]    # scan + report + POST to the hub
    python -m probe [--config FILE] push --every 900   # stay running: push, wait, repeat (launchd KeepAlive)

Config (TOML, optional; defaults shown):
    machine = "A"                       # this machine's code
    tz = "Asia/Tokyo"                   # only used by `daily`; the hub cuts days itself
    state = "~/.athrBOX/probe.sqlite"
    claude_roots = ["~/.claude/projects"]
    codex_roots = ["~/.codex/sessions"]
    antigravity_roots = ["~/.gemini/antigravity-cli/conversations"]
    opencode_db = "~/.local/share/opencode/opencode.db"   # one database for all OpenCode sessions
    qoder_roots = ["~/.qoder/projects"]
    vibe_roots = ["~/.vibe/logs/session/unified"]         # Mistral Vibe: one folder per session
    claude_quota_samples = []           # statusline tap output files (scripts/statusline-tap.sh)
    antigravity_quota_samples = []      # Antigravity statusline tap output (scripts/agy-statusline-tap.sh)
    paseo_home = "~/.paseo"             # Paseo's home; its cached usage reports add quota for every
                                        # agent it follows (empty string = collector off)
    paseo_url = "ws://127.0.0.1:6767/ws"  # only when the daemon listens elsewhere
    account_salt = "athrBOX"           # use the same random value on every machine
    git_roots = []                      # directories holding repositories (one level deep)
    author_emails = []                  # only commits by these authors are reported
    git_days = 60
    jobs = []                           # [{name, path, ok = "success regex"}]
    hub_url = "https://ingest.<domain>"     # Pangolin ingest resource (install-pangolin.md)
    hub_token_file = "~/.athrBOX/hub.token"
    pangolin_token_file = ""                # only when the hub is behind Pangolin: a private file with two
                                             # lines, access-token id then access token; sent as
                                             # P-Access-Token-Id / P-Access-Token headers on every push
    hub_alert_url_file = ""             # only with --every: a private file holding an ntfy-style topic URL;
    hub_alert_after = 2                 # after this many pushes in a row cannot reach the hub, POST an alert
    [ssh_aliases]                       # ssh host alias -> real host, for remote normalization
"""
import argparse
import json
import os
import subprocess
import sys
import time
import tomllib
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import local, logs, pricing, quota, report, state

DEFAULTS = {"machine": "A", "tz": "Asia/Tokyo", "state": "~/.athrBOX/probe.sqlite",
            "claude_roots": ["~/.claude/projects"], "codex_roots": ["~/.codex/sessions"],
            "antigravity_roots": ["~/.gemini/antigravity-cli/conversations"],
            "opencode_db": "~/.local/share/opencode/opencode.db", "qoder_roots": ["~/.qoder/projects"],
            "vibe_roots": ["~/.vibe/logs/session/unified"], "ssh_aliases": {},
            "claude_quota_samples": [], "antigravity_quota_samples": [], "account_salt": "athrBOX",
            "paseo_home": "~/.paseo", "paseo_url": "ws://127.0.0.1:6767/ws",
            "pangolin_token_file": "",
            "hub_alert_url_file": "", "hub_alert_after": 2}
EXIT_UNREACHABLE = 75                   # `push` could not reach the hub at all (EX_TEMPFAIL; not 3, Windows abort())
EXIT_REFUSED = 4                        # the hub answered and refused the report (a crash is 1)


def load_config(path):
    cfg = dict(DEFAULTS)
    if path:
        cfg.update(tomllib.loads(Path(path).expanduser().read_text(encoding="utf-8")))
    return cfg


def cmd_scan(conn, cfg, args):
    for w in logs.sync_warnings(cfg["claude_roots"] + cfg["codex_roots"] + cfg["antigravity_roots"] + cfg["qoder_roots"]
                                + cfg["vibe_roots"]
                                + ([cfg["opencode_db"]] if cfg.get("opencode_db") else [])):
        print("warning:", w, file=sys.stderr)
    pricing_changed = state.get_meta(conn, "pricing") != pricing.VERSION
    if pricing_changed:
        logs.reprice(conn)
        logs.invalidate_db_caches(conn)
    t0 = time.time()
    s = logs.scan(conn, cfg["claude_roots"], cfg["codex_roots"],
                  progress=lambda s: print(f"  … {s['read']} files read, {s['bytes'] / 1e9:.2f} GB, {s['rows']} rows",
                                           file=sys.stderr),
                  antigravity_roots=cfg["antigravity_roots"], opencode_db=cfg.get("opencode_db"),
                  qoder_roots=cfg["qoder_roots"], vibe_roots=cfg["vibe_roots"])
    if pricing_changed:
        state.set_meta(conn, "pricing", pricing.VERSION)
        conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
    print(f"scanned {s['files']} files, read {s['read']} ({s['bytes'] / 1e9:.2f} GB), "
          f"{s['rows']} rows upserted, {n} unique requests, {time.time() - t0:.1f}s")


def warn(message):
    """One collector warning, with the prefix the other collectors use. Never a token or a label."""
    print("warning:", message, file=sys.stderr)


def build_report(conn, cfg, days, rebaseline=False):
    body = report.usage(conn, cfg["machine"], days=days, aliases=cfg["ssh_aliases"])
    if rebaseline:
        body["usage"]["rebaseline"] = True
    body["quota"], body["plans"] = quota.collect_with_plans(cfg, warn=warn)
    body["git"], used = local.git_activity(conn, cfg)
    body["projects"].update(used)
    body["runtimes"] = local.runtimes(cfg)
    body["jobs"] = local.jobs(cfg)
    return report.envelope(cfg["machine"], cfg["tz"], body)


def cmd_report(conn, cfg, args):
    print(json.dumps(build_report(conn, cfg, args.days), ensure_ascii=False, indent=1))


def cmd_push(conn, cfg, args):
    """Scan, build the report and POST it to the hub (CONTRACT §1)."""
    import gzip
    import http.client
    import urllib.error
    import urllib.request
    cmd_scan(conn, cfg, args)
    rep = build_report(conn, cfg, args.days, rebaseline=args.rebaseline)
    token = Path(cfg["hub_token_file"]).expanduser().read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
               "Content-Encoding": "gzip"}
    if cfg.get("pangolin_token_file"):
        plines = [l.strip() for l in
                  Path(cfg["pangolin_token_file"]).expanduser().read_text(encoding="utf-8").splitlines()
                  if l.strip()]
        if len(plines) != 2:
            sys.exit("pangolin_token_file must hold two lines: access-token id, then access token")
        headers["P-Access-Token-Id"] = plines[0]
        headers["P-Access-Token"] = plines[1]
    req = urllib.request.Request(cfg["hub_url"].rstrip("/") + "/ingest", method="POST",
                                 data=gzip.compress(json.dumps(rep).encode("utf-8")),
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            print("pushed:", r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print(f"hub refused ({e.code}): {e.read().decode('utf-8', 'replace')}", file=sys.stderr)
        sys.exit(EXIT_REFUSED)
    except urllib.error.URLError as e:
        print(f"hub unreachable: {e.reason}", file=sys.stderr)
        sys.exit(EXIT_UNREACHABLE)
    except (OSError, http.client.HTTPException) as e:
        print(f"hub connection failed: {type(e).__name__}", file=sys.stderr)
        sys.exit(EXIT_UNREACHABLE)


def cmd_daily(conn, cfg, args):
    tz = ZoneInfo(cfg["tz"])
    since = (datetime.now(tz) - timedelta(days=args.days)).date()
    agg = defaultdict(lambda: [0, 0, 0, 0, 0, 0.0, 0])
    for ts, agent, i, o, cr, w5, w1, cost in conn.execute(
            "SELECT ts, agent, input, output, cache_read, cache_write5m, cache_write1h, cost FROM requests"):
        d = datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(tz).date()
        if d < since:
            continue
        a = agg[(d.isoformat(), agent)]
        a[0] += 1; a[1] += i; a[2] += o; a[3] += cr; a[4] += w5 + w1
        if cost is None:
            a[6] += 1
        else:
            a[5] += cost
    print(f"{'date':10} {'agent':11} {'req':>6} {'input':>11} {'output':>11} {'cacheRead':>13} {'cacheWrite':>12} {'usd':>9} unpriced")
    for (d, agent), a in sorted(agg.items()):
        print(f"{d:10} {agent:11} {a[0]:6} {a[1]:11} {a[2]:11} {a[3]:13} {a[4]:12} {a[5]:9.2f} {a[6]}")


def push_every(argv, seconds, run=subprocess.run, sleep=time.sleep, alert=None):
    """Resident mode for a supervisor that keeps the process alive (macOS launchd KeepAlive, whose
    StartInterval timer was seen to stop firing). One `push` child per cycle, so every cycle runs the
    code now in the clone, and a failed push (exit 1, a crash) is logged by the child and never ends the
    loop: the next try is `seconds` later, not a fast respawn.

    `alert` (a HubAlert or None) hears each cycle's outcome: it raises the alarm when the hub has been
    unreachable for several cycles in a row. The hub's own monitor runs beside the hub, so it cannot
    report the hub's machine being down; this loop, on another machine, can."""
    root = Path(__file__).resolve().parents[1]
    while True:
        code = None
        _log(f"--- {_stamp()}")                # the child's own lines carry no time
        try:
            code = run([sys.executable, "-m", "probe", *argv], cwd=root, check=False, timeout=seconds).returncode
        except subprocess.TimeoutExpired:
            _log(f"{_stamp()} push took longer than {seconds} s: stopped")
        except OSError as e:
            _log(f"{_stamp()} push could not start: {_os_error(e, root)}")
        if code not in (None, 0):
            _log(f"{_stamp()} push exited {code}")
        if alert is not None and code in (0, EXIT_REFUSED, EXIT_UNREACHABLE):
            try:                              # only outcomes that say something about the hub; a crash says nothing
                alert.outcome(code == EXIT_UNREACHABLE)
            except Exception as e:            # the alert must never end the loop
                _log(f"{_stamp()} alert error: {type(e).__name__}")
        sleep(seconds)


def _stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _log(line):
    """One line to the loop's log. A log that cannot be written (disk full, volume gone, stderr closed)
    must not end the loop: there is nowhere left to report that, so the line is dropped."""
    try:
        print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def _os_error(e, root):
    """Why a push could not start: the error, and which of the two paths the start needs is missing
    now (a missing working tree and a missing interpreter both raise FileNotFoundError)."""
    missing = [name for name, path in (("python", sys.executable), ("clone", root)) if not path or not os.path.exists(path)]
    return f"{type(e).__name__} (errno {e.errno}); missing now: {', '.join(missing) or 'nothing'}"


def post_alert(url, title, text, priority):
    """POST one plain-text message to an ntfy-style topic URL. Returns True when it was accepted."""
    import urllib.request
    try:
        req = urllib.request.Request(url, method="POST", data=text.encode("utf-8"),
                                     headers={"Title": title, "Priority": priority, "Tags": "athrBOX",
                                              "Content-Type": "text/plain; charset=utf-8"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return 200 <= r.status < 300
    except Exception as e:                    # never let an alert stop the loop; never echo the URL
        print(f"{_stamp()} alert not sent: {type(e).__name__}", file=sys.stderr, flush=True)
        return False


class HubAlert:
    """Counts pushes in a row that could not reach the hub. At `after` it posts one alert; the first
    push after that which reaches the hub (accepted or refused) posts one 'reachable again'. An alert
    that could not be sent (no network here either) is tried again on the next unreachable push, and
    a 'reachable again' that could not be sent on the next push that reaches the hub.
    The message names only this machine's code and the duration: the topic is a third-party service."""

    def __init__(self, url, machine, seconds, after=2, post=post_alert):
        self.url, self.machine, self.seconds, self.post = url, machine, seconds, post
        self.after = max(1, int(after))
        self.misses = 0
        self.sent = False

    def outcome(self, unreachable):
        if unreachable:
            self.misses += 1
            if self.misses >= self.after and not self.sent:
                mins = self.misses * self.seconds // 60
                print(f"{_stamp()} hub unreachable for {self.misses} pushes: sending an alert",
                      file=sys.stderr, flush=True)
                self.sent = self.post(self.url, "AthuriumBox hub unreachable",
                                      f"{self.machine} could not reach the hub for {self.misses} pushes "
                                      f"in a row (about {mins} min).", "high")
            return
        if self.sent:
            mins = self.misses * self.seconds // 60
            print(f"{_stamp()} hub reachable again: sending the all-clear", file=sys.stderr, flush=True)
            if self.post(self.url, "AthuriumBox hub reachable again",
                         f"{self.machine} reaches the hub again (it was unreachable for about {mins} min).",
                         "default"):
                self.sent = False
        if not self.sent:                     # a pending all-clear keeps the count for its duration
            self.misses = 0


def hub_alert(config_path, seconds):
    """The loop's HubAlert from the config, or None when no alert URL is configured or it cannot be
    read. A broken config only costs the alert: the loop itself must keep running."""
    try:
        cfg = load_config(config_path)
        if not cfg.get("hub_alert_url_file"):
            return None
        url = Path(cfg["hub_alert_url_file"]).expanduser().read_text(encoding="utf-8").strip()
        if not url.startswith("https://"):         # the URL is the secret: never over plain http
            raise ValueError("not an https URL")
        return HubAlert(url, str(cfg["machine"]), seconds, cfg.get("hub_alert_after", 2))
    except Exception as e:
        print(f"{_stamp()} hub alert off: {type(e).__name__}", file=sys.stderr, flush=True)
        return None


def windowless_log(home=None):
    """pythonw.exe (Windows, no console window) sets sys.stdout / sys.stderr to None, so every message
    and traceback would be lost. Then append them to ~/.athrBOX/probe.log instead (rotated at 1 MB).
    With a console nothing changes."""
    if sys.stdout is not None and sys.stderr is not None:
        return None
    path = Path(home or Path.home()) / ".athrBOX" / "probe.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            try:
                path.replace(path.with_name("probe.log.1"))
            except OSError:                   # another run or a scanner holds it (Windows): keep appending
                pass
        f = open(path, "a", encoding="utf-8", buffering=1)
    except OSError:                           # never die silently on the log itself
        f, path = open(os.devnull, "w", encoding="utf-8"), None
    if sys.stdout is None:
        sys.stdout = f
    if sys.stderr is None:
        sys.stderr = f
    print(f"--- {datetime.now().astimezone().isoformat(timespec='seconds')} (no console)", file=f)
    return path


def main(argv=None):
    windowless_log()
    ap = argparse.ArgumentParser(prog="probe")
    ap.add_argument("--config")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan")
    for name in ("report", "daily", "push"):
        p = sub.add_parser(name)
        p.add_argument("--days", type=int, default=3)
        if name == "push":
            p.add_argument("--rebaseline", action="store_true",
                           help="ask the hub to accept shrinking history (needs a newer probe or `hub machine rebaseline`)")
            p.add_argument("--every", type=int, metavar="SECONDS",
                           help="keep running and push every SECONDS (at least 60), each push in a fresh process")
    args = ap.parse_args(argv)
    if getattr(args, "every", None) is not None:
        if args.every < 60:
            ap.error("--every must be at least 60 seconds")
        if args.rebaseline:
            ap.error("--rebaseline is a one-off; run it without --every")
        push_every((["--config", str(Path(args.config).expanduser().resolve())] if args.config else []) + ["push", "--days", str(args.days)],
                   args.every, alert=hub_alert(args.config, args.every))
        return
    cfg = load_config(args.config)
    conn = state.connect(cfg["state"])
    {"scan": cmd_scan, "report": cmd_report, "daily": cmd_daily, "push": cmd_push}[args.cmd](conn, cfg, args)


if __name__ == "__main__":
    main()
