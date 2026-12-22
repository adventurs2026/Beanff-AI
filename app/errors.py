from dataclasses import dataclass

from fastapi.responses import JSONResponse


@dataclass
class LLMProviderError(Exception):
    code: str
    message: str
    status_code: int


MODEL_REQUIRED_MESSAGE = "A chat model is required. Please contact customer service."
MODEL_INVALID_MESSAGE = "The selected chat model is invalid or unavailable. Please contact customer service."


def api_error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )
