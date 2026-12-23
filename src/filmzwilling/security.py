"""Server mode: password login, signed session cookies, login rate limit and security headers.

Locally (no password hash configured) none of the login parts apply; the security headers are
always sent.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

HASH_SCHEME = "pbkdf2_sha256"
HASH_ITERATIONS = 600_000
SESSION_COOKIE = "fz_session"
SESSION_SECONDS = 90 * 24 * 3600
SECRET_FILE = "secret_key"
PROFILE_COOKIE = "fz_profile"
PROFILE_SECONDS = 12 * 3600
PIN_FAILURES = 5
PIN_WINDOW = 300.0

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' https://www.youtube.com",
        "frame-src https://www.youtube-nocookie.com https://www.youtube.com",
        "img-src 'self' data: blob: https://image.tmdb.org",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "connect-src 'self'",
        "media-src 'self' data: blob:",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)

SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    # YouTube embeds need at least the origin as referrer, so no "no-referrer" here.
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def hash_password(
    password: str, *, salt: bytes | None = None, iterations: int = HASH_ITERATIONS
) -> str:
    """PBKDF2-SHA256 hash as `pbkdf2_sha256:<iterations>:<salt>:<hash>`.

    Colons instead of dollar signs, because docker compose interpolates `$` in env files.
    """
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{HASH_SCHEME}:{iterations}:{_b64(salt)}:{_b64(digest)}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, iterations, salt, expected = encoded.split(":")
        if scheme != HASH_SCHEME:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), _unb64(salt), int(iterations)
        )
        return hmac.compare_digest(digest, _unb64(expected))
    except (ValueError, TypeError):
        return False


def load_secret_key(configured: str | None, data_dir: Path) -> bytes:
    """Signing key: from the environment, else from `<data_dir>/secret_key` (created once)."""
    if configured:
        return configured.encode("utf-8")
    path = data_dir / SECRET_FILE
    if path.exists():
        return path.read_bytes().strip()
    data_dir.mkdir(parents=True, exist_ok=True)
    key = secrets.token_urlsafe(48).encode("ascii")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key)
    return key


class SessionSigner:
    """Stateless session tokens `<expiry>.<hmac>`; a new secret key logs everyone out."""

    def __init__(self, key: bytes, lifetime: int = SESSION_SECONDS) -> None:
        self._key = key
        self.lifetime = lifetime

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self._key, payload.encode("ascii"), hashlib.sha256).digest())

    def issue(self, now: float | None = None) -> str:
        expiry = str(int((time.time() if now is None else now) + self.lifetime))
        return f"{expiry}.{self._sign(expiry)}"

    def valid(self, token: str | None, now: float | None = None) -> bool:
        if not token or token.count(".") != 1:
            return False
        expiry, signature = token.split(".")
        if not expiry.isdigit() or not hmac.compare_digest(signature, self._sign(expiry)):
            return False
        return int(expiry) > (time.time() if now is None else now)


class ProfileSigner:
    """Profile tokens `<expiry>.<profile id>.<hmac>`.

    The signature also covers the profile's PIN hash: a changed PIN ends all other sessions.
    """

    def __init__(self, key: bytes, lifetime: int = PROFILE_SECONDS) -> None:
        self._key = key
        self.lifetime = lifetime

    def _sign(self, expiry: str, profile_id: int, pin_hash: str) -> str:
        payload = f"profile|{expiry}|{profile_id}|{pin_hash}"
        return _b64(hmac.new(self._key, payload.encode("utf-8"), hashlib.sha256).digest())

    def issue(self, profile_id: int, pin_hash: str, now: float | None = None) -> str:
        expiry = str(int((time.time() if now is None else now) + self.lifetime))
        return f"{expiry}.{profile_id}.{self._sign(expiry, profile_id, pin_hash)}"

    def read(
        self, token: str | None, pin_hashes: dict[int, str | None], now: float | None = None
    ) -> tuple[int, int] | None:
        """(profile id, seconds left) of a valid token, else None."""
        parts = (token or "").split(".")
        if len(parts) != 3 or not all(p.isascii() and p.isdigit() for p in parts[:2]):
            return None
        expiry, profile_id = parts[0], int(parts[1])
        pin_hash = pin_hashes.get(profile_id)
        if pin_hash is None or not hmac.compare_digest(
            parts[2].encode("utf-8"), self._sign(expiry, profile_id, pin_hash).encode("ascii")
        ):
            return None
        left = int(expiry) - int(time.time() if now is None else now)
        return (profile_id, left) if left > 0 else None


class LoginLimiter:
    """At most `max_failures` failed logins per client within `window` seconds."""

    def __init__(
        self,
        max_failures: int = 5,
        window: float = 900.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_failures = max_failures
        self.window = window
        self._clock = clock
        self._failures: dict[str, deque[float]] = {}

    def _recent(self, key: str) -> deque[float]:
        now = self._clock()
        failures = self._failures.setdefault(key, deque())
        while failures and now - failures[0] > self.window:
            failures.popleft()
        return failures

    def blocked(self, key: str) -> bool:
        return len(self._recent(key)) >= self.max_failures

    def retry_after(self, key: str) -> int:
        failures = self._recent(key)
        if not failures:
            return 0
        return max(1, int(self.window - (self._clock() - failures[0])) + 1)

    def fail(self, key: str) -> None:
        self._recent(key).append(self._clock())
        if len(self._failures) > 10_000:  # keep memory bounded under a spray of addresses
            self._failures = {k: v for k, v in self._failures.items() if v}

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


def safe_next(target: str | None) -> str:
    """Only same-site relative paths as redirect target after the login."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return "/"
    return target


def cross_site(origin: str | None, fetch_site: str | None, host: str | None) -> bool:
    """True for a state-changing request that another site triggered (CSRF)."""
    if fetch_site == "cross-site":
        return True
    if origin is None:
        return False
    if origin == "null":
        return True
    return urlsplit(origin).netloc.lower() != (host or "").lower()
