"""End-to-end UI tests for the OpenCode Pocket APK on Android 10.

Driven by uiautomator2 + the local mock Pocket server (tests/android/mock_pocket.py).
Screenshots are saved to %TEMP%/ui-tests/android by default (see conftest.py).
"""

import time


def test_login_validation_and_success(pair_app):
    app = pair_app

    # Empty server address.
    app.d(text="Войти").click()
    app.wait_text("Укажите адрес сервера Pocket.")
    app.shot("01_login_empty_server")

    # Server set, password empty.
    app.fill_pair(server=app.base_url)
    app.d(text="Войти").click()
    app.wait_text("Введите пароль Pocket.")

    # Wrong password -> server error is shown, button works again.
    app.fill_pair(password="wrong-pass")
    app.d(text="Войти").click()
    app.wait_text("Неверный пароль.", timeout=20)
    app.shot("01_login_wrong_password")
    assert app.mock.login_calls[-1]["password"] == "wrong-pass"
    assert app.d(text="Войти").exists

    # Correct password -> session list.
    app.fill_pair(password="test-pass")
    app.d(text="Войти").click()
    app.wait_text("Сессии OpenCode", timeout=30)
    app.wait_lists_loaded()
    app.wait_text("Сессий: 3 · выполняется: 1")
    app.wait_text("★ Закреплённая сессия")
    assert app.mock.login_calls[-1]["password"] == "test-pass"
    app.shot("01_sessions_list")


def test_pinned_order_and_long_press_menu(app):
    app.login()

    # Pinned session is above active and idle ones; archived sessions are hidden.
    assert app.top("★ Закреплённая сессия") < app.top("Активная сессия") < app.top("Старая сессия")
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

    app.d(text="Тёмная").click()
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
    app.d(text="Светлая").click()
    app.wait_text("Тёмная", timeout=20)
    app.wait_lists_loaded()
    app.shot("07_theme_back_light")


def test_update_check_reports_latest(app):
    app.login()
    # Let the automatic startup update check finish first.
    time.sleep(2.0)

    app.d(text="Обновить APK").click()
    app.wait_text(f"Установлена последняя версия: {app.mock.installed_version}", timeout=25)
    app.wait_text("Обновить APK")
    assert any(path == "/api/m/app/update" for _m, path, _x in app.mock.requests)
    app.shot("08_update_latest")


def test_update_check_finds_new_version(app):
    app.login()
    time.sleep(2.0)  # let the automatic startup check finish

    app.mock.latest_version = "9.9.9"
    app.d(text="Обновить APK").click()
    app.wait_text("Обновление приложения", timeout=25)
    app.wait_text_contains("Доступна версия 9.9.9")
    app.wait_text_contains(f"у вас {app.mock.installed_version}")
    app.shot("08_update_dialog")
    app.tap_button("Позже")
    app.wait_gone("Обновление приложения")


def test_open_session_and_create(app):
    app.login()

    # Open an existing session: chat items are rendered.
    app.wait_text("Активная сессия").click()
    app.wait_text("Привет, агент!", timeout=25)
    app.wait_text_contains("Готово. Проверяю тестовую среду.")
    app.shot("09_session_chat")

    app.d.press("back")
    app.wait_text("Сессии OpenCode")
    app.wait_lists_loaded()

    # New session: pick a project folder, session is created and opened.
    app.d(text="Новая").click()
    app.wait_text("Новая сессия: папка")
    app.wait_text("D:\\projects\\demo")
    app.shot("09_pick_project")
    app.d(text="D:\\projects\\demo").click()
    action = app.wait_action("create")
    assert action[0] == "create" and action[2] == "D:\\projects\\demo"
    app.wait_text("Новая сессия", timeout=25)
    app.wait_text("Привет, агент!")
    app.shot("09_new_session")

    app.d.press("back")
    app.wait_text("Сессии OpenCode")
    app.wait_text("Новая сессия")
