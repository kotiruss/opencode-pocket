"""Server-side HTML rendering: plain, tiny pages with no JavaScript."""

from __future__ import annotations

import html
import time
from datetime import datetime

STYLE = """
body{font-family:sans-serif;font-size:15px;line-height:1.35;margin:6px;background:#ffffff;color:#111111}
a{color:#0645ad}
h2{font-size:18px;margin:6px 0}
h3{font-size:16px;margin:8px 0 4px 0}
pre{white-space:pre-wrap;word-wrap:break-word;margin:2px 0 8px 0;font-family:monospace;font-size:13px}
.nav{border-bottom:1px solid #cccccc;padding-bottom:4px;margin-bottom:6px;font-size:13px}
.nav a{margin-right:8px}
.small{font-size:12px;color:#555555}
.hdr{font-size:12px;color:#555555;margin-top:4px}
.item{border-top:1px solid #dddddd;padding:5px 0}
.msg{border-top:1px solid #cccccc;padding:3px 0}
.user{background:#eef3ff;padding:4px}
.asst{background:#ffffff}
.tool{border-left:3px solid #bbbbbb;padding-left:5px;margin:3px 0;font-size:13px}
.err{color:#aa0000}
.ok{color:#006600}
.run{color:#005500}
.box{border:1px solid #999999;padding:5px;margin:6px 0;background:#fafafa}
.warn{border-color:#cc8800;background:#fff8e6}
textarea{width:96%}
input.text{width:96%}
input.btn{margin:3px 4px 3px 0}
""".strip()


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def clip(text, limit: int) -> tuple[str, bool]:
    text = "" if text is None else str(text)
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n… [обрезано: всего {len(text)} симв.]", True


def fmt_time(ms, now: float | None = None) -> str:
    if not ms:
        return ""
    try:
        dt = datetime.fromtimestamp(float(ms) / 1000.0)
    except (ValueError, OSError, OverflowError):
        return ""
    now_dt = datetime.fromtimestamp(now if now is not None else time.time())
    if dt.date() == now_dt.date():
        return dt.strftime("%H:%M")
    if dt.year == now_dt.year:
        return dt.strftime("%d.%m %H:%M")
    return dt.strftime("%d.%m.%y %H:%M")


def ago(ms, now: float | None = None) -> str:
    if not ms:
        return ""
    now = now if now is not None else time.time()
    delta = max(0.0, now - float(ms) / 1000.0)
    if delta < 60:
        return "только что"
    if delta < 3600:
        return f"{int(delta // 60)} мин назад"
    if delta < 86400:
        return f"{int(delta // 3600)} ч назад"
    return f"{int(delta // 86400)} дн назад"


def short_dir(path: str | None) -> str:
    if not path:
        return ""
    norm = str(path).replace("\\", "/").rstrip("/")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return norm
    if len(parts) >= 2:
        return parts[-2] + "/" + parts[-1]
    return parts[0]


def _token_int(value) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _short_number(n: int) -> str:
    if n >= 1_000_000_000:
        value, suffix = n / 1_000_000_000.0, "B"
    elif n >= 1_000_000:
        value, suffix = n / 1_000_000.0, "M"
    elif n >= 1_000:
        value, suffix = n / 1_000.0, "K"
    else:
        return str(n)
    text = (f"{value:.2f}" if suffix != "K" else f"{value:.1f}").rstrip("0").rstrip(".")
    return text + suffix


def _format_cost(cost: float) -> str:
    if cost == 0:
        return "$0"
    if abs(cost) < 0.0001:
        return f"${cost:.6f}"
    return f"${cost:.4f}"


def session_usage(session: dict) -> dict:
    """Return cost/tokens exactly as reported by OpenCode, plus display strings."""
    raw_cost = session.get("cost") if isinstance(session, dict) else 0
    try:
        cost = 0.0 if isinstance(raw_cost, bool) else float(raw_cost or 0)
    except (TypeError, ValueError):
        cost = 0.0
    if cost != cost or cost in (float("inf"), float("-inf")):
        cost = 0.0

    raw_tokens = session.get("tokens") if isinstance(session, dict) else {}
    if not isinstance(raw_tokens, dict):
        raw_tokens = {}
    raw_cache = raw_tokens.get("cache") if isinstance(raw_tokens.get("cache"), dict) else {}
    tokens = {
        "input": _token_int(raw_tokens.get("input")),
        "output": _token_int(raw_tokens.get("output")),
        "reasoning": _token_int(raw_tokens.get("reasoning")),
        "cache": {
            "read": _token_int(raw_cache.get("read")),
            "write": _token_int(raw_cache.get("write")),
        },
    }
    spaces = lambda n: format(n, ",").replace(",", " ")  # noqa: E731
    tokens_text = (
        f"вход {spaces(tokens['input'])} · выход {spaces(tokens['output'])}"
        f" · размышления {spaces(tokens['reasoning'])}"
        f" · кэш: чтение {spaces(tokens['cache']['read'])}, запись {spaces(tokens['cache']['write'])}"
    )
    cost_text = _format_cost(cost)
    short = [cost_text]
    if any((tokens["input"], tokens["output"], tokens["reasoning"],
            tokens["cache"]["read"], tokens["cache"]["write"])):
        short.append("вх " + _short_number(tokens["input"]))
        short.append("вых " + _short_number(tokens["output"]))
        if tokens["cache"]["read"]:
            short.append("кэш " + _short_number(tokens["cache"]["read"]))
    return {
        "cost": cost,
        "cost_text": cost_text,
        "tokens": tokens,
        "tokens_text": tokens_text,
        "usage_short": " · ".join(short),
    }


def page(title: str, body: str, *, refresh_url: str | None = None, refresh_secs: int = 5) -> str:
    head = [
        '<!DOCTYPE html>',
        '<html><head>',
        '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f'<title>{esc(title)}</title>',
        f'<style>{STYLE}</style>',
    ]
    if refresh_url:
        head.append(f'<meta http-equiv="refresh" content="{int(refresh_secs)};url={esc(refresh_url)}">')
    head.append('</head><body>')
    return "\n".join(head) + body + "\n</body></html>\n"


def _nav(csrf: str) -> str:
    return (
        '<div class="nav">'
        '<a href="/">Сессии</a>'
        '<a href="/new">Новая</a>'
        '<a href="/devices">Устройства</a>'
        f'<form method="post" action="/logout" style="display:inline">'
        f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
        '<input type="submit" value="Выход" style="font-size:12px">'
        '</form>'
        '</div>'
    )


def render_login(error: str | None = None, locked: int = 0) -> str:
    body = ['<h2>OpenCode Pocket</h2>']
    if locked > 0:
        body.append(f'<p class="err">Слишком много попыток входа. Подождите {int(locked)} сек.</p>')
    elif error:
        body.append(f'<p class="err">{esc(error)}</p>')
    body.append(
        '<form method="post" action="/login">'
        '<p>Пароль:<br><input type="password" name="password" size="20" maxlength="200"></p>'
        '<p><input type="submit" value="Войти"></p>'
        '</form>'
        '<p class="small">Пароль задаётся в консоли на компьютере: <b>python -m pocket passwd</b>. '
        'Одноразовая ссылка для входа: <b>python -m pocket pair</b>.</p>'
    )
    return page("Вход — OpenCode Pocket", "".join(body))


def render_message_notice(title: str, text: str) -> str:
    body = (
        f'<h2>{esc(title)}</h2>'
        f'<p class="err">{esc(text)}</p>'
        '<p><a href="/login">Перейти к входу</a></p>'
    )
    return page(title, body)


def render_error(title: str, message: str, back: str = "/") -> str:
    body = (
        f'<h2>{esc(title)}</h2>'
        f'<p class="err">{esc(message)}</p>'
        f'<p><a href="{esc(back)}">Назад</a></p>'
    )
    return page(title, body)


# ----------------------------------------------------------------- sessions list
def _status_label(session: dict, active: set[str]) -> tuple[str, str]:
    sid = session.get("id") or ""
    if sid in active:
        return "run", "выполняется"
    outcome = session.get("outcome")
    if outcome == "failed":
        return "err", "ошибка"
    if outcome == "interrupted":
        return "", "прервано"
    if outcome == "succeeded":
        return "", "готово"
    return "", ""


def render_home(sessions: list[dict], active: set[str], csrf: str, *, query: str = "",
                now: float | None = None, error: str | None = None) -> str:
    now = now if now is not None else time.time()
    parts = [_nav(csrf), '<h2>Сессии</h2>']
    if error:
        parts.append(f'<p class="err">{esc(error)}</p>')
    parts.append(
        '<form method="get" action="/">'
        f'<input type="text" name="q" value="{esc(query)}" size="16" placeholder="поиск"> '
        '<input type="submit" value="Найти"> '
        '<a href="/" class="small">обновить</a>'
        '</form>'
        '<p><a href="/new"><b>+ Новая сессия</b></a></p>'
    )
    if not sessions:
        parts.append('<p>Сессий нет.</p>')
    for s in sessions:
        sid = s.get("id") or ""
        title = s.get("title") or "(без названия)"
        cls, label = _status_label(s, active)
        directory = short_dir((s.get("location") or {}).get("directory"))
        updated = (s.get("time") or {}).get("updated")
        meta = []
        if label:
            meta.append(f'<span class="{cls}">[{esc(label)}]</span>')
        if directory:
            meta.append(esc(directory))
        if updated:
            meta.append(esc(ago(updated, now)))
        usage = session_usage(s)
        if usage["usage_short"]:
            meta.append(esc(usage["usage_short"]))
        parts.append(
            '<div class="item">'
            f'<a href="/s/{esc(sid)}"><b>{esc(title)}</b></a><br>'
            f'<span class="small">{" · ".join(meta)}</span>'
            '</div>'
        )
    return page("Сессии — OpenCode Pocket", "".join(parts))


# ------------------------------------------------------------------ new session
def render_new(directories: list[str], default_dir: str, csrf: str, *,
               error: str | None = None, custom: str = "", title: str = "") -> str:
    parts = [_nav(csrf), '<h2>Новая сессия</h2>']
    if error:
        parts.append(f'<p class="err">{esc(error)}</p>')
    parts.append('<form method="post" action="/new">')
    parts.append(f'<input type="hidden" name="csrf" value="{esc(csrf)}">')
    parts.append('<p>Папка проекта:<br><select name="directory">')
    for d in directories:
        selected = ' selected' if d == default_dir else ''
        parts.append(f'<option value="{esc(d)}"{selected}>{esc(d)}</option>')
    parts.append('</select></p>')
    parts.append(
        '<p class="small">Другая папка (необязательно, заменит выбор выше):<br>'
        f'<input class="text" type="text" name="custom_directory" value="{esc(custom)}" size="30"></p>'
    )
    parts.append(
        '<p class="small">Название (необязательно):<br>'
        f'<input class="text" type="text" name="title" value="{esc(title)}" size="30" maxlength="200"></p>'
    )
    parts.append('<p><input type="submit" value="Создать сессию"></p></form>')
    return page("Новая сессия — OpenCode Pocket", "".join(parts))


# ---------------------------------------------------------------------- messages
_TOOL_HINT_KEYS = ("command", "path", "filePath", "file_path", "url", "query", "pattern", "name", "description")


def _tool_input_hint(inp) -> str:
    if isinstance(inp, str):
        return " ".join(inp.split())
    if not isinstance(inp, dict):
        return ""
    for key in _TOOL_HINT_KEYS:
        value = inp.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    for value in inp.values():
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())
    return ""


def _tool_output(state: dict) -> str:
    chunks = []
    content = state.get("content")
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                chunks.append(item["text"])
            elif isinstance(item, str):
                chunks.append(item)
    return "\n".join(chunks).strip()


def _error_text(err) -> str:
    if isinstance(err, dict):
        for key in ("message", "error", "type", "_tag"):
            value = err.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return str(err)[:300]
    return str(err)


def _hdr_time(m: dict, now: float | None) -> str:
    return fmt_time((m.get("time") or {}).get("created"), now)


def render_message(m: dict, *, full: bool = False, now: float | None = None) -> tuple[str, bool]:
    """Render one session message in full. `full` only controls reasoning visibility.

    Returns (html, was_truncated); was_truncated is kept for compatibility and is
    always False because messages are never partially clipped anymore.
    """
    if not isinstance(m, dict):
        return "", False
    mtype = m.get("type") or ""
    tstr = _hdr_time(m, now)

    if mtype == "user":
        text = m.get("text") or ""
        files = m.get("files") or []
        extra = f'<div class="small">вложений: {len(files)}</div>' if files else ""
        return (
            '<div class="msg user">'
            f'<div class="hdr">Вы · {esc(tstr)}</div>'
            f'<pre>{esc(text)}</pre>{extra}</div>'
        ), False

    if mtype == "assistant":
        model = (m.get("model") or {}).get("id") if isinstance(m.get("model"), dict) else ""
        agent = m.get("agent") or ""
        hdr = f"Агент · {tstr}" + (f" · {model}" if model else "") + (f" · {agent}" if agent else "")
        out = [f'<div class="msg asst"><div class="hdr">{esc(hdr)}</div>']
        for c in m.get("content") or []:
            if not isinstance(c, dict):
                continue
            ctype = c.get("type")
            if ctype == "text":
                text = c.get("text") or ""
                if text.strip():
                    out.append(f'<pre>{esc(text)}</pre>')
            elif ctype == "reasoning":
                text = c.get("text") or ""
                if not text.strip():
                    continue
                if full:
                    out.append(f'<pre class="small">{esc(text)}</pre>')
                else:
                    out.append(f'<div class="small">[размышления: {len(text)} симв.]</div>')
            elif ctype == "tool":
                name = c.get("name") or "tool"
                state = c.get("state") if isinstance(c.get("state"), dict) else {}
                status = state.get("status") or "?"
                hint = _tool_input_hint(state.get("input"))
                cls = "err" if status == "error" else "tool"
                out.append(f'<div class="{cls}"><b>{esc(name)}</b> [{esc(status)}] {esc(hint)}')
                if status == "error":
                    err_text = _error_text(state.get("error")) if state.get("error") else ""
                    if err_text:
                        out.append(f'<pre class="small err">{esc(err_text)}</pre>')
                output = _tool_output(state)
                if output:
                    out.append(f'<pre class="small">{esc(output)}</pre>')
                out.append('</div>')
        if m.get("error"):
            out.append(f'<div class="err">Ошибка: {esc(_error_text(m.get("error")))}</div>')
        out.append('</div>')
        return "".join(out), False

    if mtype == "shell":
        cmd = m.get("command") or ""
        output = ((m.get("output") or {}).get("output") if isinstance(m.get("output"), dict) else "") or ""
        status = m.get("status") or ""
        return (
            '<div class="msg other">'
            f'<div class="hdr">Команда · {esc(tstr)} · {esc(status)}</div>'
            f'<pre class="small">$ {esc(cmd)}</pre>'
            + (f'<pre class="small">{esc(output)}</pre>' if output else "")
            + '</div>'
        ), False

    if mtype == "idle":
        if m.get("error"):
            return (
                '<div class="msg other"><div class="hdr">Агент остановлен · '
                f'{esc(tstr)}</div><div class="err">{esc(_error_text(m.get("error")))}</div></div>'
            ), False
        return "", False

    if mtype in ("system", "synthetic", "skill", "compaction"):
        text = m.get("text") or m.get("description") or ""
        if not str(text).strip():
            return "", False
        return (
            '<div class="msg other">'
            f'<div class="hdr">{esc(mtype)} · {esc(tstr)}</div>'
            f'<pre class="small">{esc(text)}</pre></div>'
        ), False

    if mtype in ("agent-switched", "model-switched", "location-switched"):
        return "", False

    # Unknown type: show whatever text-like field exists.
    text = m.get("text") or m.get("description") or ""
    if isinstance(text, str) and text.strip():
        return (
            '<div class="msg other">'
            f'<div class="hdr">{esc(mtype or "сообщение")} · {esc(tstr)}</div>'
            f'<pre class="small">{esc(text)}</pre></div>'
        ), False
    return "", False


# ------------------------------------------------------------------- session page
def render_permissions(permissions: list[dict], sid: str, csrf: str) -> str:
    if not permissions:
        return ""
    parts = []
    for p in permissions:
        req_id = p.get("id") or ""
        action = p.get("action") or ""
        resources = p.get("resources") or []
        if isinstance(resources, list):
            resources_text = ", ".join(str(r) for r in resources)
        else:
            resources_text = str(resources)
        resources_text, _ = clip(resources_text, 500)
        message = p.get("message") or ""
        source = p.get("source")
        source_text = ""
        if isinstance(source, dict):
            source_text = " / ".join(str(v) for v in source.values() if isinstance(v, (str, int)))[:150]
        parts.append('<div class="box warn">')
        parts.append(f'<b>Запрос разрешения:</b> {esc(action)}')
        if resources_text:
            parts.append(f'<div class="small">Ресурсы: {esc(resources_text)}</div>')
        if message:
            parts.append(f'<div class="small">{esc(str(message)[:300])}</div>')
        if source_text:
            parts.append(f'<div class="small">Источник: {esc(source_text)}</div>')
        for decision, label in (("once", "Разрешить один раз"), ("always", "Разрешить всегда"), ("reject", "Отклонить")):
            parts.append(
                f'<form method="post" action="/s/{esc(sid)}/permission" style="display:inline">'
                f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
                f'<input type="hidden" name="request_id" value="{esc(req_id)}">'
                f'<input type="hidden" name="decision" value="{decision}">'
                f'<input class="btn" type="submit" value="{label}">'
                '</form>'
            )
        parts.append('</div>')
    return "".join(parts)


def render_session(session: dict, messages: list[dict], active: bool, permissions: list[dict],
                   sid: str, csrf: str, *, full: bool = False, live: bool = False,
                   sent: bool = False, now: float | None = None) -> tuple[str, bool]:
    now = now if now is not None else time.time()
    title = session.get("title") or "(без названия)"
    directory = (session.get("location") or {}).get("directory") or ""
    model = ""
    if isinstance(session.get("model"), dict):
        model = session["model"].get("id") or ""
    agent = session.get("agent") or ""
    updated = (session.get("time") or {}).get("updated")
    status_cls, status_label = _status_label(session, {sid} if active else set())

    if full and live:
        toggle_url = f"/s/{sid}?live=1"
        toggle_label = "Скрыть размышления"
    elif full:
        toggle_url = f"/s/{sid}"
        toggle_label = "Скрыть размышления"
    elif live:
        toggle_url = f"/s/{sid}?full=1&live=1"
        toggle_label = "Показать размышления"
    else:
        toggle_url = f"/s/{sid}?full=1"
        toggle_label = "Показать размышления"

    refresh_url = None
    if live:
        refresh_url = f"/s/{sid}?live=1" + ("&full=1" if full else "")

    parts = [_nav(csrf), f'<p><a href="/">← Сессии</a></p>', f'<h2>{esc(title)}</h2>']
    meta = []
    if status_label:
        meta.append(f'<span class="{status_cls}">[{esc(status_label)}]</span>')
    if directory:
        meta.append(esc(directory))
    if model:
        meta.append(esc(model))
    if agent:
        meta.append(esc(agent))
    if updated:
        meta.append(esc(ago(updated, now)))
    parts.append(f'<div class="small">{" · ".join(meta)}</div>')
    usage = session_usage(session)
    parts.append(
        f'<div class="small">Расход: {esc(usage["cost_text"])} · {esc(usage["tokens_text"])}</div>'
    )

    links = [
        f'<a href="/s/{esc(sid)}">Обновить</a>',
        f'<a href="{esc(toggle_url)}">{esc(toggle_label)}</a>',
    ]
    if live:
        links.append(f'<a href="/s/{esc(sid)}">Выключить автообновление</a>')
    else:
        target = f"/s/{sid}?live=1" + ("&full=1" if full else "")
        links.append(f'<a href="{esc(target)}">Автообновление</a>')
    parts.append('<div class="small">' + " · ".join(links) + '</div>')
    if live:
        parts.append('<div class="small">Страница обновляется каждые 5 сек. Не набирайте длинный текст, пока она обновляется.</div>')
    if sent:
        parts.append('<p class="ok">Отправлено.</p>')

    parts.append(render_permissions(permissions, sid, csrf))

    if not messages:
        parts.append('<p class="small">Сообщений пока нет.</p>')

    rendered = []
    for m in messages:
        html_part, _cut = render_message(m, full=full, now=now)
        if html_part:
            rendered.append(html_part)
    parts.extend(rendered)

    # Send form
    parts.append(
        '<div class="box">'
        f'<form method="post" action="/s/{esc(sid)}/send">'
        f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
        '<textarea name="text" rows="4" cols="34"></textarea><br>'
        '<input class="btn" type="submit" value="Отправить">'
        '</form>'
    )
    if active:
        parts.append(
            f'<form method="post" action="/s/{esc(sid)}/interrupt">'
            f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
            '<input class="btn" type="submit" value="Остановить выполнение">'
            '</form>'
        )
    parts.append('</div>')

    body = "".join(parts)
    return page(f"{title} — OpenCode Pocket", body, refresh_url=refresh_url, refresh_secs=5), False


# ------------------------------------------------------------ mobile JSON items
def mobile_items(messages: list[dict], *, full: bool = False, now: float | None = None) -> list[dict]:
    """Flatten OpenCode messages into full display-ready text items for the APK.

    Messages are never clipped: the APK collapses tool/synthetic blocks by tap.
    `full` only controls whether reasoning blocks are included.
    """
    now = now if now is not None else time.time()
    items: list[dict] = []

    def add(kind: str, who: str, tstr: str, text: str, status: str = "", item_id: str = "") -> None:
        text = (text or "").rstrip()
        if not text and not status:
            return
        items.append({"id": item_id, "kind": kind, "who": who, "time": tstr, "text": text, "status": status})

    for mi, m in enumerate(messages):
        if not isinstance(m, dict):
            continue
        mtype = m.get("type") or ""
        mid = str(m.get("id") or f"m{mi}")
        tstr = _hdr_time(m, now)
        if mtype == "user":
            text = m.get("text") or ""
            files = m.get("files") or []
            if files:
                text += f"\n[вложений: {len(files)}]"
            add("user", "Вы", tstr, text, item_id=f"u:{mid}")
        elif mtype == "assistant":
            for ci, c in enumerate(m.get("content") or []):
                if not isinstance(c, dict):
                    continue
                ctype = c.get("type")
                cid = str(c.get("id") or ci)
                if ctype == "text":
                    text = c.get("text") or ""
                    if text.strip():
                        add("assistant", "Агент", tstr, text, item_id=f"a:{mid}:text:{cid}")
                elif ctype == "reasoning":
                    text = c.get("text") or ""
                    if not text.strip():
                        continue
                    if full:
                        add("info", "Размышления", tstr, text, item_id=f"a:{mid}:reason:{cid}")
                elif ctype == "tool":
                    name = c.get("name") or "tool"
                    state = c.get("state") if isinstance(c.get("state"), dict) else {}
                    status = state.get("status") or "?"
                    hint = _tool_input_hint(state.get("input"))
                    chunks = []
                    if hint:
                        chunks.append(hint)
                    output = _tool_output(state)
                    if output:
                        chunks.append(output)
                    if status == "error" and state.get("error"):
                        chunks.append("Ошибка: " + _error_text(state.get("error")))
                    add("tool", "Инструмент: " + name, tstr, "\n".join(chunks), status=status,
                        item_id=f"a:{mid}:tool:{cid}")
            if m.get("error"):
                add("error", "Ошибка", tstr, _error_text(m.get("error")), item_id=f"a:{mid}:error")
        elif mtype == "shell":
            cmd = m.get("command") or ""
            output = ((m.get("output") or {}).get("output") if isinstance(m.get("output"), dict) else "") or ""
            text = ("$ " + cmd + ("\n" + output if output else "")).strip()
            add("tool", "Команда", tstr, text, status=m.get("status") or "", item_id=f"sh:{mid}")
        elif mtype == "idle":
            if m.get("error"):
                add("error", "Ошибка", tstr, _error_text(m.get("error")), item_id=f"idle:{mid}:error")
        elif mtype in ("system", "synthetic", "skill", "compaction"):
            text = m.get("text") or m.get("description") or ""
            if str(text).strip():
                add("info", mtype, tstr, text, item_id=f"i:{mid}")
        elif mtype in ("agent-switched", "model-switched", "location-switched"):
            continue
        else:
            text = m.get("text") or m.get("description") or ""
            if isinstance(text, str) and text.strip():
                add("info", mtype or "сообщение", tstr, text, item_id=f"o:{mid}")
    return items


# --------------------------------------------------------------------- devices
def render_devices(sessions: list[dict], current_sid: str, csrf: str, *, now: float | None = None,
                   notice: str | None = None) -> str:
    now = now if now is not None else time.time()
    parts = [_nav(csrf), '<h2>Устройства</h2>']
    if notice:
        parts.append(f'<p class="ok">{esc(notice)}</p>')
    if not sessions:
        parts.append('<p class="small">Нет активных устройств.</p>')
    for s in sessions:
        sid = s.get("sid") or ""
        is_current = sid == current_sid
        name = (s.get("name") or "устройство")[:120]
        marker = ' <b>[это устройство]</b>' if is_current else ''
        parts.append('<div class="item">')
        parts.append(f'<b>{esc(name)}</b>{marker}')
        details = []
        if s.get("ip"):
            details.append("IP: " + str(s.get("ip")))
        details.append("вход: " + fmt_time((s.get("created") or 0) * 1000, now))
        details.append("был(а): " + ago((s.get("last_seen") or 0) * 1000, now))
        details.append("до: " + fmt_time((s.get("expires") or 0) * 1000, now))
        parts.append(f'<div class="small">{esc(" · ".join(details))}</div>')
        label = "Выйти на этом устройстве" if is_current else "Отозвать доступ"
        parts.append(
            f'<form method="post" action="/devices/revoke">'
            f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
            f'<input type="hidden" name="sid" value="{esc(sid)}">'
            f'<input type="submit" class="btn" value="{label}">'
            '</form></div>'
        )
    if len(sessions) > 1:
        parts.append(
            '<form method="post" action="/devices/revoke-all">'
            f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
            '<input type="submit" value="Отозвать все устройства"></form>'
        )
    parts.append('<p class="small">Сменить пароль: <b>python -m pocket passwd</b> на компьютере (все сеансы завершатся).</p>')
    return page("Устройства — OpenCode Pocket", "".join(parts))
