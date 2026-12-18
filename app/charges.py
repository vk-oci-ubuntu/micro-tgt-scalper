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
