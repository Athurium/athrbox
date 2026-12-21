# Operator runbooks

Concise procedures for the live AthuriumBox deployment. Each step marked **ASK THE USER FIRST** changes something outside this repository (hosts, Coolify, Pangolin, Beszel, Cloudflare, probe schedules) — wait for an explicit yes before running it.

## Host inventory

| Host | Where | Role |
|---|---|---|
| `athr-rp-01` | BD, metroVPS | Pangolin + Gerbil (only public entry) |
| `athr-rp-02` | SG, hostdzire | Beszel hub (+ agent); Coolify app host |
| `athr-rp-03` | MY, svr4u | Coolify app host running the AthuriumBox hub stack |
| `athr-rp-04m` | DE, unesty | Coolify main (control plane) |
| `athr-rp-05` | DE, berohost | Dev box; the only probe machine today |
| `athr-rp-07D` | IN, hostdzire | Spare Coolify app host |

Machine codes in use on the page (no suffixes; sorted by code): `pc-01` (home workstation) and `rp-01` … `rp-07`.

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
