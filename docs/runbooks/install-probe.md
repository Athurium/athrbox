# Install the probe and its schedule

The probe runs on **`<probe-host>`** (Linux, code `rp-05`), where every AI coding agent runs today. It scans local Claude Code / Codex / Antigravity / OpenCode logs and git history, builds an aggregate report (numbers and opaque ids — no prompts or code), and POSTs it to `https://ingest.<domain>`.

Prerequisites: hub deployed on `<app-host>` ([deploy-hub.md](deploy-hub.md)), Pangolin resources live ([install-pangolin.md](install-pangolin.md)), machine `rp-05` registered (`deploy/README.md` section 4), Python 3.12 (stdlib only; no `pip install`).

**ASK THE USER FIRST** before choosing `git_roots`, agent log roots, or installing the systemd unit.

## 1. Install the pre-commit privacy hook

`.git/hooks` is not versioned, so install this once on every clone where you commit:

```sh
cat > .git/hooks/pre-commit <<'EOF'
#!/bin/sh
# athrBOX: block commits when scripts/privacy_scan.py finds anything; for web/ changes,
# also run scripts/check_web.py and scripts/check_web_terms.py on the staged files.
py=python3
top="$(git rev-parse --show-toplevel)"
"$py" "$top/scripts/privacy_scan.py" >&2 || exit $?
git diff --cached --name-only -- web | grep -q . || exit 0
tmp="$(mktemp -d)" || exit 2
trap 'rm -rf "$tmp"' EXIT
git ls-files -z -- web scripts/check_web.py | xargs -0 git checkout-index --prefix="$tmp/" -- || exit 2
"$py" "$tmp/scripts/check_web.py" >&2 || exit $?
if [ ! -f "$top/.local/redact_terms.local.json" ]; then
  echo "athrBOX: web/ word check skipped (no .local/redact_terms.local.json)" >&2
  exit 0
fi
"$py" "$top/scripts/check_web_terms.py" --web "$tmp/web" --try-refresh 3 >&2
EOF
chmod +x .git/hooks/pre-commit
```

Place the user-supplied `.local/redact_terms.local.json` (git-ignored) inside the clone. If it is missing, the hook fails closed (exit 2). For `web/` edits, `scripts/check_web_terms.py` also reads `.local/gate/page.private.json` if present (refresh manually with `python3 scripts/check_web_terms.py --refresh`).

**Verify**

```sh
python3 scripts/privacy_scan.py; echo "exit=$?"
```

Expect `exit=0` and no hits. Then smoke-test the hook with `git commit --allow-empty -m "hook check"` (it runs the hook and succeeds), and remove the empty commit with `git reset --soft HEAD~1`.

## 2. Create `~/.athrBOX/probe.toml`

This file lives outside the repository and is never committed.

```toml
machine = "rp-05"
tz = "Asia/Dhaka"
account_salt = "<ACCOUNT_SALT>"
codex_roots = []                                   # empty when Codex is not used
antigravity_roots = [
  "~/.gemini/antigravity-cli/conversations",
  "~/.paseo-agy-acp/account-2/antigravity-cli/conversations",
  "~/.paseo-agy-acp/account-3/antigravity-cli/conversations",
]
git_roots = ["<PROJECTS_DIR>"]                     # dirs whose direct subfolders are repos (one level)
author_emails = ["<AUTHOR_EMAIL>"]                 # filter only: only these commits count; never sent
hub_url = "https://ingest.<domain>"
hub_token_file = "~/.athrBOX/hub.token"
pangolin_token_file = "~/.athrBOX/pangolin.tokens" # two lines: token id, then token
# claude_roots defaults to ["~/.claude/projects"]
# opencode_db defaults to "~/.local/share/opencode/opencode.db"
# paseo_home defaults to "~/.paseo" (set "" to disable)
```

Notes:

- **`account_salt`:** a secret random string chosen once by the user. It **only** hashes AI subscription account ids into codes like `a_xxxxxxxx` (`probe/quota.py` `account_code`). It does **not** affect project ids (those are unsalted hashes of the normalized git remote, `probe/projects.py`). Keep `account_salt` identical on every probe machine so one account stays one account.
- **Multiple Antigravity accounts (`rp-05`):** list one directory per `GEMINI_HOME` in `antigravity_roots`. Usage from all three adds up under the single agent `antigravity`. Quota is per account: Paseo's `antigravity` source covers the main login and the owner's `antigravity-accounts` plugin the other two, each with its own account code (named `G1`–`G3` in the hub's `[accounts]`).

**Where quota comes from.** The probe reads Paseo's cached usage reports over the daemon's owner socket and never asks for a refresh (no vendor call, no credentials):

| Paseo source | Agent | Refreshed |
|---|---|---|
| `claude` | Claude Code | by Paseo, automatically |
| `antigravity`, `antigravity-accounts` | Antigravity | only when the owner presses Refresh in Paseo (Google asks for on-demand checks) |
| `opencode-go` | OpenCode | by Paseo, but weekly and monthly only; the page hides these when the hub has `OPENCODE_GO_KEY` |
| `copilot` | — | skipped (`warning: paseo: source copilot is not a contract agent`) |

A cached report older than an hour is not a sample (`warning: paseo: N cached report(s) older than an hour were skipped`); the page keeps the last good sample and shows its age.

**Verify**

```sh
python3 -m probe --config ~/.athrBOX/probe.toml scan
```

Expect `scanned N files, read M (... GB), ... rows upserted, ... unique requests, ...s`.

## 3. Write the token files

Never pass tokens on a command line or paste them into chat. Use hidden prompts (`mode 600`):

```sh
umask 077; mkdir -p ~/.athrBOX

printf 'Hub token: '; stty -echo; read -r T; stty echo; echo
printf '%s' "$T" > ~/.athrBOX/hub.token; unset T
chmod 600 ~/.athrBOX/hub.token

printf 'Pangolin token id: '; stty -echo; read -r PID; stty echo; echo
printf 'Pangolin token: '; stty -echo; read -r PTK; stty echo; echo
printf '%s\n%s\n' "$PID" "$PTK" > ~/.athrBOX/pangolin.tokens; unset PID PTK
chmod 600 ~/.athrBOX/pangolin.tokens
```

**Verify**

```sh
python3 -m probe --config ~/.athrBOX/probe.toml push
```

Expect `pushed: {"ok": true, ...}`.

- `hub refused (401)` — wrong hub Bearer token, wrong Pangolin token id/token, or Basic Header Auth enabled on the Pangolin resource.
- `hub refused (400)` — report validation error (message names the cause).
- `hub unreachable` or HTML login page instead of JSON — Pangolin site or resource issue ([install-pangolin.md](install-pangolin.md)).

Optional: `hub_alert_url_file = "~/.athrBOX/alert.url"` (an `https://` ntfy-style topic URL, mode `600`) and `hub_alert_after = 2` send an alert when `--every` fails to reach the hub (exit `75`) repeatedly. **ASK THE USER FIRST** before sending to an external notifier.

Optional taps (edit agent `settings.json` — **ASK THE USER FIRST** and back up the file; both need `jq`): `scripts/statusline-tap.sh` (`claude_quota_samples`) and `scripts/agy-statusline-tap.sh` (`antigravity_quota_samples`, also needs `sha256sum`/`shasum`).

## 4. Schedule on Linux (systemd)

**ASK THE USER FIRST.** Keep a dedicated detached worktree at `~/.athrBOX/app` so everyday edits do not break the running probe:

```sh
git worktree add --detach ~/.athrBOX/app origin/main
```

Create `/etc/systemd/system/athrbox-probe.service` (assumes the `root` user with paths under `/root`; adapt the paths and add `User=` for another user):

```ini
[Unit]
Description=AthuriumBox probe
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/root/.athrBOX/app
ExecStart=/usr/bin/python3 -m probe --config /root/.athrBOX/probe.toml push --every 900
Restart=always
RestartSec=60

[Install]
WantedBy=multi-user.target
```

Enable and start:

```sh
systemctl daemon-reload
systemctl enable --now athrbox-probe
```

**Verify**

```sh
systemctl status athrbox-probe
journalctl -u athrbox-probe -n 20 --no-pager
```

Expect `active (running)` and a `pushed: {"ok": true, ...}` line every 15 minutes.

**Update the probe:**

```sh
git -C ~/.athrBOX/app fetch && git -C ~/.athrBOX/app checkout --detach origin/main && systemctl restart athrbox-probe
```

## 5. Hub-side check and rebaseline

On `<app-host>`, confirm `last_report` advances every 15 minutes:

```sh
docker exec athrBOX python -c "import sqlite3,time;c=sqlite3.connect('/data/hub.sqlite');print([(m,None if t is None else round(time.time()-t)) for m,t in c.execute('select id,last_report from machines')])"
```

Expect an age below ~1000 seconds for `rp-05`. (`None` = never reported.)

If history legitimately shrinks (for example logs were cleaned), run on `<app-host>`:

```sh
docker exec athrBOX athrBOX-entrypoint machine rebaseline rp-05
```

then push once with `--rebaseline` on `<probe-host>` within 1 hour:

```sh
python3 -m probe --config ~/.athrBOX/probe.toml push --rebaseline
```

## Known issues

- **Paseo 0.22 and later:** there is no `~/.paseo/local-credential`; the probe connects to the owner socket named in `~/.paseo/paseo.pid` instead, so it must run as the daemon's user (root on rp-05). `warning: paseo: no owner socket or local credential` means the daemon is stopped.
- **Unpriced models:** models absent from `probe/pricing.json` show as `unpriced-model` warnings on the dashboard. `gemini-flash-worker-agy` and `alibaba-token-plan/*` are unpriced by design. After a `pricing.json` version bump the probe reprices and re-reads the OpenCode and Antigravity databases on its next run.
