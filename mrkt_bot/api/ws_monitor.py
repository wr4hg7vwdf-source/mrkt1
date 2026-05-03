"""Real-time WebSocket monitor for MRKT listings (Socket.IO)."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine

import socketio
import structlog

logger = structlog.get_logger()

OnListingCallback = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


class WSMonitor:
    """Socket.IO client for wss://ws.tgmrkt.io.

    Listens for real-time gift listing events and
    triggers a callback when a new listing appears.
    """

    def __init__(
        self,
        ws_url: str = "wss://ws.tgmrkt.io",
        access_token: str = "",
        on_new_listing: OnListingCallback | None = None,
        on_price_change: OnListingCallback | None = None,
        on_sale_complete: OnListingCallback | None = None,
    ) -> None:
        self._url = ws_url
        self._token = access_token
        self._on_new_listing = on_new_listing
        self._on_price_change = on_price_change
        self._on_sale_complete = on_sale_complete
        self._sio: socketio.AsyncClient | None = None
        self._running = False
        self._task: asyncio.Task | None = None  # type: ignore[type-arg]
        self._reconnect_delay = 5

    @property
    def is_connected(self) -> bool:
        return self._sio is not None and self._sio.connected

    def set_token(self, token: str) -> None:
        self._token = token

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._connect_loop())
        logger.info("ws_monitor_starting")

    async def stop(self) -> None:
        self._running = False
        if self._sio and self._sio.connected:
            await self._sio.disconnect()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("ws_monitor_stopped")

    async def _connect_loop(self) -> None:
        while self._running:
            try:
                await self._connect()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("ws_connect_error", error=str(exc))
                await asyncio.sleep(self._reconnect_delay)
                self._reconnect_delay = min(self._reconnect_delay * 2, 60)

    async def _connect(self) -> None:
        self._sio = socketio.AsyncClient(
            reconnection=True,
            reconnection_attempts=10,
            reconnection_delay=2,
            reconnection_delay_max=30,
            logger=False,
            engineio_logger=False,
        )

        self._register_handlers()

        headers = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"

        logger.info("ws_connecting", url=self._url)
        await self._sio.connect(
            self._url,
            headers=headers,
            transports=["websocket"],
        )
        self._reconnect_delay = 5
        logger.info("ws_connected")

        await self._sio.wait()

    def _register_handlers(self) -> None:
        assert self._sio

        @self._sio.on("connect")  # type: ignore[misc]
        async def on_connect() -> None:
            logger.info("ws_socket_connected")
            await self._subscribe()

        @self._sio.on("disconnect")  # type: ignore[misc]
        async def on_disconnect() -> None:
            logger.warning("ws_socket_disconnected")

        @self._sio.on("gift:listed")  # type: ignore[misc]
        async def on_gift_listed(data: dict) -> None:
            logger.debug("ws_gift_listed", data=data)
            if self._on_new_listing:
                try:
                    await self._on_new_listing(data)
                except Exception as exc:
                    logger.error("ws_listing_callback_error", error=str(exc))

        @self._sio.on("gift:price_changed")  # type: ignore[misc]
        async def on_price_changed(data: dict) -> None:
            logger.debug("ws_price_changed", data=data)
            if self._on_price_change:
                try:
                    await self._on_price_change(data)
                except Exception as exc:
                    logger.error("ws_price_callback_error", error=str(exc))

        @self._sio.on("gift:sold")  # type: ignore[misc]
        async def on_gift_sold(data: dict) -> None:
            logger.debug("ws_gift_sold", data=data)
            if self._on_sale_complete:
                try:
                    await self._on_sale_complete(data)
                except Exception as exc:
                    logger.error("ws_sale_callback_error", error=str(exc))

        @self._sio.on("*")  # type: ignore[misc]
        async def on_any(event: str, data: Any = None) -> None:
            logger.debug("ws_event", event=event, data=str(data)[:200] if data else None)

    async def _subscribe(self) -> None:
        """Subscribe to gift listing channels after connecting."""
        assert self._sio
        try:
            await self._sio.emit("subscribe", {"channel": "gifts"})
            logger.info("ws_subscribed", channel="gifts")
        except Exception as exc:
            logger.error("ws_subscribe_error", error=str(exc))
