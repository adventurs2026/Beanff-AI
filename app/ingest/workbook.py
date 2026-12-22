from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from app.search.documents import build_table_document
from app.schemas import SearchDocument


def _table_rows(sheet: Any) -> list[dict[str, Any]]:
    rows = sheet.iter_rows(values_only=True)
    headers = next(rows, None)
    if not headers:
        raise ValueError(f"empty worksheet: {sheet.title}")
    names = [str(value).strip() if value is not None else "" for value in headers]
    if not any(names):
        raise ValueError(f"missing column headers: {sheet.title}")
    result = []
    for values in rows:
        if not any(value is not None for value in values):
            continue
        result.append({names[i] or f"column_{i + 1}": value for i, value in enumerate(values) if i < len(names)})
    return result


def load_workbook_documents(path: Path) -> list[SearchDocument]:
    workbook = load_workbook(path, read_only=True, data_only=True)
    if len(workbook.worksheets) < 7:
        raise ValueError("workbook must include the quality log and field dictionary sheets")
    quality_sheet, field_sheet = workbook.worksheets[5], workbook.worksheets[6]
    documents: list[SearchDocument] = []
    try:
        for row in _table_rows(quality_sheet):
            title = "質檢紀錄 " + " / ".join(str(v) for v in list(row.values())[:2] if v is not None)
            key = "quality:" + ":".join(str(v) for v in list(row.values())[:4])
            documents.append(build_table_document("quality_note", title, row, key))
        for row in _table_rows(field_sheet):
            table_name = str(row.get("表") or "unknown").strip()
            field_name = str(row.get("字段") or "unknown").strip()
            document_id = f"field:{table_name}:{field_name}"
            documents.append(build_table_document("field_definition", f"{table_name} · 字段定义 {field_name}", row, document_id))
    finally:
        workbook.close()
    return documents
