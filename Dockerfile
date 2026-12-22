FROM python:3.12-slim

WORKDIR /srv/beanff
COPY pyproject.toml uv.lock ./
COPY app ./app
COPY data/sources ./data/sources
RUN pip install --no-cache-dir uv && uv sync --no-dev --no-install-project

EXPOSE 8000
CMD ["sh", "-c", "uv run --no-sync python -m app.wait_for_search && exec uv run --no-sync uvicorn app.main:app --host 0.0.0.0 --port 8000"]
