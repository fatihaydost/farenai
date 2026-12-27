"""Settings and sign-in sessions for a self-hosted FarenAI (``faren serve``).

One person signs in with one password. A session is a signed, expiring cookie value, so a
restart does not sign anyone out. The signing key is derived from the password: changing the
password ends every session.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PASSWORD_ENV: str = "FAREN_PASSWORD"
PUBLIC_URL_ENV: str = "FAREN_PUBLIC_URL"
UI_DIR_ENV: str = "FAREN_UI_DIR"
RUN_DIR_ENV: str = "FAREN_RUN_DIR"
SALT_FILENAME: str = "session_salt"
MIN_PASSWORD_LENGTH: int = 12
SESSION_TTL_S: int = 30 * 24 * 3600
MAX_FAILED_SIGN_INS: int = 10
FAILED_SIGN_IN_WINDOW_S: float = 60.0

_DEFAULT_PORTS: Mapping[str, int] = {"http": 80, "https": 443}
_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_SALT_BYTES: int = 32


class HostingConfigError(ValueError):
    """The server cannot start with the given settings."""


def normalize_public_origin(url: str) -> str:
    """Return ``scheme://host[:port]`` as a browser writes it in ``Origin``."""
    cleaned = url.strip()
    try:
        parts = urlsplit(cleaned)
        port = parts.port
    except ValueError as exc:
        raise HostingConfigError(f"{PUBLIC_URL_ENV} is not a valid address: {cleaned!r}") from exc
    host = (parts.hostname or "").lower()
    if (
        parts.scheme not in _DEFAULT_PORTS
        or _HOSTNAME.fullmatch(host) is None
        or parts.username is not None
        or parts.password is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise HostingConfigError(
            f"{PUBLIC_URL_ENV} must look like https://faren.example.com, got {cleaned!r}"
        )
    if port is None or port == _DEFAULT_PORTS[parts.scheme]:
        return f"{parts.scheme}://{host}"
    return f"{parts.scheme}://{host}:{port}"


@dataclass(frozen=True, slots=True)
class HostingSettings:
    """Validated settings of ``faren serve``."""

    password: str
    public_origins: frozenset[str]
    ui_dir: Path | None = None
    run_dir: Path | None = None

    def __repr__(self) -> str:
        return f"HostingSettings(public_origins={sorted(self.public_origins)!r})"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> HostingSettings:
        source = os.environ if env is None else env
        password = source.get(PASSWORD_ENV, "")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise HostingConfigError(
                f"Set {PASSWORD_ENV} to a password of at least {MIN_PASSWORD_LENGTH} characters. "
                "FarenAI does not start on a server without one."
            )
        origins = frozenset(
            normalize_public_origin(item)
            for item in source.get(PUBLIC_URL_ENV, "").split(",")
            if item.strip()
        )
        if not origins:
            raise HostingConfigError(
                f"Set {PUBLIC_URL_ENV} to the address you will open in the browser."
            )
        ui_dir = source.get(UI_DIR_ENV, "").strip()
        run_dir = source.get(RUN_DIR_ENV, "").strip()
        if ui_dir and not (Path(ui_dir) / "index.html").is_file():
            raise HostingConfigError(f"{UI_DIR_ENV} has no index.html: {ui_dir}")
        return cls(
            password=password,
            public_origins=origins,
            ui_dir=Path(ui_dir) if ui_dir else None,
            run_dir=Path(run_dir) if run_dir else None,
        )


def load_or_create_salt(path: Path) -> bytes:
    """Read the session salt, creating it with mode ``0600`` on the first start."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        salt = path.read_bytes()
        if len(salt) != _SALT_BYTES:
            raise HostingConfigError(f"{path} is damaged; delete it and start again") from None
        return salt
    salt = secrets.token_bytes(_SALT_BYTES)
    with os.fdopen(fd, "wb") as handle:
        handle.write(salt)
    return salt


class SessionSigner:
    """Checks the password and issues and verifies session values."""

    def __init__(
        self,
        password: str,
        salt: bytes,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
        self._password_digest = self._digest(password)
        self._clock = clock
        self._failures: deque[float] = deque()

    def _digest(self, value: str) -> bytes:
        return hmac.new(self._key, b"password\0" + value.encode(), hashlib.sha256).digest()

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key, b"session\0" + payload.encode(), hashlib.sha256).hexdigest()

    def retry_after_s(self) -> int:
        """Seconds to wait before another attempt; ``0`` when one is allowed now."""
        now = self._clock()
        while self._failures and now - self._failures[0] >= FAILED_SIGN_IN_WINDOW_S:
            self._failures.popleft()
        if len(self._failures) < MAX_FAILED_SIGN_INS:
            return 0
        return max(1, int(FAILED_SIGN_IN_WINDOW_S - (now - self._failures[0])))

    def sign_in(self, password: str) -> str | None:
        """Return a new session value, or ``None`` for a wrong password."""
        if not hmac.compare_digest(self._digest(password), self._password_digest):
            self._failures.append(self._clock())
            return None
        payload = f"{int(self._clock()) + SESSION_TTL_S}.{secrets.token_hex(16)}"
        return f"{payload}.{self._sign(payload)}"

    def verify(self, value: str) -> bool:
        payload, _, signature = value.rpartition(".")
        if not payload or not value.isascii():
            return False
        if not hmac.compare_digest(self._sign(payload), signature):
            return False
        return int(payload.split(".", 1)[0]) > self._clock()
