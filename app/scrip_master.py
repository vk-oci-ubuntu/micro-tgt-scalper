import json
import re
import logging
from datetime import datetime
import httpx
from app.config import settings, bot_state

logger = logging.getLogger(__name__)

class ScripMaster:
    async def sync(self):
        logger.info("Scrip resolver ready (using live Flattrade SearchScrip API).")

    async def resolve_human_query(self, query: str) -> dict:
        """
        Parses natural input like:
        'nifty 29dec 26400 ce' -> searches 'NIFTY29DEC26C26400' via SearchScrip.
        """
        tokens = query.strip().upper().split()
        if len(tokens) < 4:
            raise ValueError("Format must be: `<SYMBOL> <DDMMM> <STRIKE> <CE|PE>` (e.g., `nifty 29dec 26400 ce`)")

        underlying = tokens[0]
        date_part = tokens[1]
        strike = float(tokens[2])
        opt_type = tokens[3]

        if opt_type not in ("CE", "PE"):
            raise ValueError("Option type must be CE or PE.")

        m = re.match(r"^(\d{1,2})([A-Z]{3})(\d{2,4})?$", date_part)
        if not m:
            raise ValueError(f"Invalid date format '{date_part}'. Use DDMMM like 29DEC.")
        day_str = m.group(1).zfill(2)
        mon_str = m.group(2)
        yr_str = (m.group(3)[-2:] if m.group(3) else str(datetime.now().year)[-2:])
        strike_str = f"{strike:g}"
        cp_char = "C" if opt_type == "CE" else "P"

        # Flattrade compact tsym format: e.g., NIFTY29DEC26C26400
        compact_sym = f"{underlying}{day_str}{mon_str}{yr_str}{cp_char}{strike_str}"

        pi_host = settings.PI_HOST.strip().rstrip("/")
        uid = settings.USER_ID.strip().upper()

        async with httpx.AsyncClient(timeout=10.0) as client:
            for stext in (compact_sym, f"{underlying}{day_str}{mon_str}{yr_str}{cp_char}", f"{underlying} {strike_str}"):
                payload = {"uid": uid, "exch": "NFO", "stext": stext}
                body = f"jData={json.dumps(payload)}&jKey={bot_state.jkey}"
                res = await client.post(
                    f"{pi_host}/SearchScrip",
                    content=body,
                    headers={"Content-Type": "application/json"}
                )
                data = res.json()
                if isinstance(data, dict) and data.get("stat") == "Ok" and data.get("values"):
                    for item in data["values"]:
                        tsym = item.get("tsym", "").upper()
                        optt = item.get("optt", "").upper()
                        strprc = float(item.get("strprc", 0) or 0)
                        exd = item.get("exd", "").upper()
                        if (
                            tsym == compact_sym
                            or (optt == opt_type and abs(strprc - strike) < 0.01 and f"{day_str}-{mon_str}" in exd)
                        ):
                            return {
                                "token": str(item["token"]).strip(),
                                "tsym": item["tsym"].strip(),
                                "symbol": underlying,
                                "expiry": exd,
                                "strike": strprc,
                                "opttype": optt,
                                "lotsize": int(float(item.get("ls", 1) or 1)),
                                "ticksize": float(item.get("ti", 0.05) or 0.05),
                            }

        raise LookupError(f"No contract found on Flattrade for `{compact_sym}`")

scrip_master = ScripMaster()
