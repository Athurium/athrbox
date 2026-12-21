# Deploy the hub and verify it

Order of work and checks. Variables and Coolify settings are in [`deploy/README.md`](../../deploy/README.md).

**ASK THE USER FIRST** before touching a host, Coolify or Pangolin. The only published port is `127.0.0.1:8787`; if anything seems to need another port, stop and ask.

**Secrets rule:** the user enters every token and password themselves, and generates machine tokens themselves (redirecting to a private file outside the repository, or copying from their own screen in Coolify's terminal). An agent never runs `machine add`, never reads a token file, and never prints a secret value — agents check variable names, container status and `set` / `not set` only.

## 1. Deploy

1. In Coolify (on **`<coolify-host>`**, targeting **`<app-host>`**), configure the application from [`deploy/README.md`](../../deploy/README.md) sections 1–2 with **Raw** compose mode **ON** and no Coolify domain.
2. Make sure every variable is **runtime-only** (**Build time** unticked) and delete any auto-created **Preview Deployments** copy.
3. Deploy (changing a runtime variable later needs only a restart, not a rebuild).

## 2. Verification checklist

Run on **`<app-host>`** (or in Coolify's terminal).

1. **Three containers, one loopback port.**
   ```sh
   docker ps --filter name=athrBOX --format '{{.Names}} {{.Status}} {{.Ports}}'
   ```
   Expect: `athrBOX` healthy with `127.0.0.1:8787->8787/tcp`; `athrBOX-publisher` up with no port; `athrBOX-docker-proxy` up with `2375/tcp` only.

2. **Hub answers, and rejects unknown `Host` headers.**
   ```sh
   curl -s http://127.0.0.1:8787/healthz
   curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: evil.example' http://127.0.0.1:8787/page.json
   ```
   Expect: `{"ok": true}`, then `421`.

3. **Each container receives only its own variables.** Prints names only (do not use `docker inspect`: multiline values leak contents).
   ```sh
   for c in athrBOX athrBOX-publisher; do
     echo "== $c"
     docker exec "$c" python -c 'import os; print(*sorted(os.environ), sep="\n")'
   done
   ```
   Expect: no `CLOUDFLARE_*` or `ATHRBOX_PING_*` in `athrBOX`; in `athrBOX-publisher`, no `*_PASSWORD` and no `*_TOKEN` except `CLOUDFLARE_TOKEN`. If both show everything, Raw mode is off.

4. **Generated config and multiline values parse cleanly.**
   ```sh
   docker exec athrBOX python -c 'import tomllib; tomllib.load(open("/tmp/hub.toml","rb")); print("ok")'
   # If the publisher is configured:
   docker exec athrBOX-publisher sh -c 'printf %s "$ATHRBOX_PUBLIC_TOML" | python -m hub.publish --check-config public.toml'
   docker exec athrBOX-publisher sh -c 'printf %s "$ATHRBOX_TERMS_JSON" | python -m hub.publish --check-config terms.json'
   ```
   Expect: `ok` for each. If `athrBOX` crash-loops on `tomllib.TOMLDecodeError` for `beszel`, remove `[beszel]` from `ATHRBOX_HUB_TOML` — the entrypoint writes `[beszel]` when `BESZEL_URL` is set.

5. **Collectors run cleanly.**
   ```sh
   docker exec athrBOX athrBOX-entrypoint collect all
   ```
   Expect: no `"error"` in the output. Unconfigured monitor collectors (`beszel`, `uptimepage`, `docker`) return `skipped`; unconfigured GitHub/Gitea print `{}` plus a `"no token"` warning on stderr. With `OPENCODE_GO_KEY` set, `opencode: {'windows': 3}`; `HTTPError 401` means a wrong key, `HTTPError 403` a key without the Go plan or without read access.

   Coolify's log view shows only the publisher container; to read a hub command's output there, run it as a one-off scheduled task on the `athrBOX` container (`athrBOX-entrypoint collect opencode`).

6. **Docker proxy allows listing only.**
   ```sh
   docker exec athrBOX python -c "import urllib.request as u,urllib.error as e
   for p in ('/containers/json?all=1','/containers/x/json','/containers/x/logs','/info'):
       try: print(p, u.urlopen('http://docker-proxy:2375'+p, timeout=5).status)
       except e.HTTPError as x: print(p, x.code)"
   ```
   Expect: `200`, then `403`, `403`, `403`.

With Gitea only: the user also verifies `GET /api/v1/user/repos?limit=50` lists any organisation repos they contribute to.

## 3. Next

1. Verify Pangolin resources ([install-pangolin.md](install-pangolin.md)).
2. **User only** — register the probe machine (`deploy/README.md` section 4), redirecting straight to a private file outside the repository (or copying from their own screen in Coolify's terminal; an agent never runs this or reads the token):
   ```sh
   (umask 077; docker exec athrBOX athrBOX-entrypoint machine add rp-05 --role dev --os linux > ~/token-rp-05.txt)
   ```
   Hand the token over via the hidden prompt ([install-probe.md](install-probe.md)), then delete `~/token-rp-05.txt`.
3. Configure the probe on `<probe-host>` ([install-probe.md](install-probe.md)).
