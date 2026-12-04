"""Push the desired state to the routers, then save it.

For each router: render the desired config, read the running config,
send only the missing commands, `write memory`, and re-read to confirm
nothing is still missing. Routers are handled in parallel.

This is a merge push: it adds and changes config but never removes it.
Lines on the router that are not in the desired state are reported as drift
(removal is the job of compliance/rollback).

Usage: python -m src.push [--dry-run] [--devices r1 r2] [--transport ssh|docker] [-v]
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from src.common import InventoryError, load_desired_state, load_devices, setup_logging
from src.config import extra_lines, missing_commands, unified_diff
from src.connect import TRANSPORTS, DeviceError, open_session
from src.generate import render

log = logging.getLogger(__name__)


@dataclass
class PushResult:
    name: str
    status: str  # unchanged | would-change | changed | failed
    commands: list[str] = field(default_factory=list)
    extras: list[str] = field(default_factory=list)
    error: str = ""


def push_device(name: str, device: dict, candidate: str, dry_run: bool, transport: str) -> PushResult:
    try:
        with open_session(name, device, transport) as session:
            running = session.send_command("show running-config")
            commands = missing_commands(running, candidate)
            extras = extra_lines(running, candidate)
            for line in extras:
                log.warning("%s: on device but not in desired state: %s", name, line)

            if not commands:
                log.info("%s: already matches desired state", name)
                return PushResult(name, "unchanged", extras=extras)

            if dry_run:
                log.info("%s: would send %d commands\n%s", name, len(commands),
                         "\n".join(unified_diff(running, candidate, name)))
                return PushResult(name, "would-change", commands, extras)

            log.info("%s: sending %d commands", name, len(commands))
            session.send_config(commands)
            session.save()

            still_missing = missing_commands(session.send_command("show running-config"), candidate)
            if still_missing:
                raise DeviceError(f"{name}: config did not apply, still missing: {still_missing}")
            log.info("%s: pushed and saved", name)
            return PushResult(name, "changed", commands, extras)
    except DeviceError as e:
        log.error("%s", e)
        return PushResult(name, "failed", error=str(e))
    except Exception as e:  # one broken device must not take down the whole run
        log.exception("%s: unexpected error", name)
        return PushResult(name, "failed", error=f"{type(e).__name__}: {e}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="show changes, do not push")
    parser.add_argument("--devices", nargs="+", metavar="NAME", help="limit to these routers")
    parser.add_argument("--transport", choices=sorted(TRANSPORTS), default="ssh")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    setup_logging(args.verbose)

    try:
        desired = load_desired_state()
        devices = load_devices()
    except InventoryError as e:
        log.error("Invalid inventory: %s", e)
        return 1

    names = args.devices or list(desired)
    unknown = [n for n in names if n not in desired or n not in devices]
    if unknown:
        log.error("Not in both desired_state.yml and devices.yml: %s", ", ".join(unknown))
        return 1

    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = [
            pool.submit(push_device, n, devices[n], render(n, desired[n]), args.dry_run, args.transport)
            for n in names
        ]
        results = [f.result() for f in futures]

    log.info("%-6s %-13s %8s %7s", "device", "status", "commands", "drift")
    for r in results:
        log.info("%-6s %-13s %8d %7d", r.name, r.status, len(r.commands), len(r.extras))
    failed = [r.name for r in results if r.status == "failed"]
    log.info("%d devices in %.1fs, %d failed", len(results), time.monotonic() - start, len(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
