<div align="center">

# AthuriumBox

**A self-hosted cockpit for AI-assisted development across several computers.**

Claude Code, Codex, Antigravity and OpenCode usage, quotas, code activity and machine health in one page:
a full private view that is internet-reachable behind Pangolin SSO, and a sanitized public snapshot anyone can see.

![Overview](docs/screenshots/overview.png)

</div>

## What it shows

| | Data | Source |
|---|---|---|
| **AI usage** | Requests, tokens, cache hits and API-equivalent cost per day, hour, model and project | A probe on each computer reads the local Claude Code, Codex, Antigravity and OpenCode logs and session databases |
| **Quotas** | Claude (7 days / 5 hours), Codex and Antigravity windows (one row per account), OpenCode Go's 5-hour / weekly / monthly windows, with the subscription plan: used %, reset time, pace and where that pace lands at reset | Paseo's cached usage reports read by the probe (cache-only: no vendor call, no credentials), Claude and Antigravity statusline samples, Codex log events; OpenCode Go from the hub's own read-only key when set |
| **Agent runtimes** | CLI versions, running processes, active sessions per machine, for Claude Code, Codex, Antigravity and OpenCode | Probe |
| **Code activity** | Contribution heatmap, commit log, weekday and hour-of-day rhythm | GitHub API and local `git log`; Gitea API if you have one |
| **Machines** | CPU, memory, disk, uptime, online state, 24-hour history | [Beszel](https://beszel.dev) agents on every host, read through a read-only account |
| **Services** | Containers and monitors, merged per service, with uptime | Uptimepage, Beszel, a read-only Docker API |

Five pages (Overview, Usage, Code, Machines, Services), each panel expandable, in English.

<table>
<tr>
<td><img src="docs/screenshots/usage.png" alt="Usage"></td>
<td><img src="docs/screenshots/code.png" alt="Code"></td>
</tr>
<tr>
<td><img src="docs/screenshots/machines.png" alt="Machines"></td>
<td><img src="docs/screenshots/services.png" alt="Services"></td>
</tr>
</table>

The screenshots still show upstream glassbox's demo snapshot. Retake them with `scripts/screenshots.sh <base-url>` against a redacted public snapshot, never the private view (1440×900). It loads each page with `?t=8`, the page's still frame, so KPI numbers show their final values and the background art is not mid-animation.

## How it works

```
 each computer                        app host (Coolify, loopback port only)
┌───────────────┐  HTTPS via Pangolin ┌────────────────────────────────────────────┐
│ probe         │ ──────────────────► │ hub: /ingest → SQLite                       │
│ aggregates    │  link + hub token   │      collectors: Beszel · Uptimepage ·      │
│ only, no text │                     │      Docker · OpenCode Go · GitHub/Gitea    │
└───────────────┘                     │      private view ◄── Pangolin SSO          │
                                      │ publisher: export → redact → gate → push    │
                                      │ docker-socket-proxy                         │
                                      └────────────────────────────────────────────┘
                                                          │ Direct Upload
                                         Cloudflare Pages (public snapshot)
```

- **Probe** (`probe/`): Python 3.12 standard library, runs every 15 minutes on each computer (launchd or Task Scheduler; today one Linux machine, `<probe-host>`). It reads the local Claude Code, Codex, Antigravity and OpenCode history and git, and sends aggregate numbers only: no prompts, no command lines, no absolute paths. Its config can name a `pangolin_token_file` for the ingest resource's access-token headers.
- **Hub** (`hub/`): the stack is three containers on a Coolify app host (`<app-host>`) — the hub, the publisher and a read-only Docker socket proxy. The hub is published on the host's loopback only. The private view is internet-reachable only through the SSO-protected `hub.<domain>` resource that Pangolin (with Gerbil, on `<pangolin-host>`) serves through the Pangolin CLI on the app host; `ingest.<domain>` is the separate endpoint for probes.
- **Publisher** (`hub/publish.py`): on a schedule (hourly by default, 10 minutes at the least) it rebuilds the public page from a field allowlist, runs the publish gate (`scripts/verify_public.py`) on exactly the files it is about to push, and uploads it to Cloudflare Pages (Direct Upload), with the custom domain set in the Cloudflare dashboard. It stays off until `CLOUDFLARE_TOKEN` is set. The code also has a GitHub `gh-pages` driver, which the compose file does not wire.
- **Alerts** (optional): the publisher pings [Uptimepage](https://uptimepage.dev) heartbeat monitors when publishing fails or a machine's probe stops reporting. The same service supplies the uptime monitors on the Services page.
- **Page** (`web/`): framework-free static HTML. The private and public views are the same page with different data, inlined into one file.

## Privacy model

The private view is not redacted and has no login of its own: the only way in from the internet is Pangolin's SSO-protected `hub.<domain>` resource, so it is no longer a VPN-only page. `ingest.<domain>` is the machine endpoint: every request needs a Pangolin Shareable Link token plus the hub's Bearer machine token, and the hub refuses the page on that host name. Everything that leaves the private side goes through three independent layers:

1. **Export** (`hub/export.py`): the public page is rebuilt from `schema/public_fields.json`, never trimmed from the private one. Private repositories, projects, services and devices become same-length placeholders before any styling; CSS blur is never treated as a privacy boundary. Commit titles lose secrets, e-mail addresses, IPs, paths and every private name.
2. **Publish gate** (`scripts/verify_public.py`): an independent checker with its own rules compares the output with the real private names, then scans for addresses, keys and outside resources. Any hit rejects the publish; its messages show ordinals, never the values. Red-team samples in `tests/redteam/` must all be blocked.
3. **Repository hygiene**: real data and environment details live only in a git-ignored `.local/`; a pre-commit hook (`scripts/privacy_scan.py`, installed per clone as in [`install-probe.md`](docs/runbooks/install-probe.md), with your own term list) rejects commits that contain private terms; when `web/` is staged it also runs the gate's own word matcher over the shipped page code (`scripts/check_web_terms.py`), so an edit that would stop publishing is caught at commit time.

## Deploy your own

| Step | Guide |
|---|---|
| Hub on a Coolify host, behind Pangolin | [`deploy/README.md`](deploy/README.md), [`docs/runbooks/deploy-hub.md`](docs/runbooks/deploy-hub.md) |
| Pangolin CLI site and the two public resources | [`docs/runbooks/install-pangolin.md`](docs/runbooks/install-pangolin.md) |
| Probe and its schedule (today: `<probe-host>`) | [`docs/runbooks/install-probe.md`](docs/runbooks/install-probe.md) |
| Beszel agent for machine stats | [`docs/runbooks/install-beszel-agent.md`](docs/runbooks/install-beszel-agent.md) |
| Public snapshot settings | [`docs/public.example.toml`](docs/public.example.toml) |
| Cloudflare Pages Direct Upload | [`docs/runbooks/publish-cloudflare.md`](docs/runbooks/publish-cloudflare.md) |
| Publisher (driver, token, repo, domain, schedule) | [`hub/publish.py`](hub/publish.py) (module docstring), [`docker-compose.yaml`](docker-compose.yaml) |

Requirements: Python 3.12 (standard library only), Docker Compose on the deploy host (Coolify), and a Pangolin instance with a public domain. GitHub, Beszel, Uptimepage and Gitea are optional data sources; Cloudflare Pages is an optional publisher target.

```sh
python3 -m probe --config ~/.athrBOX/probe.toml push       # on each computer, after install-probe.md
docker exec athrBOX athrBOX-entrypoint collect all          # on the hub
python3 -m unittest discover -s tests                       # tests, no dependencies
```

## Development

`main` is production: Coolify builds it and the probe runs it. Work goes on a feature branch and into `dev` through a pull request; `dev` reaches `main` through a release pull request.

## Project layout

```
probe/     per-machine collector (logs, quotas, git, runtimes)
hub/       ingest, collectors, page builder, exporter, publisher
web/       the page (HTML, CSS, JS; English)
schema/    data contract and the public field allowlist
scripts/   publish gate, privacy scan, screenshots
deploy/    Dockerfile, compose, deploy guide
docs/      runbooks, screenshots, project plan and design notes
tests/     unit tests and red-team samples
```

## Credits

AthuriumBox is built on [glassbox](https://github.com/hakupao/glassbox) by hakupao (MIT). It has since been reworked for its own deployment: Coolify and Pangolin instead of a tailnet, Beszel and Uptimepage monitoring, Paseo and OpenCode Go quota sources, multi-account quota, its own pricing tables and a new quota UI. A large share of the code is still glassbox's, and its copyright notice stays in [LICENSE](LICENSE).

glassbox took the idea of one private dashboard plus a sanitized public snapshot on GitHub Pages from [iamcheyan/svc-dashboard](https://github.com/iamcheyan/svc-dashboard).

## License

[MIT](LICENSE), © 2026 Athurium and © 2026 hakupao (glassbox). Background templates 10-20 are adapted from [ascii.rest](https://github.com/bas3line/ascii) (MIT, © 2026 bas3line); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
