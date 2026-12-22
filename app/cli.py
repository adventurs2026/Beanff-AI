from app.main import app


def serve() -> None:
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
