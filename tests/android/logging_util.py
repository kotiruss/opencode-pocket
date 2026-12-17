"""Shared logging setup for the Android UI tests and the mock Pocket server.

Everything goes to one file (%TEMP%/ui-tests/android/run.log by default) and
to stderr; never log raw photo bytes — only sizes, names, MIME types and short
hashes.
"""

import hashlib
import json
import logging
import os
import sys
import tempfile
from pathlib import Path

LOG_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s %(message)s"
LOG_DATEFMT = "%H:%M:%S"
LOGGER_NAME = "pocket.android"


def artifacts_dir() -> Path:
    base = os.environ.get("UI_TEST_DIR")
    path = Path(base) if base else Path(tempfile.gettempdir()) / "ui-tests" / "android"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_logger(name: str | None = None) -> logging.Logger:
    return logging.getLogger(LOGGER_NAME if not name else f"{LOGGER_NAME}.{name}")


def summarize_payload(obj, limit: int = 1400) -> str:
    """Compact, secret-free representation of JSON payloads for logs."""
    try:
        text = json.dumps(_redact(obj), ensure_ascii=False, separators=(",", ":"))
    except Exception as exc:  # never break request handling because of logging
        return f"<unloggable payload: {exc}>"
    if len(text) > limit:
        return text[:limit] + f"… ({len(text)} chars total)"
    return text


def short_hash(data: bytes, length: int = 8) -> str:
    return hashlib.sha256(data).hexdigest()[:length]


def _redact(value, key: str = ""):
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == "data" and isinstance(v, str):
                # base64 image payload
                try:
                    raw = __import__("base64").b64decode("".join(v.split()), validate=True)
                    out[k] = f"<base64 {len(v)} chars, {len(raw)} bytes, sha256:{short_hash(raw)}>"
                except Exception:
                    out[k] = f"<base64 {len(v)} chars>"
            elif k in ("password", "token") and isinstance(v, str):
                out[k] = f"<{len(v)} chars>"
            else:
                out[k] = _redact(v, k)
        return out
    if isinstance(value, list):
        return [_redact(item, key) for item in value]
    if isinstance(value, str) and len(value) > 240:
        raw = value.encode("utf-8", "replace")
        return f"<str {len(value)} chars sha256:{short_hash(raw)}> {value[:80]}…"
    return value


def configure_logging(log_file: Path | None = None, *, truncate: bool = True, stream=None) -> Path:
    """Configures the shared logger. Safe to call several times."""
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    target = log_file or (artifacts_dir() / "run.log")
    target.parent.mkdir(parents=True, exist_ok=True)

    # Remove handlers we created earlier (e.g. pytest-xdist re-imports).
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    file_handler = logging.FileHandler(target, mode="w" if truncate else "a", encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
    file_handler.setLevel(logging.DEBUG)
    logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler(stream or sys.stderr)
    stream_handler.setFormatter(logging.Formatter(LOG_FORMAT, LOG_DATEFMT))
    stream_handler.setLevel(logging.INFO)
    logger.addHandler(stream_handler)
    logger.debug("logging configured, file=%s truncate=%s", target, truncate)
    return target
