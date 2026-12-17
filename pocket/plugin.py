"""Установка локального плагина OpenCode Pocket в конфигурацию OpenCode.

Плагин состоит из двух частей в ``~/.config/opencode/plugins/``:

- ``opencode-pocket.js`` — серверная часть (как ``session-bridge.js``),
  запускает Pocket при старте сервера OpenCode;
- ``opencode-pocket-tui/tui.js`` — TUI-часть (как ``auto-background/tui.js``),
  запускает Pocket при каждом открытии OpenCode TUI.

Обе части вызывают идемпотентный ``python -m pocket _autostart``: он
переиспользует уже работающие сервер и туннель и никогда не трогает пароль и
список устройств. Пути к репозиторию и Python подставляются при установке.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import __version__, config

PLUGIN_ID = "opencode-pocket"
PLUGIN_FILES = ("server.js", "tui.js")


def repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def template_dir() -> Path:
    return repo_root() / "plugin"


def opencode_config_dir() -> Path:
    """Папка конфигурации OpenCode (как её показывает `opencode debug paths`)."""
    env = os.environ.get("OPENCODE_CONFIG_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".config" / "opencode"


def plugins_dir() -> Path:
    return opencode_config_dir() / "plugins"


def plugin_dir() -> Path:
    return plugins_dir() / f"{PLUGIN_ID}-tui"


def server_file() -> Path:
    """Серверная часть — отдельный .js прямо в plugins/ (как session-bridge.js)."""
    return plugins_dir() / f"{PLUGIN_ID}.js"


def tui_file() -> Path:
    """TUI-часть — каталог с tui.js (как auto-background/tui.js)."""
    return plugin_dir() / "tui.js"


def target_paths() -> dict[str, Path]:
    return {"server.js": server_file(), "tui.js": tui_file()}


def disabled_marker() -> Path:
    """Маркер «пользователь удалил плагин через TUI, не ставить заново сам»."""
    return config.state_dir() / "plugin.disabled"


def config_exists() -> bool:
    return opencode_config_dir().is_dir()


def _render(name: str) -> str:
    template = (template_dir() / name).read_text(encoding="utf-8")
    replacements = {
        "__POCKET_DIR__": json.dumps(str(repo_root()), ensure_ascii=False),
        "__POCKET_PYTHON__": json.dumps(str(Path(sys.executable).resolve()), ensure_ascii=False),
        "__POCKET_VERSION__": json.dumps(__version__, ensure_ascii=False),
    }
    for marker, value in replacements.items():
        template = template.replace(marker, value)
    return template


def expected_files() -> dict[str, str]:
    return {name: _render(name) for name in PLUGIN_FILES}


def status() -> dict:
    """Состояние установленного плагина (без запуска OpenCode)."""
    expected = expected_files()
    targets = target_paths()
    missing: list[str] = []
    outdated: list[str] = []
    for name, content in expected.items():
        path = targets[name]
        try:
            current = path.read_text(encoding="utf-8")
        except OSError:
            missing.append(name)
            continue
        if current != content:
            outdated.append(name)
    installed = not missing
    # Подчистить старый вариант установки (один каталог с server.js и tui.js).
    legacy_dir = plugins_dir() / PLUGIN_ID
    for legacy_name in ("server.js", "tui.js"):
        legacy = legacy_dir / legacy_name
        if legacy.exists():
            try:
                legacy.unlink()
            except OSError:
                pass
    try:
        legacy_dir.rmdir()
    except OSError:
        pass
    return {
        "installed": installed,
        "up_to_date": installed and not outdated,
        "disabled": disabled_marker().exists(),
        "config_exists": config_exists(),
        "dir": str(plugins_dir()),
        "server_file": str(server_file()),
        "tui_file": str(tui_file()),
        "config_dir": str(opencode_config_dir()),
        "missing": missing,
        "outdated": outdated,
        "version": __version__,
    }


def install() -> dict:
    """Записать/обновить файлы плагина; снять маркер отключения."""
    targets = target_paths()
    expected = expected_files()
    for name, content in expected.items():
        target = targets[name]
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, target)
    # Старый вариант (один каталог opencode-pocket/) больше не нужен.
    legacy_dir = plugins_dir() / PLUGIN_ID
    for legacy_name in ("server.js", "tui.js"):
        try:
            (legacy_dir / legacy_name).unlink()
        except OSError:
            pass
    try:
        legacy_dir.rmdir()
    except OSError:
        pass
    try:
        disabled_marker().unlink()
    except OSError:
        pass
    return status()


def uninstall() -> bool:
    """Удалить файлы плагина и запомнить, что автозамена не нужна."""
    removed = False
    legacy_dir = plugins_dir() / PLUGIN_ID
    extra = [plugin_dir() / "server.js", legacy_dir / "server.js", legacy_dir / "tui.js"]
    for path in list(target_paths().values()) + extra:
        try:
            path.unlink()
            removed = True
        except OSError:
            pass
    for directory in (plugin_dir(), legacy_dir):
        try:
            directory.rmdir()
        except OSError:
            pass
    try:
        marker = disabled_marker()
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("Плагин OpenCode Pocket удалён через TUI.\n", encoding="utf-8")
    except OSError:
        pass
    return removed


def auto_install() -> tuple[bool, str]:
    """Тихо установить/обновить плагин при запуске TUI.

    Возвращает (изменено, причина). Не трогает систему, если OpenCode не
    настроен (нет папки конфигурации) или пользователь сам удалил плагин.
    """
    if disabled_marker().exists():
        return False, "disabled"
    if not config_exists():
        return False, "no_opencode_config"
    state = status()
    if state["up_to_date"]:
        return False, "up_to_date"
    try:
        install()
    except OSError as exc:
        return False, f"error: {exc}"
    return True, "installed"
