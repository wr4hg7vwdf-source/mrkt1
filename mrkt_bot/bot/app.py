"""Bot application setup and lifecycle."""

from __future__ import annotations

from typing import Any

import structlog
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

from mrkt_bot.api.client import MRKTClient
from mrkt_bot.api.token_refresher import TokenRefresher
from mrkt_bot.api.ws_monitor import WSMonitor
from mrkt_bot.bot.handlers import router
from mrkt_bot.config import AppConfig
from mrkt_bot.db.database import Database
from mrkt_bot.trading.engine import TradingEngine

logger = structlog.get_logger()


class BotApp:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.bot = Bot(
            token=config.telegram.bot_token,
            default=DefaultBotProperties(parse_mode="HTML"),
        )
        self.dp = Dispatcher()
        self.client = MRKTClient(
            access_token=config.mrkt.access_token,
            base_url=config.mrkt.base_url,
            proxy=config.mrkt.proxy_url,
        )
        self.db = Database(config.database.path)
        self.engine = TradingEngine(self.client, self.db)
        self.token_refresher: TokenRefresher | None = None
        self.ws_monitor: WSMonitor | None = None

    async def _notify_admins(self, text: str) -> None:
        for admin_id in self.config.telegram.admin_ids:
            try:
                await self.bot.send_message(admin_id, text, parse_mode="HTML")
            except Exception:
                pass

    async def start(self) -> None:
        await self.db.connect()
        await self._sync_settings()
        await self._fetch_platform_fee()

        self.engine.set_trade_callback(self._notify_admins)

        # Token auto-refresh via Pyrogram
        mc = self.config.mrkt
        if mc.auto_refresh_token and mc.tg_api_id and mc.tg_api_hash and mc.tg_session_path:
            self.token_refresher = TokenRefresher(
                api_id=mc.tg_api_id,
                api_hash=mc.tg_api_hash,
                session_path=mc.tg_session_path,
                mrkt_base_url=mc.base_url,
                on_token_refreshed=self._on_token_refreshed,
            )
            token = await self.token_refresher.start()
            if token:
                self.client.set_token(token)
                await self._notify_admins("Token auto-refreshed via Pyrogram.")
            logger.info("token_refresher_started")

        # WebSocket real-time monitor
        if mc.ws_enabled:
            self.ws_monitor = WSMonitor(
                ws_url=mc.ws_url,
                access_token=self.client.token,
                on_new_listing=self.engine.on_ws_new_listing,
                on_sale_complete=self.engine.on_ws_sale_complete,
            )
            await self.ws_monitor.start()
            logger.info("ws_monitor_started")

        self.dp.include_router(router)

        self.dp.update.middleware.register(
            DependencyMiddleware(
                admin_ids=self.config.telegram.admin_ids,
                db=self.db,
                client=self.client,
                engine=self.engine,
            )
        )

        logger.info("bot_starting")
        await self._notify_admins(
            "Bot started. Use /start to open dashboard.\n"
            f"Token refresh: {'ON' if self.token_refresher else 'OFF'}\n"
            f"WebSocket: {'ON' if self.ws_monitor else 'OFF'}"
        )

        try:
            await self.dp.start_polling(self.bot, handle_signals=False)
        finally:
            await self.shutdown()

    async def _on_token_refreshed(self, token: str) -> None:
        self.client.set_token(token)
        if self.ws_monitor:
            self.ws_monitor.set_token(token)
        await self._notify_admins("MRKT token auto-refreshed.")

    async def _fetch_platform_fee(self) -> None:
        """Try to detect the platform fee from the user's profile data."""
        try:
            me = await self.client.get_me()
            sales_fee = me.get("salesFee")
            if sales_fee is not None and sales_fee > 0:
                fee_pct = float(sales_fee) * 100
                await self.db.set_setting("platform_fee_percent", str(fee_pct))
                logger.info("platform_fee_detected", fee_percent=fee_pct)
                return
        except Exception:
            pass

        try:
            stats = await self.client.get_gift_statistics()
            discount = stats.get("discountPerLevel", 0)
            if discount:
                logger.info("trading_discount_available", discount_per_level=discount)
        except Exception:
            pass

    async def _sync_settings(self) -> None:
        tc = self.config.trading
        await self.db.set_setting("min_profit_percent", str(tc.min_profit_percent))
        await self.db.set_setting("platform_fee_percent", str(tc.platform_fee_percent))
        await self.db.set_setting("poll_interval_sec", str(tc.poll_interval_sec))
        await self.db.set_setting("max_buy_price_ton", str(tc.max_buy_price_ton))
        await self.db.set_setting("auto_resell_undercut_ton", str(tc.auto_resell_undercut_ton))
        if tc.collections_whitelist:
            await self.db.set_setting("collections_whitelist", ",".join(tc.collections_whitelist))

    async def shutdown(self) -> None:
        logger.info("bot_shutting_down")
        await self.engine.stop()
        if self.ws_monitor:
            await self.ws_monitor.stop()
        if self.token_refresher:
            await self.token_refresher.stop()
        await self.client.close()
        await self.db.close()
        await self.bot.session.close()


class DependencyMiddleware:
    """Injects shared objects into handler kwargs."""

    def __init__(
        self,
        admin_ids: list[int],
        db: Database,
        client: MRKTClient,
        engine: TradingEngine,
    ) -> None:
        self.admin_ids = admin_ids
        self.db = db
        self.client = client
        self.engine = engine

    async def __call__(self, handler: Any, event: Any, data: dict[str, Any]) -> Any:
        data["admin_ids"] = self.admin_ids
        data["db"] = self.db
        data["client"] = self.client
        data["engine"] = self.engine
        return await handler(event, data)
