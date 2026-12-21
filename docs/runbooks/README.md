# Operator runbooks

Concise procedures for the live AthuriumBox deployment. Each step marked **ASK THE USER FIRST** changes something outside this repository (hosts, Coolify, Pangolin, Beszel, Cloudflare, probe schedules) — wait for an explicit yes before running it.

## Host inventory

| Host | Role |
|---|---|
| `athr-rp-01` | Pangolin + Gerbil (only public entry) |
| `athr-rp-02` | Beszel hub (+ agent); Coolify app host |
| `athr-rp-03` | Coolify app host running the AthuriumBox hub stack |
| `athr-rp-04m` | Coolify main (control plane) |
| `athr-rp-05` | Dev box: every AI agent runs here, so it is the only probe machine |
| `athr-rp-07D` | Spare Coolify app host |

Host names keep their suffixes; machine codes on the page drop them (`rp` = remote production). Codes in use, sorted: `pc-01` (home workstation, listed first) and `rp-01` … `rp-07`. Where each host is and who hosts it stays out of this public repository (`.local/` only).

## Production at a glance (2026-12-21)

- Coolify builds the hub from the **`main`** branch; `dev` is integration only (feature branch → `dev` by PR, `dev` → `main` by a release PR).
- The probe on `athr-rp-05` runs from the detached worktree `~/.athrBOX/app` on `origin/main`.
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
| [deploy-hub.md](deploy-hub.md) | `athr-rp-03` (via Coolify on `athr-rp-04m`) | Deploy checklist and verification (settings in [`deploy/README.md`](../../deploy/README.md)) |
| [install-pangolin.md](install-pangolin.md) | `athr-rp-01`, `athr-rp-03` | Pangolin site and the `hub.<domain>` / `ingest.<domain>` resources |
| [install-beszel-agent.md](install-beszel-agent.md) | Beszel hub on `athr-rp-02` + monitored hosts | Add systems, install agents, map in `[beszel.map]` |
| [install-probe.md](install-probe.md) | `athr-rp-05` (Linux) | Privacy hook, `probe.toml`, tokens, systemd service |
| [publish-cloudflare.md](publish-cloudflare.md) | `athr-rp-03` + Cloudflare Pages | Direct Upload publisher setup and checks |
