"""Background processes: server, Cloudflare tunnel, pid files, clipboard.

Shared by the plain CLI (`pocket start/stop/status`) and the interactive TUI.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config

LOOPBACK = ("127.0.0.1", "localhost", "::1")
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
PROJECT_ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ pid helpers
def pid_path(name: str) -> Path:
    return config.state_dir() / name


def read_pid(name: str) -> int:
    try:
        text = pid_path(name).read_text(encoding="utf-8").strip()
        return int(text) if text else 0
    except (OSError, ValueError):
        return 0


def write_pid(name: str, pid: int | None = None) -> None:
    try:
        config.state_dir().mkdir(parents=True, exist_ok=True)
        pid_path(name).write_text(str(pid if pid is not None else os.getpid()), encoding="utf-8")
    except OSError:
        pass


def remove_pid(name: str, only_pid: int | None = None) -> None:
    try:
        if only_pid is not None and read_pid(name) != only_pid:
            return
        pid_path(name).unlink()
    except OSError:
        pass


def pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            code = ctypes.c_ulong()
            ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            kernel32.CloseHandle(handle)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def terminate_pid(pid: int) -> None:
    if not pid_alive(pid):
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except Exception:
            pass
    else:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass


# ------------------------------------------------------------- process spawning
def spawn_background(arguments: list[str], log_name: str) -> None:
    logs = config.logs_dir()
    logs.mkdir(parents=True, exist_ok=True)
    log_file = open(logs / log_name, "ab")
    kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": log_file, "stderr": subprocess.STDOUT, "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen([sys.executable, "-m", "pocket", *arguments], cwd=str(PROJECT_ROOT), **kwargs)
    finally:
        log_file.close()


def http_status(url: str, timeout: float = 3.0) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return 0


def server_ready(host: str, port: int) -> bool:
    check_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    return http_status(f"http://{check_host}:{port}/login", timeout=2.0) == 200


def own_server_running(host: str, port: int) -> bool:
    """True if the server started from this state dir is alive and answering."""
    pid = read_pid("serve.pid")
    return bool(pid and pid_alive(pid) and server_ready(host, port))


def copy_to_clipboard(text: str) -> bool:
    try:
        if os.name == "nt":
            subprocess.run(["clip"], input=text.encode("ascii", "ignore"), check=True, timeout=5)
            return True
        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=5)
            return True
        subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), check=True, timeout=5)
        return True
    except Exception:
        return False


def tail(path: Path, lines: int = 8) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(data[-lines:])
    except OSError:
        return ""


# -------------------------------------------------------------------- services
def start_tunnel(host: str, port: int, log=print) -> str:
    pub_file = config.public_url_file()
    log_path = config.logs_dir() / "tunnel.log"
    for _attempt in range(2):
        for name in ("tunnel.pid", "cloudflared.pid"):
            pid = read_pid(name)
            if pid:
                terminate_pid(pid)
                remove_pid(name)
        try:
            pub_file.unlink()
        except OSError:
            pass
        spawned_at = time.time()
        spawn_background(["_tunnel", "--host", host, "--port", str(port)], "tunnel.log")
        deadline = spawned_at + 50
        candidate = ""
        seen_at = 0.0
        while time.time() < deadline:
            pid = read_pid("tunnel.pid")
            if not candidate and pub_file.exists():
                candidate = pub_file.read_text(encoding="utf-8").strip()
                if candidate:
                    seen_at = time.time()
            if candidate:
                if not (pid and not pid_alive(pid)):
                    if http_status(candidate + "/", timeout=3.0) in (200, 302, 303, 401):
                        return candidate
                    # cloudflared has printed the address, but this PC still
                    # cannot reach it (DNS/edge lag): the tunnel is up, do not
                    # fail the launch or change the address because of that.
                    if time.time() - seen_at >= 5.0:
                        log("Туннель запущен; публичный адрес пока не ответил с этого ПК, но он уже готов.")
                        return candidate
            if pid and not pid_alive(pid):
                break  # daemon died, retry
            if not pid and time.time() - spawned_at > 6:
                break  # daemon never started, retry
            time.sleep(0.5)
        if candidate and pid_alive(read_pid("tunnel.pid")):
            return candidate
    tail_text = tail(log_path)
    if tail_text:
        log("Последние строки лога туннеля:")
        log(tail_text)
    return ""


def ensure_started(host: str, port: int, log=print) -> tuple[bool, str, bool]:
    """Start the server and tunnel if needed.

    Returns (ok, public_url, server_was_already_running).  The caller is
    responsible for making sure a password is set before calling this.
    """
    server_was_running = own_server_running(host, port)
    if not server_was_running:
        stale = read_pid("serve.pid")
        if stale:
            terminate_pid(stale)
            remove_pid("serve.pid")
        spawn_background(["serve", "--host", host, "--port", str(port)], "serve.log")
        deadline = time.time() + 12
        while time.time() < deadline and not server_ready(host, port):
            time.sleep(0.25)
        if not server_ready(host, port):
            log("Не удалось запустить сервер Pocket. Лог: " + str(config.logs_dir() / "serve.log"))
            log_text = tail(config.logs_dir() / "serve.log")
            if log_text:
                log(log_text)
            return False, "", server_was_running
    log(f"Сервер Pocket: http://{host}:{port} — работает"
        + (" (уже был запущен)" if server_was_running else ""))

    url = ""
    pub_file = config.public_url_file()
    tunnel_pid = read_pid("tunnel.pid")
    if pid_alive(tunnel_pid) and pub_file.exists():
        url = pub_file.read_text(encoding="utf-8").strip()
    if not url:
        log("Поднимаю туннель Cloudflare (обычно 5–30 секунд)…")
        url = start_tunnel(host, port, log=log)
        if not url:
            log("Не удалось поднять туннель Cloudflare. Лог: " + str(config.logs_dir() / "tunnel.log"))
            return False, "", server_was_running
    return True, url, server_was_running


def stop_services() -> int:
    stopped = 0
    for name in ("cloudflared.pid", "tunnel.pid", "serve.pid"):
        pid = read_pid(name)
        if pid:
            if pid_alive(pid):
                terminate_pid(pid)
                stopped += 1
            remove_pid(name)
    try:
        config.public_url_file().unlink()
    except OSError:
        pass
    return stopped
