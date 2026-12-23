"""Parse Claude Code, Codex, Antigravity, OpenCode, Qoder and Mistral Vibe transcripts into de-duplicated request rows (PLAN §4).

JSONL files are read incrementally: each file remembers how many bytes were consumed, and
only complete lines are parsed. A file that shrank or was replaced is re-read from 0;
its requests are idempotent upserts keyed by message / response id, so re-reading is safe.
Antigravity keeps one SQLite database per conversation and OpenCode one database for the
whole machine; a changed database is read whole. Mistral Vibe keeps only a running total per session,
so its rows are the growth between two scans.
"""
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import pricing, state

MAX_LINE = 64 * 1024 * 1024


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else 0


def _born(st):
    return getattr(st, "st_birthtime", None) or st.st_ctime


def _row(rid, agent, ts, model, session, cwd, born, inp, out, cr, cw5, cw1, reasoning):
    t = {"input": inp, "output": out, "cache_read": cr, "cache_write5m": cw5, "cache_write1h": cw1}
    return {"id": rid, "agent": agent, "ts": ts, "model": model, "session": session, "cwd": cwd,
            "born": born, **t, "reasoning": reasoning, "cost": pricing.cost(model, t, ts)}


def _cache_split(u):
    """Claude cache writes split by TTL; fall back to 5m when the split is missing."""
    total = _int(u.get("cache_creation_input_tokens"))
    cc = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
    w5, w1 = _int(cc.get("ephemeral_5m_input_tokens")), _int(cc.get("ephemeral_1h_input_tokens"))
    if w5 + w1 != total:
        w1 = min(w1, total)
        w5 = total - w1
    return w5, w1


def _base_model(m):
    if not isinstance(m, str) or not m:
        return "other"
    m = m.split("/")[-1]                       # provider prefixes / ARN tails
    if m.startswith("arn:"):
        return "other"
    for suffix in ("[1m]",):
        m = m.replace(suffix, "")
    parts = m.split("-")
    if len(parts) > 1 and parts[-1].isdigit() and len(parts[-1]) == 8:   # date suffix
        m = "-".join(parts[:-1])
    return m


# ---------------------------------------------------------------------------- Claude
def claude_rows(rec, born):
    """Yield request rows for one Claude transcript record (only assistant messages with usage)."""
    if rec.get("type") != "assistant":
        return
    msg = rec.get("message")
    if not isinstance(msg, dict):
        return
    u = msg.get("usage")
    mid = msg.get("id") or rec.get("requestId")
    if not isinstance(u, dict) or not isinstance(mid, str):
        return
    model = _base_model(msg.get("model"))
    if model == "<synthetic>":
        return
    if u.get("speed") == "fast":
        model += ":fast"
    ts, session, cwd = rec.get("timestamp"), rec.get("sessionId"), rec.get("cwd")
    if not isinstance(ts, str):
        return
    details = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
    w5, w1 = _cache_split(u)
    # Top-level usage is the sum of the "message" iterations only (PLAN §4).
    yield _row("c:" + mid, "claude-code", ts, model, session, cwd, born,
               _int(u.get("input_tokens")), _int(u.get("output_tokens")),
               _int(u.get("cache_read_input_tokens")), w5, w1, _int(details.get("thinking_tokens")))
    its = u.get("iterations")
    if isinstance(its, list):
        for i, it in enumerate(its):
            if not isinstance(it, dict) or it.get("type") in (None, "message"):
                continue
            aw5, aw1 = _cache_split(it)
            yield _row(f"c:{mid}#{it.get('type')}{i}", "claude-code", ts, _base_model(it.get("model")),
                       session, cwd, born, _int(it.get("input_tokens")), _int(it.get("output_tokens")),
                       _int(it.get("cache_read_input_tokens")), aw5, aw1, 0)


# ---------------------------------------------------------------------------- Codex
def _codex_usage(u):
    inp, cached = _int(u.get("input_tokens")), _int(u.get("cached_input_tokens"))
    return (max(0, inp - cached), _int(u.get("output_tokens")), cached,
            _int(u.get("cache_write_input_tokens")), 0, _int(u.get("reasoning_output_tokens")))


def codex_rows(rec, st, born):
    """st carries per-file state across incremental reads: model, session, cwd, has_records."""
    typ, p = rec.get("type"), rec.get("payload")
    if not isinstance(p, dict):
        return
    if typ == "session_meta":
        if "cwd" not in st:                    # first session_meta is the file's own thread
            st["cwd"] = p.get("cwd")
            st["session"] = p.get("session_id") or p.get("id")
        return
    if typ == "turn_context":
        if isinstance(p.get("model"), str):
            st["model"] = p["model"]
        return
    ts = rec.get("timestamp")
    if not isinstance(ts, str):
        return
    model = _base_model(st.get("model"))
    if typ == "token_usage_record" and isinstance(p.get("usage"), dict) and p.get("response_id"):
        st["has_records"] = True
        yield _row("x:" + p["response_id"], "codex", ts, model, st.get("session"), st.get("cwd"), born,
                   *_codex_usage(p["usage"]))
    elif typ == "event_msg" and p.get("type") == "token_count" and not st.get("has_records"):
        info = p.get("info") if isinstance(p.get("info"), dict) else {}
        last = info.get("last_token_usage")
        if isinstance(last, dict):             # older Codex: one event per request
            yield _row(f"x:{st.get('session')}:{ts}", "codex", ts, model, st.get("session"),
                       st.get("cwd"), born, *_codex_usage(last))


# ---------------------------------------------------------------------------- Antigravity
# Antigravity CLI (~/.gemini/antigravity-cli/conversations/<cascade>.db) stores each model call
# as a protobuf in gen_metadata.data. The format is not published; the field numbers below were
# read off real databases (2026-12-01, agy 1.5.20). Anything that does not parse is skipped.
#   data.1 (generation):  3 model enum, 4 usage, 19 model id, 21 display name, 20 key/value pairs
#   usage:                2 input (without cache reads), 3 output (thinking included), 4 cache writes,
#                         5 cache reads, 9 thinking
#   steps.metadata:       1 created {1 seconds, 2 nanos}
#   trajectory_metadata_blob.data: 1 workspace {1 file URI}
def _pb(b):
    """One protobuf message as [(field, value)]: varints as int, length-delimited as bytes."""
    out, i, n = [], 0, len(b)

    def varint():
        nonlocal i
        r = s = 0
        while True:
            if i >= n or s > 63:
                raise ValueError("varint")
            x = b[i]
            i += 1
            r |= (x & 0x7F) << s
            s += 7
            if x < 0x80:
                return r

    while i < n:
        key = varint()
        f, w = key >> 3, key & 7
        if w == 0:
            v = varint()
        elif w == 2:
            ln = varint()
            if i + ln > n:
                raise ValueError("length")
            v, i = b[i:i + ln], i + ln
        elif w in (1, 5):                      # fixed width: a tuple, so int / bytes lookups skip it
            ln = 8 if w == 1 else 4
            if i + ln > n:
                raise ValueError("length")
            v, i = (w, b[i:i + ln]), i + ln
        else:
            raise ValueError("wire type")
        out.append((f, v))
    if i != n:
        raise ValueError("truncated")
    return out


def _pb1(msg, f, kind=None):
    """First value of field f; kind int / bytes filters out a mismatching wire type."""
    for k, v in msg:
        if k == f and (kind is None or isinstance(v, kind)):
            return v
    return None


_MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.\-]{0,60}")
_MAX = 2 ** 53                                 # larger counts are corrupt (the hub refuses them anyway)


def _agy_model(gen):
    m = _pb1(gen, 19, bytes)
    m = m.decode("utf-8", "replace") if m else None
    if not m:                                  # display name only: "Gemini 4 Neon (High)"
        d = _pb1(gen, 21, bytes)
        d = re.sub(r"\s*\(.*\)\s*$", "", d.decode("utf-8", "replace")) if d else ""
        m = re.sub(r"\s+", "-", d.strip().lower()) or None
    m = re.sub(r"-tiered-[a-z0-9]+$", "", _base_model(m)) if m else ""   # thinking-level variants share a price
    m = re.sub(r"^(claude-.+)-(low|medium|high|xhigh|max)$", r"\1", m)   # so do Claude's effort levels
    # an undocumented format may move fields: never let arbitrary text leave the machine as a model id
    return m if _MODEL_ID.fullmatch(m) else "other"


def _agy_cwd(db):
    try:
        row = db.execute("SELECT data FROM trajectory_metadata_blob LIMIT 1").fetchone()
        if not row or not isinstance(row[0], bytes):
            return None
        uri = _pb1(_pb(_pb1(_pb(row[0]), 1, bytes) or b""), 1, bytes)
        if not uri:
            return None
        u = urlparse(uri.decode("utf-8", "replace"))
    except (sqlite3.Error, ValueError):
        return None
    if u.scheme != "file":
        return None
    path = unquote(u.path)
    if re.match(r"^/[A-Za-z]:", path):         # file:///C:/... on Windows
        path = path[1:].replace("/", "\\")
    return path


def _agy_ts(db, idx):
    try:
        row = db.execute("SELECT metadata FROM steps WHERE idx = ?", (idx,)).fetchone()
    except sqlite3.Error:
        return None
    if not row or not isinstance(row[0], bytes):
        return None
    try:
        t = _pb(_pb1(_pb(row[0]), 1, bytes) or b"")
        sec, ns = _pb1(t, 1, int), _pb1(t, 2, int) or 0
        if not sec or sec > 32503680000 or ns >= 10 ** 9:   # after the year 3000: not a time
            return None
        dt = datetime.fromtimestamp(sec + ns / 1e9, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _agy_row(db, stem, born, cwd, idx, data):
    if not isinstance(data, bytes):
        return None
    gen = _pb(_pb1(_pb(data), 1, bytes) or b"")
    use = _pb(_pb1(gen, 4, bytes) or b"")
    kv = {}
    for f, v in gen:
        if f == 20 and isinstance(v, bytes):
            pair = _pb(v)
            k, val = _pb1(pair, 1, bytes), _pb1(pair, 2, bytes)
            if k is not None and val is not None:
                kv[k.decode("utf-8", "replace")] = val.decode("utf-8", "replace")
    tok = [_int(_pb1(use, f, int)) for f in (2, 3, 4, 5, 9)]
    if any(v >= _MAX for v in tok):
        return None
    inp, out, cw, cr, think = tok
    if not (inp or out or cw or cr):
        return None                            # a call that never returned
    step = kv.get("last_step_index", "")
    if not step.isdigit() or len(step) > 9:
        return None
    ts = _agy_ts(db, int(step))
    if ts is None:
        return None
    rid = (kv.get("request_id") or f"{stem}-{idx}")[:200]
    # subagents have their own database; root_cascade_id groups them under the conversation
    session = (kv.get("root_cascade_id") or kv.get("cascade_id") or stem)[:200]
    return _row("g:" + rid, "antigravity", ts, _agy_model(gen), session, cwd, born,
                inp, out, cr, cw, 0, think)


def antigravity_rows(db, stem, born):
    """Request rows of one conversation database (an open sqlite3 connection). A row that does not
    parse is skipped; a database without gen_metadata raises sqlite3.Error."""
    cwd = _agy_cwd(db)
    for idx, data in db.execute("SELECT idx, data FROM gen_metadata ORDER BY idx").fetchall():
        try:
            r = _agy_row(db, stem, born, cwd, idx, data)
        except (ValueError, TypeError, OverflowError):
            continue
        if r is not None:
            yield r


def _db_stat(path):
    """(mtime, size) of a database together with its write-ahead log, where new pages land first."""
    st = path.stat()
    mtime, size = st.st_mtime, st.st_size
    try:
        w = Path(str(path) + "-wal").stat()
        mtime, size = max(mtime, w.st_mtime), size + w.st_size
    except OSError:
        pass
    return st, mtime, size


_CHANGED = object()


def _read_copy(path, born, seen, rows=None, prefix="athrBOX-agy-"):
    """Rows of a copy of the database and its log, taken in a scratch directory: opening the original,
    even read-only, makes SQLite create -wal / -shm files beside it. _CHANGED when the files changed or
    could not be copied (a checkpoint between the two copies would mix states): try again. Raises
    sqlite3.Error when the copy is not a conversation database. `rows` is the reader of one connection."""
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as tmp:
        dst = Path(tmp) / "c.db"
        try:
            shutil.copyfile(path, dst)
            wal = Path(str(path) + "-wal")
            if wal.exists():
                shutil.copyfile(wal, Path(str(dst) + "-wal"))
            if _db_stat(path)[1:] != seen:
                return _CHANGED
        except OSError:
            return _CHANGED
        db = sqlite3.connect(dst, timeout=5)
        try:
            return list(rows(db) if rows else antigravity_rows(db, path.stem, born))
        finally:
            db.close()


def scan_antigravity(conn, roots, stats, warn=None):
    """A database that cannot be read is noted once per change (warn) and not copied again until it
    changes; one that keeps changing while copied is tried again at the next scan."""
    warn = warn or (lambda m: print("warning:", m, file=sys.stderr))
    known = {r[0]: r[1:] for r in conn.execute("SELECT path, mtime, size FROM files WHERE agent = 'antigravity'")}
    for root in roots:
        root = Path(root).expanduser()
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.db")):
            stats["files"] += 1
            key, batch = str(path), _CHANGED
            for _ in range(3):                 # a live conversation may write while it is being copied
                try:
                    st_, mtime, size = _db_stat(path)
                except OSError:
                    batch = None
                    break
                if known.get(key) == (mtime, size):
                    batch = None
                    break
                born = _born(st_)
                try:
                    batch = _read_copy(path, born, (mtime, size))
                except Exception as e:         # never let one odd file stop the whole report
                    warn(f"antigravity: {path.name} not read ({type(e).__name__})")
                    batch = []
                if batch is not _CHANGED:
                    break
            if batch is None:
                continue                       # unchanged or gone
            if batch is _CHANGED:
                warn(f"antigravity: {path.name} kept changing while copied; next scan")
                continue
            if batch:
                conn.executemany(state.UPSERT, batch)
            conn.execute(
                "INSERT INTO files(path, agent, mtime, size, offset, born, state) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
                "offset=excluded.offset, born=excluded.born, state=excluded.state",
                (key, "antigravity", mtime, size, size, born, None))
            stats["read"] += 1
            stats["bytes"] += size
            stats["rows"] += len(batch)
    conn.commit()


# ---------------------------------------------------------------------------- OpenCode
# OpenCode CLI (~/.local/share/opencode/opencode.db, WAL mode) keeps every message of every session
# in one database. session_message rows of type 'assistant' carry the model and token counts as JSON
# in `data`; the working directory is on session_v2. Read off a real database (2026-12-14, opencode
# 2.5.1). A row without a `tokens` object is not a model call (and is skipped): ~4% of the assistant
# rows are like that.
#   data.time.created: epoch milliseconds, data.model.id: model, data.model.providerID: provider,
#   data.tokens: {input, output, reasoning, cache: {read, write}}
# The local model is stored as provider/id so pricing can use the provider catalogue; the report
# strips the provider back to the bare model id required by CONTRACT §0.
def _oc_ts(v):
    """Epoch milliseconds -> the ISO form the other scanners use (None for a missing or impossible time)."""
    if not isinstance(v, int) or isinstance(v, bool) or not 0 < v < 32503680000000:
        return None
    try:
        dt = datetime.fromtimestamp(v / 1000, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _oc_model(model):
    """provider/id, checked like Antigravity's: an id the format does not allow becomes "other"
    rather than arbitrary text leaving the machine."""
    if not isinstance(model, dict):
        return "other"
    m = _base_model(model.get("id"))
    if not _MODEL_ID.fullmatch(m):
        return "other"
    provider = model.get("providerID")
    if provider is None:
        return m
    if not isinstance(provider, str) or not _MODEL_ID.fullmatch(provider):
        return "other"
    return provider + "/" + m


def _oc_row(mid, session, cwd, born, data):
    if not isinstance(data, str) or not isinstance(mid, str) or not mid:
        return None
    try:
        d = json.loads(data)
    except ValueError:
        return None
    if not isinstance(d, dict):
        return None
    tk = d.get("tokens")
    if not isinstance(tk, dict):
        return None
    t = d.get("time") if isinstance(d.get("time"), dict) else {}
    ts = _oc_ts(t.get("created"))
    if ts is None:
        return None
    cache = tk.get("cache") if isinstance(tk.get("cache"), dict) else {}
    tok = [_int(tk.get("input")), _int(tk.get("output")), _int(cache.get("read")),
           _int(cache.get("write")), _int(tk.get("reasoning"))]
    if any(v >= _MAX for v in tok):
        return None
    inp, out, cr, cw, think = tok
    session = str(session)[:200] if session else None
    return _row("o:" + mid[:200], "opencode", ts, _oc_model(d.get("model")),
                session, cwd, born, inp, out, cr, cw, 0, think)


def opencode_rows(db, born):
    """Request rows of the one OpenCode database (an open sqlite3 connection)."""
    for mid, sid, directory, data in db.execute(
            "SELECT m.id, m.session_id, s.directory, m.data FROM session_message m "
            "LEFT JOIN session_v2 s ON s.id = m.session_id "
            "WHERE m.type = 'assistant' AND m.data LIKE '%\"tokens\"%'").fetchall():
        r = _oc_row(mid, sid, directory, born, data)
        if r is not None:
            yield r


def scan_opencode(conn, db_path, stats, warn=None):
    """The single OpenCode database, read like one Antigravity conversation: a copy with its log,
    skipped until the database or its log changes. A database that cannot be read is noted once per
    change (warn) and not copied again until it changes."""
    warn = warn or (lambda m: print("warning:", m, file=sys.stderr))
    path = Path(db_path).expanduser()
    if not path.is_file():
        return
    stats["files"] += 1
    known = {r[0]: r[1:] for r in conn.execute("SELECT path, mtime, size FROM files WHERE agent = 'opencode'")}
    key, batch = str(path), _CHANGED
    try:
        st_, mtime, size = _db_stat(path)
    except OSError:
        return
    if known.get(key) == (mtime, size):
        return                                 # unchanged
    for _ in range(3):                         # a live session may write while the database is copied
        born = _born(st_)
        try:
            batch = _read_copy(path, born, (mtime, size),
                               rows=lambda db: opencode_rows(db, born), prefix="athrBOX-oc-")
        except Exception as e:                 # never let one odd database stop the whole report
            warn(f"opencode: {path.name} not read ({type(e).__name__})")
            batch = []
        if batch is not _CHANGED:
            break
        try:                                   # the copy caught a write: note the new state and retry
            st_, mtime, size = _db_stat(path)
        except OSError:
            return
    if batch is None:
        return
    if batch is _CHANGED:
        warn(f"opencode: {path.name} kept changing while copied; next scan")
        return
    if batch:
        conn.executemany(state.UPSERT, batch)
    conn.execute(
        "INSERT INTO files(path, agent, mtime, size, offset, born, state) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
        "offset=excluded.offset, born=excluded.born, state=excluded.state",
        (key, "opencode", mtime, size, size, born, None))
    stats["read"] += 1
    stats["bytes"] += size
    stats["rows"] += len(batch)
    conn.commit()


# ---------------------------------------------------------------------------- Qoder
# Transcripts look like Claude's, but every token field is 0. The prompt size is still there:
# context_usage_ratio is the prompt over the model's window, to six decimals.
# shortcut: every model seen has a 1M window, make it per model when Qoder serves a smaller one
_QODER_WINDOW = 1_000_000
# Kept apart from OpenCode's models of similar names: stored and priced as qoder/<id>, like provider/id above.
_QODER_MODELS = {"dfmodel": "deepseek-v4.1-flash-1214", "dmodel": "deepseek-v4.1-pro", "kmodel_latest": "kimi-k3.1-pro"}


def qoder_rows(rec, st, born):
    """Yield the request row of one Qoder record; st carries the file's previous prompt size and model.
    What the previous prompt already held counts as cacheRead, the growth as input (an estimate; their sum
    is Qoder's own figure). Output is not recorded by Qoder and stays 0."""
    msg = rec.get("message")
    if rec.get("type") != "assistant" or not isinstance(msg, dict) or not isinstance(msg.get("usage"), dict):
        return
    u, ts = msg["usage"], rec.get("timestamp")
    rid, ratio, code = u.get("request_id") or msg.get("id"), u.get("context_usage_ratio"), msg.get("model")
    if not isinstance(rid, str) or not isinstance(ts, str) or not isinstance(code, str):
        return
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 1:
        return
    prompt = round(ratio * _QODER_WINDOW)
    # another model, or a prompt that shrank (compaction), starts a new cache
    cached = st.get("prompt", 0) if st.get("model") == code and prompt >= st.get("prompt", 0) else 0
    st["prompt"], st["model"] = prompt, code
    model = _QODER_MODELS.get(code) or _base_model(code)
    yield _row("q:" + rid[:200], "qoder", ts, "qoder/" + model if _MODEL_ID.fullmatch(model) else "other",
               rec.get("sessionId"), rec.get("cwd"), born, prompt - cached, 0, cached, 0, 0, 0)


# ---------------------------------------------------------------------------- Mistral Vibe
# Vibe (3.2.8) deletes its per-request journal as a session grows; what stays is the session's running total
# in <root>/<session>/listing-summary.json. Subagents are sessions of their own, not part of the parent's
# total, and a fork starts again from 0, so adding up all sessions counts nothing twice.
def _vibe_summary(path):
    """(session id, cwd, model, last activity, [input with cache, output, cached]) or None."""
    try:
        entry = json.loads(path.read_text(encoding="utf-8"))["entry"]
        meta, session = entry["metadata"], entry["session"]
        u, sid, model = session.get("tokenUsage"), entry["session_id"], meta.get("active_model")
        ts = datetime.fromtimestamp(session["updatedAt"] / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        total = [_int(u.get(k)) for k in ("inputTokens", "outputTokens", "cachedInputTokens")] if u else [0, 0, 0]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None
    if not isinstance(sid, str) or not sid:
        return None
    model = "mistral-vibe/" + model if isinstance(model, str) and _MODEL_ID.fullmatch(model) else "other"
    return sid, meta.get("cwd"), model, ts, total


def scan_vibe(conn, roots, stats):
    """One row per session and scan that found new tokens, dated at the session's last activity.
    shortcut: requests are counted per scan and a scan's tokens all go to the current model, until Vibe
    keeps per-request records."""
    known = {r[0]: r[1:] for r in conn.execute("SELECT path, mtime, size, state FROM files WHERE agent = 'mistral-vibe'")}
    for root in roots:
        for path in Path(root).expanduser().glob("*/listing-summary.json"):
            stats["files"] += 1
            try:
                st_ = path.stat()
            except OSError:
                continue
            mtime, size, fstate = known.get(str(path), (None, None, None))
            if (mtime, size) == (st_.st_mtime, st_.st_size):
                continue
            found = _vibe_summary(path)
            if found is None:                       # half written or another format: try again next scan
                continue
            sid, cwd, model, ts, total = found
            born = _born(st_)
            inp, out, cached = (max(0, a - b) for a, b in zip(total, json.loads(fstate) if fstate else (0, 0, 0)))
            if inp or out:
                cached = min(cached, inp)
                conn.execute(state.UPSERT, _row(f"v:{sid}:{total[0]}:{total[1]}", "mistral-vibe", ts, model, sid, cwd, born,
                                                inp - cached, out, cached, 0, 0, 0))
                stats["rows"] += 1
            conn.execute(
                "INSERT INTO files(path, agent, mtime, size, offset, born, state) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
                "offset=excluded.offset, born=excluded.born, state=excluded.state",
                (str(path), "mistral-vibe", st_.st_mtime, st_.st_size, st_.st_size, born, json.dumps(total)))
            stats["read"] += 1
            stats["bytes"] += st_.st_size
    conn.commit()


# ---------------------------------------------------------------------------- scanning
def _files(roots):
    for root in roots:
        root = Path(root).expanduser()
        if root.is_dir():
            yield from root.rglob("*.jsonl")


def scan(conn, claude_roots, codex_roots, progress=None, antigravity_roots=(), opencode_db=None, qoder_roots=(),
         vibe_roots=()):
    """Bring the requests table up to date. Returns counters."""
    stats = {"files": 0, "read": 0, "bytes": 0, "rows": 0}
    known = {r[0]: r[1:] for r in conn.execute("SELECT path, mtime, size, offset, state FROM files")}
    for agent, roots in (("claude-code", claude_roots), ("codex", codex_roots), ("qoder", qoder_roots)):
        for path in _files(roots):
            stats["files"] += 1
            try:
                st_ = path.stat()
            except OSError:
                continue
            key = str(path)
            mtime, size, offset, fstate = known.get(key, (None, None, 0, None))
            if mtime == st_.st_mtime and size == st_.st_size:
                continue
            if size is None or st_.st_size < size:
                offset, fstate = 0, None           # new, truncated or replaced: read from the start
            fst = json.loads(fstate) if fstate else {}
            born = _born(st_)
            n_rows, consumed = 0, offset
            batch = []
            with open(path, "rb") as fh:
                fh.seek(offset)
                for line in fh:
                    if not line.endswith(b"\n"):
                        break                       # still being written
                    consumed += len(line)
                    if len(line) > MAX_LINE:
                        continue
                    if agent in ("claude-code", "qoder"):
                        if b'"usage"' not in line:
                            continue
                    elif not (b"token_usage_record" in line or b"token_count" in line
                              or b"session_meta" in line or b"turn_context" in line):
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    if agent == "claude-code":
                        rows = claude_rows(rec, born)
                    else:
                        rows = (qoder_rows if agent == "qoder" else codex_rows)(rec, fst, born)
                    batch.extend(rows)
            if batch:
                conn.executemany(state.UPSERT, batch)
                n_rows = len(batch)
            conn.execute(
                "INSERT INTO files(path, agent, mtime, size, offset, born, state) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime, size=excluded.size, "
                "offset=excluded.offset, born=excluded.born, state=excluded.state",
                (key, agent, st_.st_mtime, st_.st_size, consumed, born, json.dumps(fst) if fst else None))
            stats["read"] += 1
            stats["bytes"] += consumed - offset
            stats["rows"] += n_rows
            if stats["read"] % 200 == 0:
                conn.commit()
                if progress:
                    progress(stats)
    conn.commit()
    scan_antigravity(conn, antigravity_roots, stats)
    if opencode_db:
        scan_opencode(conn, opencode_db, stats)
    scan_vibe(conn, vibe_roots, stats)
    return stats


def reprice(conn):
    """Recompute every request's cost after the price table changed."""
    rows = conn.execute(
        "SELECT id, model, ts, input, output, cache_read, cache_write5m, cache_write1h FROM requests").fetchall()
    conn.executemany("UPDATE requests SET cost=? WHERE id=?", [
        (pricing.cost(m, {"input": i, "output": o, "cache_read": cr, "cache_write5m": w5, "cache_write1h": w1}, ts), rid)
        for rid, m, ts, i, o, cr, w5, w1 in rows])
    conn.commit()


def invalidate_db_caches(conn):
    """Forget the file state of the OpenCode and Antigravity databases so the next scan re-reads them
    after a pricing change: their model ids are worked out at read time (provider/id, Antigravity
    suffixes). Claude and Codex transcripts are large and keep the ids they were read with."""
    conn.execute("DELETE FROM files WHERE agent IN ('opencode', 'antigravity')")
    conn.commit()


def sync_warnings(roots):
    """CONTRACT §1.1: transcripts synced from other machines would be double counted."""
    marks = ("Dropbox", "Mobile Documents", "OneDrive", "Google Drive", "GoogleDrive", "Syncthing")
    out = []
    for r in roots:
        p = Path(r).expanduser()
        real = os.path.realpath(p)
        if p.is_symlink() or any(m in real for m in marks):
            out.append(f"{r} looks synced from elsewhere ({'symlink' if p.is_symlink() else 'sync folder'})")
    return out
