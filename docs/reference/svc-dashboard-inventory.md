# Reference project page inventory: svc-dashboard (Mikata)

> Purpose: a design reference for AthuriumBox. It inventories the elements and features in the public snapshot at https://svc.iamcheyan.com.
> Collection date: 2026-11-17. Method: Playwright screenshots at desktop 1440×900 and mobile 390×844, tab by tab and subpage by subpage, cross-checked against the source `static/index.html` / `static/app.js`.
> Markers: 🌐 visible in the public snapshot · 🔒 only in the private online view (shown in the snapshot as "see the online view" or hidden) · ✏️ write operation (disabled in the snapshot)

## 0. Global frame

| Element | Description |
|---|---|
| Top-bar brand | Logo + name "Mikata" + hostname "debian" + green online dot |
| Read-only badge | "🔒 Read-only snapshot ↗ online view"; clicking jumps to the private live view |
| Main navigation | Desktop: a pill button at the top right; mobile: a frosted-glass tab bar at the bottom (with icons). 5 pages in total: Overview / Activity / Agent / Usage / Services |
| Language switcher | AUTO / Chinese / English / Japanese (automatic via Accept-Language) |
| Deep links | `#cat=xxx&atab=yyy`; every tab and subpage can be bookmarked and shared |
| Mobile gestures | Pull-to-refresh, swipe left/right to change page, haptic feedback, safe-area |
| Global overlays | Generic dialog, toast notifications, bottom drawer (Agent detail / VM detail / Tmux terminal), full-screen trajectory detail page |
| Theme | Mostly light, card-based layout, numbers in a monospace font |

## 1. Overview (home) 🌐

Top to bottom:

1. **Today's usage KPI strip** (5 big numbers): total requests (success rate) · estimated total cost · total tokens consumed (input/output/reasoning split) · cache hit rate · average time to first token. A "More" at the top right jumps to the Usage page
2. **GitHub contribution heatmap**: total contributions over the past year, a week-by-week square matrix with a legend, linked to the GitHub profile at the top right
3. **System status, 5 cards**: load (1/5/15 minutes) · CPU (utilization · core count) · memory · disk (turns yellow past a threshold) · uptime
4. **Load / CPU trend line**: 4 lines for CPU / memory / swap / load, 24 points. The history is stored by the publisher itself, not dependent on the visitor's browser
5. **Virtual machine cards (PVE)**: one card per VM, showing status, node, CPU, memory bar, disk, IP (IP masked), expandable into a detail drawer
6. **Four entry cards** (2×2 grid), each with a title, a count and "View all →":
   - Activity: the last 4 commits (repo label · author · relative time · commit message)
   - Tmux: session list (name · window count · Agent/detached labels)
   - Services: small port tiles (running / total ports)
   - Agent: a quota progress bar per agent (5-hour / weekly quota, reset time, percentage, color changing with remaining headroom)

## 2. Activity 🌐

Page header: "Activity feed: a merged timeline of local commits and GitHub activity". Three sub-tabs:

### 2.1 Activity log
- Filter chips (with counts): All · Git commits · With images · Synced to GitHub · Local unpushed · Goal completed · Watchdog · Expand auto-publish records (auto-published commits are collapsed by default, keeping only the newest one)
- A timeline grouped by day: "2026-11-17 · Today (3 changes)"
- Each event card: colored repo label · branch · short hash · status label (local unpushed / GitHub) · title · author avatar · absolute time + relative time · changed-file list (M/A/D markers, "Load more" available) · a "GitHub Diff ↗" button

### 2.2 My PRs
- Description: PRs submitted to other people's repos, synced every 5 minutes, grouped by review, CI and conflicts
- Search box + repo dropdown
- Status chips: In progress · Needs my action · Awaiting review · Mergeable · Draft · Merged · Closed · All
- PR card: repo#number · date · title ↗ · review status · CI result · conflict or not (in red) · +/− line count · comment count

### 2.3 Tasks (issue list and terminal)
- Second-level toggle: `<repo> Issues` (GitHub Issues as a task queue) / Tmux terminal
- Two columns: a list on the left (open / closed / all; each row has a status light, a title and a two-line summary) and details on the right
- The public version shows only titles and summaries 🔒; the body, comments and terminal all require the online view
- The online view also has ✏️: create a task, dispatch to an Agent, stop, resume, reply; a stage bar; a session terminal; an execution timeline (connected to the TaskHub engine, with the conversation happening in Telegram)

## 3. Agent (agent hub) 🌐

Page header "Runtimes, process activity, live routing and model detection", with a refresh button at the top right. Three sub-tabs:

### 3.1 Live routing (Magpie gateway)
- Routing topology diagram: client → gateway (127.0.0.1:3425) → several upstream candidates (account · model · headroom bar · reset time), with the currently hit upstream outlined in bold
- A textual description of the routing policy (rules sorting by headroom and reset time)
- Stats: request count · reroute count · error count received by the Agent
- "How the last request was routed": the full candidate chain + why each candidate was skipped
- Account-masking toggle

### 3.2 Providers and models
- Provider list: icon · name · login state (account masked) · model count · capability icons · plan (ChatGPT Plus / Free / SuperGrok, etc.); logged-out ones are greyed

### 3.3 Runtimes and environment
- 5 KPI cards: installed (12/13) · active processes · active sessions · model gateway count · quota warning count
- Low-quota warning banner (red)
- Filter chips: All · Running · Has sessions · Has quota · Not installed
- One block per agent: name · running(N) · version · process table (PID · CPU · memory) · session list (masked) · a "Details" button that opens a drawer
- At the bottom there are also a model / API section and an environment section
- Agents involved: Oh My Pi, Hermes, Codex CLI, Antigravity (Gemini), Claude Code, Grok, Cursor Agent, OpenCode, Copilot CLI, Kiro, Pi, MiMo, etc.
- ✏️ online view: one-click install/uninstall agent, refresh quota, test a model with 1 token

## 4. Usage 🌐

Page header "Spend trend, request stats and Magpie usage detail". Two sub-tabs:

### 4.1 Spend
- Time range: Today · Last 7 days · Last 30 days · All, with the update time shown on the right
- 5 KPI cards (the same group as the home page)
- Spend trend line ($ by hour)
- Agent consumption distribution: per agent, request count · cost · tokens (input/output) · time to first token · share bar
- Model calls and rate: per model, request count · cost · provider · tokens · speed (t/s)
- Upstream accounts and quota pool (accounts hidden)

### 4.2 Usage (quota board)
- View: Overview · Requests · Sessions · Context; time range: Today / 24 hours / 7 days / 30 days / All / Custom; auto-refresh interval; total spend
- One quota card per provider (masonry layout): remaining percentage for several windows (5 hours / 7 days / month / credits / balance $) · reset time · **pace** (how much faster or slower actual consumption is than an even burn) · a **burn-down chart of remaining quota** (solid line actual, dashed line even burn) · projected time to run out at the current rate · multiple accounts expandable
- Toolbar: trend period, account masking, used/remaining toggle

## 5. Services 🌐 (partly 🔒)

Page header "Find services, view resource usage; management, network and logs are each separate". Five sub-tabs:

| Sub-page | Content |
|---|---|
| Services 🌐 | Search box + refresh; category chips: user services / web services / Docker / system services / paused / all; sorted by port or memory; table columns: service (status light · name · type label · listen scope) · port · resource · detail. In the public version service names are replaced with "?" |
| Management 🔒✏️ | Start/stop managed systemd units, pause/resume any port's process, restart user services, garbage cleanup. In the snapshot it only shows "Return to the online view" |
| Network 🔒 | Tailscale: this machine's node card, Serve proxy list, connected devices + ping, network check (netcheck). In the snapshot it shows "View in the online view" |
| Scheduled-jobs overview 🌐 | systemd timers + cron merged into one table: job name · period (in plain language, e.g. "every 10min") · source (watchdog / scheduled × user / system) |
| Logs 🔒 | journal system logs, with level filtering, auto-refreshing every 15 seconds |

## 6. Features present in the source but not exposed on the public page

- **Agent operation trajectory**: a 14-day two-row color block per repo + counts for 13 event classes + a 500-event stream + category filter (`#traj-view`, with no entry point on the snapshot home)
- **Goal card**: context-size warning, API-retry detection, progress checklist, copy-resume-command, ⚡wake-and-advance
- **Tmux terminal drawer**: live view, send keystrokes, create or end sessions
- Quick health check, network speed test, AI cleanup

## 7. The public snapshot's redaction strategy (the parts worth copying)

- Accounts, emails, session names, command lines, working directories: blurred blocks or `[account hidden]`
- Private-network IPs rewritten to 127.0.0.1 or masked; IPv6 uses `****`
- Service names shown as "?"; issues expose only the title and summary
- Secrets scanned with about 25 regex classes and uniformly replaced with `******`
- All write-operation buttons hidden; real-time panels replaced with placeholder text like "see the online view"
- Every 10 minutes a systemd timer exports, redacts and pushes to gh-pages; nothing is pushed while the content is unchanged

## 8. Statistics

- 5 top-level tabs; 15 second-level subpages (Activity 3 · Agent 3 · Usage 2 · Services 5 · within Tasks 2)
- About 15 cards on the home page; 6 kinds of global overlays and drawers
- About 12 data-source classes: /proc and systemd, PVE, GitHub (contributions / PRs / Issues), local git, the Magpie gateway, each agent CLI's quota, tmux, Tailscale, journal, cron, OMP/Codex session logs, watchdog logs

## 9. The collect → deploy → display chain (confirmed by reading the source on 2026-11-17)

- **Single machine, single process**: `dashboard.py` → `svcdash/main.py` starts a standard-library Python `ThreadingHTTPServer` listening on `0.0.0.0:80`, running as a systemd user service (MemoryMax 512M, CPUQuota 40%).
- **Collection is mostly "collect on request"**: the front end periodically requests about 40 endpoints such as `/api/sys`, `/api/repos`, `/api/runtimes`, `/api/tmux`, `/api/magpie/usage`; on receiving a request the handler calls the corresponding module on the spot (reads /proc, calls the PVE API, runs CLIs, etc.), with some results cached.
- **Only two independent scheduled jobs**:
  - `svc-dashboard-activity.timer` scans git repos every 60 seconds and writes commit events to a cache file.
  - `svc-dashboard-static-publish.timer` publishes the public snapshot every 10 minutes.
- **Private view**: the online service itself, accessed through a Pangolin SSO resource.
- **Public snapshot** (`scripts/publish_static_snapshot.sh`):
  1. call each collection module in-process to get a complete snapshot;
  2. `privacy.py` redacts per field, **replacing** accounts, commands, paths and so on with markers like `[account hidden]` or `******`;
  3. embed the data as `BOOT_JSON` **into the HTML**, without sending a separate JSON file;
  4. before embedding, scan once more for secrets with about 25 regex classes;
  5. the publish script then replaces emails, private-network IPs and mount paths with regexes;
  6. compute a sha256 of the whole directory and skip the push if it matches the last one;
  7. `git init` in a temporary directory, generate a gh-pages with a single commit, then `push -f`. gh-pages always has exactly one commit, so no old data is left in history;
  8. before pushing there is also a privacy hook that checks byte by byte against $USER, the home-directory name and the git identity.
- **Blur is a placeholder text substituted beforehand plus styling**; a source comment states explicitly "no post-publish blur: CSS blur can be removed in one click in dev tools and must not be a privacy boundary", consistent with the rule in AthuriumBox §10.6.
