# network-automation-lab

A reproducible virtual network lab (Containerlab + FRRouting) automated with
Python and Ansible from a single YAML source of truth.

> Work in progress. Full write-up comes at the end of the project.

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

Step 2 started as a single OSPF area across the ring; step 7 split it into
two autonomous systems joined by eBGP.

| Node | Mgmt IP | Image |
|---|---|---|
| r1–r4 | 172.20.20.11–14 | `netauto/frr-ssh:10.6.2` (FRR 10.6.2 + OpenSSH) |
| h1, h2 | 172.20.20.21–22 | `ghcr.io/hellt/network-multitool` |

Routers are managed over SSH as user `automation`, whose login shell is
`vtysh`, the same way you would manage a hardware router. The password comes
from `LAB_PASSWORD` in `.env` (gitignored).

## Quick start

Host setup (WSL2 notes in [docs/setup-notes.md](docs/setup-notes.md)):

```bash
bash scripts/setup-wsl.sh
cp .env.example .env        # then set LAB_PASSWORD
make venv                   # Python venv + requirements
make test                   # 83 unit tests on recorded device output (no lab needed)
make lab-up                 # build router image + deploy (routers boot with hostname only)
make diff                   # what a push would change
make push                   # configure every router from inventory/desired_state.yml, then verify
make push-replace           # same, but also remove config that isn't in the YAML
make verify                 # OSPF adjacencies/routes + BGP sessions/prefixes/routes
make backup                 # running configs -> backups/<UTC timestamp>/, committed to git
make backup-diff            # diff the last two backups
make compliance             # policy rules (inventory/compliance_rules.yml) + drift from desired state
make rollback               # remove drift, restore desired state, then verify
make report                 # HTML + Markdown report -> output/report/ (samples in docs/sample-report/)
make lab-ping               # ping every link
make lab-down
```

The same provisioning and verification with Ansible (same YAML, same template):

```bash
make ansible-deps           # pinned collections (frr.frr, ansible.netcommon)
make ansible-provision      # push + verify
make ansible-check          # --check --diff
```

Python vs Ansible on this lab: bare lab to verified network in 19.5 s vs 39.3 s;
Python can also replace config, detect extra lines and roll back, which the FRR
Ansible collection can't. Full comparison in [docs/step8-ansible.md](docs/step8-ansible.md).

## Progress

| Step | Notes |
|---|---|
| 0. Host setup | [docs/setup-notes.md](docs/setup-notes.md) |
| 1. Lab topology | this README |
| 2. OSPF by hand | [docs/step2-ospf.md](docs/step2-ospf.md) |
| 3. Python pipeline | [docs/step3-python-push.md](docs/step3-python-push.md) |
| 4. Verification | [docs/step4-verify.md](docs/step4-verify.md) |
| 5. Backups | [docs/step5-backup.md](docs/step5-backup.md) |
| 6. Compliance, drift, rollback | [docs/step6-compliance.md](docs/step6-compliance.md) |
| 7. BGP between two ASes | [docs/step7-bgp.md](docs/step7-bgp.md) |
| 8. Ansible, compared with Python | [docs/step8-ansible.md](docs/step8-ansible.md) |
| 9. Unit tests and CI | [docs/step9-tests-ci.md](docs/step9-tests-ci.md) |
| 10. Network report | [docs/step10-report.md](docs/step10-report.md) · sample: [healthy](docs/sample-report/healthy.md), [degraded](docs/sample-report/degraded.md) |
