# Step 3: Python config pipeline

`inventory/desired_state.yml` → Jinja2 → `output/configs/rX.conf` → Netmiko
(SSH into vtysh) → routers. All results below were produced on the lab.

## Pipeline

```mermaid
flowchart LR
  DS[desired_state.yml] --> V[validate<br/>src/common.py]
  V --> T[render<br/>templates/frr.conf.j2]
  DEV[devices.yml + .env] --> C[connect<br/>src/connect.py]
  T --> P[push<br/>src/push.py]
  C --> P
  P -->|show running-config| R[(routers)]
  P -->|missing commands only| R
  P -->|write memory + re-check| R
```

| Module | Job |
|---|---|
| `src/common.py` | Paths, logging (console + `logs/automation.log`), load and validate the YAML |
| `src/generate.py` | Render one full config per router (`make generate`) |
| `src/config.py` | Parse configs into blocks; work out missing commands and drift |
| `src/connect.py` | SSH (Netmiko) or `docker exec` sessions behind one interface |
| `src/push.py` | Diff, push, save and re-verify, in parallel (`make diff`, `make push`) |

## Transport decision: Netmiko `cisco_ios`

Netmiko has no FRR driver, so I tested the two candidates against vtysh on r1:

| Driver | Result |
|---|---|
| `cisco_ios` | Connects in 0.9 s, prompt `r1#`; show, config mode (`r1(config)#`), `end` and `write mem` all work; bad commands raise `ConfigInvalidException` via `error_pattern` |
| `linux` | Fails on the first config command: it expects a bash shell, but the login shell is vtysh |

FRR's CLI is close enough to IOS that the `cisco_ios` driver works as is.
Caveat: FRR lacks some IOS show commands (e.g. `show running-config interface lo`
returns `% Unknown command`), so the code only uses commands FRR has.

## How a push works

1. Validate the inventory: valid addresses, loopback is /32, known OSPF modes,
   **no duplicate IPs across routers**.
2. Render the config, read `show running-config`, and parse both into blocks
   (`interface eth1` + its child lines).
3. Send only the **missing** commands, inside their block. A router that
   already matches gets nothing.
4. `write memory`, then re-read the running config. If anything is still
   missing, the push fails loudly.
5. Report lines on the router that aren't in the desired state as **drift**.
   It's a merge push, so it never deletes; removal belongs to compliance/rollback.

## Results

Lab rebuilt with **hostname-only** bootstrap configs (no IPs, no OSPF), so
every line of routing config came from Python.

| Check | Result |
|---|---|
| Rendered configs vs step-2 hand configs | **4/4 identical** (block by block) |
| Before push | 6/6 link pings fail |
| Dry run | r1, r3: 25 commands; r2, r4: 19 commands; 0 drift |
| Push | **88 commands to 4 routers in 1.0 s**, all saved and re-verified |
| After push | 8/8 OSPF adjacencies Full, 6/6 link pings, h1 → h2 0% loss |
| Second push | 0 commands sent, all `unchanged` (idempotent) |

Error handling, each tested on the lab:

| Fault | Result |
|---|---|
| Wrong password | `r1: authentication failed for user 'automation'`, exit code 1 |
| r4 unreachable (container paused) | `r4: no SSH response from 172.20.20.14:22` after 10 s; r1–r3 still finished; exit 1 |
| Device rejects a command (`ip ospf cost banana`) | Raised as `DeviceError` on both SSH and docker transports |
| Duplicate IP in the YAML | `r2: 10.0.12.1 is already used by r1 eth1` before anything connects |

## Problems hit

- **`write memory` over SSH would overwrite the repo file as FRR's user.**
  Fixed by mounting startup configs read-only and copying them inside the
  container (see step 2 notes).
- **Router containers crash-looped with `exec /usr/lib/frr/lab-start failed:
  Permission denied`** after `lab-start.sh` was edited from Windows, which
  dropped its executable bit. The Dockerfile now uses `COPY --chmod=755`, so
  the image no longer depends on the file mode in the checkout.
