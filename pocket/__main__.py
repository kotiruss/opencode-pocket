"""Command line entry point: python -m pocket <command>."""

from __future__ import annotations

import argparse
import getpass
import sys
import time

from . import __version__, config, tunnel
from .auth import Auth
from .oc import OpenCodeClient
from .store import Store
from .web import PocketServer

LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def cmd_serve(args) -> int:
    if args.host not in LOOPBACK:
        print("Pocket слушает только loopback (127.0.0.1). Для доступа извне используйте туннель: python -m pocket tunnel")
        return 2
    store = Store()
    if not Auth(store).has_password:
        print("Пароль ещё не задан.")
        print("Задайте его один раз командой: pocket.cmd passwd (или python -m pocket passwd)")
        print("После этого запускайте pocket.cmd serve.")
        return 1
    try:
        server = PocketServer((args.host, args.port), store, OpenCodeClient(), cookie_secure=config.cookie_secure())
    except OSError as exc:
        print(f"Не удалось занять {args.host}:{args.port}: {exc}")
        print("Возможно, Pocket уже запущен или порт занят. Укажите другой: --port 8766")
        return 1
    print(f"OpenCode Pocket {__version__}")
    print(f"Локальный адрес: http://{args.host}:{args.port}")
    print("Доступ с телефона из любой сети: в другом окне запустите `python -m pocket tunnel`, затем `python -m pocket pair`.")
    print("Остановить: Ctrl+C")
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\nОстановлено.")
    finally:
        server.server_close()
    return 0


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
        print("  Публичный адрес туннеля пока неизвестен (запустите `python -m pocket tunnel`).")
        print(f"  Путь для подключения через ваш адрес: {path}")
        print(f"  Локально: http://{config.DEFAULT_HOST}:{config.DEFAULT_PORT}{path}")
    print(f"\nИстекает через ~{minutes} мин.")
    print("Откройте ссылку в браузере телефона — устройство получит сессию.")
    print("Для приложения (APK): вставьте эту ссылку или отдельный код:")
    print(f"  {token}")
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


def cmd_tunnel(args) -> int:
    return tunnel.run_tunnel(port=args.port, host=args.host)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m pocket", description="OpenCode Pocket — лёгкий веб-клиент для OpenCode")
    parser.add_argument("--version", action="version", version=f"pocket {__version__}")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("serve", help="запустить веб-сервер (только 127.0.0.1)")
    p.add_argument("--host", default=config.DEFAULT_HOST)
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("passwd", help="задать постоянный пароль входа (разлогинивает все устройства)")
    p.add_argument("--password", help="пароль аргументом (не рекомендуется, остаётся в истории команд)")
    p.set_defaults(func=cmd_passwd)

    p = sub.add_parser("pair", help="выпустить одноразовую ссылку для входа с телефона (5 минут)")
    p.add_argument("--name", default="телефон", help="имя устройства в списке")
    p.add_argument("--base", help="публичный адрес туннеля (по умолчанию берётся из запущенного tunnel)")
    p.set_defaults(func=cmd_pair)

    p = sub.add_parser("devices", help="список подключённых устройств")
    p.set_defaults(func=cmd_devices)

    p = sub.add_parser("revoke-all", help="отозвать доступ всех устройств")
    p.set_defaults(func=cmd_revoke_all)

    p = sub.add_parser("tunnel", help="поднять Cloudflare Quick Tunnel на сервер Pocket")
    p.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    p.add_argument("--host", default=config.DEFAULT_HOST)
    p.set_defaults(func=cmd_tunnel)
    return parser


def main(argv: list[str] | None = None) -> int:
    _setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        args = parser.parse_args(["serve"] + (argv or []))
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
