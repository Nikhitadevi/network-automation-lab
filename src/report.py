"""Generate an HTML + Markdown report: device state, neighbour tables, verification
and compliance results.

Everything is collected live in one SSH session per router, then judged with
the same pure functions that `make verify` and `make compliance` use, so the
report always agrees with them.

Usage: python -m src.report [--out DIR] [--devices r1 r2] [--transport ssh|docker] [-v]
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from src.common import ROOT, InventoryError, load_desired_state, load_devices, setup_logging
from src.compliance import RuleResult, evaluate_rules, load_rules
from src.config import extra_lines, missing_paths
from src.connect import TRANSPORTS, DeviceError, open_session
from src.generate import render
from src.verify import COMMANDS as VERIFY_COMMANDS
from src.verify import PARSERS, Check, evaluate, expected_state

log = logging.getLogger(__name__)

OUTPUT_DIR = ROOT / "output" / "report"
TEMPLATE_DIR = ROOT / "templates"

EXTRA_COMMANDS = {
    "version": "show version",
    "interfaces": "show interface brief json",
    "route_summary": "show ip route summary json",
    "running": "show running-config",
}


@dataclass
class DeviceState:
    name: str
    host: str
    asn: int | None = None
    version: str = ""
    interfaces: list[dict] = field(default_factory=list)
    routes: list[dict] = field(default_factory=list)
    ospf_neighbors: list[dict] = field(default_factory=list)
    bgp_peers: list[dict] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)
    rules: list[RuleResult] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    extra: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def checks_passed(self) -> int:
        return sum(c.passed for c in self.checks)

    @property
    def rules_passed(self) -> int:
        return sum(r.passed for r in self.rules)

    @property
    def healthy(self) -> bool:
        return (not self.error and self.checks_passed == len(self.checks)
                and self.rules_passed == len(self.rules) and not self.missing and not self.extra)


# ---- parsers for the report-only tables ----------------------------------------------

def parse_interfaces(output: str, descriptions: dict[str, str]) -> list[dict]:
    """`show interface brief json` -> rows with IPv4 addresses only (link-local IPv6 is noise here)."""
    rows = []
    for name, data in sorted(json.loads(output).items()):
        v4 = [a for a in data.get("addresses", []) if ipaddress.ip_interface(a).version == 4]
        rows.append({
            "name": name,
            "status": data.get("status", "unknown"),
            "addresses": ", ".join(v4) or "-",
            "description": "management" if name == "eth0" else descriptions.get(name, ""),
        })
    return rows


def parse_route_summary(output: str) -> list[dict]:
    """`show ip route summary json` -> [{protocol, rib, fib}] for protocols with routes, plus a total."""
    data = json.loads(output)
    rows = [{"protocol": r["type"], "rib": r["rib"], "fib": r["fib"]} for r in data.get("routes", []) if r["rib"]]
    rows.append({"protocol": "total", "rib": data.get("routesTotal", 0), "fib": data.get("routesTotalFib", 0)})
    return rows


def ospf_neighbor_rows(output: str) -> list[dict]:
    rows = []
    for router_id, entries in sorted(json.loads(output).get("neighbors", {}).items()):
        for e in entries:
            rows.append({
                "router_id": router_id,
                "state": e.get("nbrState", e.get("converged", "")),
                "interface": e.get("ifaceName", "").split(":")[0],
                "address": e.get("ifaceAddress", ""),
                "uptime": e.get("upTime", ""),
            })
    return rows


def bgp_peer_rows(output: str) -> list[dict]:
    peers = json.loads(output).get("peers") or {}
    return [
        {
            "address": ip,
            "peer": p.get("desc") or p.get("hostname", ""),
            "remote_as": p.get("remoteAs"),
            "state": p.get("state", ""),
            "uptime": p.get("peerUptime", ""),
            "received": p.get("pfxRcd", 0),
            "sent": p.get("pfxSnt", 0),
        }
        for ip, p in sorted(peers.items(), key=lambda kv: ipaddress.ip_address(kv[0]))
    ]


# ---- collection ----------------------------------------------------------------------

def collect_device(name: str, device: dict, desired: dict, rules: list[dict], transport: str) -> DeviceState:
    router = desired[name]
    state = DeviceState(name, device["host"], asn=(router.get("bgp") or {}).get("asn"))
    descriptions = {ifname: i.get("description", "") for ifname, i in router["interfaces"].items()}
    want = expected_state(desired)[name]
    rule_commands = sorted({r["command"] for r in rules if r["type"] == "command_output"})
    try:
        with open_session(name, device, transport) as session:
            raw = {key: session.send_command(cmd) for key, cmd in {**VERIFY_COMMANDS, **EXTRA_COMMANDS}.items()}
            outputs = {c: session.send_command(c, strip_prompt=False) for c in rule_commands}
    except DeviceError as e:
        state.error = str(e)
        return state

    try:
        state.version = raw["version"].splitlines()[0].split(" on ")[0] if raw["version"] else ""
        state.interfaces = parse_interfaces(raw["interfaces"], descriptions)
        state.routes = parse_route_summary(raw["route_summary"])
        state.ospf_neighbors = ospf_neighbor_rows(raw["ospf_neighbors"])
        state.bgp_peers = bgp_peer_rows(raw["bgp_peers"])
        parsed = {key: PARSERS[key](raw[key]) for key in VERIFY_COMMANDS}
    except (ValueError, KeyError) as e:  # json.JSONDecodeError is a ValueError
        state.error = f"could not parse device output: {e}"
        return state

    state.checks = evaluate(name, parsed, want)
    inventory_interfaces = set(router["interfaces"]) | {"lo"}
    state.rules = evaluate_rules(rules, raw["running"], outputs, inventory_interfaces)
    candidate = render(name, desired)
    state.missing = [" > ".join(p) for p in missing_paths(raw["running"], candidate)]
    state.extra = extra_lines(raw["running"], candidate)
    return state


def summarize(states: list[DeviceState]) -> dict:
    ok = [s for s in states if not s.error]
    return {
        "devices": len(states),
        "reachable": len(ok),
        "healthy": sum(s.healthy for s in states),
        "checks_passed": sum(s.checks_passed for s in ok),
        "checks_total": sum(len(s.checks) for s in ok),
        "rules_passed": sum(s.rules_passed for s in ok),
        "rules_total": sum(len(s.rules) for s in ok),
        "in_sync": sum(1 for s in ok if not s.missing and not s.extra),
        "bgp_up": sum(1 for s in ok for p in s.bgp_peers if p["state"] == "Established"),
        "bgp_total": sum(len(s.bgp_peers) for s in ok),
        "ospf_full": sum(1 for s in ok for n in s.ospf_neighbors if n["state"].startswith("Full")),
        "ospf_total": sum(len(s.ospf_neighbors) for s in ok),
    }


# ---- rendering -----------------------------------------------------------------------

def render_reports(states: list[DeviceState], summary: dict, generated: str, elapsed: float) -> dict[str, str]:
    """Return {"html": ..., "md": ...}. HTML is autoescaped; Markdown is not."""
    context = {"devices": states, "summary": summary, "generated": generated, "elapsed": elapsed}
    html_env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=select_autoescape(["html", "j2"]),
                           undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    md_env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=False,
                         undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    md_env.filters["cell"] = lambda v: str(v).replace("|", "\\|")
    return {
        "html": html_env.get_template("report.html.j2").render(**context),
        "md": md_env.get_template("report.md.j2").render(**context),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUTPUT_DIR, help="output directory")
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

    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = [pool.submit(collect_device, n, devices[n], desired, rules, args.transport) for n in names]
        states = [f.result() for f in futures]
    elapsed = time.monotonic() - start

    summary = summarize(states)
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    reports = render_reports(states, summary, generated, elapsed)

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "report.html").write_text(reports["html"])
    (args.out / "report.md").write_text(reports["md"])
    (args.out / "report.json").write_text(json.dumps(
        {"generated": generated, "summary": summary, "devices": [asdict(s) for s in states]}, indent=2))

    for s in states:
        if s.error:
            log.error("%s: %s", s.name, s.error)
    log.info("%d/%d devices healthy; verify %d/%d; rules %d/%d; %d/%d in sync (collected in %.1fs)",
             summary["healthy"], summary["devices"], summary["checks_passed"], summary["checks_total"],
             summary["rules_passed"], summary["rules_total"], summary["in_sync"], summary["reachable"], elapsed)
    shown = args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out
    log.info("Wrote %s/report.{html,md,json}", shown)
    return 1 if summary["reachable"] < summary["devices"] else 0


if __name__ == "__main__":
    sys.exit(main())
