from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('fan', 'admin')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS matches (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    team_a TEXT NOT NULL,
    team_b TEXT NOT NULL,
    team_a_short TEXT NOT NULL,
    team_b_short TEXT NOT NULL,
    venue TEXT NOT NULL,
    format TEXT NOT NULL,
    max_overs INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('live', 'completed', 'upcoming')),
    current_cycle INTEGER NOT NULL DEFAULT 1,
    current_innings INTEGER NOT NULL DEFAULT 1,
    batting_team TEXT NOT NULL,
    bowling_team TEXT NOT NULL,
    target INTEGER,
    result_text TEXT,
    latest_seq INTEGER NOT NULL DEFAULT 0,
    paused INTEGER NOT NULL DEFAULT 0,
    rosters_json TEXT NOT NULL,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS balls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    cycle INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    innings INTEGER NOT NULL,
    over_number INTEGER NOT NULL,
    ball_in_over INTEGER NOT NULL,
    ball_label TEXT NOT NULL,
    legal_ball INTEGER NOT NULL,
    runs INTEGER NOT NULL,
    batsman_runs INTEGER NOT NULL,
    extras INTEGER NOT NULL,
    extra_type TEXT,
    wicket INTEGER NOT NULL,
    wicket_type TEXT,
    dismissed_batter TEXT,
    batsman TEXT NOT NULL,
    non_striker TEXT NOT NULL,
    bowler TEXT NOT NULL,
    batting_team TEXT NOT NULL,
    bowling_team TEXT NOT NULL,
    shot_zone TEXT,
    total_runs INTEGER NOT NULL,
    total_wickets INTEGER NOT NULL,
    legal_balls_total INTEGER NOT NULL,
    overs_str TEXT NOT NULL,
    run_rate REAL NOT NULL,
    commentary TEXT NOT NULL,
    commentary_provider TEXT NOT NULL DEFAULT 'engine',
    created_at TEXT NOT NULL,
    UNIQUE(match_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_balls_match_seq
    ON balls(match_id, seq);

CREATE INDEX IF NOT EXISTS idx_balls_match_cycle_inn_over
    ON balls(match_id, cycle, innings, over_number);

CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    cycle INTEGER NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    innings INTEGER NOT NULL,
    over_number INTEGER NOT NULL,
    bucket TEXT NOT NULL CHECK(bucket IN ('0-5', '6-10', '11+')),
    actual_runs INTEGER,
    actual_bucket TEXT,
    points INTEGER,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'scored')),
    created_at TEXT NOT NULL,
    scored_at TEXT,
    UNIQUE(match_id, cycle, user_id, innings, over_number)
);

CREATE INDEX IF NOT EXISTS idx_predictions_match_cycle_over
    ON predictions(match_id, cycle, innings, over_number);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    user_name TEXT NOT NULL,
    user_role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_match_id
    ON chat_messages(match_id, id DESC);

CREATE TABLE IF NOT EXISTS innings_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id TEXT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    cycle INTEGER NOT NULL,
    innings INTEGER NOT NULL,
    batting_team TEXT NOT NULL,
    score_str TEXT NOT NULL,
    headline TEXT NOT NULL,
    highlights_json TEXT NOT NULL,
    provider TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(match_id, cycle, innings)
);

CREATE TABLE IF NOT EXISTS push_subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    endpoint TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Database:
    """Async SQLite manager with WAL mode and write serialization lock."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._write_lock = asyncio.Lock()

    async def init(self) -> None:
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        async with self.connect() as conn:
            await conn.executescript(SCHEMA_SQL)
            await conn.commit()

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        conn = await aiosqlite.connect(self.db_path, timeout=15.0)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA foreign_keys = ON;")
        await conn.execute("PRAGMA busy_timeout = 5000;")
        try:
            yield conn
        finally:
            await conn.close()

    @asynccontextmanager
    async def write_tx(self) -> AsyncIterator[aiosqlite.Connection]:
        async with self._write_lock:
            async with self.connect() as conn:
                await conn.execute("BEGIN IMMEDIATE;")
                try:
                    yield conn
                    await conn.commit()
                except Exception:
                    await conn.rollback()
                    raise
