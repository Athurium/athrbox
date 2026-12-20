# Pangolin site and newt for athr-rp-03

Goal: the hub stack on **athr-rp-03** is reachable from the internet without a published port or VPN client, through **Pangolin on athr-rp-01**:

- `hub.<domain>` — people, Protected by Platform SSO (Pangolin users/roles or the platform OIDC provider).
- `ingest.<domain>` — probes, not Protected, but every request must carry a Pangolin Shareable Link token **and** the hub's per-machine Bearer token.

Both resources are public HTTP resources on the **rp-03 site**, both target method `http`, hostname `athrBOX`, port `8787` (the compose service name and its network-only port; `deploy/compose.yaml` publishes nothing).

The connector is **newt** (`fosrl/newt`), run as the fourth container of the stack. It is outbound-only userspace WireGuard: it needs no `NET_ADMIN`, no `/dev/net/tun` and no capabilities, and it never opens a port on rp-03. Nothing has to be installed on probe machines; they only need outbound HTTPS to `ingest.<domain>`.

Everything here is an external change on rp-01, rp-03 and the Pangolin dashboard. **ASK THE USER FIRST** before creating the site or the resources, and let the user copy the Newt config and the access token themselves.

## 1. Create the site (ASK THE USER FIRST)

In the Pangolin dashboard (rp-01, `fosrl/pangolin:1.28.3-ee`), **Sites → Create Site**. Name it for the network it connects, for example `rp-03`. Pangolin shows the Newt install command and a config block with:

- `id` (`NEWT_ID`)
- `secret` (`NEWT_SECRET`)
- `endpoint` — the Pangolin dashboard URL, `https://pangolin.<domain>`

Newt is being phased out in favour of the Pangolin CLI. This stack still runs Newt, which takes the same three values; if the dialog shows only the CLI command, copy them from it. The dashboard labels move between Pangolin releases; the check is that you have all three.

**Verify**: the new site appears in the Sites list, offline (it has no connector yet).

## 2. Write the config secret on athr-rp-03 (the user)

The stack reads `CONFIG_FILE=/run/secrets/newt-config`, a compose secret whose source file is `${ATHRBOX_DIR:-/opt/athrBOX}/newt-config.secret`. The file is JSON:

```json
{
  "id": "<NEWT_ID>",
  "secret": "<NEWT_SECRET>",
  "endpoint": "https://pangolin.<domain>"
}
```

On rp-03, create it private from the start (never as a command-line argument, never through an agent):

```sh
sudo install -o root -g root -m 0600 /dev/null /opt/athrBOX/newt-config.secret
sudoedit /opt/athrBOX/newt-config.secret      # paste the JSON above, then save
```

**Verify** (shows no secret values):

```sh
sudo ls -ln /opt/athrBOX/newt-config.secret                 # expect: -rw------- root root
sudo python3 -c 'import json; d=json.load(open("/opt/athrBOX/newt-config.secret")); print(sorted(d))'
# expect: ['endpoint', 'id', 'secret']
```

Then recreate the newt container so it loads the new file: redeploy the stack in Coolify, or on rp-03 `docker compose up -d --force-recreate athrBOX-newt` (a plain `docker restart` also re-reads it, but a recreate is the safe form).

**Verify**: `docker ps --filter name=athrBOX-newt --format '{{.Names}} {{.Status}}'` shows healthy (the container's healthcheck is `[ -f /tmp/healthy ]`), and `docker logs athrBOX-newt | tail` mentions the site connecting. In the Pangolin dashboard the site turns **online**.

## 3. Resource `hub.<domain>` — SSO for people (ASK THE USER FIRST)

Public Resources → **Create Public Resource**:

| Field | Value |
|---|---|
| Site | the rp-03 site from step 1 |
| Name | `hub` (anything readable) |
| Protocol | HTTP |
| Full domain | `hub.<domain>` |
| Target method | `http` |
| Target hostname | `athrBOX` |
| Target port | `8787` |

Authentication: **Protected** — Platform SSO (Pangolin users/roles, or the platform OIDC provider). Grant only the users/roles that may see the private page. Do not add a password or pincode as a substitute for SSO; the point is that only the user's identity provider can open it.

Only `hub.<domain>` belongs in `[serve] hosts` in `/opt/athrBOX/hub.toml` next to the compose names (`athrBOX`, `athrBOX:8787`). Do **not** add `ingest.<domain>` there.

**Verify** (from a machine that is not on any LAN of rp-03):

```sh
curl -s -o /dev/null -w '%{http_code}\n' https://hub.<domain>/healthz     # expect: 200 through the Pangolin session/auth layer
```

In a browser, `https://hub.<domain>/` asks for the platform login and then shows the page. `https://hub.<domain>/page.json` without a session must not return the JSON.

## 4. Resource `ingest.<domain>` — probes (ASK THE USER FIRST)

Same site, second public HTTP resource:

| Field | Value |
|---|---|
| Protocol | HTTP |
| Full domain | `ingest.<domain>` |
| Target method | `http` |
| Target hostname | `athrBOX` |
| Target port | `8787` |

Authentication: **not Protected** (no SSO). Add a **Shareable Link** access token and require it **on every request**; Pangolin then forwards these two headers, which the probe must send:

- `P-Access-Token-Id: <token id>`
- `P-Access-Token: <token>`

This is on top of the hub's own `Authorization: Bearer <machine token>`; both layers are required. A request that passes Pangolin but has no machine token still gets 401 `{"error": "bad token"}` from the hub.

**WARN — do not use Pangolin Basic Header Auth on this resource.** It rewrites the `Authorization` header, which is exactly where the hub's Bearer machine token lives; every probe would then be rejected with 401. Use the Shareable Link token headers instead.

**WARN — do not mix path-rule authentication on one resource.** Authentication rules that apply to some paths and not others on the same resource leaked requests past the intended rule in `fosrl/pangolin#2551` (CVE-2026-136132, fixed in Pangolin 1.21.0). The user runs `1.28.3-ee`, which is patched, but the design here avoids path-rule auth entirely: two separate resources, one auth mode each.

Add **Block Access** rules on this resource for these paths, so the unprotected hostname cannot serve the UI even to someone holding the share token:

- `/`
- `/page.json`
- `/healthz`

**Verify** (with the share token exported as `PAN_ACCESS_TOKEN_ID` / `PAN_ACCESS_TOKEN`):

```sh
for p in / /page.json; do
  curl -s -o /dev/null -w "$p %{http_code}\n" \
    -H "P-Access-Token-Id: $PAN_ACCESS_TOKEN_ID" -H "P-Access-Token: $PAN_ACCESS_TOKEN" \
    "https://ingest.<domain>$p"
done
# expect: 421 for both — the hub refuses the UI paths on this hostname
curl -s -o /dev/null -w '%{http_code}\n' https://ingest.<domain>/healthz
# expect: a Pangolin block (403/404), not 200 {"ok": true}
```

A 200 on `/` or `/page.json` means `ingest.<domain>` was added to `[serve] hosts` in `hub.toml`: remove it and redeploy.

## 5. Where the tokens live

- The share token (`P-Access-Token-Id` + `P-Access-Token`) is created in the Pangolin dashboard and copied by the user into the probe's configuration. Pangolin shows it once; the user stores it where the probe reads it (see [`install-probe.md`](install-probe.md)). It is never committed.
- The machine Bearer token is printed by `docker exec athrBOX athrBOX-entrypoint machine add <code> ...` on rp-03 and handed to the probe machine by the user (`deploy/README.md` section 4, [`deploy-hub.md`](deploy-hub.md) section 8).

A probe needs **both**. Rotating the share token does not invalidate machine tokens, and removing a machine does not touch the Pangolin resource.

## 6. Keep it working

- The site connector is part of the stack: `athrBOX-newt` must stay healthy and the stack must not publish ports. If Coolify shows `athrBOX-newt` restarting, check the JSON in `newt-config.secret` first (a wrong `endpoint`, a copied `secret` with whitespace, or a site deleted in Pangolin).
- `newt` is pinned by tag (`fosrl/newt:1.22.2`) with a TODO in `deploy/compose.yaml` to pin the digest; update the tag deliberately, then recreate the container.
- Pangolin itself is on rp-01 with Gerbil; this repository does not manage it. Upgrading it is the user's step, and 1.28.3-ee is the tested version for this design.
