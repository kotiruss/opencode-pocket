"""Tiny JSON-file state store with atomic saves and cross-process refresh."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path

from . import config


def _defaults() -> dict:
    return {
        "version": 1,
        "secret": secrets.token_hex(32),
        "password": None,
        "sessions": {},
        "pair_tokens": {},
        "lockout": {},
        "session_pins": {},
    }


class Store:
    """Thread-safe state persisted as JSON.

    The file lives in the user profile (see config.state_dir), never inside
    the project directory, and contains only hashes/secrets - no plaintext
    passwords or session tokens.

    The CLI (`pair`, `passwd`, `revoke-all`) writes the same file from another
    process while the web server is running, so `refresh()` reloads the file
    whenever its mtime/size changed. Call it under `_lock` before reading or
    mutating auth state.
    """

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path else config.state_file()
        self._lock = threading.RLock()
        self._sig: tuple[int, int] | None = None
        self.data = self._read()
        self._sig = self._current_sig()

    def _current_sig(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _read(self) -> dict:
        data = _defaults()
        try:
            raw_text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return data
        except OSError:
            return data
        try:
            raw = json.loads(raw_text)
            if isinstance(raw, dict):
                data.update(raw)
        except ValueError:
            # Corrupted state: keep a backup and start fresh rather than crash.
            try:
                self.path.replace(self.path.with_suffix(".broken"))
            except OSError:
                pass
        if not data.get("secret"):
            data["secret"] = secrets.token_hex(32)
        for key in ("sessions", "pair_tokens", "lockout", "session_pins"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        return data

    def refresh(self) -> None:
        """Reload state if another process changed the file."""
        with self._lock:
            sig = self._current_sig()
            if sig != self._sig:
                self.data = self._read()
                self._sig = self._current_sig()

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            try:
                st = tmp.stat()
                self._sig = (st.st_mtime_ns, st.st_size)
            except OSError:
                self._sig = None
            os.replace(tmp, self.path)

    def cleanup(self, now: float | None = None) -> None:
        """Drop expired sessions, pairing tokens and lockouts."""
        now = time.time() if now is None else now
        with self._lock:
            sessions = self.data["sessions"]
            for token_hash in [k for k, v in sessions.items() if v.get("expires", 0) <= now]:
                sessions.pop(token_hash, None)
            tokens = self.data["pair_tokens"]
            for token_hash in [k for k, v in tokens.items() if v.get("expires", 0) <= now]:
                tokens.pop(token_hash, None)
            lockout = self.data["lockout"]
            for ip in [k for k, v in lockout.items() if v.get("until", 0) <= now and v.get("fails", 0) == 0]:
                lockout.pop(ip, None)
