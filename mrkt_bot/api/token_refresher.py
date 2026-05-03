"""Auto-refresh MRKT access token via Pyrogram session."""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import unquote

import aiohttp
import structlog

logger = structlog.get_logger()

REFRESH_INTERVAL = 86400  # refresh every 24h (token lives ~30d)


class TokenRefresher:
    """Keeps the MRKT access_token alive by re-authenticating via Telegram.

    Requires a Pyrogram session file (.session).
    Set env vars: TG_API_ID, TG_API_HASH, TG_SESSION_PATH.
    """

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        session_path: str,
        mrkt_base_url: str = "https://api.tgmrkt.io/api/v1",
        on_token_refreshed: object | None = None,
    ) -> None:
        self._api_id = api_id
        self._api_hash = api_hash
        self._session_path = session_path
        self._base_url = mrkt_base_url
        self._on_token_refreshed = on_token_refreshed
        self._running = False
        self._task: asyncio.Task | None = None  # type: ignore[type-arg]

    async def start(self) -> str | None:
        """Do an immediate refresh and start the background loop.

        Returns the new token or None on failure.
        """
        token = await self.refresh_once()
        self._running = True
        self._task = asyncio.create_task(self._loop())
        return token

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def refresh_once(self) -> str | None:
        """Get a fresh MRKT token using Pyrogram session."""
        try:
            from pyrogram import Client
            from pyrogram.raw.functions.messages import RequestAppWebView
            from pyrogram.raw.types import InputBotAppShortName

            session_name = Path(self._session_path).stem
            workdir = str(Path(self._session_path).parent)

            client = Client(
                session_name,
                api_id=self._api_id,
                api_hash=self._api_hash,
                workdir=workdir,
            )

            async with client:
                bot_peer = await client.resolve_peer("mrkt")
                me = await client.get_me()

                app = InputBotAppShortName(bot_id=bot_peer, short_name="app")

                view = await client.invoke(
                    RequestAppWebView(
                        peer=bot_peer,
                        app=app,
                        platform="android",
                        write_allowed=True,
                    )
                )

                url = view.url
                if "tgWebAppData=" not in url:
                    logger.error("token_refresh_no_init_data", url=url[:100])
                    return None

                init_data = unquote(url.split("tgWebAppData=")[1].split("&tgWebAppVersion")[0])

                photo = None
                if me.photo and me.photo.small_file_id:
                    photo = f"https://t.me/i/userpic/320/{me.photo.small_file_id}.svg"

                async with aiohttp.ClientSession() as session:
                    async with session.post(
                        f"{self._base_url}/auth",
                        json={"data": init_data, "photo": photo, "appId": None},
                        headers={
                            "Content-Type": "application/json",
                            "Origin": "https://cdn.tgmrkt.io",
                            "Referer": "https://cdn.tgmrkt.io/",
                        },
                    ) as resp:
                        resp.raise_for_status()
                        data = await resp.json()
                        token = data.get("token")

                if token:
                    logger.info("mrkt_token_refreshed", token_prefix=token[:8])
                    if self._on_token_refreshed and callable(self._on_token_refreshed):
                        await self._on_token_refreshed(token)  # type: ignore[misc]
                    return token
                else:
                    logger.error("token_refresh_no_token", response=data)
                    return None

        except ImportError:
            logger.error("pyrogram_not_installed")
            return None
        except Exception as exc:
            logger.error("token_refresh_failed", error=str(exc))
            return None

    async def _loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(REFRESH_INTERVAL)
                await self.refresh_once()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("token_refresh_loop_error", error=str(exc))
                await asyncio.sleep(300)
