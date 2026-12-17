"""Command line entry point: python -m pocket <command>.

Default command (no arguments) is the interactive TUI: it starts the server and
the tunnel in the background and shows the public address.  The plain commands
(`start`, `stop`, `status`, ...) remain available for automation.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import time

from . import __version__, config, tunnel
from .auth import Auth
from .oc import OpenCodeClient
from .service import (
    LOOPBACK,
    copy_to_clipboard,
    ensure_started,
    http_status,
    pid_alive,
    read_pid,
    remove_pid,
    server_ready,
    stop_services,
    write_pid,
)
from .store import Store
from .web import PocketServer


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# --------------------------------------------------------------------- commands
def cmd_serve(args) -> int:
    if args.host not in LOOPBACK:
        print("Pocket слушает только loopback (127.0.0.1). Для доступа извне используйте туннель: python -m pocket tunnel")
        return 2
    store = Store()
    if not Auth(store).has_password:
        print("Пароль ещё не задан.")
        print("Просто запустите один раз: pocket.cmd (или двойной клик по ярлыку OpenCode Pocket) — он всё сделает сам.")
        return 1
    try:
        server = PocketServer((args.host, args.port), store, OpenCodeClient(), cookie_secure=config.cookie_secure())
    except OSError as exc:
        print(f"Не удалось занять {args.host}:{args.port}: {exc}")
        print("Возможно, Pocket уже запущен или порт занят. Укажите другой: --port 8766")
        return 1
    write_pid("serve.pid")
    print(f"OpenCode Pocket {__version__}")
    print(f"Локальный адрес: http://{args.host}:{args.port}")
    print("Остановить: Ctrl+C (или pocket.cmd stop)")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        remove_pid("serve.pid", os.getpid())
        server.server_close()
    return 0


def _prompt_new_password(auth: Auth) -> bool:
    print("Первый запуск: задайте постоянный пароль Pocket.")
    print("Он понадобится для входа в приложении и в браузере (в файле хранится только его хеш).")
    try:
        password = getpass.getpass("Пароль: ")
        confirm = getpass.getpass("Повторите пароль: ")
    except (EOFError, KeyboardInterrupt):
        print("\nОтменено.")
        return False
    if password != confirm:
        print("Пароли не совпадают.")
        return False
    try:
        auth.set_password(password)
    except ValueError as exc:
        print(exc)
        return False
    print("Пароль сохранён.")
    return True


def cmd_start(args) -> int:
    host, port = args.host, args.port
    store = Store()
    auth = Auth(store)
    if not auth.has_password and not _prompt_new_password(auth):
        return 1

    ok, url, _was_running = ensure_started(host, port, log=print)
    if not ok:
        return 1

    print()
    print("=" * 64)
    print(" OpenCode Pocket готов к работе")
    print("=" * 64)
    print(f" Адрес сервера: {url}")
    print(" Пароль: тот, который вы задали (в приложении он не сохраняется)")
    print(" Остановить: pocket.cmd stop (или выберите «Остановить всё» в меню)")
    print("=" * 64)
    if copy_to_clipboard(url):
        print("Адрес скопирован в буфер обмена.")
    return 0


def cmd_stop(args) -> int:
    print("Остановлено процессов: " + str(stop_services()) + ".")
    return 0


def cmd_status(args) -> int:
    store = Store()
    auth = Auth(store)
    print(f"OpenCode Pocket {__version__}")
    print("Пароль:", "задан" if auth.has_password else "НЕ задан (запустите pocket.cmd)")
    srv = read_pid("serve.pid")
    if pid_alive(srv) and server_ready(config.DEFAULT_HOST, config.DEFAULT_PORT):
        print(f"Сервер: работает (http://{config.DEFAULT_HOST}:{config.DEFAULT_PORT})")
    else:
        print("Сервер: остановлен")
    url = config.public_url()
    tun = read_pid("tunnel.pid")
    if pid_alive(tun) and url:
        code = http_status(url + "/", timeout=6.0)
        print("Туннель: работает")
        print("Адрес сервера:", url, f"(HTTP {code})" if code else "(пока не отвечает)")
    else:
        print("Туннель: остановлен")
    print("Подключено устройств:", len(auth.list_sessions()))
    return 0


def cmd_tui(args) -> int:
    from .tui import run_tui

    return run_tui(host=args.host, port=args.port,
                   auto_start=not args.no_auto, no_color=args.no_color)


def cmd_tunnel(args) -> int:
    return tunnel.run_tunnel(port=args.port, host=args.host)


def cmd_tunnel_daemon(args) -> int:
    write_pid("tunnel.pid")
    try:
        return tunnel.run_tunnel(port=args.port, host=args.host)
    finally:
        remove_pid("tunnel.pid", os.getpid())


def cmd_passwd(args) -> int:
    store = Store()
    auth = Auth(store)
    if args.password is not None:
        password = args.password
    else:
        password = getpass.getpass("Новый пароль: ")
        confirm = getpass.getpass("Повторите пароль: ")
        if password != confirm:
            print("Пароли не совпадают.")
            return 1
    try:
        auth.set_password(password)
    except ValueError as exc:
        print(exc)
        return 1
    print("Пароль изменён. Все устройства разлогинены.")
    return 0


def cmd_pair(args) -> int:
    store = Store()
    auth = Auth(store)
    token, expires_at = auth.create_pair_token(args.name)
    path = "/auth/connect/" + token
    base = (args.base or config.public_url()).rstrip("/")
    minutes = max(1, int(round((expires_at - time.time()) / 60)))
    print("Одноразовая ссылка для входа (действует 5 минут, одно использование):")
    print()
    if base:
        print(f"  {base}{path}")
    else:
        print("  Публичный адрес туннеля пока неизвестен (запустите pocket.cmd).")
        print(f"  Путь для подключения через ваш адрес: {path}")
    print(f"\nИстекает через ~{minutes} мин. Откройте ссылку в браузере телефона.")
    return 0


def cmd_devices(args) -> int:
    store = Store()
    auth = Auth(store)
    items = auth.list_sessions()
    if not items:
        print("Нет активных устройств.")
        return 0
    for item in items:
        created = time.strftime("%d.%m.%Y %H:%M", time.localtime(item.get("created", 0)))
        seen = time.strftime("%d.%m.%Y %H:%M", time.localtime(item.get("last_seen", 0)))
        expires = time.strftime("%d.%m.%Y %H:%M", time.localtime(item.get("expires", 0)))
        print(f"{item.get('sid')}  {item.get('name', '')[:60]}")
        print(f"    IP: {item.get('ip', '') or '-'} | вход: {created} | был(а): {seen} | до: {expires}")
    return 0


def cmd_revoke_all(args) -> int:
    store = Store()
    auth = Auth(store)
    count = auth.revoke_all()
    print(f"Отозвано устройств: {count}. Все сеансы завершены.")
    return 0


def cmd_plugin(args) -> int:
    from . import plugin

    if args.action == "install":
        state = plugin.install()
        print(f"Плагин OpenCode Pocket {state['version']} установлен: {state['dir']}")
        print("Перезапустите OpenCode (или откройте его заново), чтобы плагин заработал.")
        return 0
    if args.action == "remove":
        removed = plugin.uninstall()
        print("Плагин удалён." if removed else "Плагина не было.")
        return 0
    state = plugin.status()
    if state["installed"]:
        print("Плагин: установлен" + ("" if state["up_to_date"] else " (есть обновление)"))
        print("Папка:", state["dir"])
    elif state["disabled"]:
        print("Плагин: удалён пользователем (автозамена отключена)")
    else:
        print("Плагин: не установлен")
    print("Конфигурация OpenCode:", state["config_dir"],
          "(найдена)" if state["config_exists"] else "(папка не найдена)")
    return 0


def cmd_autostart(args) -> int:
    from .autostart import run_autostart

    return run_autostart(host=args.host, port=args.port)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m pocket", description="OpenCode Pocket — лёгкий веб-клиент для OpenCode")
    parser.add_argument("--version", action="version", version=f"pocket {__version__}")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("tui", help="интерактивное меню (по умолчанию): всё запускает и показывает адрес")
    p.add_argument("--host", default=config.DEFAULT_HOST)
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    p.add_argument("--no-auto", action="store_true", help="не запускать сервер и туннель при входе")
    p.add_argument("--no-color", action="store_true", help="без цвета")
    p.set_defaults(func=cmd_tui)

    p = sub.add_parser("start", help="всё сразу без меню: пароль (если нужно), сервер, туннель; печатает адрес")
    p.add_argument("--host", default=config.DEFAULT_HOST)
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="остановить сервер и туннель")
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("status", help="показать состояние сервера, туннеля и адрес")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("serve", help="запустить веб-сервер (только 127.0.0.1)")
    p.add_argument("--host", default=config.DEFAULT_HOST)
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("passwd", help="сменить постоянный пароль входа (разлогинивает все устройства)")
    p.add_argument("--password", help="пароль аргументом (не рекомендуется, остаётся в истории команд)")
    p.set_defaults(func=cmd_passwd)

    p = sub.add_parser("pair", help="выпустить одноразовую ссылку для входа с браузера (5 минут)")
    p.add_argument("--name", default="телефон", help="имя устройства в списке")
    p.add_argument("--base", help="публичный адрес туннеля (по умолчанию берётся из запущенного tunnel)")
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("devices", help="список подключённых устройств")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("revoke-all", help="отозвать доступ всех устройств")
    p.set_defaults(func=cmd_revoke_all)

    p = sub.add_parser("tunnel", help="поднять Cloudflare Quick Tunnel в текущем окне")
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    p.add_argument("--host", default=config.DEFAULT_HOST)
    p.set_defaults(func=cmd_tunnel)

    p = sub.add_parser("plugin", help="плагин автозапуска для OpenCode (status/install/remove)")
    p.add_argument("action", choices=["status", "install", "remove"])
    p.set_defaults(func=cmd_plugin)

    p = sub.add_parser("_tunnel", help=argparse.SUPPRESS)
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    p.add_argument("--host", default=config.DEFAULT_HOST)
    p.set_defaults(func=cmd_tunnel_daemon)

    p = sub.add_parser("_autostart", help=argparse.SUPPRESS)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--host", default=None)
    p.set_defaults(func=cmd_autostart)
    return parser


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        args = parser.parse_args(["tui"] + list(argv or []))
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
