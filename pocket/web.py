"""HTTP server: tiny server-rendered UI in front of the local OpenCode API."""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
import socket
import sys
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, config, render, updater, uploads
from .auth import Auth, cookie_name, parse_cookie
from .oc import ALLOWED_DECISIONS, OCError, OpenCodeClient
from .store import Store

SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_BODY = 100_000
# POST /api/m/session/<id>/send may carry base64 photos (see _parse_images).
MAX_SEND_BODY = 28 * 1024 * 1024
MAX_IMAGES = 4
MAX_IMAGE_BYTES = 10 * 1024 * 1024
IMAGE_MIMES = ("image/jpeg", "image/png", "image/gif", "image/webp")
PROMPT_MAX = 20_000
MSG_LIMIT = 12
SESSIONS_LIMIT = 30
# Seconds of silence while reading one upload chunk body before answering 408.
RAW_READ_TIMEOUT = 15.0

_FORM_FIELD_KEYS = (
    "title", "description", "required", "hidden", "when", "format", "minLength", "maxLength",
    "pattern", "placeholder", "default", "options", "custom", "minimum", "maximum",
    "minItems", "maxItems", "url",
)


def _normalize_image_mime(value) -> str:
    mime = str(value or "").strip().lower().split(";")[0].strip()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime == "image/x-png":
        mime = "image/png"
    return mime if mime in IMAGE_MIMES else ""


def _image_magic_ok(mime: str, raw: bytes) -> bool:
    if mime == "image/jpeg":
        return raw[:3] == b"\xff\xd8\xff"
    if mime == "image/png":
        return raw[:8] == b"\x89PNG\r\n\x1a\n"
    if mime == "image/gif":
        return raw[:6] in (b"GIF87a", b"GIF89a")
    if mime == "image/webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def _clean_image_name(value, index: int, mime: str) -> str:
    name = str(value or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable() and ch not in "\r\n\t\"'<>|")
    name = " ".join(name.split())[:120].strip(". ")
    if not name:
        ext = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}[mime]
        name = f"photo-{index}.{ext}"
    return name


def _parse_images(raw_images):
    """Validate mobile API photos -> (OpenCode files, log summary, error message)."""
    if raw_images is None:
        return [], [], None
    if not isinstance(raw_images, list):
        return [], [], "Некорректный список изображений"
    if len(raw_images) > MAX_IMAGES:
        return [], [], f"Слишком много изображений (максимум {MAX_IMAGES})"
    files: list[dict] = []
    summary: list[dict] = []
    max_b64 = ((MAX_IMAGE_BYTES + 2) // 3) * 4 + 8
    for index, item in enumerate(raw_images):
        if not isinstance(item, dict):
            return [], [], "Некорректное изображение"
        mime = _normalize_image_mime(item.get("mime"))
        if not mime:
            return [], [], "Неподдерживаемый формат изображения. Можно JPEG, PNG, GIF или WebP."
        raw_data = item.get("data")
        if not isinstance(raw_data, str):
            return [], [], "Некорректные данные изображения"
        b64 = "".join(raw_data.split())
        if not b64:
            return [], [], "Пустое изображение"
        if len(b64) > max_b64:
            return [], [], f"Изображение слишком большое (максимум {MAX_IMAGE_BYTES // (1024 * 1024)} МБ)"
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError):
            return [], [], "Некорректные данные изображения"
        if not raw:
            return [], [], "Пустое изображение"
        if len(raw) > MAX_IMAGE_BYTES:
            return [], [], f"Изображение слишком большое (максимум {MAX_IMAGE_BYTES // (1024 * 1024)} МБ)"
        if not _image_magic_ok(mime, raw):
            return [], [], "Содержимое изображения не совпадает с форматом."
        name = _clean_image_name(item.get("name"), index + 1, mime)
        files.append({
            "uri": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}",
            "name": name,
        })
        summary.append({"name": name, "mime": mime, "bytes": len(raw), "b64_bytes": len(b64)})
    return files, summary, None


def _clean_form_value(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("Недопустимое число в ответе")
        return value
    if isinstance(value, str):
        if len(value) > PROMPT_MAX:
            raise ValueError("Слишком длинный текст ответа")
        return value
    if isinstance(value, list):
        if len(value) > 200:
            raise ValueError("Слишком много значений в ответе")
        result = []
        for item in value:
            if not isinstance(item, str) or len(item) > 2000:
                raise ValueError("Недопустимое значение в списке ответа")
            result.append(item)
        return result
    raise ValueError("Недопустимый тип значения ответа")


def _clean_form_answer(answer) -> dict:
    if not isinstance(answer, dict) or len(answer) > 100:
        raise ValueError("Некорректный ответ на форму")
    clean: dict = {}
    for key, value in answer.items():
        if not isinstance(key, str) or not (1 <= len(key) <= 128):
            raise ValueError("Некорректное поле ответа")
        clean[key] = _clean_form_value(value)
    return clean


def _sanitize_form_fields(fields) -> list[dict]:
    result = []
    for field in fields if isinstance(fields, list) else []:
        if not isinstance(field, dict):
            continue
        key = field.get("key")
        ftype = field.get("type")
        if not isinstance(key, str) or not key or not isinstance(ftype, str) or not ftype:
            continue
        item = {"key": key, "type": ftype}
        for name in _FORM_FIELD_KEYS:
            if name in field:
                item[name] = field[name]
        options = item.get("options")
        if isinstance(options, list):
            cleaned_options = []
            for option in options:
                if not isinstance(option, dict):
                    continue
                value = option.get("value")
                label = option.get("label")
                if not isinstance(value, str) or not isinstance(label, str):
                    continue
                opt = {"value": value, "label": label}
                if isinstance(option.get("description"), str):
                    opt["description"] = option["description"]
                cleaned_options.append(opt)
            item["options"] = cleaned_options
        result.append(item)
    return result


def _mobile_forms(forms) -> list[dict]:
    result = []
    for form in forms or []:
        if not isinstance(form, dict):
            continue
        fid = form.get("id")
        if not isinstance(fid, str) or not (1 <= len(fid) <= 200):
            continue
        fields = _sanitize_form_fields(form.get("fields"))
        result.append({
            "id": fid,
            "title": str(form.get("title") or "Вопрос агента"),
            "fields": fields,
        })
    return result


def _pinned_ids(store: Store) -> set[str]:
    with store._lock:
        store.refresh()
        pins = store.data.get("session_pins") or {}
        return {str(sid) for sid, ts in pins.items() if ts}


def _set_pinned(store: Store, sid: str, pinned: bool) -> None:
    with store._lock:
        store.refresh()
        pins = store.data.setdefault("session_pins", {})
        if pinned:
            pins[sid] = int(time.time() * 1000)
        else:
            pins.pop(sid, None)
        store.save()


def _collect_directories(oc: OpenCodeClient) -> list[str]:
    dirs: list[str] = []
    try:
        projects = oc.list_projects()
    except OCError:
        projects = []
    for p in sorted(projects, key=lambda x: x.get("active") or 0, reverse=True):
        d = p.get("canonical")
        if d and d not in dirs:
            dirs.append(d)
    for s in oc.list_sessions(limit=SESSIONS_LIMIT):
        d = (s.get("location") or {}).get("directory")
        if d and d not in dirs:
            dirs.append(d)
    return dirs[:50]


class PocketServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, store: Store, oc: OpenCodeClient, *, cookie_secure: bool | None = None,
                 upload_store: uploads.UploadStore | None = None):
        self.store = store
        self.auth = Auth(store)
        self.oc = oc
        self.uploads = upload_store or uploads.UploadStore()
        self.cookie_secure = config.cookie_secure() if cookie_secure is None else cookie_secure
        super().__init__(server_address, PocketHandler)


class PocketHandler(BaseHTTPRequestHandler):
    server_version = f"Pocket/{__version__}"
    protocol_version = "HTTP/1.0"

    # -------------------------------------------------------------- plumbing
    def version_string(self) -> str:
        return self.server_version

    def log_request(self, code="-", size="-") -> None:
        try:
            path = urllib.parse.urlsplit(getattr(self, "path", "") or "").path
            if path.startswith("/auth/connect/"):
                path = "/auth/connect/<redacted>"
            ip = self._client_ip()
            sys.stderr.write(f"[pocket] {ip} {getattr(self, 'command', '-')} {path} {code} {size}\n")
            sys.stderr.flush()
        except Exception:
            pass

    def log_message(self, format, *args) -> None:  # noqa: A002 - silence default noisy logger
        pass

    def _client_ip(self) -> str:
        peer = self.client_address[0] if self.client_address else ""
        if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            forwarded = (self.headers.get("CF-Connecting-IP") or "").strip()
            if forwarded and len(forwarded) <= 64 and " " not in forwarded:
                return forwarded
        return peer or "unknown"

    def _device_name(self) -> str:
        ua = (self.headers.get("User-Agent") or "").strip()
        ua = " ".join(ua.split())
        return ua[:160] or "устройство"

    def _cookie_header(self, value: str, max_age: int) -> str:
        parts = [f"{cookie_name()}={value}", "Path=/", f"Max-Age={int(max_age)}", "HttpOnly", "SameSite=Strict"]
        if self.server.cookie_secure:
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_cookie_header(self) -> str:
        return self._cookie_header("", 0)

    def _send(self, status: int, body: bytes = b"", *, content_type: str = "text/html; charset=utf-8",
              cookies: list[str] | None = None, location: str | None = None,
              extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        if location is not None:
            self.send_header("Location", location)
        if body or status not in (204, 304):
            if content_type:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
        )
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if body and self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionError, OSError):
                pass
        self._finish_response()

    def _finish_response(self) -> None:
        """Send FIN and let the peer drain the response before closing the socket.

        BaseHTTPRequestHandler/TCPServer would otherwise close the socket right
        after the last write. On Windows, or when forwarding through a tunnel
        such as ngrok, that can reset the connection while response bytes are
        still queued, truncating large bodies (notably the APK download) and
        leaving the phone waiting for the rest until its read timeout.
        """
        try:
            self.wfile.flush()
        except Exception:
            pass
        conn = self.connection
        try:
            conn.shutdown(socket.SHUT_WR)
        except OSError:
            return
        try:
            conn.settimeout(2.0)
            while conn.recv(4096):
                pass
        except OSError:
            pass

    @staticmethod
    def _parse_range(header: str | None, size: int):
        """Parses a single ``bytes=`` range -> (start, end) or 'invalid' or None."""
        if not header:
            return None
        value = header.strip()
        if not value.lower().startswith("bytes=") or "," in value:
            return None
        spec = value[6:].strip()
        if "-" not in spec:
            return "invalid"
        first, last = spec.split("-", 1)
        first, last = first.strip(), last.strip()
        try:
            if first == "":
                if not last.isdigit():
                    return "invalid"
                suffix = int(last)
                if suffix <= 0:
                    return "invalid"
                start = max(0, size - suffix)
                end = size - 1
            else:
                if not first.isdigit() or (last != "" and not last.isdigit()):
                    return "invalid"
                start = int(first)
                end = int(last) if last != "" else size - 1
        except ValueError:
            return "invalid"
        if start >= size or end < start:
            return "invalid"
        return start, min(end, size - 1)

    def _send_apk_file(self, path, release: dict) -> None:
        size = path.stat().st_size
        parsed = self._parse_range(self.headers.get("Range"), size)
        if parsed == "invalid":
            self._send(
                416, b"", content_type=None,
                extra_headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"},
            )
            return
        if parsed is None:
            status, start, end = 200, 0, size - 1
        else:
            status, (start, end) = 206, parsed
        length = end - start + 1
        etag = '"' + str(release.get("sha256") or "")[:64] + '"'
        filename = str(release.get("asset_name") or "opencode-pocket.apk")
        self.send_response(status)
        self.send_header("Content-Type", "application/vnd.android.package-archive")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("ETag", etag)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        sent = 0
        try:
            with path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    remaining -= len(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        self._log_api(
            f"apk sent: status={status} start={start} end={end} bytes={sent}/{length} total={size}"
        )
        self._finish_response()

    def _html(self, status: int, text: str, cookies: list[str] | None = None) -> None:
        self._send(status, text.encode("utf-8"), cookies=cookies)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, content_type="application/json; charset=utf-8")

    def _redirect(self, location: str, cookies: list[str] | None = None, status: int = 303) -> None:
        self._send(status, b"", content_type=None, cookies=cookies, location=location)

    def _log_api(self, message: str) -> None:
        """Structured log line for mobile API actions (never includes photo bytes)."""
        try:
            sys.stderr.write(f"[pocket-api] {self._client_ip()} {message}\n")
            sys.stderr.flush()
        except Exception:
            pass

    def _read_form(self) -> dict[str, str] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._html(413, render.render_error("Слишком большой запрос", "Тело запроса слишком велико."))
            return None
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype != "application/x-www-form-urlencoded":
            self._html(415, render.render_error("Неподдерживаемый запрос", "Ожидалась HTML-форма."))
            return None
        raw = self.rfile.read(length) if length else b""
        try:
            parsed = urllib.parse.parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True, max_num_fields=50)
        except ValueError:
            self._html(400, render.render_error("Ошибка запроса", "Не удалось разобрать форму."))
            return None
        return {k: v[0] for k, v in parsed.items()}

    def _read_json(self, max_bytes: int = MAX_BODY) -> dict | None:
        path = urllib.parse.urlsplit(self.path or "").path
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > max_bytes:
            self._log_api(f"json rejected: content-length={length} limit={max_bytes} path={path}")
            self._json(413, {"error": "too large"})
            return None
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype != "application/json":
            self._log_api(f"json rejected: content-type={ctype!r} path={path}")
            self._json(415, {"error": "expected application/json"})
            return None
        if length:
            started = time.monotonic()
            buf = bytearray()
            try:
                while len(buf) < length:
                    part = self.rfile.read1(min(65536, length - len(buf)))
                    if not part:
                        break
                    buf.extend(part)
            except (TimeoutError, socket.timeout, OSError) as exc:
                self._log_api(
                    f"json read timeout: got={len(buf)}/{length} after={time.monotonic() - started:.1f}s "
                    f"expect={(self.headers.get('Expect') or '').strip().lower()!r} path={path} error={exc}"
                )
                self._json(408, {"error": "read timeout"})
                return None
            raw = bytes(buf)
        else:
            raw = b"{}"
        if length and len(raw) != length:
            self._log_api(f"json short read: got={len(raw)} expected={length} path={path}")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            self._log_api(f"json bad utf-8: at={exc.start} bytes={len(raw)} expected={length} path={path}")
            self._json(400, {"error": "bad json"})
            return None
        if not text.strip():
            text = "{}"
        try:
            data = json.loads(text)
        except ValueError as exc:
            tail = raw[-8:].hex()
            self._log_api(
                f"json parse error: {type(exc).__name__}: {str(exc)[:120]} "
                f"bytes={len(raw)} expected={length} tail={tail} path={path}"
            )
            self._json(400, {"error": "bad json"})
            return None
        if not isinstance(data, dict):
            self._log_api(f"json bad: expected object got={type(data).__name__} bytes={len(raw)} path={path}")
            self._json(400, {"error": "bad json"})
            return None
        return data

    def _read_raw(self, max_bytes: int) -> bytes | None:
        """Reads a bounded binary body (one photo chunk) with idle-timeout diagnostics."""
        path = urllib.parse.urlsplit(self.path or "").path
        try:
            length = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            length = -1
        if length <= 0 or length > max_bytes:
            self._log_api(f"raw rejected: content-length={length} limit={max_bytes} path={path}")
            self._json(413 if length > max_bytes else 400, {"error": "bad chunk size"})
            return None
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype not in ("application/octet-stream", "image/jpeg", "image/png",
                                   "image/gif", "image/webp"):
            self._log_api(f"raw rejected: content-type={ctype!r} path={path}")
            self._json(415, {"error": "expected application/octet-stream"})
            return None
        expect = (self.headers.get("Expect") or "").strip().lower()
        if expect == "100-continue":
            # Pocket answers with HTTP/1.0, so BaseHTTPRequestHandler does not
            # send the interim 100 itself; some clients wait for it before
            # sending the body.
            try:
                self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                self.wfile.flush()
            except OSError:
                return None
        try:
            self.connection.settimeout(RAW_READ_TIMEOUT)
        except OSError:
            pass
        started = time.monotonic()
        buf = bytearray()
        try:
            while len(buf) < length:
                part = self.rfile.read1(min(65536, length - len(buf)))
                if not part:
                    break
                buf.extend(part)
        except (TimeoutError, socket.timeout, OSError) as exc:
            self._log_api(
                f"raw read timeout: got={len(buf)}/{length} after={time.monotonic() - started:.1f}s "
                f"expect={expect!r} te={self.headers.get('Transfer-Encoding')!r} path={path} error={exc}"
            )
            self._json(408, {"error": "chunk read timeout"})
            return None
        if len(buf) != length:
            self._log_api(
                f"raw short read: got={len(buf)} expected={length} "
                f"after={time.monotonic() - started:.1f}s path={path}"
            )
            self._json(400, {"error": "short chunk"})
            return None
        return bytes(buf)

    def _session(self) -> dict | None:
        token = parse_cookie(self.headers.get("Cookie"), cookie_name())
        return self.server.auth.lookup_session(token)

    def _api_session(self) -> dict | None:
        header = self.headers.get("Authorization") or ""
        token = ""
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
        if not token:
            token = (self.headers.get("X-Pocket-Token") or "").strip()
        return self.server.auth.lookup_session(token) if token else None

    def _csrf(self, session: dict) -> str:
        return self.server.auth.csrf_token(session["sid"])

    def _check_csrf(self, session: dict, form: dict) -> bool:
        if self.server.auth.verify_csrf(session["sid"], form.get("csrf")):
            return True
        self._html(400, render.render_error("Запрос отклонён", "Неверный или устаревший токен формы. Обновите страницу и повторите."))
        return False

    # --------------------------------------------------------------- dispatch
    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        try:
            self._route(method)
        except OCError as exc:
            status = 404 if exc.status == 404 else 502
            title = "Не найдено" if status == 404 else "Ошибка OpenCode"
            self._html(status, render.render_error(title, exc.message, back="/"))
        except Exception:
            traceback.print_exc()
            try:
                self._html(500, render.render_error("Внутренняя ошибка", "Что-то пошло не так на сервере. Подробности в консоли."))
            except Exception:
                pass

    def _route(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path or "/")
        path = urllib.parse.unquote(parsed.path or "/")
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        def param(name: str, default: str = "") -> str:
            values = params.get(name)
            return values[0] if values else default

        if method == "GET" and path == "/favicon.ico":
            self._send(204, b"", content_type=None)
            return

        if path.startswith("/api/m/"):
            self._route_mobile(method, path, param)
            return

        if method == "POST":
            form = self._read_form()
            if form is None:
                return
        else:
            form = {}

        auth: Auth = self.server.auth
        oc: OpenCodeClient = self.server.oc

        # ------------------------------------------------------------ public
        if path == "/login":
            if method == "GET":
                if self._session() is not None:
                    self._redirect("/")
                    return
                ip = self._client_ip()
                locked = auth.is_locked(ip)
                self._html(200, render.render_login(locked=locked))
                return
            # POST /login
            ip = self._client_ip()
            locked = auth.is_locked(ip)
            if locked > 0:
                self._html(429, render.render_login(locked=locked))
                return
            password = form.get("password") or ""
            if auth.check_password(password[:200]):
                auth.record_success(ip)
                _sid, token = auth.create_session(self._device_name(), ip)
                cookie = self._cookie_header(token, auth.session_ttl)
                self._redirect("/", cookies=[cookie])
                return
            auth.record_failure(ip)
            locked = auth.is_locked(ip)
            self._html(401, render.render_login(error="Неверный пароль.", locked=locked))
            return

        if path.startswith("/auth/connect/"):
            token = path[len("/auth/connect/"):]
            name = auth.consume_pair_token(token) if method == "GET" else None
            if not name:
                self._html(410, render.render_message_notice(
                    "Ссылка недействительна",
                    "Одноразовая ссылка уже использована или истекла (живёт 5 минут). Создайте новую на компьютере: python -m pocket pair",
                ))
                return
            ip = self._client_ip()
            _sid, cookie_token = auth.create_session(name, ip)
            self._redirect("/", cookies=[self._cookie_header(cookie_token, auth.session_ttl)])
            return

        # ------------------------------------------------------- authenticated
        if path == "/logout" and method == "POST":
            session = self._session()
            if session is None:
                self._redirect("/login")
                return
            if not self._check_csrf(session, form):
                return
            auth.revoke_session(session["sid"])
            self._redirect("/login", cookies=[self._clear_cookie_header()])
            return

        session = self._session()
        if session is None:
            if method == "GET":
                self._redirect("/login")
            else:
                self._redirect("/login")
            return
        sid_session = session["sid"]
        csrf = self._csrf(session)

        if method == "GET" and path == "/":
            q = " ".join(param("q").split())[:200]
            sessions = oc.list_sessions(limit=SESSIONS_LIMIT, search=q or None, archived=False)
            active = oc.active_ids()
            self._html(200, render.render_home(sessions, active, csrf, query=q))
            return

        if path == "/new":
            if method == "GET":
                dirs = _collect_directories(oc)
                default_dir = dirs[0] if dirs else ""
                self._html(200, render.render_new(dirs, default_dir, csrf))
                return
            if not self._check_csrf(session, form):
                return
            directory = (form.get("custom_directory") or "").strip() or (form.get("directory") or "").strip()
            title = " ".join((form.get("title") or "").split())[:200]
            if not directory or len(directory) > 500 or "\x00" in directory:
                self._html(400, render.render_error("Не указана папка", "Выберите проект или введите путь к папке.", back="/new"))
                return
            created = oc.create_session(directory, title or None)
            new_id = created.get("id") or ""
            if not SID_RE.match(new_id):
                self._html(502, render.render_error("OpenCode не создал сессию", "Сервер не вернул идентификатор сессии.", back="/new"))
                return
            self._redirect("/s/" + urllib.parse.quote(new_id, safe=""))
            return

        if path == "/devices":
            if method == "GET":
                notice = ""
                if param("revoked") == "1":
                    notice = "Доступ устройства отозван."
                self._html(200, render.render_devices(auth.list_sessions(), sid_session, csrf, notice=notice))
                return

        if method == "POST" and path == "/devices/revoke":
            if not self._check_csrf(session, form):
                return
            target = form.get("sid") or ""
            auth.revoke_session(target)
            if target == sid_session:
                self._redirect("/login", cookies=[self._clear_cookie_header()])
            else:
                self._redirect("/devices?revoked=1")
            return

        if method == "POST" and path == "/devices/revoke-all":
            if not self._check_csrf(session, form):
                return
            auth.revoke_all()
            self._redirect("/login", cookies=[self._clear_cookie_header()])
            return

        # /s/<sessionID>[/action]
        m = re.match(r"^/s/([^/]+)(?:/(send|interrupt|permission))?$", path)
        if m:
            sid = m.group(1)
            action = m.group(2)
            if not SID_RE.match(sid):
                self._html(404, render.render_error("Сессия не найдена", "Некорректный идентификатор сессии."))
                return
            quoted = urllib.parse.quote(sid, safe="")

            if action is None and method == "GET":
                full = param("full") == "1"
                live = param("live") == "1"
                try:
                    sess = oc.get_session(sid)
                except OCError as exc:
                    if exc.status == 404:
                        self._html(404, render.render_error("Сессия не найдена", "Возможно, она удалена.", back="/"))
                        return
                    raise
                messages = oc.get_messages(sid, limit=MSG_LIMIT)
                active = sid in oc.active_ids()
                permissions = oc.list_permissions(sid)
                html_text, _ = render.render_session(
                    sess, messages, active, permissions, sid, csrf,
                    full=full, live=live, sent=param("sent") == "1",
                )
                self._html(200, html_text)
                return

            if method == "POST":
                if not self._check_csrf(session, form):
                    return
                if action == "send":
                    text = (form.get("text") or "").strip()
                    if not text:
                        self._html(400, render.render_error("Пустое сообщение", "Введите текст запроса.", back=f"/s/{quoted}"))
                        return
                    if len(text) > PROMPT_MAX:
                        self._html(400, render.render_error("Слишком длинное сообщение", f"Максимум {PROMPT_MAX} символов.", back=f"/s/{quoted}"))
                        return
                    oc.send_prompt(sid, text)
                    self._redirect(f"/s/{quoted}?sent=1")
                    return
                if action == "interrupt":
                    oc.interrupt(sid)
                    self._redirect(f"/s/{quoted}")
                    return
                if action == "permission":
                    request_id = form.get("request_id") or ""
                    decision = form.get("decision") or ""
                    if decision not in ALLOWED_DECISIONS or not request_id or len(request_id) > 200:
                        self._html(400, render.render_error("Неверный ответ", "Некорректный запрос разрешения.", back=f"/s/{quoted}"))
                        return
                    oc.reply_permission(sid, request_id, decision)
                    self._redirect(f"/s/{quoted}")
                    return

        self._html(404, render.render_error("Страница не найдена", "Такой страницы нет.", back="/"))

    # ------------------------------------------------------------ mobile JSON API
    def _route_mobile(self, method: str, path: str, param) -> None:
        """Small JSON API for the Android app (token in Authorization: Bearer)."""
        auth: Auth = self.server.auth
        oc: OpenCodeClient = self.server.oc

        if path == "/api/m/login":
            if method != "POST":
                self._json(405, {"error": "method not allowed"})
                return
            data = self._read_json()
            if data is None:
                return
            ip = self._client_ip()
            locked = auth.is_locked(ip)
            if locked > 0:
                self._json(429, {"error": f"Слишком много попыток. Подождите {locked} сек."})
                return
            password = str(data.get("password") or "")[:200]
            if not auth.check_password(password):
                auth.record_failure(ip)
                locked = auth.is_locked(ip)
                if locked > 0:
                    self._json(429, {"error": f"Слишком много попыток. Подождите {locked} сек."})
                else:
                    self._json(401, {"error": "Неверный пароль."})
                return
            auth.record_success(ip)
            name = " ".join(str(data.get("name") or "").split())[:120] or self._device_name()
            sid, token = auth.create_session(name, ip)
            self._json(200, {
                "ok": True, "token": token, "sid": sid, "name": name,
                "expires_days": auth.session_ttl // 86400,
            })
            return

        if path == "/api/m/pair":
            if method != "POST":
                self._json(405, {"error": "method not allowed"})
                return
            data = self._read_json()
            if data is None:
                return
            code = str(data.get("code") or "").strip()
            if "/auth/connect/" in code:
                code = code.split("/auth/connect/", 1)[1]
            code = code.split("?", 1)[0].split("#", 1)[0].strip("/")
            name = " ".join(str(data.get("name") or "").split())[:120] or self._device_name()
            device_name = auth.consume_pair_token(code)
            if not device_name:
                self._json(410, {"error": "Код недействителен или истёк. Выпустите новый: pocket.cmd pair"})
                return
            sid, token = auth.create_session(name or device_name, self._client_ip())
            self._json(200, {
                "ok": True, "token": token, "sid": sid, "name": name or device_name,
                "expires_days": auth.session_ttl // 86400,
            })
            return

        session = self._api_session()
        if session is None:
            self._json(401, {"error": "unauthorized"})
            return

        try:
            upload_init = re.match(r"^/api/m/session/([^/]+)/upload/init$", path)
            if upload_init and method == "POST":
                sid = upload_init.group(1)
                if not SID_RE.match(sid):
                    self._json(404, {"error": "not found"})
                    return
                data = self._read_json()
                if data is None:
                    return
                try:
                    result = self.server.uploads.init(
                        sid, data.get("name"), data.get("mime"), data.get("size"), data.get("sha256"),
                    )
                except uploads.UploadError as exc:
                    self._log_api(f"upload init rejected sid={sid} error={exc.message!r}")
                    self._json(exc.status, {"error": exc.message, **exc.extra})
                    return
                self._log_api(
                    f"upload init sid={sid} id={result['upload_id']} size={result['size']} "
                    f"chunk_size={result['chunk_size']}"
                )
                self._json(200, result)
                return

            upload_chunk = re.match(r"^/api/m/session/([^/]+)/upload/([A-Za-z0-9_-]{16,64})$", path)
            if upload_chunk and method == "POST":
                sid = upload_chunk.group(1)
                upload_id = upload_chunk.group(2)
                if not SID_RE.match(sid):
                    self._json(404, {"error": "not found"})
                    return
                try:
                    offset = int(param("offset"))
                except (TypeError, ValueError):
                    offset = -1
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype == "application/json":
                    # Small JSON base64 fallback for networks where raw binary
                    # request bodies never arrive (see uploads.py docstring).
                    try:
                        self.connection.settimeout(RAW_READ_TIMEOUT)
                    except OSError:
                        pass
                    data_json = self._read_json(max_bytes=uploads.MAX_UPLOAD_CHUNK_BYTES * 2)
                    if data_json is None:
                        return
                    if offset < 0:
                        try:
                            offset = int(data_json.get("offset"))
                        except (TypeError, ValueError):
                            offset = -1
                    if offset < 0:
                        self._json(400, {"error": "Некорректное смещение загрузки."})
                        return
                    b64 = data_json.get("data")
                    if not isinstance(b64, str) or not b64.strip():
                        self._json(400, {"error": "Пустой фрагмент изображения."})
                        return
                    try:
                        raw = base64.b64decode("".join(b64.split()), validate=True)
                    except (binascii.Error, ValueError):
                        self._json(400, {"error": "Некорректные данные фрагмента."})
                        return
                    mode = "json"
                else:
                    if offset < 0:
                        self._json(400, {"error": "Некорректное смещение загрузки."})
                        return
                    raw = self._read_raw(uploads.MAX_UPLOAD_CHUNK_BYTES)
                    if raw is None:
                        return
                    mode = "raw"
                try:
                    result = self.server.uploads.put_chunk(sid, upload_id, offset, raw)
                except uploads.UploadError as exc:
                    self._log_api(
                        f"upload chunk rejected sid={sid} id={upload_id} offset={offset} "
                        f"bytes={len(raw)} mode={mode} status={exc.status} error={exc.message!r}"
                    )
                    self._json(exc.status, {"error": exc.message, **exc.extra})
                    return
                self._log_api(
                    f"upload chunk sid={sid} id={upload_id} offset={offset} bytes={len(raw)} "
                    f"mode={mode} received={result['received']}/{result['size']}"
                )
                self._json(200, result)
                return

            upload_status = re.match(r"^/api/m/session/([^/]+)/upload/([A-Za-z0-9_-]{16,64})$", path)
            if upload_status and method == "GET":
                sid = upload_status.group(1)
                upload_id = upload_status.group(2)
                try:
                    result = self.server.uploads.status(sid, upload_id)
                except uploads.UploadError as exc:
                    self._json(exc.status, {"error": exc.message, **exc.extra})
                    return
                self._json(200, result)
                return

            if path == "/api/m/me" and method == "GET":
                self._json(200, {
                    "sid": session["sid"], "name": session.get("name") or "",
                    "expires": session.get("expires") or 0,
                })
                return

            if path == "/api/m/app/update" and method == "GET":
                try:
                    rel = updater.fetch_latest_release()
                except updater.UpdateError as exc:
                    self._json(502, {"error": str(exc)})
                    return
                cached = updater.cached_apk_path(rel) is not None
                if not cached:
                    updater.prefetch_apk(rel)
                self._json(200, {
                    "latest_version": rel["version"],
                    "latest_tag": rel["tag"],
                    "asset_name": rel["asset_name"],
                    "size": rel["size"],
                    "sha256": rel["sha256"],
                    "page_url": rel["page_url"],
                    "download": "/api/m/app/download",
                    "apk_cached": cached,
                    "server_version": __version__,
                })
                return

            if path == "/api/m/app/download" and method == "GET":
                try:
                    rel = updater.fetch_latest_release()
                    apk_path = updater.get_apk_file(rel)
                except updater.UpdateError as exc:
                    self._json(502, {"error": str(exc)})
                    return
                self._send_apk_file(apk_path, rel)
                return

            if path == "/api/m/sessions" and method == "GET":
                q = " ".join(param("q").split())[:200]
                archive_view = param("archived") in ("1", "true", "yes")
                pinned_ids = _pinned_ids(self.server.store)
                raw = oc.list_sessions(limit=SESSIONS_LIMIT, search=q or None, archived=archive_view)
                active = oc.active_ids()
                sessions = []
                for s in raw:
                    sid = s.get("id") or ""
                    _cls, label = render._status_label(s, active)
                    times = s.get("time") or {}
                    updated = times.get("updated") or 0
                    directory = (s.get("location") or {}).get("directory") or ""
                    usage = render.session_usage(s)
                    sessions.append({
                        "id": sid,
                        "title": s.get("title") or "(без названия)",
                        "dir": directory,
                        "dir_short": render.short_dir(directory),
                        "updated": updated,
                        "updated_text": render.ago(updated),
                        "active": sid in active,
                        "outcome": s.get("outcome") or "",
                        "status": label,
                        "cost": usage["cost"],
                        "cost_text": usage["cost_text"],
                        "tokens": usage["tokens"],
                        "tokens_text": usage["tokens_text"],
                        "usage_short": usage["usage_short"],
                        "pinned": sid in pinned_ids,
                        "archived": bool(times.get("archived")),
                    })
                if not archive_view:
                    # Stable sort: pinned sessions go first, the rest keep OpenCode order.
                    sessions.sort(key=lambda item: 0 if item["pinned"] else 1)
                self._json(200, {
                    "sessions": sessions,
                    "active": len(active),
                    "archive": archive_view,
                    "pinned": sum(1 for item in sessions if item["pinned"]),
                })
                return

            if path == "/api/m/projects" and method == "GET":
                self._json(200, {"directories": _collect_directories(oc)})
                return

            if path == "/api/m/sessions" and method == "POST":
                data = self._read_json()
                if data is None:
                    return
                directory = str(data.get("directory") or "").strip()
                title = " ".join(str(data.get("title") or "").split())[:200]
                if not directory or len(directory) > 500 or "\x00" in directory:
                    self._json(400, {"error": "Не указана папка"})
                    return
                created = oc.create_session(directory, title or None)
                new_id = created.get("id") or ""
                if not SID_RE.match(new_id):
                    self._json(502, {"error": "OpenCode не вернул идентификатор сессии"})
                    return
                self._json(200, {"ok": True, "id": new_id})
                return

            m = re.match(
                r"^/api/m/session/([^/]+)(?:/(send|interrupt|permission|command|commands|form/reply|form/cancel"
                r"|rename|archive|restore|pin|unpin|delete))?$",
                path,
            )
            if m:
                sid = m.group(1)
                action = m.group(2)
                if not SID_RE.match(sid):
                    self._json(404, {"error": "session not found"})
                    return
                if action is None and method == "GET":
                    full = param("full") == "1"
                    forms_raw = []
                    snapshot = getattr(oc, "session_snapshot", None)
                    need_forms = True
                    if callable(snapshot):
                        snap = snapshot(sid, limit=MSG_LIMIT)
                        if len(snap) >= 5:
                            sess, messages, active_ids, perms_raw, forms_raw = snap[:5]
                            need_forms = False
                        else:
                            sess, messages, active_ids, perms_raw = snap[:4]
                        active = sid in active_ids
                    else:
                        sess = oc.get_session(sid)
                        messages = oc.get_messages(sid, limit=MSG_LIMIT)
                        active = sid in oc.active_ids()
                        perms_raw = oc.list_permissions(sid)
                    if need_forms:
                        list_forms = getattr(oc, "list_forms", None)
                        if callable(list_forms):
                            try:
                                forms_raw = list_forms(sid)
                            except OCError as exc:
                                # Older OpenCode builds may not know about forms yet.
                                if exc.status == 404:
                                    forms_raw = []
                                else:
                                    raise
                        else:
                            forms_raw = []
                    _cls, label = render._status_label(sess, {sid} if active else set())
                    directory = (sess.get("location") or {}).get("directory") or ""
                    times = sess.get("time") or {}
                    updated = times.get("updated") or 0
                    model = ""
                    if isinstance(sess.get("model"), dict):
                        model = sess["model"].get("id") or ""
                    usage = render.session_usage(sess)
                    permissions = []
                    for p in perms_raw:
                        if not isinstance(p, dict):
                            continue
                        res = p.get("resources") or []
                        res_text = ", ".join(str(r) for r in res) if isinstance(res, list) else str(res)
                        permissions.append({
                            "id": p.get("id") or "",
                            "action": p.get("action") or "",
                            "resources": res_text[:500],
                            "message": str(p.get("message") or "")[:300],
                        })
                    self._json(200, {
                        "session": {
                            "id": sid,
                            "title": sess.get("title") or "(без названия)",
                            "dir": directory,
                            "dir_short": render.short_dir(directory),
                            "updated": updated,
                            "updated_text": render.ago(updated),
                            "status": label,
                            "active": active,
                            "model": model,
                            "agent": sess.get("agent") or "",
                            "cost": usage["cost"],
                            "cost_text": usage["cost_text"],
                            "tokens": usage["tokens"],
                            "tokens_text": usage["tokens_text"],
                            "usage_short": usage["usage_short"],
                            "pinned": sid in _pinned_ids(self.server.store),
                            "archived": bool(times.get("archived")),
                        },
                        "permissions": permissions,
                        "forms": _mobile_forms(forms_raw),
                        "items": render.mobile_items(messages, full=full),
                        "full": full,
                    })
                    return
                if action == "commands" and method == "GET":
                    sess = oc.get_session(sid)
                    directory = (sess.get("location") or {}).get("directory") or ""
                    commands = oc.list_commands(directory) if directory else []
                    self._json(200, {"commands": commands})
                    return
                if action is None and method == "DELETE":
                    oc.delete_session(sid)
                    _set_pinned(self.server.store, sid, False)
                    self._json(200, {"ok": True})
                    return
                if method == "POST":
                    data = self._read_json(max_bytes=MAX_SEND_BODY if action == "send" else MAX_BODY)
                    if data is None:
                        return
                    if action == "pin":
                        _set_pinned(self.server.store, sid, True)
                        self._json(200, {"ok": True, "pinned": True})
                        return
                    if action == "unpin":
                        _set_pinned(self.server.store, sid, False)
                        self._json(200, {"ok": True, "pinned": False})
                        return
                    if action == "archive":
                        oc.update_session(sid, archived=True)
                        self._json(200, {"ok": True, "archived": True})
                        return
                    if action == "restore":
                        oc.update_session(sid, archived=False)
                        self._json(200, {"ok": True, "archived": False})
                        return
                    if action == "rename":
                        raw_title = data.get("title")
                        if not isinstance(raw_title, str):
                            self._json(400, {"error": "Некорректное название"})
                            return
                        title = " ".join(raw_title.split())[:200]
                        if not title:
                            self._json(400, {"error": "Пустое название"})
                            return
                        oc.update_session(sid, title=title)
                        self._json(200, {"ok": True, "title": title})
                        return
                    if action == "delete":
                        oc.delete_session(sid)
                        _set_pinned(self.server.store, sid, False)
                        self._json(200, {"ok": True})
                        return
                    if action == "send":
                        text = str(data.get("text") or "").strip()
                        files, image_summary, image_error = _parse_images(data.get("images"))
                        if image_error:
                            self._log_api(f"send rejected sid={sid} text_len={len(text)} error={image_error!r}")
                            self._json(400, {"error": image_error})
                            return
                        uploaded_ids: list[str] = []
                        if data.get("uploads") is not None:
                            try:
                                up_files, up_summary, uploaded_ids = self.server.uploads.claim(
                                    sid, data.get("uploads"), existing_count=len(files),
                                )
                            except uploads.UploadError as exc:
                                self._log_api(
                                    f"send rejected sid={sid} text_len={len(text)} uploads_error={exc.message!r}"
                                )
                                self._json(exc.status, {"error": exc.message})
                                return
                            files.extend(up_files)
                            image_summary.extend(up_summary)
                        if not text and not files:
                            self._json(400, {"error": "Пустое сообщение"})
                            return
                        if len(text) > PROMPT_MAX:
                            self._json(400, {"error": f"Слишком длинное сообщение (максимум {PROMPT_MAX} символов)"})
                            return
                        started = time.monotonic()
                        try:
                            if files:
                                oc.send_prompt(sid, text, files)
                            else:
                                oc.send_prompt(sid, text)
                        except OCError as exc:
                            self._log_api(f"send failed sid={sid} text_len={len(text)} images={len(files)} error={exc}")
                            raise
                        elapsed_ms = int((time.monotonic() - started) * 1000)
                        if files:
                            parts = []
                            for item in image_summary:
                                if "b64_bytes" in item:
                                    parts.append(
                                        f"{item['name']} {item['mime']} {item['bytes']}B (b64 {item['b64_bytes']}B)"
                                    )
                                else:
                                    parts.append(f"{item['name']} {item['mime']} {item['bytes']}B (chunked)")
                            desc = ", ".join(parts)
                            self._log_api(
                                f"send ok sid={sid} text_len={len(text)} images={len(files)} [{desc}] {elapsed_ms}ms"
                            )
                        else:
                            self._log_api(f"send ok sid={sid} text_len={len(text)} images=0 {elapsed_ms}ms")
                        self.server.uploads.cleanup(uploaded_ids)
                        self._json(200, {"ok": True, "images": len(files)})
                        return
                    if action == "interrupt":
                        res = oc.interrupt(sid)
                        self._json(200, {"ok": True, "interrupted": bool((res or {}).get("interrupted"))})
                        return
                    if action == "permission":
                        req_id = str(data.get("request_id") or "")
                        decision = str(data.get("decision") or "")
                        if decision not in ALLOWED_DECISIONS or not req_id or len(req_id) > 200:
                            self._json(400, {"error": "Некорректный запрос разрешения"})
                            return
                        oc.reply_permission(sid, req_id, decision)
                        self._json(200, {"ok": True})
                        return
                    if action == "command":
                        name = str(data.get("name") or "").strip()
                        text = str(data.get("text") or "")
                        if not name or len(name) > 128 or "\n" in name or "\r" in name:
                            self._json(400, {"error": "Некорректное имя команды"})
                            return
                        if len(text) > PROMPT_MAX:
                            self._json(400, {"error": f"Слишком длинные аргументы команды (максимум {PROMPT_MAX} символов)"})
                            return
                        oc.run_command(sid, name, text)
                        self._json(200, {"ok": True})
                        return
                    if action == "form/reply":
                        form_id = data.get("form_id")
                        if not isinstance(form_id, str) or not (1 <= len(form_id) <= 200):
                            self._json(400, {"error": "Некорректный идентификатор формы"})
                            return
                        try:
                            answer = _clean_form_answer(data.get("answer"))
                        except ValueError as exc:
                            self._json(400, {"error": str(exc)})
                            return
                        oc.reply_form(sid, form_id, answer)
                        self._json(200, {"ok": True})
                        return
                    if action == "form/cancel":
                        form_id = data.get("form_id")
                        if not isinstance(form_id, str) or not (1 <= len(form_id) <= 200):
                            self._json(400, {"error": "Некорректный идентификатор формы"})
                            return
                        message = data.get("message") or ""
                        if not isinstance(message, str) or len(message) > 500:
                            self._json(400, {"error": "Некорректное сообщение отмены"})
                            return
                        oc.cancel_form(sid, form_id, message)
                        self._json(200, {"ok": True})
                        return

            self._json(404, {"error": "not found"})
        except OCError as exc:
            status = 404 if exc.status == 404 else 502
            self._json(status, {"error": exc.message})
