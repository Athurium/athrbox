<div align="center">

# AthuriumBox

**A self-hosted dashboard for your AI coding agents' usage, quotas and machines.**

See what Claude Code, Codex, Antigravity, OpenCode, Qoder and Mistral Vibe are doing across all your computers, in one page.
You get a full private view behind SSO, and a cleaned-up public snapshot you can share.

**Live public snapshot: [status.warisul.com](https://status.warisul.com)**

![Overview](docs/screenshots/overview.png)

</div>

## What you see

| | What | Where it comes from |
|---|---|---|
| **AI usage** | Requests, tokens, cache hits and what it would cost at API prices, by day, hour, model and project | A small probe on each computer reads the agents' local logs and session files |
| **Quotas** | How much of each plan's 5-hour, weekly or monthly limit is used, when it resets, and whether you'll run out first (one row per account) | Paseo's cached usage reports, the agents' own status lines and logs, and the OpenCode Go and Mistral APIs when you give the hub a key |
| **Agents** | Installed versions, running processes and active sessions on each machine | The probe |
| **Code** | Contribution heatmap, recent commits, which days and hours you work | Local `git log`, plus GitHub or Gitea if you connect them |
| **Machines** | CPU, memory, disk, uptime and online state, with 24 hours of history | [Beszel](https://beszel.dev), through a read-only account |
| **Services** | Your containers and uptime monitors, grouped by service | Uptimepage, Beszel and a read-only Docker API |

### Supported agents

| Agent | Usage and cost | Quota | Quota source |
|---|---|---|---|
| Claude Code | yes | 5-hour, weekly | Paseo or its status line |
| Codex | yes | 5-hour, weekly | Paseo or its logs |
| Antigravity | yes | 5-hour, weekly | Paseo or its status line |
| OpenCode | yes | 5-hour, weekly, monthly | OpenCode Go API (`OPENCODE_GO_KEY`), or Paseo |
| Qoder | estimated | none | – |
| Mistral Vibe | yes, request counts approximate | weekly, monthly, and the plan's monthly API allowance | Mistral API (`MISTRAL_API_KEY`), or Paseo (Vibe monthly only for now) |

- **Qoder:** its logs contain no token counts, so AthuriumBox works out the input tokens from how full the context window was. Output tokens aren't recorded, so Qoder's real cost is higher than shown.
- **Mistral Vibe:** it keeps only a running token total per session, so the probe records how much each total grew since its last scan. Tokens are complete, but the request count is the number of scans that found new usage. If you switch models between two scans, those tokens are priced as the newer model. A Mistral API key can also make paid requests, so keep it only on the hub.

There are five pages: Overview, Usage, Code, Machines and Services. Every panel can be expanded.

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

Overview, Usage and Machines are from AthuriumBox's own public snapshot; Code and Services are still glassbox's demo. To retake them, run `scripts/screenshots.sh <base-url>` against a public snapshot, never the private view.

## How it works

```
 each computer                        app host (Docker Compose, loopback port only)
┌───────────────┐  HTTPS via Pangolin ┌────────────────────────────────────────────┐
│ probe         │ ──────────────────► │ hub: /ingest → SQLite                       │
│ numbers only, │  link + hub token   │      collectors: Beszel · Uptimepage ·      │
│ no text       │                     │      Docker · OpenCode Go · Mistral ·       │
│               │                     │      GitHub/Gitea                           │
└───────────────┘                     │      private view ◄── Pangolin SSO          │
                                      │ publisher: export → redact → gate → push    │
                                      │ docker-socket-proxy                         │
                                      └────────────────────────────────────────────┘
                                                          │ Direct Upload
                                         Cloudflare Pages (public snapshot)
```

- **Probe** (`probe/`): runs every 15 minutes on each computer. It reads the agents' local history and your git repos, and sends only counts and totals: never prompts, commands or file paths.
- **Hub** (`hub/`): stores what probes send, pulls in machine, service and quota data, and serves the private view. It listens only on the host's loopback; [Pangolin](https://github.com/fosrl/pangolin) puts the private view behind SSO and gives probes a separate, token-protected address to send to.
- **Publisher** (`hub/publish.py`): every hour (by default) it builds the public page, checks it, and uploads it to Cloudflare Pages. It stays off until `CLOUDFLARE_TOKEN` is set. It can also push to a GitHub `gh-pages` branch instead.
- **Alerts** (optional): the publisher pings [Uptimepage](https://uptimepage.dev) heartbeats, so you hear about it when publishing fails or a machine stops reporting.
- **Page** (`web/`): plain HTML, CSS and JavaScript, no build step. The private and public views are the same page with different data.

## Privacy

The private view shows everything and has no login of its own, so it must only be reachable through Pangolin's SSO. Probes send to a separate address that needs both a Pangolin token and the hub's own token.

Nothing reaches the public snapshot without passing three separate checks:

1. **Build from an allowlist** (`hub/export.py`): the public page is built from scratch using only the fields listed in `schema/public_fields.json`. Private repo, project, service and device names are replaced with placeholders, and commit messages are stripped of secrets, e-mail addresses, IPs, paths and private names.
2. **Publish gate** (`scripts/verify_public.py`): a separate checker compares the exact files about to be uploaded against your real private names and scans them for addresses and keys. One hit and nothing is published. The bad samples in `tests/redteam/` must all be caught.
3. **Commit check**: real data stays in a git-ignored `.local/` folder, and a pre-commit hook (`scripts/privacy_scan.py`) blocks commits containing your private terms.

## Run your own

| You need | Start from |
|---|---|
| Hub, publisher and Docker proxy | [`docker-compose.yaml`](docker-compose.yaml) and [`.env.example`](.env.example) (on Coolify, use Raw compose mode) |
| Data sources, machines and accounts | [`deploy/hub.example.toml`](deploy/hub.example.toml), passed in as `ATHRBOX_HUB_TOML` |
| The probe on each computer | `python3 -m probe --help`; settings are described in [`probe/__main__.py`](probe/__main__.py) |
| Public snapshot settings | [`docs/public.example.toml`](docs/public.example.toml) |
| Publisher settings | the docstring at the top of [`hub/publish.py`](hub/publish.py) |
| The data format | [`schema/CONTRACT.md`](schema/CONTRACT.md) |

You need Python 3.12 (standard library only, nothing to install), Docker Compose on the host and a Pangolin instance with a domain. GitHub, Gitea, Beszel, Uptimepage and Cloudflare Pages are all optional.

```sh
python3 -m probe --config ~/.athrBOX/probe.toml push       # on each computer
docker exec athrBOX athrBOX-entrypoint collect all          # on the hub
python3 -m unittest discover -s tests                       # run the tests
```

## Development

`main` is what runs in production. Work happens on a feature branch, goes into `dev` through a pull request, and reaches `main` through a release pull request.

```
probe/     per-computer collector (logs, quotas, git, agents)
hub/       ingest, collectors, page builder, exporter, publisher
web/       the page
schema/    data format and the public field allowlist
scripts/   publish gate, privacy scan, screenshots
deploy/    Dockerfile, entrypoint and example config
docs/      screenshots and example config
tests/     unit tests and red-team samples
```

## Credits

AthuriumBox started as a fork of [glassbox](https://github.com/hakupao/glassbox) by hakupao (MIT). It has since been reworked for its own setup: Pangolin and Coolify instead of a VPN, Beszel and Uptimepage monitoring, Paseo, OpenCode Go and Mistral Vibe quotas, multiple accounts per agent, its own pricing tables and a new quota view. Much of the code is still glassbox's, and its copyright notice stays in [LICENSE](LICENSE).

glassbox got the idea of a private dashboard plus a cleaned-up public snapshot from [iamcheyan/svc-dashboard](https://github.com/iamcheyan/svc-dashboard).

## License

[MIT](LICENSE), © 2026 Athurium and © 2026 hakupao (glassbox). Background templates 10-20 are adapted from [ascii.rest](https://github.com/bas3line/ascii) (MIT, © 2026 bas3line); see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
