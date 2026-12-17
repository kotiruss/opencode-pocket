"""Идемпотентный автозапуск Pocket из плагина OpenCode.

Плагин запускает ``python -m pocket _autostart`` отдельным фоновым процессом.
Команда:

- ничего не делает, если пароль Pocket ещё не задан (никогда не создаёт его сама);
- быстро выходит, если сервер и туннель уже работают;
- иначе переиспользует ``service.ensure_started`` (тот же путь, что и TUI);
- защищена lock-файлом от одновременных запусков (server + TUI плагин);
- пишет журнал в ``logs/autostart.log`` и статус в ``autostart.json``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config
from .auth import Auth
from .service import ensure_started, own_server_running, pid_alive, read_pid
from .store import Store

LOCK_NAME = "autostart.lock"
STATUS_NAME = "autostart.json"
MAX_LOG_BYTES = 128 * 1024


def _log(message: str) -> None:
    try:
        logs = config.logs_dir()
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / "autostart.log"
        try:
            if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
                path.replace(logs / "autostart.log.1")
        except OSError:
            pass
        stamp = time.strftime("%d.%m.%Y %H:%M:%S")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def _write_status(ok: bool, message: str, url: str = "") -> None:
    try:
        state = config.state_dir()
        state.mkdir(parents=True, exist_ok=True)
        tmp = state / f"autostart.{os.getpid()}.tmp"
        tmp.write_text(json.dumps({
            "at": time.time(),
            "ok": bool(ok),
            "message": message,
            "url": url,
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, state / STATUS_NAME)
    except OSError:
        pass


def last_status() -> dict | None:
    try:
        raw = json.loads((config.state_dir() / STATUS_NAME).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def log_tail(lines: int = 6) -> str:
    try:
        text = (config.logs_dir() / "autostart.log").read_text(encoding="utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])
    except OSError:
        return ""


def _acquire_lock() -> Path | None:
    lock = config.state_dir() / LOCK_NAME
    try:
        config.state_dir().mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    for _ in range(3):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                pid = int(lock.read_text(encoding="utf-8").strip() or "0")
            except (OSError, ValueError):
                pid = 0
            if pid and pid_alive(pid):
                return None
            try:
                lock.unlink()
            except OSError:
                return None
        except OSError:
            return None
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(str(os.getpid()))
            return lock
    return None


def _release_lock(lock: Path) -> None:
    try:
        if lock.read_text(encoding="utf-8").strip() == str(os.getpid()):
            lock.unlink()
    except OSError:
        pass


def fully_running(host: str, port: int) -> bool:
    if not own_server_running(host, port):
        return False
    return bool(pid_alive(read_pid("tunnel.pid")) and config.public_url())


def run_autostart(host: str | None = None, port: int | None = None) -> int:
    host = host or os.environ.get("POCKET_HOST") or config.DEFAULT_HOST
    port = int(port or os.environ.get("POCKET_PORT") or config.DEFAULT_PORT)
    source = os.environ.get("POCKET_AUTOSTART_SOURCE", "cli")
    lock = _acquire_lock()
    if lock is None:
        _log(f"автозапуск ({source}): уже выполняется другим процессом — пропуск")
        return 0
    try:
        if fully_running(host, port):
            url = config.public_url()
            _log(f"автозапуск ({source}): сервер и туннель уже работают — {url}")
            _write_status(True, "уже работает", url)
            return 0

        auth = Auth(Store())
        if not auth.has_password:
            message = "пароль ещё не задан — откройте OpenCode Pocket.bat один раз, чтобы задать его"
            _log(f"автозапуск ({source}): {message}")
            _write_status(False, message)
            return 0

        _log(f"автозапуск ({source}): запускаю сервер и туннель Pocket…")
        ok, url, was_running = ensure_started(host, port, log=lambda line: _log("  " + line))
        if ok:
            message = "сервер уже работал" if was_running else "запущено"
            _log(f"автозапуск ({source}): готово — {url}")
            _write_status(True, message, url)
            return 0
        _log(f"автозапуск ({source}): не удалось запустить сервер/туннель")
        _write_status(False, "не удалось запустить сервер или туннель")
        return 1
    except Exception as exc:  # плагин не должен падать из-за неожиданной ошибки
        _log(f"автозапуск ({source}): ошибка: {exc!r}")
        _write_status(False, f"ошибка: {exc}")
        return 1
    finally:
        _release_lock(lock)
