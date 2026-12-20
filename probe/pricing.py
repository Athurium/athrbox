"""API-equivalent cost per request, from probe/pricing.json. Unknown prices give None."""
import json
from datetime import datetime, timezone
from pathlib import Path

_DATA = json.loads((Path(__file__).with_name("pricing.json")).read_text(encoding="utf-8"))
VERSION = _DATA["version"]
MODELS = _DATA["models"]

_FIELDS = (("input", "input"), ("output", "output"), ("cache_read", "cacheRead"),
           ("cache_write5m", "cacheWrite5m"), ("cache_write1h", "cacheWrite1h"))
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _model_price(model):
    """Provider-prefixed key first, then the bare model id (Claude/Codex/Gemini keys)."""
    p = MODELS.get(model)
    if p is not None:
        return p
    if isinstance(model, str) and "/" in model:
        provider, bare = model.split("/", 1)
        if provider == "alibaba-token-plan":
            return None              # owner decision: these stay unpriced even if a bare id exists
        return MODELS.get(bare.rsplit("/", 1)[-1])
    return None


def _peak_applies(peak, ts):
    if not isinstance(peak, dict) or ts is None:
        return False
    try:
        if isinstance(ts, datetime):
            dt = ts
        elif isinstance(ts, str):
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        else:
            return False
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return False
    if _DAYS[dt.weekday()] not in (peak.get("days") or ()):
        return False
    minute = dt.hour * 60 + dt.minute
    for span in peak.get("hours") or ():
        try:
            sh, sm = str(span[0]).split(":")
            eh, em = str(span[1]).split(":")
            start, end = int(sh) * 60 + int(sm), int(eh) * 60 + int(em)
        except (TypeError, ValueError, IndexError, AttributeError):
            continue
        if start <= minute < end:
            return True
    return False


def cost(model, t, ts=None):
    """t has keys input, output, cache_read, cache_write5m, cache_write1h. ts is the request time
    (ISO string or datetime, UTC-normalized) for catalogue time multipliers. Returns USD or None."""
    entry = _model_price(model)
    if entry is None:
        return None
    p = entry
    lc = p.get("longContext")
    if lc and t["input"] + t["cache_read"] + t["cache_write5m"] + t["cache_write1h"] > lc["over"]:
        p = lc
    total = 0.0
    for k, pk in _FIELDS:
        n = t.get(k) or 0
        if not n:
            continue
        if pk not in p:
            return None          # a token kind with no published price: do not guess
        total += n * p[pk] / 1e6
    peak = entry.get("peak")
    if peak and _peak_applies(peak, ts):
        total *= peak["factor"]
    return total
