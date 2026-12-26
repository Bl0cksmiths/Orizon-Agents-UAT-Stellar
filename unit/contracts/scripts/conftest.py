"""Finds the smart-contract checkout and runs its scripts offline.

The shell scripts run in the product's own `Sandbox` (scripts/tests/fake_cli.py):
a throwaway repo root with a fake `stellar` and `curl` first on PATH. `Box`
below only makes that sandbox work on Windows too, and lets a test make one
CLI command fail.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

NAME = "Orizon-Agents-Smart-Contract-Stellar"
sys.dont_write_bytecode = True


def _contracts() -> Path:
    named = os.environ.get("ORIZON_SC_DIR")
    places = [Path(named)] if named else [p / NAME for p in Path(__file__).resolve().parents]
    for place in places:
        if (place / "scripts" / "extend_ttl.py").is_file():
            return place.resolve()
    raise RuntimeError(f"no {NAME} checkout found; set ORIZON_SC_DIR")


CONTRACTS = _contracts()


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fake_cli = _load("orizon_fake_cli", CONTRACTS / "scripts" / "tests" / "fake_cli.py")


def _bash() -> str:
    """Git's bash on Windows, where a bare `bash` can be the WSL launcher."""
    if os.name != "nt":
        return shutil.which("bash") or "bash"
    git = Path(shutil.which("git") or "").resolve()
    for root in git.parents:
        if (root / "bin" / "bash.exe").is_file() and (root / "usr" / "bin").is_dir():
            return str(root / "bin" / "bash.exe")
    pytest.skip("Git Bash is needed to run the shell scripts")


# Runs a Python program with LF output and passes its exit code on.
SHIM = """#!/bin/bash
set -o pipefail
{refuse}"{python}" {args}"$@" | tr -d '\\r'
"""
REFUSE = """if [ -f "{fails}/$1-$2" ]; then cat "{fails}/$1-$2" >&2; exit 1; fi
"""


class Box(fake_cli.Sandbox):
    """The product's sandbox, on any OS, with commands that can be made to fail."""

    def __init__(self, tmp_path: Path, script: str, book: dict, scenario: dict):
        super().__init__(tmp_path, script, book, scenario)
        self.fails = tmp_path / "fails"
        self.fails.mkdir()
        python = Path(sys.executable).as_posix()
        fake = Path(fake_cli.__file__).as_posix()
        refuse = REFUSE.format(fails=self.fails.as_posix())
        shims = {
            "stellar": SHIM.format(refuse=refuse, python=python, args=f'"{fake}" stellar '),
            "curl": SHIM.format(refuse="", python=python, args=f'"{fake}" curl '),
            "python3": SHIM.format(refuse="", python=python, args=""),
            "sleep": "#!/bin/bash\nexit 0\n",
        }
        for tool, text in shims.items():
            path = self.bin / tool
            path.write_text(text, encoding="utf-8", newline="\n")
            path.chmod(0o755)

    def fail(self, command: str, message: str) -> None:
        """Make `stellar <command>` print `message` and exit 1."""
        (self.fails / command.replace(" ", "-")).write_text(message + "\n", encoding="utf-8")

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        self.scenario_path.write_text(json.dumps(self.scenario))
        self.log.write_text("")
        keep = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR")}
        full_env = keep | {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home),
            "FAKE_CLI_SCENARIO": str(self.scenario_path),
            "FAKE_CLI_LOG": str(self.log),
            "PYTHONUTF8": "1",
            **env,
        }
        # PATH is set inside bash so that the fakes come first on Windows too.
        start = 'fakes="$(cd "$1" && pwd)"; script="$2"; shift 2; PATH="$fakes:$PATH" exec bash "$script" "$@"'
        return subprocess.run(
            [_bash(), "-c", start, "box", self.bin.as_posix(), self.script.as_posix(), *args],
            env=full_env,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=300,
        )


@pytest.fixture(scope="session")
def contracts() -> Path:
    return CONTRACTS


@pytest.fixture(scope="session")
def make_box():
    return Box


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f"a test tried to reach the network: {args!r}")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@pytest.fixture
def ttl(monkeypatch):
    """scripts/extend_ttl.py, with commands and sleeps refused."""
    module = _load("orizon_extend_ttl", CONTRACTS / "scripts" / "extend_ttl.py")

    def refuse(*args, **kwargs):
        raise AssertionError(f"a test tried to run a command: {args!r}")

    monkeypatch.setattr(module.subprocess, "run", refuse)
    monkeypatch.setattr(module.time, "sleep", refuse)
    return module


@pytest.fixture(scope="session")
def records():
    """scripts/check_wasm_hash_records.py."""
    return _load("orizon_check_records", CONTRACTS / "scripts" / "check_wasm_hash_records.py")
