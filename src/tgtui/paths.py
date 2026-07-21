"""Config and session storage.

The Telethon session file is a credential: whoever holds it has full account
access with no 2FA re-prompt. Everything here lives in XDG dirs with owner-only
permissions from the moment of creation, never in the current working
directory.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir, user_state_dir

APP_NAME = "tgtui"


def _private_dir(path: str) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    p.chmod(0o700)
    return p


def config_file() -> Path:
    return _private_dir(user_config_dir(APP_NAME)) / "config.json"


def session_file() -> Path:
    return _private_dir(user_data_dir(APP_NAME)) / "tgtui.session"


def log_file() -> Path:
    return _private_dir(user_state_dir(APP_NAME)) / "tgtui.log"


def load_config() -> dict | None:
    f = config_file()
    try:
        data = json.loads(f.read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    try:
        f.chmod(0o600)  # repair permissions on pre-existing files
    except OSError:
        pass
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("api_id"), int):
        return None
    if not isinstance(data.get("api_hash"), str) or not data["api_hash"]:
        return None
    return data


def save_config(api_id: int, api_hash: str) -> None:
    """0600 from birth and atomic: a crash mid-write must never leave a
    world-readable or truncated credential file."""
    f = config_file()
    tmp = f.with_name(f.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps({"api_id": api_id, "api_hash": api_hash}, indent=2) + "\n")
    os.replace(tmp, f)


def secure_session_file() -> None:
    p = session_file()
    if p.exists():
        p.chmod(0o600)
