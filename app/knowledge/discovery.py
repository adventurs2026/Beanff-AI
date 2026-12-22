"""Adopt loose source documents into portable, reviewed source bundles."""
from pathlib import Path

from app.knowledge.formats import SUPPORTED_EXTENSIONS
from app.knowledge.store import MAX_UPLOAD, digest, read_bundle

# These structured catalog files have domain-specific recipe/principle loaders.
# YouTube's own folder is handled by the URL acquisition pipeline.
CURATED = {f'seed/jsonl/{name}.jsonl' for name in ('recipes', 'principles', 'flavors', 'sources')}
SEED_MARKDOWN = {'seed/数据集说明.md', 'seed/采集作战手册.md'}
TIP_PATHS = {'seed/brewing_tips.jsonl', 'seed/jsonl/brewing_tips.jsonl'}


def discover_files(store, state_dir: Path) -> list[str]:
    errors = []
    state_root = state_dir.resolve()
    if not store.root.is_dir() or store.root.resolve().is_relative_to(state_root):
        return errors
    existing = {s.get('origin_path'): s for s in store.all() if s.get('origin_path')}
    current_tips = (store.root / 'seed/brewing_tips.jsonl').is_file() or 'seed/brewing_tips.jsonl' in existing
    for directory, folders, filenames in store.root.walk(follow_symlinks=False):
        folders[:] = sorted(name for name in folders if not name.startswith('.')
                            and name not in {'managed', 'youtube', 'state', 'tmp', '__pycache__', 'node_modules'}
                            and not (directory / name).resolve().is_relative_to(state_root)
                            and not (directory / name).is_symlink() and not (directory / name).is_junction())
        for filename in sorted(filenames):
            path = directory / filename
            relative = path.relative_to(store.root).as_posix()
            if filename.startswith('.') or path.suffix.lower() not in SUPPORTED_EXTENSIONS or relative in CURATED:
                continue
            if relative == 'seed/jsonl/brewing_tips.jsonl' and current_tips:
                continue
            try:
                if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(store.root.resolve()):
                    continue
                with path.open('rb') as stream:
                    data = stream.read(MAX_UPLOAD + 1)
                if len(data) > MAX_UPLOAD:
                    raise ValueError('Source exceeds 10 MiB.')
                previous = existing.get(relative)
                if previous and previous.get('discovered_hash') == digest(data):
                    continue
                legacy_ids = []
                legacy_sources = []
                if relative in SEED_MARKDOWN:
                    from app.ingest.markdown import load_markdown_file
                    legacy_ids = [d.document_id for d in load_markdown_file(path, store.root / 'seed')]
                    # Retire old sections too, including ones removed from the file
                    # since the last legacy CLI import.
                    ledger = read_bundle(state_dir / 'ingested-document-ids.json', {})
                    legacy_ids.extend(ledger.get(relative, []))
                if relative in TIP_PATHS:
                    legacy_sources = ['wordpress-brewing-tips']
                store.upload(filename, data, origin_path=relative,
                             origin_key='seed/brewing_tips.jsonl' if relative in TIP_PATHS else relative,
                             legacy_document_ids=legacy_ids, legacy_source_ids=legacy_sources)
            except Exception as exc:
                errors.append(f'{relative}: {type(exc).__name__}; fix the source file and it will be scanned again.')
    return errors
