"""Loopback HTTP interface for monitoring and pausing the trading cycle."""

import asyncio
import csv
import io
import os
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from aiohttp import web

import config
from trade_logger import record_status, ton

ASSETS = Path(__file__).with_name("web")
TRADE_FIELDS = ("timestamp", "logged_at", "type", "token_pair", "amount", "dex", "reasoning")
STARTUP_STATUS = web.AppKey("startup_status", dict)
PENDING_REVIEW_SECONDS = 300


def pending_details(record, check, now, *, demo=False):
    try:
        submitted_at = datetime.fromisoformat(record.get("logged_at") or record["timestamp"])
        age_seconds = max(0, int(now.timestamp() - submitted_at.timestamp()))
    except (KeyError, TypeError, ValueError, OverflowError):
        age_seconds = None
    expires_at = record.get("expires_at")
    expired = type(expires_at) is int and expires_at <= now.timestamp()
    message_hash = record["message_hash"]
    return {
        "pair": record.get("token_pair"),
        "age_seconds": age_seconds,
        "expired": expired,
        "needs_review": expired or (age_seconds is not None and age_seconds >= PENDING_REVIEW_SECONDS),
        "checked_at": check.get("checked_at"),
        "check_result": check.get("result"),
        "message_hash": message_hash if not demo and re.fullmatch(r"[a-fA-F0-9]{64}", str(message_hash)) else None,
    }


def trade_details(record):
    status = record_status(record)
    row = {field: record.get(field) for field in TRADE_FIELDS}
    row["status"] = status
    fill = record.get("fill")
    if not fill or status not in {"confirmed", "failed"}:
        return row
    for label, key in (("balance_change_ton", "wallet_delta_nano"),
                       ("network_fees_ton", "network_fee_nano")):
        row[label] = ton(fill[key])
    for label, key in (("cost_basis_ton", "cost_basis_nano"), ("pnl_ton", "realized_pnl_nano")):
        if record.get(key) is not None:
            row[label] = ton(record[key])
    row["transaction_hash"] = fill.get("transaction_hash")
    if status == "confirmed":
        token = record["token_pair"].split("/")[1]
        units = ("TON", token) if record["type"] == "buy" else (token, "TON")
        for side, unit in zip(("input", "output"), units):
            decimals = 9 if unit == "TON" else config.TOKEN_DECIMALS[token]
            row[side] = format(Decimal(fill[f"{side}_raw"]) / 10**decimals, "f")
            row[f"{side}_unit"] = unit
    return row


def export_journal(records):
    fields = (*TRADE_FIELDS, "status", "input", "input_unit", "output", "output_unit",
              "balance_change_ton", "network_fees_ton", "cost_basis_ton", "pnl_ton", "transaction_hash")
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for record in records:
        row = trade_details(record)
        # Spreadsheet apps can execute formulas even in quoted CSV cells.
        for field in TRADE_FIELDS:
            value = row[field]
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                row[field] = "'" + value
        writer.writerow(row)
    return "\ufeff" + stream.getvalue()


def make_app(bot, port, *, demo=False):
    @web.middleware
    async def local_requests(request, handler):
        if request.host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            raise web.HTTPForbidden()
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    app = web.Application(middlewares=[local_requests])
    app[STARTUP_STATUS] = {"state": "demo" if demo else "connecting"}

    async def status(request):
        if bot.running:
            state = "paused" if not bot.resume_event.is_set() else "running"
        else:
            state = request.app[STARTUP_STATUS]["state"]
        trades = [trade_details(record) for record in reversed(bot.trade_logger.trades[-30:])]
        scope = request.query.get("scope", "all")
        if scope not in {"all", "session"}:
            raise web.HTTPBadRequest(text="Unknown statistics period")
        stats = bot.trade_logger.get_stats(session=scope == "session")
        pnl = stats["realized_pnl_nano"]
        pending = bot.trade_logger.pending()
        checks = getattr(bot, "confirmation_checks", {})
        journal = getattr(bot, "cycle_journal", None)
        now = datetime.now().astimezone()
        return web.json_response({
            "state": state,
            "real_trading": not demo and config.ENABLE_REAL_TRADING,
            "cycle_active": bot.cycle_active,
            "interval": config.CHECK_INTERVAL,
            "last_cycle": bot.last_cycle,
            "last_result": bot.last_result,
            "balances": bot.balances,
            "balances_at": bot.balances_at,
            "balances_unavailable": bot.balances_unavailable,
            "market_pools": bot.market_pools,
            "model": config.GEMINI_MODEL,
            "stats": {
                "scope": scope,
                "counts": stats["statuses"],
                "total": stats["total_records"],
                "turnover_ton": ton(stats["ton_turnover_nano"]),
                "fees_ton": ton(stats["network_fees_nano"]),
                "wallet_costs_ton": ton(stats["wallet_costs_nano"]),
                "failed_costs_ton": ton(stats["failed_costs_nano"]),
                "volumes": stats["input_volumes"],
                "pnl_ton": ton(pnl) if pnl is not None else None,
                "unknown_pnl_sales": stats["unknown_pnl_sales"],
            },
            "pending": len(pending),
            "pending_orders": [pending_details(record, checks.get(record["message_hash"], {}), now, demo=demo)
                               for record in pending],
            "cycles": list(reversed(journal.entries[-20:])) if journal else [],
            "trades": trades,
        })

    async def control(request):
        # Cross-origin pages cannot send this header without a CORS preflight.
        if request.headers.get("X-Panel-Request") != "1":
            raise web.HTTPForbidden()
        if not bot.running:
            raise web.HTTPConflict()
        if request.match_info["action"] == "pause":
            bot.resume_event.clear()
        else:
            bot.resume_event.set()
        return await status(request)

    async def journal_csv(request):
        return web.Response(text=export_journal(bot.trade_logger.trades),
                            content_type="text/csv", charset="utf-8",
                            headers={"Content-Disposition": 'attachment; filename="ai-ton-trades.csv"'})

    async def asset(request):
        name = request.match_info.get("name", "index.html")
        return web.FileResponse(ASSETS / name)

    app.router.add_get("/", asset)
    app.router.add_get(r"/{name:panel\.css|panel\.js}", asset)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/journal.csv", journal_csv)
    app.router.add_post("/api/{action:pause|resume}", control)
    return app


async def serve_panel(bot, *, demo=False):
    port = int(os.getenv("WEB_PORT", "3000"))
    if not 1 <= port <= 65535:
        raise ValueError("WEB_PORT must be between 1 and 65535")

    app = make_app(bot, port, demo=demo)

    async def run_bot():
        if demo:
            return
        if not config.WALLET_MNEMONIC.strip():
            app[STARTUP_STATUS]["state"] = "unconfigured"
            return
        try:
            await bot.run()
        except Exception as exc:
            print(f"[X] Bot stopped: {exc}")
            app[STARTUP_STATUS]["state"] = "error"
        else:
            app[STARTUP_STATUS]["state"] = "stopped"

    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
        print(f"[WEB] http://127.0.0.1:{port}/", flush=True)
        task = asyncio.create_task(run_bot())
        try:
            await asyncio.Event().wait()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        await runner.cleanup()
