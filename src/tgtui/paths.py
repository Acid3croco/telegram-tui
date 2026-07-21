"""Config and session storage.

The Telethon session file is a credential: whoever holds it has full account
access with no 2FA re-prompt. Everything here lives in XDG dirs with owner-only
permissions, never in the current working directory.
"""

from __future__ import annotations

import json
from pathlib import Path

from platformdirs import user_config_dir, user_data_dir

APP_NAME = "tgtui"


def _private_dir(path: str) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    p.chmod(0o700)
    return p


def config_file() -> Path:
    return _private_dir(user_config_dir(APP_NAME)) / "config.json"


def session_file() -> Path:
    return _private_dir(user_data_dir(APP_NAME)) / "tgtui.session"


def load_config() -> dict | None:
    try:
        data = json.loads(config_file().read_text())
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("api_id"), int) or not data.get("api_hash"):
        return None
    return data


def save_config(api_id: int, api_hash: str) -> None:
    f = config_file()
    f.write_text(json.dumps({"api_id": api_id, "api_hash": api_hash}, indent=2) + "\n")
    f.chmod(0o600)


def secure_session_file() -> None:
    p = session_file()
    if p.exists():
        p.chmod(0o600)
