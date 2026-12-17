"""Постоянный адрес через ngrok static domain (без SSH и своего домена).

Пользователь один раз создаёт бесплатный аккаунт ngrok, копирует из личного
кабинета authtoken и постоянный домен вида ``xxxx.ngrok-free.app``.  Токен и
домен хранятся только локально в ``%LOCALAPPDATA%/opencode-pocket/``
(``ngrok.json`` и ``ngrok.yml`` с правами 600) и никогда не печатаются.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import tarfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from . import config

CONFIG_NAME = "ngrok.json"
AGENT_CONFIG_NAME = "ngrok.yml"

_DOWNLOAD_URLS = {
    "win32": "https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-windows-amd64.zip",
    "linux": "https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-linux-amd64.tgz",
    "darwin": "https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-darwin-amd64.zip",
}


def tools_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "tools"


def ngrok_path() -> Path:
    name = "ngrok.exe" if os.name == "nt" else "ngrok"
    local = tools_dir() / name
    if local.exists():
        return local
    found = shutil.which("ngrok")
    return Path(found) if found else local


def download_url() -> str:
    platform = "win32" if os.name == "nt" else sys.platform
    return _DOWNLOAD_URLS.get(platform, _DOWNLOAD_URLS["linux"])


def _emit(out, msg="") -> None:
    try:
        out(msg, flush=True)
    except TypeError:
        out(msg)


def ensure_ngrok(out=print) -> Path:
    """Скачать официальный ngrok, если его ещё нет в tools/."""
    path = ngrok_path()
    if path.exists():
        return path
    if path.name == "ngrok" and shutil.which("ngrok"):
        return path
    url = download_url()
    path.parent.mkdir(parents=True, exist_ok=True)
    archive = tools_dir() / ("ngrok-download.zip" if url.endswith(".zip") else "ngrok-download.tgz")
    _emit(out, f"Скачиваю ngrok: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "opencode-pocket"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(archive, "wb") as fh:
        total = 0
        last_report = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            total += len(chunk)
            if total - last_report >= 4 * 1024 * 1024:
                last_report = total
                _emit(out, f"  … {total // (1024 * 1024)} МБ")
    part = path.with_name(path.name + ".part")
    try:
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as zf:
                member = next((n for n in zf.namelist() if Path(n).name.lower() == path.name.lower()), None)
                if member is None:
                    raise RuntimeError("в архиве ngrok не найден исполняемый файл")
                with zf.open(member) as src, open(part, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        else:
            with tarfile.open(archive, "r:gz") as tf:
                member = next((m for m in tf.getmembers() if Path(m.name).name.lower() == path.name.lower()), None)
                if member is None:
                    raise RuntimeError("в архиве ngrok не найден исполняемый файл")
                src = tf.extractfile(member)
                if src is None:
                    raise RuntimeError("не удалось извлечь ngrok")
                with src, open(part, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        os.replace(part, path)
        if os.name != "nt":
            os.chmod(path, 0o755)
    finally:
        try:
            archive.unlink()
        except OSError:
            pass
        try:
            if part.exists():
                part.unlink()
        except OSError:
            pass
    _emit(out, f"Готово: {path}")
    return path


def config_path() -> Path:
    return config.state_dir() / CONFIG_NAME


def agent_config_path() -> Path:
    return config.state_dir() / AGENT_CONFIG_NAME


def normalize_token(value: str) -> str:
    """Принять токен как есть или целую строку `ngrok config add-authtoken ...`."""
    raw = (value or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    parts = raw.split()
    if len(parts) > 1:
        lowered = [p.lower() for p in parts]
        if "add-authtoken" in lowered:
            idx = lowered.index("add-authtoken")
            rest = [p for p in parts[idx + 1:] if not p.startswith("-")]
            raw = rest[0] if rest else ""
        else:
            return ""
    raw = raw.strip('"').strip("'")
    if not raw or len(raw) < 8 or any(c.isspace() for c in raw):
        return ""
    return raw


def normalize_domain(value: str) -> str:
    raw = (value or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    if any(c.isspace() for c in raw):
        # Разрешаем вставить целиком команду:
        #   ngrok http 8080 --url https://xxxx.ngrok-free.app
        candidates = [p.strip('"').strip("'") for p in raw.split() if "://" in p]
        if not candidates:
            return ""
        raw = candidates[-1]
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https"):
        return ""
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host or len(host) > 253:
        return ""
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host):
        return ""
    if "." not in host:
        return ""
    return host


def normalize(data: dict | None) -> dict | None:
    if not isinstance(data, dict):
        return None
    token = normalize_token(str(data.get("authtoken") or ""))
    domain = normalize_domain(str(data.get("domain") or ""))
    if not token:
        return None
    if not domain:
        return None
    return {
        "authtoken": token,
        "domain": domain,
        "public_url": "https://" + domain,
    }


def load_config() -> dict | None:
    try:
        raw = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return normalize(raw)


def _write_private(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(content, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def write_agent_config(cfg: dict) -> Path:
    """Отдельный конфиг ngrok в папке состояния (не трогает общий ~/.ngrok)."""
    path = agent_config_path()
    content = (
        'version: "3"\n'
        "agent:\n"
        f"  authtoken: {json.dumps(cfg['authtoken'])}\n"
    )
    _write_private(path, content)
    return path


def save_config(data: dict) -> dict:
    cfg = normalize(data)
    if cfg is None:
        raise ValueError("Некорректный authtoken или домен ngrok")
    write_agent_config(cfg)
    _write_private(config_path(), json.dumps({
        "authtoken": cfg["authtoken"],
        "domain": cfg["domain"],
    }, ensure_ascii=False, indent=1))
    return cfg


def clear_config() -> None:
    for path in (config_path(), agent_config_path()):
        try:
            path.unlink()
        except OSError:
            pass


def is_configured() -> bool:
    return load_config() is not None


def ngrok_command(exe: Path, cfg: dict, port: int = config.DEFAULT_PORT,
                  host: str = config.DEFAULT_HOST) -> list[str]:
    return [
        str(exe), "http", f"http://{host}:{port}",
        "--url", cfg["public_url"],
        "--config", str(agent_config_path()),
        "--log", "stdout",
        "--log-format", "logfmt",
        "--log-level", "info",
    ]


def run_tunnel(port: int = config.DEFAULT_PORT, host: str = config.DEFAULT_HOST, out=print) -> int:
    """Держать ngrok-туннель на постоянном домене, переподключаясь при обрывах."""
    cfg = load_config()
    if cfg is None:
        out("ngrok не настроен.")
        return 1
    public_url = cfg["public_url"]

    def emit(msg: str) -> None:
        try:
            out(msg, flush=True)
        except TypeError:
            out(msg)

    saved_path = config.public_url_file()
    saved_path.parent.mkdir(parents=True, exist_ok=True)
    saved_path.write_text(public_url + "\n", encoding="utf-8")
    try:
        write_agent_config(cfg)
    except OSError as exc:
        emit(f"Не удалось записать конфиг ngrok: {exc}")
        return 1
    emit("=" * 60)
    emit(f" ПОСТОЯННЫЙ АДРЕС (ngrok): {public_url}")
    emit("=" * 60)
    child_pid_file = config.state_dir() / "cloudflared.pid"
    proc: subprocess.Popen | None = None
    try:
        while True:
            try:
                exe = ensure_ngrok(out=emit)
            except Exception as exc:
                emit(f"Не удалось скачать ngrok: {exc}")
                time.sleep(15)
                continue
            cmd = ngrok_command(exe, cfg, port=port, host=host)
            kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE,
                            "stderr": subprocess.STDOUT, "text": True,
                            "encoding": "utf-8", "errors": "replace", "bufsize": 1}
            if os.name == "nt":
                kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
            try:
                proc = subprocess.Popen(cmd, **kwargs)
            except OSError as exc:
                emit(f"Ошибка запуска ngrok: {exc}")
                time.sleep(10)
                continue
            try:
                child_pid_file.parent.mkdir(parents=True, exist_ok=True)
                child_pid_file.write_text(str(proc.pid), encoding="utf-8")
            except OSError:
                pass
            try:
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = raw.strip()
                    if not line:
                        continue
                    low = line.lower()
                    if ("error" in low or "err" in low or "warn" in low or "started tunnel" in low
                            or "url=" in low or "failed" in low):
                        emit("ngrok: " + line[:300])
                rc = proc.wait()
            except KeyboardInterrupt:
                emit("Останавливаю ngrok-туннель…")
                break
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                try:
                    if child_pid_file.read_text(encoding="utf-8").strip() == str(proc.pid):
                        child_pid_file.unlink()
                except OSError:
                    pass
                proc = None
            emit(f"ngrok завершился (код {rc}); переподключаюсь через 5 с…")
            time.sleep(5)
    except KeyboardInterrupt:
        emit("Останавливаю ngrok-туннель…")
    return 0
