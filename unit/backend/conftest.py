"""Puts the backend checkout on the path and reuses its offline fixtures."""

from __future__ import annotations

import os
import sys
from pathlib import Path

NAME = "Orizon-Agents-BE-Stellar"


def _backend() -> Path:
    named = os.environ.get("ORIZON_BE_DIR")
    places = [Path(named)] if named else [p / NAME for p in Path(__file__).resolve().parents]
    for place in places:
        if (place / "app" / "main.py").is_file():
            return place.resolve()
    raise RuntimeError(f"no {NAME} checkout found; set ORIZON_BE_DIR")


BACKEND = _backend()
sys.path.insert(0, str(BACKEND))
sys.dont_write_bytecode = True
# The backend reads .env and its data files relative to its own folder.
os.chdir(BACKEND)

from tests.conftest import *  # noqa: E402, F403
