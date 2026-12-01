"""Command line interface."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import sys
import time
import tomllib
from pathlib import Path

from rc_shepherd import __version__, completion, doctor, procscan, service
from rc_shepherd.config import (
    Config,
    ConfigError,
    UnsafeStateDir,
    default_config_path,
    dumps_json,
    example_config,
    load_config,
    parse_config,
    private_dir,
)
from rc_shepherd.discovery import DiscoveryError, discover
from rc_shepherd.projects_edit import set_enabled
from rc_shepherd.supervisor import Supervisor, build_command, request
from rc_shepherd.units import format_duration


class CliError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


NOT_RUNNING = "supervisor not running (see `rc-shepherd service status`)"


def read_state(cfg: Config) -> dict:
    """The running supervisor's state. Its pid is checked before anyone signals it."""
    try:
        private_dir(cfg.paths.state_file.parent)
        state = json.loads(cfg.paths.state_file.read_text(encoding="utf-8"))
    except UnsafeStateDir as exc:
        raise CliError(str(exc)) from None
    except (OSError, ValueError):
        raise CliError(NOT_RUNNING) from None
    if not isinstance(state, dict) or not procscan.is_supervisor(state.get("pid")):
        raise CliError(NOT_RUNNING + "; the state file is stale")
    return state


def _signal_supervisor(cfg: Config, sig: int) -> bool:
    try:
        os.kill(read_state(cfg)["pid"], sig)
    except (CliError, ProcessLookupError):
        return False
    return True


# -- commands ------------------------------------------------------------------
def cmd_run(cfg: Config, args, env, out) -> int:
    if args.dry_run:
        try:
            candidates = discover(cfg)
        except DiscoveryError as exc:
            raise CliError(str(exc)) from None
        for c in candidates:
            if c.serve:
                cmd = build_command(cfg.supervisor.claude_bin, c.path, c.options)
                print(f"cd {shlex.quote(str(c.path))} && {shlex.join(cmd)}", file=out)
        return 0
    try:
        Supervisor(cfg, env=env).run()
    except UnsafeStateDir as exc:
        raise CliError(str(exc), service.CONFIG_EXIT) from None
    return 0


def cmd_status(cfg: Config, args, env, out, wall=time.time) -> int:
    state = read_state(cfg)
    if args.json:
        print(json.dumps(state, indent=2), file=out)
        return 0
    print(f"supervisor pid {state['pid']} · config {state.get('config_file', '?')}", file=out)
    if not state["projects"]:
        print("no project served", file=out)
    for p in state["projects"]:
        parts = [f"{p['name']:<24}", p["status"]]
        if p.get("pid"):
            parts.append(f"pid {p['pid']}")
        if p.get("since"):
            parts.append(f"up {format_duration(wall() - p['since'])}")
        parts.append(f"{p['restarts']} restart(s)")
        if p.get("restart_pending"):
            parts.append("options changed: restart to apply")
        if p.get("outdated"):
            parts.append("older Claude Code: " + ("restarts once its sessions are idle"
                                                  if cfg.supervisor.restart_on_update == "idle"
                                                  else "restart to update"))
        if p.get("last_error"):
            parts.append(f"last: {p['last_error']}")
        print(" · ".join(parts), file=out)
    return 0


def cmd_list(cfg: Config, args, env, out) -> int:
    try:
        candidates = discover(cfg)
    except DiscoveryError as exc:
        raise CliError(str(exc)) from None
    if args.json:
        print(json.dumps([{"path": str(c.path), "serve": c.serve, "reason": c.reason,
                           "last_activity": c.last_activity,
                           "options": c.options.as_dict() if c.options else None} for c in candidates],
                         indent=2), file=out)
        return 0
    for c in candidates:
        print(f"{'serve' if c.serve else 'skip ':<5}  {c.path}  ({c.reason})", file=out)
    return 0


def cmd_toggle(cfg: Config, args, env, out) -> int:
    path = Path(args.path).expanduser().resolve()
    file = cfg.paths.config_file
    text = file.read_text(encoding="utf-8") if file.exists() else ""
    new_text, summary = set_enabled(text, path, args.cmd == "enable", cfg.paths.home)
    try:
        parse_config(tomllib.loads(new_text), cfg.paths)
    except (ConfigError, tomllib.TOMLDecodeError) as exc:
        raise CliError(f"refusing to write an invalid configuration: {exc}") from None
    file.parent.mkdir(parents=True, exist_ok=True)
    if file.exists():
        file.with_name(file.name + ".bak").write_text(text, encoding="utf-8")
    file.write_text(new_text, encoding="utf-8")
    print(f"{summary} in {file}", file=out)
    if _signal_supervisor(cfg, signal.SIGHUP):
        print("supervisor reloaded", file=out)
    return 0


def cmd_restart(cfg: Config, args, env, out) -> int:
    state = read_state(cfg)
    if args.all:
        request(cfg.paths.state_file, {"action": "restart", "all": True})
        names = "all projects"
    else:
        if not args.project:
            raise CliError("give a project name or path, or --all", 2)
        match = [p for p in state["projects"] if args.project in (p["name"], p["path"])]
        if not match:
            raise CliError(f"unknown project: {args.project}")
        for p in match:
            request(cfg.paths.state_file, {"action": "restart", "path": p["path"]})
        names = ", ".join(p["name"] for p in match)
    os.kill(state["pid"], signal.SIGUSR1)
    print(f"restarting {names} (work in progress in their sessions is interrupted)", file=out)
    return 0


def cmd_reload(cfg: Config, args, env, out) -> int:
    state = read_state(cfg)
    if args.apply:
        request(cfg.paths.state_file, {"action": "apply"})
        os.kill(state["pid"], signal.SIGUSR1)
        print("configuration reload requested; servers with changed options will restart", file=out)
    else:
        os.kill(state["pid"], signal.SIGHUP)
        print("configuration reload requested; changed options apply on the next restart", file=out)
    return 0


def cmd_config(cfg: Config, args, env, out) -> int:
    if args.action == "show":
        print(dumps_json(cfg), file=out)
    elif args.action == "check":
        print(f"configuration ok: {cfg.paths.config_file}"
              + ("" if cfg.paths.config_file.exists() else " (not found, using defaults)"), file=out)
    else:
        file = cfg.paths.config_file
        if file.exists() and not args.force:
            raise CliError(f"{file} already exists (use --force to overwrite)")
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(example_config(), encoding="utf-8")
        print(f"wrote {file}", file=out)
    return 0


def cmd_doctor(cfg: Config, args, env, out) -> int:
    return doctor.report(doctor.checks(cfg, env), out)


def confirm(question: str, stdin) -> bool:
    if not stdin.isatty():
        raise CliError("confirmation needed: run it in a terminal or add --yes", 2)
    print(f"{question} [y/N] ", end="", flush=True)
    return stdin.readline().strip().lower() in ("y", "yes")


def cmd_service(cfg: Config, args, env, out, stdin=None) -> int:
    if args.action == "install":
        config = cfg.paths.config_file if args.config_explicit else None
        return service.install(env, out, path_env=args.path, config=config, start=not args.no_start)
    if args.action == "uninstall":
        if not args.purge:
            return service.uninstall(env, out)
        config_dir = default_config_path(env).parent
        state_dir = cfg.paths.state_file.parent
        listed = ", ".join(str(p) for p in (config_dir, state_dir) if p.exists()) or "nothing else"
        if not args.yes and not confirm(f"Uninstall the service and remove {listed}?", stdin or sys.stdin):
            raise CliError("cancelled")
        if args.config_explicit and not cfg.paths.config_file.is_relative_to(config_dir):
            print(f"kept {cfg.paths.config_file} (outside {config_dir})", file=out)
        # The configuration goes first: uninstalling from a served session ends this command.
        service.purge([config_dir], out)
        code = service.uninstall(env, out)
        service.purge([state_dir], out)
        return code
    return service.passthrough(args.action, getattr(args, "follow", False), everything=getattr(args, "all", False))


def cmd_completion(cfg: Config, args, env, out) -> int:
    if args.names:
        try:
            state = read_state(cfg)
        except CliError:
            return 0
        print("\n".join(sorted({p["name"] for p in state.get("projects", [])})), file=out)
        return 0
    if args.shell is None:
        raise CliError("give a shell: bash or zsh", 2)
    print(completion.script(args.shell, build_parser()), file=out, end="")
    return 0


STATE_ONLY_COMMANDS = ("status", "restart", "completion")

COMMANDS = {
    "run": cmd_run, "status": cmd_status, "list": cmd_list, "enable": cmd_toggle, "disable": cmd_toggle,
    "restart": cmd_restart, "reload": cmd_reload, "config": cmd_config, "doctor": cmd_doctor,
    "service": cmd_service, "completion": cmd_completion,
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rc-shepherd",
        description="Keep Claude Code Remote Control servers alive for your projects.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", type=Path,
                        help="configuration file (default: ~/.config/rc-shepherd/config.toml)")
    sub = parser.add_subparsers(dest="cmd", required=True, metavar="command")

    p = sub.add_parser("run", help="run the supervisor in the foreground (used by the service)")
    p.add_argument("--dry-run", action="store_true", help="print the server commands and exit")
    for name, text in (("status", "show the servers run by the supervisor"),
                       ("list", "show candidate projects and why each is served or skipped")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--json", action="store_true", help="machine-readable output")
    for name, text in (("enable", "declare a project (or re-enable it) in the configuration"),
                       ("disable", "keep a project declared but stop serving it")):
        p = sub.add_parser(name, help=text)
        p.add_argument("path", help="project folder")
    p = sub.add_parser("restart", help="restart the server of a project")
    p.add_argument("project", nargs="?", help="project name or path")
    p.add_argument("--all", action="store_true", help="restart every server")
    p = sub.add_parser("reload", help="reload the configuration and rediscover projects")
    p.add_argument("--apply", action="store_true", help="also restart servers whose options changed")
    p = sub.add_parser("config", help="show, check or create the configuration")
    p.add_argument("action", choices=("show", "check", "init"))
    p.add_argument("--force", action="store_true", help="init: overwrite an existing file")
    sub.add_parser("doctor", help="check the setup")
    p = sub.add_parser("service", help="manage the systemd user service")
    actions = p.add_subparsers(dest="action", required=True, metavar="action")
    i = actions.add_parser("install", help="write, enable and (re)start the user service")
    i.add_argument("--path", help="PATH for the service and its sessions (default: the current PATH)")
    i.add_argument("--no-start", action="store_true", help="enable without starting")
    u = actions.add_parser("uninstall", help="stop, disable and remove the user service")
    u.add_argument("--purge", action="store_true", help="also remove the configuration and the runtime state")
    u.add_argument("--yes", action="store_true", help="--purge: do not ask for confirmation")
    actions.add_parser("status", help="systemctl status")
    logs = actions.add_parser("logs", help="recent service logs")
    logs.add_argument("-f", "--follow", action="store_true")
    logs.add_argument("--all", action="store_true",
                      help="also show what the sessions' own programs log (sudo, docker...)")
    p = sub.add_parser("completion", help="print a shell completion script")
    p.add_argument("shell", nargs="?", choices=completion.SHELLS)
    p.add_argument("--names", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None, env: dict[str, str] | None = None, out=None) -> int:
    env = dict(os.environ) if env is None else env
    out = sys.stdout if out is None else out
    args = build_parser().parse_args(argv)
    args.config_explicit = args.config is not None
    try:
        cfg = load_config(args.config, env)
    except ConfigError as exc:
        print(f"invalid configuration: {exc}", file=sys.stderr)
        if args.cmd not in STATE_ONLY_COMMANDS:
            return service.CONFIG_EXIT
        # These commands only talk to the running supervisor: keep them usable.
        cfg = load_config(None, {**env, "XDG_CONFIG_HOME": "/nonexistent"})
        cfg.paths.config_file = args.config or default_config_path(env)
    try:
        return COMMANDS[args.cmd](cfg, args, env, out)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return exc.code
