"""SQLite database for trade history and settings."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import aiosqlite
import structlog

logger = structlog.get_logger()

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    gift_id         TEXT NOT NULL,
    gift_name       TEXT NOT NULL,
    collection      TEXT NOT NULL DEFAULT '',
    model           TEXT NOT NULL DEFAULT '',
    action          TEXT NOT NULL,          -- 'buy' or 'sell'
    price_nano      INTEGER NOT NULL,
    price_ton       REAL NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending',  -- pending, completed, failed
    related_trade_id INTEGER,               -- link sell to buy
    created_at      REAL NOT NULL,
    completed_at    REAL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS floor_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    collection      TEXT NOT NULL,
    floor_nano      INTEGER NOT NULL,
    floor_ton       REAL NOT NULL,
    sample_size     INTEGER NOT NULL DEFAULT 0,
    timestamp       REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trades_gift_id ON trades(gift_id);
CREATE INDEX IF NOT EXISTS idx_trades_action ON trades(action);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status);
CREATE INDEX IF NOT EXISTS idx_trades_created ON trades(created_at);
CREATE INDEX IF NOT EXISTS idx_floor_collection ON floor_snapshots(collection, timestamp);
"""

DEFAULT_SETTINGS = {
    "min_profit_percent": "5.0",
    "platform_fee_percent": "5.0",
    "trading_enabled": "0",
    "poll_interval_sec": "10",
    "max_buy_price_ton": "100.0",
    "auto_resell_undercut_ton": "0.01",
}


class Database:
    def __init__(self, db_path: str) -> None:
        self._path = db_path
        self._db: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(self._path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._init_defaults()
        await self._db.commit()
        logger.info("db_connected", path=self._path)

    async def close(self) -> None:
        if self._db:
            await self._db.close()

    async def _init_defaults(self) -> None:
        assert self._db
        for key, val in DEFAULT_SETTINGS.items():
            await self._db.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (key, val)
            )

    # ── Settings ───────────────────────────────────────────
    async def get_setting(self, key: str) -> str | None:
        assert self._db
        async with self._db.execute("SELECT value FROM settings WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

    async def set_setting(self, key: str, value: str) -> None:
        assert self._db
        await self._db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value)
        )
        await self._db.commit()

    async def get_all_settings(self) -> dict[str, str]:
        assert self._db
        async with self._db.execute("SELECT key, value FROM settings") as cur:
            rows = await cur.fetchall()
            return {row[0]: row[1] for row in rows}

    # ── Trades ─────────────────────────────────────────────
    async def record_trade(
        self,
        gift_id: str,
        gift_name: str,
        collection: str,
        model: str,
        action: str,
        price_nano: int,
        price_ton: float,
        status: str = "pending",
        related_trade_id: int | None = None,
    ) -> int:
        assert self._db
        now = time.time()
        cursor = await self._db.execute(
            """INSERT INTO trades
               (gift_id, gift_name, collection, model, action, price_nano,
                price_ton, status, related_trade_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                gift_id,
                gift_name,
                collection,
                model,
                action,
                price_nano,
                price_ton,
                status,
                related_trade_id,
                now,
            ),
        )
        await self._db.commit()
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    async def update_trade_status(
        self, trade_id: int, status: str, completed_at: float | None = None
    ) -> None:
        assert self._db
        await self._db.execute(
            "UPDATE trades SET status = ?, completed_at = ? WHERE id = ?",
            (status, completed_at or time.time(), trade_id),
        )
        await self._db.commit()

    async def get_trade(self, trade_id: int) -> dict[str, Any] | None:
        assert self._db
        async with self._db.execute("SELECT * FROM trades WHERE id = ?", (trade_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_buy_trade_for_gift(self, gift_id: str) -> dict[str, Any] | None:
        assert self._db
        async with self._db.execute(
            "SELECT * FROM trades WHERE gift_id = ? AND action = 'buy' "
            "ORDER BY created_at DESC LIMIT 1",
            (gift_id,),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_recent_trades(self, limit: int = 50) -> list[dict[str, Any]]:
        assert self._db
        async with self._db.execute(
            "SELECT * FROM trades ORDER BY created_at DESC LIMIT ?", (limit,)
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_completed_pairs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Get buy-sell pairs for profit calculation."""
        assert self._db
        async with self._db.execute(
            """SELECT
                b.id as buy_id, b.gift_name, b.collection, b.model,
                b.price_ton as buy_price, b.created_at as buy_time,
                s.id as sell_id, s.price_ton as sell_price, s.created_at as sell_time
            FROM trades b
            JOIN trades s ON s.related_trade_id = b.id AND s.action = 'sell'
            WHERE b.action = 'buy' AND s.status = 'completed'
            ORDER BY s.created_at DESC LIMIT ?""",
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    # ── Profit Stats ───────────────────────────────────────
    async def get_profit_stats(self) -> dict[str, float]:
        """Returns total profit for 24h, 7d, and all time."""
        assert self._db
        now = time.time()
        result: dict[str, float] = {}
        for label, since in [("24h", now - 86400), ("7d", now - 604800), ("all", 0)]:
            async with self._db.execute(
                """SELECT
                    COALESCE(SUM(s.price_ton - b.price_ton), 0) as profit,
                    COUNT(*) as trades
                FROM trades b
                JOIN trades s ON s.related_trade_id = b.id AND s.action = 'sell'
                WHERE b.action = 'buy' AND s.status = 'completed'
                  AND s.completed_at >= ?""",
                (since,),
            ) as cur:
                row = await cur.fetchone()
                assert row is not None
                result[f"profit_{label}"] = float(row[0])
                result[f"trades_{label}"] = int(row[1])
        return result

    # ── Floor Snapshots ────────────────────────────────────
    async def save_floor_snapshot(
        self, collection: str, floor_nano: int, floor_ton: float, sample_size: int
    ) -> None:
        assert self._db
        await self._db.execute(
            """INSERT INTO floor_snapshots
               (collection, floor_nano, floor_ton, sample_size, timestamp)
               VALUES (?, ?, ?, ?, ?)""",
            (collection, floor_nano, floor_ton, sample_size, time.time()),
        )
        await self._db.commit()

    async def get_recent_floors(self, collection: str, limit: int = 20) -> list[dict[str, Any]]:
        assert self._db
        async with self._db.execute(
            """SELECT * FROM floor_snapshots
               WHERE collection = ? ORDER BY timestamp DESC LIMIT ?""",
            (collection, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]
