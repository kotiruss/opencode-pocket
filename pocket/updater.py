"""GitHub release lookup and APK download for the Android in-app updater."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, config

GITHUB_REPO = "kotiruss/opencode-pocket"
LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
ASSET_RE = re.compile(r"^opencode-pocket-(\d+(?:\.\d+)*)\.apk$")
CACHE_TTL_SECONDS = 600
MAX_RELEASE_BYTES = 2_000_000
MAX_APK_BYTES = 5 * 1024 * 1024
HTTP_TIMEOUT_SECONDS = 20
ALLOWED_ASSET_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")

_cache: dict = {"at": 0.0, "release": None}
_clock = time.time
_apk_lock = threading.Lock()
_prefetch_lock = threading.Lock()
_prefetching: set[str] = set()


class UpdateError(Exception):
    """User-facing updater failure."""


def version_key(value: str) -> tuple[int, ...]:
    """Turns '0.3.10' into (0, 3, 10) for numeric version comparison."""
    parts: list[int] = []
    for piece in str(value or "").strip().lstrip("vV").split("."):
        match = re.match(r"^(\d+)", piece)
        if not match:
            break
        parts.append(int(match.group(1)))
    return tuple(parts) or (0,)


def parse_release(data: dict) -> dict:
    """Extracts the newest APK asset from a GitHub release JSON payload."""
    if not isinstance(data, dict):
        raise UpdateError("GitHub вернул неожиданный ответ.")
    tag = str(data.get("tag_name") or "").strip()
    assets = data.get("assets") if isinstance(data.get("assets"), list) else []
    best: tuple[tuple[int, ...], dict] | None = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        match = ASSET_RE.match(name)
        url = str(asset.get("browser_download_url") or "")
        if not match or not url:
            continue
        key = version_key(match.group(1))
        if best is None or key > best[0]:
            digest = str(asset.get("digest") or "").strip().lower()
            sha256 = digest.split("sha256:", 1)[1].strip() if digest.startswith("sha256:") else ""
            best = (key, {
                "version": match.group(1),
                "asset_name": name,
                "asset_url": url,
                "size": int(asset.get("size") or 0),
                "sha256": sha256,
                "tag": tag,
                "page_url": str(data.get("html_url") or ""),
            })
    if best is None:
        raise UpdateError("В последнем релизе GitHub нет APK-файла.")
    return best[1]


def _github_request(url: str, *, accept: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={
        "Accept": accept,
        "User-Agent": f"OpenCodePocket/{__version__}",
        "X-GitHub-Api-Version": "2022-11-28",
    })


def fetch_latest_release(*, force: bool = False) -> dict:
    """Returns the latest release's APK metadata (cached for a few minutes)."""
    now = _clock()
    cached = _cache.get("release")
    if not force and cached is not None and now - float(_cache.get("at") or 0) < CACHE_TTL_SECONDS:
        return dict(cached)
    req = _github_request(LATEST_RELEASE_URL, accept="application/vnd.github+json")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            raw = resp.read(MAX_RELEASE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise UpdateError("Релизы GitHub не найдены.") from exc
        if exc.code in (403, 429):
            raise UpdateError("GitHub временно ограничил проверку обновлений. Попробуйте позже.") from exc
        raise UpdateError(f"GitHub ответил ошибкой HTTP {exc.code}.") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise UpdateError("Не удалось связаться с GitHub. Проверьте интернет на ПК.") from exc
    if len(raw) > MAX_RELEASE_BYTES:
        raise UpdateError("GitHub вернул слишком большой ответ.")
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise UpdateError("GitHub вернул некорректный ответ.") from exc
    release = parse_release(data)
    _cache["at"] = now
    _cache["release"] = dict(release)
    return dict(release)


def clear_cache() -> None:
    _cache["at"] = 0.0
    _cache["release"] = None


def _check_asset_url(url: str) -> None:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_ASSET_HOSTS:
        raise UpdateError("Ссылка на APK в релизе выглядит небезопасно.")


def download_apk(release: dict) -> bytes:
    """Downloads the release APK into memory (it is only tens of kilobytes)."""
    url = str(release.get("asset_url") or "")
    _check_asset_url(url)
    req = _github_request(url, accept="application/octet-stream")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            data = resp.read(MAX_APK_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"Не удалось скачать APK с GitHub (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise UpdateError("Не удалось скачать APK с GitHub. Проверьте интернет на ПК.") from exc
    if len(data) > MAX_APK_BYTES:
        raise UpdateError("APK с GitHub больше допустимого размера.")
    if not data.startswith(b"PK\x03\x04"):
        raise UpdateError("GitHub вернул не APK-файл.")
    size = int(release.get("size") or 0)
    if size > 0 and len(data) != size:
        raise UpdateError("Размер скачанного APK не совпадает с указанным в релизе.")
    expected = str(release.get("sha256") or "").strip().lower()
    if expected and hashlib.sha256(data).hexdigest() != expected:
        raise UpdateError("Контрольная сумма APK не совпала.")
    return data


# --------------------------------------------------------------- APK disk cache
# The phone downloads the APK from Pocket (not from GitHub directly). Keeping the
# verified file on disk means GitHub is contacted at most once per release, and a
# retry/resume after a flaky tunnel never waits for GitHub again.
def apk_cache_dir() -> Path:
    return config.state_dir() / "cache" / "apk"


def _release_key(release: dict) -> str:
    sha = str(release.get("sha256") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", sha):
        return sha
    raw = f"{release.get('version')}|{release.get('asset_name')}|{release.get('size')}|{release.get('asset_url')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def apk_cache_path(release: dict) -> Path:
    key = _release_key(release)
    version = re.sub(r"[^0-9A-Za-z._-]", "_", str(release.get("version") or "apk"))[:32] or "apk"
    return apk_cache_dir() / f"opencode-pocket-{version}-{key[:16]}.apk"


def _cached_file_valid(path: Path, release: dict) -> bool:
    try:
        if not path.is_file():
            return False
        size = int(release.get("size") or 0)
        if size > 0 and path.stat().st_size != size:
            return False
        expected = str(release.get("sha256") or "").strip().lower()
        if expected:
            digest = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                return False
        return path.stat().st_size > 0
    except OSError:
        return False


def cached_apk_path(release: dict) -> Path | None:
    """Returns the verified cached APK path, or None when it is not downloaded yet."""
    path = apk_cache_path(release)
    return path if _cached_file_valid(path, release) else None


def _store_cache_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.part")
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def get_apk_file(release: dict) -> Path:
    """Returns a verified local APK file, downloading it from GitHub only once."""
    path = apk_cache_path(release)
    with _apk_lock:
        if _cached_file_valid(path, release):
            return path
        data = download_apk(release)
        size = int(release.get("size") or 0)
        if size > 0 and len(data) != size:
            raise UpdateError("Размер APK не совпадает с указанным в релизе.")
        expected = str(release.get("sha256") or "").strip().lower()
        if expected and hashlib.sha256(data).hexdigest() != expected:
            raise UpdateError("Контрольная сумма APK не совпала.")
        _store_cache_file(path, data)
        _prune_apk_cache(keep=path)
        return path


def _prune_apk_cache(keep: Path) -> None:
    """Keeps the cache small: the current release plus at most two previous files."""
    try:
        files = [p for p in keep.parent.glob("opencode-pocket-*.apk") if p.is_file()]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        kept = 0
        for item in files:
            if item == keep or kept < 2:
                if item != keep:
                    kept += 1
                continue
            try:
                item.unlink()
            except OSError:
                pass
    except OSError:
        pass


def prefetch_apk(release: dict) -> bool:
    """Starts a background APK download after an update check (best effort)."""
    if cached_apk_path(release) is not None:
        return False
    key = _release_key(release)
    with _prefetch_lock:
        if key in _prefetching:
            return False
        _prefetching.add(key)

    def worker() -> None:
        try:
            get_apk_file(release)
        except Exception:
            pass
        finally:
            with _prefetch_lock:
                _prefetching.discard(key)

    threading.Thread(target=worker, name="pocket-apk-prefetch", daemon=True).start()
    return True
