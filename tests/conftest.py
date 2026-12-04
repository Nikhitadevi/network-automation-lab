"""Shared test helpers. Device output in tests/fixtures/ was captured from the lab
(r1 healthy, and r1 with its eBGP link to r4 shut), so parsers are tested
against what FRR 10.6.2 actually prints."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from src.common import load_desired_state

FIXTURES = Path(__file__).parent / "fixtures"
REPO = Path(__file__).parent.parent


def fixture_text(*parts: str) -> str:
    return FIXTURES.joinpath(*parts).read_text()


@pytest.fixture
def desired():
    """The real desired state, as the tools load it."""
    return load_desired_state()


@pytest.fixture
def desired_yaml():
    """The raw desired_state.yml as a dict, to mutate for negative tests."""
    return yaml.safe_load((REPO / "inventory" / "desired_state.yml").read_text())


@pytest.fixture
def write_yaml(tmp_path):
    """Write a dict to a temp YAML file and return its path."""
    def _write(data: dict, name: str = "desired_state.yml") -> Path:
        path = tmp_path / name
        path.write_text(yaml.safe_dump(copy.deepcopy(data)))
        return path
    return _write
