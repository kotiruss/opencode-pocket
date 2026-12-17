"""Authentication: password, device sessions, one-time pairing, CSRF, lockout."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

from .store import Store

PBKDF2_ITERATIONS = 310_000
SESSION_TTL = 30 * 24 * 3600  # 30 days
PAIR_TTL = 300  # 5 minutes, same idea as `opencode pair`
MAX_FAILS = 5
LOCK_SECONDS = 300
PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"

_SESSION_KEY = "op_session"

_now = time.time


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def generate_password(length: int = 14) -> str:
    return "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(length))


def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> dict:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return {
        "algo": "pbkdf2_sha256",
        "iterations": iterations,
        "salt": salt.hex(),
        "hash": digest.hex(),
    }


def verify_password(password: str, record: dict | None) -> bool:
    if not isinstance(record, dict) or record.get("algo") != "pbkdf2_sha256":
        return False
    try:
        salt = bytes.fromhex(record["salt"])
        expected = bytes.fromhex(record["hash"])
        iterations = int(record["iterations"])
    except (KeyError, ValueError, TypeError):
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(digest, expected)


def cookie_name() -> str:
    return _SESSION_KEY


def parse_cookie(header: str | None, name: str) -> str | None:
    """Extract a cookie value from a Cookie header (tolerant parser)."""
    if not header:
        return None
    for part in header.split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key.strip() == name:
            return value.strip()
    return None


class Auth:
    def __init__(self, store: Store, *, session_ttl: int = SESSION_TTL, pair_ttl: int = PAIR_TTL,
                 now=None):
        self.store = store
        self.session_ttl = session_ttl
        self.pair_ttl = pair_ttl
        self._now = now or _now
        self._last_persist = 0.0
        self._persist_lock = threading.Lock()

    # ---------------------------------------------------------------- password
    @property
    def has_password(self) -> bool:
        with self.store._lock:
            self.store.refresh()
            return bool(self.store.data.get("password"))

    def ensure_password(self) -> str | None:
        """Create a random password on first run; returns it once (or None)."""
        with self.store._lock:
            self.store.refresh()
            if self.store.data.get("password"):
                return None
            password = generate_password()
            self.store.data["password"] = hash_password(password)
            self.store.save()
            return password

    def set_password(self, password: str) -> None:
        if len(password) < 8:
            raise ValueError("Пароль должен быть не короче 8 символов")
        with self.store._lock:
            self.store.refresh()
            self.store.data["password"] = hash_password(password)
            self.store.data["sessions"] = {}
            self.store.data["pair_tokens"] = {}
            self.store.data["lockout"] = {}
            self.store.save()

    def check_password(self, password: str) -> bool:
        with self.store._lock:
            self.store.refresh()
            record = self.store.data.get("password")
        return verify_password(password, record)

    # ----------------------------------------------------------------- lockout
    def is_locked(self, ip: str) -> int:
        """Return seconds left in lockout for ip (0 if not locked)."""
        now = self._now()
        with self.store._lock:
            self.store.refresh()
            entry = self.store.data["lockout"].get(ip)
        if not entry:
            return 0
        until = entry.get("until", 0)
        return max(0, int(until - now)) if until > now else 0

    def record_failure(self, ip: str) -> None:
        now = self._now()
        with self.store._lock:
            self.store.refresh()
            lockout = self.store.data["lockout"]
            entry = lockout.get(ip) or {"fails": 0, "until": 0, "last": now}
            if entry.get("until", 0) and entry["until"] <= now:
                entry = {"fails": 0, "until": 0, "last": now}
            if now - entry.get("last", 0) > 900:
                entry["fails"] = 0
            entry["fails"] = int(entry.get("fails", 0)) + 1
            entry["last"] = now
            if entry["fails"] >= MAX_FAILS:
                entry["until"] = now + LOCK_SECONDS
                entry["fails"] = 0
            lockout[ip] = entry
            self.store.save()

    def record_success(self, ip: str) -> None:
        with self.store._lock:
            self.store.refresh()
            if self.store.data["lockout"].pop(ip, None) is not None:
                self.store.save()

    # ---------------------------------------------------------------- sessions
    def create_session(self, name: str, ip: str = "") -> tuple[str, str]:
        """Create a device session; returns (sid, cookie_token)."""
        token = secrets.token_urlsafe(32)
        sid = secrets.token_hex(8)
        now = self._now()
        with self.store._lock:
            self.store.refresh()
            self.store.cleanup(now)
            self.store.data["sessions"][_sha256(token)] = {
                "sid": sid,
                "name": (name or "устройство")[:200],
                "ip": ip[:64],
                "created": now,
                "last_seen": now,
                "expires": now + self.session_ttl,
            }
            self.store.save()
        return sid, token

    def lookup_session(self, token: str | None) -> dict | None:
        if not token or len(token) > 200:
            return None
        key = _sha256(token)
        now = self._now()
        with self.store._lock:
            self.store.refresh()
            sessions = self.store.data["sessions"]
            entry = sessions.get(key)
            if not entry:
                return None
            if entry.get("expires", 0) <= now:
                sessions.pop(key, None)
                self.store.save()
                return None
            entry["last_seen"] = now
            result = dict(entry)
        # Throttle disk writes for last_seen updates.
        with self._persist_lock:
            if now - self._last_persist > 60:
                self._last_persist = now
                try:
                    with self.store._lock:
                        self.store.refresh()
                        fresh = self.store.data["sessions"].get(key)
                        if fresh is not None:
                            fresh["last_seen"] = now
                            self.store.save()
                except OSError:
                    pass
        return result

    def list_sessions(self) -> list[dict]:
        now = self._now()
        with self.store._lock:
            self.store.refresh()
            self.store.cleanup(now)
            items = [dict(v) for v in self.store.data["sessions"].values() if v.get("expires", 0) > now]
        items.sort(key=lambda v: v.get("last_seen", 0), reverse=True)
        return items

    def revoke_session(self, sid: str) -> bool:
        with self.store._lock:
            self.store.refresh()
            sessions = self.store.data["sessions"]
            for key in [k for k, v in sessions.items() if v.get("sid") == sid]:
                sessions.pop(key, None)
                self.store.save()
                return True
        return False

    def revoke_all(self) -> int:
        with self.store._lock:
            self.store.refresh()
            count = len(self.store.data["sessions"])
            self.store.data["sessions"] = {}
            self.store.data["pair_tokens"] = {}
            self.store.save()
        return count

    # --------------------------------------------------------------------- CSRF
    def csrf_token(self, sid: str) -> str:
        secret = self.store.data["secret"].encode("utf-8")
        return hmac.new(secret, b"csrf:" + sid.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def verify_csrf(self, sid: str, token: str | None) -> bool:
        if not token:
            return False
        return hmac.compare_digest(self.csrf_token(sid), token)

    # ------------------------------------------------------------------ pairing
    def create_pair_token(self, name: str = "") -> tuple[str, float]:
        """Create a one-time pairing token; returns (token, expires_at)."""
        token = secrets.token_urlsafe(24)
        now = self._now()
        with self.store._lock:
            self.store.refresh()
            self.store.cleanup(now)
            self.store.data["pair_tokens"][_sha256(token)] = {
                "name": (name or "новое устройство")[:200],
                "created": now,
                "expires": now + self.pair_ttl,
            }
            self.store.save()
        return token, now + self.pair_ttl

    def consume_pair_token(self, token: str | None) -> str | None:
        """Validate and burn a pairing token. Returns the device name or None."""
        if not token or len(token) > 200:
            return None
        key = _sha256(token)
        now = self._now()
        with self.store._lock:
            self.store.refresh()
            self.store.cleanup(now)
            entry = self.store.data["pair_tokens"].pop(key, None)
            if not entry:
                return None
            if entry.get("expires", 0) <= now:
                self.store.save()
                return None
            self.store.save()
            return entry.get("name") or "новое устройство"
