"""Helpers for running a Cloudflare Quick Tunnel in front of Pocket."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from . import config

URL_RE = re.compile(r"https://(?!api\.|www\.)[a-z0-9][a-z0-9-]*\.trycloudflare\.com")
_DOWNLOAD_URLS = {
    "win32": "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe",
    "linux": "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
    "darwin": "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-darwin-amd64.tgz",
}


def tools_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "tools"


def cloudflared_path() -> Path:
    name = "cloudflared.exe" if os.name == "nt" else "cloudflared"
    local = tools_dir() / name
    if local.exists():
        return local
    found = shutil.which("cloudflared")
    return Path(found) if found else local


def download_url() -> str:
    platform = "win32" if os.name == "nt" else sys.platform
    return _DOWNLOAD_URLS.get(platform, _DOWNLOAD_URLS["linux"])


def _emit(out, msg="") -> None:
    try:
        out(msg, flush=True)
    except TypeError:
        out(msg)


def ensure_cloudflared(out=print) -> Path:
    """Return path to cloudflared, downloading the official binary if needed."""
    path = cloudflared_path()
    if path.exists():
        return path
    if path.name == "cloudflared" and shutil.which("cloudflared"):
        return path
    url = download_url()
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    _emit(out, f"Скачиваю cloudflared: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "opencode-pocket"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(part, "wb") as fh:
        total = 0
        last_report = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            total += len(chunk)
            if total - last_report >= 8 * 1024 * 1024:
                last_report = total
                _emit(out, f"  … {total // (1024 * 1024)} МБ")
    os.replace(part, path)
    if os.name != "nt":
        os.chmod(path, 0o755)
    _emit(out, f"Готово: {path}")
    return path


def run_tunnel(port: int = config.DEFAULT_PORT, host: str = config.DEFAULT_HOST, out=print) -> int:
    """Run cloudflared quick tunnel (or the configured permanent ngrok tunnel)."""
    from . import ngrok

    if ngrok.is_configured():
        return ngrok.run_tunnel(port=port, host=host, out=out)
    try:
        exe = ensure_cloudflared(out=out)
    except Exception as exc:  # network errors, etc.
        _emit(out, f"Не удалось скачать cloudflared: {exc}")
        return 1
    target = f"http://{host}:{port}"
    _emit(out, f"Запускаю туннель Cloudflare на {target} …")
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    proc = subprocess.Popen(
        [str(exe), "tunnel", "--url", target, "--no-autoupdate"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1, **kwargs,
    )
    cf_pid_file = config.state_dir() / "cloudflared.pid"
    try:
        cf_pid_file.parent.mkdir(parents=True, exist_ok=True)
        cf_pid_file.write_text(str(proc.pid), encoding="utf-8")
    except OSError:
        pass
    url = ""
    saved_path = config.public_url_file()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip("\n")
            if not url:
                match = URL_RE.search(line)
                if match:
                    url = match.group(0)
                    saved_path.parent.mkdir(parents=True, exist_ok=True)
                    saved_path.write_text(url + "\n", encoding="utf-8")
                    _emit(out, "")
                    _emit(out, "=" * 60)
                    _emit(out, f" ПУБЛИЧНЫЙ АДРЕС: {url}")
                    _emit(out, "=" * 60)
                    _emit(out, "Теперь в другом окне: python -m pocket pair")
                    _emit(out, "(ссылка из pair будет сразу с этим адресом; живёт 5 минут)")
                    _emit(out, "")
                    continue
            elif "ERR" in line or "error" in line.lower() or "failed" in line.lower():
                _emit(out, "cloudflared: " + line[:300])
    except KeyboardInterrupt:
        _emit(out, "Останавливаю туннель…")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        try:
            if cf_pid_file.read_text(encoding="utf-8").strip() == str(proc.pid):
                cf_pid_file.unlink()
        except OSError:
            pass
        if url:
            try:
                if saved_path.read_text(encoding="utf-8").strip() == url:
                    saved_path.unlink()
            except OSError:
                pass
    if proc.returncode and proc.returncode != 0 and not url:
        _emit(out, f"cloudflared завершился с кодом {proc.returncode}. Проверьте доступ в интернет/Cloudflare.")
    return proc.returncode or 0
