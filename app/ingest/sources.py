import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.ingest.jsonl import JSONL_KINDS, load_jsonl_file
from app.ingest.brewing_tips import load_brewing_tips_file
from app.ingest.markdown import extract_markdown_sections, load_markdown_file
from app.ingest.workbook import load_workbook_documents
from app.schemas import SearchDocument
from app.search.documents import stable_document_id

SEED_MARKDOWN_FILES = ("数据集说明.md", "采集作战手册.md")


@dataclass
class SourceBatch:
    input_paths: tuple[Path, ...]
    documents: list[SearchDocument]


def _read_youtube_metadata(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid YouTube metadata {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"invalid YouTube metadata {path}: expected a JSON object")
    url = data.get("source_url") or data.get("url")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        raise ValueError(f"invalid YouTube metadata {path}: source_url or url must be an HTTP(S) URL")
    return data


def _youtube_documents(video_id: str, source_path: Path, metadata_path: Path) -> list[SearchDocument]:
    metadata = _read_youtube_metadata(metadata_path)
    url = metadata.get("source_url") or metadata.get("url")
    base_title = metadata.get("title")
    if not isinstance(base_title, str) or not base_title.strip():
        base_title = video_id
    language = metadata.get("language")
    if not isinstance(language, str) or not language.strip():
        language = "zh" if any("\u3400" <= char <= "\u9fff" for char in source_path.read_text(encoding="utf-8")) else "en"

    documents = []
    text = source_path.read_text(encoding="utf-8")
    for number, heading, content in extract_markdown_sections(text):
        if not content:
            continue
        title = f"{base_title.strip()} · {heading}" if heading else base_title.strip()
        document_id = stable_document_id(f"youtube:{video_id}:{number}")
        documents.append(SearchDocument(
            document_id=document_id,
            document_type="handbook_section",
            title=title,
            content=content,
            language=language,
            source_url=url,
            assistant_eligible=True,
            source_id=f"youtube:{video_id}",
            metadata={
                **metadata,
                "source_path": f"youtube/{video_id}/source.md",
                "video_id": video_id,
                "heading_path": heading,
            },
        ))
    return documents


def load_source_documents(source_root: Path, *, include_managed: bool = True) -> dict[str, SourceBatch]:
    root = source_root.resolve()
    seed = root / "seed"
    batches: dict[str, SourceBatch] = {}
    from app.knowledge.store import Store, read_bundle
    store = Store(root)
    managed_sources = store.all()
    adopted = {source['origin_path']: source for source in managed_sources if source.get('origin_path')}

    def adopted_batch(path):
        source = adopted.get(path.relative_to(root).as_posix())
        if source:
            manifest = store.directory(source['id']) / 'source.json'
            return SourceBatch(input_paths=((path,) if path.exists() else ()) + (manifest,), documents=[])
        return None

    for filename, kind in JSONL_KINDS.items():
        path = seed / "jsonl" / filename
        batches[path.relative_to(root).as_posix()] = SourceBatch(
            input_paths=(path,), documents=load_jsonl_file(path, kind),
        )

    workbook_path = seed / "coffee_brewing_dataset_v0.1.xlsx"
    batches[workbook_path.relative_to(root).as_posix()] = SourceBatch(
        input_paths=(workbook_path,), documents=load_workbook_documents(workbook_path),
    )

    for filename in SEED_MARKDOWN_FILES:
        path = seed / filename
        batches[path.relative_to(root).as_posix()] = adopted_batch(path) or SourceBatch(
            input_paths=(path,), documents=load_markdown_file(path, seed),
        )

    # Retain both batch keys so a prior CLI ledger can retire moved records.
    # The root seed path is the exporter/deployment's current location.
    current_tips = seed / 'brewing_tips.jsonl'
    adopted_tips = [store.directory(source['id']) / 'source.json' for key, source in adopted.items()
                    if key in {'seed/brewing_tips.jsonl', 'seed/jsonl/brewing_tips.jsonl'}]
    for brewing_tips_path in (current_tips, seed / 'jsonl' / 'brewing_tips.jsonl'):
        selected = brewing_tips_path == current_tips or not current_tips.is_file()
        batches[brewing_tips_path.relative_to(root).as_posix()] = SourceBatch(
            input_paths=((brewing_tips_path,) if brewing_tips_path.is_file() else ()) + tuple(adopted_tips),
            documents=load_brewing_tips_file(brewing_tips_path) if selected and brewing_tips_path.is_file() and not adopted_tips else [],
        )

    youtube_root = root / "youtube"
    from app.knowledge.acquisition import normalize_youtube_url
    retired_youtube = {}
    for source in managed_sources:
        if source['kind'] == 'youtube':
            video_id, _ = normalize_youtube_url(source['url'])
            for source_id in {*source.get('legacy_source_ids', []), 'youtube:' + video_id}:
                retired_youtube.setdefault(source_id, []).append(store.directory(source['id']) / 'source.json')
    if youtube_root.is_dir():
        for video_dir in sorted(path for path in youtube_root.iterdir() if path.is_dir()):
            source_path = video_dir / "source.md"
            metadata_path = video_dir / "metadata.json"
            if not source_path.is_file():
                continue
            key = video_dir.relative_to(root).as_posix()
            retired_by = retired_youtube.get('youtube:' + video_dir.name, [])
            batches[key] = SourceBatch(
                input_paths=(source_path, metadata_path, *retired_by),
                documents=[] if retired_by else _youtube_documents(video_dir.name, source_path, metadata_path),
            )
    if include_managed:
        from app.knowledge.worker import documents_for
        from app.knowledge.processing import process_unit
        for source in managed_sources:
            directory = store.directory(source['id'])
            prepared = read_bundle(directory / 'prepared.json', {})
            results = prepared.get('results', {}) if prepared.get('revision') == source['revision'] else {}
            for unit in source['units']:
                label = unit.get('label')
                if label and label['input_hash'] == unit['input_hash']:
                    results[unit['id']] = dict(content=unit['content'], topics=label['topics'], status=label['status'], reason=label['note'])
                elif unit['id'] not in results:
                    results[unit['id']] = process_unit(unit, {}, None)
            paths = (directory / 'source.json',)
            if (directory / 'prepared.json').exists():
                paths += (directory / 'prepared.json',)
            batches[f"managed/{source['id']}"] = SourceBatch(paths, documents_for(source, results))
    return batches
