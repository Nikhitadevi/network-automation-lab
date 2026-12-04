"""Parse and compare FRR configs as text.

FRR configs nest by indentation: `router bgp 65001` contains
` address-family ipv4 unicast`, which contains `  network ...`. Each config
line is turned into a *path*, the tuple of its enclosing headers plus itself:

    ("router bgp 65001", "address-family ipv4 unicast", "network 10.255.0.1/32")

Comparing sets of paths tells us exactly which lines are missing or extra,
and the path says which context to enter to add or remove each one.
"""

from __future__ import annotations

import difflib

Path = tuple[str, ...]

# Lines that carry no configuration, or only take effect at daemon startup.
_SKIP_PREFIXES = ("frr version", "Building configuration", "Current configuration")
_STARTUP_ONLY = ("frr defaults",)
# Lines that close a context rather than configure anything.
_EXITS = ("exit", "exit-address-family", "exit-vrf")
# Contexts that can't be deleted as a whole; clear their contents line by line.
_KEEP_HEADERS = ("interface ", "address-family ")
# Commands that enter a sub-mode even when nothing is configured inside it
# (e.g. `route-map X permit 20` with no match lines).
_CONTEXT_COMMANDS = ("interface ", "router ", "route-map ", "address-family ", "vrf ", "key chain ")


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


def parse_paths(config: str) -> list[Path]:
    """Every config line as a path of (enclosing headers..., line), in config order."""
    paths: list[Path] = []
    stack: list[tuple[int, str]] = []  # (indent, header) of the open contexts
    for line in normalize(config):
        indent = len(line) - len(line.lstrip())
        text = line.strip()
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if text in _EXITS:
            continue
        path = tuple(h for _, h in stack) + (text,)
        if path not in paths:
            paths.append(path)
        stack.append((indent, text))
    return paths


def parse_blocks(config: str) -> dict[str, list[str]]:
    """{top-level line: [every line nested under it, any depth]}, in config order."""
    blocks: dict[str, list[str]] = {}
    for path in parse_paths(config):
        blocks.setdefault(path[0], [])
        if len(path) > 1:
            blocks[path[0]].append(path[-1])
    return blocks


def _exit_for(header: str) -> str:
    return "exit-address-family" if header.startswith("address-family ") else "exit"


def _commands(paths: list[Path], line_for, headers: set[Path]) -> list[str]:
    """Walk `paths` in order, entering and leaving contexts so each line lands in the
    right place. `line_for(path)` gives the command; `headers` are paths that open a
    context when sent (so the following lines are already inside it)."""
    commands: list[str] = []
    context: Path = ()
    for path in paths:
        parent = path[:-1]
        common = 0
        while common < min(len(context), len(parent)) and context[common] == parent[common]:
            common += 1
        for header in reversed(context[common:]):
            commands.append(_exit_for(header))
        commands += list(parent[common:])
        context = parent
        command = line_for(path)
        commands.append(command)
        if path in headers or command.startswith(_CONTEXT_COMMANDS):
            context = path
    for header in reversed(context):
        commands.append(_exit_for(header))
    return commands


def _header_paths(paths: list[Path]) -> set[Path]:
    """Paths that have lines nested under them."""
    return {p[:i] for p in paths for i in range(1, len(p))}


def missing_paths(running: str, candidate: str) -> list[Path]:
    have = set(parse_paths(running))
    return [p for p in parse_paths(candidate) if p not in have and not p[0].startswith(_STARTUP_ONLY)]


def extra_paths(running: str, candidate: str) -> list[Path]:
    want = set(parse_paths(candidate))
    return [p for p in parse_paths(running) if p not in want and not p[0].startswith(_STARTUP_ONLY)]


def missing_commands(running: str, candidate: str) -> list[str]:
    """Config-mode commands that add whatever `candidate` has and `running` lacks."""
    want = parse_paths(candidate)
    return _commands(missing_paths(running, candidate), lambda p: p[-1], _header_paths(want))


def negate(line: str) -> str:
    """The command that removes a config line."""
    if line.startswith("no "):
        return line[3:]
    if line.startswith("description "):
        return "no description"  # FRR rejects "no description <text>"
    return f"no {line}"


def removal_commands(running: str, candidate: str) -> list[str]:
    """Config-mode commands that remove whatever `running` has and `candidate` lacks.

    A whole extra block (e.g. `router bgp 65001`, `route-map X permit 10`) is removed
    with one `no` command. Interfaces and address-families can't be deleted that way,
    so their extra lines are removed one by one.
    """
    extras = extra_paths(running, candidate)
    extra_set = set(extras)
    removable_blocks = {p for p in extras if not p[-1].startswith(_KEEP_HEADERS)}
    to_remove = []
    for path in extras:
        # Covered by removing an enclosing block?
        if any(path[:i] in removable_blocks for i in range(1, len(path))):
            continue
        # A kept header (interface, address-family) itself is never negated.
        if path[-1].startswith(_KEEP_HEADERS) and path in extra_set:
            continue
        to_remove.append(path)
    return _commands(to_remove, lambda p: negate(p[-1]), set())


def extra_lines(running: str, candidate: str) -> list[str]:
    """Lines in `running` that `candidate` does not have (drift a merge push won't remove)."""
    return [" > ".join(p) for p in extra_paths(running, candidate)]


def unified_diff(running: str, candidate: str, name: str) -> list[str]:
    return list(
        difflib.unified_diff(
            normalize(running), normalize(candidate),
            fromfile=f"{name} (running)", tofile=f"{name} (desired)", lineterm="",
        )
    )
