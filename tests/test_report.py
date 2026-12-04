"""Report: parsers for the report-only tables, and the full collect + render path
against a fake session that answers with r1's recorded output."""

import pytest

from src import report
from src.compliance import load_rules
from src.report import (
    bgp_peer_rows,
    collect_device,
    ospf_neighbor_rows,
    parse_interfaces,
    parse_route_summary,
    render_reports,
    summarize,
)
from tests.conftest import fixture_text

RECORDED = {
    "show ip ospf neighbor json": "ospf_neighbors.json",
    "show ip route ospf json": "ospf_routes.json",
    "show bgp ipv4 unicast summary json": "bgp_summary.json",
    "show bgp ipv4 unicast json": "bgp_table.json",
    "show ip route bgp json": "bgp_fib.json",
    "show interface brief json": "interfaces.json",
    "show ip route summary json": "route_summary.json",
    "show version": "version.txt",
    "show running-config": "running_config.txt",
}


class RecordedRouter:
    """Answers show commands with r1's recorded output (healthy unless overridden)."""

    def __init__(self, overrides: dict[str, str] | None = None):
        self.overrides = overrides or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def send_command(self, command, strip_prompt=True):
        if command in self.overrides:
            return self.overrides[command]
        if command == "show motd":
            return fixture_text("motd.txt")
        return fixture_text("r1_healthy", RECORDED[command])


@pytest.fixture
def collect(monkeypatch, desired):
    def _collect(router):
        monkeypatch.setattr(report, "open_session", lambda *a, **k: router)
        return collect_device("r1", {"host": "172.20.20.11"}, desired, load_rules(), "ssh")
    return _collect


def test_parse_interfaces_keeps_ipv4_and_adds_descriptions():
    rows = parse_interfaces(fixture_text("r1_healthy", "interfaces.json"), {"eth2": "ebgp-to-r4"})
    by_name = {r["name"]: r for r in rows}
    assert by_name["eth2"]["addresses"] == "10.0.14.1/30"      # link-local IPv6 dropped
    assert by_name["eth2"]["description"] == "ebgp-to-r4"
    assert by_name["eth0"]["description"] == "management"
    assert all(r["status"] == "up" for r in rows)


def test_parse_route_summary_skips_empty_protocols_and_adds_total():
    rows = parse_route_summary(fixture_text("r1_healthy", "route_summary.json"))
    protocols = [r["protocol"] for r in rows]
    assert "ibgp" not in protocols                              # 0 routes in steady state
    assert protocols[-1] == "total"
    assert next(r for r in rows if r["protocol"] == "ebgp")["fib"] == 3


def test_neighbor_tables():
    assert ospf_neighbor_rows(fixture_text("r1_healthy", "ospf_neighbors.json"))[0]["interface"] == "eth1"
    peers = bgp_peer_rows(fixture_text("r1_healthy", "bgp_summary.json"))
    assert [p["address"] for p in peers] == ["10.0.14.2", "10.255.0.2"]   # sorted as IPs
    assert {p["state"] for p in peers} == {"Established"}


def test_healthy_router_end_to_end(collect):
    state = collect(RecordedRouter())
    assert not state.error
    assert state.checks_passed == len(state.checks) == 13
    assert state.rules_passed == len(state.rules) == 12
    assert state.missing == [] and state.extra == []
    assert state.healthy
    assert state.version.startswith("FRRouting 10.6.2")


def test_degraded_router_is_flagged(collect):
    down = {cmd: fixture_text("r1_ebgp_link_down", RECORDED[cmd])
            for cmd in RECORDED if cmd not in ("show interface brief json", "show ip route summary json",
                                                "show version")}
    state = collect(RecordedRouter(down))
    assert not state.healthy
    assert [c.check for c in state.checks if not c.passed] == ["bgp session 10.0.14.2 (r4)"]


def test_unparseable_output_is_reported_not_raised(collect):
    state = collect(RecordedRouter({"show interface brief json": "% Unknown command"}))
    assert state.error.startswith("could not parse device output")


def test_html_is_escaped_and_markdown_cells_are_safe(collect):
    state = collect(RecordedRouter())
    state.interfaces[1]["description"] = "<script>alert(1)</script> | pipe"
    out = render_reports([state], summarize([state]), "2026-01-01 00:00 UTC", 1.0)
    assert "<script>alert(1)</script>" not in out["html"]
    assert "&lt;script&gt;" in out["html"]
    assert "\\| pipe" in out["md"]                              # a raw | would break the table row
    assert "13/13" in out["html"] and "12/12" in out["md"]
