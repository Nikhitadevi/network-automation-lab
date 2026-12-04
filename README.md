# network-automation-lab

[![CI](https://github.com/Nikhitadevi/network-automation-lab/actions/workflows/ci.yml/badge.svg)](https://github.com/Nikhitadevi/network-automation-lab/actions/workflows/ci.yml)

A reproducible virtual network (Containerlab + FRRouting) that is configured,
verified, backed up and audited **entirely from one YAML file**, first with
Python and then with Ansible. It runs on a laptop, needs no vendor images or
logins, and every result below was measured on the running lab.

| | |
|---|---|
| **Network** | 4 FRR routers + 2 hosts, 2 autonomous systems: OSPF inside each AS, eBGP between them, iBGP inside them |
| **Bare lab → configured and verified** | **19.5 s** with Python, 39.3 s with Ansible |
| **Verification** | **54 checks** derived automatically from the YAML (OSPF adjacencies and routes, BGP sessions, best paths, installed routes) |
| **Compliance** | **12 policy rules** in YAML + drift detection against the intended config, with one-command rollback |
| **Resilience** | Failing either inter-AS link: **0/75** and **1/50** pings lost |
| **Tests** | **83 unit tests** on output recorded from the real routers; CI on every push |

## The problem

Configuring routers by hand doesn't scale and doesn't leave evidence: you
can't easily answer *"is every router configured the way we intended?"*, *"what
changed since yesterday?"* or *"is the network actually working after this
change?"* This project answers all three automatically:

1. **Intent** lives in one place, [`inventory/desired_state.yml`](inventory/desired_state.yml).
2. **Config** is generated from it and pushed, sending only what is missing.
3. **Verification** proves the network works, using checks derived from the same YAML.
4. **Backups** record every router's config in git, so any two points in time can be diffed.
5. **Compliance** checks policy and catches hand-made changes (*drift*), and can roll them back.

## Topology

```mermaid
graph LR
  h1[h1<br/>192.168.1.10] --- |192.168.1.0/24| r1
  subgraph AS65001 [AS 65001: OSPF area 0 + iBGP]
    r1[r1<br/>lo 10.255.0.1] --- |10.0.12.0/30 OSPF| r2[r2<br/>lo 10.255.0.2]
  end
  subgraph AS65002 [AS 65002: OSPF area 0 + iBGP]
    r3[r3<br/>lo 10.255.0.3] --- |10.0.34.0/30 OSPF| r4[r4<br/>lo 10.255.0.4]
  end
  r2 ===|10.0.23.0/30 eBGP| r3
  r4 ===|10.0.14.0/30 eBGP| r1
  r3 --- |192.168.2.0/24| h2[h2<br/>192.168.2.10]
```

- **OSPF** runs only inside each AS; inter-AS links carry no IGP.
- **iBGP** runs between loopbacks with `next-hop-self`. **eBGP** runs on the link addresses.
- **eBGP policy:** each AS announces only its own prefixes (`EBGP-OUT`) and rejects its own prefixes coming back (`EBGP-IN`), so neither AS can carry traffic for the other.
- **Redundancy:** every router originates all of its AS's prefixes, so either eBGP link can fail without losing reachability.
- **Asymmetric traffic:** h1 → h2 goes r1 → r4 → r3, and h2 → h1 comes back r3 → r2 → r1. Each AS prefers its own eBGP exit ("hot-potato" routing).

| Node | Mgmt IP | Image |
|---|---|---|
| r1–r4 | 172.20.20.11–14 | `netauto/frr-ssh:10.6.2` (FRR 10.6.2 + OpenSSH; login shell is `vtysh`) |
| h1, h2 | 172.20.20.21–22 | `ghcr.io/hellt/network-multitool` |

Routers are managed exactly like hardware: **SSH to the management IP, land
in the router CLI**. Routers boot with only a hostname; every line of routing
config is pushed by the tools.

## Architecture

```mermaid
flowchart LR
  DS[desired_state.yml<br/>routers, ASes, peers] --> V[validate<br/>common.py]
  V --> G[render<br/>frr.conf.j2]
  DEV[devices.yml + .env] --> C[SSH session<br/>connect.py]
  G --> P[push<br/>merge or replace]
  C --> P
  P --> R[(r1-r4)]
  R --> VF[verify<br/>54 checks]
  R --> CO[compliance<br/>12 rules + drift]
  R --> B[backup<br/>git commit]
  VF --> RP[report<br/>HTML / Markdown]
  CO --> RP
  RULES[compliance_rules.yml] --> CO
  DS --> VF
  DS --> CO
```

| Module | Job |
|---|---|
| [`src/common.py`](src/common.py) | Load and **validate** the YAML: addresses, /32 loopbacks, duplicate IPs, one-sided BGP sessions, eBGP peers without a shared link, AS prefixes that don't exist |
| [`src/generate.py`](src/generate.py) | Render each router's full config; derives BGP neighbour addresses, iBGP/eBGP settings and policy from peer *names* |
| [`src/config.py`](src/config.py) | Parse nested FRR config into paths, e.g. `(router bgp 65001, address-family ipv4 unicast, network …)`; compute missing/extra lines and the commands to add or remove them in the right context |
| [`src/connect.py`](src/connect.py) | Netmiko over SSH into vtysh (`cisco_ios` driver, chosen after testing), plus a `docker exec` fallback |
| [`src/push.py`](src/push.py) | Diff → send only missing commands (or `--replace` to also remove extras) → `write memory` → re-read and fail loudly if anything didn't apply. All routers in parallel |
| [`src/verify.py`](src/verify.py) | OSPF neighbours Full, OSPF routes installed, BGP sessions Established, every prefix has a best path, remote prefixes installed; parsed from FRR's JSON |
| [`src/backup.py`](src/backup.py) | Running configs → `backups/<UTC timestamp>/` with SHA-256 manifest, secrets redacted, committed to git; diff any two backups |
| [`src/compliance.py`](src/compliance.py) | 12 YAML rules in 7 types + drift detection + `--rollback` |
| [`src/report.py`](src/report.py) | One SSH session per router → HTML + Markdown report using the same checks |
| [`ansible/`](ansible/) | The same provisioning and verification as Ansible roles, sharing the YAML and the template |

## How to run

Needs Linux or WSL2 (Windows notes, including a WSL networking fix, in
[docs/setup-notes.md](docs/setup-notes.md)).

```bash
bash scripts/setup-wsl.sh   # Docker Engine + Containerlab (one time)
cp .env.example .env        # then set LAB_PASSWORD
make venv                   # Python venv + dependencies
make test                   # 83 unit tests on recorded device output (no lab needed)

make lab-up                 # build the router image, deploy the lab (routers boot bare)
make push                   # configure every router from desired_state.yml, then verify
make verify                 # 54 checks
make compliance             # 12 rules + drift
make backup                 # snapshot configs into git
make report                 # HTML + Markdown report -> output/report/
make lab-down
```

<details>
<summary>All targets</summary>

```bash
make diff            # what a push would change (dry run)
make push-replace    # push, also removing config that isn't in the YAML
make rollback        # remove drift, restore the desired state, verify
make backup-diff     # diff the last two backups
make ansible-deps    # pinned Ansible collections
make ansible-provision / ansible-check / ansible-verify
make lab-ping        # ping every directly connected link
make lint            # ruff
```
</details>

## Sample outputs (from the lab)

**Verification:**

```
PASS  r1   ospf nbr 1/1, ospf rt 1/1, bgp sess 2/2, bgp pfx 6/6, bgp fib 3/3
PASS  r2   ospf nbr 1/1, ospf rt 2/2, bgp sess 2/2, bgp pfx 6/6, bgp fib 3/3
PASS  r3   ospf nbr 1/1, ospf rt 1/1, bgp sess 2/2, bgp pfx 6/6, bgp fib 3/3
PASS  r4   ospf nbr 1/1, ospf rt 2/2, bgp sess 2/2, bgp pfx 6/6, bgp fib 3/3
54/54 checks passed in 0.9s
```

**Drift:** five unauthorised hand changes across four routers, caught and
rolled back (output condensed: each router's summary row next to its first finding):

```
r1     9/9 pass    +0/-1     DRIFT r1: interface eth1 > ip ospf cost 100
r2     8/9 pass    +0/-1     FAIL  r2: no-shutdown-links (found in: interface eth2)
r3     8/9 pass    +2/-1     FAIL  r3: host-ports-passive (missing in: interface eth3)
r4     8/9 pass    +0/-3     FAIL  r4: no-unexpected-interfaces (unexpected: eth9)
0/4 devices compliant and in sync

$ make rollback        -> 19 commands, 4/4 compliant and in sync, verify 34/34
```

Two of those changes (r1's cost change, r4's rogue interface) left
verification green: the network still worked. Only the drift check caught
them. (This test ran before BGP, when there were 9 rules and 34 verify checks.)

**Backup diff** after a hand change:

```diff
--- 2026-12-04_170343Z/r1.conf
+++ 2026-12-04_170401Z/r1.conf
@@ -8,6 +8,7 @@
  description to-r2
  ip address 10.0.12.1/30
  ip ospf area 0
+ ip ospf cost 100
  ip ospf network point-to-point
```

**Report:** [healthy](docs/sample-report/healthy.md) and
[degraded](docs/sample-report/degraded.md) samples. With the r1–r4 link shut and
OSPF passive removed on r3, it lists exactly those faults and nothing else.

## Results

| Measurement | Result |
|---|---|
| Bare lab → verified network (`make push`) | 19.5 s: push 1.3 s, the rest is OSPF/BGP converging |
| Re-push with nothing to change | 0 commands sent, 2.4 s including verify |
| Live migration, single OSPF area → 2 ASes (`push --replace`) | 134 commands to 4 routers in 1.2 s; 8/8 BGP sessions up within 3 s |
| r1–r4 eBGP link failure | 0/75 pings lost; verify flags only that session |
| r2–r3 eBGP link failure | 1/50 pings lost |
| Wrong password / unreachable router / rejected command | Each fails with a one-line reason and exit code 1; other routers still finish |
| Template vs FRR's own running config | Identical, line for line, on all 4 routers |
| Python and Ansible renders | Byte-identical on all 4 routers |
| Full lab on a GitHub Actions runner ([`lab.yml`](.github/workflows/lab.yml)) | Deploy → push + verify → compliance → idempotency → Ansible verify → report, all passing in 96 s ([run](https://github.com/Nikhitadevi/network-automation-lab/actions/runs/47397994311)) |

## Python vs Ansible

Both toolchains use the same YAML, the same template and the same expected
state. Full comparison in [docs/step8-ansible.md](docs/step8-ansible.md).

| | Python | Ansible |
|---|---|---|
| Bare lab → configured + verified | **19.5 s** | 39.3 s |
| Re-run with no changes | **2.4 s** | 23.0 s |
| Verify only | **1.4 s** | 13.7 s |
| Remove config / roll back | Yes (`--replace`, `--rollback`) | No: the FRR collection's cliconf is merge-only |
| Sees extra lines (drift) | Yes | No: `--check --diff` reports `ok` |
| Failure reporting | Every failing check | Stops a host at its first failed task |
| Code | ~1,440 lines | ~240 lines, reusing the Python data logic via plugins |

**Takeaway:** Python suits the data model, validation and diffing. Ansible
is the familiar, readable run layer most network teams already use. They
combine well, as they do here.

## What failed, and why

Each one is written up in the step notes under `docs/`.

| Problem | Cause | Fix |
|---|---|---|
| No internet inside WSL | WSL's NAT subnet (192.168.0.0/20) overlapped the home LAN, and both used 192.168.0.1 | Mirrored networking in `.wslconfig` ([setup](docs/setup-notes.md)) |
| Saved router configs became unreadable by git | FRR's `write memory` rewrote the bind-mounted file as its own user, mode 600 | Mount the startup config read-only, copy it in at boot ([step 2](docs/step2-ospf.md), [step 3](docs/step3-python-push.md)) |
| Routers crash-looped after an edit | Editing a script from Windows dropped its executable bit | `COPY --chmod=755` in the Dockerfile ([step 3](docs/step3-python-push.md)) |
| Banner compliance check always failed | FRR keeps the banner in vtysh, not running config; and Netmiko stripped it as part of the prompt (no trailing newline) | Banner in `vtysh.conf`, checked via `show motd` with `strip_prompt=False` ([step 6](docs/step6-compliance.md)) |
| MD5 keys leaked into backups | The redaction regex only looked at a line's first word | Match the keyword anywhere; covered by tests ([step 5](docs/step5-backup.md)) |
| AS 65001 depended on a single link to reach r3's loopback | FRR marks an iBGP route whose next hop is the prefix itself as inaccessible, so r4 had nothing to pass on | Every router originates all of its AS's prefixes ([step 7](docs/step7-bgp.md)) |
| The automation locked itself out of r1 for ~4 minutes | Convergence retries also retried a **failed login**, tripping OpenSSH's PerSourcePenalties | Never retry authentication; fail fast in both toolchains ([step 8](docs/step8-ansible.md)) |
| A CI check that could never fail | It searched stdout, but the tools log to stderr | Check stderr; tested both ways ([step 9](docs/step9-tests-ci.md)) |

## Limitations

- **FRRouting, not a vendor OS.** The CLI is IOS-like and the routing protocols
  are real, but there is no hardware forwarding, and some vendor behaviour differs.
- **Text-based config management.** Diffs work on CLI lines; there is no
  transactional commit or `commit confirmed`. If a push fails midway, the
  router is partly configured until the next push or rollback (the tools
  detect it, but can't undo it atomically).
- **Password SSH from a `.env` file.** Fine for a lab; production would use
  keys or AAA (TACACS+/RADIUS) and a secrets manager.
- **Failure detection uses protocol timers.** Admin shutdowns are detected
  instantly, but a silent failure would take up to the 40 s OSPF dead interval;
  there is no BFD.
- **Scope:** IPv4 only, one OSPF area per AS, a single-host lab. The Ansible
  side relies on Python plugins for data logic. The login banner is managed via
  `vtysh.conf`, outside the YAML.
- **The full-lab workflow is manual**, not run on every pull request.

## What I would add next

- **Model-driven management:** NETCONF/RESTCONF or gNMI instead of CLI
  scraping (FRR's YANG northbound, or an Arista cEOS / Cisco IOS-XE node),
  for transactional, validated changes.
- **Nornir** in place of the hand-rolled thread pool, for inventory filtering
  and per-task results.
- **Pre-change validation** with Batfish: prove a change is safe *before* pushing.
- **BFD** on all links for sub-second failure detection.
- **A second vendor** (Arista cEOS) to make the templates and checks multi-vendor.
- **Run the full lab in CI** on every pull request, and keep the report as a build artifact.
- **Streaming telemetry** (Prometheus/Grafana) instead of polling.

## Repository layout

```
lab/              Containerlab topology, router image (FRR + SSH), bootstrap configs
inventory/        devices.yml, desired_state.yml, compliance_rules.yml
templates/        frr.conf.j2, report.html.j2, report.md.j2
src/              common, generate, config, connect, push, verify, backup, compliance, report
ansible/          inventory + filter plugins, frr_provision / frr_verify roles, playbooks
tests/            83 pytest tests + fixtures recorded from the routers
backups/          config snapshots committed by `make backup`
docs/             step-by-step notes with the raw results, sample reports
.github/workflows CI on every push; manual full-lab workflow
```

## Build log

| Step | Notes |
|---|---|
| 0. Host setup | [docs/setup-notes.md](docs/setup-notes.md) |
| 1–2. Lab topology, OSPF by hand | [docs/step2-ospf.md](docs/step2-ospf.md) |
| 3. Python config pipeline | [docs/step3-python-push.md](docs/step3-python-push.md) |
| 4. Verification | [docs/step4-verify.md](docs/step4-verify.md) |
| 5. Backups | [docs/step5-backup.md](docs/step5-backup.md) |
| 6. Compliance, drift, rollback | [docs/step6-compliance.md](docs/step6-compliance.md) |
| 7. BGP between two ASes | [docs/step7-bgp.md](docs/step7-bgp.md) |
| 8. Ansible, compared with Python | [docs/step8-ansible.md](docs/step8-ansible.md) |
| 9. Unit tests and CI | [docs/step9-tests-ci.md](docs/step9-tests-ci.md) |
| 10. Network report | [docs/step10-report.md](docs/step10-report.md) |
