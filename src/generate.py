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

from src.common import ROOT, InventoryError, load_desired_state, setup_logging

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


def template_vars(name: str, router: dict) -> dict:
    """Turn one router's desired state into the variables the template expects."""
    interfaces = {ifname: dict(intf) for ifname, intf in router["interfaces"].items()}
    interfaces["lo"] = {"ip": router["loopback"], "ospf": "area"}
    return {
        "name": name,
        "router_id": str(ipaddress.ip_interface(router["loopback"]).ip),
        "interfaces": interfaces,
        "ospf": router["ospf"],
    }


def render(name: str, router: dict, template: str = "frr.conf.j2") -> str:
    return _env.get_template(template).render(**template_vars(name, router))


def render_all(desired: dict[str, dict]) -> dict[str, str]:
    return {name: render(name, router) for name, router in desired.items()}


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
