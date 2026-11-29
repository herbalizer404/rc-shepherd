"""Find the projects to serve and explain why the others are skipped."""

from __future__ import annotations

import fnmatch
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from rc_shepherd.config import Config, ServerOptions
from rc_shepherd.units import format_duration

HOME_REASON = "home folder: Claude Code never saves its trust, so Remote Control cannot run there"


class DiscoveryError(Exception):
    """Claude's state could not be read; callers keep their current projects."""


@dataclass
class Candidate:
    path: Path
    serve: bool
    reason: str
    last_activity: float | None = None
    options: ServerOptions | None = None

    @property
    def name(self) -> str:
        return self.path.name


def encode_project_path(path: str) -> str:
    """Name of the folder where Claude Code stores a project's transcripts."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def last_activity(cfg: Config, path: Path) -> float | None:
    folder = cfg.paths.transcripts_root / encode_project_path(str(path))
    times = []
    for transcript in folder.glob("*.jsonl"):
        try:
            times.append(transcript.stat().st_mtime)
        except OSError:
            continue
    return max(times) if times else None


def match_pattern(pattern: str, path: Path, home: Path) -> bool:
    if "/" in pattern or pattern.startswith("~"):
        if pattern == "~" or pattern.startswith("~/"):
            pattern = str(home) + pattern[1:]
        return fnmatch.fnmatchcase(str(path), pattern)
    return fnmatch.fnmatchcase(path.name, pattern)


def _first_match(patterns: list[str], path: Path, home: Path) -> str | None:
    return next((p for p in patterns if match_pattern(p, path, home)), None)


def _under_root(path: Path, roots: list[Path], depth: int, include_roots: bool = True) -> bool:
    """Below a root (or the root itself with `include_roots`), within `depth` levels (0 = any),
    outside hidden folders.

    Hidden folders hold tool state, such as the git worktrees Claude Code creates under
    `.claude/worktrees`: their sessions belong to the project above them.
    """
    for root in roots:
        try:
            parts = path.relative_to(root).parts
        except ValueError:
            continue
        if (parts or include_roots) and (depth == 0 or len(parts) <= depth) \
                and not any(p.startswith(".") for p in parts):
            return True
    return False


def _scan_roots(roots: list[Path], depth: int) -> set[Path]:
    found: set[Path] = set()
    level = [r for r in roots if r.is_dir()]
    for _ in range(depth):
        nxt = []
        for folder in level:
            try:
                children = [c for c in folder.iterdir() if c.is_dir() and not c.name.startswith(".")]
            except OSError:
                continue
            found.update(children)
            nxt.extend(children)
        level = nxt
    return found


def load_trusted(cfg: Config) -> dict[str, dict]:
    try:
        data = json.loads(cfg.paths.claude_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DiscoveryError(f"cannot read {cfg.paths.claude_json}: {exc}") from exc
    projects = data.get("projects") if isinstance(data, dict) else None
    if not isinstance(projects, dict):
        raise DiscoveryError(f"{cfg.paths.claude_json} has no projects table")
    return projects


def discover(cfg: Config, now: float | None = None) -> list[Candidate]:
    """Every candidate project, sorted by path, with the decision and its reason."""
    now = time.time() if now is None else now
    d = cfg.discovery
    known = load_trusted(cfg)
    declared = {e.path: e for e in cfg.projects}

    paths = set(declared)
    if d.mode == "auto":
        # Claude's own list of projects decides; a finite depth also walks the roots,
        # so `list` shows folders Claude does not know yet.
        paths |= {Path(k) for k in known if _under_root(Path(k), d.roots, d.depth, d.include_roots)}
        if d.depth:
            paths |= _scan_roots(d.roots, d.depth)

    candidates = []
    for path in sorted(paths):
        entry = declared.get(path)
        activity = last_activity(cfg, path)
        trusted = isinstance(known.get(str(path)), dict) and known[str(path)].get("hasTrustDialogAccepted") is True
        reason = None
        if entry is not None and not entry.enabled:
            reason = "disabled in config"
        elif path == cfg.paths.home:
            reason = HOME_REASON
        elif entry is None and (pattern := _first_match(d.deny, path, cfg.paths.home)):
            reason = f"deny: {pattern}"
        elif entry is None and d.allow and not _first_match(d.allow, path, cfg.paths.home):
            reason = "not in allow list"
        elif not path.is_dir():
            reason = "missing directory"
        elif d.require_trust and not trusted:
            reason = "untrusted: run `claude` there once"
        elif entry is None and d.require_history and activity is None:
            reason = "no Claude sessions"
        elif entry is None and d.active_within is not None and activity is not None \
                and now - activity > d.active_within:
            reason = f"inactive for {format_duration(now - activity)}"
        if reason:
            candidates.append(Candidate(path, False, reason, activity))
        else:
            why = "declared in config" if entry else "has Claude sessions" if activity else "found under root"
            candidates.append(Candidate(path, True, why, activity, cfg.options_for(path)))

    if d.max_servers:
        served = sorted((c for c in candidates if c.serve), key=lambda c: c.last_activity or 0, reverse=True)
        for extra in served[d.max_servers:]:
            extra.serve, extra.options = False, None
            extra.reason = f"max_servers ({d.max_servers}) reached"
    return candidates
