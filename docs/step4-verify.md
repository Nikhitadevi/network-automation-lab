# Step 4: Post-push verification

`src/verify.py` checks the network after every push (`make push` runs it
automatically) and exits non-zero if anything is wrong. All results below
were produced on the lab.

## What it checks

The expected state is **derived from `desired_state.yml`**, not hand-written:

| Check | Derived how | Count |
|---|---|---|
| OSPF neighbour is `Full` on the right interface | Two routers with OSPF (non-passive) interfaces in the same subnet must be neighbours; neighbour ID = its loopback | 8 |
| Route installed in the FIB | Every network another router advertises into OSPF, minus the router's own connected networks | 26 |
| No unexpected neighbours | Any adjacency not derived from the YAML fails | — |

Data comes from FRR's JSON output (`show ip ospf neighbor json`,
`show ip route ospf json`), so there's no screen-scraping. A route only counts if
it is both `selected` and `installed`. Connected networks also show up in the
OSPF table but aren't selected, because the connected route wins.

Parsing (`parse_ospf_neighbors`, `parse_ospf_routes`) and judging (`evaluate`)
are pure functions, so step 9 can unit-test them with saved device output.

Results are saved to `output/verify.json` for the report (step 10).

`--wait N` retries every 5 s for up to N seconds, so verification can run
straight after a push while OSPF converges.

## Results

**Healthy lab:** 34/34 checks in 0.6 s.

```
PASS  r1   neighbors 2/2 Full, routes 6/6 installed
PASS  r2   neighbors 2/2 Full, routes 7/7 installed
PASS  r3   neighbors 2/2 Full, routes 6/6 installed
PASS  r4   neighbors 2/2 Full, routes 7/7 installed
```

**Bare lab → verified network with `make push`: 23.9 s.** The push itself
took 1.0 s. The rest is OSPF converging (10 s hellos, adjacency, SPF). Verify's
retries showed it: 34 failing at 1 s and 6 s, then 27 at 12 s, 1 at 17 s, and
all passing at 22.9 s.

### Injected faults

| Fault | What verify reported | Exit |
|---|---|---|
| Shut r2 eth2 (r2–r3 link) | r2 and r3 each lost that neighbour; r1 and r4 lost route 10.0.23.0/30 (30/34) | 1 |
| Remove `ip ospf area 0` from r3 eth3 | Neighbours all still Full, but r1, r2, r4 lost 192.168.2.0/24 (31/34) | 1 |
| Every router bare (before push) | 0/34, each missing neighbour and route listed | 1 |

The second fault is why routes are checked, not just neighbours: every
adjacency was healthy, yet h2's LAN was unreachable from the rest of the network.

The shutdown also showed up in a `push --dry-run` as drift
(`interface eth2 > shutdown` is on the device but not in the YAML). Push
doesn't remove it; that's for compliance and rollback in step 6.

**Repair:** for the second fault, `make push` sent exactly 3 commands to r3
(`interface eth3` / `ip ospf area 0` / `exit`) and verify passed 34/34. After
`no shutdown` on the first fault, `verify --wait` passed after 11.7 s.
