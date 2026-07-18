"""Optional Postgres persistence for finished scrolls.

The app runs in one of two modes:
- DATABASE_URL set   -> scrolls the players choose to keep are stored in Postgres
- DATABASE_URL unset -> no persistence at all (the client hides those controls)
"""

import json
import os

DATABASE_URL = os.environ.get("DATABASE_URL", "")

_pool = None


def enabled() -> bool:
    return bool(DATABASE_URL)


async def init():
    """Create the pool and schema. Called from app startup when enabled."""
    global _pool
    if not enabled():
        return
    import asyncpg  # imported lazily so no-DB mode needs no driver

    _pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)
    async with _pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS scrolls (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                title TEXT NOT NULL,
                history JSONB NOT NULL,
                saved_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)


async def close():
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def save_scroll(title: str, history: list) -> dict:
    async with _pool.acquire() as conn:
        row = await conn.fetchrow(
            "INSERT INTO scrolls (title, history) VALUES ($1, $2) "
            "RETURNING id, saved_at",
            title, json.dumps(history))
    return {"id": row["id"], "savedAt": row["saved_at"].isoformat()}


async def list_scrolls() -> list[dict]:
    async with _pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, title, history, saved_at FROM scrolls ORDER BY saved_at DESC")
    return [{
        "id": r["id"],
        "title": r["title"],
        "history": json.loads(r["history"]),
        "savedAt": r["saved_at"].isoformat(),
    } for r in rows]


async def delete_scroll(scroll_id: int):
    async with _pool.acquire() as conn:
        await conn.execute("DELETE FROM scrolls WHERE id = $1", scroll_id)
