# Deploy the hub and verify it

Order of work and checks. Settings and variables are in [`deploy/README.md`](../../deploy/README.md).

**ASK THE USER FIRST** before touching a host, Coolify or Pangolin. The only published port is `127.0.0.1:8787`; if a step seems to need another one, stop and ask.

**Secrets rule:** the user types every token and key themselves, and runs `machine add` with the output redirected to a private file. An agent does not read, receive or echo a secret value. Agents check names, container state and `set` / `not set`.

## 1. Set up and deploy

1. Clone the repository where you edit it and install the privacy hook ([install-probe.md](install-probe.md) step 1).
2. Create the Coolify application (`deploy/README.md` sections 1 and 2). Raw compose mode must be on.
3. Deploy and watch the build and the start.

## 2. Checklist

Do not call the deploy done until all hold. Run on the app host.

1. **Three containers, one loopback port.**
   ```sh
   docker ps --filter name=athrBOX --format '{{.Names}} {{.Status}} {{.Ports}}'
   # expect: athrBOX healthy with 127.0.0.1:8787->8787/tcp; publisher up with no port; docker-proxy up, 2375/tcp only
   ```
2. **The hub answers, and only to its own names.**
   ```sh
   curl -s http://127.0.0.1:8787/healthz                                                        # {"ok": true}
   curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: evil.example' http://127.0.0.1:8787/page.json   # 421
   ```
3. **Each container has only its own secrets.** This prints variable names, never values (do not use `docker inspect` here: multiline values spill their contents).
   ```sh
   for c in athrBOX athrBOX-publisher; do echo "== $c"; docker exec $c python -c 'import os; print(*sorted(os.environ), sep="\n")'; done
   # expect: no CLOUDFLARE_* or ATHRBOX_PING_* under athrBOX; under the publisher no *_PASSWORD and no *_TOKEN other than CLOUDFLARE_TOKEN
   ```
   If both lists show everything, Raw mode is off.
4. **Multiline values arrived intact.**
   ```sh
   docker exec athrBOX python -c 'import tomllib; tomllib.load(open("/tmp/hub.toml","rb")); print("ok")'
   # with the publisher configured, for public.toml and terms.json:
   docker exec athrBOX-publisher sh -c 'printf %s "$ATHRBOX_PUBLIC_TOML" | python -m hub.publish --check-config public.toml'
   docker exec athrBOX-publisher sh -c 'printf %s "$ATHRBOX_TERMS_JSON" | python -m hub.publish --check-config terms.json'
   # expect: ok
   ```
5. **A collector run works.**
   ```sh
   docker exec athrBOX athrBOX-entrypoint collect all
   # expect: no "error" in the output; an unconfigured source reads "skipped" or {}
   ```
6. **Docker proxy lists only.**
   ```sh
   docker exec athrBOX python -c "import urllib.request as u,urllib.error as e
   for p in ('/containers/json?all=1','/containers/x/json','/containers/x/logs','/info'):
       try: print(p, u.urlopen('http://docker-proxy:2375'+p, timeout=5).status)
       except e.HTTPError as x: print(p, x.code)"
   # expect: 200, then 403, 403, 403
   ```
   If the loop fails with an indentation error, the leading spaces from this page were copied: remove them.

With Gitea only: also check that `GET /api/v1/user/repos?limit=50` lists an organisation repository you contribute to. The user runs it (it needs the token).

## 3. After Pangolin is set up

Run the checks in [install-pangolin.md](install-pangolin.md), then register the probe machines (`deploy/README.md` section 3).
