"""Verify routing state against the desired state: OSPF and BGP.

The expected state is derived from inventory/desired_state.yml, so there is
no second list to keep in sync:
  OSPF  two routers with OSPF interfaces in the same subnet must be Full
        neighbours; every network advertised into OSPF within a router's OSPF
        domain (routers joined by OSPF adjacencies) must be installed
  BGP   every configured session must be Established; every prefix any AS
        announces must have a best path in the BGP table; prefixes from
        other ASes must be installed in the routing table as BGP routes

Exits non-zero if any check fails. With --wait N, retries for up to N seconds
so it can run straight after a push while the network converges.

Usage: python -m src.verify [--devices r1 r2] [--wait SECONDS] [--transport ssh|docker] [-v]
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from src.common import ROOT, InventoryError, load_desired_state, load_devices, router_networks, setup_logging
from src.connect import TRANSPORTS, DeviceError, open_session
from src.generate import bgp_vars

log = logging.getLogger(__name__)

RESULTS_FILE = ROOT / "output" / "verify.json"
RETRY_INTERVAL = 5

COMMANDS = {
    "ospf_neighbors": "show ip ospf neighbor json",
    "ospf_routes": "show ip route ospf json",
    "bgp_peers": "show bgp ipv4 unicast summary json",
    "bgp_table": "show bgp ipv4 unicast json",
    "bgp_fib": "show ip route bgp json",
}


@dataclass
class Check:
    device: str
    check: str
    passed: bool
    detail: str = ""


@dataclass
class Expected:
    ospf_neighbors: set[tuple[str, str]] = field(default_factory=set)  # (router-id, interface)
    ospf_routes: set[str] = field(default_factory=set)
    bgp_peers: dict[str, str] = field(default_factory=dict)            # peer IP -> peer name
    bgp_prefixes: set[str] = field(default_factory=set)               # must have a best path
    bgp_fib: set[str] = field(default_factory=set)                    # must be installed via BGP


# ---- expected state, from the YAML -------------------------------------------------

def _net(ip: str) -> str:
    return str(ipaddress.ip_interface(ip).network)


def _ospf_links(desired: dict[str, dict]) -> dict[str, list[tuple[str, str]]]:
    """{subnet: [(router, interface)]} for interfaces that form OSPF adjacencies."""
    by_subnet: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for name, router in desired.items():
        for ifname, intf in router["interfaces"].items():
            if intf.get("ospf") in ("p2p", "area"):  # passive interfaces form no adjacency
                by_subnet[_net(intf["ip"])].append((name, ifname))
    return by_subnet


def ospf_domains(desired: dict[str, dict]) -> dict[str, set[str]]:
    """{router: routers in the same OSPF domain}: connected by OSPF adjacencies."""
    domain = {name: {name} for name in desired}
    for members in _ospf_links(desired).values():
        merged = set().union(*(domain[n] for n, _ in members))
        for n in merged:
            domain[n] = merged
    return domain


def _ospf_networks(router: dict) -> set[str]:
    """Networks this router advertises into OSPF (loopback included)."""
    nets = {_net(router["loopback"])}
    nets |= {_net(i["ip"]) for i in router["interfaces"].values() if i.get("ospf")}
    return nets


def expected_state(desired: dict[str, dict]) -> dict[str, Expected]:
    expected = {name: Expected() for name in desired}

    for members in _ospf_links(desired).values():
        for name, ifname in members:
            for peer, _ in members:
                if peer != name:
                    peer_id = str(ipaddress.ip_interface(desired[peer]["loopback"]).ip)
                    expected[name].ospf_neighbors.add((peer_id, ifname))

    domains = ospf_domains(desired)
    all_bgp_prefixes = {
        net for r in desired.values() for net in (r.get("bgp") or {}).get("networks") or []
    }
    for name, router in desired.items():
        in_domain = set().union(*(_ospf_networks(desired[n]) for n in domains[name]))
        expected[name].ospf_routes = in_domain - router_networks(router)

        bgp = bgp_vars(name, desired)
        if bgp:
            expected[name].bgp_peers = {n["ip"]: n["peer"] for n in bgp["neighbors"]}
            expected[name].bgp_prefixes = set(all_bgp_prefixes)
            expected[name].bgp_fib = all_bgp_prefixes - set(bgp["own_prefixes"])
    return expected


# ---- parsers for FRR JSON output ---------------------------------------------------

def parse_ospf_neighbors(output: str) -> dict[tuple[str, str], str]:
    """`show ip ospf neighbor json` -> {(router-id, interface): state}, e.g. 'Full'."""
    data = json.loads(output)
    result = {}
    for router_id, entries in data.get("neighbors", {}).items():
        for entry in entries:
            ifname = entry.get("ifaceName", "").split(":")[0]  # "eth1:10.0.12.1" -> "eth1"
            state = entry.get("converged") or entry.get("nbrState", "").split("/")[0]
            result[(router_id, ifname)] = state
    return result


def parse_fib_routes(output: str) -> dict[str, dict]:
    """`show ip route <protocol> json` -> {prefix: {metric, nexthops}} for routes in the FIB.

    A protocol's routes can be present but not selected (e.g. OSPF's copy of a
    connected network loses to the connected route), so those are left out.
    """
    data = json.loads(output)
    routes = {}
    for prefix, entries in data.items():
        for entry in entries:
            if entry.get("selected") and entry.get("installed"):
                routes[prefix] = {
                    "metric": entry.get("metric"),
                    "nexthops": [nh["ip"] for nh in entry.get("nexthops", []) if nh.get("active") and "ip" in nh],
                }
    return routes


parse_ospf_routes = parse_fib_routes  # same JSON shape for every protocol


def parse_bgp_summary(output: str) -> dict[str, dict]:
    """`show bgp ipv4 unicast summary json` -> {peer IP: {state, remote_as, received}}."""
    data = json.loads(output)
    return {
        ip: {"state": p.get("state", ""), "remote_as": p.get("remoteAs"), "received": p.get("pfxRcd", 0)}
        for ip, p in (data.get("peers") or {}).items()
    }


def parse_bgp_table(output: str) -> dict[str, dict]:
    """`show bgp ipv4 unicast json` -> {prefix: {best, valid_paths}}; best is the AS path
    ("" for locally originated) or None when no path is usable."""
    data = json.loads(output)
    table = {}
    for prefix, paths in (data.get("routes") or {}).items():
        best = next((p for p in paths if p.get("bestpath")), None)
        table[prefix] = {
            "best": None if best is None else best.get("path", ""),
            "valid_paths": sum(1 for p in paths if p.get("valid")),
        }
    return table


# ---- checks ------------------------------------------------------------------------

def evaluate(name: str, state: dict, want: Expected) -> list[Check]:
    """Compare parsed device state to the expected state. Pure function, easy to test."""
    checks = []
    neighbors = state.get("ospf_neighbors", {})
    for router_id, ifname in sorted(want.ospf_neighbors):
        nbr_state = neighbors.get((router_id, ifname))
        checks.append(Check(name, f"ospf neighbor {router_id} on {ifname}", nbr_state == "Full",
                            nbr_state or "not present"))
    for router_id, ifname in sorted(set(neighbors) - want.ospf_neighbors):
        checks.append(Check(name, f"ospf neighbor {router_id} on {ifname}", False,
                            "unexpected neighbor (not in desired state)"))

    routes = state.get("ospf_routes", {})
    for prefix in sorted(want.ospf_routes, key=ipaddress.ip_network):
        route = routes.get(prefix)
        detail = f"metric {route['metric']} via {', '.join(route['nexthops'])}" if route else "missing"
        checks.append(Check(name, f"ospf route {prefix}", route is not None, detail))

    peers = state.get("bgp_peers", {})
    for ip, peer in sorted(want.bgp_peers.items()):
        p = peers.get(ip)
        ok = p is not None and p["state"] == "Established"
        detail = f"{p['state']}, {p['received']} prefixes received" if p else "not configured"
        checks.append(Check(name, f"bgp session {ip} ({peer})", ok, detail))

    table = state.get("bgp_table", {})
    for prefix in sorted(want.bgp_prefixes, key=ipaddress.ip_network):
        entry = table.get(prefix)
        ok = entry is not None and entry["best"] is not None
        if not entry:
            detail = "not in BGP table"
        elif entry["best"] is None:
            detail = "no usable path"
        else:
            detail = f"AS path '{entry['best'] or 'local'}', {entry['valid_paths']} valid paths"
        checks.append(Check(name, f"bgp prefix {prefix}", ok, detail))

    fib = state.get("bgp_fib", {})
    for prefix in sorted(want.bgp_fib, key=ipaddress.ip_network):
        route = fib.get(prefix)
        detail = f"via {', '.join(route['nexthops'])}" if route else "not installed"
        checks.append(Check(name, f"bgp route {prefix} installed", route is not None, detail))
    return checks


PARSERS = {
    "ospf_neighbors": parse_ospf_neighbors,
    "ospf_routes": parse_fib_routes,
    "bgp_peers": parse_bgp_summary,
    "bgp_table": parse_bgp_table,
    "bgp_fib": parse_fib_routes,
}


def check_device(name: str, device: dict, want: Expected, transport: str) -> list[Check]:
    needed = ["ospf_neighbors", "ospf_routes"] + (["bgp_peers", "bgp_table", "bgp_fib"] if want.bgp_peers else [])
    try:
        with open_session(name, device, transport) as session:
            state = {key: PARSERS[key](session.send_command(COMMANDS[key])) for key in needed}
    except DeviceError as e:
        return [Check(name, "device reachable", False, str(e))]
    except ValueError as e:  # json.JSONDecodeError is a ValueError
        return [Check(name, "parse device output", False, f"invalid JSON from device: {e}")]
    return evaluate(name, state, want)


def run_checks(names, devices, desired, transport) -> list[Check]:
    expected = expected_state(desired)
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = [pool.submit(check_device, n, devices[n], expected[n], transport) for n in names]
        return [c for f in futures for c in f.result()]


def summarize(checks: list[Check], names: list[str]) -> None:
    groups = [("ospf neighbor", "ospf nbr"), ("ospf route", "ospf rt"),
              ("bgp session", "bgp sess"), ("bgp prefix", "bgp pfx"), ("bgp route", "bgp fib")]
    for name in names:
        mine = [c for c in checks if c.device == name]
        status = "PASS" if mine and all(c.passed for c in mine) else "FAIL"
        parts = []
        for prefix, label in groups:
            group = [c for c in mine if c.check.startswith(prefix)]
            if group:
                parts.append(f"{label} {sum(c.passed for c in group)}/{len(group)}")
        log.info("%s  %-4s %s", status, name, ", ".join(parts) or mine[0].detail)
    for c in checks:
        if not c.passed:
            log.error("FAIL %s: %s (%s)", c.device, c.check, c.detail)


def save_results(checks: list[Check]) -> None:
    RESULTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_FILE.write_text(json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "passed": all(c.passed for c in checks),
        "checks": [asdict(c) for c in checks],
    }, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--devices", nargs="+", metavar="NAME", help="limit to these routers")
    parser.add_argument("--wait", type=int, default=0, metavar="SECONDS",
                        help="retry failing checks for up to this long")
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
    while True:
        checks = run_checks(names, devices, desired, args.transport)
        failing = [c for c in checks if not c.passed]
        elapsed = time.monotonic() - start
        if not failing or elapsed + RETRY_INTERVAL > args.wait:
            break
        # Retrying only helps while the network converges. Retrying a failed login
        # trips sshd's PerSourcePenalties and locks this host out of the device.
        if any(c.check == "device reachable" for c in failing):
            log.error("A device is unreachable or rejected the login; not retrying")
            break
        log.info("%d checks failing after %.0fs, retrying in %ds", len(failing), elapsed, RETRY_INTERVAL)
        time.sleep(RETRY_INTERVAL)

    summarize(checks, names)
    save_results(checks)
    log.info("%d/%d checks passed in %.1fs", len(checks) - len(failing), len(checks), elapsed)
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
