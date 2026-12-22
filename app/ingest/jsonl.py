import json
from pathlib import Path

from app.schemas import SearchDocument
from app.search.documents import build_jsonl_document

JSONL_KINDS = {
    "recipes.jsonl": "recipes",
    "principles.jsonl": "principles",
    "flavors.jsonl": "flavors",
    "sources.jsonl": "sources",
}


def load_jsonl_file(path: Path, kind: str) -> list[SearchDocument]:
    documents: list[SearchDocument] = []
    if not path.is_file():
        raise FileNotFoundError(f"required input file missing: {path}")
    with path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("line must contain a JSON object")
                documents.append(build_jsonl_document(kind, row))
            except Exception as exc:
                raise ValueError(f"{path}:{line_number}: {exc}") from exc
    return documents


def load_jsonl(root: Path) -> list[SearchDocument]:
    return [
        document
        for filename, kind in JSONL_KINDS.items()
        for document in load_jsonl_file(root / "jsonl" / filename, kind)
    ]
