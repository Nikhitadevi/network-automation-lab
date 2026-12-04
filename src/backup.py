"""Back up running configs into dated folders, commit them to git, and diff backups.

  python -m src.backup run [--commit] [--devices r1 r2]   save backups/<UTC timestamp>/rX.conf
  python -m src.backup list                               list saved backups
  python -m src.backup diff [OLD] [NEW] [--devices r1]    diff two backups (default: last two)

Each backup folder also gets a manifest.json with a SHA-256 per device.
--commit commits only that folder, and only if every device was backed up.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import logging
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from src.common import ROOT, InventoryError, load_devices, setup_logging
from src.connect import TRANSPORTS, DeviceError, open_session

log = logging.getLogger(__name__)

BACKUP_DIR = ROOT / "backups"
TIMESTAMP_FORMAT = "%Y-%m-%d_%H%M%SZ"

# vtysh banner lines, not configuration
_BANNER = ("Building configuration", "Current configuration")
# Never commit secrets, should a config ever contain one. The keyword can be
# anywhere in the line ("neighbor 10.0.0.1 password X", "ip ospf message-digest-key 1 md5 X");
# everything after it is redacted.
_SECRET = re.compile(r"^(.*?\S*(?:password|secret|key)\S*\s+)\S.*$", re.IGNORECASE)


def clean_config(output: str) -> str:
    """Drop vtysh banner lines and redact anything that looks like a secret."""
    lines = []
    for line in output.splitlines():
        if line.startswith(_BANNER):
            continue
        lines.append(_SECRET.sub(r"\1<redacted>", line.rstrip()))
    return "\n".join(lines).strip("\n") + "\n"  # trim blank lines only, keep indentation


def fetch_config(name: str, device: dict, transport: str) -> tuple[str, str | None, str]:
    """Return (name, config or None, error)."""
    try:
        with open_session(name, device, transport) as session:
            return name, clean_config(session.send_command("show running-config")), ""
    except DeviceError as e:
        return name, None, str(e)


def list_backups(complete_only: bool = True) -> list[Path]:
    """Backup folders, oldest first. Incomplete ones (a device failed) are skipped by default."""
    if not BACKUP_DIR.is_dir():
        return []
    found = []
    for path in sorted(BACKUP_DIR.iterdir()):
        manifest = path / "manifest.json"
        if manifest.exists() and (not complete_only or json.loads(manifest.read_text()).get("complete", True)):
            found.append(path)
    return found


def git_commit(path: Path, message: str) -> None:
    """Commit just `path`, leaving anything else staged in the repo alone."""
    rel = str(path.relative_to(ROOT))
    for args in (["add", "--", rel], ["commit", "-q", "-m", message, "--", rel]):
        result = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()}")


def cmd_run(args, devices: dict[str, dict]) -> int:
    names = args.devices or list(devices)
    backups = list_backups()
    previous = backups[-1] if backups else None

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        results = list(pool.map(lambda n: fetch_config(n, devices[n], args.transport), names))

    stamp = datetime.now(UTC).strftime(TIMESTAMP_FORMAT)
    folder = BACKUP_DIR / stamp
    folder.mkdir(parents=True)
    manifest = {"timestamp": stamp, "transport": args.transport, "devices": {}}
    failed = []
    for name, config, error in results:
        if config is None:
            log.error("%s: backup failed: %s", name, error)
            failed.append(name)
            continue
        (folder / f"{name}.conf").write_text(config)
        digest = hashlib.sha256(config.encode()).hexdigest()
        manifest["devices"][name] = {"sha256": digest, "lines": len(config.splitlines())}
        old = previous / f"{name}.conf" if previous else None
        changed = "new" if not (old and old.exists()) else (
            "unchanged" if old.read_text() == config else "CHANGED")
        log.info("%s: %d lines, sha256 %s..., %s since previous backup",
                 name, len(config.splitlines()), digest[:12], changed)
    manifest["complete"] = not failed
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    log.info("Saved %s (%d/%d devices)", folder.relative_to(ROOT), len(names) - len(failed), len(names))

    if failed:
        log.error("Backup incomplete (failed: %s); not committing", ", ".join(failed))
        return 1
    if args.commit:
        try:
            git_commit(folder, f"backup: {stamp} ({len(names)} devices)")
        except (RuntimeError, OSError) as e:
            log.error("%s", e)
            return 1
        log.info("Committed %s to git", folder.relative_to(ROOT))
    return 0


def cmd_list(args) -> int:
    backups = list_backups(complete_only=False)
    if not backups:
        log.info("No backups yet in %s", BACKUP_DIR.relative_to(ROOT))
    for path in backups:
        manifest = json.loads((path / "manifest.json").read_text())
        note = "" if manifest.get("complete", True) else "  (incomplete)"
        log.info("%s  %s%s", path.name, ", ".join(sorted(manifest["devices"])), note)
    return 0


def diff_backups(old: Path, new: Path, names: list[str] | None = None) -> dict[str, list[str]]:
    """{device: unified diff lines} for devices in either backup; [] means identical."""
    devices = names or sorted({p.stem for p in old.glob("*.conf")} | {p.stem for p in new.glob("*.conf")})
    diffs = {}
    for name in devices:
        a, b = old / f"{name}.conf", new / f"{name}.conf"
        a_lines = a.read_text().splitlines() if a.exists() else []
        b_lines = b.read_text().splitlines() if b.exists() else []
        diffs[name] = list(difflib.unified_diff(
            a_lines, b_lines, fromfile=f"{old.name}/{name}.conf", tofile=f"{new.name}/{name}.conf",
            lineterm=""))
    return diffs


def _resolve(name: str) -> Path:
    path = BACKUP_DIR / name
    if not (path / "manifest.json").exists():
        raise ValueError(f"no backup named {name} (see: python -m src.backup list)")
    return path


def cmd_diff(args) -> int:
    backups = list_backups()
    try:
        if args.old and args.new:
            old, new = _resolve(args.old), _resolve(args.new)
        elif args.old:
            old, new = _resolve(args.old), backups[-1]
        elif len(backups) >= 2:
            old, new = backups[-2], backups[-1]
        else:
            raise ValueError("need at least two backups to diff")
    except ValueError as e:
        log.error("%s", e)
        return 1

    log.info("Comparing %s -> %s", old.name, new.name)
    for name, lines in diff_backups(old, new, args.devices).items():
        if lines:
            print("\n".join(lines))
        else:
            log.info("%s: no changes", name)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="back up running configs")
    run.add_argument("--commit", action="store_true", help="commit the backup folder to git")
    run.add_argument("--devices", nargs="+", metavar="NAME")
    run.add_argument("--transport", choices=sorted(TRANSPORTS), default="ssh")

    sub.add_parser("list", help="list backups")

    diff = sub.add_parser("diff", help="diff two backups (default: the last two)")
    diff.add_argument("old", nargs="?")
    diff.add_argument("new", nargs="?")
    diff.add_argument("--devices", nargs="+", metavar="NAME")

    args = parser.parse_args(argv)
    setup_logging(args.verbose)

    if args.command == "list":
        return cmd_list(args)
    if args.command == "diff":
        return cmd_diff(args)

    try:
        devices = load_devices()
    except InventoryError as e:
        log.error("Invalid inventory: %s", e)
        return 1
    unknown = [n for n in (args.devices or []) if n not in devices]
    if unknown:
        log.error("Not in devices.yml: %s", ", ".join(unknown))
        return 1
    return cmd_run(args, devices)


if __name__ == "__main__":
    sys.exit(main())
