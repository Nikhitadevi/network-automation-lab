"""Backups: cleaning/redaction, listing, and diffs between snapshots."""

import json

import pytest

from src import backup
from src.backup import clean_config, diff_backups, list_backups
from tests.conftest import fixture_text


def test_clean_config_drops_banner_lines():
    cleaned = clean_config(fixture_text("r1_healthy", "running_config.txt"))
    assert not cleaned.startswith(("Building", "Current"))
    assert "hostname r1" in cleaned
    assert cleaned.endswith("\n")


@pytest.mark.parametrize(
    "line, expected",
    [
        ("password zebra", "password <redacted>"),
        ("enable secret 5 $1$abc", "enable secret <redacted>"),
        (" neighbor 10.0.23.2 password Bgp-Secret", " neighbor 10.0.23.2 password <redacted>"),
        (" ip ospf message-digest-key 1 md5 S3cret", " ip ospf message-digest-key <redacted>"),  # the step-5 bug
    ],
)
def test_secrets_are_redacted(line, expected):
    assert clean_config(line) == expected + "\n"


def test_real_config_is_unchanged_by_redaction():
    text = clean_config(fixture_text("r1_healthy", "running_config.txt"))
    assert clean_config(text) == text


def _make_backup(root, stamp, configs, complete=True):
    folder = root / stamp
    folder.mkdir(parents=True)
    for name, text in configs.items():
        (folder / f"{name}.conf").write_text(text)
    manifest = {"timestamp": stamp, "devices": {n: {} for n in configs}}
    if complete is not None:
        manifest["complete"] = complete
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return folder


def test_list_backups_skips_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path)
    _make_backup(tmp_path, "2026-01-01_000000Z", {"r1": "x\n"}, complete=None)  # older manifest format
    _make_backup(tmp_path, "2026-01-02_000000Z", {"r1": "x\n"}, complete=False)
    _make_backup(tmp_path, "2026-01-03_000000Z", {"r1": "x\n"})
    assert [p.name for p in list_backups()] == ["2026-01-01_000000Z", "2026-01-03_000000Z"]
    assert len(list_backups(complete_only=False)) == 3


def test_diff_backups(tmp_path):
    old = _make_backup(tmp_path, "a", {"r1": "interface eth1\n ip ospf area 0\n", "r2": "same\n"})
    new = _make_backup(tmp_path, "b", {"r1": "interface eth1\n ip ospf area 0\n ip ospf cost 100\n", "r2": "same\n"})
    diffs = diff_backups(old, new)
    assert diffs["r2"] == []
    assert "+ ip ospf cost 100" in diffs["r1"]
