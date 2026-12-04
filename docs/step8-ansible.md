# Step 8: The same provisioning and verification with Ansible

Ansible configures and verifies the same lab from the **same**
`inventory/devices.yml`, `inventory/desired_state.yml` and
`templates/frr.conf.j2`. All results below were produced on the lab.

```
make ansible-deps        # pinned collections from ansible/requirements.yml
make ansible-provision   # render + push + save, then verify
make ansible-check       # --check --diff dry run
make ansible-verify
```

## Layout

```
ansible/
  ansible.cfg
  requirements.yml              frr.frr 2.0.2, ansible.netcommon 8.8.0, ansible.utils 6.1.1
  inventory/netlab.yml          -> plugins/inventory/netlab.py reads inventory/devices.yml
  inventory/group_vars/routers.yml   network_cli + frr.frr.frr, creds from LAB_USER/LAB_PASSWORD
  plugins/filter/netlab.py      netlab_template_vars, netlab_expected (reuse src/)
  roles/frr_provision           template -> cli_config (merge) -> write memory
  roles/frr_verify              cli_command + from_json + until/retries + assert
  provision.yml, verify.yml
```

| Choice | Why |
|---|---|
| **Inventory plugin** reading `devices.yml` | One host list for both toolchains. A plugin, not a script, so it can't break if its executable bit is lost, as `lab-start.sh`'s was in step 3 |
| **Filter plugin** reusing `src/generate.template_vars` and `src/verify.expected_state` | BGP neighbour addresses and expected routes are derived in one place; reimplementing that in Jinja would be two sources of truth |
| Ansible's own `template` module on the shared `.j2` | Rendered output is **byte-identical** to Python's for all 4 routers (checked with `cmp`) |
| `ansible.netcommon.cli_config` + `frr.frr` cliconf | The cliconf plugin generates a line diff against the running config and sends only missing lines |
| Verify written natively (`until` retries, `from_json`, `assert`) | Same checks as `src/verify.py`, idiomatic Ansible |

`network_cli` with `ansible_network_os: frr.frr.frr` works over our
SSH-into-vtysh login with no changes to the routers.

## Results

| Test | Result |
|---|---|
| Ansible verify on the Python-built lab | All 4 routers pass |
| `--check --diff` on the already-configured lab | `ok`, `changed=0` on every router (nested BGP blocks diff cleanly) |
| **Bare lab → provisioned + verified by Ansible** | exit 0, `changed=1` per router; then **Python verify 54/54 and compliance 12/12, in sync**, so both toolchains agree |
| Second Ansible run | `changed=0` on all 4 (idempotent) |
| r1–r4 eBGP link shut | r1 and r4 fail: `bgp session 10.0.14.2 (r4): Active` / `10.0.14.1 (r1): Active` |
| `ip ospf cost 100` added by hand on r1 | `--check --diff` reports **`ok`, no change**. The drift is invisible to Ansible (see below) |
| Wrong password | `Authentication failed`, fails in 4 s (after the fix below) |

## Python vs Ansible

Timings on this lab (4 routers, WSL2, same run of the network):

| | Python | Ansible |
|---|---|---|
| Bare lab → configured + verified | **19.5 s** | 39.3 s |
| Re-run, nothing to change (push + verify) | **2.4 s** | 23.0 s |
| Dry run (`push --dry-run` / `--check --diff`) | **1.0 s** | 21.9 s |
| Verify only | **1.4 s** | 13.7 s |

| | Python | Ansible |
|---|---|---|
| Code (non-blank, non-comment lines) | provision 553, verify 260 | provision 73 + verify 98 + plugins 65 (plus the reused Python logic) |
| Shared template | `templates/frr.conf.j2` | same file, byte-identical output |
| Change model | merge by default, **`--replace`** removes extra lines | **merge only**: the FRR cliconf reports `supports_replace: False`, so it can never remove config |
| Drift detection | missing **and** extra lines (`compliance`) | missing lines only; extra lines are invisible to `--check` |
| Rollback | `compliance --rollback` | not available with this cliconf |
| Verify failures | reports **every** failing check, per device | stops a host at its first failed task; later checks don't run for that host |
| Output | compact per-device summary + JSON for the report | task-by-task output; recap per host |
| Parallelism | thread per device | `forks = 10` |
| Learning curve / handover | needs Python skills to change | readable YAML; most network teams already know it |
| Ecosystem | anything Python can do (custom parsers, tests) | huge module library; vendor collections for most platforms |

**Verdict:** for this lab, Python is ~2–15× faster and can do things the FRR
Ansible collection can't (replace, extra-line drift, rollback). Ansible gets a
working, readable provision + verify in ~240 lines by leaning on a collection
and on Python plugins for the data logic. In practice they combine well, as
here: **Python for the data model, validation and diffing; Ansible as the
familiar run/orchestration layer.** On a platform with a full resource-module
collection (e.g. Cisco IOS, Arista EOS), Ansible would also get `replaced` and
`overridden` states and the gap would narrow.

Ansible's speed cost is mostly per-task overhead: every `cli_command` is a
separate task round-trip through the persistent connection, and verify has
~12 tasks per host versus Python's 5 commands in one SSH session.

## Problems hit

- **The automation locked itself out of r1.** A wrong-password run of
  `verify.yml` took **144 s** and left r1 refusing *all* SSH from the host
  (`Error reading SSH protocol banner`) until **~244 s** after it started.
  Cause: the verify role's "wait for convergence" tasks retry with `until`
  and `failed_when: false`, so a failed login looked like "not converged yet"
  and was retried 12 times. Each failure added OpenSSH's PerSourcePenalties
  (`authfail:5`, `max:600`; confirmed with `sshd -T`), so sshd penalised the
  automation host. Python's `verify --wait` had the same flaw.
  **Fix:** the Ansible role now starts with a no-retry login check, and Python's
  `--wait` stops retrying once any device is unreachable. Afterwards: Ansible
  fails in 4 s, Python in 1 s, and a good login works 2 s later.
  Lesson: **only retry what can get better by waiting** (convergence), never
  authentication.
- **`--check` couldn't find the rendered config.** In check mode the
  `template` task doesn't write its file, so the next task's file lookup
  failed. The render task now has `check_mode: false` (it only writes a local
  file under `output/`).
- **Garbled one-character warnings.** `cli_config` printed lines like
  `[WARNING]: T`, `[WARNING]: o`. That's a bug in ansible.netcommon 8.8.0's
  `cli_config` (line 479 sets `result["warnings"]` to a string, not a list),
  so Ansible iterates it character by character and removes duplicates. The text is
  an idempotency reminder that doesn't apply here (reruns report `changed=0`).
  Left as is rather than patching a downloaded collection.
