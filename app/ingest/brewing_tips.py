import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.schemas import SearchDocument
from app.search.documents import stable_document_id


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _language(title: str, content: str, supplied: Any) -> str:
    language = _text(supplied).lower()
    if language in {"en", "zh"}:
        return language
    return "zh" if any("\u3400" <= char <= "\u9fff" for char in f"{title}\n{content}") else "en"


def build_brewing_tip_document(record: dict[str, Any]) -> SearchDocument:
    tip_id = _text(record.get("tip_id"))
    title = _text(record.get("title"))
    content = _text(record.get("content"))
    if not tip_id:
        raise ValueError("missing stable tip_id")
    if not title:
        raise ValueError("missing title")
    if not content:
        raise ValueError("missing searchable content")

    source_url = _text(record.get("source_url"))
    if source_url:
        parsed_url = urlparse(source_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ValueError("source_url must be an HTTP(S) URL")
    method = record.get("method")
    method_name = _text(method.get("name")) if isinstance(method, dict) else ""
    product_id = record.get("product_id")

    return SearchDocument(
        document_id=stable_document_id(f"wordpress-brewing-tip:{tip_id}"),
        document_type="handbook_section",
        title=title,
        content=content,
        language=_language(title, content, record.get("language")),
        source_url=source_url or None,
        assistant_eligible=True,
        source_id="wordpress-brewing-tips",
        method=method_name or None,
        metadata={
            **record,
            "product_id": product_id,
            "source": "wordpress_brewing_guides",
        },
    )


def load_brewing_tips_file(path: Path) -> list[SearchDocument]:
    documents: list[SearchDocument] = []
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError("line must contain a JSON object")
                documents.append(build_brewing_tip_document(record))
            except Exception as exc:
                raise ValueError(f"{path}:{line_number}: {exc}") from exc
    return documents
