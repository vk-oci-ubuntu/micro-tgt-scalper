import json
import logging
import httpx
from app.config import settings, bot_state

logger = logging.getLogger(__name__)

_client: httpx.AsyncClient | None = None

def get_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=8.0,
            limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=30.0),
            headers={"Content-Type": "application/json"}
        )
    return _client

def round_tick(price: float, tick: float = 0.05) -> float:
    return round(round(price / tick) * tick, 2)

async def _post_pi(endpoint: str, payload: dict) -> dict:
    pi_host = settings.PI_HOST.strip().rstrip("/")
    body = f"jData={json.dumps(payload)}&jKey={bot_state.jkey}"
    client = get_http_client()
    res = await client.post(f"{pi_host}/{endpoint}", content=body)
    data = res.json()
    if isinstance(data, dict) and data.get("stat") == "Not_Ok":
        raise RuntimeError(f"Flattrade {endpoint} error: {data.get('emsg')}")
    return data

async def get_ltp(exchange: str, token: str) -> float:
    data = await _post_pi("GetQuotes", {
        "uid": settings.USER_ID.strip().upper(),
        "exch": exchange,
        "token": token
    })
    return float(data["lp"])

async def place_order(
    exchange: str,
    tsym: str,
    qty: int,
    side: str,          # "B" or "S"
    order_type: str,    # "LMT", "MKT", "SL-LMT"
    price: float = 0.0,
    trigger_price: float = 0.0,
    remarks: str = "SCALPER"
) -> str:
    uid = settings.USER_ID.strip().upper()
    payload = {
        "uid": uid,
        "actid": uid,
        "exch": exchange,
        "tsym": tsym,
        "qty": str(qty),
        "prc": str(round_tick(price)),
        "trgprc": str(round_tick(trigger_price)) if trigger_price > 0 else "0",
        "dscqty": "0",
        "prd": "M",
        "trantype": side,
        "prctyp": order_type,
        "ret": "DAY",
        "remarks": remarks
    }
    res = await _post_pi("PlaceOrder", payload)
    return str(res["norenordno"])

async def modify_order(
    order_id: str,
    exchange: str,
    tsym: str,
    qty: int,
    order_type: str,
    price: float,
    trigger_price: float = 0.0
) -> bool:
    payload = {
        "uid": settings.USER_ID.strip().upper(),
        "exch": exchange,
        "norenordno": str(order_id),
        "tsym": tsym,
        "qty": str(qty),
        "prctyp": order_type,
        "prc": str(round_tick(price)),
        "trgprc": str(round_tick(trigger_price)) if trigger_price > 0 else "0",
        "ret": "DAY"
    }
    await _post_pi("ModifyOrder", payload)
    return True

async def cancel_order(order_id: str) -> bool:
    try:
        await _post_pi("CancelOrder", {
            "uid": settings.USER_ID.strip().upper(),
            "norenordno": str(order_id)
        })
        return True
    except Exception as e:
        logger.warning(f"CancelOrder {order_id} warning: {e}")
        return False

async def get_order_status(order_id: str) -> dict:
    orders = await _post_pi("OrderBook", {"uid": settings.USER_ID.strip().upper()})
    if isinstance(orders, list):
        for o in orders:
            if str(o.get("norenordno")) == str(order_id):
                return o
    return {}
