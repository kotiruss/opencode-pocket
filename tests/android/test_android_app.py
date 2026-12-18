"""End-to-end UI tests for the OpenCode Pocket APK on Android 10.

Driven by uiautomator2 + the local mock Pocket server (tests/android/mock_pocket.py).
Every step is logged to %TEMP%/ui-tests/android/run.log (see conftest.py);
screenshots and failure dumps are saved next to it.
"""

import base64
import hashlib
import os
import random
import struct
import time
import zlib

from logging_util import get_logger, summarize_payload

log = get_logger("tests")


def _png(width, height, rows):
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 1))
            + chunk(b"IEND", b""))


def _make_png(width, height, rgb):
    """Tiny valid RGB PNG built with the standard library (no Pillow needed)."""
    rows = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    return _png(width, height, rows)


def _make_noisy_png(width, height, seed=7):
    """Large RGB PNG with random pixels (compresses badly, > 1.5 MB)."""
    rnd = random.Random(seed)
    rows = b"".join(b"\x00" + rnd.randbytes(width * 3) for _ in range(height))
    return _png(width, height, rows)


def _jpeg_size(data):
    """Width and height from the JPEG SOF marker."""
    assert data[:2] == b"\xff\xd8", "not a JPEG"
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            height = struct.unpack(">H", data[i + 5:i + 7])[0]
            width = struct.unpack(">H", data[i + 7:i + 9])[0]
            return width, height
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        seg_len = struct.unpack(">H", data[i + 2:i + 4])[0]
        i += 2 + seg_len
    raise AssertionError("JPEG SOF marker not found")


def test_login_validation_and_success(pair_app):
    app = pair_app

    # Empty server address.
    app.tap_text("Войти")
    app.wait_text("Укажите адрес сервера Pocket.")
    app.shot("01_login_empty_server")

    # Server set, password empty.
    app.fill_pair(server=app.base_url)
    app.tap_text("Войти")
    app.wait_text("Введите пароль Pocket.")

    # Wrong password -> server error is shown, button works again.
    app.fill_pair(password="wrong-pass")
    app.tap_text("Войти")
    app.wait_text("Неверный пароль.", timeout=20)
    app.shot("01_login_wrong_password")
    assert app.mock.login_calls[-1]["password"] == "wrong-pass"
    assert app.d(text="Войти").exists

    # Correct password -> session list.
    app.fill_pair(password="test-pass")
    app.tap_text("Войти")
    app.wait_text("Сессии OpenCode", timeout=30)
    app.wait_lists_loaded()
    app.wait_text("Сессий: 3 · выполняется: 1")
    app.wait_text("★ Закреплённая сессия")
    assert app.mock.login_calls[-1]["password"] == "test-pass"
    app.shot("01_sessions_list")
    log.info("login test finished: mock login calls=%d", len(app.mock.login_calls))


def test_pinned_order_and_long_press_menu(app):
    app.login()

    # Pinned session is above active and idle ones; archived sessions are hidden.
    top_pinned = app.top("★ Закреплённая сессия")
    top_active = app.top("Активная сессия")
    top_idle = app.top("Старая сессия")
    log.info("list order tops: pinned=%s active=%s idle=%s", top_pinned, top_active, top_idle)
    assert top_pinned < top_active < top_idle
    assert not app.d(text="Архивная сессия").exists

    # Long-press an unpinned session: full action menu.
    app.long_press("Старая сессия")
    for label in ("Открыть", "Закрепить сверху", "В архив", "Переименовать",
                  "Скопировать ID", "Удалить"):
        assert app.d(text=label).exists, f"menu item {label!r} is missing"
    assert app.has_button("Отмена"), "cancel button is missing"
    app.shot("02_session_menu")
    app.tap_button("Отмена")
    app.wait_gone("Закрепить сверху")

    # Long-press a pinned session: "Открепить" instead of "Закрепить сверху".
    app.long_press("★ Закреплённая сессия")
    app.wait_text("Открепить")
    assert not app.d(text="Закрепить сверху").exists
    app.shot("02_pinned_session_menu")
    app.tap_button("Отмена")
    app.wait_gone("Открепить")


def test_pin_and_unpin(app):
    app.login()

    app.long_press("Старая сессия")
    app.tap_menu("Закрепить сверху")
    action = app.wait_action("pin")
    assert action == ("pin", "ses_idle")

    app.wait_text("★ Старая сессия")
    # Pinned group is above unpinned ones, stable order inside the group.
    assert app.top("★ Закреплённая сессия") < app.top("★ Старая сессия") < app.top("Активная сессия")
    assert app.mock.session("ses_idle")["pinned"] is True
    app.shot("03_after_pin")

    app.long_press("★ Старая сессия")
    app.wait_text("Открепить")
    app.tap_menu("Открепить")
    action = app.wait_action("unpin")
    assert action == ("unpin", "ses_idle")

    app.wait_gone("★ Старая сессия")
    app.wait_text("Старая сессия")
    assert app.top("★ Закреплённая сессия") < app.top("Активная сессия") < app.top("Старая сессия")
    assert app.mock.session("ses_idle")["pinned"] is False
    app.shot("03_after_unpin")


def test_archive_view_and_restore(app):
    app.login()

    app.open_archive()
    app.wait_text("В архиве: 2")
    app.wait_text("Архивная сессия")
    app.wait_text("Вторая архивная")
    assert not app.d(text="Активная сессия").exists
    assert not app.d(text="Новая").exists
    app.shot("04_archive_view")

    # In archive view the menu offers "Вернуть из архива" (no pin/archive items).
    app.long_press("Архивная сессия")
    app.wait_text("Вернуть из архива")
    assert not app.d(text="Закрепить сверху").exists
    assert not app.d(text="В архив").exists
    app.shot("04_archive_menu")
    app.tap_menu("Вернуть из архива")
    action = app.wait_action("restore")
    assert action == ("restore", "ses_archived")

    app.wait_gone("Архивная сессия")
    app.wait_text("В архиве: 1")
    app.shot("04_after_restore")

    # Back to active sessions: the restored session is listed again (3 + 1 = 4).
    app.close_archive()
    app.wait_text("Сессий: 4 · выполняется: 1")
    app.wait_text("Архивная сессия")
    assert app.mock.session("ses_archived")["archived"] is False
    app.shot("04_after_restore_main")

    # Archive a session from the main list (4 - 1 = 3).
    app.long_press("Старая сессия")
    app.tap_menu("В архив")
    action = app.wait_action("archive")
    assert action == ("archive", "ses_idle")
    app.wait_gone("Старая сессия")
    app.wait_text("Сессий: 3 · выполняется: 1")
    assert app.mock.session("ses_idle")["archived"] is True
    app.shot("04_after_archive")


def test_rename_and_copy_id(app):
    app.login()

    # Empty title is rejected: dialog closes, toast is shown, nothing renamed.
    app.long_press("Старая сессия")
    app.tap_menu("Переименовать")
    app.wait_text("Переименовать сессию")
    app.wait_button("Сохранить")
    edit = app.d(className="android.widget.EditText")
    assert edit.get_text() == "Старая сессия"
    app.shot("05_rename_dialog")
    edit.set_text("")
    app.reset_toast()
    app.tap_button("Сохранить")
    msg = app.wait_toast()
    assert msg == "Название не может быть пустым", msg
    app.wait_gone("Переименовать сессию")
    assert app.mock.find_action("rename") is None
    app.wait_text("Старая сессия")

    # Valid rename.
    app.long_press("Старая сессия")
    app.tap_menu("Переименовать")
    app.wait_text("Переименовать сессию")
    edit = app.d(className="android.widget.EditText")
    edit.set_text("Новое имя сессии")
    log.info("rename input set to %r", edit.get_text())
    app.wait_until(lambda: edit.get_text() == "Новое имя сессии", timeout=5,
                   what="rename input to contain the new title")
    app.shot("05_rename_dialog_filled")
    app.reset_toast()
    app.tap_button("Сохранить")
    action = app.wait_action("rename")
    assert action == ("rename", "ses_idle", "Новое имя сессии")
    msg = app.wait_toast()
    assert msg == "Сессия переименована", msg
    app.wait_gone("Переименовать сессию")
    app.wait_gone("Старая сессия")
    app.wait_text("Новое имя сессии")
    assert app.mock.session("ses_idle")["title"] == "Новое имя сессии"
    app.shot("05_renamed")

    # Copy ID -> toast with the session id, menu closes.
    app.long_press("Новое имя сессии")
    app.reset_toast()
    app.tap_menu("Скопировать ID")
    msg = app.wait_toast()
    assert msg == "ID скопирован: ses_idle", msg
    app.wait_gone("Скопировать ID")
    app.wait_text("Новое имя сессии")


def test_delete_session(app):
    app.login()

    # Cancel first: nothing is deleted.
    app.long_press("Активная сессия")
    app.tap_menu("Удалить")
    app.wait_text("Удалить сессию?")
    app.wait_text_contains("будут удалены без возможности восстановления")
    app.shot("06_delete_confirm")
    app.tap_button("Отмена")
    app.wait_gone("Удалить сессию?")
    assert app.mock.find_action("delete") is None
    app.wait_text("Активная сессия")

    # Confirm deletion.
    app.long_press("Старая сессия")
    app.tap_menu("Удалить")
    app.wait_text("Удалить сессию?")
    app.wait_text_contains("«Старая сессия»")
    app.reset_toast()
    app.tap_button("Удалить")
    action = app.wait_action("delete")
    assert action == ("delete", "ses_idle")
    msg = app.wait_toast()
    assert msg == "Сессия удалена", msg
    app.wait_text("Сессий: 2 · выполняется: 1")
    app.wait_gone("Старая сессия")
    assert app.mock.session("ses_idle") is None
    app.shot("06_after_delete")


def test_theme_toggle_persists(app):
    app.login()

    # Starts light: the button offers switching to dark.
    app.wait_text("Тёмная")
    app.shot("07_theme_light")

    app.tap_text("Тёмная")
    app.wait_text("Светлая", timeout=20)
    app.wait_text("Сессии OpenCode")
    app.wait_lists_loaded()
    app.shot("07_theme_dark")

    # Restart: the token is remembered and the dark theme is kept.
    app.force_stop()
    app.launch()
    app.wait_text("Сессии OpenCode", timeout=30)
    app.wait_lists_loaded()
    app.wait_text("Светлая")
    app.shot("07_theme_dark_after_restart")

    # Back to light.
    app.tap_text("Светлая")
    app.wait_text("Тёмная", timeout=20)
    app.wait_lists_loaded()
    app.shot("07_theme_back_light")


def test_update_check_reports_latest(app):
    app.login()
    # Let the automatic startup update check finish first.
    time.sleep(2.0)
    log.info("mock requests so far: %s", summarize_payload(
        [p for _m, p, _x in app.mock.requests], limit=600))

    app.tap_text("Обновить APK")
    app.wait_text(f"Установлена последняя версия: {app.mock.installed_version}", timeout=25)
    app.wait_text("Обновить APK")
    assert any(path == "/api/m/app/update" for _m, path, _x in app.mock.requests)
    app.shot("08_update_latest")


def test_update_check_finds_new_version(app):
    app.login()
    time.sleep(2.0)  # let the automatic startup check finish

    app.mock.latest_version = "9.9.9"
    log.info("mock latest_version switched to 9.9.9")
    app.tap_text("Обновить APK")
    app.wait_text("Обновление приложения", timeout=25)
    app.wait_text_contains("Доступна версия 9.9.9")
    app.wait_text_contains(f"у вас {app.mock.installed_version}")
    app.shot("08_update_dialog")
    app.tap_button("Позже")
    app.wait_gone("Обновление приложения")


def _mock_count(app, path):
    return sum(1 for _method, req_path, _extra in app.mock.requests if req_path == path)


def _sessions_log(app):
    return app.shell(["logcat", "-d", "-s", "PocketSessions:V"])


def _api_log(app):
    return app.shell(["logcat", "-d", "-s", "PocketApi:V"])


def test_update_check_retries_after_failure(app):
    """A failed manual update check shows a 5 s countdown and retries by itself."""
    app.login()
    time.sleep(2.0)  # let the automatic startup check finish
    # ApiClient repeats GET requests 3 times on 5xx, so exhaust all 3 before the UI-level retry.
    app.mock.update_fail_remaining = 3
    log.info("mock update check failures armed (3 failures, one manual check)")
    app.tap_text("Обновить APK")
    app.wait_text_contains("Не удалось проверить обновления", timeout=15)
    app.wait_text_contains("Повторная попытка через", timeout=10)
    assert app.has_button("Отменить"), "cancel button must be visible during the 5 s countdown"
    app.shot("12_update_retry_countdown")
    app.wait_text(f"Установлена последняя версия: {app.mock.installed_version}", timeout=20)
    logs = _sessions_log(app)
    assert "update retry scheduled (stage=check, attempt=1, delayMs=5000)" in logs
    assert "update retry started (stage=check, attempt=1)" in logs
    assert "update retry succeeded (stage=check, attempts=1)" in logs
    assert _mock_count(app, "/api/m/app/update") >= 3
    app.wait_text("Обновить APK")
    app.shot("12_update_retry_succeeded")


def test_update_check_retry_can_be_cancelled(app):
    """Cancelling during the 5 s countdown stops all further retries."""
    app.login()
    time.sleep(2.0)
    app.mock.update_fail_remaining = -1
    log.info("mock update check failures armed (infinite)")
    app.tap_text("Обновить APK")
    app.wait_text_contains("Повторная попытка через", timeout=15)
    assert app.has_button("Отменить"), "cancel button must be visible during the 5 s countdown"
    app.tap_button("Отменить")
    app.wait_text("Попытки обновления отменены", timeout=5)
    app.wait_gone_contains("Повторная попытка через", timeout=5)
    logs = _sessions_log(app)
    assert "update retry cancelled (stage=check, remainingSec=" in logs
    assert "reason=user" in logs
    assert app.d(text="Обновить APK").exists
    count_after_cancel = _mock_count(app, "/api/m/app/update")
    time.sleep(6.0)
    assert _mock_count(app, "/api/m/app/update") == count_after_cancel, \
        "cancelled update retry must not run again"
    app.shot("12_update_retry_cancelled")


def test_update_download_retries_and_can_be_cancelled(app):
    """A failed APK download retries every 5 s until cancelled."""
    app.login()
    time.sleep(2.0)
    app.mock.latest_version = "9.9.9"
    log.info("mock latest_version switched to 9.9.9 (download has no APK and fails)")
    app.tap_text("Обновить APK")
    app.wait_text_contains("Доступна версия 9.9.9", timeout=25)
    app.tap_button("Обновить")
    app.wait_text_contains("Не удалось скачать обновление", timeout=25)
    app.wait_text_contains("Повторная попытка через", timeout=10)
    assert app.has_button("Отменить"), "cancel button must be visible during the 5 s countdown"
    app.shot("12_update_download_retry_countdown")
    app.wait_until(lambda: _mock_count(app, "/api/m/app/download") >= 2, timeout=15,
                   what="automatic retry of the APK download")
    app.wait_text_contains("Повторная попытка через", timeout=10)
    logs = _sessions_log(app)
    assert "update retry scheduled (stage=download, attempt=1, delayMs=5000)" in logs
    assert "update retry started (stage=download, attempt=1)" in logs
    app.tap_button("Отменить")
    app.wait_text("Попытки обновления отменены", timeout=5)
    app.wait_gone_contains("Повторная попытка через", timeout=5)
    logs = _sessions_log(app)
    assert "update retry cancelled (stage=download, remainingSec=" in logs
    assert "reason=user" in logs
    downloads_after_cancel = _mock_count(app, "/api/m/app/download")
    time.sleep(6.0)
    assert _mock_count(app, "/api/m/app/download") == downloads_after_cancel, \
        "cancelled download retry must not run again"
    app.shot("12_update_download_retry_cancelled")


def test_update_download_uses_range_chunks(app, installed_apk):
    """The APK is downloaded in small Range chunks from the server cache path."""
    app.login()
    time.sleep(2.0)
    apk_path = installed_apk["path"]
    apk_size = os.path.getsize(apk_path)
    app.mock.latest_version = "9.9.9"
    app.mock.apk_path = apk_path  # valid APK, but version is not newer -> verify fails after download
    log.info("mock serves %s as 9.9.9 (%d bytes)", apk_path, apk_size)
    app.tap_text("Обновить APK")
    app.wait_text_contains("Доступна версия 9.9.9", timeout=25)
    app.tap_button("Обновить")
    app.wait_text_contains("Не удалось скачать обновление", timeout=30)
    app.wait_text_contains("Скачанная версия не новее установленной.", timeout=5)
    app.shot("13_update_downloaded_but_old_version")

    with app.mock.lock:
        reqs = list(app.mock.download_requests)
    log.info("download range requests: %s", summarize_payload(reqs, limit=1000))
    assert len(reqs) >= 3, f"expected several Range chunks for {apk_size} bytes, got {reqs}"
    assert all(r["status"] == 206 for r in reqs), f"all chunks must use 206: {reqs}"
    assert sum(r["bytes"] for r in reqs) == apk_size, "chunks must add up to the whole APK"
    assert reqs[0]["range"] == "bytes=0-32767", reqs[0]
    assert reqs[1]["range"].startswith("bytes=32768-"), reqs[1]
    logs = _api_log(app)
    assert "chunk 1 offset=0 status=206" in logs
    assert "downloaded " + str(apk_size) + " bytes" in logs
    app.tap_button("Отменить")
    app.wait_text("Попытки обновления отменены", timeout=5)


def test_update_download_can_be_cancelled_while_hanging(app, installed_apk):
    """The download dialog has a working Cancel button even if the server stalls."""
    app.login()
    time.sleep(2.0)
    app.mock.latest_version = "9.9.9"
    app.mock.apk_path = installed_apk["path"]
    app.mock.download_hang = True
    app.tap_text("Обновить APK")
    app.wait_text_contains("Доступна версия 9.9.9", timeout=25)
    app.tap_button("Обновить")
    app.wait_text_contains("Скачивание обновления 9.9.9", timeout=15)
    app.wait_until(lambda: _mock_count(app, "/api/m/app/download") >= 1, timeout=15,
                   what="hanging download request")
    app.wait_button("Отмена", timeout=5)
    app.shot("13_update_downloading_cancel_button")
    app.tap_button("Отмена")
    app.wait_text("Скачивание обновления отменено", timeout=10)
    app.wait_gone("Обновление приложения", timeout=5)
    assert app.has_button("Обновить APK")
    requests_after_cancel = _mock_count(app, "/api/m/app/download")
    app.mock.download_hang = False
    time.sleep(2.5)
    assert _mock_count(app, "/api/m/app/download") == requests_after_cancel, \
        "cancelled download must not be retried automatically"
    assert not app.d(textContains="Повторная попытка через").exists
    logs = _sessions_log(app) + _api_log(app)
    assert "update download cancel requested" in logs
    app.shot("13_update_download_cancelled")


def test_open_session_and_create(app):
    app.login()

    # Open an existing session: chat items are rendered.
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)
    app.wait_text_contains("Готово. Проверяю тестовую среду.")
    app.shot("09_session_chat")

    app.d.press("back")
    log.info("pressed back")
    app.wait_text("Сессии OpenCode")
    app.wait_lists_loaded()

    # New session: pick a project folder, session is created and opened.
    app.tap_text("Новая")
    app.wait_text("Новая сессия: папка")
    app.wait_text("D:\\projects\\demo")
    app.shot("09_pick_project")
    app.tap_text("D:\\projects\\demo")
    action = app.wait_action("create")
    assert action[0] == "create" and action[2] == "D:\\projects\\demo"
    app.wait_text("Новая сессия", timeout=25)
    app.wait_text("Привет, агент!")
    app.shot("09_new_session")

    app.d.press("back")
    log.info("pressed back")
    app.wait_text("Сессии OpenCode")
    app.wait_text("Новая сессия")


def _pick_from_downloads(app, name="pocket_photo_test"):
    """Walks the system DocumentsUI picker: Show roots -> Downloads -> file.

    Files in the picker grid have no text, only a content-desc like
    "pocket_photo_test.png, 180 B, 6:19 PM".
    """
    app.tap_desc("Show roots", timeout=30)
    app.wait_text("Open from", timeout=10)
    time.sleep(0.4)
    app.tap_text("Downloads", timeout=15)
    # Sometimes (seen on the Android 10 emulator under load) the root switches
    # to Downloads but the navigation drawer stays open. A tap on the scrim
    # to the right of the drawer closes it; grid item taps would hit the drawer.
    if app.d(text="Open from").exists:
        log.info("picker drawer still open after choosing Downloads; tapping scrim")
        app.d.click(444, 700)
    app.wait_until(lambda: not app.d(text="Open from").exists, timeout=10,
                   what="picker drawer to close after choosing Downloads")
    for attempt in range(1, 4):
        app.tap_desc_contains(name, timeout=30)
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not app.d(description="Show roots").exists:
                log.info("system picker returned after attempt %d", attempt)
                return
            time.sleep(0.2)
        log.warning("picker still open after tap attempt %d; screen: %s",
                    attempt, app.screen_texts()[:800])
    raise AssertionError(f"System picker did not return after selecting {name!r}")


def test_send_photo_from_gallery(app):
    """Attach a gallery image, send it with text and then photo-only."""
    png = _make_png(96, 64, (220, 60, 40))
    remote = "/sdcard/Download/pocket_photo_test.png"
    local = app.shots_dir / "pocket_photo_test.png"
    local.write_bytes(png)
    app.adb.shell(["mkdir", "-p", "/sdcard/Download"])
    app.adb.shell(["rm", "-f", "/sdcard/Pictures/pocket_photo_test.png"])
    app.adb.push(str(local), remote)
    scan = app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote,
    ])
    log.info("pushed test photo %s (%d bytes, sha256=%s); scan: %s",
             remote, len(png), hashlib.sha256(png).hexdigest()[:12], " ".join((scan or "").split())[:200])
    time.sleep(1.5)

    app.login()
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)
    app.shot("10_session_before_photo")

    # "Фото" opens a small chooser; cancel closes it without changes.
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    assert app.d(text="Выбрать из галереи").exists
    assert app.d(text="Сделать фото").exists
    app.shot("10_photo_menu")
    app.tap_button("Отмена")
    app.wait_gone("Прикрепить фото")

    # Pick the pushed image through the system picker (DocumentsUI).
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    log.info("waiting for system picker with %s", remote)
    _pick_from_downloads(app)
    app.wait_text_contains("Фото: 1", timeout=30)
    app.wait_text_contains("pocket_photo_test.png", timeout=15)
    log.info("screen after picking: %s", app.screen_texts()[:600])
    app.shot("10_photo_attached")

    app.type_message("Что на этом фото?")
    app.shot("10_photo_ready_to_send")
    app.tap_text("Отправить")
    action = app.wait_action("send")
    log.info("send action recorded: %s", summarize_payload(action, limit=800))
    assert action[1] == "ses_active"
    assert action[2] == "Что на этом фото?"
    assert action[3][0]["name"] == "pocket_photo_test.png"
    assert action[3][0]["mime"] == "image/png"
    assert action[3][0]["bytes"] == len(png)
    assert action[3][0]["sha256"] == hashlib.sha256(png).hexdigest()[:8]
    sent = app.mock.last_send
    assert sent["sid"] == "ses_active" and sent["text"] == "Что на этом фото?"
    assert len(sent["images"]) == 1
    img = sent["images"][0]
    assert img["name"] == "pocket_photo_test.png" and img["mime"] == "image/png"
    assert base64.b64decode(img["base64"]) == png
    app.wait_gone_contains("Фото: 1")
    app.wait_until(lambda: app.message_input_text() == "", timeout=10,
                   what="message input to be cleared after send")
    app.wait_text_contains("[вложений: 1]", timeout=15)
    app.shot("10_photo_sent")

    # Device logcat proves the app's own logging works for the whole pipeline.
    lines = app.shell(["logcat", "-d", "-v", "time", "-s", "PocketSession:V", "PocketApi:V"])
    tail = "\n".join(lines.splitlines()[-25:])
    log.info("app logcat after photo send:\n%s", tail)
    assert "image kept original bytes=" in lines
    assert "image ready name=pocket_photo_test.png mime=image/png" in lines
    assert "send sid=ses_active text_len=17 images=1 [pocket_photo_test.png image/png" in lines
    assert "POST /api/m/session/ses_active/send -> 200" in lines
    assert "send ok sid=ses_active text_len=17 images=1" in lines

    # Attach again, remove it with "Убрать", attach again and send photo without text.
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app)
    app.wait_text_contains("Фото: 1", timeout=30)
    app.tap_text("Убрать")
    app.wait_gone_contains("Фото: 1")
    log.info("attachment removed; screen: %s", app.screen_texts()[:500])

    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app)
    app.wait_text_contains("Фото: 1", timeout=30)
    before = len([a for a in app.mock.actions if a[0] == "send"])
    app.tap_text("Отправить")
    app.wait_until(lambda: len([a for a in app.mock.actions if a[0] == "send"]) > before,
                   timeout=20, what="second send action")
    second = app.mock.last_send
    log.info("second send: text=%r images=%d", second["text"], len(second["images"]))
    assert second["text"] == ""
    assert len(second["images"]) == 1
    assert base64.b64decode(second["images"][0]["base64"]) == png
    app.wait_gone_contains("Фото: 1")
    app.wait_until(lambda: app.message_input_text() == "", timeout=10,
                   what="message input to stay empty")
    app.wait_text_contains("Что на этом фото?", timeout=15)
    app.shot("10_photo_only_sent")


def test_send_large_photo_is_compressed(app):
    """A big noisy PNG is downsampled to <= 1600 px and sent as JPEG."""
    png = _make_noisy_png(1800, 1200)
    log.info("generated large test PNG: %d bytes", len(png))
    assert len(png) > 3 * 1024 * 1024, "noisy PNG should exceed the 1.5 MB keep-as-is limit"
    remote = "/sdcard/Download/pocket_big_photo.png"
    local = app.shots_dir / "pocket_big_photo.png"
    local.write_bytes(png)
    app.adb.shell(["mkdir", "-p", "/sdcard/Download"])
    app.adb.shell(["rm", "-f", remote])
    app.adb.push(str(local), remote)
    scan = app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote,
    ])
    log.info("pushed large photo %s (%d bytes); scan: %s", remote, len(png),
             " ".join((scan or "").split())[:200])
    time.sleep(2.0)

    app.login()
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)

    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app, "pocket_big_photo")
    app.wait_text_contains("Фото: 1", timeout=90)
    app.wait_text_contains("pocket_big_photo.jpg", timeout=15)
    app.shot("11_large_photo_attached")

    app.tap_text("Отправить")
    app.wait_action("send", timeout=120)
    sent = app.mock.last_send
    assert sent["text"] == "" and len(sent["images"]) == 1
    img = sent["images"][0]
    raw = base64.b64decode(img["base64"])
    log.info("large photo received by mock: name=%s mime=%s bytes=%d (original %d bytes)",
             img["name"], img["mime"], len(raw), len(png))
    assert img["name"] == "pocket_big_photo.jpg"
    assert img["mime"] == "image/jpeg"
    assert raw[:2] == b"\xff\xd8"
    width, height = _jpeg_size(raw)
    log.info("compressed JPEG dimensions: %dx%d", width, height)
    assert max(width, height) <= 1600
    assert max(width, height) >= 800
    assert abs((width / height) - 1.5) < 0.05
    assert len(raw) <= 2.5 * 1024 * 1024
    assert len(raw) < len(png) // 2

    lines = app.shell(["logcat", "-d", "-v", "time", "-s", "PocketSession:V", "PocketApi:V"])
    tail = "\n".join(lines.splitlines()[-20:])
    log.info("app logcat after large photo send:\n%s", tail)
    assert "image converted size=" in lines
    assert "image ready name=pocket_big_photo.jpg mime=image/jpeg" in lines
    assert "send ok sid=ses_active text_len=0 images=1" in lines
    app.wait_gone_contains("Фото: 1", timeout=15)
    app.wait_text_contains("[вложений: 1]", timeout=15)
    app.shot("11_large_photo_sent")


def test_photo_upload_retries_failed_chunk(app):
    """A multi-chunk photo survives transient 503 errors on individual chunks."""
    png = _make_noisy_png(600, 400, seed=11)
    log.info("generated multi-chunk test PNG: %d bytes", len(png))
    assert len(png) > 64 * 1024, "photo must need more than one 64 KB chunk"
    assert len(png) <= 1536 * 1024, "photo should be kept as original PNG"
    remote = "/sdcard/Download/pocket_retry_photo.png"
    local = app.shots_dir / "pocket_retry_photo.png"
    local.write_bytes(png)
    app.adb.shell(["mkdir", "-p", "/sdcard/Download"])
    app.adb.shell(["rm", "-f", remote])
    app.adb.push(str(local), remote)
    scan = app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote,
    ])
    log.info("pushed multi-chunk photo %s (%d bytes, sha256=%s); scan: %s",
             remote, len(png), hashlib.sha256(png).hexdigest()[:12], " ".join((scan or "").split())[:200])
    time.sleep(1.5)

    app.login()
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app, "pocket_retry_photo")
    app.wait_text_contains("Фото: 1", timeout=30)

    app.mock.upload_fail_remaining = 2
    log.info("armed 2 transient chunk upload failures")
    app.tap_text("Отправить")
    app.wait_action("send", timeout=60)
    sent = app.mock.last_send
    assert sent["sid"] == "ses_active" and sent["text"] == ""
    assert len(sent["images"]) == 1
    img = sent["images"][0]
    assert img["name"] == "pocket_retry_photo.png" and img["mime"] == "image/png"
    assert img["bytes"] == len(png)
    assert base64.b64decode(img["base64"]) == png
    assert img["sha256"] == hashlib.sha256(png).hexdigest()

    with app.mock.lock:
        fails = [a for a in app.mock.actions if a[0] == "upload_fail"]
        chunks = [a for a in app.mock.actions if a[0] == "upload_chunk"]
    expected_chunks = (len(png) + 4095) // 4096
    log.info("chunk upload stats: failures=%d successful_chunks=%d expected_chunks=%d",
             len(fails), len(chunks), expected_chunks)
    assert len(fails) == 2
    assert len(chunks) == expected_chunks
    logs = app.shell(["logcat", "-d", "-v", "time", "-s", "PocketSession:V", "PocketApi:V"])
    assert "failed: HTTP 503" in logs and "retrying" in logs
    assert "photo uploaded sid=ses_active index=1/1 name=pocket_retry_photo.png" in logs
    assert "send ok sid=ses_active text_len=0 images=1" in logs
    app.wait_text_contains("[вложений: 1]", timeout=20)
    app.wait_gone_contains("Фото: 1", timeout=15)
    app.shot("11_photo_chunk_retry_sent")


def test_photo_upload_shrinks_chunks_on_raw_timeout(app):
    """A 408 makes the APK shrink raw chunks (4 KB -> 2 KB) and remember the size."""
    png = _make_noisy_png(320, 240, seed=13)
    log.info("generated shrink-test PNG: %d bytes", len(png))
    assert len(png) > 3 * 4096, "photo must need several 4 KB chunks"
    remote = "/sdcard/Download/pocket_shrink_photo.png"
    local = app.shots_dir / "pocket_shrink_photo.png"
    local.write_bytes(png)
    app.adb.shell(["mkdir", "-p", "/sdcard/Download"])
    app.adb.shell(["rm", "-f", remote])
    app.adb.push(str(local), remote)
    scan = app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote,
    ])
    log.info("pushed shrink-test photo %s (%d bytes); scan: %s", remote, len(png),
             " ".join((scan or "").split())[:200])
    time.sleep(1.5)

    app.login()
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app, "pocket_shrink_photo")
    app.wait_text_contains("Фото: 1", timeout=30)

    # Raw 4 KB bodies "time out" (408); 2 KB bodies pass.
    app.mock.upload_fail_above_bytes = 2048
    log.info("armed raw timeout for chunks larger than 2048 bytes")
    app.tap_text("Отправить")
    app.wait_action("send", timeout=60)
    sent = app.mock.last_send
    assert sent["text"] == "" and len(sent["images"]) == 1
    img = sent["images"][0]
    assert img["name"] == "pocket_shrink_photo.png"
    assert img["bytes"] == len(png) and base64.b64decode(img["base64"]) == png
    with app.mock.lock:
        rejected = [a for a in app.mock.actions if a[0] == "upload_rejected"]
        chunks = [a for a in app.mock.actions if a[0] == "upload_chunk"]
    log.info("shrink stats: rejected=%s chunks=%d max_chunk=%d",
             [r[4] for r in rejected], len(chunks), max(c[4] for c in chunks))
    assert len(rejected) == 1 and rejected[0][4] == 4096
    assert chunks and max(c[4] for c in chunks) <= 2048
    assert sum(c[4] for c in chunks) == len(png)
    logs = app.shell(["logcat", "-d", "-v", "time", "-s", "PocketSession:V", "PocketApi:V"])
    assert "shrinking chunk to 2048 bytes" in logs
    assert "photo uploaded sid=ses_active index=1/1 name=pocket_shrink_photo.png" in logs
    assert "chunk_size=2048 json=false" in logs
    app.wait_text_contains("[вложений: 1]", timeout=20)
    app.wait_gone_contains("Фото: 1", timeout=15)
    app.shot("11_photo_shrunk_sent")

    # The learned chunk size is reused for the next photo (no new 4 KB attempts).
    small = _make_png(64, 48, (90, 160, 80))
    remote2 = "/sdcard/Download/pocket_shrink_small.png"
    local2 = app.shots_dir / "pocket_shrink_small.png"
    local2.write_bytes(small)
    app.adb.shell(["rm", "-f", remote2])
    app.adb.push(str(local2), remote2)
    app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote2,
    ])
    time.sleep(1.5)
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app, "pocket_shrink_small")
    app.wait_text_contains("Фото: 1", timeout=30)
    before_rejected = len(rejected)
    app.tap_text("Отправить")
    app.wait_until(lambda: app.mock.find_action("send") is not None and app.mock.last_send is not sent,
                   timeout=40, what="second photo sent")
    with app.mock.lock:
        rejected2 = [a for a in app.mock.actions if a[0] == "upload_rejected"]
    assert len(rejected2) == before_rejected, "remembered 2 KB chunk size must not trigger 4 KB probes"
    app.wait_until(lambda: app.screen_texts().count("[вложений: 1]") >= 2, timeout=20,
                   what="two photo messages in the session")
    logs2 = app.shell(["logcat", "-d", "-v", "time", "-s", "PocketSession:V", "PocketApi:V"])
    assert "name=pocket_shrink_small.png bytes=174 chunks=1 chunk_size=2048 json=false" in logs2
    app.shot("11_photo_shrink_remembered")


def test_photo_upload_falls_back_to_json_chunks(app):
    """If every raw binary chunk gets 408, the APK switches to small JSON base64 chunks."""
    png = _make_noisy_png(160, 120, seed=17)
    log.info("generated JSON-fallback test PNG: %d bytes", len(png))
    assert len(png) > 2 * 1024, "photo must need several chunks"
    remote = "/sdcard/Download/pocket_json_photo.png"
    local = app.shots_dir / "pocket_json_photo.png"
    local.write_bytes(png)
    app.adb.shell(["mkdir", "-p", "/sdcard/Download"])
    app.adb.shell(["rm", "-f", remote])
    app.adb.push(str(local), remote)
    scan = app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote,
    ])
    log.info("pushed JSON-fallback photo %s (%d bytes); scan: %s", remote, len(png),
             " ".join((scan or "").split())[:200])
    time.sleep(1.5)

    app.login()
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app, "pocket_json_photo")
    app.wait_text_contains("Фото: 1", timeout=30)

    app.mock.upload_raw_reject = True
    log.info("armed 408 for every raw binary chunk")
    app.tap_text("Отправить")
    app.wait_action("send", timeout=60)
    sent = app.mock.last_send
    assert sent["text"] == "" and len(sent["images"]) == 1
    img = sent["images"][0]
    assert img["name"] == "pocket_json_photo.png"
    assert img["bytes"] == len(png) and base64.b64decode(img["base64"]) == png
    with app.mock.lock:
        rejected = [a for a in app.mock.actions if a[0] == "upload_rejected"]
        json_chunks = [a for a in app.mock.actions if a[0] == "upload_chunk_json"]
        raw_chunks = [a for a in app.mock.actions if a[0] == "upload_chunk"]
    log.info("json fallback stats: raw_rejected=%d raw_chunks=%d json_chunks=%d json_sum=%d",
             len(rejected), len(raw_chunks), len(json_chunks), sum(c[4] for c in json_chunks))
    assert len(raw_chunks) == 0
    assert [r[4] for r in rejected] == [4096, 2048, 1024]
    assert json_chunks and max(c[4] for c in json_chunks) <= 1024
    assert sum(c[4] for c in json_chunks) == len(png)
    logs = app.shell(["logcat", "-d", "-v", "time", "-s", "PocketSession:V", "PocketApi:V"])
    assert "switching to JSON base64 chunks" in logs
    assert "photo uploaded sid=ses_active index=1/1 name=pocket_json_photo.png" in logs
    assert "chunk_size=1024 json=true" in logs
    app.wait_text_contains("[вложений: 1]", timeout=20)
    app.wait_gone_contains("Фото: 1", timeout=15)
    app.shot("11_photo_json_fallback_sent")


def test_stop_works_while_photo_chunk_is_hung(app):
    """Stop cancels a hung chunk upload, polling continues and retry succeeds."""
    png = _make_png(64, 48, (200, 120, 30))
    remote = "/sdcard/Download/pocket_chunk_hang.png"
    local = app.shots_dir / "pocket_chunk_hang.png"
    local.write_bytes(png)
    app.adb.shell(["mkdir", "-p", "/sdcard/Download"])
    app.adb.shell(["rm", "-f", remote])
    app.adb.push(str(local), remote)
    scan = app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote,
    ])
    log.info("pushed chunk-hang test photo %s (%d bytes); scan: %s",
             remote, len(png), " ".join((scan or "").split())[:200])
    time.sleep(1.5)

    app.login()
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app, "pocket_chunk_hang")
    app.wait_text_contains("Фото: 1", timeout=30)

    app.mock.upload_chunk_hang = True
    app.tap_text("Отправить")
    app.wait_text_contains("Отправка фото…", timeout=15)
    app.wait_until(lambda: app.mock.find_action("upload_chunk_hang") is not None,
                   timeout=15, what="hung chunk upload received by mock")
    app.shot("12_upload_chunk_hung")

    def session_gets():
        return len([r for r in app.mock.requests
                    if r[0] == "GET" and r[1] == "/api/m/session/ses_active"])

    polls_at_hang = session_gets()
    app.wait_until(lambda: session_gets() > polls_at_hang, timeout=10,
                   what="polling to continue while chunk upload is hung")
    log.info("polling continued while chunk hung: GET session requests %d -> %d",
             polls_at_hang, session_gets())

    app.tap_text("Стоп")
    app.wait_until(lambda: app.mock.find_action("interrupt") is not None,
                   timeout=10, what="interrupt action while chunk is hung")
    app.wait_text_contains("Выполнение остановлено", timeout=10)
    app.wait_text("Отправить", timeout=10)
    with app.mock.lock:
        assert not any(a[0] == "send" for a in app.mock.actions), \
            "cancelled chunk upload must not reach /send"
    app.mock.upload_chunk_hang = False
    time.sleep(0.8)
    app.tap_text("Отправить")
    app.wait_action("send", timeout=25)
    sent = app.mock.last_send
    assert sent["text"] == "" and len(sent["images"]) == 1
    assert base64.b64decode(sent["images"][0]["base64"]) == png
    app.wait_text_contains("[вложений: 1]", timeout=15)
    app.wait_gone_contains("Фото: 1", timeout=15)
    app.shot("12_retry_after_chunk_stop")


def test_stop_works_while_photo_send_is_hung(app):
    """A hung photo upload must not freeze polling or the Stop button."""
    png = _make_png(64, 48, (30, 120, 200))
    remote = "/sdcard/Download/pocket_hang_test.png"
    local = app.shots_dir / "pocket_hang_test.png"
    local.write_bytes(png)
    app.adb.shell(["mkdir", "-p", "/sdcard/Download"])
    app.adb.shell(["rm", "-f", remote])
    app.adb.push(str(local), remote)
    scan = app.adb.shell([
        "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
        "-d", "file://" + remote,
    ])
    log.info("pushed hang test photo %s (%d bytes); scan: %s",
             remote, len(png), " ".join((scan or "").split())[:200])
    time.sleep(1.5)

    app.login()
    app.tap_text("Активная сессия")
    app.wait_text("Привет, агент!", timeout=25)
    app.tap_text("Фото")
    app.wait_text("Прикрепить фото")
    app.tap_text("Выбрать из галереи")
    _pick_from_downloads(app, "pocket_hang_test")
    app.wait_text_contains("Фото: 1", timeout=30)

    app.mock.send_hang = True
    app.tap_text("Отправить")
    app.wait_text_contains("Отправка фото…", timeout=15)
    app.wait_until(lambda: app.mock.find_action("send_hang") is not None,
                   timeout=15, what="hung send received by mock")
    app.shot("12_send_hung")

    def session_gets():
        return len([r for r in app.mock.requests
                    if r[0] == "GET" and r[1] == "/api/m/session/ses_active"])

    polls_at_hang = session_gets()
    app.wait_until(lambda: session_gets() > polls_at_hang, timeout=10,
                   what="polling to continue while send is hung")
    log.info("polling continued while send hung: GET session requests %d -> %d",
             polls_at_hang, session_gets())

    # Stop must reach the server and unblock the UI, not queue behind the hung send.
    app.tap_text("Стоп")
    app.wait_until(lambda: app.mock.find_action("interrupt") is not None,
                   timeout=10, what="interrupt action while send is hung")
    interrupt = app.mock.find_action("interrupt")
    log.info("interrupt action recorded while send still hung: %s", interrupt)
    assert interrupt[1] == "ses_active"
    app.wait_text_contains("Выполнение остановлено", timeout=10)
    app.wait_text("Отправить", timeout=10)
    app.shot("12_stop_after_hung_send")

    # User can send again after cancelling the stuck upload.
    app.mock.send_hang = False
    app.tap_text("Отправить")
    app.wait_action("send", timeout=20)
    app.wait_text_contains("[вложений: 1]", timeout=15)
    app.wait_gone_contains("Фото: 1", timeout=15)
    app.shot("12_retry_after_stop")


def _row_center_y(app, title):
    b = app.bounds(title)
    return (b["top"] + b["bottom"]) // 2


def _sample_rows(app, ys, count=12, pause=0.08):
    """Reads row background pixels from lossless screenshots (no files saved).

    The row background is sampled to the right of the text, near the row edge,
    so neither the title nor the meta line covers that pixel.
    """
    pixels = {name: [] for name in ys}
    for _ in range(count):
        # adbutils uses the binary-safe `adb shell screencap -p` transport;
        # uiautomator2's /screenshot/0 endpoint is unreliable on this emulator.
        img = app.adb.screenshot(error_ok=False)
        if img.mode != "RGB":
            img = img.convert("RGB")
        x = img.width - 20
        for name, y in ys.items():
            pixels[name].append(img.getpixel((x, y))[:3])
        time.sleep(pause)
    return pixels


def _rgb_range(colors):
    return [max(c[i] for c in colors) - min(c[i] for c in colors) for i in range(3)]


def test_active_session_highlight_static_without_animations(app):
    """With system animations off the active row keeps a calm static highlight."""
    app.login()
    app.wait_text("Активная сессия")
    app.wait_text("Старая сессия")
    app.wait_until(
        lambda: "active highlight static: animations disabled (active=1)"
        in app.shell(["logcat", "-d", "-s", "PocketSessions:V"]),
        timeout=10, what="static active highlight log")
    ys = {"active": _row_center_y(app, "Активная сессия"),
          "idle": _row_center_y(app, "Старая сессия")}
    samples = _sample_rows(app, ys, count=4, pause=0.5)
    active = samples["active"]
    idle = samples["idle"]
    log.info("active row pixels (static): %s", active)
    log.info("idle row pixels (static): %s", idle)
    # Active row is tinted blue (blue clearly above red) and steady; idle row is plain background.
    assert max(_rgb_range(active)) <= 2, active
    assert max(_rgb_range(idle)) <= 2, idle
    assert all(c[2] - c[0] >= 15 for c in active), active
    assert all(c[2] - c[0] <= 3 for c in idle), idle
    lines = app.shell(["logcat", "-d", "-s", "PocketSessions:V"])
    assert "active highlight pulse started" not in lines


def test_active_session_highlight_pulses(app):
    """With animations on the active row gently breathes; idle rows stay static."""
    app.shell(["settings", "put", "global", "animator_duration_scale", "1.0"])
    try:
        # Fresh process so ValueAnimator picks up the changed system setting.
        app.force_stop()
        app.launch()
        app.wait_text("Войти", timeout=30)
        app.login()
        app.wait_text("Активная сессия")
        app.wait_text("Старая сессия")
        app.wait_until(
            lambda: "active highlight pulse started (active=1"
            in app.shell(["logcat", "-d", "-s", "PocketSessions:V"]),
            timeout=10, what="active highlight pulse to start")
        ys = {"active": _row_center_y(app, "Активная сессия"),
              "idle": _row_center_y(app, "Старая сессия")}
        samples = _sample_rows(app, ys, count=14, pause=0.05)
        active = samples["active"]
        idle = samples["idle"]
        active_range = _rgb_range(active)
        idle_range = _rgb_range(idle)
        log.info("active row pixels (pulse): %s; range=%s", active, active_range)
        log.info("idle row pixels (pulse): %s; range=%s", idle, idle_range)
        assert max(active_range) >= 12, active
        assert max(idle_range) <= 2, idle
        assert all(c[2] > c[0] for c in active), active
        assert all(c[2] - c[0] <= 3 for c in idle), idle

        # The pulse stops when the list goes to background and restarts on return.
        app.tap_text("Активная сессия")
        app.wait_text("Привет, агент!", timeout=25)
        app.wait_until(
            lambda: "active highlight pulse stopped (active=1, resumed=false)"
            in app.shell(["logcat", "-d", "-s", "PocketSessions:V"]),
            timeout=5, what="pulse to stop when the list is paused")
        app.d.press("back")
        app.wait_text("Сессии OpenCode")
        app.wait_until(
            lambda: app.shell(["logcat", "-d", "-s", "PocketSessions:V"]).count(
                "active highlight pulse started") >= 2,
            timeout=10, what="pulse to restart on return")
    finally:
        app.shell(["settings", "put", "global", "animator_duration_scale", "0"])
