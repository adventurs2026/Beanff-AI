"""Authentication and same-origin checks shared by admin and demo routes."""

import hmac
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.services import admin_auth
from app.settings import get_base_settings

COOKIE_NAME = "beanff_admin_session"


def reject(code: str, message: str, status: int):
    raise HTTPException(status_code=status, detail={"error": {"code": code, "message": message}})


def _validated_origin(value: str, settings) -> str:
    try:
        url = urlsplit(value)
        # Validate malformed ports as well as malformed host syntax.
        url.port
    except ValueError:
        reject("admin_not_configured", "Configure exact backend origins in ADMIN_PUBLIC_URL and ADMIN_ALLOWED_ORIGINS.", 503)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password
            or url.path not in {"", "/"} or url.query or url.fragment
            or (settings.app_env == "production" and url.scheme != "https")):
        reject("admin_not_configured", "Configure exact backend HTTPS origins in ADMIN_PUBLIC_URL and ADMIN_ALLOWED_ORIGINS.", 503)
    return f"{url.scheme}://{url.netloc}"


def admin_origin(settings) -> str:
    return _validated_origin(settings.admin_public_url, settings)


def admin_origins(settings) -> set[str]:
    return {admin_origin(settings), *(
        _validated_origin(value.strip(), settings)
        for value in settings.admin_allowed_origins.split(",") if value.strip()
    )}


def check_origin(request: Request, settings) -> str:
    origin = request.headers.get("origin", "")
    if origin not in admin_origins(settings):
        reject("origin_rejected", "Open the admin page using its configured backend address.", 403)
    return origin


def require_admin(request: Request) -> dict:
    settings = get_base_settings()
    session = admin_auth.get_session(settings, request.cookies.get(COOKIE_NAME, ""))
    if session is None:
        reject("admin_unauthorized", "Sign in with your admin password.", 401)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        check_origin(request, settings)
        supplied_csrf = request.headers.get("x-csrf-token", "")
        if not supplied_csrf.isascii() or not hmac.compare_digest(supplied_csrf, session["csrf_token"]):
            reject("csrf_rejected", "Refresh the admin page before trying again.", 403)
    return session
