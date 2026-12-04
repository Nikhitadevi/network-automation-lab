"""Render each router's full FRR config from inventory/desired_state.yml.

Usage: python -m src.generate [--out DIR]
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import sys
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from src.common import ROOT, InventoryError, load_desired_state, setup_logging, shared_link

log = logging.getLogger(__name__)

TEMPLATE_DIR = ROOT / "templates"
OUTPUT_DIR = ROOT / "output" / "configs"

_env = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
    undefined=StrictUndefined,  # a missing variable is an error, not an empty string
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)


def loopback_ip(router: dict) -> str:
    return str(ipaddress.ip_interface(router["loopback"]).ip)


def bgp_vars(name: str, desired: dict[str, dict]) -> dict | None:
    """Work out BGP neighbors and policy from peer names, so the YAML stays short.

    iBGP (same AS): peer on its loopback, update-source lo, next-hop-self.
    eBGP: peer on its address on the shared link, with import/export route-maps.
    OWN-PREFIXES = everything originated anywhere in this router's AS.
    """
    bgp = desired[name].get("bgp")
    if not bgp:
        return None
    asn = bgp["asn"]
    neighbors = []
    for entry in bgp.get("neighbors") or []:
        peer = desired[entry["peer"]]
        remote_as = peer["bgp"]["asn"]
        ibgp = remote_as == asn
        ip = loopback_ip(peer) if ibgp else shared_link(desired[name], peer)[1]
        neighbors.append({"peer": entry["peer"], "ip": ip, "remote_as": remote_as, "ibgp": ibgp})
    own_prefixes = [
        str(ipaddress.ip_network(net))
        for router in desired.values() if (router.get("bgp") or {}).get("asn") == asn
        for net in router["bgp"].get("networks") or []
    ]
    return {
        "asn": asn,
        "networks": [str(ipaddress.ip_network(n)) for n in bgp.get("networks") or []],
        "neighbors": sorted(neighbors, key=lambda n: ipaddress.ip_address(n["ip"])),
        "own_prefixes": sorted(set(own_prefixes), key=ipaddress.ip_network),
        "has_ebgp": any(not n["ibgp"] for n in neighbors),
    }


def template_vars(name: str, desired: dict[str, dict]) -> dict:
    """Turn one router's desired state into the variables the template expects."""
    router = desired[name]
    interfaces = {ifname: dict(intf) for ifname, intf in router["interfaces"].items()}
    interfaces["lo"] = {"ip": router["loopback"], "ospf": "area"}
    return {
        "name": name,
        "router_id": loopback_ip(router),
        "interfaces": interfaces,
        "ospf": router["ospf"],
        "bgp": bgp_vars(name, desired),
    }


def render(name: str, desired: dict[str, dict], template: str = "frr.conf.j2") -> str:
    """Render one router. Takes the whole desired state: BGP needs the peers' details."""
    return _env.get_template(template).render(**template_vars(name, desired))


def render_all(desired: dict[str, dict]) -> dict[str, str]:
    return {name: render(name, desired) for name in desired}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUTPUT_DIR, help="output directory")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    setup_logging(args.verbose)

    try:
        configs = render_all(load_desired_state())
    except InventoryError as e:
        log.error("Invalid inventory: %s", e)
        return 1

    args.out.mkdir(parents=True, exist_ok=True)
    for name, text in configs.items():
        path = args.out / f"{name}.conf"
        path.write_text(text)
        log.info("Rendered %s (%d lines)", path.relative_to(ROOT) if path.is_relative_to(ROOT) else path,
                 len(text.splitlines()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
