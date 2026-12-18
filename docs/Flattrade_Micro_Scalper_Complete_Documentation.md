# Flattrade Automated Micro-Scalper (`mini-no-nonsense-trader`)
**Complete End-to-End Technical Architecture, Operations Manual, Development Post-Mortem & Future Roadmap**

| Attribute | Value |
| :--- | :--- |
| **Broker & API** | Flattrade Pi Connect API v2 (`PiConnectAPI` / `authapi.flattrade.in`) |
| **Control Interface** | Telegram Bot API (`python-telegram-bot v21.6`) |
| **Runtime Stack** | Python 3.12 (`asyncio`), `httpx`, `websockets`, `pyotp`, `apscheduler` |
| **Host & Container** | Ubuntu 24.04 LTS (OCI VM) + Docker Compose |
| **Project Directory** | `~/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader` |
| **Externalized Secrets** | `/home/ubuntu/keys/.env` |

---

## 1. Executive Overview & Core Trading Logic

**`mini-no-nonsense-trader`** is a stripped-down, headless Python algorithmic execution daemon built specifically for NFO options micro-scalping on Flattrade (₹0 brokerage). All UI dashboards, charting layers, databases, and multi-strategy abstractions were removed in favor of a single deterministic loop controlled entirely via Telegram.

### Core Strategy Specification
1. **Human Contract Input:** Send a natural-language option contract in Telegram (e.g., `nifty 29dec 26400 ce`).
2. **Dynamic Resolution & Quote Fetch:** The bot resolves the exact Flattrade `TradingSymbol`, `Token`, `LotSize`, and `TickSize` via `SearchScrip`, fetches the live Last Traded Price (LTP), and prints it to Telegram.
3. **Discounted Limit Entry:** Places a Limit Buy (`LMT`) order at `LTP - entry_offset` (default `0.05` points below LTP) for `lots` contracts (default `1` lot). If unfilled after `entry_timeout_sec` (default `15s`), it cancels and re-quotes at the fresh LTP.
4. **Dual-Leg Risk & Target Protection:** Upon entry fill confirmation:
   - Immediately places an exchange-side Stop-Loss Limit order (`SL-LMT`) at `fill_price - sl_points` (default `1.00` point below actual fill price).
   - Monitors live ticks for Target Price = `reference_price + target_points` (default `0.50` points above initial LTP or actual fill price, configurable via `/ref`).
5. **Auto-Repeat on Win / Hard Stop on First Loss:**
   - **Target Hit:** Cancels the exchange Stop-Loss order first (preventing double-sell), exits immediately via a Marketable Limit Sell (`LMT` at `LTP - 0.50`), logs the profit to Telegram, and immediately initiates the next buy cycle.
   - **Stop-Loss Hit:** Logs the loss to Telegram, immediately halts the execution loop, cancels any residual orders, and returns to `IDLE` awaiting your next manual input.

---

## 2. System Architecture & Module Breakdown

The application runs inside a single Docker container (`flattrade-scalper`) as an asynchronous event loop coordinating four subsystems: Authentication, Market/Order Data Feed, Finite State Machine Execution Engine, and Telegram Command Handler.

### Directory Structure

```text
mini-no-nonsense-trader/
├── dockerfile                 # Python 3.12-slim container with TZ=Asia/Kolkata
├── docker-compose.yml         # Maps /home/ubuntu/keys/.env & sets restart: unless-stopped
├── requirements.txt           # Pinned production dependencies
└── app/
    ├── __init__.py            # Package marker (0 bytes)
    ├── config.py              # Pydantic settings + runtime mutable ScalperConfig & BotState
    ├── auth.py                # Automated TOTP + SHA-256 OAuth flow + Pi UserDetails verification
    ├── scrip_master.py        # Natural-language option parser -> Flattrade SearchScrip resolver
    ├── broker.py              # Async REST wrapper (GetQuotes, PlaceOrder, CancelOrder, OrderBook)
    ├── ws_feed.py             # Hybrid WebSocket client + 250ms REST fallback poller
    ├── engine.py              # Deterministic Finite State Machine (FSM) scalping loop
    └── telegram_bot.py        # Telegram commands, parameter mutators, & 08:45 IST cron scheduler
```

### Module Responsibilities

| Module | Key Classes / Functions | Technical Responsibility |
| :--- | :--- | :--- |
| `app/config.py` | `Settings`, `ScalperConfig`, `BotState` | Loads credentials from environment, strips accidental quotes/whitespace via Pydantic field validators, and maintains live mutable state (`bot_state`) across async tasks. |
| `app/auth.py` | `login_flattrade()`, `verify_pi_session()` | Executes headless OAuth: initializes auth portal cookies, retrieves session `sid` from `/auth/session`, submits SHA-256 password + live TOTP to `/ftauth`, exchanges `request_code` at `/trade/apitoken` for daily `jKey`, and warms up the Pi OMS session via `/UserDetails`. |
| `app/scrip_master.py` | `ScripMaster.resolve_human_query()` | Converts human queries like `nifty 29dec 26400 ce` into Flattrade compact symbol format (`NIFTY29DEC26C26400`) and queries `/SearchScrip` to retrieve exact `token`, `tsym`, `ls` (lot size), and `ti` (tick size). |
| `app/broker.py` | `get_ltp()`, `place_order()`, `cancel_order()`, `get_order_status()` | Wraps Flattrade Pi Connect REST endpoints using raw `jData={...}&jKey=...` payloads and enforces tick-size rounding (`round_tick()`) on all prices. |
| `app/ws_feed.py` | `FlattradeWS`, `_rest_fallback_poller()` | Attempts persistent WebSocket streaming (`t=c`, `t=o`, `t=t`, 45s heartbeat `t=h`) while running a seamless 250ms REST fallback poller (`GetQuotes` + `OrderBook`) whenever WS is disconnected. |
| `app/engine.py` | `ScalpEngine` | Thread-safe (`asyncio.Lock`) state machine managing order placement, entry re-quoting, SL placement, target exit, win looping, and loss halting. |
| `app/telegram_bot.py` | `main()`, command & text handlers | Polls Telegram updates, enforces strict `TELEGRAM_CHAT_ID` authorization, mutates `ScalperConfig` in real time, and runs an APScheduler cron job at `08:45 AM IST` (Mon–Fri). |

---

## 3. Finite State Machine (FSM) Execution Lifecycle

To prevent race conditions (such as double-buying on duplicate ticks or selling twice when both Target and Stop-Loss trigger near the same millisecond), `ScalpEngine` enforces strict state transitions protected by an `asyncio.Lock`:

| State | Trigger / Condition | Action Performed & Next State |
| :--- | :--- | :--- |
| `IDLE` | Startup, `/stop` command, or Stop-Loss hit. | All active orders canceled, feed unsubscribed. Waits for plain-text option input from authorized Telegram user. |
| `PLACING_ENTRY` | Valid option input received OR previous trade hit Target. | Fetches live LTP via `GetQuotes`, computes Buy, SL, and Target prices, places `LMT` Buy order, transitions to `WAITING_ENTRY`. |
| `WAITING_ENTRY` | Entry order status = `COMPLETE`.<br>*Alt:* Elapsed time >= `entry_timeout_sec`. | **On fill:** places exchange `SL-LMT` Sell order at `fill_price - sl_points` and transitions to `IN_POSITION`.<br>**On timeout:** cancels unfilled Buy order and returns to `PLACING_ENTRY`. |
| `IN_POSITION` | Live LTP >= `target_price`.<br>*Alt:* Exchange SL order status = `COMPLETE`. | **On Target:** transitions to `EXITING_TARGET`, cancels SL order, places Marketable `LMT` Sell at `LTP - 0.50`, logs profit, loops to `PLACING_ENTRY`.<br>**On SL Hit:** logs loss and transitions to `IDLE` (permanent halt). |
| `EXITING_TARGET` | Transient lock state during target exit execution. | Blocks concurrent ticks from firing duplicate exit orders while awaiting exit fill confirmation. |

---

## 4. Telegram Command & Configuration Reference

Every trading variable is stored in memory inside `bot_state.config` and can be updated dynamically mid-session without restarting the Docker container.

| Command / Input | Default | Description & Example Usage |
| :--- | :--- | :--- |
| `<sym> <ddmmm> <strike> <ce\|pe>` | None | Starts the automated scalping loop on the specified NFO contract.<br>Example: `nifty 29dec 26400 ce` or `banknifty 30dec 52000 pe` |
| `/lots <int>` | `1` | Sets number of lots per trade (multiplied automatically by contract lot size, e.g., 65 for Nifty). Example: `/lots 2` |
| `/offset <float>` | `0.05` | Discount below live LTP for the Limit Buy entry order. Example: `/offset 0.10` |
| `/sl <float>` | `1.00` | Stop-Loss distance in points below the actual entry fill price. Example: `/sl 1.50` |
| `/target <float>` | `0.50` | Profit target distance in points above the reference price. Example: `/target 0.50` |
| `/ref <ltp\|fill>` | `ltp` | Determines whether target is measured from initial LTP before buy (`ltp`, e.g., `28.60 + 0.50 = 29.10`) or actual buy fill price (`fill`, e.g., `28.55 + 0.50 = 29.05`). |
| `/timeout <sec>` | `15` | Seconds to wait for Limit Buy fill before canceling and re-quoting at fresh LTP. Example: `/timeout 10` |
| `/cutoff <HH:MM>` | `15:15` | Mandatory intraday square-off/halt time in IST (24-hour format). Example: `/cutoff 15:20` |
| `/status` | — | Displays live FSM state, active symbol, LTP, Entry/SL/Target prices, win streak, net session points, and current configuration. |
| `/stop` | — | Immediately cancels any pending entry or stop-loss orders and halts the loop into `IDLE`. |
| `/login` | — | Forces a fresh Flattrade TOTP login and re-initializes the daily `jKey` token. |
| `/help` | — | Prints the full command reference card inside Telegram. |

---

## 5. Deployment & Operations Guide (Ubuntu + Docker)

### Environment File Setup (`/home/ubuntu/keys/.env`)
Credentials are stored outside the Git repository at `/home/ubuntu/keys/.env` and injected at runtime via `docker-compose.yml`. Ensure Unix LF line endings (no Windows `
`) and no surrounding quotes:

```env
USER_ID=FZ65920
PASSWORD=your_flattrade_password
TOTP_SECRET=your_base32_totp_secret
API_KEY=your_flattrade_api_key
API_SECRET=your_flattrade_api_secret
TELEGRAM_BOT_TOKEN=your_botfather_token
TELEGRAM_CHAT_ID=your_numeric_telegram_chat_id
AUTH_BASE_URL=https://authapi.flattrade.in
PI_WEBSOCKET=wss://piconnect.flattrade.in/PiConnectWSAPI/
PI_HOST=https://piconnect.flattrade.in/PiConnectAPI/
```

### Essential Server Management Commands

```bash
# Navigate to project directory
cd ~/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader

# Build image and start container in detached background mode
docker compose up -d --build

# Tail live execution logs (Ctrl+C to exit view without stopping bot)
docker logs -f flattrade-scalper

# Restart container without rebuilding (applies .env changes)
docker compose restart

# Stop and remove container completely
docker compose down
```

---

## 6. Development Post-Mortem: Mistakes Made & How Each Was Solved

During live integration and deployment on the Ubuntu server, nine distinct technical issues were encountered and resolved:

| # | Issue / Symptom | Root Cause | Permanent Fix Applied |
| :--- | :--- | :--- | :--- |
| 1 | `curl: (23) Failure writing output` on Docker install | Used `https://docker.com` (marketing HTML) instead of the official convenience script URL. | Installed Docker Engine using `curl -fsSL https://get.docker.com | sudo sh` and added user to `docker` group. |
| 2 | `ModuleNotFoundError: No module named 'app.scrip_master'` | Container built before `app/scrip_master.py` was created on disk, and `docker compose` was initially run from inside `app/`. | Created `app/scrip_master.py` and standardized running `docker compose` from the project root folder. |
| 3 | `403 Forbidden` on `/auth/session` & `/ftauth` | Cloudflare/WAF blocked default `python-httpx` User-Agent and missing `Origin`/`Referer` headers. | Added standard Chrome `User-Agent`, `Origin: https://auth.flattrade.in`, and `Referer` headers in `app/auth.py`. |
| 4 | `Session invalid` & empty body from `/auth/session` | Flattrade requires initializing cookies on `https://auth.flattrade.in/?app_key=...` first, then binding the returned `sid` via GET before calling `/ftauth`. | Implemented full 4-step cookie + SID initialization and binding flow in `app/auth.py`. |
| 5 | `Loaded 0 NFO instruments` (HTTP 301 on S3) | `httpx.AsyncClient()` defaults to `follow_redirects=False`, stopping at AWS S3's 301 redirect. | Replaced external CSV download entirely with Flattrade's live `/SearchScrip` REST API in `app/scrip_master.py`. |
| 6 | `Invalid Input: jData is not valid json object` in `curl` | Two causes: Windows CRLF (`
`) in `.env` corrupted `$USER_ID`, and `--data-urlencode` encoded `{`/`"` into `%7B`/`%22` which Noren rejects. | Stripped CRLF via `sed -i 's/$//'` and switched to raw `--data 'jData={...}&jKey=...'` with `Content-Type: application/json`. |
| 7 | `SearchScrip` returned `No Data` for spaced queries | Searching `"NIFTY 29DEC 26400 CE"` failed on Flattrade's NFO symbol indexer, whereas compact format `"NIFTY29DEC26C26400"` matched immediately. | Updated `resolve_human_query()` to construct compact NFO symbols (`<SYM><DDMMMYY><C|P><STRIKE>`) with fallback searches. |
| 8 | WebSocket `{'t': 'ck', 's': 'NOT_OK'}` / `1008 policy violation` | Flattrade's WS server enforces strict static IP/session policies separate from REST endpoints, disconnecting unwhitelisted WS handshakes. | Built a resilient hybrid architecture in `app/ws_feed.py` featuring a 250ms REST poller (`GetQuotes` + `OrderBook`) whenever WS is disconnected. |
| 9 | Target hit canceled SL, but failed to execute Market (`MKT`) Sell | NSE prohibits pure `MKT` orders on index options, and silent exception handling prevented Telegram from reporting the rejection. | Replaced `MKT` exit with a **Marketable Limit Sell** (`LMT` at `max(tick_size, ltp - 0.50)`) and added Telegram error notifications on all exceptions. |

---

## 7. Critical Operational Rules & Future Precautions

> **CRITICAL — Single-Session Token Conflict Rule:**
> Flattrade invalidates any existing `jKey` token the moment a new login occurs for the same `USER_ID`. **Never** run `login_flattrade()` via `docker exec` or log into another API script while the bot is in an active trade—doing so will invalidate the container's token mid-trade. If you ever test manually, immediately send `/login` in Telegram afterward so the container refreshes its token.

1. **Security Hygiene (Telegram Token Rotation):** Because your Telegram Bot Token appeared in terminal output during debugging, open `@BotFather` on Telegram, run `/revoke` for `@Flattrade65920_bot`, update `TELEGRAM_BOT_TOKEN` in `/home/ubuntu/keys/.env`, and run `docker compose up -d`.
2. **Static IP Whitelisting on Flattrade Wall:** Verify in `wall.flattrade.in` -> **Pi** -> **Manage API Key** that your OCI server's static public IPv4 (`curl -4 ifconfig.me`) is registered as the Primary IP. SEBI mandates static IP registration for retail algo APIs.
3. **Slippage & Spread Awareness on 0.50-Point Scalps:** Even with ₹0 brokerage on Flattrade, NSE statutory charges (STT on sell side ~0.1%, exchange transaction charges, SEBI turnover fees, stamp duty, and 18% GST) cost approximately **₹4 to ₹7 per round-trip lot** (~0.06 to 0.10 Nifty points). Ensure your `target_points` (`0.50` pts = ₹32.50 on 65 qty) comfortably clears statutory taxes and bid-ask spread.
4. **Entry Re-Quote Chasing Risk:** If an option spikes rapidly, `entry_timeout_sec` (default `15s`) will cancel an unfilled buy and place a higher buy order. On volatile breakout candles, consider tightening `/timeout 5` or using `/stop` to avoid buying the top of a spike.
5. **SEBI Algo Compliance (10 Orders/Second Limit):** Keep REST polling intervals >= `250ms` (4 req/sec) and avoid rapid manual spam so you stay well below SEBI/exchange order-per-second (OPS) throttling thresholds.

---

## 8. Recommended Future Enhancements

1. **Emergency `/kill` Command:** A dedicated Telegram command that immediately cancels all open orders (`OrderBook` sweep) and fires a Marketable Limit Sell for any open net quantity in `PositionBook`, guaranteeing flat exposure in one tap.
2. **Net P&L Calculator (After Taxes):** Automatically deduct exact NSE statutory charges (STT, exchange fees, stamp duty, GST) from gross points in every Telegram trade receipt so `session_points` reflects true net take-home profit.
3. **Trailing Stop-Loss Option (`/trail`):** Once price moves `+0.30` points in favor, automatically modify the exchange `SL-LMT` order to breakeven (`entry_price`) to eliminate risk on near-target reversals.
4. **Daily CSV / SQLite Trade Journal Export:** Append every completed trade (timestamp, symbol, entry, exit, gross/net P&L, latency) to a mounted volume `./data/trades.csv` and add a `/report` command in Telegram to download daily performance summaries.
5. **GitHub Actions Auto-Deploy Pipeline:** Configure an SSH deploy workflow triggered on push to `main` so code edits automatically run `git pull && docker compose up -d --build` on your Ubuntu server.
