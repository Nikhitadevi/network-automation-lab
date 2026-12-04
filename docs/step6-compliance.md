# Step 6: Compliance, drift detection and rollback

`src/compliance.py` answers two questions per router, and `--rollback` fixes
the second one. All results below were produced on the lab.

| Question | Source of truth | Catches |
|---|---|---|
| **Does it follow policy?** | `inventory/compliance_rules.yml` | Rules that hold on every router, whatever its addressing |
| **Does it match the intent?** (drift) | config rendered from `desired_state.yml` | Any line missing from the device, or on it but not in the YAML |

```
make compliance    # rules + drift, exit 1 if anything fails
make rollback      # compliance --rollback, then verify --wait 60
```

## Rules (9, in YAML)

| Rule | Type | Checks |
|---|---|---|
| integrated-config | required | `service integrated-vtysh-config` |
| ip-forwarding | forbidden | no `no ip forwarding` |
| ospf-router-id | block_required | `router ospf` has an explicit `ospf router-id` |
| core-links-p2p | block_required + when | interfaces described `to-rX` use OSPF point-to-point |
| host-ports-passive | block_required + when | interfaces described `to-hX` are OSPF passive |
| interfaces-described | block_required + when | every data interface with an IP has a description |
| no-shutdown-links | block_forbidden | no data interface is `shutdown` |
| no-unexpected-interfaces | interfaces_in_inventory | only interfaces from `desired_state.yml` (plus `lo`) |
| login-banner | command_output | `show motd` contains "Authorized access only" |

Adding a rule means adding YAML, not code. Rules are validated on load
(unique ids, known types, required fields, regexes compile). `evaluate_rule`
is a pure function, so step 9 can test it with saved configs.

## Drift and rollback

Drift reuses the block parser from the push (`src/config.py`):
- **missing**: commands the device needs (what `make push` would send)
- **extra**: lines on the device that aren't in the YAML. Push never removes
  these, by design.

Rollback sends `removal_commands` (each extra line negated inside its block),
then the missing commands, then `write memory`, then re-reads the config.
If anything is still off, it fails loudly.
Two FRR details it handles:
- `no description <text>` is rejected; it sends `no description`.
- Physical interfaces can't be deleted, so their config is cleared line by line.

## Results

**Baseline: 8/9 on every router.** `login-banner` failed: `show motd` was
FRR's default copyright text, and the SSH login also showed Alpine's
"Welcome to Alpine!" message.

**Fix:** the banner goes in `lab/configs/vtysh.conf`
(`banner motd line Authorized access only...`), and the image empties
`/etc/motd`. After a redeploy and `make push`: **9/9 rules on all 4 routers,
all in sync** (36/36 rule checks), on both SSH and docker transports.

**Drift test: five hand changes across four routers:**

| Router | Hand change | Rule result | Drift |
|---|---|---|---|
| r1 | `ip ospf cost 100` on eth1 | 9/9 pass | 1 extra line |
| r2 | `shutdown` on eth2 | **no-shutdown-links FAIL** | 1 extra line |
| r3 | eth1 description → `temp`, `no ip ospf passive` on eth3 | **host-ports-passive FAIL** | 1 extra, 2 missing |
| r4 | new `interface eth9` with `10.99.99.1/24` | **no-unexpected-interfaces FAIL** | 3 extra lines |

Compliance: 0/4 devices compliant and in sync, exit 1. Two of these changes
were invisible to the other tools: r1's cost change and r4's rogue interface
both left verify's reachability checks green. Only drift detection caught them.

**Rollback** (`--rollback`): 19 commands in total (r1 3, r2 3, r3 9, r4 4), e.g. for r4:

```
interface eth9
no description
no ip address 10.99.99.1/24
exit
```

Afterwards: **4/4 compliant and in sync**, exit 0; r4 had no eth9 config
left; verify `--wait` passed 34/34 after 11.7 s (the r2–r3 adjacency
re-forming after `no shutdown`).

## Problems hit

- **FRR's banner isn't routing config.** `banner motd line` typed in
  `configure terminal` is accepted but never appears in `show running-config`.
  It's a vtysh setting that lasts only for that vtysh session. It has to live in
  `vtysh.conf`, so it's checked with a `command_output` rule (`show motd`)
  rather than a config-line rule.
- **Netmiko swallowed the banner.** FRR prints the motd without a trailing
  newline, so over SSH the output was `Authorized access only...r1#` on one
  line, and Netmiko stripped that whole line as the prompt, returning `''`.
  `docker exec` (no prompt) showed it fine. Fixed by reading `command_output`
  rules with `strip_prompt=False`.
- **vtysh stops at the first rejected command.** While testing negation syntax,
  `no description x` failed and the commands after it didn't run, leaving
  r1 eth1 with a test description until it was fixed by hand. That's why
  rollback re-reads the config afterwards instead of trusting that every
  command applied.
