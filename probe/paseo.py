"""Quota samples from the Paseo daemon's cached usage reports (CONTRACT §1.1 "Paseo quota").

Paseo (a local coding-agent supervisor) polls each vendor's usage endpoint on its own schedule and
caches one report per account and source. This module reads those cached reports over the daemon's
local WebSocket and never asks for a refresh: the probe must not trigger vendor API calls, and it
never touches vendor credentials — Paseo owns them.

The daemon is trusted only as far as the contract: an unexpected protocol shape, a refused hello,
a missing `usageSources` feature or a failed request means "no samples this run", never a crash and
never a guess. Nothing printed here carries a token, an account label or a source label.

Protocol (Paseo v0.20 and v0.22, validated against live daemons):
  - v0.22: the daemon publishes an owner Unix socket as `ownerEndpoint` in `<paseo_home>/paseo.pid`
    and admits a connection on it as the owner without any token (only the daemon's user can open
    it), so the hello carries no `auth`;
  - v0.20: no owner socket; the credential is `<paseo_home>/local-credential`, rewritten on every
    daemon start and deleted when it stops, so it is read fresh for every run and ignored afterwards,
    and sent in the hello over TCP to `paseo_url`;
  - a plain HTTP upgrade with `Host: localhost:<port>`; JSON text frames, client frames
    masked, server frames unmasked (RFC 6455, the minimum needed);
  - `hello` names a dedicated client id, then the daemon's first `session/status` carries
    `payload.features.usageSources`; `usage.list_reports.request` (no `forceRefresh`, no `agentId`)
    streams `usage.list_reports.update` frames and ends with `usage.list_reports.response`.
"""
import base64
import hashlib
import json
import math
import os
import re
import socket
import struct
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_HOME = "~/.paseo"
DEFAULT_URL = "ws://127.0.0.1:6767/ws"
CLIENT_ID = "cid_athrBOX_probe"        # dedicated: never the CLI's own id, never a "plugin:" id
REQUEST_ID = "req_athrBOX"
DEADLINE = 15.0                        # seconds for the whole exchange
STALE = 3600                           # a report fetched longer ago than this is not a sample
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_TOKEN = re.compile(r"[A-Za-z0-9._-]{1,40}")

# Paseo source id -> the contract's agent (CONTRACT §0). A source that is not here is skipped:
# an agent the hub does not know rejects the whole report.
# `antigravity-accounts` is the operator's Paseo plugin: one report per extra Antigravity account.
SOURCES = {"claude": "claude-code", "codex": "codex", "antigravity": "antigravity",
           "antigravity-accounts": "antigravity", "opencode-go": "opencode", "opencode": "opencode",
           "mistral-vibe": "mistral-vibe"}
# Paseo window id -> the contract's window id, per agent (CONTRACT §1.1 "Quota windows").
# `rolling` is OpenCode Go's 5-hour limit, `monthly` its billing-cycle allowance (nominal 30 days);
# the 3p-* Antigravity buckets are not read for the same reason the statusline tap skips them.
WINDOWS = {
    "claude-code": {"five_hour": "5h", "weekly": "7d"},
    "codex": {"five_hour": "5h", "weekly": "7d"},
    "antigravity": {"gemini-5h": "5h", "gemini-weekly": "7d", "gemini-monthly": "30d"},
    "opencode": {"rolling": "5h", "weekly": "7d", "monthly": "30d"},
    "mistral-vibe": {"weekly": "7d", "monthly": "30d"},
}


class _Refused(Exception):
    """The exchange did not go the way the protocol says; no samples this run."""


def _read_json(path):
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _epoch(value):
    """An ISO time (with or without a Z) as epoch seconds, or None when it is not one."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    try:
        return dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return None


def credential(home):
    """The daemon's local credential, read fresh: it rotates on every start and vanishes on stop."""
    try:
        token = (Path(home) / "local-credential").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def owner_endpoint(home):
    """Paseo v0.22+: the daemon's owner Unix socket, read fresh from paseo.pid (it moves on restart)."""
    ep = _read_json(Path(home) / "paseo.pid").get("ownerEndpoint")
    return ep if isinstance(ep, str) and ep.startswith("/") else None


class _Socket:
    """The smallest RFC 6455 client the exchange needs: masked text frames out, unmasked in."""

    def __init__(self, sock, buf, deadline):
        self.sock, self.buf, self.deadline = sock, buf, deadline

    def _need(self, n):
        while len(self.buf) < n:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("the deadline passed")
            self.sock.settimeout(left)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("closed")
            self.buf += chunk

    def _send(self, opcode, payload):
        n = len(payload)
        if n < 126:
            head = bytearray([0x80 | opcode, 0x80 | n])
        elif n < 65536:
            head = bytearray([0x80 | opcode, 0x80 | 126]) + struct.pack("!H", n)
        else:
            head = bytearray([0x80 | opcode, 0x80 | 127]) + struct.pack("!Q", n)
        mask = os.urandom(4)
        self.sock.sendall(bytes(head) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def send(self, obj):
        self._send(0x1, json.dumps(obj, separators=(",", ":")).encode("utf-8"))

    def recv(self):
        """One message as bytes, or None when the peer closed (a close frame or the socket)."""
        parts = []
        while True:
            self._need(2)
            b0, b1 = self.buf[0], self.buf[1]
            fin, opcode, length = b0 & 0x80, b0 & 0x0F, b1 & 0x7F
            if b0 & 0x70:
                raise _Refused("a frame with an extension bit set")   # we negotiated none
            offset = 2
            if length == 126:
                self._need(4)
                length, offset = struct.unpack("!H", self.buf[2:4])[0], 4
            elif length == 127:
                self._need(10)
                length, offset = struct.unpack("!Q", self.buf[2:10])[0], 10
            masked = b1 & 0x80
            if masked:
                offset += 4
            if length > 8 << 20:
                raise _Refused("an oversized frame")
            self._need(offset + length)
            payload = self.buf[offset:offset + length]
            if masked:                                              # the daemon does not mask; be harmless
                key = self.buf[offset - 4:offset]
                payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
            self.buf = self.buf[offset + length:]
            if opcode == 0x8:
                return None
            if opcode == 0x9:
                self._send(0xA, payload)
                continue
            if opcode in (0xA, 0x2):
                continue
            if opcode not in (0x0, 0x1):
                raise _Refused("an unknown frame opcode")
            parts.append(payload)
            if fin:
                return b"".join(parts)


def _upgrade(sock, url):
    """HTTP upgrade for ws:// only; returns the bytes that arrived after the response head."""
    parts = urlsplit(url)
    if parts.scheme != "ws" or not parts.hostname:
        raise _Refused("not a ws:// URL")
    port, path = parts.port or 80, parts.path or "/ws"
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    sock.sendall((f"GET {path} HTTP/1.1\r\nHost: localhost:{port}\r\nUpgrade: websocket\r\n"
                  f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                  f"Sec-WebSocket-Version: 13\r\n\r\n").encode("ascii"))
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise _Refused("closed during the upgrade")
        data += chunk
        if len(data) > 65536:
            raise _Refused("an oversized upgrade response")
    head, rest = data.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    status = lines[0].split(" ")
    if len(status) < 2 or status[1] != "101":
        raise _Refused("the daemon did not upgrade the connection")
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")
    if not any(line.lower().replace(" ", "") == "sec-websocket-accept:" + accept.lower()
               for line in lines[1:]):
        raise _Refused("a bad Sec-WebSocket-Accept")
    return rest


def _request_reports(sock, token):
    """The cached reports of one usage request; [] when the daemon refuses, errors or closes.

    Fail-closed on purpose: an older daemon (no `usageSources` feature) or a different API must
    never be read as "this account has no quota"."""
    hello = {"type": "hello", "clientId": CLIENT_ID, "clientType": "cli", "protocolVersion": 1,
             "capabilities": {"evolvableHelloRejection": True}}
    if token:                                           # v0.20; the owner socket needs none
        hello["auth"] = {"kind": "localCredential", "token": token}
    sock.send(hello)
    asked, reports = False, []
    while True:
        raw = sock.recv()
        if raw is None:
            return []                                   # closed by the daemon: quiet skip
        try:
            msg = json.loads(raw)
        except ValueError:
            raise _Refused("a frame that is not JSON")
        if not isinstance(msg, dict):
            raise _Refused("a frame that is not an object")
        kind = msg.get("type")
        if kind == "hello.rejected":
            raise _Refused("the daemon refused the hello")
        if kind != "session":
            continue
        inner = msg.get("message")
        if not isinstance(inner, dict):
            continue
        what = inner.get("type")
        payload = inner.get("payload") if isinstance(inner.get("payload"), dict) else {}
        if what in ("status", "server_info"):
            features = payload.get("features") if isinstance(payload.get("features"), dict) else {}
            if features.get("usageSources") is not True:
                raise _Refused("this daemon does not report usage sources")
            if not asked:
                sock.send({"type": "session",
                           "message": {"type": "usage.list_reports.request", "requestId": REQUEST_ID}})
                asked = True
        elif not asked or payload.get("requestId") != REQUEST_ID:
            continue
        elif what == "usage.list_reports.update":
            report = payload.get("report")
            if isinstance(report, dict):
                reports.append(report)
        elif what == "usage.list_reports.response":
            if payload.get("error"):
                raise _Refused("the daemon could not list the reports")
            return reports


def _account(agent, report_id):
    """The identifier hashed into `quota[].account` (CONTRACT §1.1).

    The daemon's report id is `<sourceId>:<its own account key>`; when that key is the very login
    the statusline taps report (Claude's `<accountUuid>.<organizationUuid>`, Codex's account id), the
    tap's identifier is returned, so both sources share one account instead of showing two. Anything
    else stays opaque: the id is only ever hashed, never sent."""
    _, _, key = report_id.partition(":")
    if agent == "claude-code":
        oauth = _read_json("~/.claude.json").get("oauthAccount") or {}
        uuid, org = oauth.get("accountUuid"), oauth.get("organizationUuid")
        if isinstance(uuid, str) and isinstance(org, str) and key == f"{uuid}.{org}":
            return uuid
    elif agent == "codex":
        account_id = (_read_json("~/.codex/auth.json").get("tokens") or {}).get("account_id")
        if isinstance(account_id, str) and account_id and key == account_id:
            return account_id
    return report_id


def _token(value, limit=40):
    """A machine token from the daemon for a log line: its own ids are `[A-Za-z0-9._-]`; anything else
    is not echoed at all (a log never carries free text from a vendor or a plugin)."""
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) and len(value) <= limit else None


def _map(reports, now, warn):
    """(samples, plans) from the daemon's cached reports, plus one warning per skipped reason."""
    samples, plans, seen = [], [], set()
    unknown, skipped_windows, cold, states = defaultdict(int), defaultdict(int), 0, defaultdict(int)
    for rep in reports:
        source = rep.get("sourceId")
        agent = SOURCES.get(source) if isinstance(source, str) else None
        if agent is None:
            unknown[_token(source) or "unnamed"] += 1
            continue
        report_id = rep.get("id")
        fetched = _epoch(rep.get("fetchedAt"))
        if not (isinstance(report_id, str) and report_id) or fetched is None:
            skipped_windows["malformed"] += 1
            continue
        if now - fetched > STALE:                  # a cold cache would make Paseo call the vendor
            cold += 1
            continue
        body = rep.get("report") if isinstance(rep.get("report"), dict) else {}
        status = body.get("status")
        if status != "available":
            problem = body.get("problem") if isinstance(body.get("problem"), dict) else {}
            states[agent, _token(status, 20) or "?", _token(problem.get("kind"), 20) or ""] += 1
            continue
        account, windows = _account(agent, report_id), WINDOWS[agent]
        for window in body.get("windows") or []:
            if not isinstance(window, dict):
                continue
            ours = windows.get(window.get("id"))
            pct, reset = window.get("usedPct"), _epoch(window.get("resetsAt"))
            if not ours or isinstance(pct, bool) or not isinstance(pct, (int, float)) \
                    or not math.isfinite(pct) or reset is None:
                skipped_windows[agent] += 1        # an outside window, or one with no usable number
                continue
            key = (account, agent, ours, int(fetched))
            if key in seen:                        # the same report twice (a re-published account)
                continue
            seen.add(key)
            samples.append((account, agent, ours, min(100.0, max(0.0, float(pct))), reset, fetched))
        label = body.get("planLabel")
        if isinstance(label, str) and label.strip():
            plans.append((account, agent, label.strip(), fetched))
    for source in sorted(unknown):
        warn(f"paseo: source {source} is not a contract agent; skipped")
    if cold:
        warn(f"paseo: {cold} cached report(s) older than an hour were skipped")
    for (agent, status, problem), n in sorted(states.items()):
        warn(f"paseo: {agent} quota is {status}{' (' + problem + ')' if problem else ''}; no sample")
    if skipped_windows:
        total = sum(n for k, n in skipped_windows.items() if k != "malformed")
        if total:
            warn(f"paseo: {total} window(s) outside the contract were skipped")
        if skipped_windows["malformed"]:
            warn(f"paseo: {skipped_windows['malformed']} report(s) had no id or fetch time; skipped")
    return samples, plans


def collect(cfg, now=None, warn=None):
    """(samples, plans) from the daemon, or ([], []) when it is off, absent or refuses.

    samples: (account identifier, agent, window, usedPct, resetsAt epoch, sampledAt epoch).
    plans: (account identifier, agent, plan label, seen epoch). Both are hashed and formatted by
    the caller (probe/quota.py), so this module never writes an account or a label anywhere."""
    def note(message):
        if warn is not None:
            warn(message)

    home = cfg.get("paseo_home", DEFAULT_HOME)
    if not home:
        return [], []                              # the collector is off
    root = Path(home).expanduser()
    if not root.is_dir():
        return [], []                              # Paseo is not installed on this machine: quiet
    endpoint = owner_endpoint(root)
    token = None if endpoint else credential(root)
    if not endpoint and not token:
        note("paseo: no owner socket or local credential (the daemon is not running?)")
        return [], []
    url = cfg.get("paseo_url", DEFAULT_URL) or DEFAULT_URL
    now = now if now is not None else time.time()
    deadline = time.monotonic() + DEADLINE
    parts = urlsplit(url)
    if parts.scheme != "ws" or not parts.hostname:
        note("paseo: paseo_url must be a ws:// URL; skipped")
        return [], []
    try:
        if endpoint:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(DEADLINE)
            try:
                sock.connect(endpoint)
            except OSError:
                sock.close()
                raise
        else:
            sock = socket.create_connection((parts.hostname, parts.port or 80), timeout=DEADLINE)
    except OSError as e:
        note(f"paseo: cannot reach the daemon ({type(e).__name__})")
        return [], []
    try:
        ws = _Socket(sock, _upgrade(sock, url), deadline)
        reports = _request_reports(ws, token)
    except (_Refused, EOFError, OSError, ValueError) as e:
        note(f"paseo: {e if isinstance(e, _Refused) else type(e).__name__}; skipped")
        return [], []
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return _map(reports, now, note)
