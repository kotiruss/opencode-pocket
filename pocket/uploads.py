"""Chunked photo uploads for the mobile API.

Large base64 JSON posts from a phone over a mobile tunnel are fragile: they are
33% bigger than the image, cannot be resumed, and one dropped TCP connection
loses the whole upload. The phone therefore uploads raw image bytes in small,
idempotent chunks and sends a tiny JSON prompt referencing the finished files.

Chunks are deliberately tiny (a few KiB): on some mobile networks/tunnels even
a 64 KiB streamed request body never arrives (headers reach Pocket, body stalls
until timeout). The phone may also send a chunk wrapped in JSON base64
(``{"offset": N, "data": "..."}``) when raw binary chunks keep failing.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from . import config

UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
UPLOAD_TTL_SECONDS = 2 * 60 * 60
# 4 KiB default: small enough to pass flaky mobile uplinks; the APK shrinks
# further (down to 1 KiB raw / 512 B JSON) if a chunk still times out.
UPLOAD_CHUNK_BYTES = 4 * 1024
MIN_UPLOAD_CHUNK_BYTES = 512
MAX_UPLOAD_CHUNK_BYTES = 256 * 1024
MAX_UPLOAD_IMAGE_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_IMAGES = 4
ALLOWED_MIMES = ("image/jpeg", "image/png", "image/gif", "image/webp")


def upload_chunk_bytes() -> int:
    """Chunk size suggested to the APK; can be tuned via POCKET_UPLOAD_CHUNK_BYTES."""
    raw = (os.environ.get("POCKET_UPLOAD_CHUNK_BYTES") or "").strip()
    try:
        value = int(raw) if raw else 0
    except ValueError:
        value = 0
    if value <= 0:
        return UPLOAD_CHUNK_BYTES
    return max(MIN_UPLOAD_CHUNK_BYTES, min(MAX_UPLOAD_CHUNK_BYTES, value))


class UploadError(Exception):
    def __init__(self, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra


def normalize_mime(value) -> str:
    mime = str(value or "").strip().lower().split(";")[0].strip()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime == "image/x-png":
        mime = "image/png"
    return mime if mime in ALLOWED_MIMES else ""


def image_magic_ok(mime: str, raw: bytes) -> bool:
    if mime == "image/jpeg":
        return raw[:3] == b"\xff\xd8\xff"
    if mime == "image/png":
        return raw[:8] == b"\x89PNG\r\n\x1a\n"
    if mime == "image/gif":
        return raw[:6] in (b"GIF87a", b"GIF89a")
    if mime == "image/webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def clean_image_name(value, index: int, mime: str) -> str:
    name = str(value or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in "\r\n\t\"'<>|")
    name = " ".join(name.split())[:120].strip(". ")
    if not name:
        ext = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}[mime]
        name = f"photo-{index}.{ext}"
    return name


class UploadStore:
    """Disk-backed, per-session chunked upload staging area."""

    def __init__(self, root: Path | None = None, clock=time.time):
        self.root = Path(root) if root is not None else (config.state_dir() / "uploads")
        self.clock = clock
        self._lock = threading.Lock()
        self._last_purge = 0.0

    def _meta_path(self, upload_id: str) -> Path:
        return self.root / f"{upload_id}.json"

    def _data_path(self, upload_id: str) -> Path:
        return self.root / f"{upload_id}.bin"

    def _purge_locked(self) -> None:
        now = self.clock()
        if now - self._last_purge < 60:
            return
        self._last_purge = now
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            for meta_path in self.root.glob("*.json"):
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    upload_id = str(meta.get("id") or "")
                    expires = float(meta.get("expires") or 0)
                except (OSError, ValueError):
                    upload_id = meta_path.stem
                    expires = 0
                if expires and expires > now:
                    continue
                if not UPLOAD_ID_RE.match(upload_id):
                    continue
                try:
                    meta_path.unlink()
                except OSError:
                    pass
                try:
                    self._data_path(upload_id).unlink()
                except OSError:
                    pass
        except OSError:
            pass

    def _read_meta(self, upload_id: str) -> dict:
        if not UPLOAD_ID_RE.match(upload_id or ""):
            raise UploadError("Загрузка не найдена.", 404)
        try:
            meta = json.loads(self._meta_path(upload_id).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise UploadError("Загрузка не найдена или истекла.", 404)
        if not isinstance(meta, dict):
            raise UploadError("Загрузка не найдена или истекла.", 404)
        if float(meta.get("expires") or 0) < self.clock():
            raise UploadError("Загрузка истекла. Прикрепите фото заново.", 410)
        return meta

    def _write_meta(self, meta: dict) -> None:
        path = self._meta_path(meta["id"])
        tmp = path.with_name(f".{path.name}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    def init(self, sid: str, name, mime, size, sha256="") -> dict:
        mime_norm = normalize_mime(mime)
        if not mime_norm:
            raise UploadError("Неподдерживаемый формат изображения. Можно JPEG, PNG, GIF или WebP.")
        try:
            size_int = int(size)
        except (TypeError, ValueError):
            raise UploadError("Некорректный размер изображения.")
        if size_int <= 0:
            raise UploadError("Пустое изображение.")
        if size_int > MAX_UPLOAD_IMAGE_BYTES:
            raise UploadError("Изображение слишком большое (максимум 10 МБ).")
        clean_name = clean_image_name(name, 1, mime_norm)
        digest = str(sha256 or "").strip().lower()
        if digest and not re.fullmatch(r"[0-9a-f]{64}", digest):
            digest = ""
        with self._lock:
            self._purge_locked()
            self.root.mkdir(parents=True, exist_ok=True)
            upload_id = secrets.token_urlsafe(18)
            while self._meta_path(upload_id).exists() or self._data_path(upload_id).exists():
                upload_id = secrets.token_urlsafe(18)
            now = self.clock()
            meta = {
                "id": upload_id,
                "sid": sid,
                "name": clean_name,
                "mime": mime_norm,
                "size": size_int,
                "received": 0,
                "sha256": digest,
                "created": now,
                "expires": now + UPLOAD_TTL_SECONDS,
            }
            self._data_path(upload_id).write_bytes(b"")
            self._write_meta(meta)
        return {
            "ok": True,
            "upload_id": upload_id,
            "chunk_size": upload_chunk_bytes(),
            "received": 0,
            "size": size_int,
        }

    def status(self, sid: str, upload_id: str) -> dict:
        with self._lock:
            meta = self._read_meta(upload_id)
            if meta.get("sid") != sid:
                raise UploadError("Загрузка не найдена.", 404)
            received = int(meta.get("received") or 0)
            size = int(meta.get("size") or 0)
            return {
                "ok": True,
                "upload_id": upload_id,
                "received": received,
                "size": size,
                "complete": received == size,
            }

    def put_chunk(self, sid: str, upload_id: str, offset: int, data: bytes) -> dict:
        if offset < 0:
            raise UploadError("Некорректное смещение загрузки.")
        if not data:
            raise UploadError("Пустой фрагмент изображения.")
        if len(data) > MAX_UPLOAD_CHUNK_BYTES:
            raise UploadError("Слишком большой фрагмент загрузки.", 413)
        with self._lock:
            meta = self._read_meta(upload_id)
            if meta.get("sid") != sid:
                raise UploadError("Загрузка не найдена.", 404)
            size = int(meta.get("size") or 0)
            received = int(meta.get("received") or 0)
            if offset + len(data) > size:
                raise UploadError("Фрагмент выходит за размер изображения.")
            if offset > received:
                raise UploadError(
                    "Пропущен предыдущий фрагмент.", 409,
                    received=received, size=size, upload_id=upload_id,
                )
            path = self._data_path(upload_id)
            with path.open("r+b") as fh:
                fh.seek(offset)
                fh.write(data)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            received = max(received, offset + len(data))
            meta["received"] = received
            self._write_meta(meta)
        return {
            "ok": True,
            "upload_id": upload_id,
            "received": received,
            "size": size,
            "complete": received == size,
        }

    def claim(self, sid: str, upload_ids, existing_count: int = 0) -> tuple[list[dict], list[dict], list[str]]:
        """Reads completed uploads -> (OpenCode files, log summary, ids to clean)."""
        if not isinstance(upload_ids, list):
            raise UploadError("Некорректный список загрузок.")
        if not upload_ids:
            return [], [], []
        if existing_count + len(upload_ids) > MAX_UPLOAD_IMAGES:
            raise UploadError(f"Слишком много изображений (максимум {MAX_UPLOAD_IMAGES}).")
        files: list[dict] = []
        summary: list[dict] = []
        clean_ids: list[str] = []
        with self._lock:
            for index, raw_id in enumerate(upload_ids):
                upload_id = str(raw_id or "")
                meta = self._read_meta(upload_id)
                if meta.get("sid") != sid:
                    raise UploadError("Загрузка не найдена.", 404)
                size = int(meta.get("size") or 0)
                received = int(meta.get("received") or 0)
                path = self._data_path(upload_id)
                if received != size or not path.is_file() or path.stat().st_size != size:
                    raise UploadError("Фото загружено не полностью. Повторите отправку.", 409)
                raw = path.read_bytes()
                if len(raw) != size or not raw:
                    raise UploadError("Фото загружено не полностью. Повторите отправку.", 409)
                mime = normalize_mime(meta.get("mime"))
                if not mime or not image_magic_ok(mime, raw):
                    raise UploadError("Содержимое изображения не совпадает с форматом.")
                expected = str(meta.get("sha256") or "").strip().lower()
                if expected and hashlib.sha256(raw).hexdigest() != expected:
                    raise UploadError("Контрольная сумма фото не совпала. Прикрепите фото заново.")
                name = clean_image_name(meta.get("name"), existing_count + index + 1, mime)
                files.append({
                    "uri": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}",
                    "name": name,
                })
                summary.append({"name": name, "mime": mime, "bytes": len(raw), "upload_id": upload_id})
                clean_ids.append(upload_id)
        return files, summary, clean_ids

    def cleanup(self, upload_ids: list[str]) -> None:
        if not upload_ids:
            return
        with self._lock:
            for upload_id in upload_ids:
                if not UPLOAD_ID_RE.match(upload_id or ""):
                    continue
                for path in (self._meta_path(upload_id), self._data_path(upload_id)):
                    try:
                        path.unlink()
                    except OSError:
                        pass
