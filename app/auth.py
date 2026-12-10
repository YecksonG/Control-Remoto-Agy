import base64
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request, WebSocket, WebSocketException, status

from app.config import get_settings

SESSION_COOKIE_NAME = "mewtwo_session"
SESSION_TTL_SECONDS = 30 * 24 * 3600
MAX_FAILED_ATTEMPTS = 8
LOCKOUT_SECONDS = 900
NOTIFY_TELEGRAM_BIN = Path("~/.local/bin/notify-telegram")


def hash_pin(pin: str, pin_salt: str, iterations: int = 200_000) -> str:
    """Hash a PIN using PBKDF2-HMAC-SHA256."""
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        pin.encode("utf-8"),
        pin_salt.encode("utf-8"),
        iterations,
    ).hex()
    return f"pbkdf2_sha256${iterations}${digest}"


def verify_pin(pin: str, pin_hash: str, pin_salt: str) -> bool:
    """Verify a PIN against either PBKDF2-HMAC-SHA256 or legacy SHA-256 hex hash."""
    if not pin or not pin_hash:
        return False

    if pin_hash.startswith("pbkdf2_sha256$"):
        parts = pin_hash.split("$")
        if len(parts) != 3:
            return False
        _, iter_str, expected_hex = parts
        try:
            iterations = int(iter_str)
        except ValueError:
            return False
        if iterations <= 0:
            return False
        computed = hashlib.pbkdf2_hmac(
            "sha256",
            pin.encode("utf-8"),
            pin_salt.encode("utf-8"),
            iterations,
        ).hex()
        return hmac.compare_digest(computed, expected_hex)

    computed = hashlib.sha256((pin + pin_salt).encode("utf-8")).hexdigest()
    return hmac.compare_digest(computed, pin_hash)


def create_session_token(
    secret: str, ttl_seconds: int = SESSION_TTL_SECONDS
) -> str:
    """Create a signed HMAC-SHA256 session token valid for `ttl_seconds`."""
    if not secret:
        raise ValueError("MEWTWO_SESSION_SECRET no configurado")

    payload = json.dumps(
        {
            "exp": int(time.time()) + ttl_seconds,
            "nonce": secrets.token_hex(16),
        },
        separators=(",", ":"),
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(
        secret.encode("utf-8"),
        encoded.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"{encoded}.{sig}"


def verify_session_token(token: str | None, secret: str) -> bool:
    """Verify an HMAC-SHA256 session token and check its expiration."""
    if not token or not secret or "." not in token:
        return False

    encoded, sig = token.split(".", 1)
    try:
        encoded_bytes = encoded.encode("ascii")
        sig_bytes = sig.encode("ascii")
    except UnicodeEncodeError:
        return False

    expected_sig = hmac.new(
        secret.encode("utf-8"),
        encoded_bytes,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig_bytes, expected_sig.encode("ascii")):
        return False

    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        payload_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        return False

    if not isinstance(payload, dict):
        return False
    exp = payload.get("exp", 0)
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return False
    return exp > time.time()


@dataclass
class _AttemptState:
    failures: int = 0
    locked_until: float = 0.0


class LoginRateLimiter:
    """In-memory per-IP rate limiter for PIN login attempts."""

    def __init__(
        self,
        max_attempts: int = MAX_FAILED_ATTEMPTS,
        lockout_seconds: int = LOCKOUT_SECONDS,
    ) -> None:
        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self._attempts: dict[str, _AttemptState] = {}

    def check_locked(self, ip: str, now: float | None = None) -> tuple[bool, int]:
        current = time.monotonic() if now is None else now
        state = self._attempts.get(ip)
        if state is None:
            return False, 0
        if state.locked_until > current:
            return True, max(1, int(state.locked_until - current))
        if state.locked_until > 0.0:
            self._attempts.pop(ip, None)
        return False, 0

    def record_failure(self, ip: str, now: float | None = None) -> tuple[bool, int]:
        current = time.monotonic() if now is None else now
        state = self._attempts.setdefault(ip, _AttemptState())
        if state.locked_until > 0.0 and state.locked_until <= current:
            state.failures = 0
            state.locked_until = 0.0
        state.failures += 1
        if state.failures >= self.max_attempts:
            state.locked_until = current + self.lockout_seconds
            return True, state.failures
        return False, state.failures

    def record_success(self, ip: str) -> None:
        self._attempts.pop(ip, None)

    def reset(self) -> None:
        self._attempts.clear()


rate_limiter = LoginRateLimiter()


def send_lockout_alert(ip: str) -> None:
    """Trigger a non-blocking Telegram alert when an IP is locked out."""
    bin_path = NOTIFY_TELEGRAM_BIN.expanduser()
    if not bin_path.is_file() or not os.access(bin_path, os.X_OK):
        return
    msg = (
        f"🚨 Alerta de seguridad Mewtwo: IP {ip} bloqueada {LOCKOUT_SECONDS}s "
        f"tras {MAX_FAILED_ATTEMPTS} intentos fallidos de PIN."
    )
    try:
        subprocess.Popen(
            [str(bin_path), msg],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def get_client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def require_auth(request: Request) -> str:
    """FastAPI HTTP dependency requiring a valid `mewtwo_session` cookie."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    settings = get_settings()
    if not verify_session_token(token, settings.session_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="No autenticado",
        )
    return "yg"


def require_ws_auth(websocket: WebSocket) -> str:
    """FastAPI WebSocket dependency reading `mewtwo_session` cookie ONLY."""
    token = websocket.cookies.get(SESSION_COOKIE_NAME)
    settings = get_settings()
    if not verify_session_token(token, settings.session_secret):
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
    return "yg"
