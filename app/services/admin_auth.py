"""Single-administrator password authentication backed by private local files.

Account changes and failed attempts share a process-safe lock. Browser session
tokens are only retained as SHA-256 hashes.
"""

import hashlib
import hmac
from pathlib import Path
import re
import secrets
import time
from typing import Any

from fastapi import HTTPException

from app.settings import Settings
from app.state_files import StateFileError, locked_file, read_json, write_json


SCRYPT_N = 32768
SCRYPT_R = 8
SCRYPT_P = 1
ATTEMPT_WINDOW = 300
CLIENT_ATTEMPTS = 5
GLOBAL_ATTEMPTS = 50
MAX_SESSIONS = 8
MAX_SESSION_SECONDS = 3600
MAX_TRACKED_CLIENTS = 256


def _paths(settings: Settings) -> tuple[Path, Path]:
    directory = Path(settings.state_dir)
    return directory / "admin-auth.json", directory / "admin-auth.lock"


def _error(status: int, code: str, message: str, *, retry_after: int | None = None) -> HTTPException:
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return HTTPException(status_code=status, detail={"error": {"code": code, "message": message}}, headers=headers)


def _password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R,
                          p=SCRYPT_P, dklen=32, maxmem=128 * 1024 * 1024)


def _valid_password_shape(password: str) -> bool:
    if not isinstance(password, str) or not 12 <= len(password) <= 1024:
        return False
    try:
        password.encode("utf-8")
    except UnicodeError:
        return False
    return True


def _valid_window(value: Any) -> bool:
    return (isinstance(value, dict) and type(value.get("started_at")) is int
            and type(value.get("count")) is int and 0 <= value["count"] <= GLOBAL_ATTEMPTS)


def _valid_state(state: Any) -> bool:
    if not isinstance(state, dict) or state.get("version") != 1:
        return False
    password = state.get("password")
    if not isinstance(password, dict) or any(password.get(key) != expected for key, expected in
            [("algorithm", "scrypt"), ("n", SCRYPT_N), ("r", SCRYPT_R), ("p", SCRYPT_P)]):
        return False
    for key, size in [("salt", 32), ("digest", 64)]:
        if not isinstance(password.get(key), str) or not re.fullmatch(r"[0-9a-f]{%d}" % size, password[key]):
            return False
    sessions = state.get("sessions")
    if not isinstance(sessions, dict) or len(sessions) > MAX_SESSIONS:
        return False
    for key, session in sessions.items():
        if (not re.fullmatch(r"[0-9a-f]{64}", key) or not isinstance(session, dict)
                or not isinstance(session.get("csrf_token"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}", session["csrf_token"])
                or type(session.get("created_at")) is not int
                or type(session.get("expires_at")) is not int
                or not 0 < session["expires_at"] - session["created_at"] <= MAX_SESSION_SECONDS):
            return False
    attempts = state.get("attempts")
    if not isinstance(attempts, dict) or not _valid_window(attempts.get("global")):
        return False
    clients = attempts.get("clients")
    # Two adjacent global windows may contain different clients whose individual
    # windows overlap; do not mistake that legitimate state for a corrupt file.
    return (isinstance(clients, dict) and len(clients) <= MAX_TRACKED_CLIENTS
            and all(re.fullmatch(r"[0-9a-f]{64}", key) and _valid_window(value)
                    for key, value in clients.items()))


def _read_state(path: Path) -> dict[str, Any] | None:
    try:
        state = read_json(path, None)
    except (StateFileError, OSError, ValueError, TypeError):
        return None
    return state if _valid_state(state) else None


def is_configured(settings: Settings) -> bool:
    path, lock = _paths(settings)
    try:
        with locked_file(lock):
            return _read_state(path) is not None
    except OSError:
        return False


def setup_account(settings: Settings, password: str, *, reset: bool = False) -> None:
    """Create credentials, or explicitly replace them and revoke all sessions."""
    if not _valid_password_shape(password):
        raise ValueError("Choose an administrator password between 12 and 1024 characters.")
    path, lock = _paths(settings)
    with locked_file(lock):
        if path.exists() and not reset:
            raise ValueError("Administrator credentials already exist. Use --reset to replace them.")
        salt = secrets.token_bytes(16)
        state = {
            "version": 1,
            "password": {"algorithm": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P,
                         "salt": salt.hex(), "digest": _password_digest(password, salt).hex()},
            "sessions": {},
            "attempts": {"global": {"started_at": int(time.time()), "count": 0}, "clients": {}},
        }
        write_json(path, state)


def _prune(state: dict[str, Any], now: int) -> None:
    state["sessions"] = {key: value for key, value in state["sessions"].items()
                         if value["expires_at"] > now}
    attempts = state["attempts"]
    attempts["clients"] = {key: value for key, value in attempts["clients"].items()
                           if now - value["started_at"] < ATTEMPT_WINDOW}
    if now - attempts["global"]["started_at"] >= ATTEMPT_WINDOW:
        attempts["global"] = {"started_at": now, "count": 0}


def login(settings: Settings, password: str, client_id: str) -> dict[str, Any]:
    path, lock = _paths(settings)
    with locked_file(lock):
        state = _read_state(path)
        if state is None:
            raise _error(503, "admin_not_configured", "Administrator sign-in is unavailable. Run server account setup.")
        now = int(time.time())
        _prune(state, now)
        client_key = hashlib.sha256(str(client_id).encode("utf-8")).hexdigest()
        attempts = state["attempts"]
        client_window = attempts["clients"].get(client_key, {"started_at": now, "count": 0})
        limited = [window for window, limit in [(client_window, CLIENT_ATTEMPTS),
                                               (attempts["global"], GLOBAL_ATTEMPTS)]
                   if window["count"] >= limit]
        if limited:
            wait = max(1, max(window["started_at"] + ATTEMPT_WINDOW - now for window in limited))
            raise _error(429, "admin_login_limited", "Too many sign-in attempts. Try again later.", retry_after=wait)

        valid_password_shape = _valid_password_shape(password)
        supplied_digest = _password_digest(password if valid_password_shape else "", bytes.fromhex(state["password"]["salt"]))
        password_ok = hmac.compare_digest(supplied_digest, bytes.fromhex(state["password"]["digest"]))
        if not valid_password_shape or not password_ok:
            client_window["count"] += 1
            attempts["clients"][client_key] = client_window
            attempts["global"]["count"] += 1
            write_json(path, state)
            raise _error(401, "admin_login_failed", "The administrator password is invalid.")

        token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        lifetime = max(1, min(int(settings.admin_session_seconds), MAX_SESSION_SECONDS))
        expires_at = now + lifetime
        attempts["clients"].pop(client_key, None)
        while len(state["sessions"]) >= MAX_SESSIONS:
            oldest = min(state["sessions"], key=lambda key: state["sessions"][key]["created_at"])
            del state["sessions"][oldest]
        state["sessions"][hashlib.sha256(token.encode("ascii")).hexdigest()] = {
            "created_at": now, "csrf_token": csrf_token, "expires_at": expires_at,
        }
        write_json(path, state)
        return {"token": token, "csrf_token": csrf_token, "expires_at": expires_at}


def _token_key(token: str) -> str | None:
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def get_session(settings: Settings, token: str) -> dict[str, Any] | None:
    key = _token_key(token)
    if key is None:
        return None
    path, lock = _paths(settings)
    with locked_file(lock):
        state = _read_state(path)
        if state is None:
            return None
        session = state["sessions"].get(key)
        if session is None:
            return None
        if session["expires_at"] <= int(time.time()):
            del state["sessions"][key]
            write_json(path, state)
            return None
        return {"csrf_token": session["csrf_token"], "expires_at": session["expires_at"]}


def logout(settings: Settings, token: str) -> None:
    key = _token_key(token)
    if key is None:
        return
    path, lock = _paths(settings)
    with locked_file(lock):
        state = _read_state(path)
        if state is not None and state["sessions"].pop(key, None) is not None:
            write_json(path, state)
