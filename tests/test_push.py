"""push_device against a fake router: a session object that keeps a running config
and applies the commands it is sent, like vtysh would."""

import pytest

from src import push
from src.config import missing_commands, parse_paths
from src.connect import DeviceError
from src.generate import render
from tests.conftest import fixture_text


class FakeRouter:
    """Stands in for SSHSession. Applies config by re-rendering a config from paths."""

    def __init__(self, running: str, reject: str | None = None):
        self.paths = parse_paths(running)
        self.reject = reject
        self.sent: list[str] = []
        self.saved = False

    # context manager, like the real sessions
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def send_command(self, command, strip_prompt=True):
        assert command == "show running-config"
        return _render_paths(self.paths)

    def send_config(self, lines):
        if self.reject and self.reject in lines:
            raise DeviceError(f"fake: device rejected config: {self.reject}")
        self.sent += lines
        context: tuple = ()
        for line in lines:
            if line in ("exit", "exit-address-family"):
                context = context[:-1]
                continue
            if line.startswith("no "):
                target = (*context, line[3:])
                self.paths = [p for p in self.paths if p[: len(target)] != target]
                if line == "no description":
                    self.paths = [p for p in self.paths if not (p[:-1] == context and p[-1].startswith("description"))]
                continue
            path = (*context, line)
            if path not in self.paths:
                self.paths.append(path)
            if line.startswith(("interface ", "router ", "route-map ", "address-family ")):
                context = path

    def save(self):
        self.saved = True


def _render_paths(paths) -> str:
    return "\n".join(" " * (len(p) - 1) + p[-1] for p in paths) + "\n"


@pytest.fixture
def candidate(desired):
    return render("r1", desired)


def run(monkeypatch, router, candidate, **kwargs):
    monkeypatch.setattr(push, "open_session", lambda *a, **k: router)
    return push.push_device("r1", {}, candidate, dry_run=kwargs.pop("dry_run", False), transport="ssh", **kwargs)


def test_bare_router_is_fully_configured(monkeypatch, candidate):
    router = FakeRouter(fixture_text("r1_bare_running_config.txt"))
    result = run(monkeypatch, router, candidate)
    assert result.status == "changed"
    assert router.saved
    assert missing_commands(_render_paths(router.paths), candidate) == []


def test_second_push_is_a_no_op(monkeypatch, candidate):
    router = FakeRouter(fixture_text("r1_healthy", "running_config.txt"))
    result = run(monkeypatch, router, candidate)
    assert result.status == "unchanged"
    assert router.sent == [] and not router.saved


def test_dry_run_sends_nothing(monkeypatch, candidate):
    router = FakeRouter(fixture_text("r1_bare_running_config.txt"))
    result = run(monkeypatch, router, candidate, dry_run=True)
    assert result.status == "would-change"
    assert result.commands and router.sent == []


def test_merge_reports_drift_but_replace_removes_it(monkeypatch, candidate):
    drifted = fixture_text("r1_healthy", "running_config.txt").replace(
        " ip address 10.0.12.1/30\n", " ip address 10.0.12.1/30\n ip ospf cost 100\n")

    merge = run(monkeypatch, FakeRouter(drifted), candidate)
    assert merge.status == "unchanged"
    assert merge.extras == ["interface eth1 > ip ospf cost 100"]

    router = FakeRouter(drifted)
    replace = run(monkeypatch, router, candidate, replace=True)
    assert replace.status == "changed"
    assert router.sent == ["interface eth1", "no ip ospf cost 100", "exit"]
    assert ("interface eth1", "ip ospf cost 100") not in router.paths


def test_rejected_command_fails_the_device(monkeypatch, candidate):
    router = FakeRouter(fixture_text("r1_bare_running_config.txt"), reject="router bgp 65001")
    result = run(monkeypatch, router, candidate)
    assert result.status == "failed"
    assert "rejected" in result.error


def test_config_that_does_not_stick_fails_loudly(monkeypatch, candidate):
    class Forgetful(FakeRouter):
        def send_config(self, lines):  # accepts everything, applies nothing
            self.sent += lines

    result = run(monkeypatch, Forgetful(fixture_text("r1_bare_running_config.txt")), candidate)
    assert result.status == "failed"
    assert "config did not apply" in result.error
