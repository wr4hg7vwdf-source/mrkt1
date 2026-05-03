"""Telegram bot handlers — admin dashboard, history, settings."""

from __future__ import annotations

import time
from typing import Any

import structlog
from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from mrkt_bot.api.client import MRKTClient, nano_to_ton
from mrkt_bot.db.database import Database
from mrkt_bot.trading.engine import TradingEngine

logger = structlog.get_logger()
router = Router()


def _is_admin(msg: Message, admin_ids: list[int]) -> bool:
    return msg.from_user is not None and msg.from_user.id in admin_ids


def _fmt_ton(val: float) -> str:
    return f"{val:.4f}"


# ── /start ──────────────────────────────────────────────
@router.message(Command("start"))
async def cmd_start(message: Message, admin_ids: list[int], **kwargs: Any) -> None:
    if not _is_admin(message, admin_ids):
        await message.answer("Access denied.")
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="Dashboard", callback_data="dashboard")
    kb.button(text="History", callback_data="history")
    kb.button(text="Settings", callback_data="settings")
    kb.button(text="Floor Prices", callback_data="floors")
    kb.button(text="Check Market", callback_data="market_check")
    kb.adjust(2)
    await message.answer(
        "MRKT Trading Bot\n\nChoose an option:",
        reply_markup=kb.as_markup(),
    )


# ── Dashboard ───────────────────────────────────────────
@router.callback_query(F.data == "dashboard")
async def cb_dashboard(
    callback: CallbackQuery,
    db: Database,
    engine: TradingEngine,
    client: MRKTClient,
    **kwargs: Any,
) -> None:
    stats = await db.get_profit_stats()
    try:
        balance_data = await client.get_balance()
        balance_ton = nano_to_ton(balance_data.get("balance", 0))
    except Exception:
        balance_ton = 0.0

    status = "RUNNING" if engine.is_running else "STOPPED"

    text = (
        f"<b>Dashboard</b>\n\n"
        f"Status: <b>{status}</b>\n"
        f"Balance: <b>{_fmt_ton(balance_ton)} TON</b>\n\n"
        f"<b>Profit</b>\n"
        f"24h: {_fmt_ton(stats['profit_24h'])} TON ({int(stats['trades_24h'])} trades)\n"
        f"7d: {_fmt_ton(stats['profit_7d'])} TON ({int(stats['trades_7d'])} trades)\n"
        f"All: {_fmt_ton(stats['profit_all'])} TON ({int(stats['trades_all'])} trades)\n"
    )

    kb = InlineKeyboardBuilder()
    if engine.is_running:
        kb.button(text="STOP Trading", callback_data="trading_stop")
    else:
        kb.button(text="START Trading", callback_data="trading_start")
    kb.button(text="Refresh", callback_data="dashboard")
    kb.button(text="Back", callback_data="menu")
    kb.adjust(2)

    await callback.message.edit_text(text, reply_markup=kb.as_markup(), parse_mode="HTML")  # type: ignore[union-attr]
    await callback.answer()


# ── Start/Stop Trading ──────────────────────────────────
@router.callback_query(F.data == "trading_start")
async def cb_trading_start(
    callback: CallbackQuery, db: Database, engine: TradingEngine, **kwargs: Any
) -> None:
    await db.set_setting("trading_enabled", "1")
    await engine.start()
    await callback.answer("Trading STARTED", show_alert=True)
    await cb_dashboard(callback, db=db, engine=engine, client=kwargs.get("client"), **kwargs)


@router.callback_query(F.data == "trading_stop")
async def cb_trading_stop(
    callback: CallbackQuery, db: Database, engine: TradingEngine, **kwargs: Any
) -> None:
    await db.set_setting("trading_enabled", "0")
    await engine.stop()
    await callback.answer("Trading STOPPED", show_alert=True)
    await cb_dashboard(callback, db=db, engine=engine, client=kwargs.get("client"), **kwargs)


# ── History ─────────────────────────────────────────────
@router.callback_query(F.data == "history")
async def cb_history(callback: CallbackQuery, db: Database, **kwargs: Any) -> None:
    pairs = await db.get_completed_pairs(limit=15)
    if not pairs:
        recent = await db.get_recent_trades(limit=15)
        if not recent:
            text = "<b>Trade History</b>\n\nNo trades yet."
        else:
            lines = ["<b>Recent Trades</b>\n"]
            for t in recent:
                ts = time.strftime("%m/%d %H:%M", time.localtime(t["created_at"]))
                lines.append(
                    f"{'BUY' if t['action'] == 'buy' else 'SELL'} "
                    f"<b>{t['gift_name']}</b> | "
                    f"{_fmt_ton(t['price_ton'])} TON | "
                    f"{t['status']} | {ts}"
                )
            text = "\n".join(lines)
    else:
        lines = ["<b>Trade History</b>\n"]
        for p in pairs:
            net = p["sell_price"] - p["buy_price"]
            ts = time.strftime("%m/%d %H:%M", time.localtime(p["sell_time"]))
            lines.append(
                f"<b>{p['gift_name']}</b> | "
                f"Buy: {_fmt_ton(p['buy_price'])} | "
                f"Sell: {_fmt_ton(p['sell_price'])} | "
                f"Net: {_fmt_ton(net)} TON | {ts}"
            )
        text = "\n".join(lines)

    kb = InlineKeyboardBuilder()
    kb.button(text="Back", callback_data="menu")
    await callback.message.edit_text(text, reply_markup=kb.as_markup(), parse_mode="HTML")  # type: ignore[union-attr]
    await callback.answer()


# ── Settings ────────────────────────────────────────────
@router.callback_query(F.data == "settings")
async def cb_settings(callback: CallbackQuery, db: Database, **kwargs: Any) -> None:
    settings = await db.get_all_settings()
    text = "<b>Settings</b>\n\n"
    for key, val in sorted(settings.items()):
        text += f"<code>{key}</code> = <b>{val}</b>\n"

    text += "\nTo change: /set key value"

    kb = InlineKeyboardBuilder()
    kb.button(text="Back", callback_data="menu")
    await callback.message.edit_text(text, reply_markup=kb.as_markup(), parse_mode="HTML")  # type: ignore[union-attr]
    await callback.answer()


@router.message(Command("set"))
async def cmd_set(message: Message, db: Database, admin_ids: list[int], **kwargs: Any) -> None:
    if not _is_admin(message, admin_ids):
        return
    assert message.text is not None
    parts = message.text.split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Usage: /set key value\n\nExample: /set min_profit_percent 7.5")
        return
    key, value = parts[1], parts[2]
    await db.set_setting(key, value)
    await message.answer(f"Set <code>{key}</code> = <b>{value}</b>", parse_mode="HTML")


# ── Floor Prices ────────────────────────────────────────
@router.callback_query(F.data == "floors")
async def cb_floors(
    callback: CallbackQuery, client: MRKTClient, engine: TradingEngine, **kwargs: Any
) -> None:
    try:
        collections_data = await client.get_collections()
    except Exception:
        await callback.answer("Failed to fetch collections", show_alert=True)
        return

    if not collections_data:
        await callback.answer("No collections found", show_alert=True)
        return

    lines = ["<b>Floor Prices</b>\n"]
    coll_list = collections_data if isinstance(collections_data, list) else []
    for coll in coll_list[:20]:
        name = coll.get("name", coll.get("collectionName", "Unknown"))
        floor_val = coll.get("floorPrice", 0)
        floor_ton = nano_to_ton(floor_val) if isinstance(floor_val, int) and floor_val > 0 else 0
        if floor_ton > 0:
            lines.append(f"<b>{name}</b>: {_fmt_ton(floor_ton)} TON")

    if len(lines) == 1:
        lines.append("No floor data available.")

    kb = InlineKeyboardBuilder()
    kb.button(text="Refresh", callback_data="floors")
    kb.button(text="Back", callback_data="menu")
    kb.adjust(2)
    await callback.message.edit_text(  # type: ignore[union-attr]
        "\n".join(lines), reply_markup=kb.as_markup(), parse_mode="HTML"
    )
    await callback.answer()


# ── Market Check ────────────────────────────────────────
@router.callback_query(F.data == "market_check")
async def cb_market_check(
    callback: CallbackQuery, client: MRKTClient, **kwargs: Any
) -> None:
    await callback.answer()
    await callback.message.edit_text(  # type: ignore[union-attr]
        "⏳ Fetching gifts from MRKT marketplace…"
    )

    try:
        result = await client.get_gifts_on_sale(count=20)
    except Exception as exc:
        kb = InlineKeyboardBuilder()
        kb.button(text="Retry", callback_data="market_check")
        kb.button(text="Back", callback_data="menu")
        kb.adjust(2)
        await callback.message.edit_text(  # type: ignore[union-attr]
            f"<b>Market Check</b>\n\n❌ API error:\n<code>{exc}</code>",
            reply_markup=kb.as_markup(),
            parse_mode="HTML",
        )
        return

    gifts: list[dict] = result.get("gifts", []) if isinstance(result, dict) else []
    total: int = result.get("total", len(gifts)) if isinstance(result, dict) else len(gifts)

    lines = ["<b>Market Check</b>\n"]

    if not gifts:
        lines.append("⚠️ No gifts returned — API may be down or token expired.")
    else:
        lines.append(f"✅ API is responding\n")
        lines.append(f"Gifts visible: <b>{total}</b> (showing top {len(gifts)})\n")
        lines.append("<b>Cheapest listings:</b>")
        for gift in gifts[:5]:
            name = gift.get("title") or gift.get("name") or "Unknown"
            collection = gift.get("collectionName", "")
            price_nano = gift.get("salePrice") or gift.get("price") or 0
            price_ton = nano_to_ton(int(price_nano)) if price_nano else 0.0
            label = f"{collection} — {name}" if collection else name
            lines.append(f"• <b>{label}</b>: {_fmt_ton(price_ton)} TON")

    kb = InlineKeyboardBuilder()
    kb.button(text="Refresh", callback_data="market_check")
    kb.button(text="Back", callback_data="menu")
    kb.adjust(2)
    await callback.message.edit_text(  # type: ignore[union-attr]
        "\n".join(lines),
        reply_markup=kb.as_markup(),
        parse_mode="HTML",
    )


# ── Menu ────────────────────────────────────────────────
@router.callback_query(F.data == "menu")
async def cb_menu(callback: CallbackQuery, **kwargs: Any) -> None:
    kb = InlineKeyboardBuilder()
    kb.button(text="Dashboard", callback_data="dashboard")
    kb.button(text="History", callback_data="history")
    kb.button(text="Settings", callback_data="settings")
    kb.button(text="Floor Prices", callback_data="floors")
    kb.button(text="Check Market", callback_data="market_check")
    kb.adjust(2)
    await callback.message.edit_text(  # type: ignore[union-attr]
        "MRKT Trading Bot\n\nChoose an option:",
        reply_markup=kb.as_markup(),
    )
    await callback.answer()


# ── Manual buy/sell ─────────────────────────────────────
@router.message(Command("buy"))
async def cmd_buy(
    message: Message,
    client: MRKTClient,
    db: Database,
    admin_ids: list[int],
    **kwargs: Any,
) -> None:
    if not _is_admin(message, admin_ids):
        return
    assert message.text is not None
    parts = message.text.split()
    if len(parts) < 2:
        await message.answer("Usage: /buy gift_id")
        return
    gift_id = parts[1]
    detail = await client.get_gift_detail(gift_id)
    if not detail:
        await message.answer("Gift not found.")
        return

    price = detail.get("salePrice", 0)
    name = detail.get("title", gift_id)
    await message.answer(
        f"Buying <b>{name}</b> for {_fmt_ton(nano_to_ton(price))} TON...",
        parse_mode="HTML",
    )
    try:
        result = await client.buy_gifts([{"id": gift_id, "salePrice": price}])
        await db.record_trade(
            gift_id=gift_id,
            gift_name=name,
            collection=detail.get("collectionName", ""),
            model=detail.get("modelName", ""),
            action="buy",
            price_nano=price,
            price_ton=nano_to_ton(price),
            status="completed",
        )
        await message.answer(f"Bought <b>{name}</b>!\n{result}", parse_mode="HTML")
    except Exception as exc:
        await message.answer(f"Buy failed: {exc}")


@router.message(Command("sell"))
async def cmd_sell(
    message: Message,
    client: MRKTClient,
    db: Database,
    admin_ids: list[int],
    **kwargs: Any,
) -> None:
    if not _is_admin(message, admin_ids):
        return
    assert message.text is not None
    parts = message.text.split()
    if len(parts) < 3:
        await message.answer("Usage: /sell gift_id price_in_ton")
        return
    gift_id = parts[1]
    price_ton = float(parts[2])
    from mrkt_bot.api.client import ton_to_nano

    price_nano = ton_to_nano(price_ton)
    try:
        result = await client.list_for_sale([gift_id], price_nano)
        await message.answer(f"Listed for {_fmt_ton(price_ton)} TON!\n{result}", parse_mode="HTML")
    except Exception as exc:
        await message.answer(f"Sell failed: {exc}")


# ── Balance ─────────────────────────────────────────────
@router.message(Command("balance"))
async def cmd_balance(
    message: Message,
    client: MRKTClient,
    admin_ids: list[int],
    **kwargs: Any,
) -> None:
    if not _is_admin(message, admin_ids):
        return
    try:
        bal = await client.get_balance()
        text = f"Balance: <b>{_fmt_ton(nano_to_ton(bal.get('balance', 0)))} TON</b>"
        stars = bal.get("stars", 0)
        if stars:
            text += f"\nStars: {stars}"
    except Exception as exc:
        text = f"Error: {exc}"
    await message.answer(text, parse_mode="HTML")


# ── Floor ───────────────────────────────────────────────
@router.message(Command("floor"))
async def cmd_floor(
    message: Message,
    engine: TradingEngine,
    admin_ids: list[int],
    **kwargs: Any,
) -> None:
    if not _is_admin(message, admin_ids):
        return
    assert message.text is not None
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await message.answer("Usage: /floor Collection Name")
        return
    coll = parts[1]
    price = await engine.get_floor_price(coll)
    if price > 0:
        await message.answer(f"Floor for <b>{coll}</b>: {_fmt_ton(price)} TON", parse_mode="HTML")
    else:
        await message.answer(f"No listings found for '{coll}'.")
