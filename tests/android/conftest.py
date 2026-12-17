"""Pytest fixtures for the optional Android UI tests.

The tests talk to the real APK (via uiautomator2 + adb) and a local mock of
the Pocket mobile API. They are skipped automatically when no Android device
or emulator is connected.

Environment variables:
  ANDROID_SERIAL    device serial (default: the only connected device)
  ANDROID_APK       APK to install (default: newest dist/opencode-pocket-*.apk)
  ANDROID_BASE_URL  URL the phone should use for the mock server
                    (default: http://10.0.2.2:<port> on emulators, LAN IP otherwise)
  UI_TEST_DIR       screenshot folder (default: %TEMP%/ui-tests/android)
"""

import os
import re
import socket
import tempfile
import time
from pathlib import Path

import pytest

from mock_pocket import APK_PACKAGE, INSTALLED_VERSION, MockPocket

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = APK_PACKAGE


def _free_ui_test_dir():
    base = os.environ.get("UI_TEST_DIR")
    if base:
        return Path(base)
    return Path(tempfile.gettempdir()) / "ui-tests" / "android"


def _lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return "127.0.0.1"


def _pick_apk():
    explicit = os.environ.get("ANDROID_APK")
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    dist = ROOT / "dist"
    apks = sorted(dist.glob("opencode-pocket-*.apk"), key=lambda p: p.stat().st_mtime, reverse=True)
    return apks[0] if apks else None


def _package_version(adb_device, package):
    try:
        out = adb_device.shell(["dumpsys", "package", package])
    except Exception:
        return None
    m = re.search(r"versionName=(\S+)", out or "")
    return m.group(1) if m else None


@pytest.fixture(scope="session")
def mock():
    server = MockPocket(host="0.0.0.0", port=0, password="test-pass").start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="session")
def adb_device():
    adbutils = pytest.importorskip("adbutils", reason="pip install -r requirements-android.txt")
    try:
        devices = adbutils.adb.device_list()
    except Exception as exc:  # adb server / binary problems
        pytest.skip(f"adb is not available: {exc}")
    if not devices:
        pytest.skip("No Android device/emulator connected (start the pocket_test AVD or plug in a phone)")
    wanted = os.environ.get("ANDROID_SERIAL", "").strip()
    if wanted:
        for dev in devices:
            if dev.serial == wanted:
                return dev
        pytest.skip(f"ANDROID_SERIAL={wanted!r} is not connected (have: {[d.serial for d in devices]})")
    return devices[0]


@pytest.fixture(scope="session")
def installed_apk(adb_device, mock):
    apk = _pick_apk()
    if apk is None:
        pytest.skip("APK not found: build it with python android/build.py or set ANDROID_APK")
    version = _package_version(adb_device, PACKAGE)
    if version is None:
        adb_device.install(str(apk), flags=["-r", "-t"])
        version = _package_version(adb_device, PACKAGE)
    mock.installed_version = version or INSTALLED_VERSION
    mock.latest_version = mock.installed_version
    return {"path": str(apk), "version": mock.installed_version}


@pytest.fixture(scope="session")
def base_url(adb_device, mock):
    explicit = os.environ.get("ANDROID_BASE_URL")
    if explicit:
        return explicit.rstrip("/")
    if adb_device.serial.startswith("emulator-"):
        return f"http://10.0.2.2:{mock.port}"
    return f"http://{_lan_ip()}:{mock.port}"


@pytest.fixture(scope="session")
def shots_dir():
    path = _free_ui_test_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def app(request, adb_device, installed_apk, mock, base_url, shots_dir):
    from app_helpers import AndroidApp

    u2 = pytest.importorskip("uiautomator2", reason="pip install -r requirements-android.txt")
    mock.reset()
    mock.latest_version = mock.installed_version
    mock.apk_path = None
    mock.update_check_delay = 0.0

    # Fast, deterministic UI: no window animations, clean app data, unlocked screen.
    for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
        try:
            adb_device.shell(["settings", "put", "global", key, "0"])
        except Exception:
            pass
    adb_device.shell(["pm", "clear", PACKAGE])
    try:
        adb_device.shell(["input", "keyevent", "KEYCODE_WAKEUP"])
        adb_device.shell(["wm", "dismiss-keyguard"])
    except Exception:
        pass

    d = u2.connect(adb_device.serial)
    try:
        d.settings["wait_timeout"] = 10.0
    except Exception:
        pass

    instance = AndroidApp(d, adb_device, mock, base_url, shots_dir)
    instance.start_pair()
    yield instance

    rep = getattr(request.node, "rep_call", None)
    if rep is not None and rep.failed:
        try:
            instance.shot(f"FAIL_{request.node.name}")
            (shots_dir / f"FAIL_{request.node.name}.xml").write_text(
                d.dump_hierarchy(), encoding="utf-8")
        except Exception:
            pass
    try:
        d.app_stop(PACKAGE)
    except Exception:
        pass


@pytest.fixture
def pair_app(request, adb_device, installed_apk, mock, base_url, shots_dir):
    """Like `app`, but left on the login screen for pairing tests."""
    from app_helpers import AndroidApp

    u2 = pytest.importorskip("uiautomator2", reason="pip install -r requirements-android.txt")
    mock.reset()
    mock.latest_version = mock.installed_version
    mock.apk_path = None
    adb_device.shell(["pm", "clear", PACKAGE])
    try:
        adb_device.shell(["input", "keyevent", "KEYCODE_WAKEUP"])
        adb_device.shell(["wm", "dismiss-keyguard"])
    except Exception:
        pass
    d = u2.connect(adb_device.serial)
    try:
        d.settings["wait_timeout"] = 10.0
    except Exception:
        pass
    instance = AndroidApp(d, adb_device, mock, base_url, shots_dir)
    instance.start_pair()
    yield instance
    rep = getattr(request.node, "rep_call", None)
    if rep is not None and rep.failed:
        try:
            instance.shot(f"FAIL_{request.node.name}")
        except Exception:
            pass
    try:
        d.app_stop(PACKAGE)
    except Exception:
        pass


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)
