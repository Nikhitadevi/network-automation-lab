# network-automation-lab

A reproducible virtual network lab (Containerlab + FRRouting) automated with
Python and Ansible from a single YAML source of truth.

> Work in progress. Full write-up comes at the end of the project.

## Topology

```mermaid
graph LR
  h1[h1<br/>192.168.1.10] --- |eth3 192.168.1.1| r1
  r1[r1<br/>lo 10.255.0.1] --- |10.0.12.0/30| r2[r2<br/>lo 10.255.0.2]
  r2 --- |10.0.23.0/30| r3[r3<br/>lo 10.255.0.3]
  r3 --- |10.0.34.0/30| r4[r4<br/>lo 10.255.0.4]
  r4 --- |10.0.14.0/30| r1
  r3 --- |eth3 192.168.2.1| h2[h2<br/>192.168.2.10]
```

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
make lab-up                 # build router image + deploy (routers boot with hostname only)
make diff                   # what a push would change
make push                   # configure every router from inventory/desired_state.yml, then verify
make verify                 # OSPF neighbours Full + expected routes installed
make backup                 # running configs -> backups/<UTC timestamp>/, committed to git
make backup-diff            # diff the last two backups
make compliance             # policy rules (inventory/compliance_rules.yml) + drift from desired state
make rollback               # remove drift, restore desired state, then verify
make lab-ping               # ping every link
make lab-down
```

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
