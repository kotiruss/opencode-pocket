"""Minimal HTTP client for the local OpenCode v2 server API (stdlib only)."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from . import config

ALLOWED_DECISIONS = ("once", "always", "reject")


class OCError(Exception):
    """Error talking to the OpenCode server."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _discover_password() -> str:
    env = os.environ.get("POCKET_OPENCODE_PASSWORD")
    if env:
        return env
    exe = shutil.which("opencode")
    if not exe:
        raise OCError(0, "Команда opencode не найдена в PATH — не удалось узнать пароль сервера.")
    kwargs: dict = {"text": True, "timeout": 10, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        out = subprocess.check_output([exe, "service", "get", "password"], **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        raise OCError(0, f"Не удалось получить пароль сервера OpenCode: {exc}") from exc
    password = out.strip()
    if not password:
        raise OCError(0, "OpenCode не вернул пароль сервера (сервис запущен?)")
    return password


class OpenCodeClient:
    def __init__(self, base_url: str | None = None, timeout: float = 20.0):
        self.base_url = (base_url or config.opencode_url()).rstrip("/")
        self.timeout = timeout
        self._password: str | None = None

    # ------------------------------------------------------------- transport
    def _get_password(self, refresh: bool = False) -> str:
        if refresh or self._password is None:
            self._password = _discover_password()
        return self._password

    def _request(self, method: str, path: str, *, query: dict | None = None,
                 body: dict | None = None, timeout: float | None = None):
        url = self.base_url + path
        if query:
            clean = {k: v for k, v in query.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        data = None
        headers = {"Accept": "application/json", "User-Agent": "opencode-pocket"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        elif method in ("POST", "PUT", "PATCH"):
            data = b""
            headers["Content-Length"] = "0"

        for attempt in range(2):
            password = self._get_password(refresh=attempt > 0)
            token = base64.b64encode(f"opencode:{password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = "Basic " + token
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                    raw = resp.read()
                    if not raw:
                        return None
                    try:
                        return json.loads(raw.decode("utf-8"))
                    except ValueError as exc:
                        raise OCError(resp.status, "Сервер OpenCode вернул не JSON") from exc
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 0 and not os.environ.get("POCKET_OPENCODE_PASSWORD"):
                    # Password may have been rotated; re-read it once.
                    continue
                raw = exc.read()[:4000]
                message = raw.decode("utf-8", "replace").strip()
                try:
                    parsed = json.loads(message)
                    if isinstance(parsed, dict):
                        err = parsed.get("error") or parsed
                        if isinstance(err, dict):
                            message = err.get("message") or err.get("_tag") or message
                        elif isinstance(err, str):
                            message = err
                except ValueError:
                    pass
                raise OCError(exc.code, message[:300] or f"HTTP {exc.code}") from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if isinstance(exc, TimeoutError) or "timed out" in str(exc).lower():
                    raise OCError(0, "OpenCode не ответил вовремя. Повторите через пару секунд.") from exc
                raise OCError(0, f"OpenCode недоступен: {exc}") from exc
        raise OCError(401, "Не удалось авторизоваться в OpenCode")

    # ------------------------------------------------------------------- API
    def info(self) -> dict:
        return self._request("GET", "/api/info") or {}

    def list_sessions(self, limit: int = 25, order: str = "desc", search: str | None = None,
                      archived: bool | None = None) -> list[dict]:
        archived_q = None if archived is None else ("true" if archived else "false")
        resp = self._request(
            "GET", "/api/session",
            query={"limit": limit, "order": order, "search": search, "archived": archived_q},
        )
        return list((resp or {}).get("data") or [])

    def update_session(self, sid: str, *, title: str | None = None, archived: bool | None = None) -> None:
        """Update mutable OpenCode session properties (title and/or archive state)."""
        body: dict = {}
        if title is not None:
            body["title"] = title
        if archived is not None:
            body["archived"] = bool(archived)
        if body:
            self._request("PATCH", "/api/session/" + urllib.parse.quote(sid, safe=""), body=body)

    def active_ids(self) -> set[str]:
        resp = self._request("GET", "/api/session/active")
        data = (resp or {}).get("data") or {}
        if isinstance(data, dict):
            return {str(k) for k in data.keys()}
        if isinstance(data, list):
            return {str(item.get("id") or item.get("sessionID")) for item in data if isinstance(item, dict)}
        return set()

    def get_session(self, sid: str) -> dict:
        resp = self._request("GET", "/api/session/" + urllib.parse.quote(sid, safe=""))
        return (resp or {}).get("data") or {}

    def get_messages(self, sid: str, limit: int = 12) -> list[dict]:
        resp = self._request(
            "GET",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/message",
            query={"limit": limit, "order": "desc"},
        )
        data = list((resp or {}).get("data") or [])
        data.reverse()  # newest-first from API -> chronological for display
        return data

    def session_snapshot(self, sid: str, limit: int = 12) -> tuple[dict, list[dict], set[str], list[dict], list[dict]]:
        """Fetch everything the APK session screen needs in parallel.

        Several sequential HTTP calls could add up to several timeouts when the
        OpenCode service is busy; running them concurrently bounds the wait by
        one request timeout and avoids false "server did not answer" errors.
        """
        self._get_password()  # discover once before spawning worker threads
        with ThreadPoolExecutor(max_workers=5) as pool:
            f_session = pool.submit(self.get_session, sid)
            f_messages = pool.submit(self.get_messages, sid, limit)
            f_active = pool.submit(self.active_ids)
            f_permissions = pool.submit(self.list_permissions, sid)
            f_forms = pool.submit(self.list_forms, sid)
            sess = f_session.result()
            messages = f_messages.result()
            active = f_active.result()
            permissions = f_permissions.result()
            try:
                forms = f_forms.result()
            except OCError as exc:
                # Older OpenCode builds may not know about forms yet.
                if exc.status == 404:
                    forms = []
                else:
                    raise
            return sess, messages, active, permissions, forms

    def create_session(self, directory: str, title: str | None = None) -> dict:
        body: dict = {"location": {"directory": directory}}
        if title:
            body["title"] = title
        resp = self._request("POST", "/api/session", body=body)
        return (resp or {}).get("data") or {}

    def send_prompt(self, sid: str, text: str, files: list[dict] | None = None) -> dict:
        """Send a user message. `files` are OpenCode prompt attachments
        (``[{"uri": "data:<mime>;base64,...", "name": "photo.jpg"}]``)."""
        body: dict = {"text": text}
        if files:
            body["files"] = files
        resp = self._request(
            "POST",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/prompt",
            body=body,
        )
        return (resp or {}).get("data") or {}

    def interrupt(self, sid: str) -> dict:
        return self._request(
            "POST",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/interrupt",
            query={"resume": "false"},
        ) or {}

    def list_commands(self, directory: str) -> list[dict]:
        """Registered slash commands for a project directory."""
        resp = self._request("GET", "/api/command", query={"location[directory]": directory})
        result = []
        for item in (resp or {}).get("data") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            result.append({"name": name, "description": str(item.get("description") or "")})
        return result

    def run_command(self, sid: str, name: str, text: str = "") -> None:
        self._request(
            "POST",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/command",
            body={"name": name, "text": text},
        )

    def list_forms(self, sid: str) -> list[dict]:
        resp = self._request(
            "GET",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/form",
        )
        return [item for item in ((resp or {}).get("data") or []) if isinstance(item, dict)]

    def reply_form(self, sid: str, form_id: str, answer: dict) -> None:
        self._request(
            "POST",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/form/"
            + urllib.parse.quote(form_id, safe="") + "/reply",
            body={"answer": answer},
        )

    def cancel_form(self, sid: str, form_id: str, message: str = "") -> None:
        self._request(
            "DELETE",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/form/"
            + urllib.parse.quote(form_id, safe=""),
            query={"message": message} if message else None,
        )

    def list_permissions(self, sid: str) -> list[dict]:
        resp = self._request(
            "GET",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/permission",
        )
        return list((resp or {}).get("data") or [])

    def reply_permission(self, sid: str, request_id: str, decision: str) -> None:
        if decision not in ALLOWED_DECISIONS:
            raise ValueError("invalid permission decision")
        self._request(
            "POST",
            "/api/session/" + urllib.parse.quote(sid, safe="") + "/permission/"
            + urllib.parse.quote(request_id, safe="") + "/reply",
            body={"decision": decision},
        )

    def list_projects(self) -> list[dict]:
        resp = self._request("GET", "/api/project")
        items = resp if isinstance(resp, list) else (resp or {}).get("data") or []
        result = []
        for item in items:
            if not isinstance(item, dict):
                continue
            canonical = item.get("canonical") or item.get("directory")
            if canonical:
                result.append({
                    "canonical": canonical,
                    "name": item.get("name") or "",
                    "active": ((item.get("time") or {}).get("active") or 0),
                })
        return result

    def delete_session(self, sid: str) -> None:
        self._request("DELETE", "/api/session/" + urllib.parse.quote(sid, safe=""))
