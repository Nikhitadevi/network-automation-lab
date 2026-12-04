"""Compliance rules: loading and every rule type, against captured and crafted configs."""

import pytest

from src.common import InventoryError
from src.compliance import evaluate_rule, evaluate_rules, load_rules
from tests.conftest import fixture_text

R1_INTERFACES = {"eth1", "eth2", "eth3", "lo"}


def add_after(anchor: str, line: str):
    """A config edit that inserts `line` right after `anchor`."""
    return lambda config: config.replace(anchor, anchor + line)


@pytest.fixture
def rules():
    return load_rules()


@pytest.fixture
def healthy():
    return fixture_text("r1_healthy", "running_config.txt")


@pytest.fixture
def outputs():
    return {"show motd": fixture_text("motd.txt")}


def rule(rules, rule_id):
    return next(r for r in rules if r["id"] == rule_id)


def test_healthy_router_passes_every_rule(rules, healthy, outputs):
    results = evaluate_rules(rules, healthy, outputs, R1_INTERFACES)
    assert len(results) == 12
    assert [r.rule for r in results if not r.passed] == []


@pytest.mark.parametrize(
    "rule_id, change, detail",
    [
        ("no-shutdown-links", add_after(" ip address 10.0.12.1/30\n", " shutdown\n"), "found in: interface eth1"),
        ("host-ports-passive", lambda c: c.replace(" ip ospf passive\n", ""), "missing in: interface eth3"),
        ("core-links-p2p", lambda c: c.replace(" ip ospf network point-to-point\n", ""), "missing in: interface eth1"),
        ("interfaces-described", lambda c: c.replace(" description to-h1\n", ""), "missing in: interface eth3"),
        ("ebgp-links-no-ospf", add_after(" ip address 10.0.14.1/30\n", " ip ospf area 0\n"),
         "found in: interface eth2"),
        ("bgp-router-id", lambda c: c.replace(" bgp router-id 10.255.0.1\n", ""), "missing in: router bgp 65001"),
        ("ospf-router-id", lambda c: c.replace(" ospf router-id 10.255.0.1\n", ""), "missing in: router ospf"),
        ("integrated-config", lambda c: c.replace("service integrated-vtysh-config\n", ""), "no line matching"),
        ("ip-forwarding", add_after("hostname r1\n", "no ip forwarding\n"), "no ip forwarding"),
        ("ebgp-policy", lambda c: c.replace("  neighbor 10.0.14.2 route-map EBGP-OUT out\n", ""),
         "no route-map: 10.0.14.2 (out)"),
        ("no-unexpected-interfaces", lambda c: c + "interface eth9\n description rogue\nexit\n", "unexpected: eth9"),
    ],
)
def test_each_rule_catches_its_violation(rules, healthy, outputs, rule_id, change, detail):
    result = evaluate_rule(rule(rules, rule_id), change(healthy), outputs, R1_INTERFACES)
    assert not result.passed
    assert detail in result.detail


def test_banner_rule_reads_command_output(rules, healthy):
    r = rule(rules, "login-banner")
    assert evaluate_rule(r, healthy, {"show motd": fixture_text("motd.txt")}, R1_INTERFACES).passed
    default_motd = "Hello, this is FRRouting (version 10.6.2_git).\n"
    assert not evaluate_rule(r, healthy, {"show motd": default_motd}, R1_INTERFACES).passed


def test_router_ospf_block_missing_entirely_fails(rules, healthy):
    no_ospf = healthy.replace("router ospf\n ospf router-id 10.255.0.1\nexit\n", "")
    result = evaluate_rule(rule(rules, "ospf-router-id"), no_ospf, {}, R1_INTERFACES)
    assert not result.passed and "no block matching" in result.detail


def test_ebgp_policy_passes_without_bgp(rules):
    result = evaluate_rule(rule(rules, "ebgp-policy"), "hostname r1\n", {}, R1_INTERFACES)
    assert result.passed and result.detail == "no BGP configured"


@pytest.mark.parametrize(
    "content, message",
    [
        ("rules:\n  - {id: a, type: required, pattern: '['}\n", "bad regex"),
        ("rules:\n  - {id: a, type: magic}\n", "unknown type"),
        ("rules:\n  - {id: a, type: block_required, pattern: x}\n", "missing block"),
        ("rules:\n  - {id: a, type: interfaces_in_inventory}\n  - {id: a, type: interfaces_in_inventory}\n",
         "unique id"),
        ("rules: []\n", "no rules defined"),
    ],
)
def test_bad_rule_files_are_rejected(tmp_path, content, message):
    path = tmp_path / "rules.yml"
    path.write_text(content)
    with pytest.raises(InventoryError, match=message):
        load_rules(path)
