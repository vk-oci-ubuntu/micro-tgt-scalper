import csv
import io
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo
from app.charges import TradePnLBreakdown

IST = ZoneInfo("Asia/Kolkata")
DATA_DIR = "/app/data"
DB_PATH = os.path.join(DATA_DIR, "trades.db")

def _get_conn() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp_ist TEXT NOT NULL,
            date_ist TEXT NOT NULL,
            symbol TEXT NOT NULL,
            qty INTEGER NOT NULL,
            entry_price REAL NOT NULL,
            exit_price REAL NOT NULL,
            gross_points REAL NOT NULL,
            gross_inr REAL NOT NULL,
            stt REAL NOT NULL,
            exchange_txn REAL NOT NULL,
            sebi_and_ipft REAL NOT NULL,
            stamp_duty REAL NOT NULL,
            gst REAL NOT NULL,
            total_taxes_inr REAL NOT NULL,
            net_inr REAL NOT NULL,
            net_points REAL NOT NULL,
            exit_reason TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_date ON trades(date_ist);")
    return conn

def log_trade_to_db(symbol: str, pnl: TradePnLBreakdown, exit_reason: str):
    """Inserts a closed trade with itemized NSE statutory taxes into SQLite."""
    now_ist = datetime.now(IST)
    with _get_conn() as conn:
        conn.execute(
            """
            INSERT INTO trades (
                timestamp_ist, date_ist, symbol, qty, entry_price, exit_price,
                gross_points, gross_inr, stt, exchange_txn, sebi_and_ipft,
                stamp_duty, gst, total_taxes_inr, net_inr, net_points, exit_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_ist.strftime("%Y-%m-%d %H:%M:%S"),
                now_ist.strftime("%Y-%m-%d"),
                symbol,
                pnl.qty,
                pnl.entry_price,
                pnl.exit_price,
                pnl.gross_points,
                pnl.gross_inr,
                pnl.stt,
                pnl.exchange_txn,
                pnl.sebi_and_ipft,
                pnl.stamp_duty,
                pnl.gst,
                pnl.total_taxes_inr,
                pnl.net_inr,
                pnl.net_points,
                exit_reason,
            ),
        )

def get_journal_summary() -> dict:
    """Computes Today's and All-Time P&L metrics using SQL aggregation."""
    if not os.path.isfile(DB_PATH):
        return {"exists": False}

    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    with _get_conn() as conn:
        all_row = conn.execute("""
            SELECT
                COUNT(*),
                COALESCE(SUM(CASE WHEN gross_inr > 0 THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(gross_inr), 0.0),
                COALESCE(SUM(total_taxes_inr), 0.0),
                COALESCE(SUM(net_inr), 0.0)
            FROM trades
        """).fetchone()

        today_row = conn.execute("""
            SELECT
                COUNT(*),
                COALESCE(SUM(CASE WHEN gross_inr > 0 THEN 1 ELSE 0 END), 0),
                COALESCE(SUM(gross_inr), 0.0),
                COALESCE(SUM(total_taxes_inr), 0.0),
                COALESCE(SUM(net_inr), 0.0)
            FROM trades
            WHERE date_ist = ?
        """, (today_str,)).fetchone()

    return {
        "exists": True,
        "all_trades": all_row[0],
        "all_wins": all_row[1],
        "all_gross_inr": round(all_row[2], 2),
        "all_taxes_inr": round(all_row[3], 2),
        "all_net_inr": round(all_row[4], 2),
        "today_trades": today_row[0],
        "today_wins": today_row[1],
        "today_gross_inr": round(today_row[2], 2),
        "today_taxes_inr": round(today_row[3], 2),
        "today_net_inr": round(today_row[4], 2),
    }

def export_trades_csv_bytes() -> bytes:
    """Streams SQLite rows directly into an in-memory CSV file for Telegram download."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    with _get_conn() as conn:
        cur = conn.execute("SELECT * FROM trades ORDER BY id ASC")
        writer.writerow([col[0] for col in cur.description])
        writer.writerows(cur.fetchall())
    return buf.getvalue().encode("utf-8")
