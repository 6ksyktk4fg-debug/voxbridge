"""Accès SQLite asynchrone (aiosqlite, une connexion partagée)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite

from .constants import MAX_DB_TEXT

log = logging.getLogger(__name__)

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "migrations" / "schema.sql"
SETTINGS_FIELDS = (
    "source_lang",
    "target_lang",
    "mode",
    "voice",
    "conversation_mode",
    "conv_lang_a",
    "conv_lang_b",
    "conv_turn",
    "tts_speed",
)
JOB_FIELDS = (
    "kind",
    "source_lang",
    "target_lang",
    "transcript",
    "translation",
    "state",
    "audio_id",
    "timings_json",
    "chars_tts",
)


def utcnow() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_before(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_DB_TEXT:
        return value[:MAX_DB_TEXT]
    return value


class Database:
    def __init__(self, path: Path, defaults: dict[str, Any]):
        self.path = path
        self.defaults = defaults
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Base non initialisée")
        return self._conn

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        await self._migrate()
        await self._conn.commit()

    async def _migrate(self) -> None:
        """Migrations additives idempotentes pour les bases créées avant une évolution."""
        cur = await self.conn.execute("PRAGMA table_info(settings)")
        columns = {row["name"] for row in await cur.fetchall()}
        if "tts_speed" not in columns:
            await self.conn.execute("ALTER TABLE settings ADD COLUMN tts_speed REAL")
            log.info("Migration : colonne settings.tts_speed ajoutée")

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    # ---- users / settings ------------------------------------------------
    async def get_or_create_user(self, tg_id: int) -> int:
        cur = await self.conn.execute("SELECT id FROM users WHERE tg_id = ?", (tg_id,))
        row = await cur.fetchone()
        if row:
            return int(row["id"])
        cur = await self.conn.execute(
            "INSERT INTO users(tg_id, created_at) VALUES (?, ?)", (tg_id, utcnow())
        )
        await self.conn.commit()
        return int(cur.lastrowid or 0)

    async def get_settings(self, user_id: int) -> dict[str, Any]:
        cur = await self.conn.execute("SELECT * FROM settings WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        result = dict(self.defaults)
        if row:
            for key in SETTINGS_FIELDS:
                if row[key] is not None:
                    result[key] = row[key]
        result["conversation_mode"] = bool(result.get("conversation_mode"))
        return result

    async def update_settings(self, user_id: int, **fields: Any) -> dict[str, Any]:
        current = await self.get_settings(user_id)
        for key, value in fields.items():
            if key in SETTINGS_FIELDS and value is not None:
                current[key] = value
        values = [current.get(k) for k in SETTINGS_FIELDS]
        values[SETTINGS_FIELDS.index("conversation_mode")] = int(
            bool(current.get("conversation_mode"))
        )
        placeholders = ", ".join("?" for _ in SETTINGS_FIELDS)
        updates = ", ".join(f"{k}=excluded.{k}" for k in SETTINGS_FIELDS)
        await self.conn.execute(
            f"INSERT INTO settings(user_id, {', '.join(SETTINGS_FIELDS)}, updated_at) "  # noqa: S608
            f"VALUES (?, {placeholders}, ?) "
            f"ON CONFLICT(user_id) DO UPDATE SET {updates}, updated_at=excluded.updated_at",
            (user_id, *values, utcnow()),
        )
        await self.conn.commit()
        return await self.get_settings(user_id)

    # ---- jobs --------------------------------------------------------------
    async def create_job(self, job_id: str, user_id: int, **fields: Any) -> None:
        data = {k: _clip(fields.get(k)) for k in JOB_FIELDS}
        await self.conn.execute(
            f"INSERT INTO jobs(id, user_id, {', '.join(JOB_FIELDS)}, created_at) "  # noqa: S608
            f"VALUES (?, ?, {', '.join('?' for _ in JOB_FIELDS)}, ?)",
            (job_id, user_id, *data.values(), utcnow()),
        )
        await self.conn.commit()

    async def update_job(self, job_id: str, **fields: Any) -> None:
        sets = [(k, _clip(v)) for k, v in fields.items() if k in JOB_FIELDS]
        if not sets:
            return
        assignments = ", ".join(f"{k} = ?" for k, _ in sets)
        await self.conn.execute(
            f"UPDATE jobs SET {assignments} WHERE id = ?",  # noqa: S608
            (*[v for _, v in sets], job_id),
        )
        await self.conn.commit()

    async def get_job(self, job_id: str) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
        row = await cur.fetchone()
        return _job_dict(row) if row else None

    async def list_jobs(
        self, user_id: int | None, limit: int = 20, *, with_audio: bool = False
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM jobs WHERE state != 'processing'"
        params: list[Any] = []
        if user_id is not None:
            query += " AND user_id = ?"
            params.append(user_id)
        if with_audio:
            query += " AND audio_id IS NOT NULL"
        query += " ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        cur = await self.conn.execute(query, params)
        return [_job_dict(r) for r in await cur.fetchall()]

    # ---- audios ------------------------------------------------------------
    async def insert_audio(
        self, audio_id: str, job_id: str, mp3: Path, ogg: Path | None, duration: float, size: int
    ) -> None:
        await self.conn.execute(
            "INSERT INTO audios(id, job_id, path_mp3, path_ogg, duration_s, bytes, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (audio_id, job_id, str(mp3), str(ogg) if ogg else None, duration, size, utcnow()),
        )
        await self.conn.commit()

    async def get_audio(self, audio_id: str) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM audios WHERE id = ?", (audio_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def expired_audios(self, older_than: str) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM audios WHERE created_at < ?", (older_than,))
        return [dict(r) for r in await cur.fetchall()]

    async def delete_audio_row(self, audio_id: str) -> None:
        await self.conn.execute("DELETE FROM audios WHERE id = ?", (audio_id,))
        await self.conn.commit()

    async def all_audio_paths(self) -> set[str]:
        cur = await self.conn.execute("SELECT path_mp3, path_ogg FROM audios")
        paths: set[str] = set()
        for r in await cur.fetchall():
            paths.update(p for p in (r["path_mp3"], r["path_ogg"]) if p)
        return paths

    # ---- usage ---------------------------------------------------------------
    async def add_usage(
        self, user_id: int, provider: str, stage: str, model: str, units: float
    ) -> None:
        await self.conn.execute(
            "INSERT INTO usage(user_id, provider, stage, model, units, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, provider, stage, model, units, utcnow()),
        )
        await self.conn.commit()

    async def usage_sum(self, stage: str, since: str | None = None) -> float:
        query = "SELECT COALESCE(SUM(units), 0) AS s FROM usage WHERE stage = ?"
        params: list[Any] = [stage]
        if since:
            query += " AND created_at >= ?"
            params.append(since)
        cur = await self.conn.execute(query, params)
        row = await cur.fetchone()
        return float(row["s"]) if row else 0.0

    async def recent_timings(self, limit: int = 200) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT timings_json, chars_tts FROM jobs WHERE timings_json IS NOT NULL "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?",
            (limit,),
        )
        out = []
        for r in await cur.fetchall():
            try:
                out.append(json.loads(r["timings_json"]))
            except (TypeError, ValueError):
                continue
        return out

    # ---- voice profiles ------------------------------------------------------
    async def default_voice_id(self) -> str | None:
        cur = await self.conn.execute(
            "SELECT voice_id FROM voice_profiles WHERE is_default = 1 "
            "ORDER BY created_at DESC, id DESC LIMIT 1"
        )
        row = await cur.fetchone()
        return str(row["voice_id"]) if row else None

    async def add_voice_profile(
        self, user_id: int, voice_id: str, name: str, source: str = "clone"
    ) -> None:
        await self.conn.execute("UPDATE voice_profiles SET is_default = 0")
        await self.conn.execute(
            "INSERT INTO voice_profiles(user_id, voice_id, name, source, is_default, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?)",
            (user_id, voice_id, name, source, utcnow()),
        )
        await self.conn.commit()


def _job_dict(row: aiosqlite.Row) -> dict[str, Any]:
    data = dict(row)
    try:
        data["timings"] = json.loads(data.get("timings_json") or "{}")
    except ValueError:
        data["timings"] = {}
    return data
