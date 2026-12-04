# Step 7: BGP between two autonomous systems

The ring was split into two ASes and migrated **live** through the same
pipeline: YAML → template → push → verify → compliance → backup. All results
below were produced on the lab.

## Design

| | AS 65001 | AS 65002 |
|---|---|---|
| Routers | r1, r2 | r3, r4 |
| IGP | OSPF on r1–r2 + loopbacks + h1 LAN (passive) | OSPF on r3–r4 + loopbacks + h2 LAN (passive) |
| Announces | 10.255.0.1/32, 10.255.0.2/32, 192.168.1.0/24 | 10.255.0.3/32, 10.255.0.4/32, 192.168.2.0/24 |

- **eBGP** on the two inter-AS links (r2–r3, r4–r1), peering on link addresses.
  These links left OSPF: no IGP adjacency crosses an AS boundary.
- **iBGP** inside each AS between loopbacks (`update-source lo`), with
  `next-hop-self` so eBGP-learned next hops resolve through OSPF.
- **Policy on every eBGP session:** `EBGP-OUT` announces only the AS's own
  prefixes, so neither AS can carry traffic for the other. `EBGP-IN` rejects our own
  prefixes coming back, which protects against hijacks and loops.
- **Every BGP router originates all of its AS's prefixes** (see "Problems hit").

The YAML stays short. Prefixes are listed once per AS, and neighbours are
given by name:

```yaml
autonomous_systems:
  65001: {networks: [10.255.0.1/32, 10.255.0.2/32, 192.168.1.0/24]}
routers:
  r1:
    bgp: {asn: 65001, neighbors: [{peer: r2}, {peer: r4}]}
```

`src/generate.py` works out each neighbour's address (loopback for iBGP,
the shared-link address for eBGP), its remote AS, and the prefix list. Validation
rejects one-sided sessions, eBGP peers with no shared subnet, bad ASNs, and
AS prefixes that no router in that AS is attached to.

## Code changes

| Change | Why |
|---|---|
| `src/config.py` parses **nested** blocks into paths, e.g. `("router bgp 65001", "address-family ipv4 unicast", "network ...")` | BGP config is three levels deep; the old two-level parser would have flattened `address-family` |
| Command generation enters/exits contexts per path (`exit-address-family`, `exit`) and treats `route-map ...` as a context even when empty | Each line is sent inside the right context, and an empty `route-map X permit 20` doesn't swallow the next command |
| `push --replace` (`make push-replace`) | Migration *removes* OSPF from the inter-AS links; merge push never removes |
| verify: BGP sessions Established, every announced prefix has a best path, other-AS prefixes installed via BGP; OSPF checks per OSPF domain | Same "derive expectations from the YAML" approach |
| compliance: `ebgp-links-no-ospf`, `bgp-router-id`, `ebgp-policy` (new `ebgp_policy` rule type) | 12 rules total |
| Template section order now matches FRR's `show running-config` | Rendered config equals running config line for line, so dry-run diffs are clean |

## Results

**Live migration** (single-area OSPF → 2 ASes), after a pre-migration backup:

| | |
|---|---|
| `push --replace --dry-run` | r1, r3: 33 commands; r2, r4: 32; drift 3 lines each (the inter-AS links' OSPF lines and descriptions) |
| `push --replace` | 134 commands to 4 routers in 1.2 s, 0 drift afterwards |
| BGP sessions | 8/8 Established within 3 s |
| Fix for AS-wide origination (see below) | 5–6 commands per router; sessions stayed up |

**Steady state:** verify **54/54** (per router: OSPF adjacency, in-AS OSPF
routes, 2 BGP sessions, 6 prefixes with a best path, 3 remote prefixes in the
FIB); compliance **12/12 rules on all 4 routers, in sync**; h1 → h2 0% loss.

Traffic is **asymmetric**, which is expected:

```
h1 -> h2:  r1 -> r4 -> r3      (AS 65001 exits via its own eBGP link r1-r4)
h2 -> h1:  r3 -> r2 -> r1      (AS 65002 exits via its own eBGP link r3-r2)
```

Each AS prefers its directly attached eBGP path over the iBGP one (eBGP is
preferred over iBGP in best-path selection). This is "hot-potato" routing.

**Failover:**

| Failure | Ping loss | What happened | Verify while degraded |
|---|---|---|---|
| r1–r4 link shut | **0/75** (0.2 s interval) | r1 switched to the iBGP path via r2 → r3 | 52/54: only the r1–r4 session (Active on both ends); every prefix still reachable |
| r2–r3 link shut | **1/50** (2%) | r3 moved h2's return traffic from its own eBGP exit to r4 → r1; r2 reached r3's loopback via iBGP through r1 | 52/54: only the r2–r3 session |

**Fresh deploy from YAML:** bare lab → **verified OSPF + BGP network in
19.5 s** (push 1.3 s, then OSPF and BGP convergence); compliance 4/4; a
`--replace` dry run afterwards found 0 changes.

**Backup diff** of r2 before and after the migration (`backups/2026-12-04_171638Z` →
`2026-12-04_172103Z`) shows the full change: eth2 description, OSPF removed
from eth2, plus `router bgp 65001`, the prefix list and both route-maps.

## Problems hit

- **Peer loopbacks were "inaccessible" over iBGP.** At first each router announced
  only its own prefixes. r1 then showed r2's loopback as
  `10.255.0.2 (inaccessible, import-check enabled) ... invalid`: FRR won't use
  a route whose next hop is the prefix itself. The consequence was real: r4
  had no valid path to r3's loopback, so it never sent it to r1, and AS 65001
  depended on the r2–r3 link alone to reach 10.255.0.3. **Fix:** prefixes moved
  to an AS-level list, and every BGP router originates all of them (each
  knows them via OSPF, so FRR's import-check passes). Afterwards r1 had two
  valid paths to every AS 65002 prefix, which is what made the r2–r3 failover
  above work.
- **eBGP sessions showed 0 prefixes for the first ~2 s** after coming up.
  That was just timing, not policy: re-checked a few seconds later they had 2–3
  each. It's why `make push` runs verify with `--wait`.
- **Messy first draft of the `ebgp_policy` rule** (an unreadable nested
  comprehension and a stray function). Rewritten before running.
