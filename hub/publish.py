"""Publish the public snapshot to gh-pages (GitHub) or Cloudflare Pages (Direct Upload).

One run: fetch the private page from the hub -> export (hub.export) -> gate the exact bundle
(scripts/verify_public.py) -> if the last publish holds the same content, stop -> otherwise write it.

Drivers (settings.toml `driver`):
  github (default)  ONE parentless commit through the GitHub Git Data API, force-moving gh-pages
                    (no history of older snapshots). The bundle is index.html plus CNAME.
  cloudflare        Cloudflare Pages Direct Upload: fetch a short-lived upload JWT, check-missing,
                    upload missing assets, upsert hashes, then create a production deployment with a
                    multipart manifest. Custom domains live in the Cloudflare dashboard, so no CNAME.
Any failure publishes nothing. Messages never carry private values or the token.

Off by default: without a token it logs "publish disabled" and does nothing, so deploying the
publisher container does not publish. The first publish is a deliberate step. The GitHub driver
reads the publish-dir file `token`; the Cloudflare driver reads the environment variable named by
`api_token_env` (default CLOUDFLARE_TOKEN).

Settings: ATHRBOX_PUBLISH_DIR (default /run/athrBOX-publish; never the hub's secrets) holds
token, public.toml, terms.json, settings.toml [, ping_publish, ping_probes]. settings.toml has driver,
repo, cname, branch, account_id, project, api_token_env, source, interval, probeStale;
ATHRBOX_PUBLISH_<KEY> environment variables override it (tests):
    ATHRBOX_PUBLISH_DRIVER   github (default) | cloudflare
    ATHRBOX_PUBLISH_REPO     owner/name (github, required)
    ATHRBOX_PUBLISH_BRANCH   default gh-pages, github only
    ATHRBOX_PUBLISH_CNAME    custom domain written to CNAME (github, required)
    ATHRBOX_PUBLISH_ACCOUNT_ID  Cloudflare account id (cloudflare, required)
    ATHRBOX_PUBLISH_PROJECT     Cloudflare Pages project (cloudflare, required)
    ATHRBOX_PUBLISH_API_TOKEN_ENV  env var holding the Cloudflare API token, default CLOUDFLARE_TOKEN
    ATHRBOX_PUBLISH_SOURCE   private page URL, default http://127.0.0.1:8787/page.json
    ATHRBOX_PUBLISH_INTERVAL seconds between runs with --loop, default 3600 (GitHub Pages: soft
                              limit 10 builds per hour)
    ATHRBOX_PUBLISH_PROBESTALE seconds without a probe report before an online machine counts as
                              stale (ping_probes), default 1800 (two probe intervals), 900..86400

    python -m hub.publish [--loop]        # without --loop: publish once and exit
    python -m hub.publish --check-config public.toml|terms.json|settings.toml < FILE
        # would this image accept it? For settings.toml this validates the selected driver.
"""
import argparse
import base64
import hashlib
import importlib.util
import json
import mimetypes
import os
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

from . import blake3_py
from . import export as ex
from .bundle import bundle

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.github.com"
CF_API = "https://api.cloudflare.com/client/v4"
UA = "athrBOX-publisher"
PAGES_BRANCH = "gh-pages"          # the only branch this code ever writes (review: allowlist, not blocklist)
CF_ASSETS = "/pages/assets"
CF_MAX_FILES = 2000                # Direct Upload bucket limits
CF_MAX_BYTES = 40 * 1024 * 1024
CF_MANIFEST_STATE = "cloudflare_manifest.json"
SETTINGS_KEYS = ("driver", "repo", "cname", "branch", "source", "interval", "probeStale",
                 "account_id", "project", "api_token_env")


class PublishError(Exception):
    """Messages are safe to log: no values from the page, the config or the token."""


def _gate_module():
    spec = importlib.util.spec_from_file_location("verify_public", ROOT / "scripts" / "verify_public.py")
    if spec is None or spec.loader is None:
        raise PublishError("publish gate not found (scripts/verify_public.py)")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class GitHub:
    def __init__(self, repo, token, api=API):
        self.repo, self.token, self.api = repo, token, api.rstrip("/")

    def call(self, method, path, body=None, ok=(200, 201)):
        req = urllib.request.Request(f"{self.api}/repos/{self.repo}{path}", method=method,
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {self.token}", "User-Agent": UA,
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28",
                                              **({"Content-Type": "application/json"} if body is not None else {})})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                status, data = r.status, json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            status, data = e.code, None
        if status not in ok:
            raise PublishError(f"GitHub {method} {path.split('?')[0]} answered HTTP {status}")
        return status, data

    def current_files(self, branch):
        """{path: blob sha} of the branch tip, or None when the branch does not exist."""
        status, ref = self.call("GET", f"/git/ref/heads/{urllib.parse.quote(branch, safe='')}", ok=(200, 404, 409))
        if status == 409:
            raise PublishError("the repository is empty: push at least one commit first")
        if status == 404:
            return None
        _, commit = self.call("GET", f"/git/commits/{ref['object']['sha']}")
        _, tree = self.call("GET", f"/git/trees/{commit['tree']['sha']}")
        return {e["path"]: e["sha"] for e in tree.get("tree", []) if e.get("type") == "blob"}

    def replace_branch(self, branch, files, message, exists):
        entries = []
        for name, data in sorted(files.items()):
            _, blob = self.call("POST", "/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})
            entries.append({"path": name, "mode": "100644", "type": "blob", "sha": blob["sha"]})
        _, tree = self.call("POST", "/git/trees", {"tree": entries})
        _, commit = self.call("POST", "/git/commits", {"message": message, "tree": tree["sha"], "parents": []})
        if exists:
            self.call("PATCH", f"/git/refs/heads/{urllib.parse.quote(branch, safe='')}", {"sha": commit["sha"], "force": True})
        else:
            self.call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        return commit["sha"]


def cloudflare_hash(name, data):
    """Cloudflare Pages asset hash: blake3(base64(file) + extension-without-dot), first 32 hex.

    This is Cloudflare's own format (not sha1/sha256); the extension is part of the input so that
    the same bytes under a different content type do not collide.
    """
    ext = Path(name).suffix[1:]
    return blake3_py.blake3(base64.b64encode(data) + ext.encode("utf-8")).hex()[:32]


def _buckets(items):
    """Yield upload buckets within Cloudflare's per-request limits (2000 files / 40 MiB)."""
    bucket, size = [], 2                                  # 2 == "[]"
    for item in items:
        raw = json.dumps(item, separators=(",", ":")).encode("utf-8")
        if bucket and (len(bucket) >= CF_MAX_FILES or size + len(raw) + 1 > CF_MAX_BYTES):
            yield bucket
            bucket, size = [], 2
        bucket.append(item)
        size += len(raw) + 1                              # comma between items
    if bucket:
        yield bucket


def _manifest_state(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _save_manifest(path, manifest):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_text(json.dumps(manifest, sort_keys=True, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        raise PublishError(f"cannot write the publish state ({e.__class__.__name__})") from None


class Cloudflare:
    """The Direct Upload calls against https://api.cloudflare.com/client/v4 (stdlib urllib only)."""

    def __init__(self, account_id, project, token, api=CF_API):
        self.account = urllib.parse.quote(account_id, safe="")
        self.project = urllib.parse.quote(project, safe="")
        self.token, self.api = token, api.rstrip("/")
        self._jwt = None

    def _call(self, method, path, token, data=None, content_type=None, ok=(200,)):
        headers = {"Authorization": f"Bearer {token}", "User-Agent": UA}
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(f"{self.api}{path}", method=method, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, b""
        except OSError as e:
            raise PublishError(f"Cloudflare {method} {path.split('?')[0]} failed ({e.__class__.__name__})") from None
        if status not in ok:
            raise PublishError(f"Cloudflare {method} {path.split('?')[0]} answered HTTP {status}")
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            raise PublishError(f"Cloudflare {method} {path.split('?')[0]} returned unreadable JSON") from None
        if isinstance(body, dict) and body.get("success") is False:
            raise PublishError(f"Cloudflare {method} {path.split('?')[0]} refused the request")
        return body.get("result") if isinstance(body, dict) else body

    def _asset(self, path, body, jwt):
        return self._call("POST", f"{CF_ASSETS}/{path}", jwt,
                          data=json.dumps(body).encode("utf-8"), content_type="application/json")

    def upload_token(self):
        result = self._call("GET", f"/accounts/{self.account}/pages/projects/{self.project}/upload-token",
                            self.token)
        jwt = result.get("jwt") if isinstance(result, dict) else None
        if not isinstance(jwt, str) or not jwt:
            raise PublishError("Cloudflare upload-token returned no JWT")
        return jwt

    def authenticate(self):
        """Fetch and install the short-lived JWT used by the three asset calls."""
        self._jwt = self.upload_token()
        return self._jwt

    def check_missing(self, hashes):
        result = self._asset("check-missing", {"hashes": list(hashes)}, self._jwt)
        if not isinstance(result, list):
            raise PublishError("Cloudflare check-missing returned no hash list")
        return [h for h in result if isinstance(h, str)]

    def upload(self, bucket):
        self._asset("upload", bucket, self._jwt)

    def upsert_hashes(self, hashes):
        self._asset("upsert-hashes", {"hashes": list(hashes)}, self._jwt)

    def deploy(self, manifest, commit_hash=None, commit_message=None):
        boundary = f"athrbox-{uuid.uuid4().hex}"
        fields = [("manifest", json.dumps(manifest, sort_keys=True, separators=(",", ":")))]
        if commit_hash:
            fields.append(("commit_hash", commit_hash))
        if commit_message:
            fields.append(("commit_message", commit_message))
        chunks = []
        for name, value in fields:
            chunks.append(f"--{boundary}\r\n".encode())
            chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n'.encode())
            chunks.append(b"\r\n")
            chunks.append(value.encode("utf-8"))
            chunks.append(b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode())
        self._call("POST", f"/accounts/{self.account}/pages/projects/{self.project}/deployments",
                   self.token, data=b"".join(chunks),
                   content_type=f"multipart/form-data; boundary={boundary}")


def publish_cloudflare(private, files, publish_dir, cfg, token, api=CF_API):
    """Upload `files` and create one production deployment; returns "published" or "unchanged"."""
    manifest = {"/" + name: cloudflare_hash(name, data) for name, data in sorted(files.items())}
    state = Path(publish_dir) / CF_MANIFEST_STATE
    if _manifest_state(state) == manifest:
        return "unchanged"
    by_hash = {cloudflare_hash(name, data): (name, data) for name, data in sorted(files.items())}
    cf = Cloudflare(cfg["account_id"], cfg["project"], token, api)
    cf.authenticate()
    missing = set(cf.check_missing(sorted(set(manifest.values()))))
    payloads = []
    for digest in sorted(missing):
        if digest in by_hash:
            name, data = by_hash[digest]
            payloads.append({
                "key": digest,
                "value": base64.b64encode(data).decode("ascii"),
                "metadata": {"contentType": mimetypes.guess_type(name)[0] or "application/octet-stream"},
                "base64": True,                      # required by POST /pages/assets/upload
            })
    uploaded = []
    for bucket in _buckets(payloads):
        cf.upload(bucket)
        uploaded.extend(item["key"] for item in bucket)
    if uploaded:
        cf.upsert_hashes(uploaded)
    generated = private.get("generatedAt", "")
    cf.deploy(manifest,
              commit_hash=hashlib.sha256(generated.encode("utf-8")).hexdigest() if generated else None,
              commit_message=f"snapshot {generated}" if generated else "snapshot")
    _save_manifest(state, manifest)
    return "published"


def _read(path, what):
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise PublishError(f"cannot read {what} ({e.__class__.__name__})") from None


_CODE_WORDS_SEEN = [None]          # last A9b count logged by this process


def _note_code_words(n):
    """A9b review L3: names exempt inside verbatim web/ code are no longer an alarm of their own, so say how many there
    are (a count, never a name or an ordinal), once at start when there are any and again whenever the count changes."""
    if n != _CODE_WORDS_SEEN[0] and (n or _CODE_WORDS_SEEN[0] is not None):
        print(f"publish gate: {n} private name(s) not searched inside web/ code, being words of it (A9b)", flush=True)
    _CODE_WORDS_SEEN[0] = n


_WORD_ONLY_SEEN = [None]           # last A9c count logged by this process


def _note_word_only(n):
    """A9c review L2: how many private names are matched as whole words only inside verbatim web/ code (a count only),
    at start when there are any and whenever the count changes."""
    if n != _WORD_ONLY_SEEN[0] and (n or _WORD_ONLY_SEEN[0] is not None):
        print(f"publish gate: {n} private name(s) matched as whole words only inside web/ code (A9c)", flush=True)
    _WORD_ONLY_SEEN[0] = n


def build(private, publish_dir, cname=None):
    """Export + gate. Returns {name: bytes} for exactly the files that passed the gate. The terms and
    config are read once; export and gate both work from those same bytes. `cname` adds the GitHub
    driver's CNAME file; Cloudflare Pages configures custom domains in the dashboard, so it passes None."""
    d = Path(publish_dir)
    terms_raw = _read(d / "terms.json", "terms.json")
    config_raw = _read(d / "public.toml", "public.toml")
    vp = _gate_module()
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "terms.json").write_text(terms_raw, encoding="utf-8")
        (t / "public.toml").write_text(config_raw, encoding="utf-8")
        try:
            terms = ex.load_terms(t / "terms.json")
            pub, _ = ex.export(private, ex.load_config(t / "public.toml", terms), terms)
        except ex.ExportError as e:                   # its messages carry no private values
            raise PublishError(f"export failed: {e}") from None
        files = {"index.html": bundle(pub).encode("utf-8")}
        if cname is not None:
            files["CNAME"] = (cname + "\n").encode("ascii")
        site = t / "site"
        site.mkdir()
        for name, data in files.items():
            (site / name).write_bytes(data)
        try:
            gate = vp.Gate(json.loads(terms_raw), private, tomllib.loads(config_raw))
            problems = gate.check_file(site)
        except Exception as e:                        # noqa: BLE001  setup errors: fail closed
            raise PublishError(f"gate setup failed ({e.__class__.__name__})") from None
        _note_code_words(len(gate.code_ok))
        _note_word_only(len(getattr(gate, "code_word", ())))
    if problems:
        # The gate's own messages hide private values (ordinals only), so they are safe to log.
        for p in problems[:20]:
            print(f"publish gate: {p}", file=sys.stderr, flush=True)
        raise PublishError(f"gate rejected the snapshot: {len(problems)} problem(s)")
    return files


def fetch_private(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
            page = json.loads(r.read())
    except (OSError, ValueError) as e:
        raise PublishError(f"cannot fetch the private page ({e.__class__.__name__})") from None
    if not isinstance(page, dict) or page.get("schema") != "athrBOX.page/1" or page.get("view") == "public":
        raise PublishError("the source is not a private athrBOX.page/1")
    return page


def settings(env):
    """settings.toml in the publish directory, overridden by ATHRBOX_PUBLISH_<KEY> variables."""
    d = Path(env.get("ATHRBOX_PUBLISH_DIR", "/run/athrBOX-publish"))
    try:
        s = tomllib.loads((d / "settings.toml").read_text(encoding="utf-8")) if (d / "settings.toml").is_file() else {}
    except (OSError, ValueError) as e:
        raise PublishError(f"cannot read settings.toml ({e.__class__.__name__})") from None
    s = {k: str(v) for k, v in s.items()}
    for k in SETTINGS_KEYS:
        if env.get(f"ATHRBOX_PUBLISH_{k.upper()}"):
            s[k] = env[f"ATHRBOX_PUBLISH_{k.upper()}"]
    return d, s


def validate_settings(cfg):
    """The selected driver's required settings. Returns "github" or "cloudflare"; never echoes values."""
    driver = (cfg.get("driver") or "github").strip().lower()
    if driver == "cloudflare":
        account_id, project = cfg.get("account_id", ""), cfg.get("project", "")
        if not account_id or not project:
            raise PublishError("settings: account_id and project must be set for the cloudflare driver")
        for label, value in (("account_id", account_id), ("project", project)):
            if "/" in value or any(c.isspace() or ord(c) < 32 for c in value):
                raise PublishError(f"settings: {label} must be one URL path segment")
        env_name = cfg.get("api_token_env") or "CLOUDFLARE_TOKEN"
        if not env_name.replace("_", "").isalnum() or not (env_name[0].isalpha() or env_name[0] == "_"):
            raise PublishError("settings: api_token_env must be an environment variable name")
        return driver
    if driver != "github":
        raise PublishError("settings: driver must be github or cloudflare")
    repo, cname, branch = cfg.get("repo", ""), cfg.get("cname", ""), cfg.get("branch", "gh-pages")
    if not repo or "/" not in repo or not cname:
        raise PublishError("settings: repo (owner/name) and cname must be set")
    if branch != PAGES_BRANCH:
        raise PublishError(f"refusing to publish to any branch but {PAGES_BRANCH}")
    return driver


def run_once(env=os.environ, api=None):
    d, cfg = settings(env)
    driver = (cfg.get("driver") or "github").strip().lower()
    if driver == "cloudflare":
        token = env.get(cfg.get("api_token_env") or "CLOUDFLARE_TOKEN", "").strip()
        if not token:
            return "disabled"
        validate_settings(cfg)
        private = fetch_private(cfg.get("source", "http://127.0.0.1:8787/page.json"))
        files = build(private, d)
        return publish_cloudflare(private, files, d, cfg, token, api or CF_API)
    token = (d / "token").read_text(encoding="utf-8").strip() if (d / "token").is_file() else ""
    if not token:
        return "disabled"
    validate_settings(cfg)
    repo, cname, branch = cfg.get("repo", ""), cfg.get("cname", ""), cfg.get("branch", "gh-pages")
    private = fetch_private(cfg.get("source", "http://127.0.0.1:8787/page.json"))
    files = build(private, d, cname)
    gh = GitHub(repo, token, api or API)
    current = gh.current_files(branch)
    if current is not None and current == {n: git_blob_sha(b) for n, b in files.items()}:
        return "unchanged"
    gh.replace_branch(branch, files, f"snapshot {private.get('generatedAt', '')}", exists=current is not None)
    return "published"


def _ping(env, ok, msg, name="ping_publish"):
    """Report to an Uptimepage heartbeat (optional file `name` in the publish dir: ping_publish for the
    publisher itself, ping_probes for probe staleness). Success calls the ping URL, failure calls
    <url>/fail; msg is the request body. Never raises, never prints the URL: it is a secret."""
    d = Path(env.get("ATHRBOX_PUBLISH_DIR", "/run/athrBOX-publish"))
    try:
        url = (d / name).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):                     # ValueError: not UTF-8; main() calls this outside a try
        return
    if not url:
        return
    # no query or fragment: "/fail" would land inside it and the failure would count as a success
    if not url.startswith(("https://", "http://")) or any(c in "?#" or c.isspace() or ord(c) < 32 for c in url):
        print(f"publish: {name} is not a valid ping URL", file=sys.stderr)
        return
    req = urllib.request.Request(url if ok else url.rstrip("/") + "/fail", data=msg.encode("utf-8"),
                                 headers={"User-Agent": "athrBOX-publisher", "Content-Type": "text/plain"})
    try:
        urllib.request.urlopen(req, timeout=15).close()
    except Exception:                                 # noqa: BLE001  any error text could contain the URL
        print(f"publish: {name.replace('_', ' ')} failed", file=sys.stderr)


def probe_stale_limit(cfg):
    """probeStale seconds, 900..86400 (default 1800). The floor is hub/page.py STALE (15 min): above it a
    stale probe no longer makes the page's `online` true, so `online` then means Beszel says up."""
    try:
        return min(max(900, int(cfg.get("probeStale", "1800"))), 86400)
    except (ValueError, OverflowError):
        return 1800


def stale_probes(private, now, limit):
    """(stale, total) over the private page's machines that have a probe. Stale = online (hub/page.py:
    Beszel up and fresh, or a fresh probe) and the last probe report older than `limit` seconds. A
    machine that is off (not online) does not count, so a machine shut down at night raises nothing."""
    stale = total = 0
    for m in private.get("machines") or []:
        last = m.get("probeLastReport") if isinstance(m, dict) else None
        if not isinstance(last, str):
            continue
        total += 1
        try:
            age = now - datetime.fromisoformat(last.replace("Z", "+00:00")).timestamp()
        except ValueError:
            age = float("inf")                        # unreadable time: treat as never reported
        if m.get("online") is True and age > limit:
            stale += 1
    return stale, total


def check_probes(env):
    """Push probe staleness to ping_probes (counts only: messages may reach notification
    channels, so no machine names). Runs every cycle, also when publishing is disabled or failed.
    If the private page cannot be fetched, nothing is pushed this cycle: the ping_publish monitor
    already reports that failure, and a missing push makes this monitor alert in time as well."""
    d = Path(env.get("ATHRBOX_PUBLISH_DIR", "/run/athrBOX-publish"))
    if not (d / "ping_probes").is_file():
        return
    _, cfg = settings(env)
    try:
        private = fetch_private(cfg.get("source", "http://127.0.0.1:8787/page.json"))
    except PublishError:
        return
    stale, total = stale_probes(private, time.time(), probe_stale_limit(cfg))
    _ping(env, stale == 0, f"probes ok ({total})" if stale == 0 else f"stale probes: {stale} of {total}", "ping_probes")


def check_config(name, text):
    """Would the code in this image accept `text` as public.toml / terms.json / settings.toml?
    Run it on a new public.toml / terms.json before deploying it, because
    this code refuses keys it does not know. settings.toml is checked for the selected driver (github or
    cloudflare). Returns one line without names or values (they can be private): "ok",
    "unknown keys: N" or "rejected"."""
    try:
        text = text.decode("utf-8") if isinstance(text, bytes) else text
        raw = tomllib.loads(text) if name in ("public.toml", "settings.toml") else json.loads(text)
    except ValueError:                                # UnicodeDecodeError is a ValueError
        return "rejected"
    if not isinstance(raw, dict):
        return "rejected"
    known = set(SETTINGS_KEYS if name == "settings.toml"
                else (ex.CONFIG_KEYS if name == "public.toml" else ex.TERMS_KEYS))
    if set(raw) - known:
        return f"unknown keys: {len(set(raw) - known)}"
    if name == "settings.toml":
        try:
            validate_settings({k: str(v) for k, v in raw.items()})
        except PublishError:
            return "rejected"
        return "ok"
    try:                                              # the rest of what export and the gate check
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / name
            f.write_text(text, encoding="utf-8")
            vp = _gate_module()
            if name == "public.toml":
                ex.load_config(f)
                vp.check_config(raw)
            else:
                ex.load_terms(f)
                vp.check_terms(raw)
    except Exception:                                 # noqa: BLE001  any refusal is just "rejected"
        return "rejected"
    return "ok"


def main(argv=None, env=os.environ, api=None):
    ap = argparse.ArgumentParser(prog="hub.publish")
    ap.add_argument("--loop", action="store_true", help="run forever, every ATHRBOX_PUBLISH_INTERVAL seconds")
    ap.add_argument("--check-config", choices=["public.toml", "terms.json", "settings.toml"],
                    help="read that file from stdin, print ok / unknown keys: N / rejected, and exit")
    a = ap.parse_args(argv)
    if a.check_config:
        line = check_config(a.check_config, sys.stdin.buffer.read())
        print(line, flush=True)
        return 0 if line == "ok" else 1
    while True:
        try:
            interval = min(max(600, int(settings(env)[1].get("interval", "3600"))), 86400)  # Pages: 10 builds/hour
        except (PublishError, ValueError, OverflowError):
            interval = 3600
        try:
            result = run_once(env, api)
            print(f"publish: {result}", flush=True)
            if result != "disabled":
                _ping(env, True, result)
            rc = 0
        except PublishError as e:
            print(f"publish failed: {e}", file=sys.stderr, flush=True)
            _ping(env, False, "failed")
            rc = 1
        except Exception as e:                        # noqa: BLE001  never a traceback with values
            print(f"publish failed ({e.__class__.__name__})", file=sys.stderr, flush=True)
            _ping(env, False, "error")
            rc = 1
        try:
            check_probes(env)
        except Exception as e:                        # noqa: BLE001  never stops publishing
            print(f"publish: probe check failed ({e.__class__.__name__})", file=sys.stderr, flush=True)
        if not a.loop:
            return rc
        time.sleep(interval)


if __name__ == "__main__":
    sys.exit(main())
