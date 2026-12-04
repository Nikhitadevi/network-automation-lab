"""Shared paths, logging setup and loading/validation of the YAML inventory."""

from __future__ import annotations

import ipaddress
import logging
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
INVENTORY_DIR = ROOT / "inventory"
LOG_DIR = ROOT / "logs"

# How an interface takes part in OSPF: plain area member, point-to-point, or passive.
OSPF_MODES = {"area", "p2p", "passive"}


class InventoryError(ValueError):
    """An inventory file is missing, unreadable or contains invalid values."""


def setup_logging(verbose: bool = False) -> None:
    """Log INFO (or DEBUG with -v) to the console and DEBUG to logs/automation.log."""
    LOG_DIR.mkdir(exist_ok=True)
    console = logging.StreamHandler()
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)-7s %(message)s"))
    logfile = logging.FileHandler(LOG_DIR / "automation.log")
    logfile.setLevel(logging.DEBUG)
    logfile.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s %(message)s"))
    logging.basicConfig(level=logging.DEBUG, handlers=[console, logfile], force=True)
    # Netmiko/paramiko are very chatty at DEBUG; keep them to warnings.
    for noisy in ("netmiko", "paramiko"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def load_yaml(path: Path) -> dict:
    try:
        with open(path) as f:
            return yaml.safe_load(f) or {}
    except FileNotFoundError:
        raise InventoryError(f"{path} not found") from None
    except yaml.YAMLError as e:
        raise InventoryError(f"{path}: invalid YAML: {e}") from None


def load_devices(path: Path = INVENTORY_DIR / "devices.yml") -> dict[str, dict]:
    """Return {name: connection params} with the file's defaults merged in."""
    data = load_yaml(path)
    defaults = data.get("defaults") or {}
    devices = data.get("devices") or {}
    if not devices:
        raise InventoryError(f"{path}: no devices defined")
    result = {}
    for name, dev in devices.items():
        if not dev or not dev.get("host"):
            raise InventoryError(f"{path}: device '{name}' has no host")
        result[name] = {**defaults, **dev}
    return result


def load_desired_state(path: Path = INVENTORY_DIR / "desired_state.yml") -> dict[str, dict]:
    """Return {router: desired settings}, validated so templates never see bad data."""
    data = load_yaml(path)
    routers = data.get("routers") or {}
    if not routers:
        raise InventoryError(f"{path}: no routers defined")
    seen_ips: dict[str, str] = {}
    for name, router in routers.items():
        _validate_router(name, router, path.name, seen_ips)
    return routers


def _validate_router(name: str, router: dict, filename: str, seen_ips: dict[str, str]) -> None:
    where = f"{filename}: {name}"
    for key in ("loopback", "interfaces", "ospf"):
        if key not in router:
            raise InventoryError(f"{where}: missing '{key}'")
    if "area" not in (router["ospf"] or {}):
        raise InventoryError(f"{where}: ospf.area is required")

    loopback = _ip_interface(router["loopback"], f"{where}: loopback")
    if loopback.network.prefixlen != 32:
        raise InventoryError(f"{where}: loopback must be a /32, got {router['loopback']}")
    _claim_ip(loopback, f"{name} lo", seen_ips, where)

    for ifname, intf in (router["interfaces"] or {}).items():
        if ifname == "lo":
            raise InventoryError(f"{where}: set the loopback with 'loopback:', not under interfaces")
        ip = _ip_interface((intf or {}).get("ip"), f"{where}: {ifname}.ip")
        mode = intf.get("ospf")
        if mode is not None and mode not in OSPF_MODES:
            raise InventoryError(
                f"{where}: {ifname}.ospf is '{mode}', expected one of {sorted(OSPF_MODES)} or omitted"
            )
        _claim_ip(ip, f"{name} {ifname}", seen_ips, where)


def _ip_interface(value, where: str) -> ipaddress.IPv4Interface | ipaddress.IPv6Interface:
    try:
        return ipaddress.ip_interface(str(value))
    except ValueError:
        raise InventoryError(f"{where}: '{value}' is not a valid address/prefix") from None


def _claim_ip(ip, owner: str, seen_ips: dict[str, str], where: str) -> None:
    key = str(ip.ip)
    if key in seen_ips:
        raise InventoryError(f"{where}: {key} is already used by {seen_ips[key]}")
    seen_ips[key] = owner
