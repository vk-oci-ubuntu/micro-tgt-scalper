# Flattrade Micro-Scalper (`mini-no-nonsense-trader`)
## Complete System Reference, Net P&L Tax Engine Implementation & Future Scope Roadmap

| Document Metadata | Specification |
| :--- | :--- |
| **System Name** | `mini-no-nonsense-trader` (Headless NFO Options Micro-Scalper) |
| **Broker & API Stack** | Flattrade Pi Connect v2 (`PiConnectAPI` + `authapi.flattrade.in` + `PiConnectWSAPI`) |
| **Control Plane** | Telegram Bot API (`python-telegram-bot v21.6`) |
| **Execution Runtime** | Python 3.12 (`asyncio`), `httpx`, `websockets`, `pyotp`, `apscheduler` |
| **Deployment Target** | Ubuntu 24.04 LTS (OCI Cloud VM) via Docker Compose |
| **Tax Schedule Baseline** | NSE Equity Options Statutory Rates (Effective FY 2026–27 / Post-April 1, 2026) |

---

## 1. Complete System Architecture & Current Implementation

### 1.1 Architectural Design Philosophy
The system is deliberately engineered as a **single-process, zero-database, zero-UI asynchronous daemon** running inside Docker. Eliminating React frontends, SQLite polling overhead, and multi-strategy abstractions ensures sub-second decision latency and deterministic state transitions during rapid option scalps.

```text
+-----------------------------------------------------------------------------------+
|                        DOCKER CONTAINER: flattrade-scalper                        |
|                                                                                   |
|  +-----------------------+     +-----------------------------------------------+  |
|  |   Telegram Bot UI     |     |             ScalpEngine (FSM Core)            |  |
|  |  (telegram_bot.py)    |---->|  - asyncio.Lock state guard                   |  |
|  |  - /lots, /sl, /target|     |  - PLACING_ENTRY -> WAITING_ENTRY ->          |  |
|  |  - /offset, /ref      |     |    IN_POSITION -> EXITING_TARGET / IDLE       |  |
|  |  - /kill, /status     |     +-------+-------------------------------+-------+  |
|  +-----------------------+             |                               |          |
|              ^                         v                               v          |
|              |         +-------------------------------+   +-------------------+  |
|  +-----------+-------+ |     Broker Execution Layer    |   |   Tax & Net P&L   |  |
|  |   APScheduler     | |         (broker.py)           |   |    Calculator     |  |
|  |  08:45 IST Login  | |  - GetQuotes, PlaceOrder      |   |    (charges.py)   |  |
|  |  15:15 IST Cutoff | |  - CancelOrder, OrderBook     |   +-------------------+  |
|  +-------------------+ +---------------+---------------+                          |
|                                        |                                          |
|  +-------------------------------------v---------------------------------------+  |
|  |                    Hybrid Market & Order Feed (ws_feed.py)                  |  |
|  |  Primary: Flattrade Pi WebSocket (t=c, t=o, t=t, 45s heartbeat t=h)         |  |
|  |  Fallback: 250ms Async REST Poller (GetQuotes + OrderBook)                  |  |
|  +-----------------------------------------------------------------------------+  |
+-----------------------------------------------------------------------------------+
                                         |
                                         v
                   Flattrade Pi Connect Servers (piconnect.flattrade.in)
```

### 1.2 Directory Layout

```text
~/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader/
├── dockerfile                 # Python 3.12-slim image locked to TZ=Asia/Kolkata
├── docker-compose.yml         # Maps /home/ubuntu/keys/.env & sets restart: unless-stopped
├── requirements.txt           # Pinned Python dependencies
└── app/
    ├── __init__.py            # Package marker
    ├── config.py              # Environment settings + runtime mutable ScalperConfig & BotState
    ├── auth.py                # Automated TOTP OAuth login + Pi UserDetails session activation
    ├── scrip_master.py        # Natural-language parser -> Flattrade SearchScrip resolver
    ├── broker.py              # Async REST wrapper (GetQuotes, PlaceOrder, CancelOrder, OrderBook)
    ├── charges.py             # [NEW] Exact NSE Options statutory tax & net P&L calculator
    ├── ws_feed.py             # Hybrid WebSocket + 250ms REST fallback tick/order engine
    ├── engine.py              # Finite State Machine (FSM) scalping loop with Net P&L reporting
    └── telegram_bot.py        # Telegram command handlers, live config mutators & cron jobs
```

---

## 2. New Feature Implementation: Net P&L Calculation After NSE Statutory Taxes

### 2.1 Why Net P&L Tracking Is Critical for 0.50-Point Micro-Scalping
While Flattrade charges **₹0 brokerage** across all segments, every NSE Options round-trip incurs mandatory government and exchange levies—most notably the **0.15% Securities Transaction Tax (STT)** on option sell turnover (raised from 0.10% effective April 1, 2026 under the Finance Act, 2026). On low-margin scalps (`0.50` points), statutory taxes can consume 15%–35% of gross profit depending on the option premium price.

### 2.2 Exact NSE Equity Options Statutory Charge Schedule (FY 2026–27)

| Charge Component | Applicability | Exact Statutory Rate | Calculation Formula |
| :--- | :--- | :--- | :--- |
| **Brokerage (Flattrade)** | Buy & Sell | `₹0.00` (Zero Brokerage Plan) | `0.0` |
| **STT (Securities Transaction Tax)** | **Sell Side Only** | `0.15%` (`0.0015`) on sell premium value | `round(sell_value * 0.0015)` (rounded to nearest rupee per contract note convention) |
| **NSE Exchange Txn Charge** | Buy & Sell | `0.03553%` (`0.0003553`) on total turnover | `(buy_value + sell_value) * 0.0003553` |
| **SEBI Turnover Fee** | Buy & Sell | `₹10 / crore` (`0.000001`) on total turnover | `(buy_value + sell_value) * 0.000001` |
| **NSE IPFT Charge** | Buy & Sell | `₹50 / crore` (`0.000005`) on options turnover | `(buy_value + sell_value) * 0.000005` |
| **Stamp Duty** | **Buy Side Only** | `0.003%` (`0.00003`) on buy premium value | `buy_value * 0.00003` |
| **GST** | Service Levies | `18%` (`0.18`) on `(Brokerage + Exchange Txn + SEBI + IPFT)` | `0.18 * (brokerage + exch_txn + sebi + ipft)` |

#### Sample Cost Impact on 1 Lot Nifty (`65 Qty`)
* **Trade Example:** Buy 65 Qty @ `₹28.55` (`Buy Value = ₹1,855.75`), Sell 65 Qty @ `₹29.10` (`Sell Value = ₹1,891.50`), Gross Profit = `+0.55 pts` (`+₹35.75`):
  * **STT (0.15% on ₹1,891.50):** `₹2.84` (rounds to `₹3.00` on contract note)
  * **NSE Txn Charge (0.03553% on ₹3,747.25):** `₹1.33`
  * **SEBI + IPFT (0.0006% on ₹3,747.25):** `₹0.02`
  * **Stamp Duty (0.003% on ₹1,855.75):** `₹0.06`
  * **GST (18% on ₹1.35):** `₹0.24`
  * **Total Statutory Taxes:** `~₹4.65` (`0.072 points/qty`)
  * **Net Take-Home Profit:** `₹35.75 - ₹4.65 = +₹31.10` (`+0.48 net points`)

---

### 2.3 Complete Implementation Code for Net P&L & Tax Engine

#### Step 1: Create `app/charges.py`
This standalone module computes itemized NSE statutory taxes, breakeven points, gross INR P&L, and net INR/point P&L for every completed trade.

```python
from dataclasses import dataclass

@dataclass
class TradePnLBreakdown:
    qty: int
    entry_price: float
    exit_price: float
    gross_points: float
    gross_inr: float
    stt: float
    exchange_txn: float
    sebi_and_ipft: float
    stamp_duty: float
    gst: float
    total_taxes_inr: float
    tax_points_per_qty: float
    net_inr: float
    net_points: float

def calculate_nse_option_pnl(
    entry_price: float,
    exit_price: float,
    qty: int,
    brokerage_per_order: float = 0.0
) -> TradePnLBreakdown:
    """
    Calculates exact NSE Equity/Index Options statutory charges & Net P&L
    using FY 2026-27 rates (0.15% sell-side STT, 0.03553% NSE txn, 0.003% buy stamp duty).
    """
    buy_val = entry_price * qty
    sell_val = exit_price * qty
    total_turnover = buy_val + sell_val

    gross_points = round(exit_price - entry_price, 4)
    gross_inr = round(gross_points * qty, 2)

    # 1. Brokerage (₹0 on Flattrade)
    brokerage = brokerage_per_order * 2.0

    # 2. STT: 0.15% on sell side premium (rounded to nearest integer rupee as per NSE contract note)
    stt = round(sell_val * 0.0015)

    # 3. Exchange Transaction Charges (NSE Options: 0.03553%)
    exchange_txn = round(total_turnover * 0.0003553, 2)

    # 4. SEBI Turnover Fee (₹10/cr = 0.0001%) + NSE IPFT (₹50/cr = 0.0005%)
    sebi_and_ipft = round(total_turnover * 0.000006, 2)

    # 5. Stamp Duty: 0.003% on buy side only
    stamp_duty = round(buy_val * 0.00003, 2)

    # 6. GST: 18% on Brokerage + Exchange Txn + SEBI + IPFT
    gst = round((brokerage + exchange_txn + sebi_and_ipft) * 0.18, 2)

    total_taxes_inr = round(brokerage + stt + exchange_txn + sebi_and_ipft + stamp_duty + gst, 2)
    tax_points_per_qty = round(total_taxes_inr / qty, 4) if qty > 0 else 0.0

    net_inr = round(gross_inr - total_taxes_inr, 2)
    net_points = round(net_inr / qty, 4) if qty > 0 else 0.0

    return TradePnLBreakdown(
        qty=qty,
        entry_price=entry_price,
        exit_price=exit_price,
        gross_points=gross_points,
        gross_inr=gross_inr,
        stt=float(stt),
        exchange_txn=exchange_txn,
        sebi_and_ipft=sebi_and_ipft,
        stamp_duty=stamp_duty,
        gst=gst,
        total_taxes_inr=total_taxes_inr,
        tax_points_per_qty=tax_points_per_qty,
        net_inr=net_inr,
        net_points=net_points,
    )
```

#### Step 2: Update `app/config.py` (`BotState` Session Totals)
Add cumulative session tracking fields in `BotState` (`app/config.py`):

```python
@dataclass
class BotState:
    jkey: Optional[str] = None
    running: bool = False
    state: str = "IDLE"
    active_symbol: Optional[str] = None
    active_token: Optional[str] = None
    exchange: str = "NFO"
    lot_size: int = 1
    current_ltp: float = 0.0
    entry_order_id: Optional[str] = None
    sl_order_id: Optional[str] = None
    entry_price: float = 0.0
    sl_price: float = 0.0
    target_price: float = 0.0
    trades_won: int = 0
    session_points: float = 0.0
    session_gross_inr: float = 0.0
    session_taxes_inr: float = 0.0
    session_net_inr: float = 0.0
    config: ScalperConfig = field(default_factory=ScalperConfig)
```

#### Step 3: Integrate `calculate_nse_option_pnl()` into `app/engine.py`
In `app/engine.py`, compute the breakdown on both **Target Booked** and **Stop-Loss Hit** events, update cumulative session INR balances, and send itemized Telegram receipts:

```python
from app.charges import calculate_nse_option_pnl

# Inside Target Hit block (after exit_price is confirmed):
qty = bot_state.config.lots * bot_state.lot_size
pnl = calculate_nse_option_pnl(bot_state.entry_price, exit_price, qty)

bot_state.trades_won += 1
bot_state.session_points = round(bot_state.session_points + pnl.gross_points, 2)
bot_state.session_gross_inr = round(bot_state.session_gross_inr + pnl.gross_inr, 2)
bot_state.session_taxes_inr = round(bot_state.session_taxes_inr + pnl.total_taxes_inr, 2)
bot_state.session_net_inr = round(bot_state.session_net_inr + pnl.net_inr, 2)

await self.notify(
    f"💰 **TARGET BOOKED**\n"
    f"Entry: `{pnl.entry_price:.2f}` -> Exit: `{pnl.exit_price:.2f}` (`{pnl.gross_points:+.2f}` pts)\n"
    f"Gross P&L: `₹{pnl.gross_inr:+.2f}` | Taxes: `-₹{pnl.total_taxes_inr:.2f}` (`{pnl.tax_points_per_qty:.2f}` pts)\n"
    f"💵 **Net Trade P&L: `₹{pnl.net_inr:+.2f}` (`{pnl.net_points:+.2f}` net pts)**\n"
    f"📈 Session Net: `₹{bot_state.session_net_inr:+.2f}` (Wins: `{bot_state.trades_won}` | Taxes: `₹{bot_state.session_taxes_inr:.2f}`)\n"
    f"🔄 Repeating next entry..."
)

# Inside Stop-Loss Hit block:
qty = bot_state.config.lots * bot_state.lot_size
pnl = calculate_nse_option_pnl(bot_state.entry_price, exit_price, qty)

bot_state.session_points = round(bot_state.session_points + pnl.gross_points, 2)
bot_state.session_gross_inr = round(bot_state.session_gross_inr + pnl.gross_inr, 2)
bot_state.session_taxes_inr = round(bot_state.session_taxes_inr + pnl.total_taxes_inr, 2)
bot_state.session_net_inr = round(bot_state.session_net_inr + pnl.net_inr, 2)

await self.notify(
    f"💥 **STOP-LOSS HIT** `{bot_state.active_symbol}`\n"
    f"Entry: `{pnl.entry_price:.2f}` -> Exit: `{pnl.exit_price:.2f}` (`{pnl.gross_points:+.2f}` pts)\n"
    f"Gross P&L: `₹{pnl.gross_inr:+.2f}` | Taxes: `-₹{pnl.total_taxes_inr:.2f}`\n"
    f"💸 **Net Trade P&L: `₹{pnl.net_inr:+.2f}`**\n"
    f"📊 Final Session Net: `₹{bot_state.session_net_inr:+.2f}`\n"
    f"Halting loop as configured."
)
```

---

## 3. Comprehensive Future Scope & Engineering Roadmap

To evolve `mini-no-nonsense-trader` from a single-contract manual loop into an institutional-grade personal execution engine while preserving its lightweight headless footprint, implement the following five phases in priority order.

---

### Phase 1: Emergency Risk Controls & Position Reconciliation (High Priority)

#### 1.1 One-Tap `/kill` Panic Switch
* **Problem:** If network latency or rapid volatility leaves an open position or orphaned limit order, `/stop` only cancels pending orders—it does not flatten an open position.
* **Implementation:**
  1. Add `get_positions()` in `app/broker.py` calling `POST {PI_HOST}/PositionBook`.
  2. Add `emergency_flatten()` in `app/engine.py` that:
     - Sets `bot_state.running = False` and `bot_state.state = "IDLE"`.
     - Sweeps `OrderBook` and cancels every order with `status in ("OPEN", "TRIGGER_PENDING")`.
     - Reads `PositionBook`, finds any contract with `int(netqty) > 0`, and fires a Marketable Limit Sell (`LMT` at `max(0.05, lp * 0.80)`) for the exact `netqty`.
  3. Bind `/kill` in `app/telegram_bot.py`.

#### 1.2 Startup & Periodic `PositionBook` Reconciliation
* **Problem:** If the container restarts mid-trade due to an OS reboot or OOM event, `bot_state.state` resets to `IDLE` even though an exchange position is still open.
* **Implementation:** On container startup (`main()`), query `PositionBook` and `OrderBook`. If an open NFO position with `remarks == "SCALP_ENTRY"` exists, immediately alert Telegram with an interactive warning and re-attach an exchange `SL-LMT` order automatically.

---

### Phase 2: Execution Intelligence & Slippage Optimization

#### 2.1 Dynamic Bid-Ask Depth Pricing (L2 Orderbook Snapping)
* **Problem:** Blindly subtracting `0.05` from LTP (`LTP - entry_offset`) can miss fills during upward momentum or overpay on wide spreads.
* **Implementation:** `GetQuotes` already returns Best Buy Price 1 (`bp1`), Best Sell Price 1 (`sp1`), and quantities (`bq1`, `sq1`).
  - **Smart Entry:** Place Limit Buy at `bp1 + 0.05` (if `sp1 - bp1 >= 0.10`) to jump to the front of the bid queue without crossing the spread.
  - **Smart Exit:** When target triggers, place Limit Sell at `bp1` (or `bp1 - 0.05` if `bq1 < qty`) instead of a fixed `LTP - 0.50` haircut, reducing exit slippage by 1–2 ticks per trade.

#### 2.2 Breakeven & Trailing Stop-Loss (`/trail`)
* **Problem:** When price reaches `+0.40` points (just 2 ticks shy of a `0.50` target) and reverses, taking a full `-1.00` point stop-loss erases two winning trades.
* **Implementation:** Add `trail_trigger_pts: float = 0.35` to `ScalperConfig`. When `ltp >= entry_price + trail_trigger_pts` inside `on_tick()`, call Flattrade's `ModifyOrder` endpoint on `bot_state.sl_order_id` to move `trgprc` and `prc` up to `entry_price + 0.10` (covering statutory taxes so the trade becomes a guaranteed tax-free breakeven).

#### 2.3 Daily Profit Goal & Max Loss Circuit Breakers (`/maxloss`, `/dailygoal`)
* **Problem:** Currently, the bot stops after **1** losing trade, even if you already booked `+₹1,500` earlier in the session, or conversely, you may want to lock in profits after reaching a daily INR target.
* **Implementation:** Add `daily_profit_target_inr: float = 0.0` and `daily_max_loss_inr: float = 0.0` to `ScalperConfig`. Check `bot_state.session_net_inr` before every `_execute_next_entry()` cycle and auto-halt when either threshold is crossed.

---

### Phase 3: Persistent Trade Ledger & Analytics

#### 3.1 Append-Only CSV & SQLite Audit Trail (`./data/trades.csv`)
* **Problem:** Container restarts wipe in-memory `session_net_inr` and `trades_won` counters, making monthly tax reconciliation against Flattrade contract notes manual.
* **Implementation:**
  1. Mount a persistent host volume in `docker-compose.yml`:
     ```yaml
     volumes:
       - ./data:/app/data
     ```
  2. Create `app/journal.py` to log every closed trade with columns:
     `timestamp_ist, symbol, qty, entry_price, exit_price, gross_pts, gross_inr, stt, exch_txn, stamp_duty, gst, total_tax_inr, net_inr, exit_reason, latency_ms`
  3. Add a `/report` Telegram command that sends the daily/monthly P&L summary and attaches the `trades.csv` file directly in chat (`bot.send_document`).

---

### Phase 4: True Sub-50ms WebSocket Streaming Resolution

#### 4.1 Resolving Flattrade `PiConnectWSAPI` Handshake (`1008 Policy Violation`)
* **Root Cause Analysis:** Flattrade's WebSocket cluster enforces strict Static IP whitelisting on `wall.flattrade.in` -> **Pi** -> **Manage API Key** and validates WebSocket sessions separately from REST endpoints.
* **Actionable Steps:**
  1. Run `curl -4 ifconfig.me` on your OCI Ubuntu VM and ensure that exact IPv4 is saved as the Primary Static IP on Flattrade Wall.
  2. Ensure `PI_WEBSOCKET` in `/home/ubuntu/keys/.env` matches the exact environment (`wss://piconnect.flattrade.in/PiConnectWSAPI/`).
  3. Keep the 250ms REST fallback poller (`_rest_fallback_poller`) active as a permanent hot-standby failover even after WebSocket connects.

---

### Phase 5: DevOps, CI/CD & Multi-Contract Automation

#### 5.1 Automated GitHub Actions Deployment Pipeline
Add `.github/workflows/deploy.yml` so pushing code changes to `main` automatically updates your Ubuntu server without manual SSH:

```yaml
name: Deploy Scalper to OCI Ubuntu
on:
  push:
    branches: [ main ]
jobs:
  deploy:
    runs-on: ubuntu-latest
    steps:
      - name: SSH and Rebuild Container
        uses: appleboy/ssh-action@v1.0.3
        with:
          host: ${{ secrets.SERVER_IP }}
          username: ubuntu
          key: ${{ secrets.SSH_PRIVATE_KEY }}
          script: |
            cd ~/virtual_vs_code/books-and-some-data/mini-no-nonsense-trader
            git pull origin main
            docker compose up -d --build
```

#### 5.2 Auto-ATM Strike Selector (`nifty ce` / `nifty pe`)
* **Enhancement:** Allow sending shorthand commands like `nifty ce` or `banknifty pe` without typing the expiry date or strike price.
* **Implementation:** Query `GetQuotes` for the spot index (`NSE|26000` for Nifty 50, `NSE|26009` for Bank Nifty), round `lp` to the nearest `50` or `100` strike interval, resolve the nearest upcoming weekly/monthly expiry via `SearchScrip`, and start scalping immediately.

---

## 4. Implementation Priority Matrix

| Priority | Feature | Complexity | Primary Benefit |
| :--- | :--- | :--- | :--- |
| **P0 (Now)** | **Net P&L & NSE Statutory Tax Engine (`app/charges.py`)** | Low | Prevents illusion of profit on 0.50-pt scalps; tracks real post-STT INR P&L. |
| **P0 (Now)** | **Emergency `/kill` Flatten Command** | Low | Instant one-tap cancellation + market exit if manual intervention is needed. |
| **P1 (Next)** | **Breakeven Trailing SL (`/trail`)** | Medium | Protects winning trades from turning into `-1.00` pt stop-outs. |
| **P1 (Next)** | **L2 Bid-Ask Depth Pricing (`bp1`/`sp1`)** | Medium | Reduces entry/exit slippage by 1–2 ticks per round trip. |
| **P2 (Later)** | **Persistent CSV Trade Journal + `/report` Export** | Low | Effortless tax filing & contract-note reconciliation. |
| **P2 (Later)** | **Auto-ATM Strike Shorthand (`nifty ce`)** | Medium | Faster execution during sudden index breakouts. |
