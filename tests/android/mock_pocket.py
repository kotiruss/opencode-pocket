"""Tiny deterministic Pocket mobile-API server for Android UI tests.

Implements only the endpoints the APK uses for login, session list, session
management (pin/unpin/archive/restore/rename/delete), opening a session and
the in-app update check. Everything is stdlib and in-memory, so tests do not
need OpenCode, Pocket state or the network.

Run standalone (for manual testing on an emulator or a real phone):

    python tests/android/mock_pocket.py --port 18765 --password test-pass
"""

import argparse
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

DEFAULT_PASSWORD = "test-pass"
TOKEN = "test-token-0123456789"
INSTALLED_VERSION = "0.3.3"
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
        self.lock = threading.Lock()
        self.sessions = initial_sessions()
        self.login_calls = []
        self.actions = []
        self.requests = []
        self._next_id = 1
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
            self.login_calls.clear()
            self.actions.clear()
            self.requests.clear()
            self._next_id = 1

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
            detail = {
                "session": self._public(s),
                "permissions": [],
                "forms": [],
                "items": [
                    {"id": "u:m1", "kind": "user", "who": "Вы", "time": "10:00",
                     "text": "Привет, агент!", "status": ""},
                    {"id": "a:m2:text:0", "kind": "assistant", "who": "Агент", "time": "10:00",
                     "text": "Готово. Проверяю тестовую среду.", "status": ""},
                ],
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
            "server_version": "0.5.3",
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
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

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
                self._error(401, "Неверный пароль.")
                return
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
            self._send(200, {"ok": True, "id": sid})
            return

        if path == "/api/m/app/update" and method == "GET":
            if self.mock.update_check_delay > 0:
                time.sleep(self.mock.update_check_delay)
            self._send(200, self.mock.update_info())
            return

        if path == "/api/m/app/download" and method == "GET":
            if self.mock.latest_version == self.mock.installed_version:
                self._error(404, "not found")
                return
            apk = self.mock._apk_bytes()
            if not apk:
                self._error(404, "update APK is not configured")
                return
            name = f"opencode-pocket-{self.mock.latest_version}.apk"
            self._send(200, raw=apk, content_type="application/vnd.android.package-archive",
                       extra_headers={"Content-Disposition": f'attachment; filename="{name}"'})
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
            self._send(200, {"ok": True, "pinned": True})
        elif action == "unpin":
            with mock.lock:
                s["pinned"] = False
                mock.actions.append(("unpin", sid))
            self._send(200, {"ok": True, "pinned": False})
        elif action == "archive":
            with mock.lock:
                s["archived"] = True
                mock.actions.append(("archive", sid))
            self._send(200, {"ok": True, "archived": True})
        elif action == "restore":
            with mock.lock:
                s["archived"] = False
                mock.actions.append(("restore", sid))
            self._send(200, {"ok": True, "archived": False})
        elif action == "rename":
            raw_title = data.get("title")
            if not isinstance(raw_title, str):
                self._error(400, "Некорректное название")
                return
            title = " ".join(raw_title.split())[:200]
            if not title:
                self._error(400, "Пустое название")
                return
            with mock.lock:
                s["title"] = title
                mock.actions.append(("rename", sid, title))
            self._send(200, {"ok": True, "title": title})
        else:
            self._error(404, "not found")

    def _delete(self, sid):
        mock = self.mock
        with mock.lock:
            found = any(x["id"] == sid for x in mock.sessions)
            if not found:
                self._error(404, "session not found")
                return
            mock.sessions = [x for x in mock.sessions if x["id"] != sid]
            mock.actions.append(("delete", sid))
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
    args = parser.parse_args(argv)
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
