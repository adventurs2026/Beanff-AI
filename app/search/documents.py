import hashlib
import re
from typing import Any

from app.schemas import SearchDocument


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value).strip()


def _content(record: dict[str, Any]) -> str:
    return "\n".join(f"{key}: {_text(value)}" for key, value in record.items() if value not in (None, ""))


def _url(record: dict[str, Any]) -> str | None:
    for key in ("source_url", "url"):
        value = _text(record.get(key))
        if value.startswith(("https://", "http://")):
            return value
    return None


def _confidence(record: dict[str, Any]) -> str | None:
    value = _text(record.get("confidence"))
    return value or None


def stable_document_id(value: str) -> str:
    """Return a deterministic Meilisearch-safe identifier."""
    slug = re.sub(r"-+", "-", re.sub(r"[^A-Za-z0-9_-]+", "-", value)).strip("-")
    if slug == value:
        return value
    suffix = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
    return f"{slug[:480] or 'doc'}-{suffix}"


def build_jsonl_document(kind: str, record: dict[str, Any]) -> SearchDocument:
    if kind == "recipes":
        doc_type, key = "recipe", _text(record.get("recipe_id"))
        title = _text(record.get("method")) or key
    elif kind == "principles":
        doc_type, key = "principle", _text(record.get("principle_id"))
        title = _text(record.get("title")) or key
    elif kind == "sources":
        doc_type, key = "source", _text(record.get("source_id"))
        title = _text(record.get("name")) or key
    elif kind == "flavors":
        doc_type = "flavor_term"
        term = _text(record.get("term_en") or record.get("term_zh"))
        slug = re.sub(r"[^a-z0-9]+", "-", term.casefold()).strip("-") or "unknown"
        key, title = f"flavor:{slug}", " / ".join(filter(None, (_text(record.get("term_en")), _text(record.get("term_zh")))))
    else:
        raise ValueError(f"unsupported JSONL kind: {kind}")
    if not key:
        raise ValueError(f"missing stable ID for {kind} record")
    language = "zh" if any("\u3400" <= char <= "\u9fff" for char in title) else "en"
    return SearchDocument(
        document_id=stable_document_id(key),
        document_type=doc_type,
        title=title,
        content=_content(record),
        language=language,
        source_url=_url(record),
        confidence=_confidence(record),
        contested=bool(record.get("contested", False)),
        assistant_eligible=kind in {"recipes", "principles", "flavors"},
        source_id=_text(record.get("source_id")) or None,
        method_family=_text(record.get("method_family")) or None,
        method=_text(record.get("method")) or None,
        brewer_device=_text(record.get("brewer_device")) or None,
        metadata=record,
    )


def build_table_document(kind: str, title: str, row: dict[str, Any], document_id: str) -> SearchDocument:
    return SearchDocument(
        document_id=stable_document_id(document_id),
        document_type=kind,
        title=title,
        content=_content(row),
        language="zh",
        assistant_eligible=False,
        metadata=row,
    )


def build_handbook_document(title: str, content: str, document_id: str, source_path: str) -> SearchDocument:
    urls = re.findall(r"https?://[^\s)\]]+", content)
    relevant_sections = ("冲煮配方", "科学原理", "风味语料", "矛盾点")
    eligible = source_path == "数据集说明.md" and any(section in title for section in relevant_sections)
    return SearchDocument(
        document_id=stable_document_id(document_id),
        document_type="handbook_section",
        title=title,
        content=content,
        language="zh",
        source_url=urls[0].rstrip(".,") if urls else None,
        assistant_eligible=eligible,
        metadata={"source_path": source_path, "heading_path": title},
    )
