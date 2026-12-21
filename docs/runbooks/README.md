# Operator runbooks

Concise procedures for the live AthuriumBox deployment. Each step marked **ASK THE USER FIRST** changes something outside this repository (hosts, Coolify, Pangolin, Beszel, Cloudflare, probe schedules) — wait for an explicit yes before running it.

## Host roles

The runbooks name hosts by role. Which real host plays each role (names, providers, locations) is kept out of this public repository, in the git-ignored `.local/hosts.md`.

| Placeholder | Role |
|---|---|
| `<pangolin-host>` | Pangolin + Gerbil: the public entry |
| `<beszel-host>` | Beszel hub |
| `<app-host>` | Coolify app host running the AthuriumBox hub stack |
| `<coolify-host>` | Coolify main (control plane) |
| `<probe-host>` | The machine where the AI agents run, so the one probe machine |

Machine codes on the page are short (`pc-01`, `rp-01` …; `rp` = remote production) and are public on the snapshot anyway.

## Production at a glance (2026-12-21)

- Coolify builds the hub from the **`main`** branch; `dev` is integration only (feature branch → `dev` by PR, `dev` → `main` by a release PR).
- The probe on `<probe-host>` runs from the detached worktree `~/.athrBOX/app` on `origin/main`.
- Quota: Claude and Antigravity come from Paseo through the probe; OpenCode Go from the hub's own `OPENCODE_GO_KEY` (read-only key). Account codes are named in `[accounts]` of `ATHRBOX_HUB_TOML` (`C`, `O`, `G1`–`G3`).
- Antigravity quota is refreshed only when the owner presses Refresh in Paseo (Google asks for on-demand checks); the page shows the sample's age.
- Left for last: turn Pangolin SSO back on for `hub.<domain>`, change the Beszel password, set up the public snapshot.

## Rules

- **Verify** every step before continuing.
- **ASK THE USER FIRST** before changing anything outside the repository.
- **Secrets** (machine token, Pangolin token id + token, API keys, `account_salt`) are entered by the user. Never write real domains, e-mails, IPs, tokens or URLs into git, issues or chat.

## Runbooks

| Runbook | Hosts | Purpose |
|---|---|---|
| [deploy-hub.md](deploy-hub.md) | `<app-host>` (via Coolify on `<coolify-host>`) | Deploy checklist and verification (settings in [`deploy/README.md`](../../deploy/README.md)) |
| [install-pangolin.md](install-pangolin.md) | `<pangolin-host>`, `<app-host>` | Pangolin site and the `hub.<domain>` / `ingest.<domain>` resources |
| [install-beszel-agent.md](install-beszel-agent.md) | Beszel hub on `<beszel-host>` + monitored hosts | Add systems, install agents, map in `[beszel.map]` |
| [install-probe.md](install-probe.md) | `<probe-host>` (Linux) | Privacy hook, `probe.toml`, tokens, systemd service |
| [publish-cloudflare.md](publish-cloudflare.md) | `<app-host>` + Cloudflare Pages | Direct Upload publisher setup and checks |
