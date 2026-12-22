import re
from pathlib import Path

from app.schemas import SearchDocument
from app.search.documents import build_handbook_document

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def extract_markdown_sections(text: str) -> list[tuple[int, str, str]]:
    headings: list[tuple[int, str]] = []
    sections: list[tuple[str, list[str]]] = []
    current_title = ""
    current_lines: list[str] = []
    for line in text.splitlines():
        match = HEADING.match(line)
        if match:
            if current_lines:
                sections.append((current_title, current_lines))
            level, heading = len(match.group(1)), match.group(2).strip()
            headings = [(depth, name) for depth, name in headings if depth < level]
            headings.append((level, heading))
            current_title, current_lines = " > ".join(name for _, name in headings), []
        else:
            current_lines.append(line)
    if current_lines:
        sections.append((current_title or "Introduction", current_lines))

    return [
        (number, title, "\n".join(lines).strip())
        for number, (title, lines) in enumerate(sections, start=1)
    ]


def load_markdown_file(path: Path, root: Path) -> list[SearchDocument]:
    text = path.read_text(encoding="utf-8")
    relative = path.relative_to(root).as_posix()
    documents = []
    for number, title, body in extract_markdown_sections(text):
        if not body:
            continue
        document_id = f"handbook:{relative}:{number}"
        documents.append(build_handbook_document(title, body, document_id, relative))
    return documents


def load_markdown_documents(root: Path) -> list[SearchDocument]:
    documents: list[SearchDocument] = []
    for filename in ("数据集说明.md", "采集作战手册.md"):
        path = root / filename
        if not path.is_file():
            raise FileNotFoundError(f"required input file missing: {path}")
        documents.extend(load_markdown_file(path, root))
    return documents
