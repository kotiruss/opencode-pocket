"""HTTP server: tiny server-rendered UI in front of the local OpenCode API."""

from __future__ import annotations

import json
import re
import sys
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, config, render
from .auth import Auth, cookie_name, parse_cookie
from .oc import ALLOWED_DECISIONS, OCError, OpenCodeClient
from .store import Store

SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_BODY = 100_000
PROMPT_MAX = 20_000
MSG_LIMIT = 12
SESSIONS_LIMIT = 30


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

    def __init__(self, server_address, store: Store, oc: OpenCodeClient, *, cookie_secure: bool | None = None):
        self.store = store
        self.auth = Auth(store)
        self.oc = oc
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
              cookies: list[str] | None = None, location: str | None = None) -> None:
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
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if body and self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionError, OSError):
                pass

    def _html(self, status: int, text: str, cookies: list[str] | None = None) -> None:
        self._send(status, text.encode("utf-8"), cookies=cookies)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, content_type="application/json; charset=utf-8")

    def _redirect(self, location: str, cookies: list[str] | None = None, status: int = 303) -> None:
        self._send(status, b"", content_type=None, cookies=cookies, location=location)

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

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self._json(413, {"error": "too large"})
            return None
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype and ctype != "application/json":
            self._json(415, {"error": "expected application/json"})
            return None
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8", "replace") or "{}")
        except ValueError:
            self._json(400, {"error": "bad json"})
            return None
        if not isinstance(data, dict):
            self._json(400, {"error": "bad json"})
            return None
        return data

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
            sessions = oc.list_sessions(limit=SESSIONS_LIMIT, search=q or None)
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
            if path == "/api/m/me" and method == "GET":
                self._json(200, {
                    "sid": session["sid"], "name": session.get("name") or "",
                    "expires": session.get("expires") or 0,
                })
                return

            if path == "/api/m/sessions" and method == "GET":
                q = " ".join(param("q").split())[:200]
                raw = oc.list_sessions(limit=SESSIONS_LIMIT, search=q or None)
                active = oc.active_ids()
                sessions = []
                for s in raw:
                    sid = s.get("id") or ""
                    _cls, label = render._status_label(s, active)
                    updated = (s.get("time") or {}).get("updated") or 0
                    directory = (s.get("location") or {}).get("directory") or ""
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
                    })
                self._json(200, {"sessions": sessions, "active": len(active)})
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

            m = re.match(r"^/api/m/session/([^/]+)(?:/(send|interrupt|permission))?$", path)
            if m:
                sid = m.group(1)
                action = m.group(2)
                if not SID_RE.match(sid):
                    self._json(404, {"error": "session not found"})
                    return
                if action is None and method == "GET":
                    full = param("full") == "1"
                    snapshot = getattr(oc, "session_snapshot", None)
                    if callable(snapshot):
                        sess, messages, active_ids, perms_raw = snapshot(sid, limit=MSG_LIMIT)
                        active = sid in active_ids
                    else:
                        sess = oc.get_session(sid)
                        messages = oc.get_messages(sid, limit=MSG_LIMIT)
                        active = sid in oc.active_ids()
                        perms_raw = oc.list_permissions(sid)
                    _cls, label = render._status_label(sess, {sid} if active else set())
                    directory = (sess.get("location") or {}).get("directory") or ""
                    updated = (sess.get("time") or {}).get("updated") or 0
                    model = ""
                    if isinstance(sess.get("model"), dict):
                        model = sess["model"].get("id") or ""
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
                        },
                        "permissions": permissions,
                        "items": render.mobile_items(messages, full=full),
                        "full": full,
                    })
                    return
                if method == "POST":
                    data = self._read_json()
                    if data is None:
                        return
                    if action == "send":
                        text = str(data.get("text") or "").strip()
                        if not text:
                            self._json(400, {"error": "Пустое сообщение"})
                            return
                        if len(text) > PROMPT_MAX:
                            self._json(400, {"error": f"Слишком длинное сообщение (максимум {PROMPT_MAX} символов)"})
                            return
                        oc.send_prompt(sid, text)
                        self._json(200, {"ok": True})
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

            self._json(404, {"error": "not found"})
        except OCError as exc:
            status = 404 if exc.status == 404 else 502
            self._json(status, {"error": exc.message})
