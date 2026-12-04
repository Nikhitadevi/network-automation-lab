"""Ansible filters that reuse the repo's Python logic, so both toolchains
work from the same desired_state.yml and derive the same expectations.

  {{ inventory_hostname | netlab_template_vars }}  variables for templates/frr.conf.j2
  {{ inventory_hostname | netlab_expected }}       what verify should find on the device
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.common import load_desired_state  # noqa: E402
from src.generate import template_vars  # noqa: E402
from src.verify import expected_state  # noqa: E402


def netlab_template_vars(hostname: str) -> dict:
    return template_vars(hostname, load_desired_state())


def netlab_expected(hostname: str) -> dict:
    """Expected state as plain lists/dicts (Ansible can't loop over sets or tuples)."""
    want = expected_state(load_desired_state())[hostname]
    return {
        "ospf_neighbors": [{"router_id": rid, "interface": ifname} for rid, ifname in sorted(want.ospf_neighbors)],
        "ospf_routes": sorted(want.ospf_routes),
        "bgp_peers": [{"ip": ip, "peer": peer} for ip, peer in sorted(want.bgp_peers.items())],
        "bgp_prefixes": sorted(want.bgp_prefixes),
        "bgp_fib": sorted(want.bgp_fib),
    }


class FilterModule:
    def filters(self):
        return {"netlab_template_vars": netlab_template_vars, "netlab_expected": netlab_expected}
