"""Pytest fixtures for the optional Android UI tests.

The tests talk to the real APK (via uiautomator2 + adb) and a local mock of
the Pocket mobile API. They are skipped automatically when no Android device
or emulator is connected.

Environment variables:
  ANDROID_SERIAL    device serial (default: the only connected device)
  ANDROID_APK       APK to install (default: newest dist/opencode-pocket-*.apk)
  ANDROID_BASE_URL  URL the phone should use for the mock server
                    (default: http://10.0.2.2:<port> on emulators, LAN IP otherwise)
  UI_TEST_DIR       artifacts folder: run.log, screenshots, failure dumps
                    (default: %TEMP%/ui-tests/android)

Logging:
  * %TEMP%/ui-tests/android/run.log — step-by-step log of UI actions, every
    mock HTTP request/response (payloads redacted, base64 photos are logged as
    size + sha256), API actions, toasts, failures with the visible text tree.
  * FAIL_<test>.xml / FAIL_<test>.png / FAIL_<test>.logcat.txt — artifacts of a
    failed test (UI hierarchy, screenshot, filtered logcat of the app).
"""

import os
import re
import socket
import sys
import tempfile
import time
from pathlib import Path

import pytest

from logging_util import artifacts_dir, configure_logging, get_logger, summarize_payload
from mock_pocket import APK_PACKAGE, INSTALLED_VERSION, MockPocket

log = get_logger("test")

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = APK_PACKAGE
LOGCAT_TAGS = ("PocketSession:V", "PocketSessions:V", "PocketApi:V", "AndroidRuntime:E")
_LOGGED_STARTUPS = set()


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


def _hierarchy_texts(d):
    try:
        xml = d.dump_hierarchy()
    except Exception as exc:
        return f"<hierarchy dump failed: {exc}>"
    return " | ".join(t for t in re.findall(r'text="([^"]*)"', xml) if t)


def _dump_logcat(adb_device, test_name, shots_dir):
    try:
        out = adb_device.shell(["logcat", "-d", "-v", "time", "-s", *LOGCAT_TAGS])
    except Exception as exc:
        log.warning("logcat dump failed: %s", exc)
        return
    path = shots_dir / f"FAIL_{test_name}.logcat.txt"
    try:
        path.write_text(out or "", encoding="utf-8")
    except Exception as exc:
        log.warning("cannot write logcat file: %s", exc)
    lines = [line for line in (out or "").splitlines() if line.strip()]
    if lines:
        log.error("logcat (last %d lines, full file: %s):", min(len(lines), 60), path.name)
        for line in lines[-60:]:
            log.error("  logcat| %s", line)
    else:
        log.error("logcat: no PocketSession/PocketApi/AndroidRuntime lines")


# --------------------------------------------------------------------- setup
def pytest_configure(config):
    log_path = configure_logging(artifacts_dir() / "run.log", truncate=True)
    config._pocket_log_path = log_path
    _LOGGED_STARTUPS.add(str(log_path))
    log.info("=== Android UI test session start ===")
    log.info("python=%s cwd=%s rootdir=%s", sys.version.split()[0], os.getcwd(), config.rootpath)
    log.info("args=%s", " ".join(str(a) for a in config.invocation_params.args))
    log.info("artifacts dir=%s log=%s", artifacts_dir(), log_path)


def pytest_runtest_setup(item):
    log.info("")
    log.info(">>> TEST START %s", item.nodeid)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f"rep_{rep.when}", rep)
    if rep.when == "call":
        status = "PASS" if rep.passed else ("SKIP" if rep.skipped else "FAIL")
        log.info("<<< TEST %s %s (%.2fs)", status, item.nodeid, getattr(rep, "duration", 0.0))
        if rep.failed:
            text = str(rep.longrepr)
            log.error("failure for %s:\n%s", item.nodeid, text[:4000])
    elif rep.when == "setup" and not rep.passed:
        if rep.skipped:
            log.info("<<< TEST SKIP %s: %s", item.nodeid, getattr(rep, "longrepr", (None, None, None))[2]
                     if isinstance(getattr(rep, "longrepr", None), tuple) else getattr(rep, "longrepr", ""))
        else:
            log.error("<<< TEST SETUP FAILED %s:\n%s", item.nodeid, str(rep.longrepr)[:4000])
    elif rep.when == "teardown" and rep.failed:
        log.error("<<< TEST TEARDOWN FAILED %s:\n%s", item.nodeid, str(rep.longrepr)[:4000])


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    try:
        log_path = getattr(config, "_pocket_log_path", None)
        if log_path:
            terminalreporter.write_line(f"Android test log: {log_path}")
            terminalreporter.write_line(f"Artifacts (screenshots, failure dumps): {artifacts_dir()}")
    except Exception:
        pass


# ------------------------------------------------------------------ fixtures
@pytest.fixture(scope="session")
def mock():
    server = MockPocket(host="0.0.0.0", port=0, password="test-pass").start()
    log.info("mock Pocket server started on 0.0.0.0:%d password=%s", server.port, server.password)
    try:
        yield server
    finally:
        server.stop()
        log.info("mock Pocket server stopped")


@pytest.fixture(scope="session")
def adb_device():
    adbutils = pytest.importorskip("adbutils", reason="pip install -r requirements-android.txt")
    try:
        devices = adbutils.adb.device_list()
    except Exception as exc:  # adb server / binary problems
        pytest.skip(f"adb is not available: {exc}")
    log.info("adb devices: %s", [d.serial for d in devices])
    if not devices:
        pytest.skip("No Android device/emulator connected (start the pocket_test AVD or plug in a phone)")
    wanted = os.environ.get("ANDROID_SERIAL", "").strip()
    if wanted:
        for dev in devices:
            if dev.serial == wanted:
                log.info("using device serial=%s (ANDROID_SERIAL)", dev.serial)
                return dev
        pytest.skip(f"ANDROID_SERIAL={wanted!r} is not connected (have: {[d.serial for d in devices]})")
    log.info("using device serial=%s", devices[0].serial)
    return devices[0]


@pytest.fixture(scope="session")
def installed_apk(adb_device, mock):
    apk = _pick_apk()
    if apk is None:
        pytest.skip("APK not found: build it with python android/build.py or set ANDROID_APK")
    version = _package_version(adb_device, PACKAGE)
    need_install = version is None
    if need_install:
        log.info("installing APK %s on %s ...", apk, adb_device.serial)
        adb_device.install(str(apk), flags=["-r", "-t"])
        version = _package_version(adb_device, PACKAGE)
        log.info("installed APK, versionName=%s", version)
    else:
        log.info("APK already installed on device: versionName=%s (file %s is not reinstalled)", version, apk)
    mock.installed_version = version or INSTALLED_VERSION
    mock.latest_version = mock.installed_version
    log.info("mock installed_version=%s", mock.installed_version)
    return {"path": str(apk), "version": mock.installed_version}


@pytest.fixture(scope="session")
def base_url(adb_device, mock):
    explicit = os.environ.get("ANDROID_BASE_URL")
    reverse_port = None
    if explicit:
        url = explicit.rstrip("/")
    elif adb_device.serial.startswith("emulator-") and os.environ.get("ANDROID_USE_REVERSE", "1") != "0":
        # adb reverse tunnels guest 127.0.0.1:<port> to the host mock over the
        # adb channel instead of the emulator's user-mode NAT (10.0.2.2),
        # whose TCP path occasionally truncates responses on Windows hosts.
        try:
            adb_device.reverse(f"tcp:{mock.port}", f"tcp:{mock.port}")
            reverse_port = mock.port
            url = f"http://127.0.0.1:{mock.port}"
            log.info("adb reverse tcp:%d -> host mock enabled", mock.port)
        except Exception as exc:
            log.warning("adb reverse failed (%s); falling back to 10.0.2.2", exc)
            url = f"http://10.0.2.2:{mock.port}"
    elif adb_device.serial.startswith("emulator-"):
        url = f"http://10.0.2.2:{mock.port}"
    else:
        url = f"http://{_lan_ip()}:{mock.port}"
    log.info("base_url for the app = %s", url)
    yield url
    if reverse_port is not None:
        try:
            adb_device.reverse_remove(f"tcp:{reverse_port}")
        except Exception:
            pass


@pytest.fixture(scope="session")
def shots_dir():
    path = artifacts_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _prepare_device(adb_device):
    for key in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
        try:
            adb_device.shell(["settings", "put", "global", key, "0"])
        except Exception:
            pass
    try:
        adb_device.shell(["logcat", "-c"])
    except Exception:
        pass
    try:
        adb_device.shell(["input", "keyevent", "KEYCODE_WAKEUP"])
        adb_device.shell(["wm", "dismiss-keyguard"])
    except Exception:
        pass
    try:
        # Fresh picker state (closed navigation drawer, Recent root) per test.
        adb_device.shell(["am", "force-stop", "com.android.documentsui"])
    except Exception:
        pass


def _on_test_end(app, request, shots_dir, d):
    rep = getattr(request.node, "rep_call", None)
    if rep is not None and rep.failed:
        try:
            app.shot(f"FAIL_{request.node.name}")
            (shots_dir / f"FAIL_{request.node.name}.xml").write_text(
                d.dump_hierarchy(), encoding="utf-8")
        except Exception as exc:
            log.warning("failed to save failure artifacts: %s", exc)
        log.error("screen texts at failure: %s", _hierarchy_texts(d))
        _dump_logcat(app.adb, request.node.name, shots_dir)
    try:
        d.app_stop(PACKAGE)
    except Exception:
        pass


@pytest.fixture
def app(request, adb_device, installed_apk, mock, base_url, shots_dir):
    from app_helpers import AndroidApp

    u2 = pytest.importorskip("uiautomator2", reason="pip install -r requirements-android.txt")
    mock.reset()
    mock.latest_version = mock.installed_version
    mock.apk_path = None
    mock.update_check_delay = 0.0
    log.info("fixture app: reset mock, installed_version=%s, device=%s, base_url=%s",
             mock.installed_version, adb_device.serial, base_url)

    _prepare_device(adb_device)
    out = adb_device.shell(["pm", "clear", PACKAGE])
    log.info("pm clear %s -> %s", PACKAGE, (out or "").strip())

    u2_started = time.time()
    d = u2.connect(adb_device.serial)
    log.info("uiautomator2 connected in %.2fs", time.time() - u2_started)
    try:
        d.settings["wait_timeout"] = 10.0
    except Exception:
        pass

    instance = AndroidApp(d, adb_device, mock, base_url, shots_dir)
    instance.start_pair()
    log.info("pair screen ready")
    yield instance

    _on_test_end(instance, request, shots_dir, d)


@pytest.fixture
def pair_app(request, adb_device, installed_apk, mock, base_url, shots_dir):
    """Like `app`, but left on the login screen for pairing tests."""
    from app_helpers import AndroidApp

    u2 = pytest.importorskip("uiautomator2", reason="pip install -r requirements-android.txt")
    mock.reset()
    mock.latest_version = mock.installed_version
    mock.apk_path = None
    log.info("fixture pair_app: reset mock, device=%s, base_url=%s", adb_device.serial, base_url)
    _prepare_device(adb_device)
    out = adb_device.shell(["pm", "clear", PACKAGE])
    log.info("pm clear %s -> %s", PACKAGE, (out or "").strip())
    d = u2.connect(adb_device.serial)
    try:
        d.settings["wait_timeout"] = 10.0
    except Exception:
        pass
    instance = AndroidApp(d, adb_device, mock, base_url, shots_dir)
    instance.start_pair()
    log.info("pair screen ready")
    yield instance
    _on_test_end(instance, request, shots_dir, d)
