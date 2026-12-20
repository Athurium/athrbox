# AGENTS.md — working in this repository

AthriumBox is a personal fork of [glassbox](https://github.com/hakupao/glassbox): a
self-hosted cockpit that aggregates AI-CLI usage (Claude Code, Codex, Antigravity,
OpenCode), git activity and machine status into a private dashboard, and publishes a
redacted public snapshot. One operator, one deployment. When in doubt: keep it small,
keep it private by default, and run the tests.

## Layout

| Path | What |
|---|---|
| `hub/` | Server + collectors (GitHub/Gitea/Beszel/Uptimepage/Docker) + exporter/publisher. Runs as uid 10001 (hub) / 10002 (publisher). |
| `probe/` | Stdlib-only scanner that runs on each machine every 15 min and POSTs to the hub. |
| `web/` | Vanilla-JS single-page dashboard (no build step) with a zh/ja/en picker in `web/i18n.js`. |
| `schema/` | `CONTRACT.md` (normative data contract) + `public_fields.json` (public allowlist) + examples. |
| `deploy/` | Coolify compose stack: `athrBOX` + `publisher` + `docker-proxy` + `newt`, built from this repo, **no published host ports**. |
| `docs/runbooks/` | Operator procedures. External changes are **ASK-USER-FIRST** by convention. |
| `docs/project/` | Dated journal (`progress.json`, `BACKLOG.md`) — history, do not rewrite. `PLAN.md` is living. |
| `design/` | Historical mockup/style exploration — leave as artifacts. |
| `tests/` | 389 tests, stdlib `unittest`, includes `tests/redteam/` fixtures that assert the publish gate refuses bad snapshots. |

Branches: `main` is released; changes reach `dev` through a pull request.

## Hard rules

1. **Python 3.12, standard library only** — no third-party deps anywhere, including
   tests. `hub/blake3_py.py` (pure-Python BLAKE3) is the precedent: implement, then
   validate against official vectors rather than adding a dependency.
2. **Zero trust for exported content.** Anything that leaves the hub must pass
   `scripts/verify_public.py` (the gate) on the exact file set being published, with
   the allowlist in `schema/public_fields.json` and redaction terms applied. Never
   weaken the gate to make an export pass — fix the export.
3. **The private view has no authentication of its own.** Exposure is Pangolin SSO
   (`hub.<domain>`) plus token-gated `ingest.<domain>`. Never add a host port, a
   Coolify domain, or an unauthenticated Pangolin resource.
4. **Secrets are files, not env values in git.** `deploy/entrypoint.sh` turns every
   file in `secrets/` into an uppercase env var (`cloudflare_token` →
   `CLOUDFLARE_TOKEN`); compose reads the Newt credential from a `secrets:` file.
   Bind mounts use `create_host_path: false` — a missing file must fail, not
   silently become an empty dir.
5. **Stdout/stderr/logs never contain prompts, code, tokens, emails or session
   text.** Numbers, opaque ids and redacted labels only.

## Brand conventions

- Identifiers/machine tokens: `athrBOX` (env vars `ATHRBOX_*`); prose and display:
  `AthuriumBox`; schema ids `athrBOX.page/1`.
- Lowercase exceptions are deliberate (Docker/DNS rules): compose project `name:
  athrbox`, image repos (`athrbox-hub`), the Linux user `athrbox`, Tailscale-style
  hostnames. `tests/test_deploy.py` pins several of these — don't "fix" them.
- Tailscale was removed on purpose. `tests/test_deploy.py` has negative guards that
  fail if it comes back; the `ts.net|home.arpa` redaction regex in `hub/export.py`
  stays as defense-in-depth.

## Changing the data contract (page schema)

Field additions/removals are lockstep across: `schema/CONTRACT.md` →
`schema/public_fields.json` → `schema/examples/generate.py` (then regenerate
examples) → `hub/page.py` → `hub/ingest.py` (`AGENTS` tuple — the hub **rejects
unknown agents**) → `web/app.js` (normalizer) → `web/pages.js` → `web/i18n.js` →
`tests/test_page.py` + redteam fixtures. Dropping/altering a DB table bumps
`SCHEMA_VERSION` in `hub/db.py` (old DBs refuse to open; fresh deploys only).
`schema/CONTRACT.md` is normative English prose — if a test and the CONTRACT
disagree, resolve the disagreement, never paper over it.

## Validation (run these; exact commands)

```sh
# Full suite (test_sync_publish needs python3.12 on PATH — hence the shim)
mkdir -p /tmp/opencode/pybin && ln -sf $(command -v python3) /tmp/opencode/pybin/python3.12
PATH=/tmp/opencode/pybin:$PATH python3 -m unittest discover -s tests   # 389 tests

python3 scripts/check_web.py                    # web/i18n.js key parity + web sanity
node --check web/app.js && node --check web/pages.js

# Compose changes:
ATHRBOX_DIR=/tmp/opencode/athrBOX-test DOCKER_GID=999 docker compose -f deploy/compose.yaml config
```

Run focused modules while iterating (`python3 -m unittest tests.test_publish` etc.);
run the full suite before declaring done. No lane touches files it doesn't own
without flagging the deviation in its report.

## Facts that are easy to get wrong

- The publisher has two drivers: `github` (gh-pages, default) and `cloudflare`
  (Direct Upload). Both skip unchanged content; both run the gate first.
- OpenCode has **no quota tap of its own**: its windows and plan come only from Paseo's cached
  usage reports (`probe/paseo.py`, cache-only: no `forceRefresh`, no vendor credentials). Without
  Paseo it reports no quota and no plan — a deliberate degradation; never fill it in from another
  agent's numbers.
- CJK strings inside `tests/` and `schema/examples/` are functional fixtures
  (redaction must survive Chinese); the `WIDE` regex in `scripts/check_web.py`
  is a detector, not a stray.
- Beszel is the operator's existing hub (read-only PocketBase account); this repo
  never installs its own agent.
- Machine inventory lives in the runbooks (`athr-rp-01…07D`); the dated journal in
  `docs/project/` may contradict it — the journal wins for history, runbooks win
  for current state.
- `git remote`: `origin` = this fork (Athurium/athrbox), `upstream` = glassbox.
