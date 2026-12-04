# Step 5: Config backups in git

`src/backup.py` saves every router's running config to a dated folder,
commits it, and diffs any two backups. All results below were produced on the lab.

```
make backup        # python -m src.backup run --commit
make backup-list   # python -m src.backup list
make backup-diff   # python -m src.backup diff            (last two complete backups)
python -m src.backup diff 2026-12-04_170343Z 2026-12-04_170401Z --devices r1
```

## Layout

```
backups/
  2026-12-04_170343Z/      UTC timestamp, sorts correctly as text
    r1.conf ... r4.conf    show running-config, vtysh banner lines removed
    manifest.json          sha256 + line count per device, complete: true/false
```

## Design

| Choice | Why |
|---|---|
| One folder per run, all devices | A backup is a point-in-time snapshot of the network, not of one box |
| `git commit -- backups/<stamp>` | Commits only that folder, so it never sweeps up other work in progress |
| Commit only if every device succeeded | A partial snapshot is kept on disk and marked `complete: false`, but never committed, and `diff` skips it by default |
| SHA-256 per device in the manifest | Quick "did anything change?" without reading files; logged as `unchanged` / `CHANGED` vs the previous backup |
| Secret redaction before writing | Any line with `password`, `secret` or `key` has everything after that word replaced by `<redacted>`, so secrets never reach git |
| Diff in Python, not `git diff` | Each backup is a new folder, so the tool lines up the same device across two snapshots |

## Results

**Backup 1** (`3d339b6`): 4/4 devices, committed. r1/r3 37 lines, r2/r4 30 lines.

**A hand change was made on r1**, as an engineer might do outside the
pipeline: `ip ospf cost 100` on eth1 (the link to r2). r1's route to
r2's loopback moved from `metric 10 via eth1` (direct) to `metric 30 via eth2`
(the long way round via r4 and r3).

**Backup 2** (`feb25f1`) flagged it straight away:

```
r1: 38 lines, sha256 f64462dbe4cb..., CHANGED since previous backup
r2: 30 lines, sha256 8a0e6da6d771..., unchanged since previous backup
```

**`make backup-diff`:**

```
--- 2026-12-04_170343Z/r1.conf
+++ 2026-12-04_170401Z/r1.conf
@@ -8,6 +8,7 @@
  description to-r2
  ip address 10.0.12.1/30
  ip ospf area 0
+ ip ospf cost 100
  ip ospf network point-to-point
```

r2, r3, r4: no changes.

**Verify still passed 34/34** with the change in place, because every route still
existed, just on a worse path. Verify checks that the network works; it doesn't
check that it matches the intended config. That gap is what compliance and
drift detection (step 6) are for.

The change was then reverted by hand (`no ip ospf cost`); r1 → r2 went back to
metric 10, direct.

### Failure handling

| Case | Result |
|---|---|
| r4 unreachable (container paused) | r1–r3 saved, r4 `no SSH response`, folder marked incomplete, **not committed**, exit 1 |
| `diff` after that | Still compared the last two *complete* backups |
| Unknown backup name | `no backup named ...`, exit 1 |

### Bug found while testing

The first secret-redaction regex only looked at the first word of a line, so
`ip ospf message-digest-key 1 md5 S3cret` was written out in clear text. It
was fixed to match the keyword anywhere in the line, and re-checked against
`password X`, `neighbor 10.0.23.2 password X`, `enable secret 5 X` and the
MD5 key line. All four are redacted, and the real router configs pass through
unchanged.
