import json
import os
import sys
import time
from pathlib import Path

import pytest

from rc_shepherd.config import load_config
from rc_shepherd.discovery import encode_project_path

FAKE_CLAUDE = """#!{python}
import json, os, signal, sys, time
mode = os.environ.get("FAKE_MODE", "sleep")
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "cwd": os.getcwd(), "pid": os.getpid(),
                         "extra": os.environ.get("EXTRA_VAR")}}) + "\\n")
print("\\x1b[1A\\x1b[J· Ready · demo", flush=True)
print("\\x1b[1A\\x1b[J· Ready · demo", flush=True)
print("", flush=True)
if mode == "exit":
    sys.exit(3)
if mode == "nologin":
    print("Error: You must be logged in to use Remote Control.", flush=True)
    sys.exit(1)
if mode == "ignore":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
time.sleep(60)
"""


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "projects").mkdir(parents=True)
    (h / ".claude" / "projects").mkdir(parents=True)
    return h


@pytest.fixture
def env(home, tmp_path):
    return {"HOME": str(home), "USER": "tester", "PATH": "/usr/bin:/bin",
            "XDG_RUNTIME_DIR": str(tmp_path / "run"), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}


@pytest.fixture
def config_file(env):
    path = Path(env["XDG_CONFIG_HOME"]) / "rc-shepherd" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class Projects:
    """Builds ~/.claude.json and transcripts for test projects."""

    def __init__(self, home: Path):
        self.home = home
        self.data: dict[str, dict] = {}

    def add(self, name, trust=True, transcripts=True, age=0.0, root=None):
        path = (root or self.home / "projects") / name
        path.mkdir(parents=True, exist_ok=True)
        if transcripts:
            folder = self.home / ".claude" / "projects" / encode_project_path(str(path))
            folder.mkdir(parents=True, exist_ok=True)
            transcript = folder / "s.jsonl"
            transcript.write_text("{}")
            stamp = time.time() - age
            os.utime(transcript, (stamp, stamp))
        if trust is not None:
            self.data[str(path)] = {"hasTrustDialogAccepted": trust}
        self.write()
        return path

    def write(self):
        (self.home / ".claude.json").write_text(json.dumps({"projects": self.data}))


@pytest.fixture
def projects(home):
    p = Projects(home)
    p.write()
    return p


@pytest.fixture
def load(env, config_file):
    def _load(text: str | None = None):
        if text is not None:
            config_file.write_text(text)
        return load_config(None, env)
    return _load


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    script = tmp_path / "bin" / "claude"
    script.parent.mkdir()
    script.write_text(FAKE_CLAUDE.format(python=sys.executable))
    script.chmod(0o755)
    log = tmp_path / "fake.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    return script, log


def calls(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def wait_for(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class Recorder:
    def __init__(self):
        self.records = []

    def __call__(self, message, project=None, level="info"):
        self.records.append((level, project, message))

    def messages(self, project=None):
        return [m for _, p, m in self.records if project is None or p == project]


class FakeRun:
    """Stands in for subprocess.run: maps argv prefixes to (code, stdout)."""

    def __init__(self, answers=None):
        self.answers = answers or {}
        self.calls = []

    def __call__(self, argv, **kwargs):
        import subprocess
        self.calls.append(list(argv))
        for prefix, answer in self.answers.items():
            if tuple(argv[:len(prefix)]) == prefix:
                if isinstance(answer, Exception):
                    raise answer
                code, stdout = answer
                return subprocess.CompletedProcess(argv, code, stdout, "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def fake_proc(root: Path, pid: int, argv, cwd, ppid):
    d = root / str(pid)
    d.mkdir(parents=True)
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    os.symlink(cwd, d / "cwd")
    (d / "stat").write_text(f"{pid} (cl aude) S {ppid} 0 0")
