import hashlib
import logging
from urllib.parse import urlparse, parse_qs
import httpx
import pyotp
from app.config import settings, bot_state

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://auth.flattrade.in",
    "Referer": "https://auth.flattrade.in/",
}

async def login_flattrade() -> str:
    """Performs automated TOTP + SHA256 OAuth flow to obtain daily jKey."""
    base_url = settings.AUTH_BASE_URL.strip().rstrip("/")
    api_key = settings.API_KEY.strip()

    async with httpx.AsyncClient(timeout=15.0, headers=HEADERS, follow_redirects=True) as client:
        # 1. Initialize browser session on auth.flattrade.in to get cookies + SID
        await client.get(f"https://auth.flattrade.in/?app_key={api_key}")

        res_sid = await client.post(
            f"{base_url}/auth/session",
            json={"app_key": api_key}
        )
        logger.info(f"/auth/session status={res_sid.status_code} body={res_sid.text!r} headers={dict(res_sid.headers)}")

        sid = ""
        if res_sid.text.strip():
            try:
                sid_json = res_sid.json()
                sid = sid_json.get("sid") if isinstance(sid_json, dict) else str(sid_json)
            except Exception:
                sid = res_sid.text.strip().strip('"')

        if not sid:
            sid = res_sid.headers.get("sid") or client.cookies.get("sid", "")

        if not sid:
            raise RuntimeError(f"Could not extract SID. Body={res_sid.text!r}")

        # 2. Bind SID to app_key on auth portal
        await client.get(f"https://auth.flattrade.in/?app_key={api_key}&sid={sid}")

        # 3. Generate TOTP & Password SHA-256
        totp = pyotp.TOTP(settings.TOTP_SECRET.strip()).now()
        pwd_hash = hashlib.sha256(settings.PASSWORD.strip().encode()).hexdigest()

        login_payload = {
            "UserName": settings.USER_ID.strip(),
            "Password": pwd_hash,
            "PAN_DOB": totp,
            "App": "",
            "ClientID": "",
            "Key": "",
            "APIKey": api_key,
            "Sid": sid,
            "Override": "Y"
        }
        res_auth = await client.post(f"{base_url}/ftauth", json=login_payload)
        if res_auth.status_code != 200:
            raise RuntimeError(f"/ftauth failed [{res_auth.status_code}]: {res_auth.text}")

        auth_data = res_auth.json()
        redirect_url = auth_data.get("RedirectURL", "")
        if not redirect_url:
            raise RuntimeError(f"Flattrade Auth Failed: {auth_data}")

        parsed = urlparse(redirect_url)
        request_code = parse_qs(parsed.query).get("code", [None])[0]
        if not request_code:
            raise RuntimeError("Missing request_code in RedirectURL")

        # 4. Exchange request_code for jKey token
        api_secret_hash = hashlib.sha256(
            f"{api_key}{request_code}{settings.API_SECRET.strip()}".encode()
        ).hexdigest()

        token_res = await client.post(
            f"{base_url}/trade/apitoken",
            json={
                "api_key": api_key,
                "request_code": request_code,
                "api_secret": api_secret_hash
            }
        )
        if token_res.status_code != 200:
            raise RuntimeError(f"/trade/apitoken failed [{token_res.status_code}]: {token_res.text}")

        token_data = token_res.json()
        jkey = token_data.get("token")
        if not jkey:
            raise RuntimeError(f"Failed to retrieve jKey: {token_data}")

        bot_state.jkey = jkey
        logger.info("Flattrade login successful.")
        return jkey

async def verify_pi_session():
    """Calls PiConnect UserDetails so the OMS registers the jKey for WebSocket auth."""
    import json
    pi_host = settings.PI_HOST.strip().rstrip("/")
    uid = settings.USER_ID.strip().upper()
    payload = {"uid": uid}
    body = f"jData={json.dumps(payload)}&jKey={bot_state.jkey}"
    async with httpx.AsyncClient(timeout=10.0) as client:
        res = await client.post(
            f"{pi_host}/UserDetails",
            content=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"}
        )
        logger.info(f"Pi UserDetails check [{res.status_code}]: {res.text[:200]}")
