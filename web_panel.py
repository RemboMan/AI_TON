"""Loopback HTTP interface for monitoring and pausing the trading cycle."""

import asyncio
import os
from pathlib import Path

from aiohttp import web

import config
from trade_logger import record_status, ton

ASSETS = Path(__file__).with_name("web")
TRADE_FIELDS = ("timestamp", "logged_at", "type", "token_pair", "amount", "dex", "reasoning")
STARTUP_STATUS = web.AppKey("startup_status", dict)


def make_app(bot, port):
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
    app[STARTUP_STATUS] = {"state": "connecting"}

    async def status(request):
        if bot.running:
            state = "paused" if not bot.resume_event.is_set() else "running"
        else:
            state = request.app[STARTUP_STATUS]["state"]
        trades = [
            {**{field: trade.get(field) for field in TRADE_FIELDS},
             "status": record_status(trade)}
            for trade in reversed(bot.trade_logger.trades[-30:])
        ]
        stats = bot.trade_logger.get_stats()
        pnl = stats["realized_pnl_nano"]
        return web.json_response({
            "state": state,
            "real_trading": config.ENABLE_REAL_TRADING,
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
                "counts": stats["statuses"],
                "total": stats["total_records"],
                "turnover_ton": ton(stats["ton_turnover_nano"]),
                "fees_ton": ton(stats["network_fees_nano"]),
                "pnl_ton": ton(pnl) if pnl is not None else None,
                "unknown_pnl_sales": stats["unknown_pnl_sales"],
            },
            "pending": len(bot.trade_logger.pending()),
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

    async def asset(request):
        name = request.match_info.get("name", "index.html")
        return web.FileResponse(ASSETS / name)

    app.router.add_get("/", asset)
    app.router.add_get(r"/{name:panel\.css|panel\.js}", asset)
    app.router.add_get("/api/status", status)
    app.router.add_post("/api/{action:pause|resume}", control)
    return app


async def serve_panel(bot):
    port = int(os.getenv("WEB_PORT", "3000"))
    if not 1 <= port <= 65535:
        raise ValueError("WEB_PORT must be between 1 and 65535")

    app = make_app(bot, port)

    async def run_bot():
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
