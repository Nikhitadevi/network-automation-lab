"""Ansible inventory plugin: hosts from the repo's inventory/devices.yml."""

from __future__ import annotations

import sys
from pathlib import Path

from ansible.errors import AnsibleParserError
from ansible.plugins.inventory import BaseInventoryPlugin

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.common import InventoryError, load_devices  # noqa: E402

DOCUMENTATION = """
    name: netlab
    short_description: Routers from inventory/devices.yml
    description: Reads the lab's devices.yml so Ansible and the Python tools share one host list.
    options:
      plugin:
        description: Must be netlab.
        required: true
        choices: [netlab]
"""


class InventoryModule(BaseInventoryPlugin):
    NAME = "netlab"

    def verify_file(self, path):
        return super().verify_file(path) and path.endswith("netlab.yml")

    def parse(self, inventory, loader, path, cache=True):
        super().parse(inventory, loader, path, cache)
        self._read_config_data(path)
        try:
            devices = load_devices()
        except InventoryError as e:
            raise AnsibleParserError(str(e)) from e
        self.inventory.add_group("routers")
        for name, device in devices.items():
            self.inventory.add_host(name, group="routers")
            self.inventory.set_variable(name, "ansible_host", device["host"])
            self.inventory.set_variable(name, "ansible_port", device.get("port", 22))
