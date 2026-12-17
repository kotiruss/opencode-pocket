"""High-level helpers for driving the OpenCode Pocket APK in UI tests."""

import re
import time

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
        self.adb.shell(["am", "start", "-W", "-n", PAIR_ACTIVITY])
        self.wait_text(LOGIN_BUTTON, timeout=30)

    def launch(self):
        self.adb.shell(["am", "start", "-W", "-n", PAIR_ACTIVITY])

    def force_stop(self):
        self.adb.shell(["am", "force-stop", PACKAGE])

    # ----------------------------------------------------------- screenshots
    def shot(self, name):
        path = self.shots_dir / f"{name}.png"
        img = self.d.screenshot()
        img.save(str(path))
        self.shots.append(str(path))
        return path

    # --------------------------------------------------------------- waiting
    def wait_text(self, text, timeout=20):
        deadline = time.time() + timeout
        last = ""
        while time.time() < deadline:
            obj = self.d(text=text)
            if obj.exists:
                return obj
            time.sleep(0.2)
        last = self._hierarchy_text()
        raise AssertionError(f"Text {text!r} not found in {timeout}s. On screen: {last[:1500]}")

    def wait_text_contains(self, part, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            obj = self.d(textContains=part)
            if obj.exists:
                return obj
            time.sleep(0.2)
        raise AssertionError(
            f"Text containing {part!r} not found in {timeout}s. On screen: {self._hierarchy_text()[:1500]}")

    # AlertDialog buttons are rendered in ALL CAPS by the framework when the
    # dialog is created (e.g. "Отмена" -> "ОТМЕНА"), so button lookups are
    # case-insensitive.
    def button(self, label):
        return self.d(textMatches=f"(?i)^{re.escape(label)}$")

    def has_button(self, label):
        return self.d(text=label).exists or self.d(text=label.upper()).exists or self.button(label).exists

    def wait_button(self, label, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.has_button(label):
                return self.button(label) if self.button(label).exists else (
                    self.d(text=label.upper()) if self.d(text=label.upper()).exists else self.d(text=label))
            time.sleep(0.2)
        raise AssertionError(
            f"Button {label!r} not found in {timeout}s. On screen: {self._hierarchy_text()[:1500]}")

    def tap_button(self, label):
        self.wait_button(label).click()

    def wait_gone(self, text, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.d(text=text).exists:
                return
            time.sleep(0.2)
        raise AssertionError(f"Text {text!r} is still on screen after {timeout}s")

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
        raise AssertionError(f"Timed out after {timeout}s waiting for {what}")

    def _hierarchy_text(self):
        try:
            xml = self.d.dump_hierarchy()
        except Exception as exc:
            return f"<dump failed: {exc}>"
        texts = re.findall(r'text="([^"]*)"', xml)
        return " | ".join(t for t in texts if t)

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
        except Exception:
            msg = None
        if expected is not None and msg != expected:
            raise AssertionError(f"Expected toast {expected!r}, got {msg!r}")
        return msg

    # ---------------------------------------------------------------- login
    def fill_pair(self, server=None, password=None):
        edits = self.d(className="android.widget.EditText")
        if server is not None:
            edits[0].set_text(server)
        if password is not None:
            edits[1].set_text(password)

    def login(self, password="test-pass"):
        self.fill_pair(server=self.base_url, password=password)
        self.d(text=LOGIN_BUTTON).click()
        self.wait_text(SESSIONS_HEADING, timeout=30)
        self.wait_lists_loaded()

    def wait_lists_loaded(self, timeout=20):
        self.wait_until(
            lambda: self.d(textContains="Сессий:").exists or self.d(textContains="В архиве:").exists,
            timeout=timeout,
            what="session list status",
        )

    # ------------------------------------------------------- session actions
    def long_press(self, title):
        obj = self.wait_text(title)
        obj.long_click(duration=0.9)
        self.wait_text("Открыть", timeout=10)

    def tap_menu(self, label):
        self.wait_text(label).click()

    def open_archive(self):
        self.d(text=ARCHIVE_BUTTON).click()
        self.wait_text(BACK_TO_SESSIONS)
        self.wait_text(ARCHIVE_HEADING)

    def close_archive(self):
        self.d(text=BACK_TO_SESSIONS).click()
        self.wait_text(SESSIONS_HEADING)

    def wait_action(self, name, timeout=20):
        return self.wait_until(lambda: self.mock.find_action(name), timeout=timeout, what=f"API action {name}")

    def bounds(self, text):
        return self.wait_text(text).info["bounds"]

    def top(self, text):
        return self.bounds(text)["top"]
