# Step 2: OSPF configured by hand

All four routers in OSPF area 0, configured interactively with vtysh, then saved.
The captured configs now live in `lab/manual-ospf/rX.conf` (moved in step 3,
where they became the reference the Python pipeline must reproduce). All
output below was captured from the lab.

## Design

| Choice | Why |
|---|---|
| Router ID = loopback (10.255.0.X) | Stable and predictable; doesn't depend on interface order |
| `ip ospf area 0` on the interface | Explicit per-interface enablement instead of `network` statements |
| `ip ospf network point-to-point` on the /30 links | No DR/BDR election on two-router segments, faster adjacency |
| `ip ospf passive` on host-facing eth3 (r1, r3) | Advertise the LAN, but never send hellos to hosts |
| eth0 (management) not in OSPF | Keeps the Containerlab mgmt network (172.20.20.0/24) out of routing |

Commands entered on r1 (r2–r4 are the same, with their own router ID and interfaces):

```
configure terminal
router ospf
 ospf router-id 10.255.0.1
interface lo
 ip ospf area 0
interface eth1
 ip ospf area 0
 ip ospf network point-to-point
interface eth2
 ip ospf area 0
 ip ospf network point-to-point
interface eth3
 ip ospf area 0
 ip ospf passive
```

## Results

**Adjacencies:** 8/8 Full (2 per router). r1:

```
Neighbor ID     Pri State           Up Time         Dead Time Address         Interface
10.255.0.2        1 Full/-          10.377s           39.949s 10.0.12.2       eth1:10.0.12.1
10.255.0.4        1 Full/-          10.373s           30.577s 10.0.14.2       eth2:10.0.14.1
```

**Routes:** each router learns every remote prefix (10 in total: 4 links,
4 loopbacks, 2 LANs). OSPF routes installed: r1 6, r2 7, r3 6, r4 7. r1 has
two equal-cost paths (ECMP) to the far corner of the ring:

```
O>* 10.255.0.3/32 [110/20] via 10.0.12.2, eth1, weight 1
  *                        via 10.0.14.2, eth2, weight 1
O>* 192.168.2.0/24 [110/30] via 10.0.12.2, eth1, weight 1
  *                         via 10.0.14.2, eth2, weight 1
```

**End to end:** h1 → h2 3/3 pings, 0% loss (unreachable before OSPF).

```
traceroute to 192.168.2.10
 1  192.168.1.1     r1
 2  10.0.14.2       r4
 3  10.0.23.2       r3 (replies from its r2-facing address: r3 also load-balances the return path)
 4  192.168.2.10    h2
```

**Failover:** shut r1 eth2 (r1–r4 link) during a 60-packet ping at 0.2 s intervals:
**60/60 received, 0% loss**. Traffic moved to r1 → r2 → r3. After `no shutdown`
both ECMP paths came back.

This is the best case: an administrative shutdown takes the veth down on both
sides at once, and the backup path was already installed via ECMP. A silent
failure (link stays up, neighbour stops responding) would take up to the
40 s OSPF dead interval to detect. BFD would cut that to sub-second.

**Reproducibility:** after saving, the lab was destroyed and redeployed from
`lab/configs/`. All 8 adjacencies were Full within 15 s of deploy finishing,
and h1 → h2 had 0% loss, with no manual steps.

## Problem hit: saved config became unreadable

`write memory` printed `Error renaming /etc/frr/frr.conf to /etc/frr/frr.conf.sav:
Resource busy`. That's harmless: a single bind-mounted file can't be renamed, so
FRR skips the backup copy and writes in place. But FRR also changes the file to
its own user (uid 101) with mode 600, so on the host it was owned by `dhcpcd`
and git could not read it.

First fix: a `make lab-save` target that ran `write memory` and then, inside
each container, gave the file back to the host user.

Replaced in step 3: once Python saved over SSH, it couldn't fix ownership.
Now the repo file is mounted read-only at `/etc/frr/startup.conf` and copied
to the container's own `frr.conf` at start, so `write memory` never touches
the repo. Saving configs into git is done by the backup step instead.
