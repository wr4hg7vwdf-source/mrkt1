"""Core trading engine: monitors listings, evaluates profitability, executes trades."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import structlog

from mrkt_bot.api.client import AuthExpiredError, MRKTClient, nano_to_ton, ton_to_nano
from mrkt_bot.db.database import Database

logger = structlog.get_logger()

FEED_CACHE_TTL = 120  # seconds — how long cached sale prices remain valid
COLLECTIONS_CACHE_TTL = 300  # seconds


@dataclass
class PriceContext:
    """All price data for a collection needed to calculate accurate sell price."""

    collection: str
    floor_nano: int  # lowest current listing from /gifts/saling
    official_floor_nano: int  # floorPriceNanoTons from /gifts/collections
    avg_sale_nano: int  # average of last N completed sales from /feed
    median_sale_nano: int  # median of last N completed sales
    recent_sales_count: int  # how many recent sales we have data for
    fee_pct: float  # effective platform fee %
    discount_per_level: float  # user's discount based on trading level


@dataclass
class TradeOpportunity:
    gift_id: str
    gift_name: str
    collection: str
    model: str
    buy_price_nano: int
    buy_price_ton: float
    floor_price_nano: int
    floor_price_ton: float
    sell_target_nano: int
    sell_target_ton: float
    fee_nano: int
    fee_ton: float
    expected_profit_nano: int
    expected_profit_ton: float
    profit_percent: float
    pricing_method: str  # "floor", "avg", "median", "blend"


class TradingEngine:
    def __init__(self, client: MRKTClient, db: Database) -> None:
        self._client = client
        self._db = db
        self._running = False
        self._task: asyncio.Task | None = None  # type: ignore[type-arg]
        self._floor_cache: dict[str, int] = {}
        self._last_floor_update: float = 0
        self._on_trade_callback: object | None = None

        # Caches for accurate pricing
        self._feed_cache: dict[str, list[int]] = {}  # collection → [sale prices nano]
        self._feed_cache_ts: dict[str, float] = {}
        self._collections_cache: list[dict] | None = None
        self._collections_cache_ts: float = 0
        self._official_floors: dict[str, int] = {}  # collection → floorPriceNanoTons
        self._user_fee_pct: float | None = None  # actual fee after discount
        self._discount_per_level: float = 0

    @property
    def is_running(self) -> bool:
        return self._running

    def set_trade_callback(self, callback: object) -> None:
        self._on_trade_callback = callback

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        await self._refresh_fee_info()
        await self._refresh_collections()
        self._task = asyncio.create_task(self._run_loop())
        logger.info("trading_engine_started")

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("trading_engine_stopped")

    async def _get_settings(self) -> dict[str, str]:
        return await self._db.get_all_settings()

    # ── Fee detection ─────────────────────────────────────
    async def _refresh_fee_info(self) -> None:
        """Fetch the actual platform fee from gift-statistics and app config."""
        try:
            stats = await self._client.get_gift_statistics()
            self._discount_per_level = float(stats.get("discountPerLevel", 0))
            user_level = int(stats.get("userLevel", 0))
            logger.info(
                "fee_info_loaded",
                discount_per_level=self._discount_per_level,
                user_level=user_level,
            )
        except Exception as exc:
            logger.warning("fee_info_fetch_failed", error=str(exc))

    async def _get_effective_fee(self, settings: dict[str, str]) -> float:
        """Return the effective fee %, accounting for discount."""
        if self._user_fee_pct is not None:
            return self._user_fee_pct

        base_fee_pct = float(settings.get("platform_fee_percent", "5.0"))
        effective = base_fee_pct - self._discount_per_level
        return max(effective, 0.0)

    # ── Collections cache ─────────────────────────────────
    async def _refresh_collections(self) -> None:
        """Fetch collection data with official floor prices."""
        now = time.time()
        if self._collections_cache and now - self._collections_cache_ts < COLLECTIONS_CACHE_TTL:
            return
        try:
            colls = await self._client.get_collections()
            if colls and isinstance(colls, list):
                self._collections_cache = colls
                self._collections_cache_ts = now
                for c in colls:
                    name = c.get("name", "")
                    floor = c.get("floorPriceNanoTons", 0)
                    if name and floor:
                        self._official_floors[name] = int(floor)
                logger.info(
                    "collections_loaded",
                    count=len(colls),
                    floors=len(self._official_floors),
                )
        except Exception as exc:
            logger.warning("collections_fetch_failed", error=str(exc))

    # ── Feed cache (recent completed sales) ───────────────
    async def _get_recent_sale_prices(self, collection: str) -> list[int]:
        """Get last N completed sale prices for a collection from the feed."""
        now = time.time()
        cached_ts = self._feed_cache_ts.get(collection, 0)
        if collection in self._feed_cache and now - cached_ts < FEED_CACHE_TTL:
            return self._feed_cache[collection]

        try:
            feed = await self._client.get_feed(count=20, collection_names=[collection])
            items = feed.get("items", [])
            prices: list[int] = []
            for item in items:
                if item.get("type") not in ("sale", "premarket_sale", "lucky_buy"):
                    continue
                gift = item.get("gift")
                if not gift:
                    continue
                p = gift.get("salePrice", 0)
                if p and p > 0:
                    prices.append(int(p))

            self._feed_cache[collection] = prices
            self._feed_cache_ts[collection] = now
            return prices

        except Exception as exc:
            logger.warning("feed_fetch_failed", collection=collection, error=str(exc))
            return self._feed_cache.get(collection, [])

    # ── Price context builder ─────────────────────────────
    async def _build_price_context(
        self, collection: str, listing_floor_nano: int, fee_pct: float
    ) -> PriceContext:
        """Build a full pricing context combining all data sources."""
        official_floor = self._official_floors.get(collection, 0)
        sale_prices = await self._get_recent_sale_prices(collection)

        avg_nano = 0
        median_nano = 0
        if sale_prices:
            avg_nano = int(sum(sale_prices) / len(sale_prices))
            sorted_prices = sorted(sale_prices)
            mid = len(sorted_prices) // 2
            if len(sorted_prices) % 2 == 0 and len(sorted_prices) >= 2:
                median_nano = (sorted_prices[mid - 1] + sorted_prices[mid]) // 2
            else:
                median_nano = sorted_prices[mid]

        return PriceContext(
            collection=collection,
            floor_nano=listing_floor_nano,
            official_floor_nano=official_floor,
            avg_sale_nano=avg_nano,
            median_sale_nano=median_nano,
            recent_sales_count=len(sale_prices),
            fee_pct=fee_pct,
            discount_per_level=self._discount_per_level,
        )

    # ── Smart sell price calculation ──────────────────────
    def _calculate_sell_price(self, ctx: PriceContext, undercut_nano: int) -> tuple[int, str]:
        """Calculate optimal sell price using all available data.

        Strategy:
        1. Start with the LOWEST of: listing floor, official floor
           (this is the "safe floor" — the absolute minimum reference)
        2. If we have enough sales data (5+), use median of recent sales
           as a reality check — gifts actually sell at these prices
        3. Final sell price = min(safe_floor, median_sale) - undercut
           This ensures we price competitively but never above what
           the market actually pays

        Returns (sell_price_nano, pricing_method).
        """
        candidates: list[tuple[int, str]] = []

        # Listing floor: lowest current price among active listings
        if ctx.floor_nano > 0:
            candidates.append((ctx.floor_nano, "floor"))

        # Official floor from collections endpoint
        if ctx.official_floor_nano > 0:
            candidates.append((ctx.official_floor_nano, "official_floor"))

        if not candidates:
            return 0, "none"

        # Base: use the lowest floor (most conservative)
        safe_floor, floor_method = min(candidates, key=lambda x: x[0])

        method = floor_method
        base_price = safe_floor

        # If we have median sale data, blend it in
        if ctx.recent_sales_count >= 5 and ctx.median_sale_nano > 0:
            # Use the LOWER of floor and median — prevents overpricing
            if ctx.median_sale_nano < safe_floor:
                base_price = ctx.median_sale_nano
                method = "median"
            else:
                # Floor is lower than median → market may be dropping
                # Stick with floor but note it
                method = f"{floor_method}+median_check"
        elif ctx.recent_sales_count >= 2 and ctx.avg_sale_nano > 0:
            # Few sales: use average as a sanity check
            if ctx.avg_sale_nano < safe_floor:
                base_price = ctx.avg_sale_nano
                method = "avg"

        sell_price = base_price - undercut_nano
        return max(sell_price, 0), method

    # ── Main trading loop ─────────────────────────────────
    async def _run_loop(self) -> None:
        while self._running:
            try:
                settings = await self._get_settings()
                if settings.get("trading_enabled") != "1":
                    await asyncio.sleep(5)
                    continue

                interval = int(settings.get("poll_interval_sec", "10"))
                await self._scan_and_trade(settings)
                await asyncio.sleep(interval)

            except AuthExpiredError:
                logger.error("auth_expired_stopping_engine")
                self._running = False
                await self._notify("Auth token expired. Trading stopped.")
                break
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("trading_loop_error", error=str(exc))
                await asyncio.sleep(30)

    async def _scan_and_trade(self, settings: dict[str, str]) -> None:
        min_profit_pct = float(settings.get("min_profit_percent", "5.0"))
        fee_pct = await self._get_effective_fee(settings)
        max_buy_ton = float(settings.get("max_buy_price_ton", "100.0"))
        undercut_ton = float(settings.get("auto_resell_undercut_ton", "0.01"))
        undercut_nano = ton_to_nano(undercut_ton)

        # Periodically refresh collections and fee info
        await self._refresh_collections()

        collections = await self._get_target_collections()
        if not collections:
            await self._scan_collection(None, min_profit_pct, fee_pct, max_buy_ton, undercut_nano)
        else:
            for coll in collections:
                if not self._running:
                    break
                await self._scan_collection(
                    coll, min_profit_pct, fee_pct, max_buy_ton, undercut_nano
                )

    async def _get_target_collections(self) -> list[str]:
        whitelist = await self._db.get_setting("collections_whitelist")
        if whitelist:
            return [c.strip() for c in whitelist.split(",") if c.strip()]
        return []

    async def _scan_collection(
        self,
        collection: str | None,
        min_profit_pct: float,
        fee_pct: float,
        max_buy_ton: float,
        undercut_nano: int,
    ) -> None:
        colls = [collection] if collection else []
        try:
            result = await self._client.get_gifts_on_sale(
                collection_names=colls, ordering="Price", low_to_high=True, count=20
            )
        except Exception as exc:
            logger.error("scan_failed", collection=collection, error=str(exc))
            return

        gifts = result.get("gifts", [])
        if not gifts:
            return

        listing_floor_nano = self._extract_floor(gifts)

        coll_name = collection or ""
        if not coll_name and gifts:
            coll_name = gifts[0].get("collectionName", "")

        if coll_name:
            self._floor_cache[coll_name] = listing_floor_nano

        # Build price context with all data sources
        ctx = await self._build_price_context(coll_name, listing_floor_nano, fee_pct)

        # Save floor snapshot for history
        if coll_name and listing_floor_nano > 0:
            await self._db.save_floor_snapshot(
                coll_name,
                listing_floor_nano,
                nano_to_ton(listing_floor_nano),
                len(gifts),
            )

        # Calculate optimal sell price once per collection
        sell_target_nano, pricing_method = self._calculate_sell_price(ctx, undercut_nano)
        if sell_target_nano <= 0:
            return

        logger.debug(
            "price_context",
            collection=coll_name,
            listing_floor=nano_to_ton(listing_floor_nano),
            official_floor=nano_to_ton(ctx.official_floor_nano),
            avg_sale=nano_to_ton(ctx.avg_sale_nano),
            median_sale=nano_to_ton(ctx.median_sale_nano),
            sales_count=ctx.recent_sales_count,
            sell_target=nano_to_ton(sell_target_nano),
            method=pricing_method,
            fee_pct=fee_pct,
        )

        for gift in gifts:
            opp = self._evaluate_opportunity(
                gift, sell_target_nano, listing_floor_nano, fee_pct, pricing_method
            )
            if opp and opp.profit_percent >= min_profit_pct and opp.buy_price_ton <= max_buy_ton:
                await self._execute_trade(opp)

    def _extract_floor(self, gifts: list[dict]) -> int:
        prices = []
        for g in gifts:
            p = g.get("salePrice") or g.get("price")
            if p and isinstance(p, (int, float)) and p > 0:
                prices.append(int(p))
        return min(prices) if prices else 0

    def _evaluate_opportunity(
        self,
        gift: dict,
        sell_target_nano: int,
        floor_nano: int,
        fee_pct: float,
        pricing_method: str,
    ) -> TradeOpportunity | None:
        buy_price = gift.get("salePrice") or gift.get("price")
        if not buy_price or buy_price <= 0:
            return None

        buy_nano = int(buy_price)
        buy_ton = nano_to_ton(buy_nano)

        if sell_target_nano <= buy_nano:
            return None

        sell_ton = nano_to_ton(sell_target_nano)

        # Precise fee calculation in nanoTON to avoid floating-point errors
        fee_nano = int(sell_target_nano * fee_pct / 100.0)
        fee_ton = nano_to_ton(fee_nano)

        net_profit_nano = sell_target_nano - fee_nano - buy_nano
        if net_profit_nano <= 0:
            return None

        net_profit_ton = nano_to_ton(net_profit_nano)
        profit_pct = (net_profit_nano / buy_nano) * 100.0

        return TradeOpportunity(
            gift_id=gift.get("id", ""),
            gift_name=gift.get("title", gift.get("name", "")),
            collection=gift.get("collectionName", ""),
            model=gift.get("modelName", ""),
            buy_price_nano=buy_nano,
            buy_price_ton=buy_ton,
            floor_price_nano=floor_nano,
            floor_price_ton=nano_to_ton(floor_nano),
            sell_target_nano=sell_target_nano,
            sell_target_ton=sell_ton,
            fee_nano=fee_nano,
            fee_ton=fee_ton,
            expected_profit_nano=net_profit_nano,
            expected_profit_ton=net_profit_ton,
            profit_percent=profit_pct,
            pricing_method=pricing_method,
        )

    async def _execute_trade(self, opp: TradeOpportunity) -> None:
        logger.info(
            "executing_trade",
            gift=opp.gift_name,
            buy=opp.buy_price_ton,
            sell_target=opp.sell_target_ton,
            fee=opp.fee_ton,
            profit=f"{opp.profit_percent:.1f}%",
            method=opp.pricing_method,
        )

        buy_trade_id = await self._db.record_trade(
            gift_id=opp.gift_id,
            gift_name=opp.gift_name,
            collection=opp.collection,
            model=opp.model,
            action="buy",
            price_nano=opp.buy_price_nano,
            price_ton=opp.buy_price_ton,
        )

        try:
            buy_result = await self._client.buy_gifts(
                [{"id": opp.gift_id, "salePrice": opp.buy_price_nano}]
            )
            await self._db.update_trade_status(buy_trade_id, "completed", time.time())
            logger.info("buy_success", gift=opp.gift_name, result=buy_result)
        except Exception as exc:
            await self._db.update_trade_status(buy_trade_id, "failed", time.time())
            logger.error("buy_failed", gift=opp.gift_name, error=str(exc))
            await self._notify(f"Buy FAILED: {opp.gift_name} — {exc}")
            return

        await self._auto_resell(opp, buy_trade_id)

    async def _auto_resell(self, opp: TradeOpportunity, buy_trade_id: int) -> None:
        sell_trade_id = await self._db.record_trade(
            gift_id=opp.gift_id,
            gift_name=opp.gift_name,
            collection=opp.collection,
            model=opp.model,
            action="sell",
            price_nano=opp.sell_target_nano,
            price_ton=opp.sell_target_ton,
            related_trade_id=buy_trade_id,
        )

        try:
            sell_result = await self._client.list_for_sale([opp.gift_id], opp.sell_target_nano)
            await self._db.update_trade_status(sell_trade_id, "listed", time.time())
            logger.info(
                "listed_for_sale",
                gift=opp.gift_name,
                price=opp.sell_target_ton,
                result=sell_result,
            )
            await self._notify(
                f"<b>TRADE: {opp.gift_name}</b>\n"
                f"Buy: {opp.buy_price_ton:.4f} TON\n"
                f"Sell: {opp.sell_target_ton:.4f} TON\n"
                f"Fee: {opp.fee_ton:.4f} TON ({opp.pricing_method})\n"
                f"Net profit: <b>{opp.expected_profit_ton:.4f} TON</b> "
                f"({opp.profit_percent:.1f}%)"
            )
        except Exception as exc:
            await self._db.update_trade_status(sell_trade_id, "failed", time.time())
            logger.error("sell_failed", gift=opp.gift_name, error=str(exc))
            await self._notify(f"Sell listing FAILED: {opp.gift_name} — {exc}")

    async def _notify(self, message: str) -> None:
        if self._on_trade_callback and callable(self._on_trade_callback):
            try:
                await self._on_trade_callback(message)  # type: ignore[misc]
            except Exception:
                pass

    # ── Manual operations ──────────────────────────────────
    async def get_floor_price(self, collection: str) -> float:
        result = await self._client.get_gifts_on_sale(
            collection_names=[collection], ordering="Price", low_to_high=True, count=5
        )
        gifts = result.get("gifts", [])
        if not gifts:
            return 0.0
        floor_nano = self._extract_floor(gifts)
        return nano_to_ton(floor_nano)

    async def get_collection_floors(self) -> dict[str, float]:
        """Get floor prices for all cached collections."""
        return {coll: nano_to_ton(nano) for coll, nano in self._floor_cache.items()}

    async def get_price_analysis(self, collection: str) -> dict:
        """Full price analysis for a collection — useful for the dashboard."""
        settings = await self._get_settings()
        fee_pct = await self._get_effective_fee(settings)
        undercut_ton = float(settings.get("auto_resell_undercut_ton", "0.01"))
        undercut_nano = ton_to_nano(undercut_ton)

        listing_floor = self._floor_cache.get(collection, 0)
        if not listing_floor:
            listing_floor_ton = await self.get_floor_price(collection)
            listing_floor = ton_to_nano(listing_floor_ton)

        ctx = await self._build_price_context(collection, listing_floor, fee_pct)
        sell_target, method = self._calculate_sell_price(ctx, undercut_nano)

        return {
            "collection": collection,
            "listing_floor": nano_to_ton(ctx.floor_nano),
            "official_floor": nano_to_ton(ctx.official_floor_nano),
            "avg_sale_price": nano_to_ton(ctx.avg_sale_nano),
            "median_sale_price": nano_to_ton(ctx.median_sale_nano),
            "recent_sales_count": ctx.recent_sales_count,
            "sell_target": nano_to_ton(sell_target),
            "pricing_method": method,
            "effective_fee_pct": fee_pct,
            "discount_per_level": ctx.discount_per_level,
        }

    # ── WebSocket callbacks ────────────────────────────────
    async def on_ws_new_listing(self, data: dict) -> None:
        """Called by WSMonitor when a gift is newly listed."""
        if not self._running:
            return
        settings = await self._get_settings()
        if settings.get("trading_enabled") != "1":
            return

        min_profit_pct = float(settings.get("min_profit_percent", "5.0"))
        fee_pct = await self._get_effective_fee(settings)
        max_buy_ton = float(settings.get("max_buy_price_ton", "100.0"))
        undercut_ton = float(settings.get("auto_resell_undercut_ton", "0.01"))
        undercut_nano = ton_to_nano(undercut_ton)

        collection = data.get("collectionName", "")
        listing_floor = self._floor_cache.get(collection, 0)

        if listing_floor <= 0:
            return

        ctx = await self._build_price_context(collection, listing_floor, fee_pct)
        sell_target_nano, method = self._calculate_sell_price(ctx, undercut_nano)
        if sell_target_nano <= 0:
            return

        opp = self._evaluate_opportunity(data, sell_target_nano, listing_floor, fee_pct, method)
        if opp and opp.profit_percent >= min_profit_pct and opp.buy_price_ton <= max_buy_ton:
            logger.info(
                "ws_opportunity_found",
                gift=opp.gift_name,
                profit=f"{opp.profit_percent:.1f}%",
            )
            await self._execute_trade(opp)

    async def on_ws_sale_complete(self, data: dict) -> None:
        """Called when a gift we listed has been sold."""
        gift_id = data.get("id", data.get("giftId", ""))
        if not gift_id:
            return

        trade = await self._db.get_buy_trade_for_gift(gift_id)
        if trade:
            sell_price = data.get("salePrice", data.get("price", 0))
            if sell_price:
                logger.info(
                    "ws_sale_completed",
                    gift_id=gift_id,
                    sell_price=nano_to_ton(sell_price),
                )
