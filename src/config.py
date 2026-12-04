"""Parse and compare FRR configs as text.

FRR configs are two levels deep: a top-level line (`hostname r1`,
`interface eth1`, `router ospf`) optionally followed by indented child
lines and an `exit`. Comparing by block lets a push send only what is
missing, inside the right context.
"""

from __future__ import annotations

import difflib

# Lines that carry no configuration, or only take effect at daemon startup.
_SKIP_PREFIXES = ("frr version", "Building configuration", "Current configuration")
_STARTUP_ONLY = ("frr defaults",)


def normalize(config: str) -> list[str]:
    """Config lines without comments, separators, banners and trailing spaces."""
    lines = []
    for raw in config.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped in ("!", "end") or stripped.startswith(_SKIP_PREFIXES):
            continue
        lines.append(line)
    return lines


def parse_blocks(config: str) -> dict[str, list[str]]:
    """{top-level line: [child lines]}, in config order. `exit` lines are dropped."""
    blocks: dict[str, list[str]] = {}
    current = None
    for line in normalize(config):
        if line.strip() == "exit":
            current = None
        elif line.startswith(" ") and current is not None:
            blocks[current].append(line.strip())
        else:
            current = line.strip()
            blocks.setdefault(current, [])
    return blocks


def missing_commands(running: str, candidate: str) -> list[str]:
    """Config-mode commands that add whatever `candidate` has and `running` lacks."""
    have, want = parse_blocks(running), parse_blocks(candidate)
    commands: list[str] = []
    for header, children in want.items():
        if header.startswith(_STARTUP_ONLY):
            continue
        present = have.get(header)
        if not children:
            if present is None:
                commands.append(header)
            continue
        needed = children if present is None else [c for c in children if c not in present]
        if needed:
            commands += [header, *needed, "exit"]
    return commands


def negate(line: str) -> str:
    """The command that removes a config line."""
    if line.startswith("no "):
        return line[3:]
    if line.startswith("description "):
        return "no description"  # FRR rejects "no description <text>"
    return f"no {line}"


def removal_commands(running: str, candidate: str) -> list[str]:
    """Config-mode commands that remove whatever `running` has and `candidate` lacks."""
    have, want = parse_blocks(running), parse_blocks(candidate)
    commands: list[str] = []
    for header, children in have.items():
        if header.startswith(_STARTUP_ONLY):
            continue
        if header in want:
            extra = [c for c in children if c not in want[header]]
            if extra:
                commands += [header, *map(negate, extra), "exit"]
        elif header.startswith("interface "):
            # Physical interfaces can't be deleted; clear their config instead.
            if children:
                commands += [header, *map(negate, children), "exit"]
        else:
            commands.append(negate(header))  # e.g. "no router bgp 65001"
    return commands


def extra_lines(running: str, candidate: str) -> list[str]:
    """Lines in `running` that `candidate` does not have (drift a merge push won't remove)."""
    have, want = parse_blocks(running), parse_blocks(candidate)
    extras = []
    for header, children in have.items():
        if header not in want:
            extras.append(header)
            extras += [f"  {c}" for c in children]
            continue
        extras += [f"{header} > {c}" for c in children if c not in want[header]]
    return extras


def unified_diff(running: str, candidate: str, name: str) -> list[str]:
    return list(
        difflib.unified_diff(
            normalize(running), normalize(candidate),
            fromfile=f"{name} (running)", tofile=f"{name} (desired)", lineterm="",
        )
    )
