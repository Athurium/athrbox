# Deploying the hub (Coolify + Pangolin)

Four containers on the Coolify app host **athr-rp-03**, no published host port:

| Service (container) | Role |
|---|---|
| `athrBOX` (`athrBOX`) | The hub (`python -m hub serve`) plus a background `collect all` loop. Built from this repository. Reaches `publisher` and `newt` over the compose network at `athrBOX:8787`; there is no `ports:` entry anywhere. Data in the volume `athrbox_athrBOX-data`. |
| `publisher` (`athrBOX-publisher`) | Public snapshot -> the public-snapshot git remote (**GitHub Pages**, or **Cloudflare Pages** via the Direct Upload driver). Own uid `10002`: it cannot read the hub's `secrets/`, and the hub (`10001`) cannot read the publish token. Reads the private page from `http://athrBOX:8787/page.json`. The publisher driver and its settings are documented in `docs/public.example.toml` and the runbooks: GitHub `gh-pages` in the publisher section below, Cloudflare in [docs/runbooks/publish-cloudflare.md](../docs/runbooks/publish-cloudflare.md). |
| `docker-proxy` (`athrBOX-docker-proxy`) | Docker socket proxy with an exact allowlist (`wollomatic/socket-proxy`): only `GET /containers/json` (optionally `/vNN.NN/` prefixed) is forwarded; inspect, logs, exec, archive, export and all write methods answer 403, and only the `athrBOX` container may connect. |
| `newt` (`athrBOX-newt`) | Pangolin site connector for the site on **athr-rp-01**. Outbound-only userspace WireGuard: no `NET_ADMIN`, no `/dev/net/tun`, no capabilities. Pangolin's two public resources target `http://athrBOX:8787`. |

The server layout this design assumes:

| Host | Where | Role |
|---|---|---|
| `athr-rp-01` | BD, metroVPS | Pangolin + Gerbil (access layer, `fosrl/pangolin:1.28.3-ee`) |
| `athr-rp-02` | SG, hostdzire | Beszel hub (+ agent); also a Coolify app host |
| `athr-rp-03` | MY, svr4u | Coolify app host that runs this stack |
| `athr-rp-04m` | DE, unesty | Coolify main (control plane; deploys the app to rp-03) |
| `athr-rp-05` | DE, berohost | dev box; runs the probe (the only probe machine for now) |
| `athr-rp-07D` | IN, hostdzire | spare Coolify app host |

The access path is **Pangolin**, not a VPN client on every machine: `hub.<domain>` is SSO-protected for people, `ingest.<domain>` takes a Pangolin Shareable Link token plus the hub's per-machine Bearer token for probes. See [`docs/runbooks/install-pangolin-newt.md`](../runbooks/install-pangolin-newt.md).

Everything below that changes a host, Coolify or Pangolin is an external change: **ask the user first, and the user runs the commands that handle secrets.**

## How a deploy works

The repository is connected to a Coolify application on **athr-rp-04m**; rp-03 is registered there as an app host. A push to `main` (or "Deploy" in the Coolify UI) makes Coolify clone the repository on rp-03, build the image from `deploy/Dockerfile` and start `deploy/compose.yaml`. There is no registry image, no CI secret and no workflow file: the previous Gitea-Actions pipeline was replaced by this.

Coolify application settings (the values that were validated against this compose file):

| Setting | Value |
|---|---|
| Build pack | Docker Compose |
| Compose file | `/deploy/compose.yaml` |
| Mode | **Raw** (deploy the file as-is; Coolify does not rewrite it) |
| Build strategy | **Compose** (build the image from the repository Dockerfile) |
| Proxy | **Custom (None)** — Pangolin terminates TLS; the stack has no domain and no published port |
| Domains / ports | none |
| Project name | `athrbox` (the compose `name:`; service keys are `athrBOX`, `publisher`, `docker-proxy`, `newt`) |

Coolify environment variables for the app (same names as `deploy/.env.example`; the `.env` file is not read by Coolify):

| Name | Value |
|---|---|
| `ATHRBOX_DIR` | `/opt/athrBOX` (or the directory with the tree below) |
| `DOCKER_GID` | `stat -c %g /var/run/docker.sock` on rp-03 |
| `ATHRBOX_COLLECT_INTERVAL` | seconds between background collector runs, default `300` |

## 1. One-time preparation of athr-rp-03 (the user runs these)

Layout of `/opt/athrBOX` (bind-mounted read-only into the containers; compose never creates it):

| Path | Content | Owner / mode | Read by |
|---|---|---|---|
| `/opt/athrBOX` | directory | `root:10001` `0750` | hub (uid 10001) |
| `hub.toml` | copy of `deploy/hub.example.toml`, placeholders filled in; `[serve] hosts` holds `hub.<domain>` and the compose names `athrBOX` / `athrBOX:8787` | `root:10001` `0640` | hub |
| `secrets/` | directory | `root:10001` `0750` | hub |
| `secrets/github_token` | GitHub fine-grained read-only token (Contents/Metadata read, plus the profile contribution calendar) | `root:10001` `0640` | hub |
| `secrets/gitea_main_token` | read-only Gitea token (`read:repository`, `read:user`) | `root:10001` `0640` | hub |
| `secrets/beszel_password` | password of a read-only Beszel account (not an admin) | `root:10001` `0640` | hub |
| `publish/` | directory | `root:10002` `0750` | publisher (uid 10002) |
| `publish/token` | token for the public-snapshot git remote. Without it the publisher logs "publish disabled" and publishes nothing. | `root:10002` `0640` | publisher |
| `publish/public.toml`, `publish/terms.json` | publish-gate config (see "Publisher config sync") | `root:10002` `0640` | publisher |
| `publish/settings.toml` | publisher interval / probe staleness (optional) | `root:10002` `0640` | publisher |
| `newt-config.secret` | JSON `{"id": ..., "secret": ..., "endpoint": "https://pangolin.<domain>"}` from the Pangolin site's Newt install dialog | `root:root` `0600` | Docker daemon, mounted as a compose secret |

`newt-config.secret` is a compose secret, not a bind mount: the Docker daemon reads it as root and mounts it at `/run/secrets/newt-config` for `newt` only.

The hub runs as uid 10001 with all capabilities dropped, and bind mounts keep the host owner and mode, so a `0600` file owned by your login user is **unreadable in the container**; the container then exits with `cannot read secret file: <name>` (it never runs degraded). `root:10001` with `0640` is the minimum that works. The publisher (10002) cannot read `secrets/`, and the hub cannot read `publish/`; keep the two trees separate.

```sh
sudo install -d -o root -g 10001 -m 0750 /opt/athrBOX /opt/athrBOX/secrets
sudo install -d -o root -g 10002 -m 0750 /opt/athrBOX/publish
sudo install -o root -g 10001 -m 0640 deploy/hub.example.toml /opt/athrBOX/hub.toml   # then edit it
sudo install -o root -g 10001 -m 0640 /dev/null /opt/athrBOX/secrets/github_token
# repeat the last line for gitea_main_token and beszel_password
sudo install -o root -g 10002 -m 0640 /dev/null /opt/athrBOX/publish/token
sudo install -o root -g root  -m 0600 /dev/null /opt/athrBOX/newt-config.secret
```

Fill each secret file by typing the value with echo off, never as a command-line argument and never through an agent:

```sh
read -rs -p 'value: ' V; echo; printf '%s' "$V" | sudo tee /opt/athrBOX/secrets/github_token >/dev/null; unset V
```

(Use the same pattern for `publish/token` and `newt-config.secret`.) Edit `hub.toml` with `sudoedit`. The addresses in it are resolved inside the compose network: service names (`athrBOX`, `docker-proxy`) and the addresses of the other hosts (`athr-rp-02` for Beszel). Tailnet and `.local` names do not resolve there.

**Verify** (prints no values):

```sh
sudo ls -ln /opt/athrBOX /opt/athrBOX/secrets /opt/athrBOX/publish   # owners/modes as in the table
sudo -u '#10001' -g '#10001' test -r /opt/athrBOX/secrets/github_token && echo readable-by-10001
sudo -u '#10002' -g '#10002' test -r /opt/athrBOX/publish/token && echo readable-by-10002
sudo grep -n '^\[serve\]' /opt/athrBOX/hub.toml                       # expect: one line
stat -c %g /var/run/docker.sock                                        # value for DOCKER_GID
```

Also, once, on rp-03: add `athrbox_athrBOX-data` to the backup (sqlite in WAL mode: stop `athrBOX` briefly before copying, or use a tool that snapshots the volume). The data is in a named volume, not on the shared host folder, because WAL needs real file locks and fsync.

## 2. Coolify application (the user, on athr-rp-04m)

Create (or reuse) the application for rp-03 with the settings in "How a deploy works" above and the three environment variables. The rp-03 host must be reachable by the Coolify main instance; that connection is the user's existing Coolify setup, not something this repository configures.

**Verify**: the application page shows the Compose build pack, Raw mode, Custom (None) proxy, no domain, and the three variables with values (Coolify shows them; no secret is among them).

## 3. First deploy

1. Sections 1 and 2 and the Pangolin site are done (`docs/runbooks/install-pangolin-newt.md`).
2. Deploy from Coolify; watch the build (Dockerfile at the repository root) and the start.
3. The first start begins with an **empty database**: the hub refuses a database whose `schema_version` differs from the code (`hub/db.py`), so never put a development database into the volume. If the hub log says `hub database schema ... != ...`, stop the stack, archive the volume (do not delete it blindly) and start with a new one.

```sh
docker ps --filter label=com.docker.compose.project=athrbox --format '{{.Names}} {{.Status}} {{.Ports}}'
docker logs athrBOX | tail     # expect: "AthuriumBox hub listening on http://0.0.0.0:8787/"
```

Then run the checklist in [`docs/runbooks/deploy-hub.md`](../runbooks/deploy-hub.md) (no published ports, `/healthz` through `docker exec`, browser SSO through Pangolin, probe POST to `ingest.<domain>`, 421 on the UI paths via the ingest hostname).

## 4. Register machines and hand out tokens

**Machines and tokens (the user runs these).** The token is printed once on stdout; redirect it so it never reaches a terminal an agent can read, and create the file private from the start:

```sh
mkdir -p -m 700 ~/athrBOX-tokens
(umask 077; docker exec athrBOX athrBOX-entrypoint machine add rp05 --role dev --os linux > ~/athrBOX-tokens/token-rp05.txt)
(umask 077; docker exec athrBOX athrBOX-entrypoint machine add rp03 --role deploy --os linux > ~/athrBOX-tokens/token-rp03.txt)
```

Roles: `dev`, `work`, `deploy`, `gitea`. The code is what the page and the probe use; it is not the hostname. Hand each token to its machine's agent through a channel the user picks (see `docs/runbooks/install-probe.md`), then delete the files. A lost token is replaced by running `machine add` again for that id.

**Security note: the hub's pages `/` and `/page.json` have no authentication of their own.** With this stack the only path from outside is Pangolin: `hub.<domain>` is Protected (Platform SSO and role access), `ingest.<domain>` is not Protected but requires the Shareable Link token on every request plus the hub's Bearer machine token. Never list `ingest.<domain>` in `[serve] hosts` (the hub would then serve the private page on the unprotected hostname), never publish a host port, and keep the ingest resource's Block Access rules on `/`, `/page.json` and `/healthz`.

## 5. Verification checklist

[`docs/runbooks/deploy-hub.md`](../runbooks/deploy-hub.md) sections 5–6 hold the current checklist with expected results. Do not call the deploy done until all hold.

## 6. Backups and rollback

Backups: add the volume `athrbox_athrBOX-data` to rp-03's backup job (**ASK THE USER FIRST**; the job is theirs).

Rollback: in Coolify, redeploy an earlier commit of this repository. Database migrations do not roll back with the image: after a `SCHEMA_VERSION` change an older image refuses the newer database, so restore the volume from backup in that case.

## Publisher config sync

The public-snapshot config exists twice: `.local/public.local.toml` and `.local/redact_terms.local.json` in the dev clone, and `/opt/athrBOX/publish/public.toml` and `terms.json` on athr-rp-03. Set `ATHRBOX_VM_EXEC` to the command prefix that runs a command on rp-03, unquoted words only:

```sh
ATHRBOX_VM_EXEC='ssh root@athr-rp-03' scripts/sync_publish.sh            # dry run
ATHRBOX_VM_EXEC='ssh root@athr-rp-03' scripts/sync_publish.sh --apply
```

The script then runs e.g. `ssh root@athr-rp-03 sudo cat /opt/athrBOX/publish/public.toml` and `ssh root@athr-rp-03 docker exec -i athrBOX-publisher python -m hub.publish --check-config public.toml`. Quoting the inner part makes the remote shell treat it as one command name.

A dry run prints "same" or "differs (N lines)" per file, never contents; `--show-diff` adds a diff, which is private. `--apply` validates the local TOML and JSON, compares every file first, then asks the running publisher whether its code accepts each file it is about to write (prints only `ok`, `unknown keys: N` or `rejected`; `ATHRBOX_PUBLISHER` overrides the container name). Any other answer, including a publisher too old to have `--check-config`, refuses the whole apply before anything is written: the publisher rejects keys it does not know, so deploy the new code first, then sync the config. Then it writes each differing or missing file through a temp file next to it that is 0640 from the start, installs it (root, group 10002, mode 0640) and re-fetches it to confirm. It touches no other file and restarts nothing: the publisher reads the files on every run.

## Publisher alerts (Uptimepage)

The publisher can ping two optional Uptimepage heartbeat monitors, each one ping URL in its own file in `/opt/athrBOX/publish/` (root, group 10002, mode 0640, like the other files there). The URLs are secrets: the publisher never prints them. A missing or empty file means no ping. A success calls the URL and a failure calls `<url>/fail`, with the status text as the request body (it shows on the monitor, not in the notification). A file that is not an http(s) URL without `?` or `#` logs "`<file>` is not a valid ping URL" and sends nothing.

| File | Pushed every run | Status |
|---|---|---|
| `ping_publish` | the publish result | up: `published` / `unchanged`; down: `failed` / `error`. Nothing is pushed while publishing is disabled (no `token`). |
| `ping_probes` | probe staleness, also when publishing is disabled or fails | up: `probes ok (n)`; down: `stale probes: k of n`. Counts only, never machine names, because messages can reach notification channels. |

A machine counts as stale when it has a probe (`probeLastReport` set), is online on the private page, and its last probe report is older than `probeStale` seconds. A machine that is switched off is not online, so it does not count. Online with a stale probe means Beszel reports the machine up, so a machine without a Beszel agent cannot be checked this way: its `online` drops with its probe, 15 minutes after the last report. If the publisher cannot fetch the private page, it pushes nothing to `ping_probes` that run: `ping_publish` reports the failure, and the missing push trips the probe monitor as well.

To create a monitor: in Uptimepage, add a **Heartbeat** monitor with a period a bit above the publisher `interval` (for `interval = 600`, 15 minutes with 5 minutes grace) and attach your notification channel to it. Write its ping URL into the file, for example `ping_probes`:

```sh
sudo install -o root -g 10002 -m 0640 /dev/null /opt/athrBOX/publish/ping_probes
sudo sh -c 'cat > /opt/athrBOX/publish/ping_probes'   # paste the ping URL, then Ctrl-D
```

Uptimepage alerts on a `/fail` call, and when the calls stop, so a dead publisher trips both monitors.

`settings.toml` keys for this (the publisher reads them on every run): `interval` (seconds between runs, 600 to 86400, default 3600) and `probeStale` (seconds, 900 to 86400, default 1800, which is two 15-minute probe intervals). A machine is flagged at most one publisher `interval` after it goes stale, plus the monitor's confirmation delay, so a long `interval` delays the alert.
