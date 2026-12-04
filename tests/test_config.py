"""Config parsing, diffing, and the commands generated to add or remove lines."""

from src.config import (
    extra_lines,
    missing_commands,
    negate,
    normalize,
    parse_blocks,
    parse_paths,
    removal_commands,
)
from src.generate import render
from tests.conftest import fixture_text

BGP_SNIPPET = """\
router bgp 65001
 bgp router-id 10.255.0.1
 neighbor 10.0.14.2 remote-as 65002
 !
 address-family ipv4 unicast
  network 10.255.0.1/32
  neighbor 10.0.14.2 route-map EBGP-IN in
 exit-address-family
exit
!
router ospf
 ospf router-id 10.255.0.1
exit
"""


def test_normalize_drops_banners_comments_and_end():
    text = "Building configuration...\n\nCurrent configuration:\n!\nfrr version 10.6.2\nhostname r1\n !\nend\n"
    assert normalize(text) == ["hostname r1"]


def test_parse_paths_handles_three_levels_of_nesting():
    paths = parse_paths(BGP_SNIPPET)
    assert ("router bgp 65001", "neighbor 10.0.14.2 remote-as 65002") in paths
    assert ("router bgp 65001", "address-family ipv4 unicast", "network 10.255.0.1/32") in paths
    # exit / exit-address-family close contexts; router ospf is top level again
    assert ("router ospf", "ospf router-id 10.255.0.1") in paths
    assert not any(p[-1].startswith("exit") for p in paths)


def test_parse_blocks_flattens_children():
    blocks = parse_blocks(BGP_SNIPPET)
    assert "network 10.255.0.1/32" in blocks["router bgp 65001"]
    assert blocks["router ospf"] == ["ospf router-id 10.255.0.1"]


def test_identical_configs_need_no_commands():
    running = fixture_text("r1_healthy", "running_config.txt")
    assert missing_commands(running, running) == []
    assert removal_commands(running, running) == []
    assert extra_lines(running, running) == []


def test_bare_router_gets_everything_in_the_right_context(desired):
    bare = fixture_text("r1_bare_running_config.txt")
    cmds = missing_commands(bare, render("r1", desired))
    # hostname and frr defaults are already there / startup-only
    assert "hostname r1" not in cmds
    assert not any(c.startswith("frr defaults") for c in cmds)
    # network statements go inside the address-family, which is closed before leaving router bgp
    i = cmds.index("router bgp 65001")
    af = cmds.index("address-family ipv4 unicast", i)
    assert cmds.index("network 10.255.0.1/32") > af
    assert cmds.index("exit-address-family") > cmds.index("network 192.168.1.0/24")
    # an empty route-map still opens a context, so it must be exited before the next one
    j = cmds.index("route-map EBGP-IN permit 20")
    assert cmds[j + 1] == "exit"
    # every context that is entered is left again
    opened = sum(c.startswith(("interface ", "router ", "route-map ")) for c in cmds)
    assert cmds.count("exit") == opened


def test_single_missing_line_is_sent_inside_its_block():
    running = "interface eth3\n description to-h1\n ip address 192.168.1.1/24\nexit\n"
    candidate = running.replace(" ip address 192.168.1.1/24\n", " ip address 192.168.1.1/24\n ip ospf passive\n")
    assert missing_commands(running, candidate) == ["interface eth3", "ip ospf passive", "exit"]


def test_negate():
    assert negate("ip ospf cost 100") == "no ip ospf cost 100"
    assert negate("no ip forwarding") == "ip forwarding"
    assert negate("description temp") == "no description"  # FRR rejects "no description <text>"


def test_removal_of_drift_lines():
    candidate = "interface eth1\n description to-r2\n ip address 10.0.12.1/30\nexit\n"
    running = (
        "interface eth1\n description to-r2\n ip address 10.0.12.1/30\n ip ospf cost 100\nexit\n"
        "interface eth9\n description rogue\n ip address 10.99.99.1/24\nexit\n"
        "route-map TEMP permit 10\n match ip address prefix-list X\nexit\n"
    )
    assert removal_commands(running, candidate) == [
        "interface eth1", "no ip ospf cost 100", "exit",
        # physical interfaces can't be deleted: clear their lines instead
        "interface eth9", "no description", "no ip address 10.99.99.1/24", "exit",
        # a whole extra block goes with one command (its children are not listed)
        "no route-map TEMP permit 10",
    ]
    assert extra_lines(running, candidate)[0] == "interface eth1 > ip ospf cost 100"


def test_removal_inside_address_family():
    candidate = BGP_SNIPPET
    running = BGP_SNIPPET.replace("  network 10.255.0.1/32\n", "  network 10.255.0.1/32\n  network 10.9.9.0/24\n")
    assert removal_commands(running, candidate) == [
        "router bgp 65001", "address-family ipv4 unicast", "no network 10.9.9.0/24",
        "exit-address-family", "exit",
    ]


def test_migration_from_ospf_ring_to_bgp(desired):
    """The step-7 migration: the inter-AS link loses OSPF and its old description."""
    before = fixture_text("r1_healthy", "running_config.txt").replace(
        "interface eth2\n description ebgp-to-r4\n ip address 10.0.14.1/30\n",
        "interface eth2\n description to-r4\n ip address 10.0.14.1/30\n ip ospf area 0\n",
    )
    removals = removal_commands(before, render("r1", desired))
    assert removals == ["interface eth2", "no description", "no ip ospf area 0", "exit"]
