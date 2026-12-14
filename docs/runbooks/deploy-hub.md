# Deploy the hub on athr-rp-03 (Coolify + Pangolin)

The hub stack runs on the Coolify app host **athr-rp-03** (MY, svr4u); Coolify main on **athr-rp-04m** builds and deploys it from this repository. **athr-rp-01** runs Pangolin + Gerbil and is the only public entry (`hub.<domain>` for people, `ingest.<domain>` for probes). Details and the file layout are in [`deploy/README.md`](../../deploy/README.md); the Pangolin side is [`install-pangolin-newt.md`](install-pangolin-newt.md); this page is the order of work and who does what.

**ASK THE USER FIRST** before touching rp-01, rp-03, rp-04m, Coolify settings or Pangolin resources. Publishing a host port is not part of this design (newt is outbound-only); if a step seems to need one, stop and ask.

**Secrets rule:** the user types every token, key and the newt config themselves (echo off, on rp-03 or in the Pangolin dialog), and runs `machine add` themselves with the output redirected to a private file. An agent does not read, receive or echo a secret value; a value printed in an agent's terminal ends up in its transcript. Agents only check names, owners, modes, container state and `set` / `not set`.

## 1. Clone and install the privacy hook

Clone the repository where you edit it and follow [install-probe.md](install-probe.md) step 1 (the hook is per clone).

**Verify**: run `.git/hooks/pre-commit; echo $?` in the clone. Expect exit code 0, or 2 with a "setup error" message if the private term list has not been handed over yet (hand-over is the user's step).

## 2. Prepare `/opt/athrBOX` on athr-rp-03 (the user)

`deploy/README.md` section 1: `hub.toml` (with `[serve] hosts`), `secrets/*`, `publish/*`, `newt-config.secret`; owner `root:10001` mode `0640` for the hub tree, `root:10002` mode `0640` for `publish/`, `newt-config.secret` as a compose secret (`root:root` `0600`).

**Verify** (no values shown): `sudo ls -ln /opt/athrBOX /opt/athrBOX/secrets /opt/athrBOX/publish` shows the owners and modes from the table; `sudo -u '#10001' -g '#10001' test -r /opt/athrBOX/secrets/github_token && echo readable-by-10001`; `sudo -u '#10002' -g '#10002' test -r /opt/athrBOX/publish/token && echo readable-by-10002`; `stat -c %g /var/run/docker.sock` prints the value for `DOCKER_GID`.

## 3. Pangolin site and resources on athr-rp-01 (the user)

Follow [`install-pangolin-newt.md`](install-pangolin-newt.md): create the site for rp-03, copy its Newt config into `/opt/athrBOX/newt-config.secret` on rp-03, create the two public HTTP resources (`hub.<domain>` Protected by Platform SSO, `ingest.<domain>` with a Shareable Link token and Block Access rules on `/`, `/page.json`, `/healthz`), all targeting `http://athrBOX:8787`.

**Verify**: after the stack starts (step 5), the site shows online in the Pangolin dashboard and `docker ps` reports `athrBOX-newt` healthy. Before that, `docker compose config` on rp-03 (or Coolify's compose preview) must accept `newt-config.secret`, and the JSON must have `id`, `secret` and `endpoint`.

## 4. Coolify application (the user, on athr-rp-04m)

`deploy/README.md` "How a deploy works": Docker Compose build pack, `/deploy/compose.yaml`, **Raw** mode, **Compose** build strategy, Proxy **Custom (None)**, no domain, no ports, and the `ATHRBOX_DIR` / `DOCKER_GID` / `ATHRBOX_COLLECT_INTERVAL` environment variables.

**Verify**: the Coolify page lists those settings and the three variables. There is no registry secret to read aloud.

## 5. First deploy

Deploy from Coolify and watch the build (the Dockerfile is built on rp-03) and the start. A failed bind mount (`create_host_path: false`) stops the stack with a "no such file or directory" instead of starting with an empty config tree; fix section 2 and redeploy.

**Verify**: `docker ps --filter label=com.docker.compose.project=athrbox --format '{{.Names}} {{.Status}} {{.Ports}}'` shows four containers, `athrBOX` and `newt` healthy, and an empty Ports column; `docker logs athrBOX | tail` contains `athrBOX hub listening`. The database starts empty (a development database is refused by the `schema_version` check).

## 6. Verification checklist

Each item has an expected result. Do not call the deploy done until all hold.

1. **Nothing is published on rp-03.**
   ```sh
   docker ps --format '{{.Names}} {{.Ports}}' | grep -E '^athrBOX'   # expect: Ports column empty for all four
   curl -m 5 http://<RP03_ADDRESS>:8787/healthz                       # expect: connection refused or timeout
   ```
2. **The hub answers inside its container only.**
   ```sh
   docker exec athrBOX python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8787/healthz', timeout=3).read().decode())"
   # expect: {"ok": true}
   ```
3. **People reach it through Pangolin SSO.** Open `https://hub.<domain>/` in a browser: Pangolin asks for the platform login, then the page renders. A request to `/page.json` without a Pangolin session must not return the JSON.
4. **Wrong Host is refused (421).**
   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: evil.example' https://hub.<domain>/page.json   # expect: 421
   ```
   If item 3 returns 421 instead, `[serve] hosts` in `/opt/athrBOX/hub.toml` is missing `hub.<domain>` or the compose name `athrBOX` (the name newt may forward with): fix it and redeploy/restart the hub.
5. **The ingest hostname cannot read the UI.** With the Shareable Link headers on the request:
   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' \
     -H "P-Access-Token-Id: $PAN_ACCESS_TOKEN_ID" -H "P-Access-Token: $PAN_ACCESS_TOKEN" \
     https://ingest.<domain>/page.json     # expect: 421
   ```
   The same request to `https://ingest.<domain>/healthz` must be stopped by the Pangolin Block Access rule (403/404), not answer `{"ok": true}`. `ingest.<domain>` must never appear in `[serve] hosts`.
6. **A probe-style POST passes both auth layers.** With a real machine token and the Shareable Link headers, an empty body reaches the hub's token check and is rejected as a malformed report (HTTP 400), not as an auth failure:
   ```sh
   curl -s -o /dev/null -w '%{http_code}\n' -X POST https://ingest.<domain>/ingest \
     -H "P-Access-Token-Id: $PAN_ACCESS_TOKEN_ID" -H "P-Access-Token: $PAN_ACCESS_TOKEN" \
     -H "Authorization: Bearer $MACHINE_TOKEN" -H 'Content-Type: application/json' --data '{}'
   # expect: 400 (the body is not a report)
   ```
   Drop the `Authorization` header: expect 401 `{"error": "bad token"}`. Drop the Pangolin headers: expect a Pangolin 401/403, not the hub's JSON. A 401 for the full request means one of the two token layers is wrong.
7. **Secrets loaded** (names only, no values):
   ```sh
   docker exec athrBOX athrBOX-entrypoint check-secrets
   # expect: one "NAME: set" line per file in secrets/ (GITHUB_TOKEN, GITEA_MAIN_TOKEN, BESZEL_PASSWORD)
   ```
8. **Docker proxy lists only.**
   ```sh
   docker exec athrBOX python -c "import urllib.request as u,urllib.error as e
for p in ('/containers/json?all=1','/containers/x/json','/containers/x/logs','/info'):
    try: print(p, u.urlopen('http://docker-proxy:2375'+p, timeout=5).status)
    except e.HTTPError as x: print(p, x.code)"
   # expect: 200, then 403, 403, 403 (a 404 for /containers/x/json means the proxy let it through: fix the allowlist)
   ```
   If `docker-proxy` does not start with `read_only` and `cap_drop`, drop `read_only` first, then `cap_drop`, and note which one was needed.
9. **newt is a userspace, outbound-only connector.**
   ```sh
   docker inspect -f '{{.HostConfig.CapAdd}} {{.HostConfig.Privileged}} {{.HostConfig.PortBindings}}' athrBOX-newt
   # expect: [] false map[]
   ```
   The Pangolin dashboard shows `athrBOX-newt` (or the site) online; no `NET_ADMIN`, no `/dev/net/tun`, no published port.
10. **A collector run works.** `docker exec athrBOX athrBOX-entrypoint collect all` prints lines for github, gitea and `monitors:` without `error`. The retired VPN monitor is reported as `skipped` (there is no section for it in `hub.toml` any more). A plain `docker exec athrBOX python -m hub ...` would not have the secrets: always go through `athrBOX-entrypoint`.

## 7. Collectors and the Gitea organisation check

```sh
docker exec athrBOX athrBOX-entrypoint collect all
```
**Verify**: no `error` entries in the `monitors:` line; `github:` and `gitea:` print counts.

Organisation repositories: pick one organisation repository you contribute to and check that `GET /api/v1/user/repos?limit=50` lists it. The user runs this check (it needs the token): `printf 'Authorization: token %s\n' "$(sudo cat /opt/athrBOX/secrets/gitea_main_token)" | curl -sS -H @- "<GITEA_URL>/api/v1/user/repos?limit=50"` (the token goes through stdin, not the command line). If it is missing, report to the lead: the collector in `hub/sources.py` needs a `/orgs/{org}/repos` listing added. Do not patch it on rp-03.

## 8. Register machines and hand out tokens (the user)

`deploy/README.md` section 4: `docker exec athrBOX athrBOX-entrypoint machine add <code> --role ... --os ... > <private file>` under `umask 077`. Today athr-rp-05 is the only probe machine; no off-LAN machine. The user hands each token to the matching machine's agent through a channel they choose (direct paste at a silent prompt; not a file in the repository, not a logged message), then deletes the files.

## 9. Backups and rollback

Backups: add the volume `athrbox_athrBOX-data` to rp-03's backup job (**ASK THE USER FIRST**; the job is theirs). Rollback: redeploy an earlier commit in Coolify. After a `SCHEMA_VERSION` change an older image refuses the newer database: restore the volume from backup in that case.
