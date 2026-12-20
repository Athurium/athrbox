# Publish to Cloudflare Pages (Direct Upload)

This runbook configures the publisher driver that writes the public snapshot to a **Cloudflare
Pages** project with **Direct Upload**. It is the alternative to the default GitHub `gh-pages`
driver; the publisher loop, export, publish gate, `interval`, `probeStale` and Uptimepage alert
behaviour are shared and unchanged.

**Scope:** production deployments only. Branch previews and pull-request deployments are out of
scope: every publish creates one production deployment, and custom domains are configured in the
Cloudflare dashboard (there is no `CNAME` file).

The publisher is stdlib-only and calls the Cloudflare API directly with `urllib`; it does not use
Wrangler or Node.

## 1. Create the Pages project (Direct Upload)

In the Cloudflare dashboard:

1. **Workers & Pages → Create → Pages → Upload assets** (Direct Upload), not the Git integration.
2. Choose a project name such as `athrbox-status`. The name must start with a lowercase letter or
   digit and contain only lowercase letters, digits and hyphens.
3. Create the project. The first real deployment comes from the publisher in step 5.

Note the **account ID** (dashboard → the account home, or the API). The publisher needs both the
account ID and the project name.

## 2. Custom domain

Pages gives the project a `https://<project>.pages.dev` hostname. To serve your own domain:

1. In the Pages project → **Custom domains → Set up a custom domain**, enter `status.example.org`
   and follow the dashboard prompt. This creates the Pages-side domain binding.
2. At your DNS provider, create the record the dashboard shows. In the usual case it is a
   **CNAME** from `status.example.org` to `<project>.pages.dev`. For an apex domain, use the
   provider's CNAME flattening / ALIAS support; Cloudflare DNS does this automatically for a
   proxied apex record.
3. Wait until the dashboard shows the custom domain as active. TLS is issued automatically.

Do **not** put the domain in the publisher settings: for this driver `cname` is ignored (it exists
only for the GitHub driver's `CNAME` file).

## 3. API token and secret file

Create a **scoped API token** in the Cloudflare dashboard:

- **My Profile → API Tokens → Create Token → Custom token**
- Permissions: **Account → Cloudflare Pages → Edit**
- Account resources: the account that owns the Pages project
- No other permissions are needed.

Store the token as a secret file named `secrets/cloudflare_token`; never put it in git, a shell
argument, or a log. The deployment's secret directory is the directory its entrypoint scans (on the
VM the convention is `/opt/athrBOX/secrets`, and a bare `secrets/` in the repository's deployment
layout means the same thing). The entrypoint's secrets-file convention turns the file name into an
environment variable: `cloudflare_token` → `CLOUDFLARE_TOKEN` (upper-case, `-` becomes `_`). That
is the default the driver reads.

Create the file with the owner and mode that let the **publisher** runtime user read it (the
publisher and the hub may run as different uids; make sure the publisher's uid, not only the hub's,
can read the file). For example, if the publisher runs as uid 10002 and the secret directory is
group-owned by gid 10002:

```sh
sudo install -o root -g 10002 -m 0640 /dev/null /opt/athrBOX/secrets/cloudflare_token
read -rs -p 'value: ' V; echo
printf '%s' "$V" | sudo tee /opt/athrBOX/secrets/cloudflare_token >/dev/null
unset V
```

The publisher container must receive the resulting environment variable. If it starts through the
entrypoint, this is automatic. If it runs `python -m hub.publish` directly, pass
`CLOUDFLARE_TOKEN` from the same secret file (or another secret store) in its environment; do not
copy the value into `settings.toml`. If your deployment names the variable differently, set
`api_token_env` in `settings.toml` to that name. The token is never printed by the publisher; a
missing token means `publish: disabled`.

Do not make the file world-readable.

## 4. Settings

`settings.toml` lives in the publisher directory (`/run/athrBOX-publish` inside the container,
backed by `/opt/athrBOX/publish` on the VM). The GitHub and Cloudflare examples are:

```toml
# Cloudflare Pages Direct Upload
driver = "cloudflare"
account_id = "023e105f4ecef8ad9ca31a8372d0c353"
project = "athrbox-status"
api_token_env = "CLOUDFLARE_TOKEN"   # optional; this is the default
source = "http://127.0.0.1:8787/page.json"
interval = 3600
probeStale = 1800
```

```toml
# GitHub gh-pages (default, unchanged)
driver = "github"
repo = "example-owner/status-page"
cname = "status.example.org"
branch = "gh-pages"
source = "http://127.0.0.1:8787/page.json"
interval = 3600
probeStale = 1800
```

Only one driver is active at a time. Omitting `driver` means `github`, so existing deployments are
unaffected. `ATHRBOX_PUBLISH_<KEY>` environment variables override the file, including
`ATHRBOX_PUBLISH_DRIVER`, `ATHRBOX_PUBLISH_ACCOUNT_ID`, `ATHRBOX_PUBLISH_PROJECT` and
`ATHRBOX_PUBLISH_API_TOKEN_ENV`.

Check the settings before relying on them:

```sh
printf '%s\n' 'driver = "cloudflare"' 'account_id = "…"' 'project = "athrbox-status"' \
  | docker exec -i athrBOX-publisher python -m hub.publish --check-config settings.toml
# expect: ok
```

`--check-config settings.toml` validates the selected driver's required fields (GitHub:
`repo` + `cname` + `gh-pages`; Cloudflare: `account_id` + `project` + a valid `api_token_env`).

## 5. First publish and verification

Run one publish (the loop runs it automatically; a one-shot is easier to watch):

```sh
docker exec athrBOX-publisher python -m hub.publish
# expect: publish: published
```

What the driver does, in order: export and gate the bundle, read the last manifest from
`cloudflare_manifest.json` in the publish directory, obtain a short-lived upload JWT, ask which
asset hashes are missing, upload the missing assets, register their hashes, then create a
production deployment with a multipart manifest. The publish gate runs on the exact file set
before any Cloudflare call; a gate rejection publishes nothing.

Verify:

1. **Cloudflare dashboard:** the Pages project shows a new **production** deployment with the
   publisher's snapshot time in the commit message. No branch name is attached (production only).
2. **The site:** `curl -fsS https://status.example.org/` returns the page; the custom domain is
   active and serves the new deployment (`https://<project>.pages.dev` is the fallback check).
3. **No-op run:** run the publisher again without changing the page; it prints `publish: unchanged`
   and makes no upload or deployment request. The state file
   `cloudflare_manifest.json` in the publish directory holds the last deployed
   `{"/index.html": "<hash>"}` manifest.
4. **Logs:** neither the account token nor the short-lived JWT appears in the publisher logs.

## Troubleshooting

- `publish: disabled` — the environment variable named by `api_token_env` is empty. Check that
  `secrets/cloudflare_token` exists, is readable by the publisher's uid, and is exported under the
  name the driver expects (`docker exec athrBOX-publisher sh -c 'test -n "$CLOUDFLARE_TOKEN"'`).
- HTTP 401/403 — the token lacks **Account → Cloudflare Pages → Edit**, or it belongs to a
  different account than `account_id`.
- HTTP 404 on the upload-token or deployment call — `account_id` or `project` is wrong, or the
  project was created with the Git integration instead of Direct Upload.
- Custom domain not serving — the CNAME is not active yet, or the Pages custom-domain binding was
  not created. The publisher has no `CNAME` file to manage; fix this in the dashboard and DNS.
- Deployment succeeded but the site was unchanged — this is expected when the manifest is
  identical; the driver skips the deployment by design.
