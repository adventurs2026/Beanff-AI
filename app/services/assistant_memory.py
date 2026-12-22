"""Durable, actor-scoped coffee preferences for verified WordPress users."""

import asyncio
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.assistant_slots import PreferenceUpdate
from app.settings import Settings
from app.state_files import StateFileError

SCHEMA_VERSION = 1
PREFERENCE_KEYS = {
    "disliked_flavors", "preferred_flavors", "brew_methods", "roast_preferences", "consumption_style",
    "favorite_coffees", "response_preferences", "ongoing_decisions",
}


class UserProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: str
    preferences: dict[Literal[
        "disliked_flavors", "preferred_flavors", "brew_methods", "roast_preferences", "consumption_style",
        "favorite_coffees", "response_preferences", "ongoing_decisions",
    ], list[str]] = Field(default_factory=dict)
    updated_at: int | None = None


def verified_actor_id(claims: dict[str, object]) -> str:
    subject = claims.get("sub")
    if type(subject) is int and subject > 0:
        return f"wp:{subject}"
    if isinstance(subject, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,128}", subject):
        if re.fullmatch(r"[1-9][0-9]{0,19}", subject):
            return f"wp:{subject}"
        return f"wp:id:{hashlib.sha256(subject.encode('utf-8')).hexdigest()}"
    raise ValueError("WordPress token subject is invalid")


def _validate_actor_id(actor_id: str) -> str:
    if not isinstance(actor_id, str) or re.fullmatch(r"wp:(?:[1-9][0-9]{0,19}|id:[a-f0-9]{64})", actor_id) is None:
        raise ValueError("Invalid WordPress profile identity")
    return actor_id


def _database_path(settings: Settings) -> Path:
    return settings.state_dir / "assistant-profiles.sqlite3"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(descriptor)
    os.chmod(path, 0o600)
    connection = sqlite3.connect(path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000").close()
    cursor = connection.execute("PRAGMA journal_mode = WAL")
    cursor.fetchone()
    cursor.close()
    return connection


def _initialize(connection: sqlite3.Connection) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise StateFileError("The assistant preference database uses a newer schema than this application supports.")
    if version == 0:
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS profiles ("
                "actor_id TEXT PRIMARY KEY, preferences_json TEXT NOT NULL, updated_at INTEGER NOT NULL)"
            )
            connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _read_profile(connection: sqlite3.Connection, actor_id: str) -> UserProfile:
    row = connection.execute(
        "SELECT actor_id, preferences_json, updated_at FROM profiles WHERE actor_id = ?",
        (actor_id,),
    ).fetchone()
    if row is None:
        return UserProfile(actor_id=actor_id)
    try:
        preferences = json.loads(row["preferences_json"])
        if not isinstance(preferences, dict):
            raise ValueError("invalid preference object")
        preferences = {key: values for key, values in preferences.items() if key in PREFERENCE_KEYS}
        return UserProfile(actor_id=row["actor_id"], preferences=preferences, updated_at=row["updated_at"])
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise StateFileError("The saved assistant preferences could not be read.") from exc


def _get_profile(settings: Settings, actor_id: str) -> UserProfile:
    path = _database_path(settings)
    try:
        connection = _connect(path)
    except (sqlite3.Error, OSError) as exc:
        raise StateFileError("The saved assistant preferences could not be read.") from exc
    try:
        _initialize(connection)
        return _read_profile(connection, actor_id)
    except sqlite3.Error as exc:
        raise StateFileError("The saved assistant preferences could not be read.") from exc
    finally:
        connection.close()


async def get_profile(actor_id: str, settings: Settings) -> UserProfile:
    actor_id = _validate_actor_id(actor_id)
    return await asyncio.to_thread(_get_profile, settings, actor_id)


def _normalized_values(update: PreferenceUpdate) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()
    for raw in update.values:
        value = raw.strip()
        folded = value.casefold()
        if not value or len(value) > 240 or folded in seen:
            continue
        seen.add(folded)
        values.append(value)
    return values[:10]


def _apply_updates(
    settings: Settings,
    actor_id: str,
    updates: list[PreferenceUpdate],
    user_texts: list[str],
) -> UserProfile:
    path = _database_path(settings)
    try:
        connection = _connect(path)
    except (sqlite3.Error, OSError) as exc:
        raise StateFileError("The saved assistant preferences could not be updated.") from exc
    try:
        _initialize(connection)
        with connection:
            profile = _read_profile(connection, actor_id)
            preferences = dict(profile.preferences)
            changed = False
            for update in updates[:8]:
                if not update.durable:
                    continue
                quote = update.source_quote.strip()
                if not quote or not any(quote in text for text in user_texts if isinstance(text, str)):
                    continue
                values = _normalized_values(update)
                if not values and update.key != "disliked_flavors" and not update.clear:
                    continue
                if update.key == "consumption_style" and any(value not in {"black_coffee", "with_milk"} for value in values):
                    continue
                if update.clear:
                    if update.key not in preferences:
                        continue
                    preferences.pop(update.key)
                    changed = True
                    continue
                if preferences.get(update.key) == values:
                    continue
                preferences[update.key] = values
                changed = True
            if not changed:
                return profile
            updated_at = int(datetime.now(UTC).timestamp())
            payload = json.dumps(preferences, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            connection.execute(
                "INSERT INTO profiles(actor_id, preferences_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(actor_id) DO UPDATE SET preferences_json = excluded.preferences_json, "
                "updated_at = excluded.updated_at",
                (actor_id, payload, updated_at),
            )
            return UserProfile(actor_id=actor_id, preferences=preferences, updated_at=updated_at)
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise StateFileError("The saved assistant preferences could not be updated.") from exc
    finally:
        connection.close()


async def update_profile(
    actor_id: str,
    updates: list[PreferenceUpdate],
    user_texts: list[str],
    settings: Settings,
) -> UserProfile:
    actor_id = _validate_actor_id(actor_id)
    return await asyncio.to_thread(_apply_updates, settings, actor_id, updates, user_texts[-24:])
