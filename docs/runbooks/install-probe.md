# Install the probe and its schedule

Machines: the probe runs on the dev box `athr-rp-05` (Linux) for now. The probe reads local Claude Code / Codex / Antigravity / OpenCode logs and git history, builds an aggregate report (numbers and opaque project ids, no prompts or code), and POSTs it to the hub through the Pangolin-exposed ingest resource.

Prerequisites: the hub deployed on `athr-rp-03` ([deploy-hub.md](deploy-hub.md)) and its Pangolin resources live ([install-pangolin-newt.md](install-pangolin-newt.md)). Python 3.12 (standard library only; no `pip install`).

Which projects and repositories this machine reports is the user's call, project by project (private repositories included or not). **ASK THE USER FIRST** which directories go into `git_roots` and which agent log roots to read.

## 1. Clone and install the pre-commit privacy hook

`.git/hooks` is not versioned, so every clone needs this once. Without it a commit can leak private names.

```sh
git clone <REPO_URL> <CLONE_PATH>
cd <CLONE_PATH>
```

macOS (create `.git/hooks/pre-commit`, then make it executable):

```sh
cat > .git/hooks/pre-commit <<'EOF'
#!/bin/sh
# athrBOX: refuse to commit when the privacy scan finds anything (scripts/privacy_scan.py), and, when the
# commit touches web/, when the staged web/ fails scripts/check_web.py or the publish gate would refuse it
# (scripts/check_web_terms.py; it refreshes the cached private page if the hub answers within 3 s).
py=python3
top="$(git rev-parse --show-toplevel)"
"$py" "$top/scripts/privacy_scan.py" >&2 || exit $?
git diff --cached --name-only -- web | grep -q . || exit 0
tmp="$(mktemp -d)" || exit 2
trap 'rm -rf "$tmp"' EXIT
git ls-files -z -- web scripts/check_web.py | xargs -0 git checkout-index --prefix="$tmp/" -- || exit 2
"$py" "$tmp/scripts/check_web.py" >&2 || exit $?          # the staged web/ (check_web.py reads the web/ beside it)
# unreachable while privacy_scan needs the list; kept fail-safe
if [ ! -f "$top/.local/redact_terms.local.json" ]; then
  echo "athrBOX: web/ word check skipped (no .local/redact_terms.local.json)" >&2
  exit 0
fi
"$py" "$top/scripts/check_web_terms.py" --web "$tmp/web" --try-refresh 3 >&2
EOF
chmod +x .git/hooks/pre-commit
```

Windows (Git Bash; the hook runs under Git for Windows' shell): same content, with `py=python` instead of `py=python3` if `python3` is not on the PATH.

When a commit touches `web/`, the hook also runs `scripts/check_web.py` and `scripts/check_web_terms.py` on the staged `web/` files; the second is the publish gate's own word matcher with the real word list, so an edit that would make the gate refuse every publish is caught at commit time (backlog A7). It reads the private page cached at `.local/gate/page.private.json` for the derived names (repository names, commit ids, branch parts); the hook refreshes it when the hub answers within 3 s and otherwise uses the cache; refresh it by hand from a device that can reach the hub with `python3 scripts/check_web_terms.py --refresh` (source: `--source`, else `$ATHRBOX_GATE_SOURCE`, else `hub_url` in `~/.athrBOX/probe.toml` plus `/page.json`). It prints the cache's age and warns above 7 days. Without the cache it checks the word list only and says so. Hits are printed as `web/<file>:<line> term #<n>`, never the word.

The scan needs the private term list `.local/redact_terms.local.json` (git-ignored). The user hands it over separately; place it at that path inside the clone. If it is missing the hook fails closed (exit 2, "setup error") and blocks every commit, which is the intended behaviour.

**Verify**
```sh
python3 scripts/privacy_scan.py; echo "exit=$?"
```
Expect `exit=0` and no findings. Then `git commit --allow-empty -m "hook check"` runs the hook and succeeds; remove that commit with `git reset --soft HEAD~1`. Repeat on every other clone of this repository on the machine.

## 2. Probe configuration (outside the repository)

Create `~/.athrBOX/probe.toml` (Windows: `%USERPROFILE%\.athrBOX\probe.toml`). This file is never committed.

```toml
machine = "<MACHINE_CODE>"                  # e.g. athr-rp-05, as assigned in hub.toml [machines]
tz = "Asia/Tokyo"
account_salt = "<ACCOUNT_SALT>"             # MUST be identical on every machine
git_roots = ["<PROJECTS_DIR>"]              # directories whose subfolders are repositories
author_emails = ["<AUTHOR_EMAIL>"]
hub_url = "https://ingest.<DOMAIN>"        # the Pangolin ingest resource
hub_token_file = "~/.athrBOX/hub.token"
pangolin_token_file = "~/.athrBOX/pangolin.tokens"   # two private lines: access-token id, access token
                                           # (skip this key when the hub is NOT behind Pangolin)
hub_token_file = "~/.athrBOX/hub.token"
# claude_roots / codex_roots / antigravity_roots default to ~/.claude/projects, ~/.codex/sessions
# and ~/.gemini/antigravity-cli/conversations; opencode_db defaults to
# ~/.local/share/opencode/opencode.db (one SQLite database for every OpenCode session)
# paseo_home = "~/.paseo"                   # Paseo's cached quota reports; "" turns the collector off
```

`account_salt` is a random string chosen once by the user and handed over separately. If two machines use different salts, the same project gets different ids on the hub and usage is split. Check by comparing the salt with the user, not by looking it up in the repository (it is not there).

**Verify**
```sh
python3 -m probe --config ~/.athrBOX/probe.toml scan
```
Expect a line like `scanned N files, read M (... GB), ... rows upserted, ... unique requests`. The first scan can take a while; later ones take seconds.

## 3. Hub token handover

The hub prints one token per machine when the user (or the deploy agent) registers it: `deploy/README.md` section 3. The user gives it to you directly, outside the repository and outside any logged channel.

The token must not appear on a command line (it would land in shell history and process listings). Type or paste it at a silent prompt.

macOS:
```sh
umask 077; mkdir -p ~/.athrBOX
printf 'Hub token: '; stty -echo; read -r T; stty echo; echo
printf '%s' "$T" > ~/.athrBOX/hub.token; unset T
chmod 600 ~/.athrBOX/hub.token
```
Windows (PowerShell):
```powershell
New-Item -ItemType Directory -Force "$HOME\.athrBOX" | Out-Null
$s = Read-Host 'Hub token' -AsSecureString
$t = [System.Net.NetworkCredential]::new('', $s).Password
Set-Content -NoNewline -Path "$HOME\.athrBOX\hub.token" -Value $t
Remove-Variable t, s
icacls "$HOME\.athrBOX\hub.token" /inheritance:r /grant:r "$($env:USERNAME):(R,W)"
```

**Verify**
```sh
python3 -m probe --config ~/.athrBOX/probe.toml push
```
Expect `pushed: {"ok": true, ...}`. `hub refused (401)` = wrong token or machine id mismatch; `hub refused (400)` mentions the cause (for example a machine code that differs from the one the token is bound to); `hub unreachable` or a Pangolin login page instead of JSON = site or resource problem, go back to [install-pangolin-newt.md](install-pangolin-newt.md).

Optional, macOS only: the Claude Code quota samples come from `scripts/statusline-tap.sh` wrapped around the statusline command and configured via `claude_quota_samples`. That edits `~/.claude/settings.json`: **ASK THE USER FIRST**, back the file up, and describe the rollback.

Optional, macOS / Linux: Antigravity's quota windows and plan come the same way from `scripts/agy-statusline-tap.sh` (needs `jq` and `shasum` or `sha256sum`). Copy it next to the CLI config, wrap `statusLine.command` in `~/.gemini/antigravity-cli/settings.json` as `ATHRBOX_DATA=<dir> sh <copy of the tap> <original command>`, and set `antigravity_quota_samples = ["<dir>/antigravity_quota.jsonl"]`. Same rule: **ASK THE USER FIRST**, back the file up, rollback = restore the backup. The tap writes a sha256 of the login e-mail, never the e-mail. The new account's hash shows up as an `unnamed-account` warning on the private page; give it a code in hub `[accounts]` and in the public `codes`.

OpenCode's quota windows (rolling 5-hour, weekly, monthly) and its plan come from Paseo, not from a tap: Paseo polls the vendor usage endpoint and caches the answer, and the probe reads that cache over Paseo's local WebSocket. Nothing to configure when Paseo runs on the same machine under `~/.paseo`; the collector is on by default and asks Paseo for no refresh, so it never causes a vendor API call and never touches vendor credentials. Set `paseo_home = ""` to turn it off, or `paseo_home = "<dir>"` when Paseo's home is elsewhere (`paseo_url` only when the daemon listens on another port). A machine without Paseo needs nothing: a missing home directory is silent. Verify with `python3 -m probe --config ~/.athrBOX/probe.toml report | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["quota"]))'` — an OpenCode account with its `7d`/`30d` windows appears; a report whose cache Paseo has not refreshed for over an hour is skipped with a warning, as is any Paseo source that is not one of the four agents. The new account's hash shows up as an `unnamed-account` warning on the private page until it gets a code in hub `[accounts]` and the public `codes`.

The Claude and Antigravity taps above stay as they are: Paseo's samples sit beside them and the newer one wins per window.

## 4. Schedule: every 15 minutes

### macOS (launchd)

**ASK THE USER FIRST** (creates a login item). The probe stays running and pushes every 900 s itself (`push --every 900`, one fresh push process per cycle); launchd only keeps it alive (`KeepAlive`). Do not use launchd's `StartInterval` timer: on the dev Mac it stopped firing for about 38 hours while the job still looked loaded. Create `~/Library/LaunchAgents/athrBOX.probe.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>athrBOX.probe</string>
  <key>ProgramArguments</key><array>
    <string><PYTHON3_ABSOLUTE_PATH></string><string>-m</string><string>probe</string>
    <string>--config</string><string><HOME_DIR>/.athrBOX/probe.toml</string><string>push</string>
    <string>--every</string><string>900</string>
  </array>
  <key>WorkingDirectory</key><string><CLONE_PATH></string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string><HOME_DIR>/.athrBOX/probe.log</string>
  <key>StandardErrorPath</key><string><HOME_DIR>/.athrBOX/probe.log</string>
</dict></plist>
```
launchd does not expand `~`, so write absolute paths in this file (it lives outside the repository). Replacing an older `StartInterval` agent (or a hand-written loop script): run the `bootout` below first, then rewrite the file. Then:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/athrBOX.probe.plist
```
**Verify**
```sh
launchctl print gui/$(id -u)/athrBOX.probe | grep -E 'state|last exit'
tail -n 3 ~/.athrBOX/probe.log
```
Expect `state = running`, `last exit code = (never exited)` (the loop does not exit; a failed push is logged and retried 900 s later) and a `pushed:` line in the log within a minute, then one every 15 minutes. The loop starts each push as a new process, so a `git pull` in the clone takes effect from the next push without a restart. Remove: `launchctl bootout gui/$(id -u)/athrBOX.probe`.

**Optional: alert when the hub is unreachable** (`--every` only; **ASK THE USER FIRST**, it sends to a third-party service). The hub's monitor runs on the hub's own VM, so it cannot report that VM being down; a resident probe on another machine can. The user puts the full topic URL of their ntfy-style notifier (the same one the monitor uses) into a private file, `chmod 600`, and the agent adds to `probe.toml`:
```toml
hub_alert_url_file = "~/.athrBOX/alert.url"
hub_alert_after = 2                         # pushes in a row that cannot reach the hub (2 x 900 s = 30 min)
```
After that many pushes in a row exit with code 75 ("hub unreachable" / "hub connection failed") the loop POSTs one alert, and one "reachable again" at the first push that reaches the hub (exit 0, or 4 when the hub refused the report). Any other exit (a crash) leaves the count as it is. The message names only the machine code and the duration. The URL must be `https://`. "Unreachable" is seen from this machine: enable it on an always-on machine with a steady Tailscale connection, and on an alert check this machine's Tailscale first. The loop reads this setting when it starts: `launchctl kickstart -k gui/$(id -u)/athrBOX.probe` after changing it. A missing or unreadable file only turns the alert off (`hub alert off: ...` in the log). Enable it on one machine only, or each one alerts.

### Windows (Task Scheduler)

**ASK THE USER FIRST**. In PowerShell, as the normal user (no admin needed):

```powershell
$py  = "<PYTHON_DIR>\pythonw.exe"      # pythonw: no console window every 15 minutes
$cfg = "$HOME\.athrBOX\probe.toml"
$act = New-ScheduledTaskAction -Execute $py -Argument "-m probe --config `"$cfg`" push" -WorkingDirectory "<CLONE_PATH>"
$trg = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 15)
$set = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName "athrBOX-probe" -Action $act -Trigger $trg -Settings $set
```
**Verify**
```powershell
Start-ScheduledTask -TaskName "athrBOX-probe"; Start-Sleep 30
Get-ScheduledTaskInfo -TaskName "athrBOX-probe" | Select-Object LastRunTime, LastTaskResult
```
Expect `LastTaskResult` 0 (75 = could not reach the hub, 4 = the hub refused the report). Under `pythonw.exe` there is no console: the probe appends its output to `%USERPROFILE%\.athrBOX\probe.log` (rotated at 1 MB); check there, or run the push command by hand once with `python.exe` (step 3). An existing task that still uses `python.exe` flashes a console window on every run: re-register it with `pythonw.exe` from the same directory. The probe starts `git` with `CREATE_NO_WINDOW`, so those child processes open no window either. Remove: `Unregister-ScheduledTask -TaskName athrBOX-probe -Confirm:$false`.

## 5. End check

On the hub side the machine's `last_report` moves forward every 15 minutes. From the deploy VM:
```sh
docker exec athrBOX python -c "import sqlite3,time;c=sqlite3.connect('/data/hub.sqlite');print([(m,None if t is None else round(time.time()-t)) for m,t in c.execute('select id,last_report from machines')])"
```
Expect each registered machine with an age below about 1000 seconds. `None` means that machine has never reported (go back to step 3 for it).

If a machine's history legitimately shrinks (for example logs were cleaned), the hub refuses the report; the user decides, then runs `python -m hub --config ... machine rebaseline <ID>` on the hub and pushes with `--rebaseline`.
