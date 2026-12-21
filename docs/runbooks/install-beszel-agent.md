# Install the Beszel agent

The Beszel hub runs on **`<beszel-host>`**. The AthuriumBox hub on **`<app-host>`** reads it with a read-only PocketBase account (`BESZEL_URL`, `BESZEL_USER`, `BESZEL_PASSWORD`) and keeps only systems listed in `[beszel.map]`.

Agents dial the Beszel hub (outbound WebSocket) — do not open a raw Beszel port on `<beszel-host>`. If a host cannot reach `<beszel-host>` directly, expose the Beszel hub via Pangolin on `<beszel-host>`'s site and point the agent at that URL.

Everything here is an external change: **ASK THE USER FIRST**. Check current Beszel docs if the UI options differ between versions.

## 1. Add the system in Beszel (ASK THE USER FIRST)

In the Beszel UI on `<beszel-host>`, choose **Add system**, enter the system name (for example `<app-host>`), and copy the install command / key.

The Beszel system name must match the **exact** left-hand key in `[beszel.map]`.

## 2. Install the agent (Linux)

Run the command shown in the Beszel **Add system** dialog (systemd service or `henrygd/beszel-agent` container on Docker hosts). The agent needs outbound access to `<BESZEL_URL>`.

**Verify**

- On the host: `systemctl status beszel-agent` (or `docker ps` for the container) is active/running.
- In Beszel UI: the system shows **up** within a minute with CPU, memory and disk data.

## 3. Grant read-only access and map it

1. In Beszel (PocketBase) admin, ensure AthuriumBox has a dedicated **non-admin** read-only account (`BESZEL_USER` / `BESZEL_PASSWORD`).
2. Add that account to the `users` field of the system's `systems` record. Without this, the hub cannot see the system at all (no warning is raised).
3. In Coolify, edit `ATHRBOX_HUB_TOML` and add the entry under `[beszel.map]`. **Do not add `[beszel]` to `ATHRBOX_HUB_TOML`** — the entrypoint writes `[beszel]` from `BESZEL_URL` and `BESZEL_USER`, and a second `[beszel]` table causes a duplicate TOML error and crash-loop:
   ```toml
   [beszel.map]
   "<BESZEL_SYSTEM_NAME>" = "rp-03"
   ```
   Use the machine codes (`pc-01`, `rp-01` … `rp-07`; no suffixes).
4. Restart `athrBOX` (runtime variable change; no rebuild needed).

Systems visible to the read-only account but omitted from `[beszel.map]` are dropped, and the page shows a `machine-config` warning with the count (expected when systems are intentionally excluded).

**Verify**

```sh
docker exec athrBOX athrBOX-entrypoint collect monitors
```

Expect `beszel` to report no `"error"` and its `"systems"` count to go up by one.

## Renaming a machine code

Update the value in `[beszel.map]` (and any `[machines.<code>]`, `[docker]` or `[uptimepage]` reference) and restart `athrBOX`. Beszel replaces `machine_state`, `machine_stats` and `container_stats` on each successful collect run, so history follows the new code cleanly.
