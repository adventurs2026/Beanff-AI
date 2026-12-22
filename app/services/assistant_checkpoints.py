"""Application-lifetime LangGraph and async SQLite checkpointer management."""

import asyncio
import os
from pathlib import Path
from typing import Any

import aiosqlite
from app.settings import Settings

# LangGraph's default MsgPack deserializer is restricted before importing savers.
os.environ.setdefault("LANGGRAPH_STRICT_MSGPACK", "true")

_lock = asyncio.Lock()
_connections: dict[str, aiosqlite.Connection] = {}
_graphs: dict[str, Any] = {}
_ephemeral_graphs: dict[str, Any] = {}


def _key(settings: Settings) -> str:
    return str((settings.state_dir / "assistant-checkpoints.sqlite3").resolve())


async def open_assistant_graph(settings: Settings, *, persistent: bool = True) -> Any:
    key = _key(settings)
    async with _lock:
        if persistent and key in _graphs:
            return _graphs[key]
        if not persistent and key in _ephemeral_graphs:
            return _ephemeral_graphs[key]
        from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        from app.services.assistant_workflow import build_assistant_graph

        if not persistent:
            graph = build_assistant_graph(None)
            _ephemeral_graphs[key] = graph
            return graph

        path = Path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(descriptor)
        os.chmod(path, 0o600)
        connection = await aiosqlite.connect(key, timeout=5.0)
        try:
            connection.row_factory = aiosqlite.Row
            saver = AsyncSqliteSaver(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=[
                ("app.schemas", "BrewContext"),
                ("app.services.assistant_slots", "CoffeeIntent"),
            ]))
            await saver.setup()
            async with connection.execute("PRAGMA busy_timeout = 5000"):
                pass
            async with connection.execute("PRAGMA journal_mode = WAL") as cursor:
                await cursor.fetchone()
            if path.exists():
                os.chmod(path, 0o600)
            graph = build_assistant_graph(saver)
        except Exception:
            await connection.close()
            raise
        _connections[key] = connection
        _graphs[key] = graph
        return graph


async def close_assistant_graphs() -> None:
    async with _lock:
        connections = list(_connections.values())
        _connections.clear()
        _graphs.clear()
        _ephemeral_graphs.clear()
    for connection in connections:
        await connection.close()
