"""Verify routing state: OSPF neighbours Full and expected routes installed.

The expected state is derived from inventory/desired_state.yml, so there is
no second list to keep in sync:
  - two routers with OSPF interfaces in the same subnet must be Full neighbours
  - every network another router advertises into OSPF must be installed

Exits non-zero if any check fails. With --wait N, retries for up to N seconds
so it can run straight after a push while OSPF converges.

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
from dataclasses import asdict, dataclass
from datetime import datetime, timezone

from src.common import ROOT, InventoryError, load_desired_state, load_devices, setup_logging
from src.connect import TRANSPORTS, DeviceError, open_session

log = logging.getLogger(__name__)

RESULTS_FILE = ROOT / "output" / "verify.json"
RETRY_INTERVAL = 5


@dataclass
class Check:
    device: str
    check: str
    passed: bool
    detail: str = ""


# ---- expected state, from the YAML -------------------------------------------------

def _ospf_networks(router: dict) -> set[str]:
    """Networks this router advertises into OSPF (loopback included)."""
    nets = {str(ipaddress.ip_interface(router["loopback"]).network)}
    for intf in router["interfaces"].values():
        if intf.get("ospf"):
            nets.add(str(ipaddress.ip_interface(intf["ip"]).network))
    return nets


def _connected_networks(router: dict) -> set[str]:
    nets = {str(ipaddress.ip_interface(router["loopback"]).network)}
    nets |= {str(ipaddress.ip_interface(i["ip"]).network) for i in router["interfaces"].values()}
    return nets


def expected_neighbors(desired: dict[str, dict]) -> dict[str, set[tuple[str, str]]]:
    """{router: {(neighbour router-id, local interface)}} for every OSPF link."""
    by_subnet: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for name, router in desired.items():
        for ifname, intf in router["interfaces"].items():
            if intf.get("ospf") in ("p2p", "area"):  # passive interfaces form no adjacency
                by_subnet[str(ipaddress.ip_interface(intf["ip"]).network)].append((name, ifname))

    expected: dict[str, set[tuple[str, str]]] = {name: set() for name in desired}
    for members in by_subnet.values():
        for name, ifname in members:
            for peer, _ in members:
                if peer != name:
                    peer_id = str(ipaddress.ip_interface(desired[peer]["loopback"]).ip)
                    expected[name].add((peer_id, ifname))
    return expected


def expected_routes(desired: dict[str, dict]) -> dict[str, set[str]]:
    """{router: {prefix}} it must learn via OSPF (everything advertised, minus its own)."""
    advertised = set().union(*(_ospf_networks(r) for r in desired.values()))
    return {name: advertised - _connected_networks(r) for name, r in desired.items()}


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


def parse_ospf_routes(output: str) -> dict[str, dict]:
    """`show ip route ospf json` -> {prefix: {metric, nexthops}} for routes in the FIB.

    Connected networks also show up as OSPF routes but are not selected
    (the connected route wins), so they are left out.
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


# ---- checks ------------------------------------------------------------------------

def evaluate(name: str, neighbors: dict, routes: dict,
             want_neighbors: set[tuple[str, str]], want_routes: set[str]) -> list[Check]:
    """Compare parsed device state to the expected state. Pure function, easy to test."""
    checks = []
    for router_id, ifname in sorted(want_neighbors):
        state = neighbors.get((router_id, ifname))
        checks.append(Check(name, f"ospf neighbor {router_id} on {ifname}", state == "Full",
                            state or "not present"))
    for router_id, ifname in sorted(set(neighbors) - want_neighbors):
        checks.append(Check(name, f"ospf neighbor {router_id} on {ifname}", False,
                            "unexpected neighbor (not in desired state)"))
    for prefix in sorted(want_routes, key=ipaddress.ip_network):
        route = routes.get(prefix)
        detail = f"metric {route['metric']} via {', '.join(route['nexthops'])}" if route else "missing"
        checks.append(Check(name, f"route {prefix}", route is not None, detail))
    return checks


def check_device(name: str, device: dict, want_neighbors: set, want_routes: set,
                 transport: str) -> list[Check]:
    try:
        with open_session(name, device, transport) as session:
            neighbors = parse_ospf_neighbors(session.send_command("show ip ospf neighbor json"))
            routes = parse_ospf_routes(session.send_command("show ip route ospf json"))
    except DeviceError as e:
        return [Check(name, "device reachable", False, str(e))]
    except ValueError as e:  # json.JSONDecodeError is a ValueError
        return [Check(name, "parse device output", False, f"invalid JSON from device: {e}")]
    return evaluate(name, neighbors, routes, want_neighbors, want_routes)


def run_checks(names, devices, desired, transport) -> list[Check]:
    want_nbrs, want_routes = expected_neighbors(desired), expected_routes(desired)
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        futures = [pool.submit(check_device, n, devices[n], want_nbrs[n], want_routes[n], transport)
                   for n in names]
        return [c for f in futures for c in f.result()]


def summarize(checks: list[Check], names: list[str]) -> None:
    for name in names:
        mine = [c for c in checks if c.device == name]
        nbrs = [c for c in mine if c.check.startswith("ospf neighbor")]
        routes = [c for c in mine if c.check.startswith("route")]
        status = "PASS" if all(c.passed for c in mine) else "FAIL"
        log.info("%s  %-4s neighbors %d/%d Full, routes %d/%d installed", status, name,
                 sum(c.passed for c in nbrs), len(nbrs), sum(c.passed for c in routes), len(routes))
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
        log.info("%d checks failing after %.0fs, retrying in %ds", len(failing), elapsed, RETRY_INTERVAL)
        time.sleep(RETRY_INTERVAL)

    summarize(checks, names)
    save_results(checks)
    log.info("%d/%d checks passed in %.1fs", len(checks) - len(failing), len(checks), elapsed)
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
