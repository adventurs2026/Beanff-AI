import argparse
import hashlib
import sys
from pathlib import Path

from app.ingest.sources import SourceBatch, load_source_documents
from app.ingest.state import (
    load_document_ids, load_manifest, save_document_ids, save_manifest, sha256_file,
)
from app.search.client import get_client
from app.search.indexer import delete_documents_by_ids, ensure_index, upsert_documents
from app.settings import get_settings
from app.state_files import locked_file


def default_source_root() -> Path:
    for directory in (Path.cwd(), *Path.cwd().parents):
        if (directory / "pyproject.toml").is_file() and (directory / "app").is_dir():
            return directory / "data" / "sources"
    backend_root = Path(__file__).resolve().parents[2]
    return backend_root / "data" / "sources"


def _batch_digest(source_root: Path, batch: SourceBatch) -> str:
    digest = hashlib.sha256()
    for path in sorted(batch.input_paths, key=lambda item: item.relative_to(source_root).as_posix()):
        relative_path = path.relative_to(source_root).as_posix()
        digest.update(relative_path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(bytes.fromhex(sha256_file(path)))
    return digest.hexdigest()


def _validate_unique_document_ids(batches: dict[str, SourceBatch]) -> None:
    ids = [document.document_id for batch in batches.values() for document in batch.documents]
    if len(ids) != len(set(ids)):
        seen: set[str] = set()
        duplicates: set[str] = set()
        for document_id in ids:
            if document_id in seen:
                duplicates.add(document_id)
            seen.add(document_id)
        raise ValueError(f"duplicate stable document IDs: {sorted(duplicates)[:10]}")


def _rebuild_index(client, settings, manifest_path: Path, document_ids_path: Path) -> None:
    try:
        task = client.delete_index(settings.meili_index_uid)
        client.wait_for_task(task.task_uid, timeout_in_ms=120_000)
    except Exception as exc:
        if getattr(exc, "code", "") != "index_not_found":
            raise
    save_manifest(manifest_path, {})
    save_document_ids(document_ids_path, {})


def _main() -> None:
    parser = argparse.ArgumentParser(description="Import BeanFF brewing knowledge into Meilisearch")
    parser.add_argument(
        "--input-root", type=Path, default=None,
        help="source root containing seed/ and optionally youtube/ (defaults to backend/data/sources)",
    )
    parser.add_argument("--rebuild", action="store_true", help="delete and recreate the configured search index")
    args = parser.parse_args()
    try:
        source_root = (args.input_root or default_source_root()).resolve()
        batches = load_source_documents(source_root)
        _validate_unique_document_ids(batches)

        settings = get_settings()
        client = get_client(settings)
        manifest_path = source_root.parent / "state" / "ingested-files.json"
        document_ids_path = source_root.parent / "state" / "ingested-document-ids.json"
        if args.rebuild:
            _rebuild_index(client, settings, manifest_path, document_ids_path)
            manifest: dict[str, str] = {}
            document_ids_by_source: dict[str, list[str]] = {}
        else:
            manifest = load_manifest(manifest_path)
            document_ids_by_source = load_document_ids(document_ids_path)

        index = ensure_index(client, settings)
        summary = {
            "read_count": 0, "uploaded_count": 0, "deleted_count": 0,
            "skipped_count": 0, "error_count": 0,
        }
        summary["read_count"] = sum(len(batch.documents) for batch in batches.values())

        for source_key, batch in batches.items():
            digest = _batch_digest(source_root, batch)
            if not args.rebuild and manifest.get(source_key) == digest:
                summary["skipped_count"] += len(batch.documents)
                continue
            uploaded = upsert_documents(client, batch.documents, index)
            summary["uploaded_count"] += uploaded["uploaded_count"]
            current_ids = [document.document_id for document in batch.documents]
            previous_ids = set(document_ids_by_source.get(source_key, []))
            current_id_set = set(current_ids)
            stale_ids = sorted(previous_ids - current_id_set)
            summary["deleted_count"] += delete_documents_by_ids(client, stale_ids, index)
            document_ids_by_source[source_key] = current_ids
            save_document_ids(document_ids_path, document_ids_by_source)
            manifest[source_key] = digest
            save_manifest(manifest_path, manifest)

        print(" ".join(f"{key}={value}" for key, value in summary.items()))
    except Exception as exc:
        print(f"ingest failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def main() -> None:
    # The CLI and independent worker must never publish competing index changes.
    settings = get_settings()
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--input-root', type=Path, default=None)
    args, _ = parser.parse_known_args()
    root = (args.input_root or default_source_root()).resolve()
    with locked_file(root / '.knowledge.lock'), locked_file(settings.state_dir / 'knowledge-index.lock'):
        from app.runtime_config import read_state
        if read_state(settings).pending:
            print('Wait for the embedding settings update before importing.', file=sys.stderr)
            raise SystemExit(1)
        _main()
