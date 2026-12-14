# Runbooks for per-machine agents

Audience: an agent (or a person) on one machine that has cloned this repository. Each runbook names the real host it applies to; the user tells you which one is yours. Host inventory:

| Host | Where | Role |
|---|---|---|
| `athr-rp-01` | BD, metroVPS | Pangolin + Gerbil (the only public entry) |
| `athr-rp-02` | SG, hostdzire | Beszel hub (+ agent); Coolify app host |
| `athr-rp-03` | MY, svr4u | Coolify app host running the AthuriumBox hub stack |
| `athr-rp-04m` | DE, unesty | Coolify main (control plane) |
| `athr-rp-05` | DE, berohost | dev box; the only probe today |
| `athr-rp-07D` | IN, hostdzire | spare Coolify app host |

Rules for every runbook:

- Each step has a **Verify** line with a command and the expected result. Do not continue when it does not match.
- Steps marked **ASK THE USER FIRST** change something outside the repository on this or another machine (installing software, creating a Pangolin site or resource, creating tokens, opening a service). Wait for an explicit yes.
- Secrets (hub machine token, Pangolin share token, auth keys, API tokens, `account_salt`) are handed over separately by the user. Never write them into the repository, a commit, an issue, or a chat message.
- Never copy a real hostname, address, domain, user name or path into a file that git tracks.

| Runbook | Hosts | Purpose |
|---|---|---|
| [install-pangolin-newt.md](install-pangolin-newt.md) | athr-rp-01, athr-rp-03 | Pangolin site + newt, and the two public resources (`hub.<domain>`, `ingest.<domain>`) |
| [install-probe.md](install-probe.md) | athr-rp-05 | Probe, schedule, privacy hook |
| [install-beszel-agent.md](install-beszel-agent.md) | any host with a Beszel agent (hub on athr-rp-02) | System status agent |
| [deploy-hub.md](deploy-hub.md) | athr-rp-03 (via Coolify on athr-rp-04m) | Run the hub (points to `deploy/README.md`) |

## Follow-ups S13 and where each is handled

| # | Follow-up (from `docs/project/progress.json`, S13) | Handled in |
|---|---|---|
| 1 | Install the pre-commit privacy hook on every clone (`.git/hooks` is not versioned) | install-probe.md step 1 (also do it on every other clone) |
| 2 | Gitea read-only token (single instance); GitHub fine-grained read-only token | deploy/README.md section 1 (what to create); deploy-hub.md step 2 (who hands them over) |
| 3 | Verify Gitea `/user/repos` includes organisation repositories on the instance, else add `/orgs/{org}/repos` | deploy-hub.md section 7 (check procedure; code change needed only if the check fails) |
| 4 | Start the deploy hub from a fresh database | deploy/README.md section 3; deploy-hub.md section 5 |
| 5 | Beszel agents | install-beszel-agent.md |
| 6 | Give the probe a path to the hub without a VPN client on the probe machine | install-pangolin-newt.md (ingest.<domain> + machine token) |
| 7 | docker-socket-proxy for container run state | `deploy/compose.yaml` service `docker-proxy`; hub `[docker]` section in `deploy/hub.example.toml` |
| 8 | Runbook for an agent on each machine, per-machine secrets handed over separately | this directory; secret handover rules above and in install-probe.md step 3 |
| 9 | Off-LAN work machine direction (old B-machine question) | dropped: there is no off-LAN work machine; athr-rp-05 is the only probe and reaches the hub through `ingest.<domain>` |
