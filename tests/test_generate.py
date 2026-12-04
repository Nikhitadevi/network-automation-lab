"""Template rendering and the derived BGP variables."""

import pytest
from jinja2 import UndefinedError

from src.config import normalize, parse_paths
from src.generate import bgp_vars, render, render_all, template_vars
from tests.conftest import fixture_text


def test_rendered_config_matches_the_running_router(desired):
    """Golden test: the template reproduces r1's captured running config line for line."""
    running = fixture_text("r1_healthy", "running_config.txt")
    assert normalize(render("r1", desired)) == [
        line for line in normalize(running) if not line.startswith("frr version")
    ]


def test_render_all_covers_every_router(desired):
    configs = render_all(desired)
    assert set(configs) == {"r1", "r2", "r3", "r4"}
    assert all(c.startswith("frr defaults traditional\nhostname ") for c in configs.values())


def test_bgp_neighbors_are_derived_from_peer_names(desired):
    bgp = bgp_vars("r1", desired)
    assert bgp["asn"] == 65001
    assert bgp["neighbors"] == [
        {"peer": "r4", "ip": "10.0.14.2", "remote_as": 65002, "ibgp": False},   # eBGP: r4's link address
        {"peer": "r2", "ip": "10.255.0.2", "remote_as": 65001, "ibgp": True},   # iBGP: r2's loopback
    ]
    assert bgp["own_prefixes"] == ["10.255.0.1/32", "10.255.0.2/32", "192.168.1.0/24"]
    assert bgp["has_ebgp"] is True


def test_ebgp_policy_and_ibgp_settings_rendered(desired):
    paths = set(parse_paths(render("r1", desired)))
    af = ("router bgp 65001", "address-family ipv4 unicast")
    assert (*af, "neighbor 10.0.14.2 route-map EBGP-IN in") in paths
    assert (*af, "neighbor 10.0.14.2 route-map EBGP-OUT out") in paths
    assert (*af, "neighbor 10.255.0.2 next-hop-self") in paths
    assert ("router bgp 65001", "neighbor 10.255.0.2 update-source lo") in paths
    # route-maps only on eBGP peers, next-hop-self only on iBGP peers
    assert (*af, "neighbor 10.255.0.2 route-map EBGP-IN in") not in paths
    assert (*af, "neighbor 10.0.14.2 next-hop-self") not in paths


def test_inter_as_link_has_no_ospf(desired):
    paths = set(parse_paths(render("r1", desired)))
    assert ("interface eth2", "ip ospf area 0") not in paths
    assert ("interface eth1", "ip ospf network point-to-point") in paths
    assert ("interface eth3", "ip ospf passive") in paths


def test_router_without_bgp_renders_no_bgp_or_policy(desired):
    router = dict(desired["r1"])
    router.pop("bgp")
    paths = parse_paths(render("r1", {**desired, "r1": router}))
    assert not any(p[0].startswith(("router bgp", "route-map", "ip prefix-list")) for p in paths)


def test_missing_variable_is_an_error_not_an_empty_string(desired):
    variables = template_vars("r1", desired)
    variables["interfaces"]["eth1"].pop("ip")
    from src.generate import _env
    with pytest.raises(UndefinedError):
        _env.get_template("frr.conf.j2").render(**variables)
