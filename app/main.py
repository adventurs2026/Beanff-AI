import logging
from pathlib import Path
import re
import uuid
from time import perf_counter
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from app.errors import MODEL_INVALID_MESSAGE, MODEL_REQUIRED_MESSAGE
from app.routers.api import router as api_router
from app.routers.assistant import router as assistant_router
from app.routers.health import router as health_router
from app.routers.admin import router as admin_router
from app.routers.knowledge_admin import router as knowledge_admin_router
from app.routers.knowledge_vpn import router as knowledge_vpn_router
from app.settings import get_base_settings, get_settings
from app.state_files import StateFileError
from app.services.assistant_checkpoints import close_assistant_graphs, open_assistant_graph

settings = get_base_settings()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s %(message)s",
    force=True,
)
@asynccontextmanager
async def lifespan(_app: FastAPI):
    await open_assistant_graph(get_settings())
    try:
        yield
    finally:
        await close_assistant_graphs()


app = FastAPI(title="BeanFF Brewing API", version=settings.app_version, lifespan=lifespan)
UI_DIR = Path(__file__).parent / "ui"


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = "-"
        return True


for handler in logging.getLogger().handlers:
    handler.addFilter(RequestIdFilter())
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Request-ID"],
)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    supplied_id = request.headers.get("X-Request-ID", "")
    request_id = supplied_id if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", supplied_id) else str(uuid.uuid4())
    request.state.request_id = request_id
    started = perf_counter()
    logging.getLogger("app.http").info(
        "request_started method=%s path=%s", request.method, request.url.path,
        extra={"request_id": request_id},
    )
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    if request.url.path.startswith(("/admin", "/api/v1/admin")) or request.url.path in {
        "/api/v1/assistant/chat", "/api/v1/assistant/chat/ui/stream",
    }:
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self' https://openrouter.ai; "
            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
    logging.getLogger("app.http").info(
        "response_headers_sent status=%s elapsed_ms=%.1f",
        response.status_code, (perf_counter() - started) * 1000,
        extra={"request_id": request_id},
    )
    return response


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException) -> JSONResponse:
    logging.getLogger("app.http").warning(
        "http_error status=%d", exc.status_code,
        extra={"request_id": getattr(request.state, "request_id", "-")},
    )
    detail = exc.detail
    body = detail if isinstance(detail, dict) and "error" in detail else {
        "error": {"code": "http_error", "message": str(detail)}
    }
    return JSONResponse(status_code=exc.status_code, content=body, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    logging.getLogger("app.http").warning(
        "request_validation_failed error_count=%d", len(exc.errors()),
        extra={"request_id": getattr(request.state, "request_id", "-")},
    )
    model_error = next((error for error in exc.errors() if error.get("loc") == ("body", "model")), None)
    if model_error:
        required = model_error["type"] in {"missing", "model_required"}
        return JSONResponse(status_code=422, content={"error": {
            "code": "model_required" if required else "model_invalid",
            "message": MODEL_REQUIRED_MESSAGE if required else MODEL_INVALID_MESSAGE,
        }})
    return JSONResponse(status_code=422, content={
        "error": {"code": "invalid_request", "message": "Request validation failed."}
    })


@app.exception_handler(Exception)
async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logging.getLogger("app.http").error(
        "unexpected_request_error error_type=%s", type(exc).__name__,
        extra={"request_id": getattr(request.state, "request_id", "-")},
    )
    return JSONResponse(status_code=500, content={
        "error": {"code": "internal_error", "message": "An unexpected server error occurred."}
    })


@app.exception_handler(StateFileError)
async def state_error_handler(request: Request, exc: StateFileError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"error": {
        "code": "state_unavailable", "message": "Saved server settings are unavailable. Check the server state files."
    }})


@app.get("/ui-assets/{filename}", include_in_schema=False)
async def ui_asset(filename: str) -> FileResponse:
    if filename not in {
        "chat.css", "chat.js", "admin.css", "admin.js", "login.js",
        "knowledge.css", "knowledge.js", "knowledge-review.css", "knowledge-review.js",
    }:
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(UI_DIR / filename)


@app.get("/", include_in_schema=False)
async def chat_page():
    return RedirectResponse("/admin", status_code=303)


app.include_router(health_router)
app.include_router(api_router, prefix="/api/v1")
app.include_router(assistant_router, prefix="/api/v1")
app.include_router(admin_router)
app.include_router(knowledge_admin_router)
app.include_router(knowledge_vpn_router)
