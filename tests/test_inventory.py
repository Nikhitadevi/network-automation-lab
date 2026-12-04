"""Validation of inventory/desired_state.yml and devices.yml."""

import pytest

from src.common import InventoryError, load_desired_state, load_devices


def test_real_inventory_loads(desired):
    assert set(desired) == {"r1", "r2", "r3", "r4"}
    # AS-level networks are copied into every router of that AS
    assert desired["r2"]["bgp"]["networks"] == ["10.255.0.1/32", "10.255.0.2/32", "192.168.1.0/24"]
    assert desired["r4"]["bgp"]["networks"] == ["10.255.0.3/32", "10.255.0.4/32", "192.168.2.0/24"]


def test_devices_merge_defaults():
    devices = load_devices()
    assert devices["r1"]["host"] == "172.20.20.11"
    assert devices["r1"]["device_type"] == "cisco_ios"
    assert devices["r4"]["port"] == 22


def _set(d, path, value):
    *keys, last = path
    for k in keys:
        d = d[k]
    d[last] = value


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: _set(d, ["routers", "r2", "interfaces", "eth1", "ip"], "10.0.12.1/30"),
         "10.0.12.1 is already used by r1 eth1"),
        (lambda d: _set(d, ["routers", "r1", "loopback"], "10.255.0.1/24"), "loopback must be a /32"),
        (lambda d: _set(d, ["routers", "r1", "interfaces", "eth1", "ip"], "10.0.12.300/30"),
         "is not a valid address/prefix"),
        (lambda d: _set(d, ["routers", "r1", "interfaces", "eth1", "ospf"], "nbma"), "eth1.ospf is 'nbma'"),
        (lambda d: d["routers"]["r1"].pop("ospf"), "missing 'ospf'"),
        (lambda d: d["routers"]["r4"]["bgp"]["neighbors"].remove({"peer": "r1"}),
         "r4 does not list r1 as a neighbor"),
        (lambda d: _set(d, ["routers", "r3", "bgp", "asn"], "65002x"), "asn must be an integer"),
        (lambda d: d["routers"]["r1"]["bgp"]["neighbors"].append({"peer": "r9"}),
         "neighbor 'r9' is not a router with a bgp section"),
        (lambda d: d["autonomous_systems"][65001]["networks"].append("192.168.9.0/24"),
         "192.168.9.0/24 is not attached to any router in AS 65001"),
        (lambda d: _set(d, ["routers", "r1", "bgp", "networks"], ["10.255.0.1/32"]),
         "set networks under autonomous_systems"),
    ],
    ids=["duplicate-ip", "loopback-not-32", "bad-ip", "bad-ospf-mode", "missing-ospf",
         "one-sided-bgp", "bad-asn", "unknown-peer", "as-network-not-attached", "per-router-networks"],
)
def test_invalid_desired_state_is_rejected(desired_yaml, write_yaml, mutate, message):
    mutate(desired_yaml)
    with pytest.raises(InventoryError, match=message):
        load_desired_state(write_yaml(desired_yaml))


def test_ebgp_peers_must_share_a_subnet(desired_yaml, write_yaml):
    # Move r4's link to r1 onto another subnet: r1 and r4 are eBGP peers with no shared link.
    desired_yaml["routers"]["r4"]["interfaces"]["eth2"]["ip"] = "10.0.99.2/30"
    with pytest.raises(InventoryError, match="eBGP neighbor r4 shares no subnet with r1"):
        load_desired_state(write_yaml(desired_yaml))


def test_missing_and_invalid_files(tmp_path):
    with pytest.raises(InventoryError, match="not found"):
        load_desired_state(tmp_path / "nope.yml")
    bad = tmp_path / "bad.yml"
    bad.write_text("routers: [unclosed")
    with pytest.raises(InventoryError, match="invalid YAML"):
        load_desired_state(bad)
