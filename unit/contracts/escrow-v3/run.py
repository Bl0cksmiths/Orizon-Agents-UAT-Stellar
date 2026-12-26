#!/usr/bin/env python3
"""Runs the escrow v3 unit tests against a smart-contract checkout.

    python unit/contracts/escrow-v3/run.py [cargo arguments, default: test]

The checkout is ORIZON_SC_DIR, or the sibling folder of this repo. Nothing is
written to it: the package that depends on it by path, its Cargo.lock (started
from the checkout's, so the pinned versions are used), its build output and any
soroban test snapshots all live in this repo's git-ignored `target/`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "Orizon-Agents-Smart-Contract-Stellar"
HERE = Path(__file__).resolve().parent
WORK = HERE.parents[2] / "target" / "escrow-v3-unit"

MANIFEST = """\
[package]
name = "orizon-escrow-v3-unit"
version = "0.0.0"
edition = "2021"
publish = false

# A workspace of its own, so cargo looks for no other one above it.
[workspace]

[lib]
path = "empty.rs"

[[test]]
name = "escrow_v3"
path = "{tests}/main.rs"

[dependencies]
soroban-sdk = {{ version = "{sdk}", features = ["testutils"] }}
orizon-payment-escrow-v3 = {{ path = "{contracts}/contract/payment-escrow-v3" }}
orizon-escrow-v3-types = {{ path = "{contracts}/contract/escrow-v3-types" }}

[profile.dev]
debug = 0
incremental = false
overflow-checks = true
"""


def checkout() -> Path:
    named = os.environ.get("ORIZON_SC_DIR")
    places = [Path(named)] if named else [p / NAME for p in HERE.parents]
    for place in places:
        if (place / "contract" / "payment-escrow-v3" / "src" / "lib.rs").is_file():
            return place.resolve()
    raise SystemExit(f"no {NAME} checkout found; set ORIZON_SC_DIR")


def sdk_version(contracts: Path) -> str:
    for line in (contracts / "Cargo.toml").read_text().splitlines():
        if line.startswith("soroban-sdk"):
            return line.split('"')[1]
    raise SystemExit("the checkout's Cargo.toml pins no soroban-sdk")


def write(path: Path, text: str) -> None:
    if not path.is_file() or path.read_text() != text:
        path.write_text(text)


def main() -> int:
    contracts = checkout()
    WORK.mkdir(parents=True, exist_ok=True)
    manifest = MANIFEST.format(
        tests=(HERE / "tests").as_posix(), contracts=contracts.as_posix(), sdk=sdk_version(contracts)
    )
    write(WORK / "Cargo.toml", manifest)
    write(WORK / "empty.rs", "")
    # Start from the product's lock when it is newer than the one used last.
    lock, ours = contracts / "Cargo.lock", WORK / "Cargo.lock"
    if not ours.is_file() or lock.stat().st_mtime > ours.stat().st_mtime:
        shutil.copyfile(lock, ours)
    env = {**os.environ, "CARGO_TARGET_DIR": os.environ.get("CARGO_TARGET_DIR") or str(WORK / "build")}
    cargo = os.environ.get("CARGO") or "cargo"
    args = sys.argv[1:] or ["test"]
    return subprocess.run([cargo, *args], cwd=WORK, env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
