"""Async HTTP client for MRKT API (api.tgmrkt.io)."""

from __future__ import annotations

import asyncio
import random
from typing import Any

import aiohttp
import structlog

logger = structlog.get_logger()

NANO = 1_000_000_000


def ton_to_nano(ton: float) -> int:
    return int(ton * NANO)


def nano_to_ton(nano: int) -> float:
    return nano / NANO if nano else 0.0


class MRKTClient:
    """Async wrapper around api.tgmrkt.io/api/v1."""

    DEFAULT_HEADERS = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "ru",
        "Origin": "https://cdn.tgmrkt.io",
        "Referer": "https://cdn.tgmrkt.io/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko)"
        ),
    }

    def __init__(
        self,
        access_token: str,
        base_url: str = "https://api.tgmrkt.io/api/v1",
        proxy: str | None = None,
        min_delay: float = 0.3,
        max_delay: float = 1.2,
    ) -> None:
        self._token = access_token
        self._base = base_url.rstrip("/")
        self._proxy = proxy
        self._min_delay = min_delay
        self._max_delay = max_delay
        self._session: aiohttp.ClientSession | None = None

    @property
    def token(self) -> str:
        return self._token

    def set_token(self, token: str) -> None:
        self._token = token
        # Close the existing session so _get_session() rebuilds it with the
        # updated Bearer token in the default headers.
        if self._session and not self._session.closed:
            asyncio.ensure_future(self._session.close())
        self._session = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {**self.DEFAULT_HEADERS, "Authorization": f"Bearer {self._token}"}
            cookie_jar = aiohttp.CookieJar()
            self._session = aiohttp.ClientSession(
                headers=headers,
                cookie_jar=cookie_jar,
                timeout=aiohttp.ClientTimeout(total=15),
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def _delay(self) -> None:
        await asyncio.sleep(random.uniform(self._min_delay, self._max_delay))

    async def _request(
        self, method: str, endpoint: str, json: dict | None = None, params: dict | None = None
    ) -> Any:
        session = await self._get_session()
        url = f"{self._base}{endpoint}"
        await self._delay()

        for attempt in range(3):
            try:
                async with session.request(
                    method, url, json=json, params=params, proxy=self._proxy
                ) as resp:
                    if resp.status == 401:
                        logger.warning("mrkt_auth_expired", endpoint=endpoint)
                        raise AuthExpiredError("MRKT token expired")
                    if resp.status == 429:
                        wait = 2 ** (attempt + 1)
                        logger.warning("mrkt_rate_limit", wait=wait, endpoint=endpoint)
                        await asyncio.sleep(wait)
                        continue
                    resp.raise_for_status()
                    return await resp.json()
            except aiohttp.ClientError as exc:
                if attempt == 2:
                    logger.error("mrkt_request_failed", endpoint=endpoint, error=str(exc))
                    raise
                await asyncio.sleep(1)
        return None

    # ── Auth ───────────────────────────────────────────────
    async def auth(self, init_data: str, photo: str | None = None) -> dict:
        body: dict[str, Any] = {"data": init_data, "appId": None}
        if photo:
            body["photo"] = photo
        result = await self._request("POST", "/auth", json=body)
        if result and result.get("token"):
            self.set_token(result["token"])
        return result

    # ── Profile & Balance ──────────────────────────────────
    async def get_me(self) -> dict:
        return await self._request("GET", "/me")

    async def get_profile(self) -> dict:
        return await self._request("GET", "/profile")

    async def get_balance(self) -> dict:
        return await self._request("GET", "/balance")

    async def get_gift_statistics(self) -> dict:
        """Gift stats: discountPerLevel, userLevel, volumes, cashback."""
        try:
            return await self._request("GET", "/gift-statistics")
        except Exception:
            return {}

    # ── Collections & Metadata ─────────────────────────────
    async def get_collections(self) -> list[dict]:
        """Return all gift collections (includes floorPriceNanoTons)."""
        try:
            data = await self._request("GET", "/gifts/collections")
            return data if isinstance(data, list) else []
        except Exception:
            return []

    async def get_models(self, collections: list[str]) -> list[dict]:
        return await self._request("POST", "/gifts/models", json={"collections": collections})

    async def get_backdrops(self, collections: list[str]) -> list[dict]:
        return await self._request("POST", "/gifts/backdrops", json={"collections": collections})

    async def get_symbols(self, collections: list[str]) -> list[dict]:
        return await self._request("POST", "/gifts/symbols", json={"collections": collections})

    # ── Gift Browsing ──────────────────────────────────────
    async def get_gifts_on_sale(
        self,
        collection_names: list[str] | None = None,
        model_names: list[str] | None = None,
        backdrop_names: list[str] | None = None,
        symbol_names: list[str] | None = None,
        ordering: str = "Price",
        low_to_high: bool = True,
        min_price: int | None = None,
        max_price: int | None = None,
        count: int = 20,
        cursor: str = "",
    ) -> dict:
        return await self._request(
            "POST",
            "/gifts/saling",
            json={
                "collectionNames": collection_names or [],
                "modelNames": model_names or [],
                "backdropNames": backdrop_names or [],
                "symbolNames": symbol_names or [],
                "ordering": ordering,
                "lowToHigh": low_to_high,
                "maxPrice": max_price,
                "minPrice": min_price,
                "mintable": None,
                "number": None,
                "count": min(count, 20),
                "cursor": cursor,
                "query": None,
                "promotedFirst": False,
            },
        )

    async def get_gift_detail(self, gift_id: str) -> dict | None:
        try:
            return await self._request("GET", f"/gifts/gift/{gift_id}")
        except Exception:
            return None

    async def get_gifts_by_ids(self, ids: list[str]) -> list[dict]:
        return await self._request("POST", "/gifts/by-ids", json={"ids": ids})

    async def get_saling_by_ids(self, ids: list[str]) -> list[dict]:
        return await self._request("POST", "/gifts/saling/by-ids", json={"ids": ids})

    # ── Buy ────────────────────────────────────────────────
    async def buy_gifts(self, gifts: list[dict]) -> dict:
        """Buy gifts. Each dict needs 'id' and 'salePrice'."""
        prices = {g["id"]: g.get("salePrice", 0) for g in gifts}
        return await self._request(
            "POST", "/gifts/buy", json={"ids": list(prices.keys()), "prices": prices}
        )

    async def buy_by_price_range(self, params: dict) -> dict:
        return await self._request("POST", "/gifts/buy-by-price-range", json=params)

    # ── Sell / Listing ─────────────────────────────────────
    async def list_for_sale(self, gift_ids: list[str], price_nano: int) -> dict:
        return await self._request(
            "POST", "/gifts/sale", json={"ids": gift_ids, "price": price_nano}
        )

    async def cancel_sale(self, gift_ids: list[str]) -> dict:
        return await self._request("POST", "/gifts/sale/cancel", json={"ids": gift_ids})

    async def change_price(self, gift_ids: list[str], new_price_nano: int) -> dict:
        return await self._request(
            "POST", "/gifts/sale/change-price", json={"ids": gift_ids, "newPrice": new_price_nano}
        )

    # ── History & Transactions ─────────────────────────────
    async def get_history(self, limit: int = 20, from_cursor: str | None = None) -> dict:
        params: dict[str, Any] = {"limit": limit}
        if from_cursor:
            params["from"] = from_cursor
        return await self._request("GET", "/history", params=params)

    async def get_pending_history(self, limit: int = 20, from_cursor: str | None = None) -> dict:
        params: dict[str, Any] = {"limit": limit}
        if from_cursor:
            params["from"] = from_cursor
        return await self._request("GET", "/history/pending", params=params)

    async def await_transactions(self) -> list[dict]:
        try:
            return await self._request("GET", "/transactions/await")
        except Exception:
            return []

    async def claim_transaction(self, transaction_id: str) -> dict:
        return await self._request("POST", f"/transactions/{transaction_id}")

    # ── Wallet ─────────────────────────────────────────────
    async def get_wallet(self) -> dict:
        return await self._request("GET", "/wallet")

    # ── Feed (completed sales / market activity) ────────────
    async def get_feed(
        self,
        count: int = 20,
        cursor: str = "",
        collection_names: list[str] | None = None,
    ) -> dict:
        body: dict[str, Any] = {"count": min(count, 20), "cursor": cursor}
        if collection_names:
            body["collectionNames"] = collection_names
        return await self._request("POST", "/feed", json=body)

    # ── Orders (limit orders) ──────────────────────────────
    async def create_order(self, order_params: dict) -> dict:
        return await self._request("POST", "/orders/create", json=order_params)

    async def get_my_orders(self) -> dict:
        return await self._request("GET", "/orders/get-my-orders")

    async def get_top_orders(self) -> dict:
        return await self._request("GET", "/orders/top")


class AuthExpiredError(Exception):
    pass
