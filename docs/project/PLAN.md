# AthuriumBox — Plan

> TL;DR: an "AI development cockpit", an idea borrowed from [iamcheyan/svc-dashboard](https://github.com/iamcheyan/svc-dashboard) (inventory in `docs/reference/svc-dashboard-inventory.md`), rewritten for our own environment, not forked.
> Collects Claude Code / Codex usage and quotas, code activity, and machine and service status. One dataset yields two views: a **private online view** that is internet-reachable and protected by Pangolin SSO, and a **public snapshot** that is redacted and published to GitHub Pages or Cloudflare Pages.
> The one essential difference from the reference site: the data comes from **several computers**, and each machine's probe pushes it to the deploy machine for aggregation.
> Main risk: private data leaking into the public artifact or the git history. Countermeasures: separate code and data, redact at export, a pre-publish gate, and a single-commit force push to gh-pages.

Status: the early discussion is closed (2026-11-17), and implementation has begun. Environment details (machine names, network, deployment constraints) are recorded only in `.local/`, never in this repository.

## 1. Scope

| Category | Data | Source |
|---|---|---|
| AI usage | Per-request tokens, model and API-equivalent cost, aggregated to day / hour / project / model | Each machine's probe reads the local Claude Code, Codex, Antigravity and OpenCode logs and session databases |
| AI quotas | Claude (7 days / 5 hours), Codex (5 hours / week), Antigravity (5 hours / week) usage percentage and reset time | Claude: `rate_limits` sampled from statusline stdin (`scripts/statusline-tap.sh`); Codex: `rate_limits` in the logs; Antigravity: `quota` from statusline stdin (`scripts/agy-statusline-tap.sh`). OpenCode offers no quota windows, so by design it has no quota card |
| Agent runtimes | CLI versions, running processes, active session count (Claude Code, Codex, Antigravity, OpenCode) | Each machine's probe |
| Code activity | GitHub contribution heatmap and commits, Gitea commits, local repos with no remote | GitHub API, Gitea API, the probe scanning git log |
| Machines and services | CPU / memory / disk / uptime per machine; container state | Beszel, Uptimepage, a read-only Docker API |
| Ops jobs | Last success time of scheduled jobs such as backups | Logs or state files |

Not doing: time-to-first-token latency (the reference site gets it from its own gateway, and we install no gateway), write-type management features.

## 2. Architecture

```
Each computer                            Coolify app host (hub on 127.0.0.1:8787)
┌────────────────┐  HTTPS via Pangolin   ┌──────────────────────────────────────────┐
│ probe (Python) │  ──────────────────►  │ AthuriumBox: /ingest → sqlite            │
│ only, no text  │  link + hub token     │ collectors: GitHub / Gitea / Beszel /    │
└────────────────┘                       │          Uptimepage / Docker             │
                                         │ private view ◄── Pangolin SSO            │
                                         │ publisher: export → redact → gate → push │
                                         │ docker-proxy (read-only Docker API)      │
                                         └──────────────────────────────────────────┘
                                                           │
                                         Cloudflare Pages (public snapshot, anyone can view);
                                         GitHub Pages driver also exists
```

- **Probe**: Python 3.12 standard library, runs on a schedule on each computer. Reports aggregate numbers only, with no conversation bodies, command lines or absolute paths.
- **Deploy machine**: the Coolify app host runs three containers via docker compose, all images built from this repo: the `athrBOX` app itself, `publisher` (exports and pushes the public snapshot) and `docker-proxy` (a read-only Docker API socket proxy that allows only listing containers). The site connector is the Pangolin CLI on the host, not a container. The hub is published only on `127.0.0.1:8787` for the Pangolin CLI; no other host port is opened. The collectors are GitHub, Gitea (optional, not used in the first release), Beszel, Uptimepage and Docker. The Beszel hub is deployed separately; the hub reads it with a read-only account, and `[beszel.map]` maps Beszel's system names to machines.
- **Private online view**: Pangolin (with Gerbil) serves `hub.<domain>` via the host-side Pangolin CLI, protected by SSO; it is therefore reachable from the internet, but you must log in first. `ingest.<domain>` is the machine endpoint, requiring a Pangolin link token plus a per-machine Bearer token. Anonymous access cannot open any page.
- **Public snapshot**: the reference site's approach — data is inlined into the HTML, and nothing is pushed while the content is unchanged. The snapshot is published to Cloudflare Pages. The two publish drivers share that loop: the Cloudflare Pages Direct Upload driver creates a production deployment, with the custom domain configured in the Cloudflare console; the GitHub Pages `gh-pages` driver also exists and force-pushes a single commit each time (no old data left in history).
- **Front end**: a framework-free static page; the private and public views share the same page and only swap the data. The visual is finalized in `design/mockups/c-v6.html` (slate base color); design constraints are in `design/ASCII_STYLE_NOTES.md`.

## 3. Privacy rules

**Repository**: one public repo; `main` holds only code and privacy-free docs, `gh-pages` holds the redacted snapshot. Real data exists only on the individual computers and the deploy machine and never enters git. Local machine information goes only in `.local/` (gitignored).

**The public snapshot denies by default**:

| | Public repo | Private repo / self-hosted Gitea / no remote / visibility unknown |
|---|---|---|
| Project name | Shown | Blurred block |
| Commit title | Shown (regex redaction + keyword blocking) | Shown (regex redaction + keyword blocking) |
| Hash / branch / author / files / Diff link | Shown | Not shown |
| Usage, session stats | Shown per project | Merged into "Private project" |
| Machine name | Always a code | — |

- Visibility is determined automatically via the GitHub API; a repo is exposed automatically once it is made public.
- **Blurred block**: at export time the real text is already replaced with a same-length placeholder, then a blur style is added. Real text never enters the public artifact (CSS blur can be removed in dev tools and must not be treated as a privacy boundary).
- **Personal preferences** are controlled by `.local/public.local.toml`: withhold a whole block / blur fields / block keywords / a project denylist.
- **Three checks**: per-field redaction at export; the pre-publish gate (compares the real private name list in `.local` character by character, plus path, IP, email and key regexes, and any hit refuses the push); and a CI secret scan on the `main` branch.
- Session content (conversation bodies, command lines, cwd) never leaves the public snapshot. The private online view is not redacted.

## 4. Log-parsing rules (confirmed by measurement)

- **Claude**:
  - The same message.id repeats across many lines in one file and across files (resume and subagent transcripts replay history). Measured on a 3-day sample: 17589 lines correspond to only 5907 requests.
  - **Must dedup globally**, keeping the one with the largest output_tokens, because a snapshot taken mid-stream has not finished writing its output count.
  - In `usage.iterations`, only turns with `type=message` count toward the top-level usage; `advisor_message` turns are counted separately under their own `model`.
  - Fast mode is recorded as `<model>:fast`.
- **Codex**:
  - Take per-response usage from `token_usage_record` and dedup by `response_id`; you may also accumulate `last_token_usage`.
  - **Never** sum `total_token_usage`; it is a running total.
  - `input_tokens` already includes `cached_input_tokens`. The model name is in `turn_context.payload.model`.
- **Time**: log timestamps are UTC; days are cut by the local timezone.
- **Scale**: tens of thousands of files, a dozen-plus GB. Build an incremental cache keyed by (path, mtime, size) from day one.
- **Quota**: different sessions may report different values at the same moment, and an idle session's value lags, so take the latest sample per window. Quota is per-account, so take the newest entry across all machines.
- **Pricing**: see `docs/reference/pricing-2026-11-17.md`. A model with no price found is recorded as unknown, not estimated.

## 5. Implementation plan

**Tier 3**: more than 15 steps, spans days, involves a public repo, and a leak is irreversible. Traces, review records and verification evidence contain real data and all go in `.local/evidence/`.

| Step | Task | Acceptance | Checkpoint |
|---|---|---|---|
| S01 | git init; privacy-scan script (reads the private list from `.local`); whole-tree scan; first commit; set the GitHub repo to **private** first, go public in S15 | Scan shows zero hits; `.local/` untracked | Done |
| S02 | Freeze the data contract `schema/CONTRACT.md`: probe reports + page data + blurred-placeholder conventions | Examples generated and passing the public-invariant self-check; all fields c-v6 needs covered (page adaptation in S10) | soft |
| S03 | Probe · AI usage: parsing (per §4), incremental cache, aggregation | Independently verify against ccusage or jq on N=10 sessions: 0 token error, cost error < 1% | soft |
| S04 | Probe · quota | Matches the statusline's displayed value | none |
| S05 | Probe · local git activity + agent runtimes | Matches a `git log` spot check | none |
| S06 | Ingest endpoint `/ingest` (one token per machine) | This machine can push; a wrong token is rejected | soft |
| S07 | Collectors · GitHub + Gitea | Matches the numbers on the web page | none |
| S08 | Collectors · Beszel + Kuma + Docker (Kuma later replaced by Uptimepage) | Matches each tool's own panel | none |
| S09 | New panel design: c-v7 → c-v8 (semantic colors, badges) → c-v9 (grouping density, one machine per row, motion) | Approved by the user | Done |
| S10a | Hub generates page/1: aggregate from sqlite (cut days, merge services, dedup commits by hash), with the private view served by the hub | Real local data renders the c-v9 overview without errors, numbers match the probe's daily | soft |
| S10b | Formalize the front end in `web/`: 5 pages (Overview / Usage / Code / Machines / Services), hash routing, panel "View all", expandable list rows | Screenshot each page for the user | **hard** (per page) |
| S10c | i18n: English only since 2026-12-21 (owner decision; the zh / ja dictionaries and the language menu were removed). Text stays in `web/i18n.js`; data is not translated | Every key used is defined and every defined key is used | soft |
| S11 | Exporter: redaction + blurred placeholders | The public artifact contains no real private string | soft |
| S12 | Publish gate + red-team samples (incl.: the public artifact must not reference external fonts / CDNs) | 100% of red-team samples blocked | soft |
| S13 | Deploy on the deploy machine (compose on Coolify + Pangolin resources, no host ports opened) | `hub.<domain>` reachable via Pangolin SSO, anonymous access refused, no host ports open | **hard** |
| S14 | Install the probe on other computers (per the runbook) | The collectors receive data | **hard** |
| S15 | Public release: gh-pages + own domain | Gate passes; human block-by-block review | **hard**: ask before the first push and before changing DNS |
| S16 | Retro | All three sections of `RETROSPECTIVE.md` present | none |

Parallelism: S03–S05, S07–S08 and S09 are independent of each other. S10 depends on S02 and S09; S11–S12 depend on S10.

## 6. Decision log

- 2026-11-17: Visual set to c-v6 (information first, with the drawing of the day as a fading background at the bottom), slate base color.
- 2026-11-17: Write a simple usage probe ourselves, borrowing parsing rules from existing multi-machine collectors, not using one directly as the data source.
- 2026-11-17: No v1 / v2 split; build all of §1. The probe is in Python.
- 2026-11-17: Deploy in Docker on the deploy machine, with the private view only inside the tailnet; the outside world sees only the public snapshot.
- 2026-11-17: Environment details split out of this file into `.local/`.
- 2026-11-17: Visual set to c-v9 (grouping density, semantic colors, badges, one machine per row, restrained motion), with a darker base color and translucent panels.
- 2026-11-17: Following the reference site, build 5 pages (Overview / Usage / Code / Machines / Services), with panels that can "View all" and expandable rows; the UI supports Chinese, Japanese and English. The other 4 pages are built directly on real data and confirmed with the user page by page.
- 2026-12-20: Uptime Kuma replaced by Uptimepage.
- 2026-12-20: Compose configured by environment variables in Coolify Raw mode; no Newt container (Pangolin CLI runs on the host); the hub port is loopback-only (`127.0.0.1:8787`).
- 2026-12-20: Tailscale removed.
- 2026-12-20: Beszel URL and user given as their own variables (`BESZEL_URL`, `BESZEL_USER`); `[beszel]` is generated by the entrypoint and only `[beszel.map]` stays in `ATHRBOX_HUB_TOML`.
- 2026-12-20: Per-machine private `location` badge.
- 2026-12-21: Paseo 0.22 dropped `local-credential`; the probe uses the daemon's owner socket. Antigravity's extra accounts come from the owner's `antigravity-accounts` Paseo plugin, refreshed by hand only.
- 2026-12-21: Account display codes live in `[accounts]` of the hub config (`C`, `O`, `G1`–`G3`).
- 2026-12-21: OpenCode Go quota is read by the hub from Go's usage endpoint with a read-only key (`OPENCODE_GO_KEY`), which adds the 5-hour window; Paseo's OpenCode copy is hidden while the key is set.
- 2026-12-21: Quota UI: the overview shows a strip (accounts at risk open up, calm ones fold into chips, faint cells project the pace to reset, old samples show their age); the Usage page shows a window list beside one chart with the same window on sibling accounts.
- 2026-12-21: English only (see S10c).
- 2026-12-21: `main` is production; Coolify builds it and the probe runs it.

## 7. Handoff (end of session 3, 2026-11-17)

> Historical note: this section describes session 3 (2026-11-17). Current state is in the runbooks and this file's §2.

**A new session reads first**: this file → `docs/project/progress.json` (step status and followups) → `schema/CONTRACT.md` → the last few entries of `design/ASCII_STYLE_NOTES.md` → `.local/HANDOFF.local.md` (environment, credential locations, parallel-division details).

**Completed**: S01–S09.
- Probe (`probe/`): usage verified consistent against an independent counter and ccusage; quota, local git and runtimes are done too.
- Hub (`hub/`): ingest endpoint, GitHub/Gitea collection, Beszel/Kuma/Docker collection — independent reviews are all APPROVED.
- Design finalized: `design/mockups/c-v9.html`.
- Tests: `~/.local/bin/python3.12 -m unittest discover -s tests` (34).
- Privacy: the pre-commit hook runs `scripts/privacy_scan.py`.

**Lanes that can run in parallel** (each independent; one subagent per lane, each in its own worktree, merged by the orchestrator at the end):

| Lane | Content | Depends on | Output |
|---|---|---|---|
| A | S10a: `hub/page.py` generates page/1 from sqlite, the hub serves the private view; also extend the data format for the 4 detail pages (marked provisional) | None | The overview renders on real local data, numbers match `probe daily` |
| B | S11 + S12: exporter (allowlist rebuild, blurred placeholders, keyword blocking, merge services then redact) + publish gate + red-team samples; develop first on the fictitious data in `schema/examples/` | Depends only on the frozen contract | `hub/export.py`, `scripts/verify_public.py`, tests |
| C | Prep for S13/S14: docker compose (athrBOX + publisher + docker-socket-proxy + newt site connector), and install manuals for the agent on each computer (Pangolin ingest token, Beszel agent, probe + schedule) | None (write files only; do not touch the deploy machine) | `deploy/`, `docs/runbooks/` |
| D | S10b + S10c: the 5 pages and i18n | A's page/1 output | `web/`, screenshots of each page for user confirmation |

**Hard constraints**: ask the user before any external change (the deploy machine, the company Gitea, etc.); the public repo is still private, so before making it public, pass the gate and review the remaining screenshots; the writer and reviewer must not be the same agent.
