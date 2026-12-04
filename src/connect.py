"""Management sessions to routers.

Two transports share one interface (send_command / send_config / save):
  ssh     Netmiko over SSH to the management IP; lands in vtysh. The default,
          and how you would manage real hardware.
  docker  `docker exec <container> vtysh -c ...`. Lab-only fallback for
          debugging when SSH is broken.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess

from dotenv import load_dotenv
from netmiko import ConnectHandler
from netmiko.exceptions import (
    ConfigInvalidException,
    NetmikoAuthenticationException,
    NetmikoTimeoutException,
)

from src.common import ROOT

log = logging.getLogger(__name__)

# What vtysh prints when it rejects a command.
ERROR_PATTERN = r"% ?(Unknown command|Invalid input|Ambiguous command|Command incomplete)"


class DeviceError(RuntimeError):
    """A device could not be reached, or it rejected a command."""


def credentials() -> tuple[str, str]:
    load_dotenv(ROOT / ".env")
    user, password = os.environ.get("LAB_USER"), os.environ.get("LAB_PASSWORD")
    if not user or not password:
        raise DeviceError("LAB_USER and LAB_PASSWORD must be set (copy .env.example to .env)")
    return user, password


class SSHSession:
    def __init__(self, name: str, device: dict):
        self.name = name
        self.device = device
        self.conn = None

    def __enter__(self) -> "SSHSession":
        user, password = credentials()
        host, port = self.device["host"], self.device.get("port", 22)
        log.debug("%s: connecting to %s:%s as %s", self.name, host, port, user)
        try:
            self.conn = ConnectHandler(
                device_type=self.device.get("device_type", "cisco_ios"),
                host=host,
                port=port,
                username=user,
                password=password,
                conn_timeout=self.device.get("conn_timeout", 10),
            )
        except NetmikoAuthenticationException:
            raise DeviceError(f"{self.name}: authentication failed for user '{user}'") from None
        except NetmikoTimeoutException:
            raise DeviceError(f"{self.name}: no SSH response from {host}:{port}") from None
        return self

    def __exit__(self, *exc) -> None:
        if self.conn:
            self.conn.disconnect()

    def send_command(self, command: str, strip_prompt: bool = True) -> str:
        """Run a show command. Pass strip_prompt=False when output may not end in a
        newline (e.g. FRR's `show motd`): Netmiko would strip it along with the prompt."""
        log.debug("%s: > %s", self.name, command)
        return self.conn.send_command(command, strip_prompt=strip_prompt)

    def send_config(self, lines: list[str]) -> str:
        log.debug("%s: config lines:\n%s", self.name, "\n".join(lines))
        try:
            return self.conn.send_config_set(lines, error_pattern=ERROR_PATTERN)
        except ConfigInvalidException as e:
            raise DeviceError(f"{self.name}: device rejected config: {e}") from None

    def save(self) -> None:
        output = self.conn.save_config()
        if "[OK]" not in output:
            raise DeviceError(f"{self.name}: write memory did not report [OK]:\n{output}")


class DockerSession:
    def __init__(self, name: str, device: dict):
        self.name = name
        self.container = device.get("container") or f"clab-netauto-{name}"

    def __enter__(self) -> "DockerSession":
        return self

    def __exit__(self, *exc) -> None:
        pass

    def _vtysh(self, *commands: str) -> str:
        args = ["docker", "exec", self.container, "vtysh"]
        for command in commands:
            args += ["-c", command]
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise DeviceError(f"{self.name}: docker exec failed: {e}") from None
        output = result.stdout + result.stderr
        if result.returncode != 0 or re.search(ERROR_PATTERN, output):
            raise DeviceError(f"{self.name}: vtysh error (exit {result.returncode}): {output.strip()}")
        return output

    def send_command(self, command: str, strip_prompt: bool = True) -> str:
        return self._vtysh(command)  # no prompt to strip with docker exec

    def send_config(self, lines: list[str]) -> str:
        return self._vtysh("configure terminal", *lines)

    def save(self) -> None:
        if "[OK]" not in self._vtysh("write memory"):
            raise DeviceError(f"{self.name}: write memory did not report [OK]")


TRANSPORTS = {"ssh": SSHSession, "docker": DockerSession}


def open_session(name: str, device: dict, transport: str = "ssh"):
    """Return a session context manager for one device."""
    return TRANSPORTS[transport](name, device)
