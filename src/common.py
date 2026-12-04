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
    for name, router in routers.items():
        if router.get("bgp"):
            _validate_bgp(name, router, routers, path.name)
    _apply_as_networks(data.get("autonomous_systems") or {}, routers, path.name)
    return routers


def _apply_as_networks(systems: dict, routers: dict, filename: str) -> None:
    """Validate autonomous_systems.<asn>.networks and copy them into each router's bgp section."""
    for asn, settings in systems.items():
        members = [r for r in routers.values() if (r.get("bgp") or {}).get("asn") == asn]
        if not members:
            raise InventoryError(f"{filename}: autonomous_systems.{asn}: no router uses this AS")
        attached = set().union(*(router_networks(r) for r in members))
        networks = []
        for net in (settings or {}).get("networks") or []:
            try:
                prefix = str(ipaddress.ip_network(net))
            except ValueError:
                raise InventoryError(f"{filename}: autonomous_systems.{asn}: '{net}' is not a valid prefix") from None
            if prefix not in attached:
                # Originated by every router in the AS, so it must exist inside the AS.
                raise InventoryError(
                    f"{filename}: autonomous_systems.{asn}: {prefix} is not attached to any router in AS {asn}"
                )
            networks.append(prefix)
        for router in members:
            router["bgp"]["networks"] = list(networks)


def router_networks(router: dict) -> set[str]:
    """Every network the router is directly attached to, loopback included."""
    nets = {str(ipaddress.ip_interface(router["loopback"]).network)}
    nets |= {str(ipaddress.ip_interface(i["ip"]).network) for i in router["interfaces"].values()}
    return nets


def shared_link(a: dict, b: dict) -> tuple[str, str] | None:
    """(a's interface, b's IP) on a subnet the two routers share, or None."""
    for a_if, a_intf in a["interfaces"].items():
        a_net = ipaddress.ip_interface(a_intf["ip"]).network
        for b_intf in b["interfaces"].values():
            b_ip = ipaddress.ip_interface(b_intf["ip"])
            if b_ip.network == a_net:
                return a_if, str(b_ip.ip)
    return None


def _validate_bgp(name: str, router: dict, routers: dict, filename: str) -> None:
    where = f"{filename}: {name}.bgp"
    bgp = router["bgp"]
    asn = bgp.get("asn")
    if not isinstance(asn, int) or not 1 <= asn <= 4294967295:
        raise InventoryError(f"{where}: asn must be an integer 1-4294967295, got {asn!r}")

    if "networks" in bgp:
        raise InventoryError(f"{where}: set networks under autonomous_systems.{asn}, not per router")

    for entry in bgp.get("neighbors") or []:
        peer = (entry or {}).get("peer")
        other = routers.get(peer)
        if not other or not other.get("bgp"):
            raise InventoryError(f"{where}: neighbor '{peer}' is not a router with a bgp section")
        back = [n.get("peer") for n in other["bgp"].get("neighbors") or []]
        if name not in back:
            raise InventoryError(f"{where}: {peer} does not list {name} as a neighbor (sessions need both ends)")
        if other["bgp"]["asn"] != asn and shared_link(router, other) is None:
            raise InventoryError(f"{where}: eBGP neighbor {peer} shares no subnet with {name}")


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
