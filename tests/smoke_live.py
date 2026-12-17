"""Manual live smoke test against the real local OpenCode server.

Usage (from project root):
    python tests/smoke_live.py

It starts Pocket on an ephemeral localhost port with a temporary state dir,
logs in, reads pages, creates a temporary session (no prompt is sent, so no
model call is made) and deletes it afterwards.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pocket.oc import OpenCodeClient  # noqa: E402
from pocket.store import Store  # noqa: E402
from pocket.web import PocketServer  # noqa: E402

PASSWORD = "smoke-test-password-1"


def req(port, method, path, *, cookie=None, form=None):
    t0 = time.perf_counter()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {}
    body = None
    if form is not None:
        body = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if cookie:
        headers["Cookie"] = "op_session=" + cookie
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    ms = (time.perf_counter() - t0) * 1000
    set_cookie = resp.getheader("Set-Cookie")
    location = resp.getheader("Location")
    conn.close()
    return resp.status, raw.decode("utf-8", "replace"), set_cookie, location, ms, len(raw)


def req_json(port, method, path, *, token=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {}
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
        parsed = json.loads(raw) if raw else None
    except ValueError:
        parsed = raw
    return status, parsed


def main() -> int:
    tmp = tempfile.TemporaryDirectory()
    os.environ["POCKET_STATE_DIR"] = tmp.name
    store = Store(Path(tmp.name) / "state.json")
    oc = OpenCodeClient()
    server = PocketServer(("127.0.0.1", 0), store, oc, cookie_secure=False)
    server.auth.set_password(PASSWORD)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    created_ids: list[str] = []
    try:
        status, text, cookie, loc, ms, size = req(port, "POST", "/login", form={"password": PASSWORD})
        assert status == 303 and cookie, (status, text[:200])
        tok = cookie.split(";", 1)[0].split("=", 1)[1]
        print(f"login: {status} {ms:.0f} ms")

        status, text, _, _, ms, size = req(port, "GET", "/", cookie=tok)
        print(f"home: {status} {size} bytes {ms:.0f} ms")
        assert status == 200 and "Сессии" in text
        # pick first session link from the page
        import re
        links = re.findall(r'href="/s/([A-Za-z0-9_-]+)"', text)
        assert links, "no sessions found in page"
        sid = links[0]
        print("first session id prefix:", sid[:10] + "…")

        status, text, _, _, ms, size = req(port, "GET", f"/s/{sid}", cookie=tok)
        print(f"session: {status} {size} bytes {ms:.0f} ms")
        assert status == 200 and "Отправить" in text
        csrf = text.split('name="csrf" value="', 1)[1].split('"', 1)[0]

        status, text, _, _, ms, size = req(port, "GET", "/new", cookie=tok)
        print(f"new page: {status} {size} bytes {ms:.0f} ms")
        assert status == 200 and 'name="directory"' in text

        status, text, cookie2, loc, ms, size = req(port, "POST", "/new", cookie=tok, form={
            "csrf": csrf, "directory": "D:\\projects", "title": "Pocket smoke test (delete me)",
        })
        print(f"create: {status} -> {loc} {ms:.0f} ms")
        assert status == 303 and loc.startswith("/s/"), (status, text[:300])
        created_html = loc.split("/s/", 1)[1]
        created_ids.append(created_html)

        status, text, _, _, ms, size = req(port, "GET", "/s/" + created_html, cookie=tok)
        print(f"new session page: {status} {size} bytes {ms:.0f} ms")
        assert status == 200 and "Pocket smoke test" in text

        status, text, _, _, ms, size = req(port, "GET", "/devices", cookie=tok)
        print(f"devices: {status} {size} bytes {ms:.0f} ms")
        assert status == 200

        # ---- mobile JSON API used by the Android APK
        status, data = req_json(port, "GET", "/api/m/sessions")
        assert status == 401 and data["error"] == "unauthorized", (status, data)
        pair_token, _ = server.auth.create_pair_token("apk-smoke")
        status, data = req_json(port, "POST", "/api/m/pair", body={"code": pair_token, "name": "apk-smoke"})
        assert status == 200 and data.get("token"), (status, data)
        api_token = data["token"]
        status, data = req_json(port, "GET", "/api/m/sessions", token=api_token)
        assert status == 200 and data["sessions"], (status, data)
        print(f"mobile sessions: {len(data['sessions'])} active={data.get('active')}")
        status, data = req_json(port, "GET", "/api/m/session/" + sid, token=api_token)
        assert status == 200 and isinstance(data.get("items"), list), (status, str(data)[:300])
        print(f"mobile session detail: items={len(data['items'])} title={data['session']['title'][:40]!r} bytes={size if False else len(json.dumps(data, ensure_ascii=False))}")
        status, data = req_json(port, "GET", "/api/m/projects", token=api_token)
        assert status == 200 and data.get("directories"), (status, data)
        status, data = req_json(port, "POST", "/api/m/sessions", token=api_token, body={
            "directory": "D:\\projects", "title": "Pocket API smoke (delete me)",
        })
        assert status == 200 and data.get("id"), (status, data)
        created_ids.append(data["id"])
        status, data = req_json(port, "GET", "/api/m/session/" + data["id"], token=api_token)
        assert status == 200 and "Pocket API smoke" in data["session"]["title"]
        status, data = req_json(port, "GET", "/api/m/session/ses_does_not_exist", token=api_token)
        assert status == 404 and "error" in data

        print("LIVE SMOKE TEST OK")
        return 0
    finally:
        for cid in created_ids:
            try:
                oc.delete_session(cid)
                print("deleted temp session", cid[:10] + "…")
            except Exception as exc:
                print("WARN: failed to delete temp session:", exc)
        server.shutdown()
        server.server_close()
        tmp.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
