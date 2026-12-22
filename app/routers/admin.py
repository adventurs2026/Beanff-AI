from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from app.admin_access import COOKIE_NAME, check_origin, require_admin
from app.services import admin_auth, admin_settings
from app.settings import get_base_settings


router = APIRouter(tags=["admin"])
UI_DIR = Path(__file__).resolve().parents[1] / "ui"


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=1, max_length=1024)


@router.get("/admin/login", include_in_schema=False)
def login_page():
    return FileResponse(UI_DIR / "login.html")


def protected_page(request: Request, filename: str):
    try:
        require_admin(request)
    except HTTPException as exc:
        if exc.status_code == 401:
            return RedirectResponse("/admin/login", status_code=303)
        raise
    return FileResponse(UI_DIR / filename)


@router.get("/admin", include_in_schema=False)
def settings_page(request: Request):
    return protected_page(request, "admin.html")


@router.get("/admin/chat", include_in_schema=False)
def demo_page(request: Request):
    return protected_page(request, "index.html")


@router.get("/api/v1/admin/session")
def session_info(request: Request):
    settings = get_base_settings()
    session = admin_auth.get_session(settings, request.cookies.get(COOKIE_NAME, ""))
    if session is None:
        return {"authenticated": False, "configured": admin_auth.is_configured(settings)}
    return {"authenticated": True, "configured": True, **session}


@router.post("/api/v1/admin/login")
def login(body: LoginRequest, request: Request):
    settings = get_base_settings()
    origin = check_origin(request, settings)
    client_id = request.client.host if request.client else "unknown"
    result = admin_auth.login(settings, body.password, client_id)
    response = JSONResponse({"authenticated": True, "configured": True,
                             "csrf_token": result["csrf_token"], "expires_at": result["expires_at"]})
    lifetime = max(1, min(settings.admin_session_seconds, admin_auth.MAX_SESSION_SECONDS))
    response.set_cookie(COOKIE_NAME, result["token"], max_age=lifetime,
                        secure=settings.app_env == "production" or origin.startswith("https://"),
                        httponly=True, samesite="strict", path="/")
    return response


@router.post("/api/v1/admin/logout", dependencies=[Depends(require_admin)])
def logout(request: Request):
    admin_auth.logout(get_base_settings(), request.cookies.get(COOKIE_NAME, ""))
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(COOKIE_NAME, path="/")
    return response


@router.get("/api/v1/admin/settings", dependencies=[Depends(require_admin)])
async def read_settings():
    return await admin_settings.get_admin_settings()


@router.put("/api/v1/admin/settings", dependencies=[Depends(require_admin)])
async def update_settings(body: dict):
    return await admin_settings.save_admin_settings(body)


@router.get("/api/v1/admin/settings/status", dependencies=[Depends(require_admin)])
async def update_status():
    return await admin_settings.settings_status()


@router.get("/api/v1/admin/embedding-models", dependencies=[Depends(require_admin)])
async def embedding_models():
    return {"data": await admin_settings.list_embedding_models()}
