"""Tiny deterministic Pocket mobile-API server for Android UI tests.

Implements only the endpoints the APK uses for login, session list, session
management (pin/unpin/archive/restore/rename/delete), opening a session and
the in-app update check. Everything is stdlib and in-memory, so tests do not
need OpenCode, Pocket state or the network.

Run standalone (for manual testing on an emulator or a real phone):

    python tests/android/mock_pocket.py --port 18765 --password test-pass
"""

import argparse
import base64
import binascii
import hashlib
import json
import logging
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from logging_util import LOGGER_NAME, artifacts_dir, configure_logging, get_logger, short_hash, summarize_payload

log = get_logger("mock")

DEFAULT_PASSWORD = "test-pass"
MAX_IMAGES = 4
PROMPT_MAX = 20000
IMAGE_MIMES = ("image/jpeg", "image/png", "image/gif", "image/webp")
TOKEN = "test-token-0123456789"
INSTALLED_VERSION = "0.3.10"
UPLOAD_CHUNK_BYTES = 4096
SID_RE = r"^[A-Za-z0-9_-]+$"
APK_PACKAGE = "com.opencode.pocket"


def initial_sessions():
    """Active + archived sessions; pinned-first order is produced by the server."""
    return [
        {
            "id": "ses_active",
            "title": "Активная сессия",
            "dir": "D:\\projects\\opencode-pocket",
            "dir_short": "opencode-pocket",
            "updated_text": "только что",
            "status": "выполняется",
            "active": True,
            "pinned": False,
            "archived": False,
            "usage_short": "$0.54 · 35.7M",
            "model": "deepseek/test-model",
            "agent": "build",
            "cost_text": "$0.54",
            "tokens_text": "35.7M токенов",
        },
        {
            "id": "ses_pinned",
            "title": "Закреплённая сессия",
            "dir": "D:\\projects\\opencode-pocket",
            "dir_short": "opencode-pocket",
            "updated_text": "5 мин назад",
            "status": "готово",
            "active": False,
            "pinned": True,
            "archived": False,
            "usage_short": "$0.01 · 12K",
            "model": "deepseek/test-model",
            "agent": "build",
            "cost_text": "$0.01",
            "tokens_text": "12K токенов",
        },
        {
            "id": "ses_idle",
            "title": "Старая сессия",
            "dir": "D:\\projects\\other",
            "dir_short": "other",
            "updated_text": "1 ч назад",
            "status": "готово",
            "active": False,
            "pinned": False,
            "archived": False,
            "usage_short": "",
            "model": "deepseek/test-model",
            "agent": "build",
            "cost_text": "",
            "tokens_text": "",
        },
        {
            "id": "ses_archived",
            "title": "Архивная сессия",
            "dir": "D:\\projects\\old-project",
            "dir_short": "old-project",
            "updated_text": "вчера",
            "status": "готово",
            "active": False,
            "pinned": False,
            "archived": True,
            "usage_short": "",
            "model": "deepseek/test-model",
            "agent": "build",
            "cost_text": "",
            "tokens_text": "",
        },
        {
            "id": "ses_archived_two",
            "title": "Вторая архивная",
            "dir": "D:\\projects\\old-project",
            "dir_short": "old-project",
            "updated_text": "2 дня назад",
            "status": "готово",
            "active": False,
            "pinned": False,
            "archived": True,
            "usage_short": "",
            "model": "deepseek/test-model",
            "agent": "build",
            "cost_text": "",
            "tokens_text": "",
        },
    ]


class MockPocket:
    """Stateful in-memory mock of the Pocket server used by the APK."""

    def __init__(self, host="0.0.0.0", port=0, password=DEFAULT_PASSWORD,
                 latest_version=INSTALLED_VERSION, apk_path=None,
                 update_check_delay=0.0):
        self.host = host
        self.password = password
        self.installed_version = INSTALLED_VERSION
        self.latest_version = latest_version or INSTALLED_VERSION
        self.apk_path = apk_path
        self.update_check_delay = update_check_delay
        self.update_fail_remaining = 0  # >0: fail N checks, -1: fail forever
        self.download_fail_remaining = 0
        self.download_hang = False  # True: hold /app/download before sending the body
        self.download_requests = []  # dicts: range, status, bytes
        self.upload_fail_remaining = 0  # >0: fail N photo chunk requests with 503
        self.upload_chunk_hang = False  # True: hold photo chunk responses
        self.upload_fail_above_bytes = 0  # >0: raw chunks larger than this get 408
        self.upload_raw_reject = False  # True: every raw binary chunk gets 408 (force JSON mode)
        self.send_hang = False  # True: hold /send responses (test hung uploads)
        self.lock = threading.Lock()
        self.sessions = initial_sessions()
        self.session_items = {}
        self.uploads = {}
        self.last_send = None
        self.login_calls = []
        self.actions = []
        self.requests = []
        self._next_id = 1
        self._next_upload_id = 1
        self._server = None
        self._thread = None
        self.port = port

    # ------------------------------------------------------------- lifecycle
    def start(self):
        mock = self

        class Handler(_MockHandler):
            pass

        Handler.mock = mock
        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, name="mock-pocket", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    # ----------------------------------------------------------------- state
    def reset(self):
        with self.lock:
            self.sessions = initial_sessions()
            self.session_items = {}
            self.last_send = None
            self.login_calls.clear()
            self.actions.clear()
            self.requests.clear()
            self.update_fail_remaining = 0
            self.download_fail_remaining = 0
            self.download_hang = False
            self.download_requests.clear()
            self.upload_fail_remaining = 0
            self.upload_chunk_hang = False
            self.upload_fail_above_bytes = 0
            self.upload_raw_reject = False
            self.send_hang = False
            self.uploads.clear()
            self._next_id = 1
            self._next_upload_id = 1
        log.debug("mock state reset")

    def session(self, sid):
        with self.lock:
            for s in self.sessions:
                if s["id"] == sid:
                    return s
        return None

    def action_names(self):
        with self.lock:
            return [a[0] for a in self.actions]

    def find_action(self, name):
        with self.lock:
            for a in self.actions:
                if a[0] == name:
                    return a
        return None

    # ------------------------------------------------------------- API logic
    def _public(self, s):
        return {
            "id": s["id"],
            "title": s["title"],
            "dir": s["dir"],
            "dir_short": s["dir_short"],
            "updated": 1797500000000,
            "updated_text": s["updated_text"],
            "active": s["active"],
            "outcome": "succeeded",
            "status": s["status"],
            "cost": 0.54,
            "cost_text": s["cost_text"],
            "tokens": 12345,
            "tokens_text": s["tokens_text"],
            "usage_short": s["usage_short"],
            "pinned": s["pinned"],
            "archived": s["archived"],
        }

    def list_sessions(self, archived):
        with self.lock:
            rows = [self._public(s) for s in self.sessions if bool(s["archived"]) == bool(archived)]
            if not archived:
                # Stable: pinned first, the rest keep their order.
                rows.sort(key=lambda item: 0 if item["pinned"] else 1)
            return {
                "sessions": rows,
                "active": sum(1 for s in rows if s["active"]),
                "archive": bool(archived),
                "pinned": sum(1 for s in rows if s["pinned"]),
            }

    def session_detail(self, sid):
        with self.lock:
            s = next((x for x in self.sessions if x["id"] == sid), None)
            if s is None:
                return None
            items = self.session_items.get(sid)
            if items is None:
                items = [
                    {"id": "u:m1", "kind": "user", "who": "Вы", "time": "10:00",
                     "text": "Привет, агент!", "status": ""},
                    {"id": "a:m2:text:0", "kind": "assistant", "who": "Агент", "time": "10:00",
                     "text": "Готово. Проверяю тестовую среду.", "status": ""},
                ]
            detail = {
                "session": self._public(s),
                "permissions": [],
                "forms": [],
                "items": list(items),
                "full": False,
            }
            detail["session"]["model"] = s.get("model", "")
            detail["session"]["agent"] = s.get("agent", "")
            return detail

    def update_info(self):
        apk = self._apk_bytes() if self.latest_version != self.installed_version else b""
        size = len(apk) if apk else 61913
        sha = hashlib.sha256(apk).hexdigest() if apk else "0" * 64
        asset = f"opencode-pocket-{self.latest_version}.apk"
        return {
            "latest_version": self.latest_version,
            "latest_tag": f"v{self.latest_version}",
            "asset_name": asset,
            "size": size,
            "sha256": sha,
            "page_url": f"https://github.com/kotiruss/opencode-pocket/releases/tag/v{self.latest_version}",
            "download": "/api/m/app/download",
            "server_version": "0.5.10",
        }

    def _apk_bytes(self):
        if self.apk_path and self.latest_version != self.installed_version:
            with open(self.apk_path, "rb") as fh:
                return fh.read()
        return None


class _MockHandler(BaseHTTPRequestHandler):
    mock: MockPocket = None  # set by MockPocket.start()
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep test output quiet
        pass

    # -------------------------------------------------------------- helpers
    def _send(self, status, payload=None, raw=None, content_type="application/json; charset=utf-8",
              extra_headers=None):
        if raw is None:
            raw = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
            body_desc = summarize_payload(payload or {})
        else:
            body_desc = f"<binary {len(raw)} bytes>"
        log.info("HTTP %s %s -> %s %s", self.command, self.path, status, body_desc)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(raw)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError) as exc:
            log.warning("HTTP %s %s -> %s response write failed (%s); check the client retry",
                        self.command, self.path, status, type(exc).__name__)
        # Send FIN and let the peer drain, like the real Pocket server. Closing
        # the socket immediately after a large 206 body can reset the connection
        # on Windows/emulator NAT and truncate the response.
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(1.0)
            while self.connection.recv(4096):
                pass
        except OSError:
            pass
        self.close_connection = True

    def _error(self, status, message):
        self._send(status, {"error": message})

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    def _read_raw(self):
        length = int(self.headers.get("Content-Length") or -1)
        if length <= 0 or length > 256 * 1024:
            return None
        raw = self.rfile.read(length)
        return raw if len(raw) == length else None

    def _authorized(self):
        header = self.headers.get("Authorization") or ""
        return header == f"Bearer {TOKEN}"

    def _record(self, method, path, **extra):
        with self.mock.lock:
            self.mock.requests.append((method, path, extra))

    # ---------------------------------------------------------------- verbs
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        self._record(method, self.path)

        if path == "/api/m/login" and method == "POST":
            data = self._read_json()
            if data is None:
                self._error(400, "bad json")
                return
            password = str(data.get("password") or "")
            with self.mock.lock:
                self.mock.login_calls.append({"password": password, "name": data.get("name") or ""})
            if password != self.mock.password:
                log.info("login rejected name=%r password_len=%d", data.get("name"), len(password))
                self._error(401, "Неверный пароль.")
                return
            log.info("login ok name=%r", data.get("name"))
            self._send(200, {
                "ok": True, "token": TOKEN, "sid": "test-sid",
                "name": data.get("name") or "Test phone", "expires_days": 30,
            })
            return

        if not path.startswith("/api/m/"):
            self._error(404, "not found")
            return
        if not self._authorized():
            self._error(401, "unauthorized")
            return

        if path == "/api/m/me" and method == "GET":
            self._send(200, {"sid": "test-sid", "name": "Test phone", "expires": 0})
            return

        if path == "/api/m/sessions" and method == "GET":
            archived = (query.get("archived") or [""])[0] in ("1", "true", "yes")
            self._send(200, self.mock.list_sessions(archived))
            return

        if path == "/api/m/projects" and method == "GET":
            self._send(200, {"directories": ["D:\\projects\\demo", "D:\\projects\\opencode-pocket"]})
            return

        if path == "/api/m/sessions" and method == "POST":
            data = self._read_json() or {}
            directory = str(data.get("directory") or "").strip()
            if not directory:
                self._error(400, "Не указана папка")
                return
            with self.mock.lock:
                n = self.mock._next_id
                self.mock._next_id += 1
                sid = f"ses_new{n}"
                self.mock.sessions.insert(0, {
                    "id": sid,
                    "title": "Новая сессия",
                    "dir": directory,
                    "dir_short": directory.replace("\\", "/").rstrip("/").split("/")[-1],
                    "updated_text": "только что",
                    "status": "готово",
                    "active": False,
                    "pinned": False,
                    "archived": False,
                    "usage_short": "",
                    "model": "deepseek/test-model",
                    "agent": "build",
                    "cost_text": "",
                    "tokens_text": "",
                })
                self.mock.actions.append(("create", sid, directory))
            log.info("action create sid=%s dir=%r", sid, directory)
            self._send(200, {"ok": True, "id": sid})
            return

        if path == "/api/m/app/update" and method == "GET":
            if self.mock.update_check_delay > 0:
                time.sleep(self.mock.update_check_delay)
            if self.mock.update_fail_remaining != 0:
                if self.mock.update_fail_remaining > 0:
                    self.mock.update_fail_remaining -= 1
                self._error(503, "mock update check failure")
                return
            self._send(200, self.mock.update_info())
            return

        if path == "/api/m/app/download" and method == "GET":
            range_header = self.headers.get("Range") or ""
            if self.mock.download_fail_remaining != 0:
                if self.mock.download_fail_remaining > 0:
                    self.mock.download_fail_remaining -= 1
                with self.mock.lock:
                    self.mock.download_requests.append({"range": range_header, "status": 503, "bytes": 0})
                self._error(503, "mock update download failure")
                return
            if self.mock.latest_version == self.mock.installed_version:
                self._error(404, "not found")
                return
            apk = self.mock._apk_bytes()
            if not apk:
                self._error(404, "update APK is not configured")
                return
            if self.mock.download_hang:
                log.info("download hang begin range=%r", range_header)
                deadline = time.time() + 20
                while self.mock.download_hang and time.time() < deadline:
                    time.sleep(0.1)
                log.info("download hang end")
            size = len(apk)
            start, end, status = 0, size - 1, 200
            extra = {
                "Accept-Ranges": "bytes",
                "Content-Disposition": f'attachment; filename="opencode-pocket-{self.mock.latest_version}.apk"',
            }
            if range_header:
                spec = range_header.strip()
                if spec.lower().startswith("bytes=") and "," not in spec and "-" in spec[6:]:
                    first, last = spec[6:].split("-", 1)
                    try:
                        if first.strip() == "":
                            suffix = int(last.strip())
                            start = max(0, size - suffix)
                            end = size - 1
                        else:
                            start = int(first.strip())
                            end = int(last.strip()) if last.strip() else size - 1
                        end = min(end, size - 1)
                        if start < 0 or start >= size or end < start:
                            raise ValueError("unsatisfiable")
                        status = 206
                        extra["Content-Range"] = f"bytes {start}-{end}/{size}"
                    except (ValueError, TypeError):
                        with self.mock.lock:
                            self.mock.download_requests.append({"range": range_header, "status": 416, "bytes": 0})
                        self._send(416, raw=b"", content_type=None,
                                   extra_headers={"Content-Range": f"bytes */{size}"})
                        return
                else:
                    with self.mock.lock:
                        self.mock.download_requests.append({"range": range_header, "status": 200, "bytes": len(apk)})
                    self._send(200, raw=apk, content_type="application/vnd.android.package-archive",
                               extra_headers=extra)
                    return
            body = apk[start:end + 1]
            with self.mock.lock:
                self.mock.download_requests.append({"range": range_header, "status": status, "bytes": len(body)})
            self._send(status, raw=body, content_type="application/vnd.android.package-archive",
                       extra_headers=extra)
            return

        upload_parts = [unquote(p) for p in path.split("/") if p]
        if (len(upload_parts) == 6 and upload_parts[:3] == ["api", "m", "session"]
                and upload_parts[4] == "upload"):
            self._upload_route(method, upload_parts[3], upload_parts[5], query)
            return

        if path.startswith("/api/m/session/"):
            self._session_route(method, path)
            return

        self._error(404, "not found")

    def _session_route(self, method, path):
        rest = path[len("/api/m/session/"):]
        parts = [unquote(p) for p in rest.split("/") if p != ""]
        if not parts:
            self._error(404, "session not found")
            return
        sid = parts[0]
        action = parts[1] if len(parts) > 1 else None
        mock = self.mock

        if action is None and method == "GET":
            detail = mock.session_detail(sid)
            if detail is None:
                self._error(404, "session not found")
                return
            self._send(200, detail)
            return

        if action == "commands" and method == "GET":
            if mock.session(sid) is None:
                self._error(404, "session not found")
                return
            self._send(200, {"commands": [
                {"name": "goal", "description": "Поставить цель агенту"},
                {"name": "review", "description": "Проверить изменения"},
            ]})
            return

        if action is None and method == "DELETE":
            self._delete(sid)
            return

        if method != "POST":
            self._error(404, "not found")
            return
        data = self._read_json()
        if data is None:
            self._error(400, "bad json")
            return
        with mock.lock:
            s = next((x for x in mock.sessions if x["id"] == sid), None)
        if s is None:
            self._error(404, "session not found")
            return

        if action == "delete":
            self._delete(sid)
        elif action == "pin":
            with mock.lock:
                s["pinned"] = True
                mock.actions.append(("pin", sid))
            log.info("action pin sid=%s", sid)
            self._send(200, {"ok": True, "pinned": True})
        elif action == "unpin":
            with mock.lock:
                s["pinned"] = False
                mock.actions.append(("unpin", sid))
            log.info("action unpin sid=%s", sid)
            self._send(200, {"ok": True, "pinned": False})
        elif action == "archive":
            with mock.lock:
                s["archived"] = True
                mock.actions.append(("archive", sid))
            log.info("action archive sid=%s", sid)
            self._send(200, {"ok": True, "archived": True})
        elif action == "restore":
            with mock.lock:
                s["archived"] = False
                mock.actions.append(("restore", sid))
            log.info("action restore sid=%s", sid)
            self._send(200, {"ok": True, "archived": False})
        elif action == "rename":
            raw_title = data.get("title")
            if not isinstance(raw_title, str):
                self._error(400, "Некорректное название")
                return
            title = " ".join(raw_title.split())[:200]
            if not title:
                log.info("action rename rejected sid=%s: empty title", sid)
                self._error(400, "Пустое название")
                return
            with mock.lock:
                s["title"] = title
                mock.actions.append(("rename", sid, title))
            log.info("action rename sid=%s title=%r", sid, title)
            self._send(200, {"ok": True, "title": title})
        elif action == "send":
            self._send_message(sid, data)
        elif action == "interrupt":
            with mock.lock:
                was_active = bool(s["active"])
                s["active"] = False
                mock.actions.append(("interrupt", sid, was_active))
            log.info("action interrupt sid=%s was_active=%s", sid, was_active)
            self._send(200, {"ok": True, "interrupted": was_active})
        else:
            self._error(404, "not found")

    def _upload_route(self, method, sid, target, query):
        mock = self.mock
        with mock.lock:
            exists = any(s["id"] == sid for s in mock.sessions)
        if not exists:
            self._error(404, "session not found")
            return
        if target == "init" and method == "POST":
            data = self._read_json()
            if data is None:
                self._error(400, "bad json")
                return
            mime = str(data.get("mime") or "").strip().lower()
            if mime == "image/jpg":
                mime = "image/jpeg"
            if mime not in IMAGE_MIMES:
                self._error(400, "Неподдерживаемый формат изображения. Можно JPEG, PNG, GIF или WebP.")
                return
            try:
                size = int(data.get("size") or 0)
            except (TypeError, ValueError):
                size = -1
            if size <= 0 or size > 10 * 1024 * 1024:
                self._error(400, "Некорректный размер изображения.")
                return
            name = str(data.get("name") or "").strip().replace("\\", "/").rsplit("/", 1)[-1][:120]
            if not name:
                name = "photo." + {"image/jpeg": "jpg", "image/png": "png",
                                   "image/gif": "gif", "image/webp": "webp"}[mime]
            with mock.lock:
                uid = f"upload{mock._next_upload_id:04d}abcdefghij"
                mock._next_upload_id += 1
                mock.uploads[uid] = {
                    "sid": sid, "name": name, "mime": mime, "size": size,
                    "sha256": str(data.get("sha256") or "").strip().lower(),
                    "data": bytearray(), "received": 0,
                }
                mock.actions.append(("upload_init", sid, uid, name, size))
            log.info("upload init sid=%s id=%s name=%r mime=%s size=%d", sid, uid, name, mime, size)
            self._send(200, {"ok": True, "upload_id": uid, "chunk_size": UPLOAD_CHUNK_BYTES,
                             "received": 0, "size": size})
            return
        if target == "init":
            self._error(405, "method not allowed")
            return
        with mock.lock:
            rec = mock.uploads.get(target)
        if rec is None or rec["sid"] != sid:
            self._error(404, "upload not found")
            return
        if method == "GET":
            self._send(200, {"ok": True, "upload_id": target, "received": rec["received"],
                             "size": rec["size"], "complete": rec["received"] == rec["size"]})
            return
        if method != "POST":
            self._error(405, "method not allowed")
            return
        try:
            offset = int((query.get("offset") or ["-1"])[0])
        except ValueError:
            offset = -1
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        is_json = ctype == "application/json"
        if is_json:
            body = self._read_json()
            if body is None:
                self._error(400, "bad json")
                return
            if offset < 0:
                try:
                    offset = int(body.get("offset"))
                except (TypeError, ValueError):
                    offset = -1
            b64 = body.get("data")
            if not isinstance(b64, str) or not b64.strip():
                self._error(400, "Пустой фрагмент изображения.")
                return
            try:
                raw = base64.b64decode("".join(b64.split()), validate=True)
            except (binascii.Error, ValueError):
                self._error(400, "Некорректные данные фрагмента.")
                return
        else:
            raw = self._read_raw()
            if raw is None:
                self._error(400, "bad chunk")
                return
        if offset < 0:
            self._error(400, "Некорректное смещение загрузки.")
            return
        if not is_json and (mock.upload_raw_reject
                            or (mock.upload_fail_above_bytes > 0
                                and len(raw) > mock.upload_fail_above_bytes)):
            with mock.lock:
                mock.actions.append(("upload_rejected", sid, target, offset, len(raw)))
            log.info("upload raw chunk simulated timeout sid=%s id=%s offset=%d bytes=%d",
                     sid, target, offset, len(raw))
            self._error(408, "chunk read timeout")
            return
        if mock.upload_fail_remaining != 0:
            with mock.lock:
                if mock.upload_fail_remaining > 0:
                    mock.upload_fail_remaining -= 1
                mock.actions.append(("upload_fail", sid, target, offset))
            log.info("upload chunk simulated failure sid=%s id=%s offset=%d bytes=%d json=%s",
                     sid, target, offset, len(raw), is_json)
            self._error(503, "mock upload chunk failure")
            return
        if mock.upload_chunk_hang:
            with mock.lock:
                mock.actions.append(("upload_chunk_hang", sid, target, offset))
            log.info("upload chunk hung sid=%s id=%s offset=%d for test", sid, target, offset)
            deadline = time.time() + 25
            while mock.upload_chunk_hang and time.time() < deadline:
                time.sleep(0.1)
            log.info("upload chunk unblocked sid=%s id=%s hang=%s", sid, target, mock.upload_chunk_hang)
        with mock.lock:
            rec = mock.uploads.get(target)
            if rec is None or rec["sid"] != sid:
                self._error(404, "upload not found")
                return
            if offset > rec["received"] or offset + len(raw) > rec["size"]:
                self._error(409, "Пропущен предыдущий фрагмент.")
                return
            data = rec["data"]
            if len(data) < offset + len(raw):
                data.extend(b"\x00" * (offset + len(raw) - len(data)))
            data[offset:offset + len(raw)] = raw
            rec["received"] = max(rec["received"], offset + len(raw))
            mock.actions.append(("upload_chunk_json" if is_json else "upload_chunk",
                                 sid, target, offset, len(raw)))
            received = rec["received"]
            size = rec["size"]
        log.info("upload chunk sid=%s id=%s offset=%d bytes=%d json=%s received=%d/%d",
                 sid, target, offset, len(raw), is_json, received, size)
        self._send(200, {"ok": True, "upload_id": target, "received": received,
                         "size": size, "complete": received == size})

    def _send_message(self, sid, data):
        mock = self.mock
        text = str(data.get("text") or "").strip()
        raw_images = data.get("images")
        if raw_images is None:
            raw_images = []
        if not isinstance(raw_images, list):
            log.info("action send rejected sid=%s: images is not a list", sid)
            self._error(400, "Некорректный список изображений")
            return
        if len(raw_images) > MAX_IMAGES:
            log.info("action send rejected sid=%s: too many images (%d)", sid, len(raw_images))
            self._error(400, f"Слишком много изображений (максимум {MAX_IMAGES})")
            return
        images = []
        for index, item in enumerate(raw_images):
            if not isinstance(item, dict):
                self._error(400, "Некорректное изображение")
                return
            mime = str(item.get("mime") or "").strip().lower().split(";")[0].strip()
            if mime == "image/jpg":
                mime = "image/jpeg"
            if mime not in IMAGE_MIMES:
                self._error(400, "Неподдерживаемый формат изображения. Можно JPEG, PNG, GIF или WebP.")
                return
            b64 = "".join(str(item.get("data") or "").split())
            if not b64:
                self._error(400, "Пустое изображение")
                return
            max_b64 = ((10 * 1024 * 1024 + 2) // 3) * 4 + 8
            if len(b64) > max_b64:
                self._error(400, "Изображение слишком большое (максимум 10 МБ)")
                return
            try:
                raw = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                self._error(400, "Некорректные данные изображения")
                return
            if not raw:
                self._error(400, "Пустое изображение")
                return
            name = str(item.get("name") or "").strip().replace("\\", "/").rsplit("/", 1)[-1][:120]
            if not name:
                name = f"photo-{index + 1}." + {"image/jpeg": "jpg", "image/png": "png",
                                                 "image/gif": "gif", "image/webp": "webp"}[mime]
            images.append({
                "name": name,
                "mime": mime,
                "base64": b64,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            })
        raw_uploads = data.get("uploads")
        upload_ids = []
        if raw_uploads is not None:
            if not isinstance(raw_uploads, list):
                self._error(400, "Некорректный список загрузок.")
                return
            if len(images) + len(raw_uploads) > MAX_IMAGES:
                self._error(400, f"Слишком много изображений (максимум {MAX_IMAGES})")
                return
            for raw_uid in raw_uploads:
                uid = str(raw_uid or "")
                with mock.lock:
                    rec = mock.uploads.get(uid)
                if rec is None or rec["sid"] != sid:
                    self._error(404, "Загрузка не найдена.")
                    return
                if rec["received"] != rec["size"] or len(rec["data"]) != rec["size"]:
                    self._error(409, "Фото загружено не полностью. Повторите отправку.")
                    return
                raw = bytes(rec["data"])
                expected = rec.get("sha256") or ""
                if expected and hashlib.sha256(raw).hexdigest() != expected:
                    self._error(400, "Контрольная сумма фото не совпала. Прикрепите фото заново.")
                    return
                images.append({
                    "name": rec["name"],
                    "mime": rec["mime"],
                    "base64": base64.b64encode(raw).decode("ascii"),
                    "bytes": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                })
                upload_ids.append(uid)
        if not text and not images:
            log.info("action send rejected sid=%s: empty message", sid)
            self._error(400, "Пустое сообщение")
            return
        if len(text) > PROMPT_MAX:
            log.info("action send rejected sid=%s: text too long (%d)", sid, len(text))
            self._error(400, f"Слишком длинное сообщение (максимум {PROMPT_MAX} символов)")
            return
        summary = [{"name": img["name"], "mime": img["mime"], "bytes": img["bytes"],
                    "sha256": img["sha256"][:8]} for img in images]
        message_text = text + (f"\n[вложений: {len(images)}]" if images else "")
        with mock.lock:
            if not any(s["id"] == sid for s in mock.sessions):
                self._error(404, "session not found")
                return
            mock.last_send = {
                "sid": sid, "text": text, "images": images,
            }
            mock.actions.append(("send", sid, text, summary))
            mock.session_items.setdefault(sid, []).append({
                "id": f"u:sent{len(mock.actions)}",
                "kind": "user",
                "who": "Вы",
                "time": "сейчас",
                "text": message_text,
                "status": "",
            })
            for uid in upload_ids:
                mock.uploads.pop(uid, None)
        log.info("action send sid=%s text=%r images=%d %s", sid, text[:200], len(images),
                 summarize_payload(summary))
        if mock.send_hang:
            with mock.lock:
                mock.actions.append(("send_hang", sid))
            log.info("action send hung sid=%s for test", sid)
            deadline = time.time() + 20
            while mock.send_hang and time.time() < deadline:
                time.sleep(0.1)
            log.info("action send unblocked sid=%s send_hang=%s", sid, mock.send_hang)
        self._send(200, {"ok": True, "images": len(images)})

    def _delete(self, sid):
        mock = self.mock
        with mock.lock:
            found = any(x["id"] == sid for x in mock.sessions)
            if not found:
                self._error(404, "session not found")
                return
            mock.sessions = [x for x in mock.sessions if x["id"] != sid]
            mock.actions.append(("delete", sid))
        log.info("action delete sid=%s", sid)
        self._send(200, {"ok": True})


def main(argv=None):
    parser = argparse.ArgumentParser(description="Mock Pocket server for Android UI tests")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument("--installed-version", default=INSTALLED_VERSION,
                        help="version of the APK installed on the device (default: %(default)s)")
    parser.add_argument("--latest-version", default=None,
                        help="version reported by /api/m/app/update (default: same as installed)")
    parser.add_argument("--apk", default=None, help="APK served when --latest-version differs from installed")
    parser.add_argument("--log-file", default=None, help="log file (default: %%TEMP%%/ui-tests/android/mock-manual.log)")
    args = parser.parse_args(argv)
    if not logging.getLogger(LOGGER_NAME).handlers:
        target = Path(args.log_file) if args.log_file else (artifacts_dir() / "mock-manual.log")
        configure_logging(target, truncate=False)
    mock = MockPocket(host=args.host, port=args.port, password=args.password, apk_path=args.apk)
    mock.installed_version = args.installed_version
    mock.latest_version = args.latest_version or args.installed_version
    mock.start()
    print(f"Mock Pocket listening on http://{args.host}:{mock.port}  password={args.password}", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        mock.stop()


if __name__ == "__main__":
    main()
