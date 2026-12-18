"""Self-tests for the mock Pocket server (no Android device required)."""

import base64
import hashlib
import json
import urllib.error
import urllib.request

import pytest

from mock_pocket import TOKEN, MockPocket


@pytest.fixture
def server():
    mock = MockPocket(host="127.0.0.1", port=0, password="test-pass").start()
    try:
        yield mock
    finally:
        mock.stop()


def call(base, method, path, body=None, token=TOKEN):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_login_requires_password(server):
    base = f"http://127.0.0.1:{server.port}"
    status, body = call(base, "POST", "/api/m/login", {"password": "nope"}, token=None)
    assert status == 401 and body["error"] == "Неверный пароль."
    status, body = call(base, "POST", "/api/m/login", {"password": "test-pass", "name": "phone"}, token=None)
    assert status == 200 and body["token"] == TOKEN
    assert server.login_calls[-1]["password"] == "test-pass"


def test_api_requires_token(server):
    base = f"http://127.0.0.1:{server.port}"
    status, _ = call(base, "GET", "/api/m/sessions", token=None)
    assert status == 401
    status, _ = call(base, "GET", "/api/m/sessions", token="wrong")
    assert status == 401


def test_sessions_pinned_first_and_archive_filter(server):
    base = f"http://127.0.0.1:{server.port}"
    status, body = call(base, "GET", "/api/m/sessions")
    assert status == 200
    ids = [s["id"] for s in body["sessions"]]
    assert ids == ["ses_pinned", "ses_active", "ses_idle"]
    assert body["active"] == 1 and body["pinned"] == 1 and body["archive"] is False
    assert all(s["archived"] is False for s in body["sessions"])

    status, body = call(base, "GET", "/api/m/sessions?archived=1")
    assert status == 200
    assert [s["id"] for s in body["sessions"]] == ["ses_archived", "ses_archived_two"]
    assert body["archive"] is True


def test_session_management_actions(server):
    base = f"http://127.0.0.1:{server.port}"

    status, body = call(base, "POST", "/api/m/session/ses_idle/pin", {})
    assert status == 200 and body["pinned"] is True
    _s, body = call(base, "GET", "/api/m/sessions")
    assert [s["id"] for s in body["sessions"]] == ["ses_pinned", "ses_idle", "ses_active"]

    status, body = call(base, "POST", "/api/m/session/ses_idle/unpin", {})
    assert status == 200 and body["pinned"] is False

    status, body = call(base, "POST", "/api/m/session/ses_idle/archive", {})
    assert status == 200 and body["archived"] is True
    _s, body = call(base, "GET", "/api/m/sessions")
    assert "ses_idle" not in [s["id"] for s in body["sessions"]]
    _s, arc = call(base, "GET", "/api/m/sessions?archived=1")
    assert "ses_idle" in [s["id"] for s in arc["sessions"]]

    status, body = call(base, "POST", "/api/m/session/ses_idle/restore", {})
    assert status == 200 and body["archived"] is False

    status, body = call(base, "POST", "/api/m/session/ses_idle/rename", {"title": "  Новое   имя  "})
    assert status == 200 and body["title"] == "Новое имя"
    status, body = call(base, "POST", "/api/m/session/ses_idle/rename", {"title": "   "})
    assert status == 400 and body["error"] == "Пустое название"

    status, body = call(base, "GET", "/api/m/session/ses_idle")
    assert status == 200 and body["session"]["title"] == "Новое имя"
    assert body["items"] and body["permissions"] == [] and body["forms"] == []
    status, body = call(base, "GET", "/api/m/session/ses_idle/commands")
    assert status == 200 and body["commands"]

    status, body = call(base, "DELETE", "/api/m/session/ses_idle")
    assert status == 200 and body["ok"] is True
    status, _ = call(base, "GET", "/api/m/session/ses_idle")
    assert status == 404
    assert [a[0] for a in server.actions] == ["pin", "unpin", "archive", "restore", "rename", "delete"]


def test_create_session_and_projects(server):
    base = f"http://127.0.0.1:{server.port}"
    status, body = call(base, "GET", "/api/m/projects")
    assert status == 200 and "D:\\projects\\demo" in body["directories"]

    status, body = call(base, "POST", "/api/m/sessions", {"directory": "D:\\projects\\demo"})
    assert status == 200 and body["id"].startswith("ses_new")
    created_id = body["id"]
    status, body = call(base, "POST", "/api/m/sessions", {"directory": ""})
    assert status == 400

    detail = call(base, "GET", f"/api/m/session/{created_id}")[1]
    assert detail["session"]["title"] == "Новая сессия"


def test_send_text_and_images(server):
    base = f"http://127.0.0.1:{server.port}"
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24
    png_b64 = base64.b64encode(png).decode("ascii")

    # Text only.
    status, body = call(base, "POST", "/api/m/session/ses_active/send", {"text": "  привет  "})
    assert status == 200 and body == {"ok": True, "images": 0}
    assert server.last_send == {"sid": "ses_active", "text": "привет", "images": []}
    assert server.find_action("send") == ("send", "ses_active", "привет", [])

    # Text + image: the mock records a sanitized summary and keeps raw bytes.
    status, body = call(base, "POST", "/api/m/session/ses_active/send", {
        "text": "что на фото?",
        "images": [{"name": "  C:\\Users\\me\\shot 1.PNG ", "mime": "IMAGE/PNG", "data": png_b64}],
    })
    assert status == 200 and body == {"ok": True, "images": 1}
    sent = server.last_send
    assert sent["text"] == "что на фото?"
    img = sent["images"][0]
    assert img["name"] == "shot 1.PNG" and img["mime"] == "image/png"
    assert img["bytes"] == len(png) and img["sha256"] == hashlib.sha256(png).hexdigest()
    assert base64.b64decode(img["base64"]) == png
    summary = [a for a in server.actions if a[0] == "send"][-1][3]
    assert summary == [{"name": "shot 1.PNG", "mime": "image/png", "bytes": len(png),
                        "sha256": hashlib.sha256(png).hexdigest()[:8]}]
    # The chat detail shows the new user message with the attachment counter.
    _s, detail = call(base, "GET", "/api/m/session/ses_active")
    last = detail["items"][-1]
    assert last["kind"] == "user" and last["text"] == "что на фото?\n[вложений: 1]"

    # Photo without text; image/jpg alias and fallback file name.
    jpeg = b"\xff\xd8\xff\xe0" + b"\x00" * 16
    status, body = call(base, "POST", "/api/m/session/ses_active/send", {
        "text": "", "images": [{"mime": "image/jpg", "data": base64.b64encode(jpeg).decode("ascii")}],
    })
    assert status == 200 and body["images"] == 1
    img = server.last_send["images"][0]
    assert img["name"] == "photo-1.jpg" and img["mime"] == "image/jpeg"
    assert base64.b64decode(img["base64"]) == jpeg


def test_send_rejects_bad_input(server):
    base = f"http://127.0.0.1:{server.port}"
    png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 4).decode("ascii")
    good = {"name": "a.png", "mime": "image/png", "data": png_b64}
    bad_cases = [
        {"text": "   "},
        {"text": "x", "images": "nope"},
        {"text": "x", "images": [123]},
        {"text": "x", "images": [good] * 5},
        {"text": "x", "images": [{**good, "mime": "image/svg+xml"}]},
        {"text": "x", "images": [{**good, "data": "!!!not-base64!!!"}]},
        {"text": "x", "images": [{**good, "data": ""}]},
        {"text": "x" * 20001, "images": [good]},
    ]
    for bad in bad_cases:
        status, body = call(base, "POST", "/api/m/session/ses_active/send", bad)
        assert status == 400, (bad, body)
        assert body.get("error")
    assert server.last_send is None
    assert server.find_action("send") is None

    status, _ = call(base, "POST", "/api/m/session/ses_missing/send", {"text": "x"})
    assert status == 404


def test_update_check_reports_installed_version_by_default(server):
    base = f"http://127.0.0.1:{server.port}"
    status, body = call(base, "GET", "/api/m/app/update")
    assert status == 200
    assert body["latest_version"] == "0.3.10"
    assert body["download"] == "/api/m/app/download"
    status, _ = call(base, "GET", "/api/m/app/download")
    assert status == 404

    server.latest_version = "9.9.9"
    status, body = call(base, "GET", "/api/m/app/update")
    assert status == 200 and body["latest_version"] == "9.9.9"


def test_chunked_upload_and_range_download(server):
    base = f"http://127.0.0.1:{server.port}"
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 300
    sha = hashlib.sha256(png).hexdigest()
    status, body = call(base, "POST", "/api/m/session/ses_active/upload/init", {
        "name": "chunked.png", "mime": "image/png", "size": len(png), "sha256": sha,
    })
    assert status == 200, body
    uid = body["upload_id"]
    assert body["chunk_size"] == 4096

    def post_chunk(offset, chunk):
        req = urllib.request.Request(
            f"{base}/api/m/session/ses_active/upload/{uid}?offset={offset}",
            data=chunk, method="POST",
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/octet-stream"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    offset = 0
    while offset < len(png):
        chunk = png[offset:offset + 4096]
        st, res = post_chunk(offset, chunk)
        assert st == 200 and res["received"] == offset + len(chunk)
        offset += len(chunk)
    status, body = call(base, "POST", "/api/m/session/ses_active/send", {"text": "chunked", "uploads": [uid]})
    assert status == 200 and body == {"ok": True, "images": 1}
    sent = server.last_send
    assert base64.b64decode(sent["images"][0]["base64"]) == png
    assert sent["images"][0]["name"] == "chunked.png"

    apk = b"PK\x03\x04" + bytes(range(256)) * 300
    server.latest_version = "9.9.9"
    server.apk_path = None
    server._apk_bytes = lambda: apk
    req = urllib.request.Request(
        f"{base}/api/m/app/download", headers={
            "Authorization": f"Bearer {TOKEN}", "Range": "bytes=100-199",
        },
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 206
        assert resp.read() == apk[100:200]
        assert resp.headers["Content-Range"] == f"bytes 100-199/{len(apk)}"
    server._apk_bytes = lambda: None


def test_chunked_upload_json_mode_and_rejections(server):
    base = f"http://127.0.0.1:{server.port}"
    png = b"\x89PNG\r\n\x1a\n" + b"q" * 5000
    status, body = call(base, "POST", "/api/m/session/ses_active/upload/init", {
        "name": "json.png", "mime": "image/png", "size": len(png),
        "sha256": hashlib.sha256(png).hexdigest(),
    })
    assert status == 200 and body["chunk_size"] == 4096
    uid = body["upload_id"]

    # Raw chunk larger than the configured limit gets 408; JSON base64 chunks pass.
    server.upload_fail_above_bytes = 1024
    req = urllib.request.Request(
        f"{base}/api/m/session/ses_active/upload/{uid}?offset=0", data=png[:2048], method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/octet-stream"},
    )
    try:
        urllib.request.urlopen(req, timeout=5)
        raise AssertionError("raw chunk should be rejected with 408")
    except urllib.error.HTTPError as exc:
        assert exc.code == 408

    def post_json(offset, chunk):
        payload = json.dumps({"offset": offset, "data": base64.b64encode(chunk).decode("ascii")}).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/api/m/session/ses_active/upload/{uid}?offset={offset}", data=payload, method="POST",
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json; charset=utf-8"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    offset = 0
    while offset < len(png):
        chunk = png[offset:offset + 1024]
        st, res = post_json(offset, chunk)
        assert st == 200 and res["received"] == offset + len(chunk)
        offset += len(chunk)
    status, body = call(base, "POST", "/api/m/session/ses_active/send", {"text": "", "uploads": [uid]})
    assert status == 200 and body == {"ok": True, "images": 1}
    assert base64.b64decode(server.last_send["images"][0]["base64"]) == png
    with server.lock:
        actions = list(server.actions)
    assert sum(1 for a in actions if a[0] == "upload_rejected") == 1
    json_chunks = [a for a in actions if a[0] == "upload_chunk_json"]
    assert len(json_chunks) == (len(png) + 1023) // 1024
    assert all(a[4] <= 1024 for a in json_chunks)

    # Every raw chunk can be rejected to force the JSON transport.
    server.upload_fail_above_bytes = 0
    server.upload_raw_reject = True
    status, body = call(base, "POST", "/api/m/session/ses_active/upload/init", {
        "name": "raw-reject.png", "mime": "image/png", "size": len(png),
    })
    uid2 = body["upload_id"]
    req = urllib.request.Request(
        f"{base}/api/m/session/ses_active/upload/{uid2}?offset=0", data=png[:1024], method="POST",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/octet-stream"},
    )
    try:
        urllib.request.urlopen(req, timeout=5)
        raise AssertionError("raw chunk should be rejected with 408")
    except urllib.error.HTTPError as exc:
        assert exc.code == 408
