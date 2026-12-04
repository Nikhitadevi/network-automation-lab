# Step 9: Unit tests and CI

```
make test    # 76 tests, ~2 s, no lab needed
make lint    # ruff
```

## Tests run against recorded router output

`tests/fixtures/` holds output **captured from the lab**, not hand-written
mocks:

| Fixture | Captured from |
|---|---|
| `r1_healthy/` | r1 in steady state: OSPF/BGP JSON (5 commands) + running config |
| `r1_ebgp_link_down/` | r1 with eth2 (eBGP link to r4) shut |
| `motd.txt` | `show motd` with the legal banner |
| `r1_bare_running_config.txt` | a freshly deployed, hostname-only router |

So the parsers are tested on exactly what FRR 10.6.2 prints, including its
quirks (e.g. OSPF listing connected networks that it doesn't install).

| File | Tests | What it proves |
|---|---|---|
| `test_inventory.py` | 14 | The real YAML loads; 13 kinds of bad input are rejected with a specific message (duplicate IP, non-/32 loopback, one-sided BGP session, eBGP peers without a shared subnet, AS prefix not attached, missing file, invalid YAML, ...) |
| `test_generate.py` | 7 | **Golden test:** the template reproduces r1's captured running config line for line; BGP neighbours, iBGP vs eBGP settings and policy derived correctly; a missing variable is an error, not an empty string |
| `test_config.py` | 10 | Three-level parsing; a bare router gets every line in the right context (address-family closed, empty route-map exited); drift removal for interface lines, rogue interfaces, whole route-maps and address-family lines; the step-7 migration |
| `test_compliance.py` | 20 | The healthy router passes all 12 rules; **each rule catches its own violation** (11 cases); banner via command output; bad rule files are rejected |
| `test_verify.py` | 11 | Expected state for the whole lab is 54 checks; parsers on real JSON; healthy r1 passes 13/13; **with the eBGP link down only the session fails**, and the route to AS 65002 is still installed via r2 |
| `test_backup.py` | 8 | Banner removal; four secret formats redacted (including the step-5 MD5-key bug); incomplete backups skipped; diffs |
| `test_push.py` | 6 | `push_device` against a **fake router** that keeps a running config and applies commands: bare → configured, second push sends nothing, dry run sends nothing, merge reports drift but `--replace` removes it, rejected command fails the device, config that doesn't stick fails loudly |

## CI (`.github/workflows/`)

| Workflow | Trigger | Steps |
|---|---|---|
| `ci.yml` | every push and PR | ruff → pytest → validate inventory and render all configs → install pinned Ansible collections → `ansible-playbook --syntax-check` |
| `lab.yml` | manual (`workflow_dispatch`) | install Containerlab 0.83.0 → throwaway masked password → deploy the lab → `make push` (push + verify) → compliance → idempotency check (fails if a `--replace` dry run would change anything) → Ansible verify → backup → upload `output/`, `backups/`, `logs/` → destroy the lab |

**Status:** every `ci.yml` step was run locally and passes (ruff clean,
76/76 tests, 4 configs rendered, syntax check exit 0). The idempotency step's
script was tested against the lab both ways: it passes in sync and fails with
drift present. **Neither workflow has run on GitHub yet**; that needs the repo
pushed. `lab.yml` in particular is untested on a GitHub runner (e.g. the
Containerlab installer's `-v` version flag and running `containerlab` under
`sudo` there).

**Update, after pushing:** `ci.yml` has passed on every push since the first
one. `lab.yml` was run manually once
([run 47397994311](https://github.com/Nikhitadevi/network-automation-lab/actions/runs/47397994311))
and **every step passed in 96 s**, including the Containerlab install (4 s),
deploy (14 s), `make push` with verify (27 s), compliance, the idempotency
check and the Ansible verify (28 s). These steps exit non-zero on any failed
check, rule or drift, so passing means verify 54/54, all 12 rules on all 4
routers in sync, and nothing left to change. The uploaded `lab-results` artifact
(21 KB) needs a GitHub login to download, so its contents weren't read here.

## Problems hit

- **`clean_config` stripped indentation from the first line.** The
  redaction tests with indented lines (`" neighbor ... password X"`) failed:
  `.strip()` also removed the first line's leading spaces. Real backups
  start with `!`, so no saved backup was affected (re-checked against every
  committed backup); fixed to trim only blank lines.
- **ruff treated `ansible` as a first-party package** because the repo has
  an `ansible/` folder, and split the inventory plugin's imports oddly. Fixed
  with `known-third-party = ["ansible"]`.
- **The first draft of the CI idempotency check could never fail.** It searched
  `push` output piped through `tee`, but the tools log to stderr, so the log
  was always empty. Caught before committing; it now pipes stderr and checks for
  `would-change`.
- ruff's other findings were modernisations (`datetime.UTC`, unquoted
  return annotations) plus 3 long lines. `ruff format` would reformat 14
  files; CI enforces lint, not formatting, to avoid style-only churn.
