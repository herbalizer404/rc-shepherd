"""The supervisor: one `claude remote-control` child per served project."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from rc_shepherd import procscan
from rc_shepherd.config import Config, ConfigError, ServerOptions, UnsafeStateDir, load_config, private_dir

__all__ = ["Supervisor", "UnsafeStateDir", "request"]
from rc_shepherd.discovery import DiscoveryError, discover, encode_project_path, last_activity
from rc_shepherd.units import format_duration

ANSI_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]|\r")
RECENT_LINES = 64
# What `claude remote-control` prints when it has no valid claude.ai login.
LOGIN_RE = re.compile(r"must be logged in|not logged in|claude auth login|run /login|"
                      r"token (?:has )?expired|authentication_error|invalid api key", re.IGNORECASE)
LOGIN_ERROR = "not logged in to Claude: run `claude auth login`"
PUMP_JOIN = 1.0  # seconds reap waits for the last output of an exited server
IDLE_CHECK_EVERY = 30.0  # seconds between two idle checks of an outdated server


def clean_line(raw: str) -> str:
    return ANSI_RE.sub("", raw).replace("\xa0", " ").strip()


class Logger:
    """Writes text or JSON lines; `records` keeps them for tests."""

    def __init__(self, fmt: str = "text", stream=None, wall=time.time):
        self.fmt = fmt
        self.stream = stream if stream is not None else sys.stdout
        self.wall = wall
        self.lock = threading.Lock()

    def __call__(self, message: str, project: str | None = None, level: str = "info") -> None:
        if self.fmt == "json":
            record = {"ts": round(self.wall(), 3), "level": level, "project": project, "msg": message}
            line = json.dumps(record, ensure_ascii=False)
        else:
            prefix = f"[{project}] " if project else ""
            marker = "" if level == "info" else f"{level.upper()}: "
            line = f"{marker}{prefix}{message}"
        with self.lock:
            print(line, file=self.stream, flush=True)


def build_command(claude_bin: str, path: Path, opts: ServerOptions) -> list[str]:
    name = opts.name_template.format(name=path.name, parent=path.parent.name, host=socket.gethostname())
    cmd = [claude_bin, "remote-control", "--spawn", opts.spawn, "--capacity", str(opts.capacity), "--name", name]
    if opts.permission_mode:
        cmd += ["--permission-mode", opts.permission_mode]
    if opts.settings:
        cmd += ["--settings", str(Path(opts.settings).expanduser())]
    if opts.chrome:
        cmd.append("--chrome" if opts.chrome == "on" else "--no-chrome")
    return cmd + list(opts.extra_args)


def restart_dir(state_file: Path) -> Path:
    return state_file.parent / "requests"


@dataclass
class Child:
    path: Path
    options: ServerOptions
    proc: subprocess.Popen | None = None
    running_options: ServerOptions | None = None
    started_at: float = 0.0
    restarts: int = 0
    failures: int = 0
    next_start: float = 0.0
    status: str = "pending"
    last_error: str = ""
    external_pid: int | None = None
    memory_wait: bool = False
    binary: str = ""
    outdated: bool = False
    login_failed: bool = False
    notified: bool = False
    pump: threading.Thread | None = None
    next_idle_check: float = 0.0

    @property
    def name(self) -> str:
        return self.path.name


class Supervisor:
    def __init__(self, cfg: Config, env: dict[str, str] | None = None, log=None,
                 clock=time.monotonic, wall=time.time, proc_root=Path("/proc")):
        self.cfg = cfg
        self.env = dict(os.environ) if env is None else env
        self.log = log or Logger(cfg.supervisor.log_format)
        self.clock = clock
        self.wall = wall
        self.proc_root = proc_root
        self.children: dict[Path, Child] = {}
        self.hooks: list[subprocess.Popen] = []
        self.stopping = False
        self.reload_requested = False
        self.next_discovery = 0.0
        self.claude_binary = ""

    def resolve_claude(self) -> str:
        """The real file behind `claude_bin`: changes when Claude Code updates itself."""
        found = shutil.which(self.cfg.supervisor.claude_bin, path=self.env.get("PATH"))
        return os.path.realpath(found) if found else ""

    # -- processes ---------------------------------------------------------
    def start(self, child: Child) -> None:
        sup = self.cfg.supervisor
        if sup.min_free_memory:
            available = procscan.mem_available(self.proc_root)
            if available is not None and available < sup.min_free_memory:
                if not child.memory_wait:
                    self.log(f"waiting for memory ({available // 2**20} MiB available)", child.name, "warning")
                child.memory_wait = True
                child.status = "waiting for memory"
                return
        child.memory_wait = False
        cmd = build_command(sup.claude_bin, child.path, child.options)
        try:
            child.proc = subprocess.Popen(
                cmd, cwd=child.path, env={**self.env, **dict(child.options.env)},
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, errors="replace", start_new_session=True,
            )
        except OSError as exc:
            child.proc = None
            child.last_error = f"cannot start: {exc}"
            self.log(child.last_error, child.name, "error")
            self._schedule_retry(child, 0.0, None)
            return
        child.running_options = child.options
        child.started_at = self.clock()
        child.status = "running"
        child.binary = self.resolve_claude()
        child.outdated = False
        child.login_failed = False
        self.log(f"started (pid {child.proc.pid}): {shlex.join(cmd[1:])}", child.name)
        child.pump = threading.Thread(target=self._pump, args=(child, child.proc), daemon=True)
        child.pump.start()

    def _pump(self, child: Child, proc: subprocess.Popen) -> None:
        # The CLI redraws its status screen in place: log each line once while
        # it stays among the recent ones, so only changes reach the journal.
        recent: dict[str, None] = {}
        name = child.name
        for raw in proc.stdout:
            line = clean_line(raw)
            if not line:
                continue
            if LOGIN_RE.search(line) and child.proc is proc:
                child.login_failed = True
            if line in recent:
                recent.pop(line)
            else:
                self.log(line, name)
            recent[line] = None
            if len(recent) > RECENT_LINES:
                recent.pop(next(iter(recent)))

    def stop_children(self, children: list[Child]) -> None:
        """SIGTERM every server at once, then SIGKILL the ones still running."""
        running = []
        for child in children:
            proc, child.proc = child.proc, None
            child.running_options = None
            if proc is not None and proc.poll() is None:
                self._signal(proc, signal.SIGTERM)
                running.append((child, proc))
        deadline = self.clock() + self.cfg.supervisor.stop_timeout
        for child, proc in running:
            try:
                proc.wait(timeout=max(deadline - self.clock(), 0.1))
            except subprocess.TimeoutExpired:
                self._signal(proc, signal.SIGKILL)
                proc.wait()
            self.log("stopped", child.name)

    @staticmethod
    def _signal(proc: subprocess.Popen, sig: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, sig)

    def _schedule_retry(self, child: Child, ran: float, code: int | None, login: bool = False) -> None:
        sup = self.cfg.supervisor
        if ran >= sup.healthy_after:
            child.failures = 0
            child.notified = False
        child.failures += 1
        # Without a login, quick retries cannot help: wait the longest delay.
        delay = sup.backoff_max if login else min(sup.backoff_base * 2 ** (child.failures - 1), sup.backoff_max)
        child.next_start = self.clock() + delay
        child.status = ("login required, " if login else "") + f"retry in {format_duration(delay)}"
        self.log(f"retrying in {format_duration(delay)}", child.name)
        if sup.on_failure and not child.notified and (login or child.failures == sup.on_failure_after):
            child.notified = True
            self._run_hook(child, code, "login" if login else "exit")

    def _run_hook(self, child: Child, code: int | None, reason: str) -> None:
        values = {"name": child.name, "path": str(child.path), "code": "" if code is None else str(code),
                  "failures": str(child.failures), "reason": reason}
        try:
            argv = [part.format(**values) for part in shlex.split(self.cfg.supervisor.on_failure)]
            self.hooks.append(subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True))
        except (ValueError, KeyError, IndexError, OSError) as exc:
            self.log(f"on_failure command failed: {exc}", child.name, "error")
            return
        self.log(f"on_failure command started: {shlex.join(argv)}", child.name)

    # -- loop --------------------------------------------------------------
    def reap(self) -> None:
        self.hooks = [h for h in self.hooks if h.poll() is None]
        for child in self.children.values():
            proc = child.proc
            if proc is None or proc.poll() is None:
                continue
            child.pump.join(PUMP_JOIN)  # read its last lines, which may report a missing login
            child.proc = None
            child.running_options = None
            child.restarts += 1
            ran = self.clock() - child.started_at
            if child.login_failed:
                child.last_error = LOGIN_ERROR
                self.log(child.last_error, child.name, "error")
            else:
                child.last_error = f"exited with code {proc.returncode} after {format_duration(ran)}"
                self.log(child.last_error, child.name, "warning")
            self._schedule_retry(child, ran, proc.returncode, child.login_failed)

    def check_updates(self) -> None:
        """Flag servers started before a Claude Code update; restart idle ones in "idle" mode."""
        current = self.resolve_claude()
        if not current:
            return
        for child in self.children.values():
            if child.proc is None or not child.binary or child.binary == current:
                continue
            if not child.outdated:
                child.outdated = True
                self.log(f"Claude Code updated ({Path(child.binary).name} -> {Path(current).name})", child.name)
            if self.cfg.supervisor.restart_on_update != "idle" or self.clock() < child.next_idle_check:
                continue
            child.next_idle_check = self.clock() + IDLE_CHECK_EVERY
            if not self.sessions_idle(child):
                continue
            self.log("restarting on the new Claude Code version (its sessions are idle)", child.name)
            self.stop_children([child])
            child.restarts += 1
            child.next_start = self.clock()

    def sessions_idle(self, child: Child) -> bool:
        """True when no session of this server is working.

        Each server keeps a session open in its folder, so having sessions proves nothing.
        A session is working while it runs a command or tool (a child process of its own),
        or while its transcripts change; idle sessions reattach on their own after a restart.
        """
        folders = set()
        for session in procscan.children_of(child.proc.pid, self.proc_root):
            cwd = procscan.cwd_of(session, self.proc_root)
            if cwd is None or procscan.children_of(session, self.proc_root):
                return False
            folders.add(Path(cwd))
        latest = max((last_activity(self.cfg, folder) or 0.0 for folder in folders), default=0.0)
        return self.wall() - latest >= self.cfg.supervisor.idle_after

    def reload_config(self, apply: bool) -> None:
        try:
            new = load_config(self.cfg.paths.config_file, self.env)
        except ConfigError as exc:
            self.log(f"configuration not reloaded, keeping the previous one: {exc}", level="error")
            return
        new.paths.state_file = self.cfg.paths.state_file
        self.cfg = new
        self.log("configuration reloaded" + (" (applying changes)" if apply else ""))
        self.sync(apply)

    def sync(self, apply: bool = False) -> None:
        try:
            candidates = discover(self.cfg, now=self.wall())
        except DiscoveryError as exc:
            self.log(f"discovery skipped: {exc}", level="warning")
            return
        wanted = {c.path: c for c in candidates if c.serve}
        for path in list(self.children):
            if path not in wanted:
                self.log("no longer served", path.name)
                self.stop_children([self.children.pop(path)])
        for path, candidate in wanted.items():
            child = self.children.get(path)
            if child is None:
                self.log(f"added ({candidate.reason})", path.name)
                self.children[path] = Child(path, candidate.options)
                continue
            child.options = candidate.options
            if apply and child.proc is not None and child.running_options != child.options:
                self.log("options changed, restarting", path.name)
                self.stop_children([child])
                child.next_start = self.clock()

    def handle_requests(self) -> bool:
        """Process restart/apply requests from the CLI. Returns True for apply."""
        folder = restart_dir(self.cfg.paths.state_file)
        apply = False
        if not private_dir(folder):
            return apply
        for request in sorted(folder.iterdir()):
            try:
                data = json.loads(request.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            request.unlink(missing_ok=True)
            if data.get("action") == "apply":
                apply = True
                continue
            targets = list(self.children.values()) if data.get("all") else \
                [c for c in self.children.values() if str(c.path) == data.get("path")]
            if not targets:
                self.log(f"restart requested for an unknown project: {data.get('path')}", level="warning")
            for child in targets:
                self.log("restart requested", child.name)
                if child.proc is not None:
                    self.stop_children([child])
                    child.restarts += 1
                child.failures = 0
                child.next_start = self.clock()
        return apply

    def launch_due(self) -> None:
        idle = {p for p, c in self.children.items() if c.proc is None}
        external = procscan.find_external_servers(idle, os.getpid(), self.proc_root) if idle else {}
        now = self.clock()
        for path in sorted(idle):
            child = self.children[path]
            if path in external:
                if child.external_pid != external[path]:
                    self.log(f"already served by a manual Remote Control (pid {external[path]})", child.name)
                child.external_pid = external[path]
                child.status = "served manually"
                continue
            if child.external_pid is not None:
                child.external_pid = None
                child.next_start = now
            if now >= child.next_start:
                self.start(child)

    def step(self) -> None:
        self.reap()
        apply = self.handle_requests()
        now = self.clock()
        if self.reload_requested or apply:
            self.reload_requested = False
            self.next_discovery = now + self.cfg.discovery.interval
            self.reload_config(apply)
        elif now >= self.next_discovery:
            self.next_discovery = now + self.cfg.discovery.interval
            self.sync()
        self.check_updates()
        self.launch_due()
        self.write_state()

    def write_state(self) -> None:
        now_mono, now_wall = self.clock(), self.wall()
        state = {
            "pid": os.getpid(),
            "updated_at": now_wall,
            "config_file": str(self.cfg.paths.config_file),
            "projects": [
                {
                    "name": c.name,
                    "path": str(c.path),
                    "pid": c.proc.pid if c.proc else c.external_pid,
                    "status": c.status,
                    "since": now_wall - (now_mono - c.started_at) if c.proc else None,
                    "restarts": c.restarts,
                    "last_error": c.last_error,
                    "options": c.options.as_dict(),
                    "restart_pending": c.proc is not None and c.running_options != c.options,
                    "claude_version": Path(c.binary).name if c.proc and c.binary else None,
                    "outdated": c.proc is not None and c.outdated,
                }
                for c in sorted(self.children.values(), key=lambda c: str(c.path))
            ],
        }
        path = self.cfg.paths.state_file
        private_dir(path.parent, create=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(path)

    def shutdown(self) -> None:
        self.stop_children(list(self.children.values()))
        self.cfg.paths.state_file.unlink(missing_ok=True)

    def run(self, tick: float = 1.0, sleep=time.sleep) -> None:
        signal.signal(signal.SIGTERM, self._on_stop)
        signal.signal(signal.SIGINT, self._on_stop)
        signal.signal(signal.SIGHUP, self._on_reload)
        signal.signal(signal.SIGUSR1, lambda *_: None)  # wakes the loop for CLI requests
        private_dir(self.cfg.paths.state_file.parent, create=True)  # fail before starting any server
        self.log(f"supervisor started (pid {os.getpid()}, config {self.cfg.paths.config_file})")
        try:
            while not self.stopping:
                self.step()
                sleep(tick)
        finally:
            self.shutdown()
            self.log("supervisor stopped")

    def _on_stop(self, *_):
        self.stopping = True

    def _on_reload(self, *_):
        self.reload_requested = True


def request(state_file: Path, payload: dict) -> None:
    """Queue a request for the running supervisor (read by handle_requests)."""
    folder = restart_dir(state_file)
    private_dir(state_file.parent)
    private_dir(folder, create=True)
    key = payload.get("path") or payload.get("action") or "all"
    name = f"{time.time_ns()}-{encode_project_path(str(key))}.json"
    (folder / name).write_text(json.dumps(payload), encoding="utf-8")
