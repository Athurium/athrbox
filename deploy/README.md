# Deploying the hub

One Compose file, [`docker-compose.yaml`](../docker-compose.yaml), configured by environment variables only. No file on the host is needed; the only state is the `athrBOX-data` volume.

| Service (container) | What it does |
|---|---|
| `athrBOX` (`athrBOX`) | The hub (`python -m hub serve`) plus a background `collect all` loop. Published on the host's loopback only (`127.0.0.1:8787`). |
| `publisher` (`athrBOX-publisher`) | Public snapshot: export, publish gate, Cloudflare Pages upload. Off until `CLOUDFLARE_TOKEN` is set. |
| `docker-proxy` (`athrBOX-docker-proxy`) | Lets the hub list containers and nothing else (`GET /containers/json`). |

**The private view has no login of its own.** The stack is reachable only from the host itself. People and probes get in through an access layer on that host (Pangolin CLI: [`install-pangolin.md`](../docs/runbooks/install-pangolin.md)). Until it is set up, use an SSH tunnel: `ssh -L 8787:127.0.0.1:8787 <host>`, then open `http://localhost:8787/`.

Changing a host, Coolify or Pangolin is an external change: **ask the user first, and the user enters every secret.**

## 1. Coolify application

| Setting | Value |
|---|---|
| Build pack | Docker Compose |
| Base directory | `/` |
| Compose file | `/docker-compose.yaml` |
| **Raw** compose mode | **On. Required** (see below) |
| Domains | none |

Why Raw: otherwise Coolify attaches its `.env` to every service, so the publisher receives the collector tokens and the hub receives the Cloudflare token. In Raw mode each service gets only the variables listed for it in the Compose file.

Without Coolify: `cp .env.example .env`, fill it in, `docker compose up -d --build`.

## 2. Environment variables

[`.env.example`](../.env.example) lists them all.

| Name | Value |
|---|---|
| `ATHRBOX_DOMAIN` | required. The one public host name the private view answers to, e.g. `hub.<domain>`. Never the ingest name. |
| `DOCKER_GID` | required. `stat -c %g /var/run/docker.sock` on the host |
| `ATHRBOX_TZ` | default `Asia/Dhaka`; a whole-hour offset zone. The public snapshot accepts only `Asia/Dhaka`, `Asia/Tokyo` or `UTC`, and shows it |
| `ATHRBOX_HUB_TOML` | collector settings, from [`hub.example.toml`](hub.example.toml). Empty = no data sources |
| `BESZEL_URL`, `BESZEL_USER` | Beszel hub and its read-only account; the hub then writes `[beszel]` itself, so `ATHRBOX_HUB_TOML` holds only `[beszel.map]` |
| `BESZEL_PASSWORD`, `UPTIMEPAGE_TOKEN`, `GITHUB_TOKEN`, `GITEA_MAIN_TOKEN` | read-only tokens for the sources you configure |
| `CLOUDFLARE_*`, `ATHRBOX_PUBLIC_TOML`, `ATHRBOX_TERMS_JSON` | public snapshot: [`publish-cloudflare.md`](../docs/runbooks/publish-cloudflare.md) |

In Coolify, turn **Build time off on every variable** (Coolify ticks it on the placeholders it creates): a build-time value is passed into the image build, where a token can end up in the image. Mark `ATHRBOX_HUB_TOML`, `ATHRBOX_PUBLIC_TOML` and `ATHRBOX_TERMS_JSON` as **multiline**, and any value containing `$` as **literal**.

## 3. Deploy and register machines

Deploy, then run the checklist in [`deploy-hub.md`](../docs/runbooks/deploy-hub.md). The database starts empty; the hub refuses a database whose `schema_version` differs from the code, so never copy a development database into the volume.

Each probe machine needs a token. It is printed once, so send it straight into a private file (the user runs this):

```sh
(umask 077; docker exec athrBOX athrBOX-entrypoint machine add rp05 --role dev --os linux > token-rp05.txt)
```

Roles: `dev`, `work`, `deploy`, `gitea`. Hand the token over ([`install-probe.md`](../docs/runbooks/install-probe.md)), then delete the file. Running `machine add` again replaces a lost token.

## 4. Backups and rollback

Back up the volume `athrbox_athrBOX-data` (stop `athrBOX` for the copy, or snapshot the volume).

Rollback: redeploy an earlier commit. After a `SCHEMA_VERSION` change an older image refuses the newer database: restore the volume too.

## 5. Publisher alerts (optional)

Two Uptimepage **Heartbeat** monitors, each with its ping URL in a variable. The URLs are secrets and are never printed.

| Variable | Sent every run | Status |
|---|---|---|
| `ATHRBOX_PING_PUBLISH` | the publish result | up: `published` / `unchanged`; down: `failed` / `error`. Nothing while publishing is disabled. |
| `ATHRBOX_PING_PROBES` | probe staleness, also while publishing is off | up: `probes ok (n)`; down: `stale probes: k of n`. Counts only, never machine names. |

A success calls the URL, a failure calls `<url>/fail`. Set the monitor period a bit above `ATHRBOX_PUBLISH_INTERVAL` (seconds, 600 to 86400, default 3600), so a dead publisher alerts too. A machine is stale when it is online on the private page but its last probe report is more than 30 minutes old.
