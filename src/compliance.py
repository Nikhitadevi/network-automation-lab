"""Compliance and drift: check every router against policy rules and the desired state.

  Rules   inventory/compliance_rules.yml: policy that holds on every router
          (required OSPF settings, no shut links, login banner, ...)
  Drift   running config vs the config rendered from desired_state.yml:
          lines missing from the device, and lines on it that shouldn't be

--rollback puts drifted routers back to the desired state: removes the extra
lines, adds the missing ones, saves, and re-checks.

Usage: python -m src.compliance [--rollback] [--devices r1 r2] [--transport ssh|docker] [-v]
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from src.common import (
    INVENTORY_DIR,
    ROOT,
    InventoryError,
    load_desired_state,
    load_devices,
    load_yaml,
    setup_logging,
)
from src.config import extra_lines, missing_commands, parse_blocks, removal_commands
from src.connect import TRANSPORTS, DeviceError, open_session
from src.generate import render

log = logging.getLogger(__name__)

RULES_FILE = INVENTORY_DIR / "compliance_rules.yml"
RESULTS_FILE = ROOT / "output" / "compliance.json"

RULE_FIELDS = {
    "required": {"pattern"},
    "forbidden": {"pattern"},
    "block_required": {"block", "pattern"},
    "block_forbidden": {"block", "pattern"},
    "interfaces_in_inventory": set(),
    "command_output": {"command", "contains"},
    "ebgp_policy": set(),
}
REGEX_FIELDS = ("pattern", "block", "when")


@dataclass
class RuleResult:
    rule: str
    passed: bool
    detail: str = ""


@dataclass
class DeviceReport:
    device: str
    rules: list[RuleResult] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    rolled_back: bool = False
    error: str = ""

    @property
    def compliant(self) -> bool:
        return not self.error and all(r.passed for r in self.rules)

    @property
    def in_sync(self) -> bool:
        return not self.error and not self.missing and not self.extra


# ---- rules -------------------------------------------------------------------------

def load_rules(path: Path = RULES_FILE) -> list[dict]:
    """Load rules, check their fields and compile their regexes."""
    rules = load_yaml(path).get("rules") or []
    if not rules:
        raise InventoryError(f"{path.name}: no rules defined")
    seen = set()
    for rule in rules:
        rid, rtype = rule.get("id"), rule.get("type")
        if not rid or rid in seen:
            raise InventoryError(f"{path.name}: every rule needs a unique id (problem: {rid!r})")
        seen.add(rid)
        if rtype not in RULE_FIELDS:
            raise InventoryError(f"{path.name}: {rid}: unknown type {rtype!r}")
        missing = RULE_FIELDS[rtype] - rule.keys()
        if missing:
            raise InventoryError(f"{path.name}: {rid}: missing {', '.join(sorted(missing))}")
        for key in REGEX_FIELDS:
            if key in rule:
                try:
                    rule[f"_{key}"] = re.compile(rule[key])
                except re.error as e:
                    raise InventoryError(f"{path.name}: {rid}: bad regex in {key}: {e}") from None
    return rules


def _matching_blocks(blocks: dict[str, list[str]], rule: dict) -> dict[str, list[str]]:
    matched = {h: c for h, c in blocks.items() if rule["_block"].search(h)}
    if "_when" in rule:
        matched = {h: c for h, c in matched.items() if any(rule["_when"].search(x) for x in c)}
    return matched


def evaluate_rule(rule: dict, running: str, outputs: dict[str, str], inventory_interfaces: set[str]) -> RuleResult:
    """Judge one rule against one device. Pure function: no device access."""
    rid, rtype = rule["id"], rule["type"]
    blocks = parse_blocks(running)

    if rtype == "required":
        ok = any(rule["_pattern"].search(h) for h in blocks)
        return RuleResult(rid, ok, "" if ok else f"no line matching {rule['pattern']}")

    if rtype == "forbidden":
        hits = [h for h in blocks if rule["_pattern"].search(h)]
        hits += [f"{h} > {c}" for h, cs in blocks.items() for c in cs if rule["_pattern"].search(c)]
        return RuleResult(rid, not hits, "; ".join(hits))

    if rtype == "block_required":
        matched = _matching_blocks(blocks, rule)
        if not matched and "_when" not in rule:
            return RuleResult(rid, False, f"no block matching {rule['block']}")
        bad = [h for h, cs in matched.items() if not any(rule["_pattern"].search(c) for c in cs)]
        return RuleResult(rid, not bad, "missing in: " + ", ".join(bad) if bad else f"{len(matched)} checked")

    if rtype == "block_forbidden":
        bad = [h for h, cs in _matching_blocks(blocks, rule).items() if any(rule["_pattern"].search(c) for c in cs)]
        return RuleResult(rid, not bad, "found in: " + ", ".join(bad) if bad else "")

    if rtype == "interfaces_in_inventory":
        configured = {h.split()[1] for h in blocks if h.startswith("interface ")}
        unexpected = sorted(configured - inventory_interfaces)
        return RuleResult(rid, not unexpected, "unexpected: " + ", ".join(unexpected) if unexpected else "")

    if rtype == "command_output":
        ok = rule["contains"] in outputs.get(rule["command"], "")
        return RuleResult(rid, ok, "" if ok else f"'{rule['contains']}' not in `{rule['command']}` output")

    if rtype == "ebgp_policy":
        return _check_ebgp_policy(rid, blocks)

    raise ValueError(f"unhandled rule type {rtype}")  # load_rules rejects unknown types


def _check_ebgp_policy(rid: str, blocks: dict[str, list[str]]) -> RuleResult:
    """Every eBGP neighbor (remote-as differs from local AS) has a route-map in and out."""
    bgp = next((h for h in blocks if h.startswith("router bgp ")), None)
    if bgp is None:
        return RuleResult(rid, True, "no BGP configured")
    local_as = bgp.split()[2]
    lines = blocks[bgp]
    ebgp_peers = [
        m.group(1) for ln in lines
        if (m := re.fullmatch(r"neighbor (\S+) remote-as (\S+)", ln)) and m.group(2) != local_as
    ]
    problems = []
    for peer in ebgp_peers:
        absent = [d for d in ("in", "out")
                  if not any(re.fullmatch(rf"neighbor {re.escape(peer)} route-map \S+ {d}", ln) for ln in lines)]
        if absent:
            problems.append(f"{peer} ({'/'.join(absent)})")
    if problems:
        return RuleResult(rid, False, "no route-map: " + ", ".join(problems))
    return RuleResult(rid, True, f"{len(ebgp_peers)} eBGP peers checked")


def evaluate_rules(rules: list[dict], running: str, outputs: dict[str, str],
                   inventory_interfaces: set[str]) -> list[RuleResult]:
    return [evaluate_rule(r, running, outputs, inventory_interfaces) for r in rules]


# ---- per device --------------------------------------------------------------------

def check_device(name: str, device: dict, desired: dict[str, dict], rules: list[dict],
                 rollback: bool, transport: str) -> DeviceReport:
    report = DeviceReport(name)
    router = desired[name]
    candidate = render(name, desired)
    inventory_interfaces = set(router["interfaces"]) | {"lo"}
    commands = sorted({r["command"] for r in rules if r["type"] == "command_output"})
    try:
        with open_session(name, device, transport) as session:
            running = session.send_command("show running-config")
            report.missing = missing_commands(running, candidate)
            report.extra = extra_lines(running, candidate)

            if rollback and (report.missing or report.extra):
                fix = removal_commands(running, candidate) + report.missing
                log.info("%s: rolling back %d drifted lines with %d commands",
                         name, len(report.extra) + _count_lines(report.missing), len(fix))
                session.send_config(fix)
                session.save()
                running = session.send_command("show running-config")
                report.missing = missing_commands(running, candidate)
                report.extra = extra_lines(running, candidate)
                report.rolled_back = True
                if report.missing or report.extra:
                    report.error = f"rollback incomplete: missing {report.missing}, extra {report.extra}"

            # Keep the prompt line: output without a trailing newline (FRR's motd)
            # shares that line and would be stripped with it.
            outputs = {c: session.send_command(c, strip_prompt=False) for c in commands}
    except DeviceError as e:
        report.error = str(e)
        return report
    except Exception as e:  # one broken device must not take down the whole run
        log.exception("%s: unexpected error", name)
        report.error = f"{type(e).__name__}: {e}"
        return report
    report.rules = evaluate_rules(rules, running, outputs, inventory_interfaces)
    return report


def _count_lines(commands: list[str]) -> int:
    """Config lines in a command list, ignoring block headers and exits."""
    return sum(1 for c in commands if c != "exit" and not c.startswith(("interface ", "router ")))


# ---- output ------------------------------------------------------------------------

def summarize(reports: list[DeviceReport]) -> None:
    log.info("%-6s %-11s %-8s %s", "device", "rules", "drift", "")
    for r in reports:
        if r.error and not r.rules:
            log.info("%-6s %-11s %-8s %s", r.device, "ERROR", "-", r.error)
            continue
        passed = sum(x.passed for x in r.rules)
        drift = "in sync" if r.in_sync else f"+{_count_lines(r.missing)}/-{len(r.extra)}"
        note = "rolled back" if r.rolled_back else ""
        log.info("%-6s %-11s %-8s %s", r.device, f"{passed}/{len(r.rules)} pass", drift, note)

    for r in reports:
        for x in r.rules:
            if not x.passed:
                log.error("FAIL %s: %s (%s)", r.device, x.rule, x.detail)
        for line in r.extra:
            log.warning("DRIFT %s: on device, not in desired state: %s", r.device, line)
        if r.missing:
            log.warning("DRIFT %s: missing from device: %s", r.device,
                        ", ".join(c for c in r.missing if c != "exit"))
        if r.error and r.rules:
            log.error("%s: %s", r.device, r.error)


def save_results(reports: list[DeviceReport], rules: list[dict]) -> None:
    RESULTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_FILE.write_text(json.dumps({
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
        "rules": [{k: v for k, v in r.items() if not k.startswith("_")} for r in rules],
        "devices": [
            {**asdict(r), "compliant": r.compliant, "in_sync": r.in_sync} for r in reports
        ],
    }, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rollback", action="store_true", help="put drifted routers back to the desired state")
    parser.add_argument("--devices", nargs="+", metavar="NAME", help="limit to these routers")
    parser.add_argument("--transport", choices=sorted(TRANSPORTS), default="ssh")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    setup_logging(args.verbose)

    try:
        desired = load_desired_state()
        devices = load_devices()
        rules = load_rules()
    except InventoryError as e:
        log.error("Invalid inventory: %s", e)
        return 1
    names = args.devices or list(desired)
    unknown = [n for n in names if n not in desired or n not in devices]
    if unknown:
        log.error("Not in both desired_state.yml and devices.yml: %s", ", ".join(unknown))
        return 1

    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = [pool.submit(check_device, n, devices[n], desired, rules, args.rollback, args.transport)
                   for n in names]
        reports = [f.result() for f in futures]

    summarize(reports)
    save_results(reports, rules)
    bad = [r.device for r in reports if not (r.compliant and r.in_sync)]
    log.info("%d/%d devices compliant and in sync", len(reports) - len(bad), len(reports))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
