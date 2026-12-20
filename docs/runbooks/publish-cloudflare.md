# Publish to Cloudflare Pages (Direct Upload)

This runbook configures the publisher driver that writes the public snapshot to a **Cloudflare
Pages** project with **Direct Upload**. It is the driver `docker-compose.yaml` is set up for. (The
code also has a GitHub `gh-pages` driver; the compose file does not wire it, because it needs a
token file.)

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
3. Create the project. The first real deployment comes from the publisher in section 5.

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

## 3. API token

Create a **scoped API token** in the Cloudflare dashboard:

- **My Profile → API Tokens → Create Token → Custom token**
- Permissions: **Account → Cloudflare Pages → Edit**
- Account resources: the account that owns the Pages project
- No other permissions are needed.

The user enters it as `CLOUDFLARE_TOKEN` in the deployment's environment variables. Never put it in git, a shell argument or a log. The publisher never prints it; a missing token means `publish: disabled`.

## 4. Settings

Set these on the deployment (`.env.example` lists them):

| Variable | Value |
|---|---|
| `CLOUDFLARE_ACCOUNT_ID` | the account ID |
| `CLOUDFLARE_PAGES_PROJECT` | the project name |
| `ATHRBOX_PUBLIC_TOML` | multiline: what may be published, from [`docs/public.example.toml`](../public.example.toml) |
| `ATHRBOX_TERMS_JSON` | the private words that must never appear: `{"terms": ["..."]}`, at least one |
| `ATHRBOX_PUBLISH_INTERVAL` | seconds between runs, 600 to 86400, default 3600 |
| `CLOUDFLARE_TOKEN` | the API token. Set it last: this turns publishing on |

`public.toml` must list every machine code you use in `codes`, for example `codes = ["rp03", "rp05"]` (single capital letters need no entry). Otherwise every run fails with `export failed: ... not code`.

Before setting the token, check the two files are accepted ([deploy-hub.md](deploy-hub.md) checklist item 4). Each run that changes content creates one Pages deployment; check your plan's limit if you shorten the interval.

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
3. **Repeat runs:** the page carries its generation time, so against a live hub every run creates a
   new deployment, one per `ATHRBOX_PUBLISH_INTERVAL` (about 720 a month at the default hour).
   `publish: unchanged` appears only when the private page is byte-for-byte the same.
4. **Logs:** neither the account token nor the short-lived JWT appears in the publisher logs.

## Troubleshooting

- `publish: disabled` — `CLOUDFLARE_TOKEN` is empty in the publisher. Check it is set on the
  deployment: `docker exec athrBOX-publisher sh -c 'test -n "$CLOUDFLARE_TOKEN" && echo set'`.
- `export failed: ... not code` — a machine code is missing from `codes` in `public.toml`.
- HTTP 401/403 — the token lacks **Account → Cloudflare Pages → Edit**, or it belongs to a
  different account than `CLOUDFLARE_ACCOUNT_ID`.
- HTTP 404 on the upload-token or deployment call — the account ID or project name is wrong, or the
  project was created with the Git integration instead of Direct Upload.
- Custom domain not serving — the CNAME is not active yet, or the Pages custom-domain binding was
  not created. The publisher has no `CNAME` file to manage; fix this in the dashboard and DNS.
