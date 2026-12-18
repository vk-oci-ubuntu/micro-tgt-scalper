import asyncio
import json
import logging
import socket
import websockets
from app.config import settings, bot_state
from app.broker import get_ltp, get_order_status

logger = logging.getLogger(__name__)

class FlattradeWS:
    def __init__(self, on_tick_callback, on_order_callback):
        self.ws = None
        self.on_tick = on_tick_callback
        self.on_order = on_order_callback
        self.subscribed_key: str | None = None
        self.connected: bool = False

    async def subscribe(self, exchange: str, token: str):
        key = f"{exchange}|{token}"
        self.subscribed_key = key
        if self.ws and self.connected:
            await self.ws.send(json.dumps({"t": "t", "k": key}))

    async def unsubscribe(self):
        if self.ws and self.connected and self.subscribed_key:
            await self.ws.send(json.dumps({"t": "u", "k": self.subscribed_key}))
        self.subscribed_key = None

    async def _heartbeat(self, ws):
        try:
            while True:
                await asyncio.sleep(45)
                await ws.send(json.dumps({"t": "h"}))
        except asyncio.CancelledError:
            pass

    async def _market_data_task(self):
        """Dedicated concurrent task: streams/polls live LTP every 200ms without blocking on orders."""
        while True:
            try:
                if not self.connected and bot_state.running and bot_state.active_token:
                    ltp = await get_ltp(bot_state.exchange, bot_state.active_token)
                    bot_state.current_ltp = ltp
                    await self.on_tick(ltp)
            except Exception as e:
                logger.debug(f"Market data poll warning: {e}")
            await asyncio.sleep(0.20)

    async def _order_status_task(self):
        """Dedicated concurrent task: monitors active entry/SL order fills every 250ms."""
        while True:
            try:
                if not self.connected and bot_state.running:
                    active_oid = bot_state.entry_order_id or bot_state.sl_order_id
                    if active_oid:
                        ord_info = await get_order_status(active_oid)
                        if ord_info and ord_info.get("status"):
                            await self.on_order(ord_info)
            except Exception as e:
                logger.debug(f"Order status poll warning: {e}")
            await asyncio.sleep(0.25)

    async def run_forever(self):
        # Launch independent concurrent market-data and order-tracking tasks
        asyncio.create_task(self._market_data_task())
        asyncio.create_task(self._order_status_task())

        ws_url = settings.PI_WEBSOCKET
        uid = settings.USER_ID.upper()

        while True:
            hb_task = None
            try:
                if not bot_state.jkey:
                    await asyncio.sleep(2)
                    continue

                async with websockets.connect(
                    ws_url,
                    family=socket.AF_INET,
                    ping_interval=None
                ) as ws:
                    self.ws = ws
                    await ws.send(json.dumps({
                        "t": "c",
                        "uid": uid,
                        "actid": uid,
                        "source": "API",
                        "susertoken": bot_state.jkey
                    }))

                    async for raw in ws:
                        msg = json.loads(raw)
                        msg_type = msg.get("t")

                        if msg_type == "ck":
                            if str(msg.get("s", "")).upper() == "OK":
                                self.connected = True
                                logger.info(f"Flattrade WebSocket authenticated successfully on {ws_url}")
                                await ws.send(json.dumps({"t": "o", "actid": uid}))
                                if self.subscribed_key:
                                    await ws.send(json.dumps({"t": "t", "k": self.subscribed_key}))
                                hb_task = asyncio.create_task(self._heartbeat(ws))
                            else:
                                logger.warning(f"Flattrade WS auth rejected: {msg}")

                        elif msg_type in ("tk", "tf") and "lp" in msg:
                            if str(msg.get("tk")) == str(bot_state.active_token):
                                ltp = float(msg["lp"])
                                bot_state.current_ltp = ltp
                                await self.on_tick(ltp)

                        elif msg_type == "om":
                            await self.on_order(msg)

            except Exception as e:
                self.connected = False
                self.ws = None
                if hb_task:
                    hb_task.cancel()
                logger.debug(f"WS disconnected: {e}. Retrying in 60s (concurrent REST tasks active)...")
                await asyncio.sleep(60)
