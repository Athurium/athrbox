# Deploying the hub

One Compose file, [`docker-compose.yaml`](../docker-compose.yaml), configured by environment variables only. No file on the host is needed; the only state is the `athrBOX-data` volume (`athrbox_athrBOX-data`).

| Service (container) | What it does |
|---|---|
| `athrBOX` (`athrBOX`) | The hub (`python -m hub serve`) plus a background `collect all` loop. Published on loopback only (`127.0.0.1:8787`). |
| `publisher` (`athrBOX-publisher`) | Public snapshot: export, publish gate, Cloudflare Pages upload. Off until `CLOUDFLARE_TOKEN` is set. |
| `docker-proxy` (`athrBOX-docker-proxy`) | Exact-path proxy that lets `athrBOX` call `GET /containers/json` and nothing else. |

**The private view has no login of its own.** Access goes through the Pangolin site connector on the host ([`install-pangolin.md`](../docs/runbooks/install-pangolin.md)). Before Pangolin is configured, use an SSH tunnel: `ssh -L 8787:127.0.0.1:8787 <host>`, then open `http://localhost:8787/`.

Changing a host, Coolify or Pangolin is an external change: **ask the user first, and the user enters every secret.**

## 1. Coolify application

Runs on **`<app-host>`** via Coolify.

| Setting | Value |
|---|---|
| Build pack | Docker Compose |
| Base directory | `/` |
| Compose file | `/docker-compose.yaml` |
| Git branch | `main` (production; `dev` is integration only) |
| **Raw** compose mode | **On (required)** |
| Domains | none |

Raw mode ensures each service receives only the variables listed for it in `docker-compose.yaml`. Without it, Coolify passes every variable to every service (collector tokens reach `publisher`, `CLOUDFLARE_TOKEN` reaches `athrBOX`).

Without Coolify: `cp .env.example .env`, fill it in, `docker compose up -d --build`.

## 2. Environment variables

[`.env.example`](../.env.example) lists every variable.

| Name | Value |
|---|---|
| `ATHRBOX_DOMAIN` | required. Bare host name for the private view, e.g. `hub.<domain>` (no scheme, port or path). Never `ingest.<domain>`. |
| `DOCKER_GID` | required. `stat -c %g /var/run/docker.sock` on the host |
| `ATHRBOX_TZ` | default `Asia/Dhaka`; whole-hour offset zone. The public allowlist accepts `Asia/Dhaka`, `Asia/Tokyo` or `UTC`. |
| `ATHRBOX_PORT` | default `8787`; host loopback port bound to container port `8787` (`127.0.0.1:8787`) |
| `ATHRBOX_COLLECT_INTERVAL` | default `300` seconds |
| `ATHRBOX_HUB_TOML` | multiline collector and machine settings (see [`hub.example.toml`](hub.example.toml)). Empty = no data sources |
| `BESZEL_URL`, `BESZEL_USER`, `BESZEL_PASSWORD` | Beszel hub URL, read-only PocketBase account login e-mail, and password. `BESZEL_URL` and `BESZEL_USER` allow only letters, digits and `. : / @ _ + -`. The entrypoint writes `[beszel]` itself — put only `[beszel.map]` in `ATHRBOX_HUB_TOML` (adding `[beszel]` there creates a duplicate TOML table and the hub crash-loops). |
| `UPTIMEPAGE_TOKEN` | API key with scope `targets:read` only |
| `OPENCODE_GO_KEY` | optional. An OpenCode console key (the **Read only** preset is enough); the hub then reads OpenCode Go's 5-hour, weekly and monthly quota itself every collect run, and the page hides the OpenCode windows Paseo relays. Hub service only |
| `GITHUB_TOKEN`, `GITEA_MAIN_TOKEN` | read-only tokens for git sources you configure |
| `CLOUDFLARE_*`, `ATHRBOX_PUBLIC_TOML`, `ATHRBOX_TERMS_JSON` | public snapshot: [`publish-cloudflare.md`](../docs/runbooks/publish-cloudflare.md) |
| `ATHRBOX_PING_PUBLISH`, `ATHRBOX_PING_PROBES` | optional Uptimepage heartbeat ping URLs (section 6) |

Coolify rules:

- **Every variable must be runtime-only.** Untick **Build time** — `deploy/Dockerfile` has no `ARG`, and build-time values leak into the build.
- For every **new** variable found in the Compose file, Coolify auto-creates a build-time entry and a **Preview Deployments** copy. Delete the preview copy and untick **Build time** (previews are unused).
- Mark `ATHRBOX_HUB_TOML`, `ATHRBOX_PUBLIC_TOML` and `ATHRBOX_TERMS_JSON` as **multiline**, and any value containing `$` as **literal**.
- Changing a runtime variable needs only a **restart**, not a rebuild.

## 3. `ATHRBOX_HUB_TOML` reference

The entrypoint prepends `db`, `host`, `port`, `tz` and appends `[beszel]` (when `BESZEL_URL` is set) and `[serve]`, so do not set those here.

- `[beszel.map]` — exact Beszel system name → machine code (e.g. `"<BESZEL_SYSTEM_NAME>" = "rp-03"`). Unmapped systems are dropped and reported as a `machine-config` warning with a count.
- `[machines.<code>]` — optional display metadata per machine code (`pc-01`, `rp-01` … `rp-07`; no suffixes; the page sorts machines by code):
  - `label` — keep short (~20 chars fit after the code badge). Masked in the public snapshot unless allowlisted.
  - `location` — private-only badge (max 32 chars). Dropped from the public snapshot.
  - `os` — `linux` | `macos` | `windows`
  - `role` — `dev` | `work` | `deploy` | `gitea`
  - `icon` — `laptop` | `desktop` | `server` | `vm` | `nas` | `mini` | `cloud` | `pi`
  - `color` — `blue` | `green` | `paper` | `violet` | `orange` | `cyan` | `yellow` | `red`
  - Machine codes themselves appear in the public snapshot (list them in `codes` in `ATHRBOX_PUBLIC_TOML`).
- `[uptimepage]` — `token_env = "UPTIMEPAGE_TOKEN"`, `machine = "rp-03"` (optional `org` if the key is not bound to one org, optional `url` to override `https://app.uptimepage.dev`). The hub itself only reads (`targets:read`). Monitors are created in the Uptimepage account; when calling `POST /api/v1/targets`, the `http` `check` object requires all fields including `headers`, `body`, `expected_body_contains`, `verify_tls`, `basic_auth`, `bearer_token` and `ip_version` (verified on 2026-12-20 when creating a monitor).
- `[docker]` — `url = "http://docker-proxy:2375"`, `machine = "rp-03"`.
- `[accounts]` — display codes for AI subscription accounts: `"<account id>" = "<CODE>"`. Account ids are the opaque `a_xxxxxxxx` hashes the probe sends (and `a_opencode_go` for the hub's own OpenCode source); the page shows the code instead and warns about accounts without one. Production uses `C` (Claude), `O` (OpenCode), `G1`–`G3` (Antigravity).
- `[opencode_go]` — optional `key_env` to read the OpenCode key from another variable (default `OPENCODE_GO_KEY`).

Renaming a machine code: Beszel history and Docker `container_state` rows are both replaced on the next collect run, so they follow the new code cleanly.

## 4. Deploy and register machines

Deploy, then run [`deploy-hub.md`](../docs/runbooks/deploy-hub.md). The hub refuses a database whose `schema_version` differs from the code, so always start fresh on a new deploy — never copy a development database into the data volume (a dev DB with the same schema version would be accepted silently).

**The user runs `machine add` (an agent never runs it or reads the token).** The command is `athrBOX-entrypoint machine add` (not `add-machine`). The token is printed once; only its SHA-256 hash is stored, and running it again replaces the token.

Prefer redirecting straight to a private file outside the repository on **`<app-host>`**:

```sh
(umask 077; docker exec athrBOX athrBOX-entrypoint machine add rp-05 --role dev --os linux > ~/token-rp-05.txt)
```

If run inside Coolify's `athrBOX` container terminal, the user copies the token from their own screen instead.

Roles: `dev`, `work`, `deploy`, `gitea`. OS: `linux`, `macos`, `windows`. Hand the token over via the hidden prompt in [`install-probe.md`](../docs/runbooks/install-probe.md), then delete the temporary file.

## 5. Backups and rollback

Back up the named volume `athrbox_athrBOX-data` (stop `athrBOX` for a clean copy, or snapshot the volume).

Rollback: redeploy an earlier commit. After a `SCHEMA_VERSION` bump in `hub/db.py`, an older image refuses the newer database — restore the matching volume snapshot too.

## 6. Publisher alerts (optional)

Two Uptimepage **Heartbeat** monitors, each with its ping URL in a variable. URLs are secrets and never printed.

| Variable | Sent every run | Status |
|---|---|---|
| `ATHRBOX_PING_PUBLISH` | publish result | up: `published` / `unchanged`; down: `failed` / `error`. Skipped while publishing is disabled. |
| `ATHRBOX_PING_PROBES` | probe staleness (also runs while publishing is off) | up: `probes ok (n)`; down: `stale probes: k of n`. Counts only, no machine names. |

Success calls `<url>`; failure calls `<url>/fail`. Set the monitor period slightly above `ATHRBOX_PUBLISH_INTERVAL` (seconds, 600–86400, default `3600`). A machine is stale when it is online on the private page and its last probe report is older than `probeStale` (default `1800` s / 30 min).
