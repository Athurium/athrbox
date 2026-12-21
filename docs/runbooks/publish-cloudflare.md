# Publish to Cloudflare Pages (Direct Upload)

Configures the `athrBOX-publisher` container to upload the public snapshot to a **Cloudflare Pages** project using **Direct Upload**. This is the driver wired in [`docker-compose.yaml`](../../docker-compose.yaml). (The code also supports a GitHub `gh-pages` driver, which Compose does not wire.)

The publisher is stdlib-only and calls the Cloudflare API directly — no Wrangler or Node. Every publish creates one production deployment.

Everything here is an external change: **ASK THE USER FIRST**, and the user enters `CLOUDFLARE_TOKEN`.

## 1. Create the Pages project

In the Cloudflare dashboard:

1. **Workers & Pages → Create → Pages → Upload assets** (Direct Upload, not Git integration).
2. Choose a lowercase name (letters, digits, hyphens), e.g. `athrbox-status`.
3. Note the **account ID** and **project name**.

## 2. Custom domain (optional)

Pages serves `https://<project>.pages.dev`. To attach a custom domain:

1. Pages project → **Custom domains → Set up a custom domain**, enter e.g. `status.example.org`.
2. Add the DNS record shown in the dashboard (usually a **CNAME** to `<project>.pages.dev`).
3. Wait until the domain shows active.

Do not set `cname` in publisher settings; that field is only for the GitHub driver.

## 3. API token

Create a scoped token in Cloudflare (**My Profile → API Tokens → Create Token → Custom token**):

- Permissions: **Account → Cloudflare Pages → Edit**
- Account resources: the account owning the Pages project

Enter it as `CLOUDFLARE_TOKEN` in Coolify (runtime-only, **Build time** unticked). Never commit it or pass it on a command line. While empty, the publisher logs `publish: disabled`.

## 4. Environment variables

Set these on the Coolify application (runtime-only; see [`deploy/README.md`](../../deploy/README.md) section 2):

| Variable | Value |
|---|---|
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare account ID |
| `CLOUDFLARE_PAGES_PROJECT` | Direct Upload project name |
| `ATHRBOX_PUBLIC_TOML` | multiline allowlist config (see [`docs/public.example.toml`](../public.example.toml)) |
| `ATHRBOX_TERMS_JSON` | multiline redaction terms: `{"terms": ["..."]}` (at least one term) |
| `ATHRBOX_PUBLISH_INTERVAL` | seconds between runs, `600`–`86400`, default `3600` |
| `CLOUDFLARE_TOKEN` | API token (set last to turn publishing on) |

In `ATHRBOX_PUBLIC_TOML`, list every machine code in `codes`, e.g. `codes = ["pc-01", "rp-01", "rp-03", "rp-05"]` (single capital letters need no entry). Machine labels are masked unless allowlisted under `[allow] "machines[].label"`, and `location` is always dropped.

Check both multiline values before enabling `CLOUDFLARE_TOKEN` ([deploy-hub.md](deploy-hub.md) item 4).

## 5. First publish and verification

Run a one-shot publish on `<app-host>`:

```sh
docker exec athrBOX-publisher python -m hub.publish
```

Expect `publish: published`. The publish gate (`scripts/verify_public.py`) runs on the exact output files before any Cloudflare API call; a gate rejection uploads nothing.

**Verify**

1. Cloudflare dashboard shows a new production deployment with the snapshot timestamp in its message.
2. `curl -fsS https://status.example.org/` (or `https://<project>.pages.dev`) serves the page.
3. Logs contain neither `CLOUDFLARE_TOKEN` nor the short-lived upload JWT.

Note: `generatedAt` changes on every hub snapshot, so live runs create one deployment per `ATHRBOX_PUBLISH_INTERVAL` (~720/month at `3600` s). `publish: unchanged` only appears when the exported manifest matches `cloudflare_manifest.json`.

## Troubleshooting

- `publish: disabled` — `CLOUDFLARE_TOKEN` is empty: `docker exec athrBOX-publisher sh -c 'test -n "$CLOUDFLARE_TOKEN" && echo set'`.
- `export failed: ... not code` — a machine code is missing from `codes` in `ATHRBOX_PUBLIC_TOML`.
- HTTP `401` / `403` — token lacks **Account → Cloudflare Pages → Edit** or belongs to another account.
- HTTP `404` — wrong account ID / project name, or project created with Git integration instead of Direct Upload.
- Custom domain not serving — DNS CNAME or Pages domain binding is not active yet.
