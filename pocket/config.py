"""Paths and default configuration for OpenCode Pocket."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "opencode-pocket"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_OPENCODE_URL = "http://127.0.0.1:28894"


def state_dir() -> Path:
    """Directory for runtime state (password hash, device sessions).

    Can be overridden with POCKET_STATE_DIR (useful for tests).
    """
    env = os.environ.get("POCKET_STATE_DIR")
    if env:
        return Path(env)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / APP_NAME


def logs_dir() -> Path:
    return state_dir() / "logs"


def state_file() -> Path:
    return state_dir() / "state.json"


def public_url_file() -> Path:
    return state_dir() / "public_url.txt"


def opencode_url() -> str:
    return os.environ.get("POCKET_OPENCODE_URL", DEFAULT_OPENCODE_URL).rstrip("/")


def public_url() -> str:
    """Last known public tunnel base URL, if any."""
    env = os.environ.get("POCKET_PUBLIC_URL")
    if env:
        return env.rstrip("/")
    try:
        return public_url_file().read_text(encoding="utf-8").strip().rstrip("/")
    except OSError:
        return ""


def cookie_secure() -> bool:
    return os.environ.get("POCKET_COOKIE_SECURE", "1") not in ("0", "false", "False", "")
