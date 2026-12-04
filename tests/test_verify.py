"""Verify: expected state derived from the YAML, parsers on captured output, evaluation."""

import pytest

from src.verify import (
    evaluate,
    expected_state,
    ospf_domains,
    parse_bgp_summary,
    parse_bgp_table,
    parse_fib_routes,
    parse_ospf_neighbors,
)
from tests.conftest import fixture_text


def device_state(scenario: str) -> dict:
    """Parse one captured scenario the way check_device does."""
    return {
        "ospf_neighbors": parse_ospf_neighbors(fixture_text(scenario, "ospf_neighbors.json")),
        "ospf_routes": parse_fib_routes(fixture_text(scenario, "ospf_routes.json")),
        "bgp_peers": parse_bgp_summary(fixture_text(scenario, "bgp_summary.json")),
        "bgp_table": parse_bgp_table(fixture_text(scenario, "bgp_table.json")),
        "bgp_fib": parse_fib_routes(fixture_text(scenario, "bgp_fib.json")),
    }


# ---- expected state ------------------------------------------------------------------

def test_ospf_domains_follow_the_as_split(desired):
    domains = ospf_domains(desired)
    assert domains["r1"] == {"r1", "r2"}
    assert domains["r3"] == {"r3", "r4"}


def test_expected_state_for_r1(desired):
    want = expected_state(desired)["r1"]
    assert want.ospf_neighbors == {("10.255.0.2", "eth1")}          # inter-AS eth2 has no OSPF
    assert want.ospf_routes == {"10.255.0.2/32"}                     # only r2's loopback is new
    assert want.bgp_peers == {"10.0.14.2": "r4", "10.255.0.2": "r2"}
    assert len(want.bgp_prefixes) == 6
    assert want.bgp_fib == {"10.255.0.3/32", "10.255.0.4/32", "192.168.2.0/24"}


def test_whole_lab_expects_54_checks(desired):
    total = 0
    for want in expected_state(desired).values():
        total += len(want.ospf_neighbors) + len(want.ospf_routes) + len(want.bgp_peers)
        total += len(want.bgp_prefixes) + len(want.bgp_fib)
    assert total == 54


# ---- parsers -------------------------------------------------------------------------

def test_parse_ospf_neighbors():
    assert parse_ospf_neighbors(fixture_text("r1_healthy", "ospf_neighbors.json")) == {
        ("10.255.0.2", "eth1"): "Full"
    }


def test_parse_fib_skips_unselected_connected_duplicates():
    routes = parse_fib_routes(fixture_text("r1_healthy", "ospf_routes.json"))
    # 10.0.12.0/30 is OSPF-known but the connected route wins, so it is not "installed via OSPF"
    assert "10.0.12.0/30" not in routes
    assert routes["10.255.0.2/32"]["nexthops"] == ["10.0.12.2"]


def test_parse_bgp_summary_healthy_and_down():
    healthy = parse_bgp_summary(fixture_text("r1_healthy", "bgp_summary.json"))
    assert healthy["10.0.14.2"]["state"] == "Established"
    assert healthy["10.0.14.2"]["remote_as"] == 65002
    down = parse_bgp_summary(fixture_text("r1_ebgp_link_down", "bgp_summary.json"))
    assert down["10.0.14.2"]["state"] != "Established"
    assert down["10.255.0.2"]["state"] == "Established"


def test_parse_bgp_table_best_paths():
    table = parse_bgp_table(fixture_text("r1_healthy", "bgp_table.json"))
    assert table["10.255.0.3/32"]["best"] == "65002"          # learned over eBGP from r4
    assert table["10.255.0.3/32"]["valid_paths"] == 2         # plus the iBGP backup via r2
    assert table["10.255.0.1/32"]["best"] == ""               # locally originated


def test_invalid_json_raises_value_error():
    with pytest.raises(ValueError):
        parse_bgp_summary("% Unknown command: show bgp ipv4 unicast summary json")


# ---- evaluation ----------------------------------------------------------------------

def test_healthy_r1_passes_all_13_checks(desired):
    checks = evaluate("r1", device_state("r1_healthy"), expected_state(desired)["r1"])
    assert len(checks) == 13
    assert [c.check for c in checks if not c.passed] == []


def test_link_down_fails_only_the_session(desired):
    """The redundancy designed in step 7: losing the r1-r4 link costs a session, not reachability."""
    checks = evaluate("r1", device_state("r1_ebgp_link_down"), expected_state(desired)["r1"])
    failed = [c for c in checks if not c.passed]
    assert [c.check for c in failed] == ["bgp session 10.0.14.2 (r4)"]
    via_r2 = next(c for c in checks if c.check == "bgp route 10.255.0.3/32 installed")
    assert via_r2.passed and "10.0.12.2" in via_r2.detail


def test_missing_and_unexpected_neighbors(desired):
    want = expected_state(desired)["r1"]
    state = device_state("r1_healthy")
    state["ospf_neighbors"] = {("10.255.0.9", "eth2"): "Full"}
    failed = {c.check: c.detail for c in evaluate("r1", state, want) if not c.passed}
    assert failed["ospf neighbor 10.255.0.2 on eth1"] == "not present"
    assert failed["ospf neighbor 10.255.0.9 on eth2"] == "unexpected neighbor (not in desired state)"
