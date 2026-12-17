"""Interactive console UI for OpenCode Pocket.

Terminal-only, like the launcher of opencode manager: boxed frames, aligned
columns, coloured numbered menu.  Colours degrade to plain text when output is
not a TTY or NO_COLOR is set.

    python -m pocket              # TUI (default)
    python -m pocket tui          # same
    python -m pocket tui --no-auto
"""

from __future__ import annotations

import os
import shutil
import sys
import time

from . import __version__, autostart, config, plugin as pocket_plugin
from .auth import Auth
from .service import (
    copy_to_clipboard,
    ensure_started,
    http_status,
    own_server_running,
    pid_alive,
    read_pid,
    server_ready,
    stop_services,
)
from .store import Store

RESET = "\033[0m"
STYLES = {
    "dim": "\033[2m",
    "bold": "\033[1m",
    "cyan": "\033[36m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "blue": "\033[34m",
}

STATE: dict[str, bool] = {"color": True}

MENU_ITEMS = [
    "Запустить всё (сервер + туннель)",
    "Остановить всё",
    "Скопировать адрес в буфер обмена",
    "Сменить пароль",
    "Одноразовая ссылка для браузера (pair)",
    "Устройства и отзыв доступа",
    "Плагин OpenCode (автозапуск)",
    "Обновить статус",
    "Выход",
]


# ----------------------------------------------------------------- console/ui
def configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def use_color(enabled: bool) -> None:
    STATE["color"] = bool(enabled)


def supports_color() -> bool:
    if not sys.stdout.isatty():
        return False
    if os.name == "nt":
        _enable_vt()
    if os.environ.get("NO_COLOR"):
        return False
    return True


def _enable_vt() -> None:
    """Turn on ANSI escape handling in the Windows console (best effort)."""
    try:
        import ctypes

        handle = ctypes.windll.kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:  # pragma: no cover - platform detail
        pass


def paint(text: str, style: str) -> str:
    if not STATE["color"] or style not in STYLES:
        return text
    return f"{STYLES[style]}{text}{RESET}"


def width() -> int:
    try:
        columns = shutil.get_terminal_size((100, 24)).columns
    except OSError:  # pragma: no cover
        columns = 100
    return max(64, min(columns, 104))


def clear() -> None:
    if sys.stdout.isatty() and not os.environ.get("POCKET_NO_CLEAR"):
        print("\033[2J\033[H", end="")


def _visible_len(text: str) -> int:
    length = 0
    skipping = False
    for char in text:
        if char == "\033":
            skipping = True
            continue
        if skipping:
            if char == "m":
                skipping = False
            continue
        length += 1
    return length


def _strip_ansi(text: str) -> str:
    out: list[str] = []
    skipping = False
    for char in text:
        if char == "\033":
            skipping = True
            continue
        if skipping:
            if char == "m":
                skipping = False
            continue
        out.append(char)
    return "".join(out)


def _pad(text: str, target: int) -> str:
    length = _visible_len(text)
    if length > target:
        plain = _strip_ansi(text)
        return plain[: max(0, target - 1)] + "…"
    return text + " " * (target - length)


def box(lines: list[str], title: str = "", footer: str = "") -> str:
    """Frame a block of text; styling is applied by the caller."""
    inner = width() - 4
    out: list[str] = []
    top = "╭" + "─" * (width() - 2) + "╮"
    if title:
        caption = f" {title} "
        top = "╭─" + caption + "─" * max(0, width() - 3 - _visible_len(caption)) + "╮"
    out.append(paint(top, "dim"))
    for line in lines:
        out.append(paint("│", "dim") + " " + _pad(line, inner) + " " + paint("│", "dim"))
    if footer:
        out.append(paint("├" + "─" * (width() - 2) + "┤", "dim"))
        out.append(paint("│", "dim") + " " + _pad(footer, inner) + " " + paint("│", "dim"))
    out.append(paint("╰" + "─" * (width() - 2) + "╯", "dim"))
    return "\n".join(out)


def table(rows: list[list[str]], header: list[str] | None = None) -> list[str]:
    """Left-aligned columns with two spaces between them."""
    all_rows = ([header] if header else []) + rows
    widths: list[int] = []
    for row in all_rows:
        for index, cell in enumerate(row):
            if index >= len(widths):
                widths.append(0)
            widths[index] = max(widths[index], _visible_len(cell))
    lines: list[str] = []
    for row in all_rows:
        cells = []
        for index, cell in enumerate(row):
            cells.append(cell + " " * (widths[index] - _visible_len(cell)))
        line = "  ".join(cells).rstrip()
        if header and row is header:
            line = paint(line, "bold")
        lines.append(line)
    if header:
        lines.insert(1, paint("  ".join("─" * w for w in widths), "dim"))
    return lines


def title_line(project: str, version: str, mode: str) -> str:
    left = paint(project, "bold")
    right = f"{paint('версия', 'dim')} {paint(version, 'green')}   {paint(mode, 'dim')}"
    gap = max(2, width() - 4 - _visible_len(left) - _visible_len(right))
    return left + " " * gap + right


# --------------------------------------------------------------------- prompts
def _read_secret(prompt: str) -> str:
    print(paint(f"  {prompt}: ", "cyan"), end="", flush=True)
    if sys.stdin.isatty():
        try:
            import getpass

            value = getpass.getpass("")
        except Exception:
            value = input()
    else:
        line = sys.stdin.readline()
        if line == "":
            raise EOFError
        value = line.rstrip("\r\n")
    print()
    return value


def _pause() -> None:
    try:
        input(paint("  Enter — продолжить…", "dim"))
    except (EOFError, KeyboardInterrupt):
        print()


def menu(title: str, items: list[str], footer: str = "") -> int | None:
    """Print a numbered menu and return the chosen index (0-based) or None."""
    lines = [f"{paint(str(i + 1).rjust(2), 'cyan')}. {item}" for i, item in enumerate(items)]
    print(box(lines, title=title, footer=footer))
    while True:
        try:
            raw = input(paint("  выбор (Enter — выход): ", "cyan")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if not raw:
            return None
        if raw.isdigit() and 1 <= int(raw) <= len(items):
            return int(raw) - 1
        print(paint("  нет такого пункта", "yellow"))


def _prompt_new_password(auth: Auth, *, first_run: bool = False) -> bool:
    while True:
        try:
            first = _read_secret("Пароль (не короче 8 символов)" if first_run else "Новый пароль (не короче 8 символов)")
            second = _read_secret("Повторите пароль")
        except (EOFError, KeyboardInterrupt):
            print()
            print(paint("  Отменено.", "yellow"))
            return False
        if first != second:
            print(paint("  Пароли не совпадают. Попробуйте ещё раз.", "yellow"))
            print()
            continue
        try:
            auth.set_password(first)
        except ValueError as exc:
            print(paint(f"  {exc}. Попробуйте ещё раз.", "yellow"))
            print()
            continue
        return True


# --------------------------------------------------------------------- screens
def _header() -> None:
    print(box([
        title_line("OpenCode Pocket", __version__, "режим: TUI"),
        paint("карманный клиент OpenCode · сервер + туннель в одном окне", "dim"),
    ]))
    print()


def _all_running(host: str, port: int) -> bool:
    """Both background processes from this state dir exist.

    Deliberately does not require the public URL to answer right now: a
    Cloudflare edge hiccup must not silently restart the tunnel and change the
    address every time the TUI is opened.
    """
    if not own_server_running(host, port):
        return False
    return bool(pid_alive(read_pid("tunnel.pid")) and config.public_url())


def render_dashboard(host: str, port: int, notice: str = "") -> None:
    clear()
    _header()
    if notice:
        for line in notice.splitlines():
            print("  " + line)
        print()

    store = Store()
    auth = Auth(store)
    has_password = auth.has_password
    server_up = own_server_running(host, port)
    url = config.public_url()
    tunnel_alive = pid_alive(read_pid("tunnel.pid"))
    code = http_status(url + "/", timeout=4.0) if (tunnel_alive and url) else 0
    devices = len(auth.list_sessions())
    oc_url = config.opencode_url()
    oc_up = http_status(oc_url, timeout=1.5) != 0

    def row(label: str, value: str) -> str:
        return paint(label.ljust(12), "dim") + value

    lines: list[str] = []
    if has_password:
        lines.append(row("Пароль", paint("● задан", "green")))
    else:
        lines.append(row("Пароль", paint("● не задан", "yellow")
                         + paint("  — будет предложено задать при запуске", "dim")))
    if server_up:
        lines.append(row("Сервер", paint("● работает", "green")
                         + paint(f"  http://{host}:{port}", "dim")))
    else:
        lines.append(row("Сервер", paint("○ остановлен", "dim")))

    outside_url = ""
    if tunnel_alive and url:
        if code:
            lines.append(row("Туннель", paint("● работает", "green") + paint(f"  HTTP {code}", "dim")))
        else:
            lines.append(row("Туннель", paint("● запущен, но пока не отвечает", "yellow")))
        if _visible_len("Адрес       " + url) <= width() - 4:
            lines.append(row("Адрес", paint(url, "cyan")))
        else:
            lines.append(row("Адрес", paint("см. строку ниже", "cyan")))
            outside_url = url
    elif tunnel_alive:
        lines.append(row("Туннель", paint("● запускается…", "yellow")))
    else:
        lines.append(row("Туннель", paint("○ остановлен", "dim")))

    if devices:
        lines.append(row("Устройства", paint(f"● {devices} подключено", "green")))
    else:
        lines.append(row("Устройства", paint("○ нет подключённых", "dim")))

    pstate = pocket_plugin.status()
    if pstate["installed"]:
        if pstate["up_to_date"]:
            plugin_text = paint("● установлен", "green") + paint(f"  v{pstate['version']}", "dim")
        else:
            plugin_text = paint("● установлен, есть обновление", "yellow")
        last = autostart.last_status()
        if last and last.get("at"):
            stamp = time.strftime("%d.%m %H:%M", time.localtime(last["at"]))
            if last.get("ok"):
                plugin_text += paint(f"  автозапуск: {stamp} ok", "dim")
            else:
                plugin_text += paint(f"  автозапуск: {stamp} ошибка", "yellow")
        lines.append(row("Плагин", plugin_text))
    elif pstate["disabled"]:
        lines.append(row("Плагин", paint("○ удалён (автозапуск отключён)", "dim")
                         + paint("  — пункт 7", "dim")))
    elif not pstate["config_exists"]:
        lines.append(row("Плагин", paint("○ OpenCode не найден", "dim")))
    else:
        lines.append(row("Плагин", paint("○ не установлен", "yellow")
                         + paint("  — пункт 7", "dim")))

    if oc_up:
        lines.append(row("OpenCode", paint("● доступен", "green") + paint(f"  {oc_url}", "dim")))
    else:
        lines.append(row("OpenCode", paint("○ не отвечает", "yellow") + paint(f"  {oc_url}", "dim")))

    footer = paint("файл состояния: " + str(config.state_file()), "dim")
    print(box(lines, title="состояние", footer=footer))
    if outside_url:
        print(paint("  Адрес сервера: ", "dim") + paint(outside_url, "cyan"))
    print()


# --------------------------------------------------------------------- actions
def _action_start(host: str, port: int) -> tuple[bool, str, bool]:
    clear()
    _header()
    store = Store()
    auth = Auth(store)

    if not auth.has_password:
        print(paint("  Первый запуск: задайте постоянный пароль Pocket.", "bold"))
        print(paint("  Он понадобится для входа в приложение и в браузере; в файле хранится только его хеш.", "dim"))
        print()
        if not _prompt_new_password(auth, first_run=True):
            print()
            print(paint("  Запуск отменён: пароль не задан.", "yellow"))
            return False, "", False
        print(paint("  Пароль сохранён.", "green"))
        print()

    print(paint("  Запускаю сервер и туннель…", "cyan"))
    ok, url, was_running = ensure_started(
        host, port, log=lambda line: print(paint("  " + line, "dim")))
    if not ok:
        print()
        print(box([
            paint("Не удалось запустить всё.", "red"),
            "Сервер: " + str(config.logs_dir() / "serve.log"),
            "Туннель: " + str(config.logs_dir() / "tunnel.log"),
        ], title="ошибка"))
        return False, "", was_running

    copied = copy_to_clipboard(url)
    lines = [
        paint("Всё работает.", "green")
        + (paint("  Сервер уже был запущен.", "dim") if was_running else ""),
        "",
        paint("Адрес сервера для приложения и браузера:", "dim"),
    ]
    fit_inside = _visible_len("  " + url) <= width() - 4
    if fit_inside:
        lines.append(paint("  " + url, "cyan"))
    else:
        lines.append(paint("  (см. строку ниже)", "cyan"))
    lines += [
        "",
        paint("Адрес скопирован в буфер обмена.", "green") if copied
        else paint("Скопируйте адрес вручную (пункт 3 меню).", "yellow"),
        paint("Пароль: ваш постоянный пароль Pocket.", "dim"),
    ]
    print()
    print(box(lines, title="готово"))
    if not fit_inside:
        print("  " + paint(url, "cyan"))
    return True, url, copied


def _action_stop() -> None:
    clear()
    _header()
    count = stop_services()
    lines = [
        paint("Сервер и туннель остановлены.", "green") if count
        else paint("Уже всё было остановлено.", "dim"),
        paint(f"Остановлено процессов: {count}.", "dim"),
    ]
    print(box(lines, title="остановлено"))
    _pause()


def _action_copy() -> None:
    clear()
    _header()
    url = config.public_url()
    if not url or not pid_alive(read_pid("tunnel.pid")):
        print(box([
            paint("Туннель не запущен — адреса пока нет.", "yellow"),
            "Выберите «Запустить всё» в меню.",
        ], title="нечего копировать"))
        _pause()
        return
    if copy_to_clipboard(url):
        print(box([paint("Адрес скопирован в буфер обмена.", "green")], title="буфер обмена"))
    else:
        print(box([paint("Не удалось обратиться к буферу обмена.", "yellow")], title="буфер обмена"))
    print("  " + paint(url, "cyan"))
    _pause()


def _action_change_password() -> None:
    clear()
    _header()
    store = Store()
    auth = Auth(store)
    print(paint("  Новый постоянный пароль. Все подключённые устройства будут разлогинены.", "dim"))
    print()
    if _prompt_new_password(auth):
        print()
        print(box([
            paint("Пароль изменён.", "green"),
            "Все устройства разлогинены — на телефоне войдите заново с новым паролем.",
        ], title="готово"))
    else:
        print()
        print(box([paint("Пароль не изменён.", "yellow")], title="отменено"))
    _pause()


def _action_pair() -> None:
    clear()
    _header()
    base = config.public_url()
    if not (base and pid_alive(read_pid("tunnel.pid"))):
        print(box([
            paint("Сначала запустите всё (пункт 1) — нужен публичный адрес туннеля.", "yellow"),
        ], title="ссылка для браузера"))
        _pause()
        return
    try:
        name = input(paint("  имя устройства [мой-телефон]: ", "cyan")).strip() or "мой-телефон"
    except (EOFError, KeyboardInterrupt):
        print()
        return
    store = Store()
    auth = Auth(store)
    token, expires_at = auth.create_pair_token(name)
    link = base.rstrip("/") + "/auth/connect/" + token
    copied = copy_to_clipboard(link)
    minutes = max(1, int(round((expires_at - time.time()) / 60)))
    print()
    print(box([
        paint("Одноразовая ссылка для входа с браузера.", "green"),
        "",
        f"Действует {minutes} мин., работает один раз.",
        paint("Ссылка (откройте в браузере телефона):", "dim"),
    ], title="ссылка для браузера"))
    print("  " + paint(link, "cyan"))
    print()
    print(paint("  Ссылка скопирована в буфер обмена." if copied
                else "  Скопируйте ссылку вручную.", "green" if copied else "yellow"))
    _pause()


def _action_devices() -> None:
    while True:
        clear()
        _header()
        store = Store()
        auth = Auth(store)
        items = auth.list_sessions()
        if items:
            rows: list[list[str]] = []
            for item in items:
                name = (item.get("name") or "устройство")[:26]
                seen = time.strftime("%d.%m %H:%M", time.localtime(item.get("last_seen", 0)))
                until = time.strftime("%d.%m.%Y", time.localtime(item.get("expires", 0)))
                rows.append([item.get("sid", ""), name, item.get("ip", "") or "-", seen, until])
            lines = [paint(f"Подключено устройств: {len(items)}", "bold"), ""]
            lines += table(rows, header=["ID", "устройство", "IP", "был(а)", "до"])
        else:
            lines = [paint("Нет активных устройств.", "dim")]
        print(box(lines, title="устройства"))
        choice = menu("действия", ["Отозвать все устройства", "Назад"])
        if choice is None or choice == 1:
            return
        if choice == 0:
            print(paint("  Отозвать все устройства? Придётся заново войти по паролю [y/N]: ", "cyan"),
                  end="", flush=True)
            try:
                answer = sys.stdin.readline().strip().lower() if not sys.stdin.isatty() else input().strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if answer in ("y", "yes", "д", "да"):
                count = auth.revoke_all()
                print(paint(f"  Отозвано устройств: {count}. Все сеансы завершены.", "green"))
                _pause()
            else:
                print(paint("  Отменено.", "yellow"))
                _pause()


def _action_plugin(host: str, port: int) -> None:
    clear()
    _header()
    st = pocket_plugin.status()
    if st["installed"]:
        if st["up_to_date"]:
            state_text = paint("● установлен", "green") + paint(f"  v{st['version']}", "dim")
        else:
            state_text = paint("● установлен, но файлы устарели", "yellow")
    elif st["disabled"]:
        state_text = paint("○ удалён (автозапуск отключён)", "yellow")
    elif not st["config_exists"]:
        state_text = paint("○ OpenCode не найден", "yellow")
    else:
        state_text = paint("○ не установлен", "yellow")

    def row(label: str, value: str) -> str:
        return paint(label.ljust(12), "dim") + value

    lines = [row("Плагин", state_text), row("Папка", st["dir"])]
    lines.append(row("OpenCode", st["config_dir"]
                     + ("" if st["config_exists"] else "  (папка не найдена)")))
    last = autostart.last_status()
    if last and last.get("at"):
        stamp = time.strftime("%d.%m.%Y %H:%M", time.localtime(last["at"]))
        mark = "успешно" if last.get("ok") else "ошибка"
        info = f"{mark} · {stamp}"
        message = last.get("message") or ""
        if message:
            info += " · " + message
        lines.append(row("Автозапуск", paint(info, "green" if last.get("ok") else "yellow")))
        if last.get("url"):
            lines.append(row("Адрес", paint(str(last["url"]), "cyan")))
    else:
        lines.append(row("Автозапуск", paint("ещё не запускался плагином", "dim")))
    print(box(lines, title="плагин OpenCode"))
    print(paint("  Плагин поднимает сервер Pocket и туннель при старте OpenCode;", "dim"))
    print(paint("  пароль и подключённые устройства сохраняются.", "dim"))
    print()

    choices: list[str] = []
    if st["installed"] and st["up_to_date"]:
        choices.append("Переустановить плагин")
    elif st["installed"]:
        choices.append("Обновить плагин")
    else:
        choices.append("Установить плагин")
    if st["installed"]:
        choices.append("Удалить плагин")
    choices.append("Назад")
    choice = menu("действия", choices)
    if choice is None:
        return
    action = choices[choice]
    if action == "Назад":
        return
    if action == "Удалить плагин":
        print(paint("  Удалить плагин? Автозапуск через OpenCode отключится [y/N]: ", "cyan"),
              end="", flush=True)
        try:
            answer = sys.stdin.readline().strip().lower() if not sys.stdin.isatty() else input().strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if answer not in ("y", "yes", "д", "да"):
            print(paint("  Отменено.", "yellow"))
            _pause()
            return
        removed = pocket_plugin.uninstall()
        print()
        print(box([
            paint("Плагин удалён.", "green") if removed else paint("Плагина не было.", "dim"),
            "Автозапуск через OpenCode отключён.",
            "Сервер Pocket продолжит работать, пока вы не выберете «Остановить всё».",
        ], title="плагин"))
        _pause()
        return
    try:
        state = pocket_plugin.install()
        done_lines = [
            paint("Плагин установлен.", "green"),
            "Папка: " + state["dir"],
            "OpenCode подхватит его при следующем запуске (если OpenCode уже открыт — перезапустите его).",
            (paint("Сервер Pocket и туннель уже запущены — автозапуск сработает сам.", "dim")
             if _all_running(host, port)
             else paint("При следующем запуске OpenCode Pocket поднимется автоматически.", "dim")),
        ]
        print()
        print(box(done_lines, title="готово"))
    except OSError as exc:
        print()
        print(box([paint("Не удалось установить плагин.", "red"), str(exc)], title="ошибка"))
    _pause()


# ------------------------------------------------------------------------ main
def run_tui(host: str, port: int, *, auto_start: bool = True, no_color: bool = False) -> int:
    configure_stdio()
    if os.name == "nt" and sys.stdout.isatty():
        _enable_vt()  # needed even with --no-color/NO_COLOR so screen clearing works
    use_color(False if no_color else supports_color())

    notes: list[str] = []
    if auto_start:
        changed, why = pocket_plugin.auto_install()
        if changed:
            notes.append(paint("✓ Плагин OpenCode установлен (автозапуск при старте OpenCode).", "green"))
        elif why.startswith("error"):
            notes.append(paint("! Не удалось установить плагин OpenCode (пункт 7).", "yellow"))
        store = Store()
        auth = Auth(store)
        if not auth.has_password or not _all_running(host, port):
            ok, _url, copied = _action_start(host, port)
            if ok:
                notes.append(paint("✓ Запущено. " + ("Адрес скопирован в буфер обмена."
                                                      if copied else "Адрес — в строке «Адрес»."), "green"))
            elif auth.has_password:
                notes.append(paint("! Автозапуск не удался: выберите пункт 1 или проверьте логи.", "red"))
            else:
                notes.append(paint("! Пароль не задан: выберите пункт 1, чтобы задать его и запустить всё.", "yellow"))
    notice = "\n".join(notes)

    while True:
        render_dashboard(host, port, notice)
        notice = ""
        choice = menu("меню", MENU_ITEMS, footer="Enter — выход · 1–9 — выбрать пункт")
        if choice is None or choice == len(MENU_ITEMS) - 1:
            print(paint("  Закрыто. Сервер и туннель продолжат работать в фоне.", "dim"))
            return 0
        if choice == 0:
            _action_start(host, port)
            _pause()
        elif choice == 1:
            _action_stop()
        elif choice == 2:
            _action_copy()
        elif choice == 3:
            _action_change_password()
        elif choice == 4:
            _action_pair()
        elif choice == 5:
            _action_devices()
        elif choice == 6:
            _action_plugin(host, port)
        elif choice == 7:
            continue  # dashboard refresh
