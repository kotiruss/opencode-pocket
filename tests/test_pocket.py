import contextlib
import hashlib
import http.client
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

from pocket import autostart, ngrok, plugin, render, tunnel, tui, updater
from pocket.auth import Auth, hash_password, verify_password, generate_password, parse_cookie
from pocket.oc import OCError, OpenCodeClient
from pocket.store import Store
from pocket.uploads import UploadStore
from pocket.web import PocketServer


class FakeClock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class FakeOC:
    def __init__(self):
        self.active = {"ses_active"}
        self.sessions = [
            {
                "id": "ses_active",
                "title": "Активная <сессия>",
                "location": {"directory": "D:\\projects\\opencode-pocket"},
                "time": {"created": 1797500000000, "updated": 1797504700000},
                "outcome": "succeeded",
                "model": {"id": "deepseek/test-model"},
                "agent": "build",
                "cost": 0.5398643998999993,
                "tokens": {
                    "input": 3329042,
                    "output": 237365,
                    "reasoning": 270328,
                    "cache": {"read": 77841872, "write": 0},
                },
            },
            {
                "id": "ses_idle",
                "title": "Старая сессия",
                "location": {"directory": "D:\\projects\\other"},
                "time": {"created": 1797400000000, "updated": 1797400000000},
                "outcome": "failed",
                "model": {"id": "m"},
                "agent": "build",
            },
        ]
        self.messages = {
            "ses_active": [
                {"id": "m1", "type": "user", "time": {"created": 1797500000001}, "text": "Привет <b>мир</b>"},
                {
                    "id": "m2", "type": "assistant", "time": {"created": 1797500000002},
                    "agent": "build", "model": {"id": "deepseek/test-model"},
                    "content": [
                        {"type": "reasoning", "text": "секретные размышления " * 5},
                        {"type": "text", "text": "Готово: " + ("а" * 50)},
                        {"type": "tool", "id": "t1", "name": "shell",
                         "state": {"status": "completed", "input": {"command": "echo <hi>"},
                                   "content": [{"type": "text", "text": "hi\n" + "x" * 30}]}},
                        {"type": "tool", "id": "t2", "name": "webfetch",
                         "state": {"status": "error", "input": {"url": "https://bad.example"},
                                   "error": {"message": "network down"}}},
                    ],
                },
                {"id": "m3", "type": "idle", "time": {"created": 1797500000003}, "outcome": "succeeded"},
            ],
            "ses_idle": [],
        }
        self.permissions = {
            "ses_active": [
                {"id": "perm_1", "sessionID": "ses_active", "action": "bash", "resources": ["rm -rf /tmp/x"],
                 "message": "Разрешить команду?"}
            ]
        }
        self.calls = []
        self.projects = [
            {"canonical": "D:\\projects\\opencode-pocket", "name": "", "active": 2},
            {"canonical": "D:\\projects", "name": "", "active": 1},
        ]
        self.form_records = {
            "ses_active": [
                {
                    "id": "form_1",
                    "title": "Уточните задачу",
                    "fields": [
                        {
                            "key": "choice", "type": "string", "title": "Вариант", "required": True,
                            "options": [
                                {"value": "a", "label": "А", "description": "Первый"},
                                {"value": "b", "label": "Б"},
                                "bad",
                            ],
                            "custom": True, "evil": "drop",
                        },
                        {"key": "count", "type": "number", "title": "Сколько", "minimum": 1, "maximum": 10},
                        {
                            "key": "tags", "type": "multiselect", "title": "Метки",
                            "options": [{"value": "x", "label": "X"},
                                        {"value": "y", "label": "Y", "description": "Игрек"}],
                        },
                        {"key": "secret", "type": "boolean", "title": "Точно?"},
                        {"key": "bad-no-type"},
                        "junk",
                    ],
                }
            ]
        }
        self.command_records = {
            "D:\\projects\\opencode-pocket": [
                {"name": "review", "description": "Проверить изменения"},
                {"name": "deploy", "description": ""},
            ],
        }

    def list_sessions(self, limit=25, order="desc", search=None, archived=None):
        items = self.sessions
        if search:
            items = [s for s in items if search.lower() in (s.get("title") or "").lower()]
        if archived is not None:
            items = [s for s in items if bool((s.get("time") or {}).get("archived")) == bool(archived)]
        return list(items[:limit])

    def update_session(self, sid, *, title=None, archived=None):
        s = self._find(sid)
        changes = {}
        if title is not None:
            s["title"] = title
            changes["title"] = title
        if archived is not None:
            if archived:
                s["time"]["archived"] = 1797509000000
            else:
                s["time"].pop("archived", None)
            changes["archived"] = archived
        self.calls.append(("update_session", sid, changes))

    def delete_session(self, sid):
        s = self._find(sid)
        self.calls.append(("delete_session", sid))
        self.sessions.remove(s)

    def active_ids(self):
        return set(self.active)

    def _find(self, sid):
        for s in self.sessions:
            if s["id"] == sid:
                return s
        raise OCError(404, "session not found")

    def get_session(self, sid):
        return self._find(sid)

    def get_messages(self, sid, limit=12):
        self._find(sid)
        return list(self.messages.get(sid, []))[-limit:]

    def list_permissions(self, sid):
        return list(self.permissions.get(sid, []))

    def create_session(self, directory, title=None):
        self.calls.append(("create_session", directory, title))
        new = {
            "id": "ses_new1",
            "title": title or "Новая",
            "location": {"directory": directory},
            "time": {"created": 1797505000000, "updated": 1797505000000},
            "model": {"id": "m"},
            "agent": "build",
        }
        self.sessions.insert(0, new)
        return new

    def send_prompt(self, sid, text, files=None):
        if files:
            self.calls.append(("send_prompt", sid, text, files))
        else:
            self.calls.append(("send_prompt", sid, text))
        return {"id": "msg_new"}

    def interrupt(self, sid):
        self.calls.append(("interrupt", sid))
        return {"interrupted": True}

    def reply_permission(self, sid, request_id, decision):
        self.calls.append(("reply_permission", sid, request_id, decision))

    def list_projects(self):
        return list(self.projects)

    def list_forms(self, sid):
        self._find(sid)
        return list(self.form_records.get(sid, []))

    def reply_form(self, sid, form_id, answer):
        self.calls.append(("reply_form", sid, form_id, answer))

    def cancel_form(self, sid, form_id, message=""):
        self.calls.append(("cancel_form", sid, form_id, message))

    def list_commands(self, directory):
        self.calls.append(("list_commands", directory))
        return list(self.command_records.get(directory, []))

    def run_command(self, sid, name, text=""):
        self.calls.append(("run_command", sid, name, text))


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state.json")
        self.clock = FakeClock()
        self.auth = Auth(self.store, now=self.clock)

    def tearDown(self):
        self.tmp.cleanup()

    def test_password_hash_roundtrip(self):
        record = hash_password("s3cret-pass", iterations=1000)
        self.assertTrue(verify_password("s3cret-pass", record))
        self.assertFalse(verify_password("wrong", record))
        self.assertNotIn("s3cret-pass", str(record))
        pw = generate_password(20)
        self.assertEqual(len(pw), 20)

    def test_set_password_min_length_and_revokes(self):
        with self.assertRaises(ValueError):
            self.auth.set_password("short")
        sid, token = self.auth.create_session("phone", "1.2.3.4")
        self.assertIsNotNone(self.auth.lookup_session(token))
        self.auth.set_password("long-enough-password")
        self.assertIsNone(self.auth.lookup_session(token))
        self.assertTrue(self.auth.check_password("long-enough-password"))

    def test_session_lifecycle_and_expiry(self):
        sid, token = self.auth.create_session("phone", "1.2.3.4")
        sess = self.auth.lookup_session(token)
        self.assertEqual(sess["sid"], sid)
        self.assertTrue(self.auth.verify_csrf(sid, self.auth.csrf_token(sid)))
        self.assertFalse(self.auth.verify_csrf(sid, "0" * 32))
        self.assertFalse(self.auth.verify_csrf(sid, None))
        self.assertEqual(len(self.auth.list_sessions()), 1)
        self.clock.now += self.auth.session_ttl + 1
        self.assertIsNone(self.auth.lookup_session(token))
        self.assertEqual(self.auth.list_sessions(), [])

    def test_pair_token_single_use_and_expiry(self):
        token, expires = self.auth.create_pair_token("nokia")
        self.assertEqual(self.auth.consume_pair_token(token), "nokia")
        self.assertIsNone(self.auth.consume_pair_token(token))
        token2, _ = self.auth.create_pair_token("old")
        self.clock.now += self.auth.pair_ttl + 1
        self.assertIsNone(self.auth.consume_pair_token(token2))

    def test_lockout(self):
        ip = "203.0.113.9"
        self.assertEqual(self.auth.is_locked(ip), 0)
        for _ in range(4):
            self.auth.record_failure(ip)
        self.assertEqual(self.auth.is_locked(ip), 0)
        self.auth.record_failure(ip)
        self.assertGreater(self.auth.is_locked(ip), 0)
        self.clock.now += 301
        self.assertEqual(self.auth.is_locked(ip), 0)
        self.auth.record_success(ip)
        self.assertEqual(self.store.data["lockout"], {})

    def test_parse_cookie(self):
        self.assertEqual(parse_cookie("a=1; op_session=abc; b=2", "op_session"), "abc")
        self.assertIsNone(parse_cookie(None, "op_session"))


class RenderTests(unittest.TestCase):
    def test_escaping_and_no_truncation(self):
        m = {"id": "1", "type": "user", "time": {"created": 1797500000000}, "text": "<script>alert(1)</script>"}
        html_out, cut = render.render_message(m, now=1797500000)
        self.assertNotIn("<script>", html_out)
        self.assertIn("&lt;script&gt;", html_out)
        self.assertFalse(cut)
        # Long messages are shown in full, without any "обрезано" marker.
        big = {"id": "2", "type": "user", "time": {"created": 1797500000000}, "text": "z" * 50000}
        html_out, cut = render.render_message(big, now=1797500000)
        self.assertFalse(cut)
        self.assertIn("z" * 50000, html_out)
        self.assertNotIn("обрезано", html_out)
        html_full, cut_full = render.render_message(big, full=True, now=1797500000)
        self.assertFalse(cut_full)
        self.assertEqual(html_full.count("z"), 50000)
        # Mobile items are also never clipped; `full` only adds reasoning.
        items = render.mobile_items([big])
        self.assertEqual(items[0]["text"], "z" * 50000)
        self.assertNotIn("обрезано", items[0]["text"])
        long_assistant = {
            "id": "3", "type": "assistant", "time": {"created": 1797500000000},
            "content": [
                {"type": "reasoning", "text": "думаю " * 200},
                {"type": "text", "text": "q" * 40000},
            ],
        }
        short_items = render.mobile_items([long_assistant])
        self.assertEqual([i["kind"] for i in short_items], ["assistant"])
        self.assertEqual(short_items[0]["text"], "q" * 40000)
        full_items = render.mobile_items([long_assistant], full=True)
        self.assertEqual([i["kind"] for i in full_items], ["info", "assistant"])
        self.assertEqual(full_items[0]["text"], ("думаю " * 200).rstrip())
        self.assertEqual(full_items[1]["text"], "q" * 40000)
        # HTML reasoning: compact placeholder by default, full text with full=True.
        html_short, _ = render.render_message(long_assistant, now=1797500000)
        self.assertIn("[размышления:", html_short)
        self.assertNotIn("думаю думаю", html_short)
        self.assertIn("q" * 40000, html_short)
        html_long, _ = render.render_message(long_assistant, full=True, now=1797500000)
        self.assertIn("думаю думаю", html_long)
        self.assertIn("q" * 40000, html_long)

    def test_session_usage(self):
        oc = FakeOC()
        usage = render.session_usage(oc.get_session("ses_active"))
        self.assertEqual(usage["cost"], 0.5398643998999993)
        self.assertEqual(usage["cost_text"], "$0.5399")
        self.assertEqual(usage["tokens"], {
            "input": 3329042,
            "output": 237365,
            "reasoning": 270328,
            "cache": {"read": 77841872, "write": 0},
        })
        self.assertEqual(
            usage["tokens_text"],
            "вход 3 329 042 · выход 237 365 · размышления 270 328 · кэш: чтение 77 841 872, запись 0",
        )
        self.assertEqual(usage["usage_short"], "$0.5399 · вх 3.33M · вых 237.4K · кэш 77.84M")
        zero = render.session_usage(oc.get_session("ses_idle"))
        self.assertEqual(zero["cost"], 0.0)
        self.assertEqual(zero["cost_text"], "$0")
        self.assertEqual(zero["usage_short"], "$0")
        self.assertEqual(zero["tokens"]["input"], 0)
        self.assertEqual(zero["tokens"]["cache"], {"read": 0, "write": 0})
        tiny = render.session_usage({
            "cost": 0.00001,
            "tokens": {"input": 999, "output": 1000, "cache": {"read": 0, "write": 5}},
        })
        self.assertEqual(tiny["cost_text"], "$0.000010")
        self.assertEqual(tiny["usage_short"], "$0.000010 · вх 999 · вых 1K")
        broken = render.session_usage({"cost": "oops", "tokens": {"input": -5, "output": "x", "cache": None}})
        self.assertEqual(broken["cost"], 0.0)
        self.assertEqual(broken["tokens"]["input"], 0)
        self.assertEqual(broken["tokens"]["output"], 0)
        self.assertEqual(render.session_usage({"cost": float("nan")})["cost"], 0.0)
        self.assertEqual(render.session_usage(None)["cost_text"], "$0")

    def test_session_page_hides_reasoning_and_escapes(self):
        oc = FakeOC()
        sess = oc.get_session("ses_active")
        html_out, _ = render.render_session(
            sess, oc.messages["ses_active"], True, oc.permissions["ses_active"], "ses_active", "csrf123"
        )
        self.assertIn("Активная &lt;сессия&gt;", html_out)
        self.assertIn("&lt;b&gt;мир&lt;/b&gt;", html_out)
        self.assertIn("[размышления:", html_out)
        self.assertNotIn("секретные размышления", html_out)
        self.assertIn("shell", html_out)
        self.assertIn("echo &lt;hi&gt;", html_out)
        self.assertIn("network down", html_out)
        self.assertIn("Запрос разрешения", html_out)
        self.assertIn('value="reject"', html_out)
        self.assertIn("Остановить выполнение", html_out)
        self.assertNotIn('http-equiv="refresh"', html_out)
        self.assertIn("Расход:", html_out)
        self.assertIn("$0.5399", html_out)
        self.assertIn("вход 3 329 042", html_out)
        self.assertIn("выход 237 365", html_out)
        self.assertIn("кэш: чтение 77 841 872, запись 0", html_out)
        self.assertIn("Показать размышления", html_out)
        # Long messages are rendered fully on the HTML page too.
        long_m = {"id": "m9", "type": "user", "time": {"created": 1797500000000},
                  "text": "длинно " * 3000}
        html_long, _ = render.render_session(sess, [long_m], True, [], "ses_active", "csrf123",
                                             now=1797500000)
        self.assertIn("длинно " * 3000, html_long)
        self.assertNotIn("обрезано", html_long)
        # full mode shows reasoning
        html_full, _ = render.render_session(
            sess, oc.messages["ses_active"], False, [], "ses_active", "csrf123", full=True
        )
        self.assertIn("секретные размышления", html_full)
        self.assertNotIn("Остановить выполнение", html_full)
        self.assertIn("Скрыть размышления", html_full)

    def test_live_refresh_only_when_enabled(self):
        oc = FakeOC()
        sess = oc.get_session("ses_active")
        no_live, _ = render.render_session(sess, [], True, [], "ses_active", "c", live=False)
        self.assertNotIn('http-equiv="refresh"', no_live)
        live, _ = render.render_session(sess, [], True, [], "ses_active", "c", live=True)
        self.assertIn('http-equiv="refresh"', live)
        self.assertIn("/s/ses_active?live=1", live)


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        updater.clear_cache()

    def tearDown(self):
        updater.clear_cache()

    def test_version_key_and_parse_release(self):
        self.assertGreater(updater.version_key("0.3.10"), updater.version_key("0.3.9"))
        self.assertEqual(updater.version_key("v0.5.2"), (0, 5, 2))
        payload = {
            "tag_name": "v0.5.2",
            "html_url": "https://github.com/kotiruss/opencode-pocket/releases/tag/v0.5.2",
            "assets": [
                {"name": "notes.txt", "browser_download_url": "https://github.com/x/notes.txt", "size": 10},
                {"name": "opencode-pocket-0.3.9.apk", "browser_download_url": "https://github.com/x/0.3.9.apk", "size": 100},
                {
                    "name": "opencode-pocket-0.3.10.apk",
                    "browser_download_url": "https://github.com/x/0.3.10.apk",
                    "size": 200,
                    "digest": "sha256:" + "ab" * 32,
                },
            ],
        }
        rel = updater.parse_release(payload)
        self.assertEqual(rel["version"], "0.3.10")
        self.assertEqual(rel["asset_name"], "opencode-pocket-0.3.10.apk")
        self.assertEqual(rel["size"], 200)
        self.assertEqual(rel["sha256"], "ab" * 32)
        self.assertEqual(rel["tag"], "v0.5.2")
        with self.assertRaises(updater.UpdateError):
            updater.parse_release({"tag_name": "v0.5.2", "assets": []})

    def test_fetch_latest_release_is_cached_and_reports_github_errors(self):
        payload = {
            "tag_name": "v0.5.2",
            "assets": [{
                "name": "opencode-pocket-0.3.2.apk",
                "browser_download_url": "https://github.com/x/a.apk",
                "size": 1,
            }],
        }
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps(payload).encode("utf-8")
        with mock.patch.object(updater.urllib.request, "urlopen", return_value=response) as urlopen:
            first = updater.fetch_latest_release()
            second = updater.fetch_latest_release()
        self.assertEqual(first, second)
        self.assertEqual(urlopen.call_count, 1)
        req = urlopen.call_args[0][0]
        self.assertTrue(req.full_url.startswith(
            "https://api.github.com/repos/kotiruss/opencode-pocket/releases/latest"))
        self.assertIn("OpenCodePocket/", req.get_header("User-agent"))
        updater.clear_cache()
        err = urllib.error.HTTPError(updater.LATEST_RELEASE_URL, 403, "rate limited", {}, None)
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=err):
            with self.assertRaises(updater.UpdateError) as ctx:
                updater.fetch_latest_release()
        self.assertIn("ограничил", str(ctx.exception))

    def test_download_apk_verifies_hash_size_and_url(self):
        body = b"PK\x03\x04" + b"x" * 100
        digest = hashlib.sha256(body).hexdigest()
        release = {
            "asset_url": "https://github.com/kotiruss/opencode-pocket/releases/download/v0.5.2/opencode-pocket-0.3.2.apk",
            "size": len(body),
            "sha256": digest,
        }
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = body
        with mock.patch.object(updater.urllib.request, "urlopen", return_value=response):
            self.assertEqual(updater.download_apk(release), body)
        with mock.patch.object(updater.urllib.request, "urlopen", return_value=response):
            with self.assertRaises(updater.UpdateError):
                updater.download_apk(dict(release, sha256="00" * 32))
        with self.assertRaises(updater.UpdateError):
            updater.download_apk(dict(release, asset_url="https://evil.example.com/opencode-pocket-0.3.2.apk"))


class WebTests(unittest.TestCase):
    PASSWORD = "test-password-123"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.tmp.name) / "state.json")
        cls.oc = FakeOC()
        cls.server = PocketServer(("127.0.0.1", 0), cls.store, cls.oc, cookie_secure=False)
        cls.server.auth.set_password(cls.PASSWORD)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def req(self, method, path, *, cookie=None, form=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = dict(headers or {})
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        if cookie:
            hdrs["Cookie"] = "op_session=" + cookie
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8", "replace")
        set_cookie = resp.getheader("Set-Cookie")
        location = resp.getheader("Location")
        status = resp.status
        conn.close()
        return status, text, set_cookie, location

    def _cookie_value(self, set_cookie):
        self.assertIsNotNone(set_cookie)
        return set_cookie.split(";", 1)[0].split("=", 1)[1]

    def login(self, headers=None):
        status, text, cookie, location = self.req("POST", "/login", form={"password": self.PASSWORD}, headers=headers)
        self.assertEqual(status, 303, text[:300])
        self.assertEqual(location, "/")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        return self._cookie_value(cookie)

    def test_full_flow(self):
        # unauthenticated -> redirect to login
        status, text, _, location = self.req("GET", "/")
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")
        status, text, _, _ = self.req("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn('name="password"', text)

        # wrong password
        status, text, _, _ = self.req("POST", "/login", form={"password": "nope"}, headers={"CF-Connecting-IP": "203.0.113.7"})
        self.assertEqual(status, 401)
        self.assertIn("Неверный пароль", text)

        # lockout after repeated failures from one IP
        attacker = {"CF-Connecting-IP": "203.0.113.8"}
        for _ in range(5):
            status, _, _, _ = self.req("POST", "/login", form={"password": "bad"}, headers=attacker)
            self.assertEqual(status, 401)
        status, text, _, _ = self.req("POST", "/login", form={"password": self.PASSWORD}, headers=attacker)
        self.assertEqual(status, 429)
        self.assertIn("Слишком много попыток", text)
        # other IP is unaffected
        cookie = self.login()

        # home
        status, text, _, _ = self.req("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Активная &lt;сессия&gt;", text)
        self.assertIn("[выполняется]", text)
        self.assertIn("ошибка", text)
        self.assertIn("/s/ses_active", text)
        self.assertIn("$0.5399", text)
        self.assertIn("кэш 77.84M", text)
        # search passes through to API
        status, text, _, _ = self.req("GET", "/?q=" + urllib.parse.quote("Старая"), cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("Старая сессия", text)
        self.assertNotIn("ses_active", text)

        # session page
        status, text, _, _ = self.req("GET", "/s/ses_active", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("shell", text)
        self.assertIn("Запрос разрешения", text)
        self.assertIn("Остановить выполнение", text)
        self.assertIn("&lt;b&gt;мир&lt;/b&gt;", text)
        self.assertNotIn("секретные размышления", text)
        self.assertIn("Расход:", text)
        self.assertIn("$0.5399", text)
        self.assertIn("вход 3 329 042", text)
        self.assertIn("Показать размышления", text)
        self.assertNotIn("обрезано", text)

        # get csrf token from page
        marker = 'name="csrf" value="'
        csrf = text.split(marker, 1)[1].split('"', 1)[0]
        self.assertEqual(len(csrf), 32)

        # POST without valid CSRF is rejected
        status, _, _, _ = self.req("POST", "/s/ses_active/send", cookie=cookie,
                                   form={"csrf": "bad", "text": "hello"})
        self.assertEqual(status, 400)

        # send prompt
        status, _, _, location = self.req("POST", "/s/ses_active/send", cookie=cookie,
                                          form={"csrf": csrf, "text": "hello from phone"})
        self.assertEqual(status, 303)
        self.assertEqual(location, "/s/ses_active?sent=1")
        self.assertIn(("send_prompt", "ses_active", "hello from phone"), self.oc.calls)

        # empty prompt rejected, nothing sent
        before = len([c for c in self.oc.calls if c[0] == "send_prompt"])
        status, text, _, _ = self.req("POST", "/s/ses_active/send", cookie=cookie, form={"csrf": csrf, "text": "   "})
        self.assertEqual(status, 400)
        self.assertEqual(before, len([c for c in self.oc.calls if c[0] == "send_prompt"]))

        # permission reply
        status, _, _, location = self.req("POST", "/s/ses_active/permission", cookie=cookie,
                                          form={"csrf": csrf, "request_id": "perm_1", "decision": "reject"})
        self.assertEqual(status, 303)
        self.assertIn(("reply_permission", "ses_active", "perm_1", "reject"), self.oc.calls)

        # interrupt
        status, _, _, location = self.req("POST", "/s/ses_active/interrupt", cookie=cookie, form={"csrf": csrf})
        self.assertEqual(status, 303)
        self.assertIn(("interrupt", "ses_active"), self.oc.calls)

        # new session page + submit
        status, text, _, _ = self.req("GET", "/new", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("D:\\projects\\opencode-pocket", text)
        status, _, _, location = self.req("POST", "/new", cookie=cookie, form={
            "csrf": csrf, "directory": "D:\\projects\\opencode-pocket",
            "custom_directory": "D:\\projects\\test lab", "title": "С телефона",
        })
        self.assertEqual(status, 303)
        self.assertEqual(location, "/s/ses_new1")
        self.assertIn(("create_session", "D:\\projects\\test lab", "С телефона"), self.oc.calls)

        # unknown session -> 404 page
        status, text, _, _ = self.req("GET", "/s/ses_missing", cookie=cookie)
        self.assertEqual(status, 404)
        self.assertIn("Сессия не найдена", text)
        status, _, _, _ = self.req("GET", "/s/bad%2Fid", cookie=cookie)
        self.assertEqual(status, 404)

        # devices page + hooks
        status, text, _, _ = self.req("GET", "/devices", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn("это устройство", text)
        self.assertIn("python -m pocket passwd", text)
        self.assertIn("Выйти на этом устройстве", text)

    def test_pairing_link_and_revoke(self):
        token, _ = self.server.auth.create_pair_token("nokia")
        status, text, cookie, location = self.req("GET", "/auth/connect/" + token)
        self.assertEqual(status, 303)
        self.assertEqual(location, "/")
        value = self._cookie_value(cookie)
        # token is single-use
        status, text, _, _ = self.req("GET", "/auth/connect/" + token)
        self.assertEqual(status, 410)
        self.assertIn("недействительна", text)
        # cookie works
        status, text, _, _ = self.req("GET", "/", cookie=value)
        self.assertEqual(status, 200)
        # session list contains the paired device
        sessions = self.server.auth.list_sessions()
        self.assertTrue(any(s["name"] == "nokia" for s in sessions))
        # revoke it
        sid = [s["sid"] for s in sessions if s["name"] == "nokia"][0]
        status, text, _, _ = self.req("GET", "/devices", cookie=value)
        csrf = text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        status, _, _, location = self.req("POST", "/devices/revoke", cookie=value, form={"csrf": csrf, "sid": sid})
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")
        status, _, _, location = self.req("GET", "/", cookie=value)
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")

    def api(self, method, path, *, token=None, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", "replace")
        status = resp.status
        conn.close()
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw
        return status, payload

    def test_mobile_api(self):
        st, data = self.api("GET", "/api/m/sessions")
        self.assertEqual(st, 401)
        self.assertEqual(data["error"], "unauthorized")

        st, data = self.api("POST", "/api/m/pair", body={"code": "nope"})
        self.assertEqual(st, 410)

        token, _ = self.server.auth.create_pair_token("apk-phone")
        st, data = self.api("POST", "/api/m/pair", body={
            "code": f"https://x.trycloudflare.com/auth/connect/{token}", "name": "brick-phone",
        })
        self.assertEqual(st, 200, data)
        api_token = data["token"]
        self.assertEqual(data["name"], "brick-phone")
        # one-time code cannot be reused
        st, data = self.api("POST", "/api/m/pair", body={"code": token})
        self.assertEqual(st, 410)

        st, data = self.api("GET", "/api/m/sessions", token=api_token)
        self.assertEqual(st, 200)
        by_id = {s["id"]: s for s in data["sessions"]}
        self.assertTrue(by_id["ses_active"]["active"])
        self.assertEqual(by_id["ses_active"]["status"], "выполняется")
        self.assertEqual(by_id["ses_idle"]["status"], "ошибка")
        self.assertIn("dir_short", by_id["ses_active"])
        active_row = by_id["ses_active"]
        self.assertEqual(active_row["cost"], 0.5398643998999993)
        self.assertEqual(active_row["cost_text"], "$0.5399")
        self.assertEqual(active_row["tokens"], {
            "input": 3329042, "output": 237365, "reasoning": 270328,
            "cache": {"read": 77841872, "write": 0},
        })
        self.assertIn("вход 3 329 042", active_row["tokens_text"])
        self.assertEqual(active_row["usage_short"], "$0.5399 · вх 3.33M · вых 237.4K · кэш 77.84M")
        self.assertEqual(by_id["ses_idle"]["cost"], 0.0)
        self.assertEqual(by_id["ses_idle"]["cost_text"], "$0")
        self.assertEqual(by_id["ses_idle"]["usage_short"], "$0")

        st, data = self.api("GET", "/api/m/sessions?q=" + urllib.parse.quote("Старая"), token=api_token)
        self.assertEqual([s["id"] for s in data["sessions"]], ["ses_idle"])

        st, data = self.api("GET", "/api/m/projects", token=api_token)
        self.assertEqual(st, 200)
        self.assertIn("D:\\projects\\opencode-pocket", data["directories"])

        st, data = self.api("GET", "/api/m/session/ses_active", token=api_token)
        self.assertEqual(st, 200)
        self.assertTrue(data["session"]["active"])
        self.assertEqual(data["session"]["title"], "Активная <сессия>")
        self.assertEqual(data["session"]["cost"], 0.5398643998999993)
        self.assertEqual(data["session"]["cost_text"], "$0.5399")
        self.assertEqual(data["session"]["tokens"]["input"], 3329042)
        self.assertEqual(data["session"]["tokens"]["cache"]["read"], 77841872)
        self.assertIn("выход 237 365", data["session"]["tokens_text"])
        self.assertEqual(data["session"]["usage_short"], "$0.5399 · вх 3.33M · вых 237.4K · кэш 77.84M")
        self.assertEqual(len(data["permissions"]), 1)
        self.assertEqual(data["permissions"][0]["id"], "perm_1")
        self.assertEqual(data["permissions"][0]["resources"], "rm -rf /tmp/x")
        self.assertEqual(len(data["forms"]), 1)
        form = data["forms"][0]
        self.assertEqual(form["id"], "form_1")
        self.assertEqual(form["title"], "Уточните задачу")
        fields = {f["key"]: f for f in form["fields"]}
        self.assertEqual(set(fields), {"choice", "count", "tags", "secret"})
        self.assertNotIn("evil", fields["choice"])
        self.assertTrue(fields["choice"]["required"])
        self.assertEqual(fields["choice"]["options"], [
            {"value": "a", "label": "А", "description": "Первый"},
            {"value": "b", "label": "Б"},
        ])
        self.assertEqual(fields["count"]["minimum"], 1)
        self.assertEqual(fields["count"]["maximum"], 10)
        self.assertEqual([o["value"] for o in fields["tags"]["options"]], ["x", "y"])
        kinds = [i["kind"] for i in data["items"]]
        for expected in ("user", "assistant", "tool"):
            self.assertIn(expected, kinds)
        ids = [i["id"] for i in data["items"]]
        self.assertTrue(all(ids))
        self.assertEqual(len(ids), len(set(ids)))
        text_all = "\n".join(i["text"] for i in data["items"])
        self.assertIn("Привет <b>мир</b>", text_all)
        self.assertIn("network down", text_all)
        error_tools = [i for i in data["items"] if i["kind"] == "tool" and i["status"] == "error"]
        self.assertTrue(error_tools)
        self.assertNotIn("секретные размышления", text_all)
        self.assertNotIn("обрезано", text_all)
        st, full_data = self.api("GET", "/api/m/session/ses_active?full=1", token=api_token)
        self.assertTrue(any(i["who"] == "Размышления" and "секретные размышления" in i["text"] for i in full_data["items"]))

        # Slash commands for the session's project directory.
        st, data = self.api("GET", "/api/m/session/ses_active/commands", token=api_token)
        self.assertEqual(st, 200, data)
        self.assertEqual(data["commands"], [
            {"name": "review", "description": "Проверить изменения"},
            {"name": "deploy", "description": ""},
        ])
        self.assertIn(("list_commands", "D:\\projects\\opencode-pocket"), self.oc.calls)
        st, data = self.api("POST", "/api/m/session/ses_active/command", token=api_token,
                            body={"name": "deploy", "text": "prod --now"})
        self.assertEqual(st, 200, data)
        self.assertIn(("run_command", "ses_active", "deploy", "prod --now"), self.oc.calls)
        for bad in ({"name": "", "text": "x"}, {"name": "bad\nname"}, {"name": "bad\rname"},
                    {"name": "x" * 129}, {"name": "ok", "text": "y" * 20001}):
            st, _ = self.api("POST", "/api/m/session/ses_active/command", token=api_token, body=bad)
            self.assertEqual(st, 400, bad)
        self.assertEqual(sum(1 for c in self.oc.calls if c[0] == "run_command"), 1)

        # Agent form replies and cancellations.
        answer = {"choice": "a", "count": 3, "tags": ["x", "y"], "secret": True}
        st, data = self.api("POST", "/api/m/session/ses_active/form/reply", token=api_token,
                            body={"form_id": "form_1", "answer": answer})
        self.assertEqual(st, 200, data)
        self.assertIn(("reply_form", "ses_active", "form_1", answer), self.oc.calls)
        bad_form_bodies = [
            {"answer": {}},
            {"form_id": "", "answer": {}},
            {"form_id": "f" * 201, "answer": {}},
            {"form_id": "form_1", "answer": []},
            {"form_id": "form_1", "answer": {"x": {"nested": 1}}},
            {"form_id": "form_1", "answer": {"x": [1, 2]}},
            {"form_id": "form_1", "answer": {"x": float("nan")}},
            {"form_id": "form_1", "answer": {"x": "y" * 20001}},
            {"form_id": "form_1", "answer": {"x" * 129: "v"}},
            {"form_id": "form_1", "answer": {"k%d" % i: 1 for i in range(101)}},
        ]
        for bad in bad_form_bodies:
            st, data = self.api("POST", "/api/m/session/ses_active/form/reply", token=api_token, body=bad)
            self.assertEqual(st, 400, (bad, data))
        self.assertEqual(sum(1 for c in self.oc.calls if c[0] == "reply_form"), 1)

        st, data = self.api("POST", "/api/m/session/ses_active/form/cancel", token=api_token,
                            body={"form_id": "form_1", "message": "Не сейчас"})
        self.assertEqual(st, 200, data)
        self.assertIn(("cancel_form", "ses_active", "form_1", "Не сейчас"), self.oc.calls)
        st, data = self.api("POST", "/api/m/session/ses_active/form/cancel", token=api_token,
                            body={"form_id": "form_1"})
        self.assertEqual(st, 200, data)
        self.assertIn(("cancel_form", "ses_active", "form_1", ""), self.oc.calls)
        for bad in ({"form_id": "form_1", "message": "m" * 501},
                    {"form_id": "form_1", "message": 5},
                    {"form_id": ["x"]}, {"message": "x"}):
            st, data = self.api("POST", "/api/m/session/ses_active/form/cancel", token=api_token, body=bad)
            self.assertEqual(st, 400, (bad, data))
        self.assertEqual(sum(1 for c in self.oc.calls if c[0] == "cancel_form"), 2)

        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token, body={"text": "из apk"})
        self.assertEqual(st, 200)
        self.assertIn(("send_prompt", "ses_active", "из apk"), self.oc.calls)
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token, body={"text": "  "})
        self.assertEqual(st, 400)

        st, data = self.api("POST", "/api/m/session/ses_active/permission", token=api_token, body={
            "request_id": "perm_1", "decision": "always",
        })
        self.assertEqual(st, 200)
        self.assertIn(("reply_permission", "ses_active", "perm_1", "always"), self.oc.calls)
        st, data = self.api("POST", "/api/m/session/ses_active/permission", token=api_token, body={
            "request_id": "perm_1", "decision": "bogus",
        })
        self.assertEqual(st, 400)

        st, data = self.api("POST", "/api/m/session/ses_active/interrupt", token=api_token, body={})
        self.assertEqual(st, 200)
        self.assertTrue(data["interrupted"])
        self.assertIn(("interrupt", "ses_active"), self.oc.calls)

        st, data = self.api("POST", "/api/m/sessions", token=api_token, body={"directory": "D:\\projects\\p", "title": "apk"})
        self.assertEqual(st, 200)
        self.assertEqual(data["id"], "ses_new1")
        self.assertIn(("create_session", "D:\\projects\\p", "apk"), self.oc.calls)

        st, data = self.api("GET", "/api/m/session/ses_missing", token=api_token)
        self.assertEqual(st, 404)
        self.assertIn("error", data)

        # revoke-all from another process invalidates the API token too
        other = Store(self.store.path)
        Auth(other).revoke_all()
        st, data = self.api("GET", "/api/m/sessions", token=api_token)
        self.assertEqual(st, 401)

    def test_mobile_bad_json_logs_diagnostics(self):
        token, _ = self.server.auth.create_pair_token("bad-json")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "bad-json"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]

        body = b'{"text": "secret-message-text", "images": [{"name": "x.png"'
        buf = io.StringIO()
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        with contextlib.redirect_stderr(buf):
            conn.request("POST", "/api/m/session/ses_active/send", body=body, headers={
                "Authorization": "Bearer " + api_token,
                "Content-Type": "application/json",
            })
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
        conn.close()
        self.assertEqual(status, 400, raw)
        self.assertIn("bad json", raw)
        out = buf.getvalue()
        self.assertIn("json parse error", out)
        self.assertIn(f"bytes={len(body)} expected={len(body)}", out)
        self.assertIn("path=/api/m/session/ses_active/send", out)
        self.assertNotIn("secret-message-text", out)

    def test_mobile_send_images(self):
        import base64 as _b64
        token, _ = self.server.auth.create_pair_token("apk-photos")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "apk-photos"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]

        png = _b64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        png_b64 = _b64.b64encode(png).decode("ascii")
        jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 32
        jpeg_b64 = _b64.b64encode(jpeg).decode("ascii")
        wrapped = png_b64[:12] + "\n" + png_b64[12:]
        self.oc.calls.clear()

        # text + photo are forwarded to OpenCode as a data: URL attachment
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token, body={
            "text": "  что на фото?  ",
            "images": [{"name": "  C:\\Users\\me\\shot 1.PNG ", "mime": "image/png", "data": wrapped}],
        })
        self.assertEqual(st, 200, data)
        self.assertEqual(data, {"ok": True, "images": 1})
        sent = [c for c in self.oc.calls if c[0] == "send_prompt" and len(c) == 4]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1], "ses_active")
        self.assertEqual(sent[0][2], "что на фото?")
        self.assertEqual(sent[0][3], [{
            "uri": "data:image/png;base64," + png_b64,
            "name": "shot 1.PNG",
        }])

        # photo without text is allowed; image/jpg alias + fallback name
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token, body={
            "text": "",
            "images": [{"data": jpeg_b64, "mime": "IMAGE/JPG"}],
        })
        self.assertEqual(st, 200, data)
        sent = [c for c in self.oc.calls if c[0] == "send_prompt" and len(c) == 4][-1]
        self.assertEqual(sent[2], "")
        self.assertEqual(sent[3], [{"uri": "data:image/jpeg;base64," + jpeg_b64, "name": "photo-1.jpg"}])

        # up to 4 images are accepted
        four = [{"name": f"p{i}.png", "mime": "image/png", "data": png_b64} for i in range(4)]
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token,
                            body={"text": "4 фото", "images": four})
        self.assertEqual(st, 200, data)
        self.assertEqual(data["images"], 4)
        self.assertEqual(len([c for c in self.oc.calls if c[0] == "send_prompt" and len(c) == 4][-1][3]), 4)

        before = len(self.oc.calls)
        five = [{"name": f"p{i}.png", "mime": "image/png", "data": png_b64} for i in range(5)]
        bad_cases = [
            {"text": "x", "images": five},
            {"text": "x", "images": "not-a-list"},
            {"text": "x", "images": [123]},
            {"text": "x", "images": [{"mime": "image/svg+xml", "data": png_b64}]},
            {"text": "x", "images": [{"mime": "application/octet-stream", "data": png_b64}]},
            {"text": "x", "images": [{"mime": "image/png", "data": "!!!not-base64!!!"}]},
            {"text": "x", "images": [{"mime": "image/png", "data": ""}]},
            {"text": "x", "images": [{"mime": "image/png", "data": 123}]},
            {"text": "x", "images": [{"mime": "image/png", "data": jpeg_b64}]},
            {"text": "x", "images": [{"mime": "image/jpeg", "data": png_b64}]},
            {"text": "x" * 20001, "images": [{"mime": "image/png", "data": png_b64}]},
            {"text": "   "},
        ]
        for bad in bad_cases:
            st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token, body=bad)
            self.assertEqual(st, 400, (bad, data))
            self.assertIn("error", data)
        self.assertEqual(len(self.oc.calls), before)

        # plain text still works without the files argument
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token, body={"text": "без фото"})
        self.assertEqual(st, 200, data)
        self.assertIn(("send_prompt", "ses_active", "без фото"), self.oc.calls)

    def test_mobile_app_update(self):
        token, _ = self.server.auth.create_pair_token("apk-update")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "apk-update"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]

        st, data = self.api("GET", "/api/m/app/update")
        self.assertEqual(st, 401)

        cache_dir = Path(self.tmp.name) / "apk-cache-update"

        def release_for(apk_bytes, version="0.3.2"):
            return {
                "version": version,
                "asset_name": f"opencode-pocket-{version}.apk",
                "asset_url": f"https://github.com/kotiruss/opencode-pocket/releases/download/v0.5.2/opencode-pocket-{version}.apk",
                "size": len(apk_bytes),
                "sha256": hashlib.sha256(apk_bytes).hexdigest(),
                "tag": "v0.5.2",
                "page_url": "https://github.com/kotiruss/opencode-pocket/releases/tag/v0.5.2",
            }

        small_apk = b"APK!"
        release = release_for(small_apk)
        with mock.patch.object(updater, "apk_cache_dir", return_value=cache_dir), \
                mock.patch.object(updater, "prefetch_apk", return_value=False), \
                mock.patch.object(updater, "fetch_latest_release", return_value=release), \
                mock.patch.object(updater, "download_apk", return_value=small_apk) as dl:
            st, data = self.api("GET", "/api/m/app/update", token=api_token)
            self.assertEqual(st, 200, data)
            self.assertEqual(data["latest_version"], "0.3.2")
            self.assertEqual(data["latest_tag"], "v0.5.2")
            self.assertEqual(data["asset_name"], "opencode-pocket-0.3.2.apk")
            self.assertEqual(data["size"], 4)
            self.assertEqual(data["sha256"], release["sha256"])
            self.assertEqual(data["download"], "/api/m/app/download")
            self.assertIn("server_version", data)
            self.assertFalse(data["apk_cached"])

            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            conn.request("GET", "/api/m/app/download", headers={"Authorization": "Bearer " + api_token})
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            content_type = resp.getheader("Content-Type")
            disposition = resp.getheader("Content-Disposition")
            accept_ranges = resp.getheader("Accept-Ranges")
            conn.close()
            self.assertEqual(status, 200)
            self.assertEqual(raw, b"APK!")
            self.assertEqual(content_type, "application/vnd.android.package-archive")
            self.assertIn("opencode-pocket-0.3.2.apk", disposition)
            self.assertEqual(accept_ranges, "bytes")
            self.assertEqual(dl.call_count, 1)
            # A second download is served from the verified disk cache (no GitHub request).
            st, data = self.api("GET", "/api/m/app/download", token=api_token)
            self.assertEqual(st, 200)
            self.assertEqual(dl.call_count, 1)

        # Large binary responses arrive complete; Range requests stream from the same cache.
        big_apk = bytes(range(256)) * 300
        big_release = release_for(big_apk, "0.3.3")
        with mock.patch.object(updater, "apk_cache_dir", return_value=cache_dir), \
                mock.patch.object(updater, "prefetch_apk", return_value=False), \
                mock.patch.object(updater, "fetch_latest_release", return_value=big_release), \
                mock.patch.object(updater, "download_apk", return_value=big_apk) as dl:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            conn.request("GET", "/api/m/app/download", headers={"Authorization": "Bearer " + api_token})
            resp = conn.getresponse()
            raw = resp.read()
            length_header = resp.getheader("Content-Length")
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(int(length_header), len(big_apk))
            self.assertEqual(len(raw), len(big_apk))
            self.assertEqual(raw, big_apk)
            self.assertEqual(dl.call_count, 1)

            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            conn.request("GET", "/api/m/app/download", headers={
                "Authorization": "Bearer " + api_token, "Range": "bytes=1000-1999",
            })
            resp = conn.getresponse()
            part = resp.read()
            content_range = resp.getheader("Content-Range")
            conn.close()
            self.assertEqual(resp.status, 206)
            self.assertEqual(part, big_apk[1000:2000])
            self.assertEqual(content_range, f"bytes 1000-1999/{len(big_apk)}")
            self.assertEqual(dl.call_count, 1)

            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            conn.request("GET", "/api/m/app/download", headers={
                "Authorization": "Bearer " + api_token, "Range": "bytes=999999-",
            })
            resp = conn.getresponse()
            resp.read()
            content_range = resp.getheader("Content-Range")
            conn.close()
            self.assertEqual(resp.status, 416)
            self.assertEqual(content_range, f"bytes */{len(big_apk)}")

        with mock.patch.object(updater, "fetch_latest_release", side_effect=updater.UpdateError("нет связи с GitHub")):
            st, data = self.api("GET", "/api/m/app/update", token=api_token)
            self.assertEqual(st, 502)
            self.assertEqual(data["error"], "нет связи с GitHub")
            st, data = self.api("GET", "/api/m/app/download", token=api_token)
            self.assertEqual(st, 502)
            self.assertEqual(data["error"], "нет связи с GitHub")

    def test_mobile_app_update_prefetch_warms_disk_cache(self):
        token, _ = self.server.auth.create_pair_token("apk-prefetch")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "apk-prefetch"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]
        apk = b"PK\x03\x04" + bytes(range(256)) * 20
        release = {
            "version": "0.3.4",
            "asset_name": "opencode-pocket-0.3.4.apk",
            "asset_url": "https://github.com/kotiruss/opencode-pocket/releases/download/v0.5.2/opencode-pocket-0.3.4.apk",
            "size": len(apk),
            "sha256": hashlib.sha256(apk).hexdigest(),
            "tag": "v0.5.2",
            "page_url": "https://github.com/kotiruss/opencode-pocket/releases/tag/v0.5.2",
        }
        cache_dir = Path(self.tmp.name) / "apk-cache-prefetch"
        with mock.patch.object(updater, "apk_cache_dir", return_value=cache_dir), \
                mock.patch.object(updater, "fetch_latest_release", return_value=release), \
                mock.patch.object(updater, "download_apk", return_value=apk) as dl:
            st, data = self.api("GET", "/api/m/app/update", token=api_token)
            self.assertEqual(st, 200, data)
            self.assertFalse(data["apk_cached"])
            cached = None
            for _ in range(100):
                cached = updater.cached_apk_path(release)
                if cached is not None:
                    break
                time.sleep(0.02)
            self.assertIsNotNone(cached, "update check should prefetch APK in background")
            self.assertEqual(cached.read_bytes(), apk)
            self.assertEqual(dl.call_count, 1)
            st, data = self.api("GET", "/api/m/app/update", token=api_token)
            self.assertEqual(st, 200, data)
            self.assertTrue(data["apk_cached"])
            st, data = self.api("GET", "/api/m/app/download", token=api_token)
            self.assertEqual(st, 200)
            self.assertEqual(dl.call_count, 1)

    def _raw_api(self, method, path, *, token, raw=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = {"Authorization": "Bearer " + token}
        hdrs.update(headers or {})
        conn.request(method, path, body=raw, headers=hdrs)
        resp = conn.getresponse()
        body = resp.read()
        status = resp.status
        conn.close()
        return status, body

    def test_mobile_chunked_photo_upload(self):
        import base64 as _b64
        token, _ = self.server.auth.create_pair_token("chunk-photos")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "chunk-photos"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]
        old_uploads = self.server.uploads
        upload_dir = Path(self.tmp.name) / "uploads-test"
        self.server.uploads = UploadStore(upload_dir)
        self.addCleanup(setattr, self.server, "uploads", old_uploads)
        self.oc.calls.clear()

        png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 600
        sha = hashlib.sha256(png).hexdigest()
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "  C:\\Users\\me\\Большое фото.PNG ", "mime": "image/png",
            "size": len(png), "sha256": sha,
        })
        self.assertEqual(st, 200, data)
        uid = data["upload_id"]
        self.assertEqual(data["size"], len(png))
        self.assertEqual(data["chunk_size"], 4 * 1024)
        self.assertRegex(uid, r"^[A-Za-z0-9_-]{16,64}$")

        chunk_size = data["chunk_size"]
        offset = 0
        while offset < len(png):
            chunk = png[offset:offset + chunk_size]
            st, raw = self._raw_api(
                "POST", f"/api/m/session/ses_active/upload/{uid}?offset={offset}",
                token=api_token, raw=chunk, headers={"Content-Type": "application/octet-stream"},
            )
            self.assertEqual(st, 200, raw)
            res = json.loads(raw)
            self.assertEqual(res["received"], min(len(png), offset + len(chunk)))
            self.assertEqual(res["complete"], offset + len(chunk) >= len(png))
            offset += len(chunk)
        # Duplicate chunk at an already received offset is idempotent (response-loss retry).
        st, raw = self._raw_api(
            "POST", f"/api/m/session/ses_active/upload/{uid}?offset=0",
            token=api_token, raw=png[:32], headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(st, 200, raw)
        self.assertEqual(json.loads(raw)["received"], len(png))

        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token,
                            body={"text": "  большое фото  ", "uploads": [uid]})
        self.assertEqual(st, 200, data)
        self.assertEqual(data, {"ok": True, "images": 1})
        sent = [c for c in self.oc.calls if c[0] == "send_prompt" and len(c) == 4]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1], "ses_active")
        self.assertEqual(sent[0][2], "большое фото")
        self.assertEqual(sent[0][3], [{
            "uri": "data:image/png;base64," + _b64.b64encode(png).decode("ascii"),
            "name": "Большое фото.PNG",
        }])
        self.assertFalse((upload_dir / f"{uid}.bin").exists(), "uploaded temp file must be removed after send")
        self.assertFalse((upload_dir / f"{uid}.json").exists())

        # Out-of-order chunk is rejected with 409; incomplete upload cannot be sent.
        small = b"\x89PNG\r\n\x1a\n" + b"x" * 70000
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "small.png", "mime": "image/png", "size": len(small),
        })
        self.assertEqual(st, 200, data)
        uid2 = data["upload_id"]
        st, raw = self._raw_api(
            "POST", f"/api/m/session/ses_active/upload/{uid2}?offset=65536",
            token=api_token, raw=small[65536:], headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(st, 409, raw)
        self.assertEqual(json.loads(raw)["received"], 0)
        before = len(self.oc.calls)
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token,
                            body={"text": "x", "uploads": [uid2]})
        self.assertEqual(st, 409, data)
        self.assertEqual(len(self.oc.calls), before)

        # Bad upload metadata/format/SHA, wrong session and too many images are rejected.
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "x.svg", "mime": "image/svg+xml", "size": 10,
        })
        self.assertEqual(st, 400)
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "x.png", "mime": "image/png", "size": 11 * 1024 * 1024,
        })
        self.assertEqual(st, 400)
        st, raw = self._raw_api(
            "POST", f"/api/m/session/ses_active/upload/{uid2}?offset=0",
            token=api_token, raw=small[:32], headers={"Content-Type": "application/octet-stream"},
        )  # wrong content bytes, completes with 64KB? only 32 bytes -> still incomplete
        self.assertEqual(st, 200, raw)
        st, data = self.api("POST", "/api/m/session/ses_idle/upload/init", token=api_token, body={
            "name": "x.png", "mime": "image/png", "size": 10,
        })
        self.assertEqual(st, 200, data)  # valid session, separate upload
        uid_other = data["upload_id"]
        st, raw = self._raw_api(
            "POST", f"/api/m/session/ses_idle/upload/{uid2}?offset=0",
            token=api_token, raw=b"abc", headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(st, 404, raw)
        five = [uid2, uid_other, "a" * 24, "b" * 24, "c" * 24]
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token,
                            body={"text": "x", "uploads": five})
        self.assertEqual(st, 400, data)
        self.assertEqual(len(self.oc.calls), before)

    def test_mobile_chunked_photo_json_fallback(self):
        import base64 as _b64
        token, _ = self.server.auth.create_pair_token("json-chunks")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "json-chunks"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]
        old_uploads = self.server.uploads
        upload_dir = Path(self.tmp.name) / "uploads-json-test"
        self.server.uploads = UploadStore(upload_dir)
        self.addCleanup(setattr, self.server, "uploads", old_uploads)
        self.oc.calls.clear()

        png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 100 + b"tail"
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "json-fallback.png", "mime": "image/png", "size": len(png),
            "sha256": hashlib.sha256(png).hexdigest(),
        })
        self.assertEqual(st, 200, data)
        self.assertEqual(data["chunk_size"], 4 * 1024)
        uid = data["upload_id"]
        chunk_size = 512  # small JSON base64 chunks (the APK's fallback transport)
        offset = 0
        while offset < len(png):
            chunk = png[offset:offset + chunk_size]
            payload = {"offset": offset, "data": _b64.b64encode(chunk).decode("ascii")}
            # offset may come from the JSON body when the query parameter is omitted
            st, raw = self._raw_api("POST", f"/api/m/session/ses_active/upload/{uid}", token=api_token,
                                    raw=json.dumps(payload).encode("utf-8"),
                                    headers={"Content-Type": "application/json; charset=utf-8"})
            self.assertEqual(st, 200, raw)
            res = json.loads(raw)
            self.assertEqual(res["received"], offset + len(chunk))
            offset += len(chunk)
        st, data = self.api("POST", "/api/m/session/ses_active/send", token=api_token,
                            body={"text": "", "uploads": [uid]})
        self.assertEqual(st, 200, data)
        self.assertEqual(data, {"ok": True, "images": 1})
        sent = [c for c in self.oc.calls if c[0] == "send_prompt" and len(c) == 4]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][3], [{
            "uri": "data:image/png;base64," + _b64.b64encode(png).decode("ascii"),
            "name": "json-fallback.png",
        }])

        # Invalid JSON chunks are rejected without touching the upload.
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "bad.png", "mime": "image/png", "size": 100,
        })
        uid2 = data["upload_id"]
        st, raw = self._raw_api("POST", f"/api/m/session/ses_active/upload/{uid2}",
                                token=api_token,
                                raw=json.dumps({"offset": 0, "data": "!!!notbase64"}).encode("utf-8"),
                                headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400, raw)
        st, raw = self._raw_api("POST", f"/api/m/session/ses_active/upload/{uid2}?offset=0",
                                token=api_token,
                                raw=json.dumps({"offset": 0, "data": ""}).encode("utf-8"),
                                headers={"Content-Type": "application/json"})
        self.assertEqual(st, 400, raw)
        # Query offset has priority over the JSON body offset.
        good = _b64.b64encode(b"x" * 10).decode("ascii")
        st, raw = self._raw_api("POST", f"/api/m/session/ses_active/upload/{uid2}?offset=0",
                                token=api_token,
                                raw=json.dumps({"offset": 50, "data": good}).encode("utf-8"),
                                headers={"Content-Type": "application/json"})
        self.assertEqual(st, 200, raw)
        self.assertEqual(json.loads(raw)["received"], 10)

    def test_upload_raw_chunk_timeout_logs_partial_bytes(self):
        from pocket import web as web_module
        token, _ = self.server.auth.create_pair_token("raw-timeout")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "raw-timeout"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]
        old_uploads = self.server.uploads
        upload_dir = Path(self.tmp.name) / "uploads-timeout-test"
        self.server.uploads = UploadStore(upload_dir)
        self.addCleanup(setattr, self.server, "uploads", old_uploads)
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "slow.png", "mime": "image/png", "size": 4096,
        })
        uid = data["upload_id"]
        old_timeout = web_module.RAW_READ_TIMEOUT
        web_module.RAW_READ_TIMEOUT = 0.4
        self.addCleanup(setattr, web_module, "RAW_READ_TIMEOUT", old_timeout)
        stderr = io.StringIO()
        with mock.patch.object(sys, "stderr", stderr):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            try:
                head = (
                    f"POST /api/m/session/ses_active/upload/{uid}?offset=0 HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{self.port}\r\n"
                    f"Authorization: Bearer {api_token}\r\n"
                    "Content-Type: application/octet-stream\r\n"
                    "Content-Length: 4096\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                sock.sendall(head + b"\x89PNG" + b"x" * 96)
                resp = b""
                while True:
                    part = sock.recv(4096)
                    if not part:
                        break
                    resp += part
                    if b"chunk read timeout" in resp:
                        break
            finally:
                sock.close()
        self.assertTrue(resp.startswith(b"HTTP/1.0 408"), resp[:80])
        self.assertIn(b"chunk read timeout", resp)
        logs = stderr.getvalue()
        self.assertIn("raw read timeout: got=100/4096", logs)
        self.assertIn("after=0.", logs)
        # The timed-out chunk was not stored.
        self.assertEqual(self.server.uploads.status("ses_active", uid)["received"], 0)

    def test_upload_raw_chunk_expect_100_continue(self):
        token, _ = self.server.auth.create_pair_token("raw-expect")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "raw-expect"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]
        old_uploads = self.server.uploads
        upload_dir = Path(self.tmp.name) / "uploads-expect-test"
        self.server.uploads = UploadStore(upload_dir)
        self.addCleanup(setattr, self.server, "uploads", old_uploads)
        payload = b"\x89PNG\r\n\x1a\n" + b"z" * 56
        st, data = self.api("POST", "/api/m/session/ses_active/upload/init", token=api_token, body={
            "name": "expect.png", "mime": "image/png", "size": len(payload),
        })
        uid = data["upload_id"]
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
        try:
            head = (
                f"POST /api/m/session/ses_active/upload/{uid}?offset=0 HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                f"Authorization: Bearer {api_token}\r\n"
                "Content-Type: application/octet-stream\r\n"
                f"Content-Length: {len(payload)}\r\n"
                "Expect: 100-continue\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            sock.sendall(head)
            interim = sock.recv(1024)
            self.assertTrue(interim.startswith(b"HTTP/1.1 100 Continue"), interim)
            sock.sendall(payload)
            resp = b""
            while True:
                part = sock.recv(4096)
                if not part:
                    break
                resp += part
        finally:
            sock.close()
        self.assertTrue(resp.startswith(b"HTTP/1.0 200"), resp[:80])
        self.assertIn(f'"received": {len(payload)}'.encode("ascii"), resp)
        self.assertEqual(self.server.uploads.status("ses_active", uid)["complete"], True)

    def test_mobile_session_management(self):
        token, _ = self.server.auth.create_pair_token("apk-manage")
        st, data = self.api("POST", "/api/m/pair", body={"code": token, "name": "apk-manage"})
        self.assertEqual(st, 200, data)
        api_token = data["token"]

        managed = {
            "id": "ses_manage1",
            "title": "Управляемая сессия",
            "location": {"directory": "D:\\projects\\opencode-pocket"},
            "time": {"created": 1797506000000, "updated": 1797506000000},
            "model": {"id": "m"},
            "agent": "build",
        }
        self.oc.sessions.append(managed)
        try:
            # unauthenticated access is rejected
            st, data = self.api("POST", "/api/m/session/ses_manage1/pin", body={})
            self.assertEqual(st, 401)

            # fresh session: not pinned, not archived, listed in active view
            st, data = self.api("GET", "/api/m/sessions", token=api_token)
            self.assertEqual(st, 200, data)
            self.assertFalse(data["archive"])
            row = [s for s in data["sessions"] if s["id"] == "ses_manage1"][0]
            self.assertFalse(row["pinned"])
            self.assertFalse(row["archived"])

            # pin moves it to the top of the active list and persists in the store
            st, data = self.api("POST", "/api/m/session/ses_manage1/pin", token=api_token, body={})
            self.assertEqual(st, 200, data)
            self.assertTrue(data["pinned"])
            st, data = self.api("GET", "/api/m/sessions", token=api_token)
            self.assertEqual(st, 200)
            self.assertEqual(data["sessions"][0]["id"], "ses_manage1")
            self.assertTrue(data["sessions"][0]["pinned"])
            self.assertEqual(data["pinned"], 1)
            st, detail = self.api("GET", "/api/m/session/ses_manage1", token=api_token)
            self.assertTrue(detail["session"]["pinned"])
            fresh = Store(self.store.path)
            self.assertIn("ses_manage1", fresh.data["session_pins"])

            # unpin restores normal order
            st, data = self.api("POST", "/api/m/session/ses_manage1/unpin", token=api_token, body={})
            self.assertEqual(st, 200, data)
            self.assertFalse(data["pinned"])
            st, data = self.api("GET", "/api/m/sessions", token=api_token)
            self.assertNotEqual(data["sessions"][0]["id"], "ses_manage1")
            self.assertFalse([s for s in data["sessions"] if s["id"] == "ses_manage1"][0]["pinned"])

            # rename trims whitespace, rejects empty titles
            st, data = self.api("POST", "/api/m/session/ses_manage1/rename", token=api_token,
                                body={"title": "  Новое   имя  "})
            self.assertEqual(st, 200, data)
            self.assertEqual(data["title"], "Новое имя")
            self.assertIn(("update_session", "ses_manage1", {"title": "Новое имя"}), self.oc.calls)
            st, data = self.api("GET", "/api/m/session/ses_manage1", token=api_token)
            self.assertEqual(data["session"]["title"], "Новое имя")
            for bad in ({"title": ""}, {"title": "   "}, {}, {"title": ["x"]}):
                st, data = self.api("POST", "/api/m/session/ses_manage1/rename", token=api_token, body=bad)
                self.assertEqual(st, 400, (bad, data))
            st, data = self.api("POST", "/api/m/session/ses_manage1/rename", token=api_token,
                                body={"title": "я" * 250})
            self.assertEqual(st, 200, data)
            self.assertEqual(len(data["title"]), 200)

            # archive hides it from the active view and shows it in the archive view
            st, data = self.api("POST", "/api/m/session/ses_manage1/archive", token=api_token, body={})
            self.assertEqual(st, 200, data)
            self.assertTrue(data["archived"])
            self.assertIn(("update_session", "ses_manage1", {"archived": True}), self.oc.calls)
            st, data = self.api("GET", "/api/m/sessions", token=api_token)
            self.assertNotIn("ses_manage1", [s["id"] for s in data["sessions"]])
            st, data = self.api("GET", "/api/m/sessions?archived=1", token=api_token)
            self.assertEqual(st, 200)
            self.assertTrue(data["archive"])
            self.assertEqual([s["id"] for s in data["sessions"]], ["ses_manage1"])
            self.assertTrue(data["sessions"][0]["archived"])
            st, detail = self.api("GET", "/api/m/session/ses_manage1", token=api_token)
            self.assertTrue(detail["session"]["archived"])

            # restore brings it back to the active view
            st, data = self.api("POST", "/api/m/session/ses_manage1/restore", token=api_token, body={})
            self.assertEqual(st, 200, data)
            self.assertFalse(data["archived"])
            self.assertIn(("update_session", "ses_manage1", {"archived": False}), self.oc.calls)
            st, data = self.api("GET", "/api/m/sessions", token=api_token)
            self.assertIn("ses_manage1", [s["id"] for s in data["sessions"]])
            st, data = self.api("GET", "/api/m/sessions?archived=1", token=api_token)
            self.assertEqual(data["sessions"], [])

            # delete via POST /delete removes session and its pin
            self.api("POST", "/api/m/session/ses_manage1/pin", token=api_token, body={})
            st, data = self.api("POST", "/api/m/session/ses_manage1/delete", token=api_token, body={})
            self.assertEqual(st, 200, data)
            self.assertIn(("delete_session", "ses_manage1"), self.oc.calls)
            self.assertNotIn("ses_manage1", self.store.data["session_pins"])
            st, data = self.api("GET", "/api/m/session/ses_manage1", token=api_token)
            self.assertEqual(st, 404)

            # delete via HTTP DELETE, including clearing the pin
            self.oc.sessions.append({
                "id": "ses_manage1",
                "title": "Удаляемая сессия",
                "location": {"directory": "D:\\projects\\opencode-pocket"},
                "time": {"created": 1797506000000, "updated": 1797506000000},
            })
            st, data = self.api("POST", "/api/m/session/ses_manage1/pin", token=api_token, body={})
            self.assertEqual(st, 200)
            st, data = self.api("DELETE", "/api/m/session/ses_manage1", token=api_token)
            self.assertEqual(st, 200, data)
            self.assertIn(("delete_session", "ses_manage1"), self.oc.calls)
            self.assertNotIn("ses_manage1", self.store.data["session_pins"])
            st, data = self.api("POST", "/api/m/session/ses_manage1/delete", token=api_token, body={})
            self.assertEqual(st, 404)
            st, data = self.api("DELETE", "/api/m/session/ses_missing", token=api_token)
            self.assertEqual(st, 404)
            st, data = self.api("POST", "/api/m/session/bad.id/rename", token=api_token, body={"title": "x"})
            self.assertEqual(st, 404)
        finally:
            self.oc.sessions[:] = [s for s in self.oc.sessions if s["id"] != "ses_manage1"]
            with self.store._lock:
                self.store.refresh()
                self.store.data.get("session_pins", {}).pop("ses_manage1", None)
                self.store.save()

    def test_mobile_password_login_and_lockout(self):
        ip_a = {"CF-Connecting-IP": "198.51.100.20"}
        ip_b = {"CF-Connecting-IP": "198.51.100.21"}
        # wrong password -> 401
        st, data = self.api("POST", "/api/m/login", body={"password": "wrong", "name": "brick"}, headers=ip_a)
        self.assertEqual(st, 401)
        self.assertEqual(data["error"], "Неверный пароль.")
        # empty password -> 401
        st, data = self.api("POST", "/api/m/login", body={"password": "", "name": "brick"}, headers=ip_a)
        self.assertEqual(st, 401)
        # lockout after repeated failures from one IP (shared with web login limiter)
        for _ in range(4):
            st, _ = self.api("POST", "/api/m/login", body={"password": "bad"}, headers=ip_b)
            self.assertEqual(st, 401)
        st, data = self.api("POST", "/api/m/login", body={"password": "bad"}, headers=ip_b)
        self.assertEqual(st, 429)
        self.assertIn("Слишком много попыток", data["error"])
        st, data = self.api("POST", "/api/m/login", body={"password": self.PASSWORD}, headers=ip_b)
        self.assertEqual(st, 429)
        # another IP can still log in with the single correct password
        st, data = self.api("POST", "/api/m/login", body={"password": self.PASSWORD, "name": "brick"}, headers=ip_a)
        self.assertEqual(st, 200, data)
        token = data["token"]
        self.assertEqual(data["name"], "brick")
        st, me = self.api("GET", "/api/m/me", token=token)
        self.assertEqual(st, 200)
        self.assertEqual(me["name"], "brick")
        st, data = self.api("GET", "/api/m/sessions", token=token)
        self.assertEqual(st, 200)
        self.assertIn("sessions", data)
        # token from password login is a regular device session and can be revoked
        sessions = self.server.auth.list_sessions()
        self.assertTrue(any(s["name"] == "brick" for s in sessions))
        other = Store(self.store.path)
        Auth(other).revoke_all()
        st, _ = self.api("GET", "/api/m/sessions", token=token)
        self.assertEqual(st, 401)
        # wrong HTTP method
        st, _ = self.api("GET", "/api/m/login")
        self.assertEqual(st, 405)

    def test_cli_cross_process_pair_and_revoke(self):
        # Simulate the CLI process (`pair`, `revoke-all`) writing the same state file.
        other = Store(self.store.path)
        token, _ = Auth(other).create_pair_token("cli-phone")
        status, text, cookie, location = self.req("GET", "/auth/connect/" + token)
        self.assertEqual(status, 303, text[:300])
        self.assertEqual(location, "/")
        value = self._cookie_value(cookie)
        # revoke-all from another process must invalidate the session without restart
        other2 = Store(self.store.path)
        Auth(other2).revoke_all()
        status, _, _, location = self.req("GET", "/", cookie=value)
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")

    def test_logout_and_revoke_all(self):
        cookie = self.login(headers={"CF-Connecting-IP": "203.0.113.10"})
        status, text, _, _ = self.req("GET", "/devices", cookie=cookie)
        csrf = text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
        status, _, _, location = self.req("POST", "/logout", cookie=cookie, form={"csrf": csrf})
        self.assertEqual(status, 303)
        self.assertEqual(location, "/login")
        status, _, _, location = self.req("GET", "/", cookie=cookie)
        self.assertEqual(status, 303)


class OpenCodeClientTests(unittest.TestCase):
    def test_send_prompt_with_files(self):
        client = OpenCodeClient("http://127.0.0.1:1", timeout=0.01)
        files = [{"uri": "data:image/png;base64,AAAA", "name": "pixel.png"}]
        with mock.patch.object(client, "_request", return_value={"data": {"id": "msg_1"}}) as req:
            res = client.send_prompt("ses_1", "", files=files)
        req.assert_called_once_with("POST", "/api/session/ses_1/prompt",
                                    body={"text": "", "files": files})
        self.assertEqual(res, {"id": "msg_1"})

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.send_prompt("ses_1", "привет")
        req.assert_called_once_with("POST", "/api/session/ses_1/prompt", body={"text": "привет"})

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.send_prompt("ses_1", "привет", files=[])
        req.assert_called_once_with("POST", "/api/session/ses_1/prompt", body={"text": "привет"})

    def test_session_snapshot_collects_all_parts(self):
        class FakeClient(OpenCodeClient):
            def __init__(self):
                super().__init__("http://127.0.0.1:1", timeout=0.01)

            def _get_password(self, refresh=False):
                return "x"

            def get_session(self, sid):
                return {"id": sid, "title": "T"}

            def get_messages(self, sid, limit=12):
                return [{"id": "m1"}][:limit]

            def active_ids(self):
                return {"ses_1"}

            def list_permissions(self, sid):
                return [{"id": "p1"}]

            def list_forms(self, sid):
                return [{"id": "f1", "fields": []}]

        sess, messages, active, perms, forms = FakeClient().session_snapshot("ses_1", limit=5)
        self.assertEqual(sess["id"], "ses_1")
        self.assertEqual(messages, [{"id": "m1"}])
        self.assertIn("ses_1", active)
        self.assertEqual(perms[0]["id"], "p1")
        self.assertEqual(forms[0]["id"], "f1")

        class NoFormsClient(FakeClient):
            def list_forms(self, sid):
                raise OCError(404, "not found")

        sess, messages, active, perms, forms = NoFormsClient().session_snapshot("ses_1", limit=5)
        self.assertEqual(forms, [])

        class BrokenFormsClient(FakeClient):
            def list_forms(self, sid):
                raise OCError(500, "boom")

        with self.assertRaises(OCError):
            BrokenFormsClient().session_snapshot("ses_1", limit=5)

    def test_command_and_form_requests(self):
        client = OpenCodeClient("http://127.0.0.1:1", timeout=0.01)
        with mock.patch.object(client, "_request", return_value={"data": [
            {"name": "review", "description": "Review"},
            {"name": "  "},
            "junk",
            {"name": "deploy"},
        ]}) as req:
            cmds = client.list_commands("D:\\projects\\demo")
        req.assert_called_once_with("GET", "/api/command", query={"location[directory]": "D:\\projects\\demo"})
        self.assertEqual(cmds, [
            {"name": "review", "description": "Review"},
            {"name": "deploy", "description": ""},
        ])

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.run_command("ses_1", "deploy", "prod --now")
        req.assert_called_once_with("POST", "/api/session/ses_1/command",
                                    body={"name": "deploy", "text": "prod --now"})

        with mock.patch.object(client, "_request", return_value={"data": [{"id": "f1"}, "junk"]}) as req:
            forms = client.list_forms("ses_1")
        req.assert_called_once_with("GET", "/api/session/ses_1/form")
        self.assertEqual(forms, [{"id": "f1"}])

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.reply_form("ses_1", "form_1", {"choice": "a"})
        req.assert_called_once_with("POST", "/api/session/ses_1/form/form_1/reply",
                                    body={"answer": {"choice": "a"}})

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.cancel_form("ses_1", "form_1", "не сейчас")
        req.assert_called_once_with("DELETE", "/api/session/ses_1/form/form_1",
                                    query={"message": "не сейчас"})

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.cancel_form("ses_1", "form_1")
        req.assert_called_once_with("DELETE", "/api/session/ses_1/form/form_1", query=None)

        # Session and form IDs are URL-quoted in path segments.
        with mock.patch.object(client, "_request", return_value=None) as req:
            client.reply_form("ses/1", "form/1", {})
        req.assert_called_once_with("POST", "/api/session/ses%2F1/form/form%2F1/reply",
                                    body={"answer": {}})

    def test_session_management_requests(self):
        client = OpenCodeClient("http://127.0.0.1:28894", timeout=0.01)
        with mock.patch.object(client, "_request", return_value={"data": [{"id": "ses_1"}]}) as req:
            sessions = client.list_sessions(limit=30, archived=True)
        req.assert_called_once_with("GET", "/api/session",
                                    query={"limit": 30, "order": "desc", "search": None, "archived": "true"})
        self.assertEqual(sessions, [{"id": "ses_1"}])

        with mock.patch.object(client, "_request", return_value={"data": []}) as req:
            client.list_sessions(archived=False)
        req.assert_called_once_with("GET", "/api/session",
                                    query={"limit": 25, "order": "desc", "search": None, "archived": "false"})

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.update_session("ses_1", title="Новое имя", archived=True)
        req.assert_called_once_with("PATCH", "/api/session/ses_1",
                                    body={"title": "Новое имя", "archived": True})

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.update_session("ses/1", archived=False)
        req.assert_called_once_with("PATCH", "/api/session/ses%2F1", body={"archived": False})

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.update_session("ses_1")
        req.assert_not_called()

        with mock.patch.object(client, "_request", return_value=None) as req:
            client.delete_session("ses_1")
        req.assert_called_once_with("DELETE", "/api/session/ses_1")

    def test_timeout_error_is_friendly(self):
        client = OpenCodeClient("http://127.0.0.1:1", timeout=0.01)
        with mock.patch.object(client, "_get_password", return_value="x"), \
                mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            with self.assertRaises(OCError) as ctx:
                client.list_sessions()
        self.assertIn("не ответил вовремя", ctx.exception.message)


class TuiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state.json")
        self.auth = Auth(self.store)
        self._old_color = tui.STATE["color"]
        tui.use_color(False)

    def tearDown(self):
        tui.use_color(self._old_color)
        self.tmp.cleanup()

    def test_boxes_stay_aligned_with_colour_and_truncation(self):
        tui.use_color(True)
        colored = tui.box([
            "ok",
            tui.paint("я" * 500, "green"),
            "  " + "x" * 300,
        ], title="заголовок", footer=tui.paint("подвал", "dim")).splitlines()
        self.assertTrue(any("\033[" in line for line in colored))
        for line in colored:
            self.assertEqual(tui._visible_len(line), tui.width(), line)
        tui.use_color(False)
        plain = tui.box(["a" * 300], title="t", footer="f").splitlines()
        for line in plain:
            self.assertEqual(len(line), tui.width(), line)
        self.assertNotIn("\033[", "\n".join(plain))
        self.assertIn("…", plain[1])

    def test_new_password_prompt_retries_and_saves(self):
        answers = iter(["one", "two", "short", "short", "long-enough-1", "long-enough-1"])
        old_reader = tui._read_secret
        tui._read_secret = lambda prompt: next(answers)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertTrue(tui._prompt_new_password(self.auth, first_run=True))
        finally:
            tui._read_secret = old_reader
        self.assertTrue(self.auth.check_password("long-enough-1"))
        self.assertFalse(self.auth.check_password("short"))

    def test_new_password_prompt_handles_eof(self):
        old_reader = tui._read_secret

        def broken(prompt):
            raise EOFError

        tui._read_secret = broken
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertFalse(tui._prompt_new_password(self.auth, first_run=True))
        finally:
            tui._read_secret = old_reader
        self.assertFalse(self.auth.has_password)

    def test_menu_has_plugin_item_and_exit_last(self):
        self.assertIn("Плагин OpenCode (автозапуск)", tui.MENU_ITEMS)
        self.assertIn("Постоянный адрес (ngrok)", tui.MENU_ITEMS)
        self.assertEqual(tui.MENU_ITEMS[-1], "Выход")
        self.assertEqual(len(tui.MENU_ITEMS), 10)


class NgrokTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        self.env = mock.patch.dict(os.environ, {"POCKET_STATE_DIR": str(self.state)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_domain_normalization(self):
        self.assertEqual(ngrok.normalize_domain("https://AbC.ngrok-free.app/"), "abc.ngrok-free.app")
        self.assertEqual(ngrok.normalize_domain("xxxx.ngrok-free.app"), "xxxx.ngrok-free.app")
        self.assertEqual(ngrok.normalize_domain("http://foo.ngrok.app"), "foo.ngrok.app")
        self.assertEqual(ngrok.normalize_domain("localhost"), "")
        self.assertEqual(ngrok.normalize_domain("bad host.ngrok.app"), "")
        self.assertEqual(ngrok.normalize_domain(""), "")
        self.assertEqual(
            ngrok.normalize_domain("ngrok http 8080 --url https://Abc.ngrok-free.dev"),
            "abc.ngrok-free.dev",
        )

    def test_token_normalization(self):
        self.assertEqual(ngrok.normalize_token("  tok_1234567890  "), "tok_1234567890")
        self.assertEqual(ngrok.normalize_token('"tok_1234567890"'), "tok_1234567890")
        self.assertEqual(
            ngrok.normalize_token("ngrok config add-authtoken tok_1234567890"),
            "tok_1234567890",
        )
        self.assertEqual(ngrok.normalize_token("ngrok config add-authtoken"), "")
        self.assertEqual(ngrok.normalize_token(""), "")
        self.assertEqual(ngrok.normalize_token("short"), "")
        cfg = ngrok.normalize({"authtoken": "ngrok config add-authtoken tok_1234567890",
                               "domain": "abc.ngrok-free.dev"})
        self.assertEqual(cfg["authtoken"], "tok_1234567890")

    def test_config_roundtrip_and_private_files(self):
        self.assertFalse(ngrok.is_configured())
        cfg = ngrok.save_config({"authtoken": "tok_1234567890", "domain": "https://xxxx.ngrok-free.app/"})
        self.assertEqual(cfg["domain"], "xxxx.ngrok-free.app")
        self.assertEqual(cfg["public_url"], "https://xxxx.ngrok-free.app")
        loaded = ngrok.load_config()
        self.assertEqual(loaded, cfg)
        self.assertTrue((self.state / "ngrok.json").exists())
        agent = (self.state / "ngrok.yml").read_text(encoding="utf-8")
        self.assertIn('version: "3"', agent)
        self.assertIn("authtoken", agent)
        cmd = ngrok.ngrok_command(Path("ngrok.exe"), cfg, port=8765)
        self.assertIn("--url", cmd)
        self.assertIn("https://xxxx.ngrok-free.app", cmd)
        self.assertNotIn(cfg["authtoken"], cmd)  # токен не светится в аргументах процесса
        ngrok.clear_config()
        self.assertFalse(ngrok.is_configured())
        self.assertFalse((self.state / "ngrok.json").exists())
        self.assertFalse((self.state / "ngrok.yml").exists())

    def test_invalid_config_rejected(self):
        with self.assertRaises(ValueError):
            ngrok.save_config({"authtoken": "", "domain": "xxxx.ngrok-free.app"})
        with self.assertRaises(ValueError):
            ngrok.save_config({"authtoken": "tok_1234567890", "domain": "localhost"})

    def test_tunnel_dispatches_to_ngrok_when_configured(self):
        with mock.patch.object(ngrok, "is_configured", return_value=True), \
                mock.patch.object(ngrok, "run_tunnel", return_value=0) as run:
            self.assertEqual(tunnel.run_tunnel(port=8765), 0)
            run.assert_called_once()
            self.assertEqual(run.call_args.kwargs["port"], 8765)


class PluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config_dir = root / "opencode-config"
        self.config_dir.mkdir()
        self.state_dir = root / "state"
        self.env = mock.patch.dict(os.environ, {
            "OPENCODE_CONFIG_DIR": str(self.config_dir),
            "POCKET_STATE_DIR": str(self.state_dir),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_install_status_update_and_remove(self):
        state = plugin.status()
        self.assertFalse(state["installed"])
        self.assertTrue(state["config_exists"])
        changed, why = plugin.auto_install()
        self.assertTrue(changed)
        self.assertEqual(why, "installed")
        self.assertEqual(plugin.auto_install(), (False, "up_to_date"))

        state = plugin.status()
        self.assertTrue(state["installed"])
        self.assertTrue(state["up_to_date"])
        for path in plugin.target_paths().values():
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("__POCKET_", content)
            self.assertIn(str(plugin.repo_root()).replace("\\", "\\\\"), content)
            self.assertIn("_autostart", content)
        self.assertTrue(plugin.server_file().exists())
        self.assertEqual(plugin.server_file().parent, plugin.plugins_dir())
        self.assertEqual(plugin.tui_file().parent, plugin.plugin_dir())
        self.assertTrue(plugin.install()["up_to_date"])

        # Remove: disables auto-install until the user installs it explicitly.
        self.assertTrue(plugin.uninstall())
        state = plugin.status()
        self.assertFalse(state["installed"])
        self.assertTrue(state["disabled"])
        self.assertFalse(plugin.server_file().exists())
        self.assertFalse(plugin.tui_file().exists())
        self.assertEqual(plugin.auto_install(), (False, "disabled"))
        self.assertTrue(plugin.status()["disabled"])
        self.assertTrue(plugin.install()["up_to_date"])
        self.assertFalse(plugin.status()["disabled"])

    def test_auto_install_skips_when_opencode_config_missing(self):
        os.environ["OPENCODE_CONFIG_DIR"] = str(Path(self.tmp.name) / "missing")
        self.assertFalse(plugin.status()["config_exists"])
        self.assertEqual(plugin.auto_install(), (False, "no_opencode_config"))

    def test_autostart_does_not_create_password(self):
        with mock.patch.object(autostart, "ensure_started") as start:
            self.assertEqual(autostart.run_autostart(), 0)
            start.assert_not_called()
        status = autostart.last_status()
        self.assertIsNotNone(status)
        self.assertFalse(status["ok"])
        self.assertIn("пароль", status["message"])
        self.assertIn("пароль", autostart.log_tail(50))
        self.assertFalse((self.state_dir / "autostart.lock").exists())

    def test_autostart_reuses_running_services_and_respects_lock(self):
        with mock.patch.object(autostart, "fully_running", return_value=True), \
                mock.patch.object(autostart, "ensure_started") as start:
            self.assertEqual(autostart.run_autostart(), 0)
            start.assert_not_called()
        status = autostart.last_status()
        self.assertTrue(status["ok"])
        self.assertEqual(status["message"], "уже работает")

        lock = self.state_dir / "autostart.lock"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getpid()), encoding="utf-8")
        with mock.patch.object(autostart, "fully_running") as check, \
                mock.patch.object(autostart, "ensure_started") as start:
            self.assertEqual(autostart.run_autostart(), 0)
            check.assert_not_called()
            start.assert_not_called()
        self.assertTrue(lock.exists())
        self.assertIn("уже выполняется", autostart.log_tail(50))

    def test_autostart_starts_when_password_present(self):
        store = Store(self.state_dir / "state.json")
        Auth(store).set_password("long-enough-1")
        with mock.patch.object(autostart, "fully_running", return_value=False), \
                mock.patch.object(autostart, "ensure_started",
                                  return_value=(True, "https://example.trycloudflare.com", False)) as start:
            self.assertEqual(autostart.run_autostart(), 0)
            start.assert_called_once()
        status = autostart.last_status()
        self.assertTrue(status["ok"])
        self.assertEqual(status["url"], "https://example.trycloudflare.com")
        self.assertFalse((self.state_dir / "autostart.lock").exists())

    def test_autostart_failure_is_reported(self):
        store = Store(self.state_dir / "state.json")
        Auth(store).set_password("long-enough-1")
        with mock.patch.object(autostart, "fully_running", return_value=False), \
                mock.patch.object(autostart, "ensure_started", return_value=(False, "", False)):
            self.assertEqual(autostart.run_autostart(), 1)
        status = autostart.last_status()
        self.assertFalse(status["ok"])


if __name__ == "__main__":
    unittest.main()
