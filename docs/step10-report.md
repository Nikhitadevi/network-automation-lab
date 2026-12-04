# Step 10: Network report (HTML + Markdown)

```
make report      # -> output/report/report.html, report.md, report.json
```

`src/report.py` collects everything **live, in one SSH session per router**
(the 5 verify commands plus `show interface brief json`,
`show ip route summary json`, `show version`, `show running-config` and
`show motd`). It then judges the output with the **same pure functions**
`make verify` and `make compliance` use (`verify.evaluate`,
`compliance.evaluate_rules`, the config diff), so the report can't disagree
with those tools.

Per router it shows: interfaces (status, IPv4, description), routes by
protocol (in RIB vs installed), the OSPF neighbour table, the BGP peer table
(state, uptime, prefixes received/sent), verification and compliance results
with any failures spelled out, and drift from `desired_state.yml`.

| Output | For |
|---|---|
| `report.html` | Opening in a browser: self-contained (inline CSS, no scripts or CDN), light and dark mode, works at phone width |
| `report.md` | Reading on GitHub, pasting into a ticket |
| `report.json` | Feeding another tool |

## Sample reports (generated on the lab)

| | Summary | Files |
|---|---|---|
| Healthy | 4/4 healthy · verify 54/54 · rules 48/48 · 4/4 in sync · collected in 1.3 s | [healthy.md](sample-report/healthy.md) · [healthy.html](sample-report/healthy.html) |
| Degraded: r1–r4 eBGP link shut + `no ip ospf passive` on r3 eth3 | 1/4 healthy · verify 52/54 · rules 46/48 · 2/4 in sync · collected in 1.2 s | [degraded.md](sample-report/degraded.md) · [degraded.html](sample-report/degraded.html) |

The degraded report lists exactly the injected faults:

```
r1: bgp session 10.0.14.2 (r4): Active, 0 prefixes received
r1: rule no-shutdown-links: found in: interface eth2
r1: on device, not in YAML: interface eth2 > shutdown
r3: rule host-ports-passive: missing in: interface eth3
r3: missing from device: interface eth3 > ip ospf passive
r4: bgp session 10.0.14.1 (r1): Active, 0 prefixes received
```

r2 stays healthy: every prefix is still reachable via the redundant paths
designed in step 7. The lab was restored afterwards with
`compliance --rollback` and `no shutdown`; verify 54/54.

The HTML was checked in the browser at desktop width and at 375 px (phone):
the page has no sideways scroll (`scrollWidth` = viewport width), and wide
tables scroll inside their own box.

## Tests

`tests/test_report.py` (7 tests) runs the whole collect-and-render path
against a fake session that answers with r1's recorded output: healthy (13/13
checks, 12/12 rules, in sync), degraded (only the eBGP session fails),
unparseable output (reported, not raised), and output safety (HTML is
escaped, so `<script>` in a description can't run; a `|` in a Markdown cell is
escaped so it can't break the table).

## Problems hit

- **Markdown paragraphs ran together.** Jinja's `trim_blocks` removes the
  newline after any line that ends in a block tag (`{% endif %}`), so the
  router's address line and the next heading merged into one paragraph.
  Fixed with doubled blank lines after those lines (commented in the template).
- **Missing lines were listed as raw commands** (`interface eth3` and
  `ip ospf passive` as two items). They're now shown as paths,
  `interface eth3 > ip ospf passive`, the same style as extra lines.
