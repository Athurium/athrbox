# Install the Beszel agent

The Beszel hub runs on **athr-rp-02** (SG). The AthuriumBox hub on athr-rp-03 reads it through a read-only account (`[beszel]` in `hub.toml`) and keeps only systems named in `[beszel.map]`.

Install an agent on the machines whose CPU, memory and disk graphs you want on the page: rp-01, rp-02 itself, rp-03, rp-04m, rp-05 and rp-07D are the current hosts. **probe-only machines need no agent**: athr-rp-05 is the only probe today and may also run an agent, but the probe alone is enough for it to appear (without system stats). There is no off-LAN work machine in this setup any more, so the old "hub cannot reach the agent" decision does not apply.

Connection direction: agents dial the Beszel hub on rp-02 (WebSocket mode in current Beszel) instead of the hub reaching into each machine. That keeps working across providers without inbound firewall rules; when an agent is off rp-02's network, the Beszel hub can itself be exposed through Pangolin as a resource on rp-02's site — the agent then dials that public URL. Do not publish a raw Beszel port on rp-02.

Check the exact commands and options against the current Beszel documentation before running: the agent options and the connection modes have changed between releases. Everything here is an external change: **ASK THE USER FIRST**.

## 1. Add the system in the Beszel hub (ASK THE USER FIRST)

In the Beszel hub UI on rp-02 (admin account, which is the user's), choose "Add system", enter a name, and copy the generated public key (and token if the version shows one). The name must equal the left-hand side of the matching `[beszel.map]` entry in the AthuriumBox `hub.toml`; the right-hand side is that machine's code.

## 2. Install the agent

Follow the "Add system" dialog of the user's Beszel version, which shows the exact command for this OS. Typical forms:

- Linux: the one-line install script or a binary run as a systemd service; or a container (`henrygd/beszel-agent`) on a Docker host. This includes rp-01, rp-02, rp-03, rp-04m and rp-07D.
- macOS / Windows: the app's installer or the binary run as a service, if one of those hosts is ever added.
- The agent needs outbound access to the Beszel hub URL (rp-02, or its Pangolin FQDN).

**Verify**
- Agent side: the service is running (`systemctl status beszel-agent` on Linux, `Get-Service *beszel*` on Windows) and connected.
- Hub side: the system turns "up" in the Beszel UI within a minute and shows CPU, memory and disk.

## 3. Map it for AthuriumBox

On rp-03's `/opt/athrBOX/hub.toml` (edited by the user with sudoedit), make sure `[beszel.map]` contains `"<BESZEL_SYSTEM_NAME>" = "<MACHINE_CODE>"` for every system you want on the page. The code is an identifier the page uses (for example `rp03` for this hub host), not the hostname. Then restart the hub or wait for the next collect.

**Verify**
```sh
docker exec athrBOX athrBOX-entrypoint collect monitors
```
Expect `beszel` in the output to report a systems count including this machine, with no `error`.

## New machine checklist

Do these in order when a machine is added to Beszel later; skipping any step makes the hub drop the machine.

1. In the Beszel (PocketBase) admin, create a read-only (non-admin) account for AthuriumBox if there is none yet, and add it to the `users` field of the new system's `systems` record. Without this the hub never sees the system at all (no warning is possible).
2. On rp-03, add `"<BESZEL_SYSTEM_NAME>" = "<MACHINE_CODE>"` under `[beszel.map]` in `/opt/athrBOX/hub.toml` (the user edits it with sudoedit). A system that the hub sees but that is not in the map is dropped, and the page shows a `machine-config` warning with a count.
3. Restart the hub: `docker restart athrBOX` on rp-03.
4. Check: `docker exec athrBOX athrBOX-entrypoint collect monitors` reports `unmapped` without this system, and the machine card shows current CPU, memory and disk values.
