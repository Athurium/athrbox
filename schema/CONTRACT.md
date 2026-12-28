# AthuriumBox Data Contract v1

Two contracts:

1. **Probe reports** (`athrBOX.probe/1`): each computer → the deploy machine's `/ingest`.
2. **Page data** (`athrBOX.page/1`): the deploy machine → the web page. The private online view and the public snapshot are **structurally identical**; the public version is **rebuilt** by the exporter from an allowlist, with private values replaced by blurred placeholders.

Examples are in `schema/examples/`, all fictitious data, generated and self-checked by `generate.py`.

**Frozen scope**: the parts already used by c-v6 (the fields in §2 that are not marked) are now frozen. Blocks marked *provisional* (machines, services, runtimes, jobs, per-project) may still change until the S09 panel is finalized.

## 0. General conventions

- **Time**: ISO 8601 with a timezone offset. Probe reports always use UTC. **Day and hour boundaries are cut only by the hub, using its own configured timezone**; probes do not cut them. The hub's timezone must be a whole-hour offset (e.g. +09:00), because usage is bucketed by UTC whole hours.
- **Money**: US-dollar floats, field names end in `Usd`, and they are API-equivalent estimates.
  - **Only** a probe's row and the page's `byModel[]` may have `costUsd: null` (that model has no pricing at all).
  - Every other aggregate amount adds up only the priced part and is never `null`; it also carries `unpricedRequests`, recording how many requests were left out.
  - The version of the price table used for pricing is written into `pricingVersion` (e.g. `"2026-11-17"`). After the price table is updated, the hub may ask probes to report again.
  - **Price sources**: OpenCode `opencode-go` requests are priced from OpenCode's Go model catalogue (`https://opencode.ai/inference/go/v1/models`), `opencode` (Zen) requests from the Zen catalogue (`https://opencode.ai/zen/v1/models`), and Claude Code, Codex and Antigravity requests from the static `probe/pricing.json` table, Qoder requests from its operator-supplied `qoder/<id>` entries (DeepSeek at the peak rate all day), Mistral Vibe requests from its `mistral-vibe/<id>` entries (Mistral's standard global API rates, also for the DeepSeek and GLM models it hosts), with a catalogue's time multipliers (such as weekday UTC peak hours) applied to the request timestamp; OpenCode requests sent straight to DeepSeek (`deepseek/<id>`) use DeepSeek's own API rates, which match OpenCode Go's including the peak hours; `alibaba-token-plan/*` stays unpriced, and a provider-prefixed model id with no matching prefixed entry never falls back to a bare id.
- **Tokens**: `{input, output, cacheRead, cacheWrite, reasoning}`, all integers.
  - `input` excludes the cache part: Codex's `input_tokens` must first have `cached_input_tokens` subtracted. Antigravity's recorded input already excludes cache reads. OpenCode's `tokens.cache.read` / `tokens.cache.write` are recorded as `cacheRead` / `cacheWrite` (it does not distinguish 5-minute from 1-hour). Qoder records no token counts: the prompt is `context_usage_ratio` × the 1M window, split by estimate into `cacheRead` (what the file's previous request already held) and `input` (the growth); `output` is unknown and recorded as 0, and Qoder credits are not reported. Mistral Vibe keeps only a running total per session, whose `inputTokens` include the cached part: each scan reports the growth since the previous one (cached part as `cacheRead`, the rest as `input`), dated at the session's last activity and priced as its current model. So its `requests` count scans that found new tokens, not model calls; `reasoning` and `cacheWrite` are 0. Subagents are sessions of their own and are not in their parent's total.
  - `reasoning` is part of `output` and is not counted into the total separately.
  - Total = input + output + cacheRead + cacheWrite.
- **Agent**: `"claude-code"` | `"codex"` | `"antigravity"` (the Antigravity CLI, Google's Gemini coding agent) | `"opencode"` (the OpenCode CLI) | `"qoder"` (the Qoder CLI) | `"mistral-vibe"` (the Mistral Vibe CLI). An agent an old hub does not recognize causes the whole report to be rejected, so deploy the hub first, then update the probes.
- **Model**: the base ID with the date suffix removed. Fast mode is recorded as `<model>:fast`. Probes must map a cloud provider's ARN or inference-profile name back to the base model name; if they cannot, it is recorded as `"other"`.

### 0.1 Hidable text `Text`

Every name that may involve privacy uses the `Text` type: project names, repo names, machine names, service names, device names, job names, accounts.

```jsonc
"repo": "sdtm-pedia"                           // plaintext: the private view; or a value the allowlist permits in the public view
"repo": {"masked": true}                       // blurred placeholder: the front end renders a fixed width (8 placeholder characters) and adds a blur
"project": {"masked": true, "group": "private"} // merged row: the front end shows the fixed text "Private project"
```

- It carries no length information, to avoid guessing the original from its length.
- `masked` never appears in the private view.

## 1. Probe report `athrBOX.probe/1`

`POST /ingest`, with the header `Authorization: Bearer <machine token>`; the body is JSON.

```jsonc
{
  "schema": "athrBOX.probe/1",
  "machine": "A",                    // must match the machine bound to the token, otherwise 400 is returned
  "probeVersion": "0.1.0", "pricingVersion": "2026-11-17",
  "sentAt": "…Z", "tz": "Asia/Tokyo", // tz is for display only

  "usage": {
    "range": {"from": "2026-11-15T00:00:00Z", "to": "2026-11-17T02:00:00Z"},  // half-open interval [from, to), UTC whole hours
    "rows": [{
      "hourStart": "2026-11-17T01:00:00Z",
      "agent": "claude-code", "model": "claude-opus-5-5", "project": "p_…",
      "requests": 42, "unpricedRequests": 0,
      "tokens": {…}, "costUsd": 1.23
    }],
    "sessions": [{                    // counted after deduplicating by session ID on this machine; the session ID itself is not reported
      "hourStart": "…Z",              // the UTC hour of the session's first request, which is the hour the session is attributed to
      "agent": "claude-code", "project": "p_…", "count": 3
    }]
  },
  "projects": {                       // every project key referenced by this report's rows / sessions / git must appear here
    "p_…": {"name": "sdtm-pedia", "remote": "github.com/owner/sdtm-pedia"}
  },
  "quota": [{"account": "a_1f2e3d4c", "agent": "claude-code", "window": "7d",
             "usedPct": 41, "resetsAt": "…", "sampledAt": "…"}],   // window: 5h | 7d | 30d (nominal length, §1.1 "Quota windows")
  "plans": [{"account": "a_1f2e3d4c", "agent": "claude-code", "plan": "Pro", "seenAt": "…"}],   // optional: subscription plan display name (§1.1 Plans)
  "runtimes": [{"agent": "codex", "version": "x.y.z", "processes": 2, "activeSessions": 1}],
  "git": [{                           // snapshot: commits in each project from the last 60 days authored by the user
    "project": "p_…", "remote": true,  // remote=false means the repo has no remote
    "commits": [{"t": "…", "hash": "4be0d71… (full 40 characters)", "branch": "main", "title": "docs: …",
                 "pushed": true,            // false = not yet pushed to any remote; when no remote source has the same hash, the hub falls back to local (§2.1)
                 "nFiles": 3}]              // optional: number of files this commit changed (only a number, no file names); merge commits are 0
  }],
  "jobs": [{"name": "backup", "lastRun": "…", "lastSuccess": "…", "ok": true}]
}
```

### 1.1 Semantics

- **usage is a range snapshot, not an increment**: all of this machine's data in `range` must be given, and the hub replaces it wholesale by `(machine, range)`. Each time, the probe re-aggregates the whole range from its local cache; the log's incremental cache is used only to speed up parsing.
- **Guard against being overwritten by incomplete data**: transcript files get cleaned up (Claude Code defaults to about 30 days).
  - The hub compares **hour by hour** by `(machine, hourStart)`: for hours older than 2 days, when the new value's request count is more than 5% lower than the existing value, it **keeps the old value** and writes a warning. Warnings are shown in the private view.
  - A legitimate downward revision (e.g. after fixing a dedup bug) goes through an explicit rebaseline: add `usage.rebaseline: true` to the request body. The rebaseline is accepted only when `probeVersion` is newer than the version the machine last reported, or when the hub's manual command is run.
- **Sessions**: a session exists on only one machine, so the hub can simply add them across machines.
  - A session that spans hours or models is still counted once.
  - The attribution time is the "first request": first dedup globally by message.id, then take the first request in this session that is **not a replay**. resume and subagents replay historical requests with their original timestamps; those do not count.
  - A session crossing midnight is attributed to the day of its first request.
  - When the same request appears in the transcripts of several sessions (fork, resume), it is attributed to the session of the **earliest-created transcript file**; the usage is taken from the copy with the largest output.
- **Precondition for dedup**: each machine parses only the transcripts produced on that machine. If `~/.claude` and `~/.codex` have been synced by a sync drive or dotfiles, the probe must detect this and warn, and skip parsing the synced copies.
- **Project key**:
  1. Take the root of the repo containing the cwd (`git rev-parse --show-toplevel`). When the cwd is not inside any git repo, it is recorded as the reserved key `p_other` and treated as private; `projects` must contain `"p_other": {"name": "other", "remote": null}`. A cwd that has since been deleted keeps the project it was last resolved to.
  2. With an `origin` remote, first normalize the remote address to `host/owner/repo`: strip the protocol, credentials, port and `.git`, lowercase the whole thing (GitHub and Gitea paths are case-insensitive), and resolve ssh aliases to the real host via the mapping table in `.local`. The project key = `p_` + the first 12 characters of sha256(the normalized remote address). The same repo on different machines gets the same key.
  3. Without a remote, the project key = `p_` + the first 12 characters of sha256(machine id + repo root directory name), and it is not merged across machines.
- **git commits**:
  - Replaced wholesale by `(machine, project)`; old hashes removed by a rebase disappear naturally.
  - Only commits authored by the author email configured in `.local` are counted; the email itself is not reported.
  - `nFiles` (S17 R09): run `git log --numstat` once more per repo, count each commit's files locally, and report only the number. If this call fails or times out, commits are still reported, just without `nFiles`. An old probe does not send this field and the hub accepts it as usual; the hub also ignores keys it does not recognize in commits, so the hub can be upgraded before the probes.
- **In-window quota resets** (2026-11-27): when the user manually resets a quota, usage drops but `resetsAt` does not change. The probe reports a running maximum for each `(window, resetsAt)`; a reset is judged only from "new messages": a value a session reports that differs from its own previous value. A new message more than 5 points below the maximum is first recorded as a suspicion for that session; only when the same session again gives such a low new message 60 seconds or more later, while no session in between gives a new message that is not low (not below the maximum minus 5 points), is a reset deemed to have happened inside the window, and the maximum is recomputed from that value (a single low value does not count: a session just waking up reports an old number for a second or two before correcting itself; a suspicion belongs only to the session that raised it, and two sessions each reporting one low value does not count). Other samples (a session's first, a repeated value, one with no session number) can only raise the maximum and are not read at all after a reset has occurred, because they may be numbers from before the reset. After a reset, a high value given by a session that has already appeared in the new round is counted directly; a high value from another session likewise counts only after it re-reports it itself 60 seconds later. Cost: after a reset, the number shows only after the same session's value changes twice, more than a minute apart. So `usedPct` in the same window can go down, and the hub still takes the latest sample.
- **Antigravity quota** (2026-12-01): same source as above, the `quota` bucket in the statusline input. `gemini-5h` → `5h`, `gemini-weekly` → `7d`, `usedPct` = (1 − `remaining_fraction`) × 100. `3p-5h` / `3p-weekly` (third-party models in Antigravity) would collide with Gemini's windows on the same `(account, agent, window)` and are not read; an account that mainly uses third-party models therefore shows no Antigravity quota. Rows whose time is more than a day later than the probe's current time are skipped (a bad row or a row with a missed clock must not pin an account or plan); plans take only the newest account's own row. When the machine has no `shasum` / `sha256sum`, the recorder writes nothing. Buckets whose reset time is not later than the sample time (unused buckets are a 1970 placeholder) do not count as windows. The account identifier is the sha256 of the login email; the recorder writes only this hash, never the email; when the file holds several accounts, only the newest is taken. An unused 5-hour window reports "resets in 5 hours" on every sample, so its `resetsAt` keeps moving back until usage begins.
- **Paseo quota** (2026-12-14): Paseo, a local coding-agent supervisor, polls each vendor's usage endpoint on its own schedule and caches one report per account and source. A probe on the same machine reads those cached reports from the daemon's local WebSocket and reports their windows and plan labels; it never asks for a refresh (`forceRefresh` is omitted), so the probe itself triggers no vendor API call, and it never touches vendor credentials — Paseo owns them.
  - Connection (2026-12-21): Paseo v0.22 and later publish an owner Unix socket as `ownerEndpoint` in `<paseo_home>/paseo.pid` and admit a connection on it as the owner without a token (only the daemon's user can open it); the probe connects there and sends no credential. Without an owner socket (Paseo v0.20) the credential is Paseo's `local-credential` file, read fresh on every run (it rotates on each daemon start and is deleted on stop), sent over TCP to `paseo_url`; the probe never caches it and never logs it. Both are read fresh on every run. `paseo_home` is Paseo's home directory (default `~/.paseo`); an empty value turns the collector off. A missing home directory is silent (Paseo is not installed); neither an owner socket nor a credential is one warning (the daemon is stopped), and so is a socket that cannot be reached.
  - The probe presents a dedicated client id (`cid_athrBOX_probe`), never the CLI's own id and never a `plugin:` id, so it cannot be mistaken for an agent session. It fails closed and reports no samples (one warning) when the daemon refuses the hello, closes the connection, answers with an error, or does not offer the `usageSources` feature (an older daemon or a different API must never read as "this account has no quota"). The whole exchange has a 15-second deadline.
  - A report whose `fetchedAt` is more than an hour old is skipped with a warning: a cold cache after a daemon restart can make Paseo itself call the vendors, and the probe only reads what is already cached.
  - `sourceId` maps to the contract's agent: `claude` → `claude-code`, `codex` → `codex`, `antigravity` / `antigravity-accounts` (a Paseo plugin reporting each extra Antigravity account) → `antigravity`, `opencode-go` / `opencode` → `opencode`, `mistral-vibe` → `mistral-vibe`; any other source (e.g. `copilot`) is skipped with a warning and is never fatal. Windows map per agent (`five_hour` → `5h`, `weekly` → `7d`, `rolling` → `5h`, `monthly` → `30d`, `gemini-5h` → `5h`, `gemini-weekly` → `7d`, `gemini-monthly` → `30d`); a window outside that table (Claude's model-scoped `weekly_model_*` limits, Codex's unusual durations, or any window with no percentage or reset time) is skipped and counted in one warning. Antigravity's `3p-*` buckets are not read, for the same collision reason as the statusline tap.
  - A report with `status` `available` contributes its windows; `unavailable` (with `problem.kind` `expired` / `rejected` / `no_quota`), `error` and `not_fetched` contribute nothing but a warning naming the agent and the status — never an invented sample. Balances and details are not reported (this contract has no place for them).
  - Each sample keeps the daemon's own `fetchedAt` as `sampledAt`. Samples therefore sit beside the statusline taps and the Codex transcripts and need no precedence rule of their own: the hub's latest-sample rule per `(account, agent, window)` lets the newer source win.
  - The account is hashed as in §1.1 "Quota". The daemon's report id is `<sourceId>:<its own account key>`; when that key is the login the taps already report — Claude's `<accountUuid>.<organizationUuid>` from `~/.claude.json`, Codex's `account_id` from `~/.codex/auth.json` — the tap's own identifier is hashed, so both sources land on one account. Otherwise (Antigravity, OpenCode) the opaque report id is hashed. Paseo's account label, source label and any e-mail in them are never reported.
- **OpenCode Go quota** (2026-12-21): when the hub has an OpenCode Go key (env var `OPENCODE_GO_KEY`, or the one `[opencode_go] key_env` names), it reads `GET https://opencode.ai/inference/go/v1/usage` itself on every collection run. The answer's meters map `rolling` → `5h`, `weekly` → `7d`, `monthly` → `30d`, with `percent` as `usedPct` and `resetsAt` as given; the sample time is the hub's. All rows belong to the fixed account `a_opencode_go` (give it a code in `[accounts]`), with plan `Go`, which a successful answer implies (keys without Go get HTTP 403). A meter whose `percent` is not a number from 0 to 100, or whose `resetsAt` is not an ISO time, is left out; no readable meter, an HTTP error or a timeout stores nothing and keeps the previous samples. One answer is not a failure: HTTP 403 with error type `EntitlementError` means the key has no Go plan (it ended), so the stored plan is removed and the page hides this account's windows until a later answer brings the plan back; the samples stay stored. The key is never logged. While the key is set, the page shows only this account's OpenCode windows and plan, so the same subscription relayed from Paseo by a probe does not appear twice; without it, Paseo remains OpenCode's only quota source.
- **Mistral Vibe quota** (2026-12-23): when the hub has a Mistral API key (env var `MISTRAL_API_KEY`, or the one `[mistral] key_env` names), it reads `GET https://api.mistral.ai/v1/billing/budget` itself on every collection run. From `vibe_budget`, `usage_percentage` / `reset_at` become `30d`, and the `windows` entries `week` → `7d` and `5h` → `5h`; the sample time is the hub's. `usage_percentage` / `reset_at` of `api_budget`, the plan's separate monthly allowance for direct API calls, become `api-30d`. All rows belong to the fixed account `a_mistral_vibe` (give it a code in `[accounts]`); the plan comes from `plan_name` of `GET /v1/billing/subscription`, under the name Mistral sells it by (`FREE` → `Free`, `INDIVIDUAL` → `Pro`, `MAX` → `Max`, `EDU` → `Student`, `TEAM` → `Team`); an unknown code or a failed request keeps the stored plan and never affects the quota. Unreadable meters, errors and the key are handled as for OpenCode Go; a window whose `resets_at` is null has not started and is left out, and a budget with `included: false` is left out. While the key is set, the page shows only this account's Vibe windows; without it, Paseo is the source, and only while Vibe's own login is fresh.
- **Quota windows** (2026-12-14): `5h` and `7d` are the five-hour and weekly windows. `30d` is a monthly allowance whose real reset time comes from the source but whose length is only nominal (a billing-cycle month): it is used for the history cut and the page's even-pace marker, not as a claim about the exact period. Not every agent has every window: Claude and Codex report `5h` and `7d`; Antigravity `5h` and `7d` (plus `30d` should its vendor report a monthly bucket); OpenCode `5h` (its rolling 5-hour limit), `7d` and `30d`; Mistral Vibe `7d` and `30d` (plus `5h` on a plan that has one). `api-30d` is a monthly allowance for direct API calls included in the same plan, with the nominal length of `30d`; only the hub's own Mistral source writes it, and a probe may not report it.
- **Quota**: `account` is the first 8 characters of the salted sha256 of the account identifier (email or organization ID). The hub takes the latest sample per `(account, agent, window)`; when a window has passed its reset time and the same account and agent later keep reporting other windows, that means the plan no longer has this window (e.g. a plan without a 5-hour limit), the page stops showing it, and it recovers automatically once a new sample appears again. The `quota[].account` on the page uses the code configured in `.local` (e.g. `"K"`), so a visitor can tell accounts apart when an agent has several. A new account with no configured code: the private view shows the hash, the public view drops the whole entry, and the private view shows a hint that "there is an unnamed account".
- **Plans** (2026-12-01): each `plans` entry is the subscription plan display name of a quota account (`account` is the same hash as in `quota`).
  - Source: Claude reads `planDisplayName` of `oauthAccount` in `~/.claude.json`, falling back to `organizationType` with the `claude_` prefix removed (only these two keys are read; email, name and so on are not); Codex takes the newest value bearing `rate_limits.plan_type` from the last 8 days of transcripts (the plan and expiry in `auth.json` tokens go stale, so they are not used). Antigravity's plan appears only in the input it passes to the statusline command (`plan_tier`, e.g. Google AI Pro), recorded by the statusline recorder `scripts/agy-statusline-tap.sh`, and the probe takes the newest one. OpenCode's plan comes from the hub's own OpenCode Go source when it has a key (§1.1 "OpenCode Go quota"), otherwise only from Paseo (§1.1 "Paseo quota"); with neither it reports none. Mistral Vibe's comes only from the hub's own source (§1.1 "Mistral Vibe quota").
  - The probe normalizes the code into a display name generically: split into words on `_`, drop a leading `self serve`, capitalize each word (e.g. `self_serve_business_x` → `Business X`), without inventing a product name. Only letters, digits, space and `. + -` are allowed, up to 40 characters; the hub simply drops a non-conforming entry rather than rejecting the whole report.
  - `seenAt` is when the probe saw this plan: Codex takes that transcript's time, Claude takes `profileFetchedAt` (when Claude Code last fetched the account profile), Paseo takes the report's `fetchedAt`, and when absent the report time is used. The hub keeps only the entry with the newest `seenAt` per `(account, agent)`, not the last report received: when one account is on several machines, an old transcript on some machine still holds the old plan and will not overwrite the new plan. When `seenAt` is missing or malformed, the hub's receive time is used; a time later than now is treated as now.
  - Omitting `plans` does not clear it; when a label is dropped as non-conforming, the existing plan in the hub is kept too. An old hub ignores this key and an old probe does not send it, so the page shows no plan.
  - A placeholder value such as `unknown` is not reported. Codex's plan comes from transcripts and its account from `auth.json`: right after switching logins, while the new account has no transcript with a plan yet, the previous account's plan may briefly show.
  - No expiry date: there is no reliable renewal or expiry time locally.
- **Snapshot staleness**: once a machine has been offline for more than 15 minutes, its `runtimes` are treated as stale and marked grey on the page; `jobs` keep their last value.
- Every section may be omitted. Omission means "no new data this time" and does not equal clearing.

### 1.2 Not reported

Conversation bodies, command lines, absolute paths, session IDs, file names, author emails, plaintext account identifiers.

(S17 R09 confirms: probes report only the file count `nFiles`, never file names. File paths on the page are fetched only by the hub from GitHub, see §2.1.)

## 2. Page data `athrBOX.page/1`

The web page reads `window.GB`. The public snapshot inlines it into the HTML; the private online view injects it server-side.

```jsonc
{
  "schema": "athrBOX.page/1", "view": "private" | "public",
  "generatedAt": "…", "tz": "Asia/Tokyo", "pricingVersion": "2026-11-17",

  "today": {
    "requests": 1284, "sessions": 23, "unpricedRequests": 0,
    "tokens": {…}, "cacheHitRate": 0.887,      // cacheRead / (input + cacheRead + cacheWrite)
    "costUsd": 48.7,
    "byAgent": [{"agent", "requests", "tokens": {…}, "costUsd"}],
    "byModel": [{"model", "agent", "requests", "costUsd"}],
    "byProject": [{"project": Text, "public": bool, "requests", "costUsd"}],   // provisional
    "hourly": [{"hour", "requests", "costUsd"}]                                // provisional; not in the public view
  },

  "trend": [{"date", "costUsd": {"claude-code": 41.2, "codex": 7.5}}],  // last 30 days, old→new, the last item is today

  "quota": [{
    "account": "K",  /* code */ "agent", "window": "5h" | "7d" | "30d" | "api-30d",
    "usedPct", "resetsAt", "sampledAt",
    "history": [{"t", "usedPct"}]              // samples within the current window
  }],

  "plans": [{"account": "K", "agent", "plan": "Pro"}],   // private view only: not in public_fields.json, dropped on export; account code same as quota

  "contributions": {
    "total": 6832,                              // = sum(days[].count)
    "days": [{"date", "count"}]                 // from the Sunday 53 weeks ago through today
  },

  "activity": [{                                // new→old, at most 50 entries
    "t", "source": "github" | "gitea" | "local",
    "repo": Text, "public": bool, "title",
    "branch", "hash", "url", "machine",         // for private entries these are all null in the public view
    "pushed": bool,                             // provisional: false = local only, not yet pushed to a remote
    "author",                                   // optional (S17 R09): the hub's GitHub login; present on every private-view entry, and in the public view only on public entries, null on private ones
    "nFiles",                                   // optional: file count (probe or GitHub), may be null; merge commits may be 0
    "files": [{"s": "M" | "A" | "R" | "D", "p"}] // optional: file paths, only on entries whose deduped source is github and whose repo is currently public; at most 50, nFiles is the true total
  }],

  "machines": [{ … }],   // provisional: id, label: Text, role (may be null), os (may be null), location (may be null; private view only), icon (may be null), color (may be null), online, lastSeen, probeLastReport, system, history
  "services": [{ … }],   // provisional: one service per row (the hub merges containers and monitors before export; they cannot be merged after masking); name: Text, kind (container|monitor|both), machine (may be null: a monitor with no machine configured), status (up|down|paused|pending|maintenance|unknown), uptimePct24h, cpuPct, memBytes
  "runtimes": [{ … }],   // provisional: machine, agent, version (may be null), processes, activeSessions, stale
  "jobs":     [{ … }],   // provisional: name: Text, machine, lastRun, lastSuccess, ok

  "hidden": ["jobs"]     // panels entirely withheld from the public view; these blocks have value []
}
```

### 2.1 Hub computation rules

- **Code activity is deduplicated across sources by hash**; a commit keeps only one entry, with source priority github > gitea > local.
  - **local fallback** (2026-11-17 user decision): a local commit that has a remote and is already pushed but whose hash cannot be found in the GitHub / Gitea collection (private repo, non-default branch, no token configured, etc.) is also counted into `activity`, `contributions` and `code.commits`, with source recorded as `local`.
  - For the same hash, if the github or gitea source has it, only that one entry is kept; `machine` is filled in from the local row with the same hash.
  - This replaces the earlier rule that "local keeps only remote-less projects and unpushed commits".
  - **Known bias**: when a merge uses squash or rebase, the remote gets a new hash, the original commit hash on the local branch cannot be found on the remote, and it is counted again via the local fallback. The same work is thus counted twice, and `contributions` and `code.commits` run high; how high depends on how often this merge style is used. The hub does not guess at dedup by title or time, because guessing wrong would drop real commits.
- **Author and files (S17 R09, 2026-11-21 user decision D8)**:
  - `author` = the GitHub login the hub recorded when collecting GitHub (kv `github.login`), not from the probe. Every private-view entry carries it.
  - `nFiles` is stored in the hub table `commit_files` (by hash), sourced from the probe's reported file count or from GitHub; the path list comes only from GitHub; the number takes the larger of GitHub and the probe, regardless of which arrives first (the GitHub API's first page lists at most 300 files, so a large commit's list is truncated). Without a GitHub list, the probe's reported number is `nFiles`.
  - `files` is fetched only by the hub from GitHub's single-commit endpoint `GET /repos/{nwo}/commits/{sha}` (`files[].filename`, `status`), only for commits whose source is github and that are currently public, cached forever by hash (commits are immutable); at most 200 per collection run, newest first, stopping until the next round on rate limiting (429, or 403 with zero remaining quota or with `Retry-After`, i.e. secondary rate limiting). 404 / 422 are also recorded as fetched (no list); other errors (including timeout, disconnect, not JSON) skip this commit and retry next round; after 5 consecutive failures, stop until the next round.
  - GitHub status mapping: `added` → A, `removed` → D, `modified` → M, `renamed` → R, `copied` → A, `changed` → M, anything else → M. Each commit keeps at most 50 paths; `nFiles` is the total.
  - Private-repo, Gitea and local commits show only the file count in both views.
- `contributions.days[].count` = the deduplicated commit count for that day. It is not GitHub's official contribution count, so S10 must change c-v6's heading "GitHub contributions" to something like "commits". If the official total shown on the GitHub profile (including issues, PRs, etc.) is to be displayed, put it separately in the optional field `contributions.githubOfficialTotal`.
- The last item of `trend` must be today, with values consistent with `today`.
- Other rules (`hub/page.py`):
  - Day and hour boundaries follow the hub's configured `tz`. If any offset within six months either way is not a whole hour (e.g. daylight saving cutting to a half-hour offset), generation is refused. All times on the page are converted to this timezone's offset.
  - Every `trend` item has the six keys `claude-code`, `codex`, `antigravity`, `opencode`, `qoder` and `mistral-vibe`; a day with no usage is 0.
  - `quota`: take the latest sample per `(account, agent, window)` (a window whose `resetsAt` is earlier than that account and agent's latest sample is not output); `history` is the samples after `resetsAt - window length` (§1.1 "Quota windows"; `30d` is nominal). Codes come from the hub config `[accounts]`; an unconfigured one shows its hash and is noted in `warnings`.
  - `services`: containers (Beszel stats / Docker state) and Uptimepage monitors are merged by `(machine, equal normalized names)`; names that differ are specified via the hub config `[services.merge]` (monitor name → container name). A monitor with no machine configured is merged only when the matching container name is unique across all machines; otherwise it becomes its own row with `machine` set to `null`. A merged row uses the monitor name, and its status takes the worse of the two.
  - `runtimes[].stale`: that machine's probe has not reported for more than 15 minutes. `machines[].online`: Beszel reported online within 15 minutes, or the probe reported within 15 minutes.
  - `machines[].system` is either complete or `null`. The current value comes from Beszel's latest 1-minute record (within 15 minutes and with complete fields); when absent it falls back to the latest 20-minute point. `history` remains a 20-minute series. For a machine without a probe, `role` / `os` / `label` come from the hub config `[machines.<code>]`.
  - `machines[].location` comes from the hub config `[machines.<code>] location = "…"` (free text, 1–32 characters; anything else is `null`). It is shown as a badge in the private view only: it is not in `public_fields.json`, so the public export drops it.
  - `machines[].icon` / `color` come from the hub config `[machines.<code>] icon = "…"`, `color = "…"`, and the public view carries them too (no privacy concern).
    - icon ∈ `laptop | desktop | server | vm | nas | mini | cloud | pi`; color ∈ `blue | green | paper | violet | orange | cyan | yellow | red`.
    - Defaults when unconfigured: icon by role and os (dev / work → laptop, non-macOS dev → desktop; deploy: macOS → mini, Linux → vm, other → server; gitea: macOS → nas, other → server; otherwise server); color is a fixed pick from the palette by code.
    - Configured but not in the list: output `null` and write a `machine-config` entry in `warnings`. When the front end sees `null`, it draws the default icon and color by the same rules.

### 2.2 Detail-page fields (*provisional*)

These appear only in the private view. They were not added to `public_fields.json`, so the exporter drops them by default.

**Exceptions** (2026-11-27 user decision; the following go into the public view):
- The daily totals of `usageDays` (`date`, `requests`, `sessions`, `unpricedRequests`, `tokens`, `cacheHitRate`, `costUsd`) plus `byAgent` and `byModel`: all numbers, agents and model names (model-name rules are the same as `today.byModel`: anything outside the price table is recorded as `"other"`).
- `usageDays[].byMachine`: the type of `machine` is `code`; for a machine with no public code, the exporter drops that row (so the sum of a day's rows may be less than the total).
- `usageDays[].byProject`: the rules are exactly the same as `today.byProject`. Public repos show their name, and the rest are merged into one row per day, `{"masked": true, "group": "private"}` (summing `requests`, `sessions`, `unpricedRequests`, `costUsd`); for each day the gate separately checks that "private rows must be the merged row, the merged row must be `public: false`, and there is at most one merged row per day". When `hidden` contains `byProject`, each day's `byProject` is also `[]`. The names inside still count as private names (§3 rule 6).
- `today.hourly` (`hour`, `requests`, `costUsd`), `machines[].todayByAgent` (`agent`, `requests`, `unpricedRequests`, `costUsd`, `sessions`), `machines[].history[].diskPct`, `contributions.githubOfficialTotal`: numbers and agent enums only.

`code` and `warnings` still stay private-only. When the front end sees a day lacking the `byProject` / `byMachine` keys (an old snapshot), it does not show the corresponding grouping and panel.

```jsonc
{
  "usageDays": [{                  // last 90 days, old→new, the last item is today; days with no usage are all 0
    "date", "requests", "sessions", "unpricedRequests", "tokens": {…}, "cacheHitRate", "costUsd",
    "byAgent":   [{"agent", "requests", "sessions", "tokens": {…}, "costUsd"}],
    "byModel":   [{"model", "agent", "requests", "unpricedRequests", "tokens": {…}, "costUsd"}],   // costUsd rules same as today.byModel
    "byProject": [{"project": Text, "public", "requests", "sessions", "unpricedRequests", "costUsd"}],
    "byMachine": [{"machine", "requests", "sessions", "unpricedRequests", "tokens": {…}, "costUsd"}]   // machine code; descending by costUsd, requests; the entries sum to the day's total
  }],
  "code": {
    "repos": [{"repo": Text,     /* grouped by remote when there is one, by name when there is none */ "public", "sources": ["github"|"gitea"|"local"], "commits", "unpushed",
               "machines": ["A"], "lastCommit"}],      // same time range and same dedup result as contributions; by lastCommit new→old
    "commits": [{ …same entries as activity[] }]              // last 90 days, new→old, at most 500 entries
  },
  "warnings": [{"t", "machine", "kind", "detail"}]      // the last 7 days of hub warnings (shrink, rebaseline-refused, etc.) and unnamed accounts; t may be null
}
```

Extensions to existing blocks (likewise *provisional*):
- `machines[].history[]` gains `diskPct`. history covers the last 24 hours, one point every 20 minutes (from Beszel).
- `machines[].todayByAgent`: `[{"agent", "requests", "unpricedRequests", "costUsd", "sessions"}]`, this machine's usage today (day cut by the hub timezone) by agent, aggregated from the `usage` / `sessions` tables by machine; `costUsd` adds up only the priced part (§0). A machine with no usage today is `[]`.
- `contributions.githubOfficialTotal`: given only after the GitHub calendar has been collected.

## 3. Public-view invariants (the exporter builds them, the gate checks them; any one failing refuses publication)

1. **Allowlist rebuild**: `schema/public_fields.json` is a "field path → value type" table. The exporter copies only the paths listed in the table to build the public view. **New fields do not go into the public view by default**; they must be added to this table explicitly. The gate refuses on any key outside the table.
2. **Text fields** (type `text`): either `{"masked": true…}`, or the value is in the allowlist for **this field** in `.local/public.local.toml`. Allowlists are separate per field; public repo names are added automatically to the allowlists of the `repo` and `project` fields based on GitHub visibility.
3. **Per-value type validation**: for every value at every path, the gate validates against the type declared in the table and refuses on mismatch. The type values are:
   - Basic types: `number`, `bool`, `null`;
   - Time and versions: `iso` (ISO time), `date` (`YYYY-MM-DD`), `hash` (`^[0-9a-f]{7,40}$`), `semver` (`\d+.\d+.\d+`, optionally with `-alpha`, `-beta`, `-rc` and a number, e.g. `1.0.0-rc.1`; build metadata is not accepted);
   - Restricted values: `enum:a|b|…` (closed enum), `const:…` (fixed value); `code` (a machine or account code, `^[A-Z]$`, or a code configured in `.local`); `model` (a model name that appears in the price table, or `"other"`);
   - Needing special handling: `url:public-repo` (must point to a public repo), `title` (goes through rule 5), `text` (rule 2).
   - Commit files and author (S17 R09): `path` (a repo-relative path: does not start with `/`, has no `.`, `..` or blank path segment, no drive letter and no backslash, no control characters and no format characters, at most 300 characters); `enum:M|A|R|D` (file status); `author` (accepts only GitHub logins listed in `authors` in `public.local.toml`, not free text, and not `text`, so a placeholder cannot be used).
   - A trailing `?` on a type means it may also be `null`.
4. **Private entries** (`public: false`): `branch`, `hash`, `url`, `machine`, `author` are all `null`, and `t` is truncated to the whole hour.
   - **File paths** (S17 R09): `files` non-empty ⇒ the entry is `public: true`, `pushed: true` and `source == "github"`. `pushed` alone is not enough: it means "pushed to some remote", which could be a private Gitea. `files` has at most 50 entries, `nFiles` must be an integer not less than the list length; `nFiles` on any entry can only be a non-negative integer or `null`. The gate checks these independently.
   - **The exporter degrades per commit**: if any path in a commit is not a clean `path`, i.e. it contains a character other than letters, digits, space and `. _ - / + @ , ( ) [ ] # ! $` (e.g. `%`, `&`, backslash, quotes, backtick, `<`, `>`, `:`, `~`, `=`, which the gate might decode or read as a URL or path), or it hits a private name / blocked term / private branch part / private commit hash, or it contains something the gate checks in all values (emails, IPv4, `*.ts.net` / `*.home.arpa` hostnames, keys, well-known directories such as the home directory; things the gate checks only in titles, such as ticket numbers and dotted directory names, do not count), this commit drops `files` and keeps only `nFiles`. The gate serializes the whole snapshot and checks it as a single character stream, so after assembling the public page the exporter must check it the same way once more: when a path joined with the surrounding keys and the next file spells a private name (e.g. `"p"` plus `ixel-forge/…`), only the list of the commits that cause the hit is dropped. A path never causes the whole snapshot to be refused by the gate. This pass checks both the page JSON and the form packed into index.html (`<` written as `\u003c`, U+2028 / U+2029 escaped too), and both check all private names. How many links, file lists, titles and authors were dropped is reported by the exporter as numbers only (the export context's `degraded` and stderr), never by name, so a configuration problem is visible.
   - **Author**: the exporter keeps `author` only on public entries when the value is in `authors` and hits no private term, otherwise it is `null`. When a public commit's link contains a private term (e.g. the login is a private branch part that was not listed), the link is dropped too.
5. **Commit titles**: first pass regex redaction (keys, emails, IPs, paths, ticket numbers `[A-Z][A-Z0-9]+-\d+`) and keyword blocking. The `privateTitles` switch in `.local` has two settings: `"prefix-only"` (the default; private commits keep only a prefix like `fix:`; 2026-11-17 user decision) or `"redacted"` (requires explicit configuration; keeps the redacted title). Under the default configuration, the gate also checks that private commit titles keep only the prefix.
6. **Term-list matching**: the terms in `.local/redact_terms.local.json` and all private names must not appear anywhere in the artifact, including HTML, JS and comments.
   - **Normalization**: apply NFKC, remove format characters (zero-width space, soft hyphen, etc.), map Cyrillic / Greek homoglyphs to Latin letters, ignore case, then remove every character that is not a letter or digit.
   - Terms of length 5 or more after normalization, and terms containing non-Latin script: matched as a substring in the whole text normalized the same way, so `FalconLedger`, `falcon_ledger`, `ｆａｌｃｏｎ-ledger` and `falcon/ledger` are all caught.
   - Shorter terms (such as `app`, `api`): matched as a whole word, to avoid many false positives. During tokenization `_` also counts as a boundary, and camelCase, letter-to-digit and Latin-to-other-script boundaries are also split, so `owl_sync` and `OwlSync` both hit `owl` while `bowling` does not (2026-11-17 orchestrator decision).
   - The gate also repeatedly decodes HTML entities, `\uXXXX`, `\u{…}`, `\xHH`, CSS escapes, `%` encoding and JS string concatenation until nothing changes, checking every layer.
   - Exporter: if a title hits a private name, keep only the prefix of the whole title (decode `%` and HTML entities before matching). The exporter also checks titles and public branches against all of the gate's decoding layers (HTML entities, `\uXXXX`, `\u{…}`, `\xHH`, CSS escapes, `\/`, `%` encoding, JS string concatenation, decoded repeatedly, each layer checked): if any layer hits a private name, or the decoded title shows a pattern the gate checks (emails, IPs, URLs, etc.), the title keeps only its prefix and the branch is redacted; what is published is still the original text, decoded only for `%` and HTML entities (backlog A6).
   - Exporter: when a title itself contains no private name but spells one only when joined with the surrounding JSON (e.g. `docs: note` plus the next key `branch`), or only in index.html's escaped form (`<b12` is `u003cb12` there), or only when decoded and joined with what surrounds it (`docs: note` plus `branch`), only the title that causes the hit keeps its prefix and the other titles are left alone; when the prefix itself still spells a private name (e.g. `perf:` plus `branch`), the whole title is written as `******` (likewise for a private commit's prefix-only title); the count goes in `degraded.titlesJoined` (backlog A5, A6).
   - Exporter: when a public commit's branch joined with the surrounding JSON spells a private name (e.g. `feat/wild` plus the next key `hash`), only that commit's `branch` is set to `null` and the other commits are left alone; the count goes in `degraded.branchesJoined` (backlog A6).
   - Exporter: the patterns the gate checks across the whole snapshot (page JSON, both the indented form written by `--out` and the compact escaped form in index.html, plus joined keys and values, at every decoding layer) — emails, IPs, home-directory / drive-letter / `\\host\` paths, `*.ts.net` / `*.home.arpa` hosts, keys, external URLs, protocol-relative addresses — the exporter also has its own copy (copied from the gate, not shared code), and checks each commit's title and branch one by one. When a commit's title or branch forms such a pattern only after serialization (e.g. a `\r\n` in a title written as `\\r\\n` in JSON, which the gate reads as a `\\host\` path; or a `"//host` in a title read as a protocol-relative address), it degrades the same way as above: the title first keeps its prefix, and if that still hits it is written as `******`, and the branch is set to `null`; the counts also go in `degraded.titlesJoined` / `degraded.branchesJoined` (backlog A8).
   - `.local` can specify the matching mode for an individual term.
   - **Exemption for branch parts** (R10, 2026-11-19 user decision D4): a distinctive part of a private branch name counts as a private name, with only two exceptions: the part (case-insensitive) is itself a public repo name (b7e5216, kept: removing it would bring back the 11-19 publish stop when no login is listed in the config); or it is listed in `branchFragments` of `public.local.toml`. Each item is split on the same `- / _` as branch names, and all its parts are exempt — e.g. listing `IT-Passport-Learning` exempts `Passport` and `Learning`. A listed word that is also a private repo name, a blocked term, etc. still counts as a private name: the exemption applies only to branch parts. A split part that is a component word of some private name, blocked term, keyword or `privateProjects` is also not exempt: listing `Falcon-Tools` exempts only `tools`, and `falcon` of the private repo `falcon-ledger` is still a private name. The exporter and the gate use the same rule.
   - **Local check of the page code** (backlog A7): the code in `web/` is also part of the full text, and long terms match as substrings, so an edit to `web/` (e.g. the background art library) may accidentally spell a private name and the gate will then refuse every publication. `scripts/check_web_terms.py` calls the gate's matcher directly (writing no separate copy and sharing no code with the exporter), and with the real term list, real config and a cached private page (`.local/gate/page.private.json`, fetched from the hub with `--refresh`) assembles index.html and its inlined `web/` files the way the bundle does and checks the whole page (it also catches terms spelled by joining a tag name with a file start or end, or by joining two files), with the same rules as the gate: strong terms check the whole page, weak terms check only the parts outside the verbatim inlined code. Data scripts are replaced by placeholders, so a term spelled only by joining with real data is not caught; it also checks only private names, not the gate's other patterns. It outputs only `web/<file>:<line> term #<ordinal>`, and a hit that appears only in the whole page is reported as `web/index.html:?`. When `web/` is staged, the pre-commit hook runs it ([`install-probe.md`](../docs/runbooks/install-probe.md) step 1).
   - **Where private names come from**: every Text-field value in the private page counts as a private name (names of projects, repos, machines, services, jobs, including `code.repos[].repo`, `code.commits[].repo` and `usageDays[].byProject[].project` from §2.2), unless it is judged public or is on the allowlist; plus private commits' hashes, link hostnames and the distinctive parts of branch names. Free text such as `warnings` is not subject to heuristic extraction: hostnames and other information in free text are blocked by the `redact_terms` list (2026-11-17 orchestrator ruling).
7. Blocks listed in `hidden` have value `[]` (`byProject` means `today.byProject` and every day's `usageDays[].byProject`; `machines` also clears every day's `usageDays[].byMachine`). `today.hourly` has gone into the public view since 2026-11-27 (user decision, see §2.2).
