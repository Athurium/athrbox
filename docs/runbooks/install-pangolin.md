# Pangolin access to the hub

Goal: reach the hub from the internet without opening a port, through **Pangolin on athr-rp-01**:

- `hub.<domain>` — people, Protected by Platform SSO.
- `ingest.<domain>` — probes, not Protected, but every request must carry a Pangolin Shareable Link token **and** the hub's per-machine Bearer token.

The connector is the **Pangolin CLI running on the app host** (a system service, not part of the Compose file). The hub is published on that host's loopback only, so both resources use the site of that host, method `http`, hostname `localhost`, port `8787`. Keep Pangolin's default of forwarding the public Host header.

Everything here is an external change. **ASK THE USER FIRST**, and let the user handle the site credentials and the access token.

## 1. Site on the app host

In the Pangolin dashboard create a site for the app host and follow its install instructions for the Pangolin CLI; run it as a service so it survives a reboot.

**Verify**: the site shows online in the dashboard.

Set `ATHRBOX_DOMAIN=hub.<domain>` on the deployment and redeploy.

## 2. Resource `hub.<domain>` — SSO for people (ASK THE USER FIRST)

Public Resources → **Create Public Resource**:

| Field | Value |
|---|---|
| Site | the app host's site from step 1 |
| Name | `hub` (anything readable) |
| Protocol | HTTP |
| Full domain | `hub.<domain>` |
| Target method | `http` |
| Target hostname | `localhost` |
| Target port | `8787` |

Authentication: **Protected** — Platform SSO (Pangolin users/roles, or the platform OIDC provider). Grant only the users/roles that may see the private page. Do not add a password or pincode as a substitute for SSO; the point is that only the user's identity provider can open it.

`ATHRBOX_DOMAIN` is `hub.<domain>`. Never set it to `ingest.<domain>`.

**Verify** (from a machine outside the app host's network):

```sh
curl -s -o /dev/null -w '%{http_code}\n' https://hub.<domain>/healthz     # expect: 200 through the Pangolin session/auth layer
```

In a browser, `https://hub.<domain>/` asks for the platform login and then shows the page. `https://hub.<domain>/page.json` without a session must not return the JSON.

## 3. Resource `ingest.<domain>` — probes (ASK THE USER FIRST)

Same site, second public HTTP resource:

**WARN — no custom Host header on this resource.** The hub always answers `localhost` and `127.0.0.1`, so a rewritten Host would serve the private view on the unprotected name.

| Field | Value |
|---|---|
| Protocol | HTTP |
| Full domain | `ingest.<domain>` |
| Target method | `http` |
| Target hostname | `localhost` |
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

A 200 on `/` or `/page.json` means `ATHRBOX_DOMAIN` is the ingest name or the resource rewrites the Host header: fix it before going on. A probe POST to `/ingest` with a real token and body `{}` answers 400; without the `Authorization` header, 401.

## 4. Where the tokens live

- The share token (`P-Access-Token-Id` + `P-Access-Token`) is created in the Pangolin dashboard and copied by the user into the probe's configuration. Pangolin shows it once; the user stores it where the probe reads it (see [`install-probe.md`](install-probe.md)). It is never committed.
- The machine Bearer token is printed by `docker exec athrBOX athrBOX-entrypoint machine add <code> ...` on the app host and handed to the probe machine by the user (`deploy/README.md` section 3).

A probe needs **both**. Rotating the share token does not invalidate machine tokens, and removing a machine does not touch the Pangolin resource.
