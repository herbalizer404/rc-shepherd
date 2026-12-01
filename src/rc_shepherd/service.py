"""systemd user service management."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

UNIT_NAME = "rc-shepherd.service"
IDENTIFIER = "rc-shepherd"
# Units written before 0.6.0 log as "python3". Sessions run inside the unit too: their own
# programs (sudo, docker...) log under other names, which `service logs` leaves out.
OWN_IDENTIFIERS = (IDENTIFIER, "python3")
CONFIG_EXIT = 78  # EX_CONFIG: systemd must not restart on an invalid configuration


def _quote(value: str, command: bool = False) -> str:
    """A double-quoted systemd value: % starts a specifier everywhere, $ a variable in commands."""
    value = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return '"' + (value.replace("$", "$$") if command else value) + '"'


def unit_path(env: dict[str, str]) -> Path:
    base = env.get("XDG_CONFIG_HOME") or str(Path(env["HOME"]) / ".config")
    return Path(base) / "systemd" / "user" / UNIT_NAME


def render_unit(python: str, path_env: str, config: Path | None = None) -> str:
    exec_start = [python, "-m", "rc_shepherd"]
    if config is not None:
        exec_start += ["--config", str(config)]
    exec_start.append("run")
    return "\n".join([
        "[Unit]",
        "Description=rc-shepherd: keep Claude Code Remote Control servers alive",
        "After=network-online.target",
        "Wants=network-online.target",
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=simple",
        "WorkingDirectory=%h",
        f"Environment={_quote('PATH=' + path_env)}",
        "Environment=PYTHONUNBUFFERED=1",
        "ExecStart=" + " ".join(_quote(a, command=True) for a in exec_start),
        f"SyslogIdentifier={IDENTIFIER}",
        "ExecReload=/bin/kill -HUP $MAINPID",
        "KillMode=mixed",
        "TimeoutStopSec=30",
        "Restart=always",
        "RestartSec=15",
        f"RestartPreventExitStatus={CONFIG_EXIT}",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ])


def _systemctl(run, *args: str) -> int:
    return run(["systemctl", "--user", *args]).returncode


def inside_unit(cgroup_file: Path = Path("/proc/self/cgroup")) -> bool:
    """True when this process runs inside the service (e.g. from a session it serves)."""
    try:
        return f"/{UNIT_NAME}" in cgroup_file.read_text()
    except OSError:
        return False


def install(env: dict[str, str], out, run=subprocess.run, python: str = sys.executable,
            path_env: str | None = None, config: Path | None = None, start: bool = True,
            cgroup_file: Path = Path("/proc/self/cgroup")) -> int:
    target = unit_path(env)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render_unit(python, path_env or env.get("PATH", "/usr/bin:/bin"), config), encoding="utf-8")
    print(f"wrote {target}", file=out)
    if _systemctl(run, "daemon-reload"):
        print("systemctl daemon-reload failed", file=out)
        return 1
    if _systemctl(run, "enable", UNIT_NAME):
        print("systemctl enable failed", file=out)
        return 1
    linger = run(["loginctl", "show-user", env.get("USER", ""), "-p", "Linger", "--value"],
                 capture_output=True, text=True)
    if linger.returncode != 0 or linger.stdout.strip() != "yes":
        print("warning: lingering is off, the service stops when you log out. "
              "Enable it with: sudo loginctl enable-linger \"$USER\"", file=out)
    if not start:
        print("service installed", file=out)
        return 0
    if inside_unit(cgroup_file):
        # Restarting the unit kills every process in it, this command included:
        # report first, then queue the restart without waiting for it.
        print("service installed; restarting it now: this session is served by it and will "
              "disconnect, then reattach", file=out, flush=True)
        return _systemctl(run, "--no-block", "restart", UNIT_NAME)
    if _systemctl(run, "restart", UNIT_NAME):
        print("systemctl restart failed", file=out)
        return 1
    print("service installed and started", file=out)
    return 0


def uninstall(env: dict[str, str], out, run=subprocess.run,
              cgroup_file: Path = Path("/proc/self/cgroup")) -> int:
    inside = inside_unit(cgroup_file)
    _systemctl(run, "disable", UNIT_NAME) if inside else _systemctl(run, "disable", "--now", UNIT_NAME)
    target = unit_path(env)
    if target.exists():
        target.unlink()
        print(f"removed {target}", file=out)
    _systemctl(run, "daemon-reload")
    if inside:
        print("service uninstalled; stopping it now: this session is served by it and will end",
              file=out, flush=True)
        return _systemctl(run, "--no-block", "stop", UNIT_NAME)
    print("service uninstalled", file=out)
    return 0


def purge(folders: list[Path], out) -> None:
    """Remove the folders that exist (`uninstall --purge`)."""
    for folder in folders:
        if folder.exists():
            shutil.rmtree(folder)
            print(f"removed {folder}", file=out)


def passthrough(command: str, follow: bool, run=subprocess.run, everything: bool = False) -> int:
    if command == "status":
        return run(["systemctl", "--user", "--no-pager", "status", UNIT_NAME]).returncode
    args = ["journalctl", "--user", "-u", UNIT_NAME, "--no-pager", "-n", "200"]
    if not everything:
        for identifier in OWN_IDENTIFIERS:
            args += ["-t", identifier]
    if follow:
        args.append("-f")
    return run(args).returncode
