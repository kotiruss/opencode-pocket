"""High-level helpers for driving the OpenCode Pocket APK in UI tests."""

import re
import time

from logging_util import get_logger, summarize_payload

log = get_logger("app")

PACKAGE = "com.opencode.pocket"
PAIR_ACTIVITY = f"{PACKAGE}/.PairActivity"

# UI strings from PairActivity / SessionsActivity / SessionActivity.
LOGIN_BUTTON = "Войти"
SESSIONS_HEADING = "Сессии OpenCode"
ARCHIVE_HEADING = "Архив"
ARCHIVE_BUTTON = "Архив"
BACK_TO_SESSIONS = "К сессиям"
NEW_BUTTON = "Новая"
REFRESH_BUTTON = "Обновить"
THEME_DARK = "Тёмная"
THEME_LIGHT = "Светлая"
UPDATE_BUTTON = "Обновить APK"
PHOTO_BUTTON = "Фото"
SEND_BUTTON = "Отправить"
MESSAGE_HINT = "Сообщение агенту…"


class AndroidApp:
    def __init__(self, d, adb_device, mock, base_url, shots_dir):
        self.d = d
        self.adb = adb_device
        self.mock = mock
        self.base_url = base_url
        self.shots_dir = shots_dir
        self.shots = []

    # ------------------------------------------------------------- lifecycle
    def shell(self, args):
        return self.adb.shell(args)

    def start_pair(self):
        out = self.adb.shell(["am", "start", "-W", "-n", PAIR_ACTIVITY])
        log.info("started %s: %s", PAIR_ACTIVITY, " ".join((out or "").split())[:300])
        self.wait_text(LOGIN_BUTTON, timeout=30)

    def launch(self):
        out = self.adb.shell(["am", "start", "-W", "-n", PAIR_ACTIVITY])
        log.info("launched app: %s", " ".join((out or "").split())[:300])

    def force_stop(self):
        self.adb.shell(["am", "force-stop", PACKAGE])
        log.info("force-stopped %s", PACKAGE)

    # ----------------------------------------------------------- screenshots
    def shot(self, name):
        path = self.shots_dir / f"{name}.png"
        img = self.d.screenshot()
        img.save(str(path))
        self.shots.append(str(path))
        log.info("screenshot saved: %s", path.name)
        return path

    def screen_texts(self):
        try:
            xml = self.d.dump_hierarchy()
        except Exception as exc:
            return f"<dump failed: {exc}>"
        return " | ".join(t for t in re.findall(r'text="([^"]*)"', xml) if t)

    # --------------------------------------------------------------- waiting
    def wait_text(self, text, timeout=20):
        started = time.time()
        deadline = started + timeout
        while time.time() < deadline:
            if self.d(text=text).exists:
                log.info("UI text %r found (%.2fs)", text, time.time() - started)
                return self.d(text=text)
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("UI text %r NOT found in %.1fs; screen: %s", text, timeout, screen[:1500])
        raise AssertionError(f"Text {text!r} not found in {timeout}s. On screen: {screen[:1500]}")

    def wait_text_contains(self, part, timeout=20):
        started = time.time()
        deadline = started + timeout
        while time.time() < deadline:
            if self.d(textContains=part).exists:
                log.info("UI text containing %r found (%.2fs)", part, time.time() - started)
                return self.d(textContains=part)
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("UI text containing %r NOT found in %.1fs; screen: %s", part, timeout, screen[:1500])
        raise AssertionError(
            f"Text containing {part!r} not found in {timeout}s. On screen: {screen[:1500]}")

    # AlertDialog buttons are rendered in ALL CAPS by the framework when the
    # dialog is created (e.g. "Отмена" -> "ОТМЕНА"), so button lookups are
    # case-insensitive.
    def button(self, label):
        return self.d(textMatches=f"(?i)^{re.escape(label)}$")

    def has_button(self, label):
        return self.d(text=label).exists or self.d(text=label.upper()).exists or self.button(label).exists

    def _button_object(self, label):
        if self.d(text=label).exists:
            return self.d(text=label)
        if self.d(text=label.upper()).exists:
            return self.d(text=label.upper())
        return self.button(label)

    def wait_button(self, label, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.has_button(label):
                log.info("UI button %r found", label)
                return self._button_object(label)
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("UI button %r NOT found in %.1fs; screen: %s", label, timeout, screen[:1500])
        raise AssertionError(
            f"Button {label!r} not found in {timeout}s. On screen: {screen[:1500]}")

    def tap_button(self, label):
        started = time.time()
        obj = self.wait_button(label)
        obj.click()
        log.info("TAP button %r (%.2fs)", label, time.time() - started)

    def tap_text(self, text, timeout=20):
        started = time.time()
        obj = self.wait_text(text, timeout=timeout)
        obj.click()
        log.info("TAP text %r (%.2fs)", text, time.time() - started)

    def tap_text_contains(self, part, timeout=20):
        started = time.time()
        obj = self.wait_text_contains(part, timeout=timeout)
        obj.click()
        log.info("TAP text containing %r (%.2fs)", part, time.time() - started)

    def wait_gone(self, text, timeout=20):
        started = time.time()
        deadline = started + timeout
        while time.time() < deadline:
            if not self.d(text=text).exists:
                log.info("UI text %r gone (%.2fs)", text, time.time() - started)
                return
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("UI text %r still present after %.1fs; screen: %s", text, timeout, screen[:1500])
        raise AssertionError(f"Text {text!r} is still on screen after {timeout}s")

    def tap_desc(self, desc, timeout=20):
        started = time.time()
        deadline = started + timeout
        while time.time() < deadline:
            obj = self.d(description=desc)
            if obj.exists:
                obj.click()
                log.info("TAP desc %r (%.2fs)", desc, time.time() - started)
                return
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("UI desc %r NOT found in %.1fs; screen: %s", desc, timeout, screen[:1500])
        raise AssertionError(f"Desc {desc!r} not found in {timeout}s. On screen: {screen[:1500]}")

    def tap_desc_contains(self, part, timeout=20):
        started = time.time()
        deadline = started + timeout
        while time.time() < deadline:
            obj = self.d(descriptionContains=part)
            if obj.exists:
                obj.click()
                log.info("TAP desc containing %r (%.2fs)", part, time.time() - started)
                return
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("UI desc containing %r NOT found in %.1fs; screen: %s", part, timeout, screen[:1500])
        raise AssertionError(
            f"Desc containing {part!r} not found in {timeout}s. On screen: {screen[:1500]}")

    def wait_gone_contains(self, part, timeout=20):
        started = time.time()
        deadline = started + timeout
        while time.time() < deadline:
            if not self.d(textContains=part).exists:
                log.info("UI text containing %r gone (%.2fs)", part, time.time() - started)
                return
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("UI text containing %r still present after %.1fs; screen: %s", part, timeout, screen[:1500])
        raise AssertionError(f"Text containing {part!r} is still on screen after {timeout}s")

    def wait_until(self, predicate, timeout=20, what="condition"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                value = predicate()
            except Exception:
                value = None
            if value:
                return value
            time.sleep(0.2)
        screen = self.screen_texts()
        log.error("condition %r not met in %.1fs; screen: %s", what, timeout, screen[:1500])
        raise AssertionError(f"Timed out after {timeout}s waiting for {what}")

    # ---------------------------------------------------------------- toast
    def reset_toast(self):
        try:
            self.d.toast.reset()
        except Exception:
            pass

    def wait_toast(self, expected=None, timeout=6):
        """Returns the captured toast text (or None if the agent does not expose toasts)."""
        msg = None
        try:
            msg = self.d.toast.get_message(wait_timeout=timeout)
        except Exception as exc:
            log.debug("toast capture failed: %s", exc)
            msg = None
        log.info("TOAST captured: %r", msg)
        if expected is not None and msg != expected:
            log.error("toast mismatch: expected %r got %r", expected, msg)
            raise AssertionError(f"Expected toast {expected!r}, got {msg!r}")
        return msg

    # ---------------------------------------------------------------- input
    def fill_pair(self, server=None, password=None):
        edits = self.d(className="android.widget.EditText")
        if server is not None:
            edits[0].set_text(server)
            log.info("input server = %r", server)
        if password is not None:
            edits[1].set_text(password)
            log.info("input password (len=%d)", len(password))

    def type_message(self, text):
        edit = self.d(className="android.widget.EditText")
        edit.set_text(text)
        log.info("input message = %r", text)

    def message_input_text(self):
        """Text of the message field; an empty EditText reports its hint as text."""
        raw = self.d(className="android.widget.EditText").get_text() or ""
        text = "" if raw == MESSAGE_HINT else raw
        log.debug("message input text = %r (raw=%r)", text, raw)
        return text

    # ---------------------------------------------------------------- login
    def login(self, password="test-pass"):
        log.info("login flow start (server=%s)", self.base_url)
        self.fill_pair(server=self.base_url, password=password)
        self.tap_text(LOGIN_BUTTON)
        self.wait_text(SESSIONS_HEADING, timeout=30)
        self.wait_lists_loaded()
        log.info("login flow complete")

    def wait_lists_loaded(self, timeout=20):
        self.wait_until(
            lambda: self.d(textContains="Сессий:").exists or self.d(textContains="В архиве:").exists
            or self.d(text="Архив пуст").exists,
            timeout=timeout,
            what="session list status",
        )

    # ------------------------------------------------------- session actions
    def long_press(self, title):
        obj = self.wait_text(title)
        obj.long_click(duration=0.9)
        log.info("LONG PRESS %r", title)
        self.wait_text("Открыть", timeout=10)

    def tap_menu(self, label):
        self.tap_text(label)

    def open_archive(self):
        self.tap_text(ARCHIVE_BUTTON)
        self.wait_text(BACK_TO_SESSIONS)
        self.wait_text(ARCHIVE_HEADING)
        log.info("archive view opened")

    def close_archive(self):
        self.tap_text(BACK_TO_SESSIONS)
        self.wait_text(SESSIONS_HEADING)
        log.info("archive view closed")

    def wait_action(self, name, timeout=20):
        started = time.time()
        action = self.wait_until(lambda: self.mock.find_action(name), timeout=timeout,
                                 what=f"API action {name}")
        log.info("API action %r observed (%.2fs): %s", name, time.time() - started,
                 summarize_payload(action, limit=600))
        return action

    def bounds(self, text):
        return self.wait_text(text).info["bounds"]

    def top(self, text):
        return self.bounds(text)["top"]
