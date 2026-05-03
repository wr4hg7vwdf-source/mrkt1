from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str = ""
    admin_ids: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class MRKTConfig:
    base_url: str = "https://api.tgmrkt.io/api/v1"
    ws_url: str = "wss://ws.tgmrkt.io"
    access_token: str = ""
    proxy_url: str | None = None
    tg_api_id: int = 0
    tg_api_hash: str = ""
    tg_session_path: str = ""
    auto_refresh_token: bool = False
    ws_enabled: bool = False


@dataclass(frozen=True)
class TradingConfig:
    min_profit_percent: float = 5.0
    platform_fee_percent: float = 5.0
    poll_interval_sec: int = 10
    max_buy_price_ton: float = 100.0
    auto_resell_undercut_ton: float = 0.01
    collections_whitelist: list[str] = field(default_factory=list)
    collections_blacklist: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class DatabaseConfig:
    path: str = str(BASE_DIR / "data" / "trades.db")


@dataclass(frozen=True)
class AppConfig:
    telegram: TelegramConfig
    mrkt: MRKTConfig
    trading: TradingConfig
    database: DatabaseConfig


def load_config() -> AppConfig:
    admin_raw = os.getenv("ADMIN_IDS", "")
    admin_ids = [int(x.strip()) for x in admin_raw.split(",") if x.strip()]

    whitelist_raw = os.getenv("COLLECTIONS_WHITELIST", "")
    whitelist = [x.strip() for x in whitelist_raw.split(",") if x.strip()]

    blacklist_raw = os.getenv("COLLECTIONS_BLACKLIST", "")
    blacklist = [x.strip() for x in blacklist_raw.split(",") if x.strip()]

    return AppConfig(
        telegram=TelegramConfig(
            bot_token=os.getenv("BOT_TOKEN", ""),
            admin_ids=admin_ids,
        ),
        mrkt=MRKTConfig(
            access_token=os.getenv("MRKT_ACCESS_TOKEN", ""),
            proxy_url=os.getenv("PROXY_URL"),
            tg_api_id=int(os.getenv("TG_API_ID", "0")),
            tg_api_hash=os.getenv("TG_API_HASH", ""),
            tg_session_path=os.getenv("TG_SESSION_PATH", ""),
            auto_refresh_token=os.getenv("AUTO_REFRESH_TOKEN", "").lower() in ("1", "true", "yes"),
            ws_enabled=os.getenv("WS_ENABLED", "").lower() in ("1", "true", "yes"),
        ),
        trading=TradingConfig(
            min_profit_percent=float(os.getenv("MIN_PROFIT_PERCENT", "5.0")),
            platform_fee_percent=float(os.getenv("PLATFORM_FEE_PERCENT", "5.0")),
            poll_interval_sec=int(os.getenv("POLL_INTERVAL_SEC", "10")),
            max_buy_price_ton=float(os.getenv("MAX_BUY_PRICE_TON", "100.0")),
            auto_resell_undercut_ton=float(os.getenv("AUTO_RESELL_UNDERCUT_TON", "0.01")),
            collections_whitelist=whitelist,
            collections_blacklist=blacklist,
        ),
        database=DatabaseConfig(
            path=os.getenv("DB_PATH", str(BASE_DIR / "data" / "trades.db")),
        ),
    )
