"""Comment-preserving edits of [[project]] entries for `enable` / `disable`."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from rc_shepherd.config import ConfigError, expand

_HEADER = re.compile(r"^\s*\[")
_PROJECT = re.compile(r"^\s*\[\[\s*project\s*\]\]\s*(#.*)?$")
_ENABLED = re.compile(r"^(\s*)enabled\s*=.*$")


def _blocks(lines: list[str]) -> list[tuple[int, int]]:
    """(start, end) line ranges of every [[project]] block."""
    blocks, start = [], None
    for i, line in enumerate(lines):
        if _HEADER.match(line):
            if start is not None:
                blocks.append((start, i))
                start = None
            if _PROJECT.match(line):
                start = i
    if start is not None:
        blocks.append((start, len(lines)))
    return blocks


def _block_path(lines: list[str], block: tuple[int, int], home: Path) -> Path | None:
    try:
        data = tomllib.loads("\n".join(lines[block[0] + 1:block[1]]))
    except tomllib.TOMLDecodeError:
        return None
    raw = data.get("path")
    if not isinstance(raw, str):
        return None
    try:
        return expand(raw, home)
    except ConfigError:
        return None


def set_enabled(text: str, path: Path, enabled: bool, home: Path) -> tuple[str, str]:
    """New file content and a summary of the change."""
    lines = text.splitlines()
    value = "true" if enabled else "false"
    for block in _blocks(lines):
        if _block_path(lines, block, home) != path:
            continue
        start, end = block
        for i in range(start + 1, end):
            if (m := _ENABLED.match(lines[i])):
                lines[i] = f"{m.group(1)}enabled = {value}"
                return "\n".join(lines) + "\n", f"updated [[project]] {path}: enabled = {value}"
        insert = end
        while insert > start + 1 and not lines[insert - 1].strip():
            insert -= 1
        lines.insert(insert, f"enabled = {value}")
        return "\n".join(lines) + "\n", f"updated [[project]] {path}: enabled = {value}"
    display = "~/" + str(path.relative_to(home)) if path.is_relative_to(home) else str(path)
    block = ["", "[[project]]", f"path = {json.dumps(display)}"]
    if not enabled:
        block.append("enabled = false")
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines + block) + "\n", f"added [[project]] {path}" + ("" if enabled else " (disabled)")
