"""Offline backtest engine — pure, deterministic, integer-cent arithmetic.

Timeline for every simulated calendar day ``D``
----------------------------------------------
1. **Open**: post dividend cash events whose posting date is ``D``:
   * on ``payment_date``: the initial dividend is credited using the latest
     announcement whose date is ``<= payment_date``;
   * on an announcement date ``> payment_date``: post the true-up difference
     ``(new_dps - last_applied_dps) * record_date_close_quantity`` at the open.
     A negative difference is allowed to make cash negative; trades that
     already filled are never unwound.
2. **Continuous session**: process ``D``'s orders in the exact order they
   appear in the request (submission order).  A buy is filled in full iff
   ``cash >= price * quantity``; otherwise it is rejected in full and cash /
   positions do not change.  A sell is filled in full iff the held quantity
   is at least the order quantity; otherwise it is rejected in full.
3. **Close**: for every dividend whose ``record_date == D``, snapshot the
   (post-order) closing holding of its symbol — that quantity determines the
   dividend.

All money values are integer cents; no floating point is used.
"""

from __future__ import annotations

from datetime import date as date_cls, timedelta
from typing import Any

from .schemas import BacktestRequest, DailyBasis, DEFAULT_SYMBOL


def _d(d: date_cls) -> str:
    return d.isoformat()


def run_backtest(request: BacktestRequest, *, daily_basis: DailyBasis = "calendar") -> dict[str, Any]:
    # ---- mutable ledger ---------------------------------------------------
    cash: int = int(request.initial_cash)
    positions: dict[str, int] = {sym: int(qty) for sym, qty in request.initial_positions.items()}

    # Every symbol we ever learn about appears in position snapshots.
    known_symbols: set[str] = set(positions)
    for o in request.orders:
        known_symbols.add(o.symbol)
    for dv in request.dividends:
        known_symbols.add(dv.symbol)

    # Stable display labels for flow records (client id if supplied).
    dividend_labels: list[str] = [
        dv.dividend_id or f"dividend-{i + 1}" for i, dv in enumerate(request.dividends)
    ]

    # ---- date index -------------------------------------------------------
    all_dates: set[date_cls] = set()
    for o in request.orders:
        all_dates.add(o.date)
    for dv in request.dividends:
        all_dates.add(dv.record_date)
        all_dates.add(dv.payment_date)
        for a in dv.announcements:
            all_dates.add(a.date)

    if all_dates:
        activity_min = min(all_dates)
        activity_max = max(all_dates)
        start = min(request.start_date, activity_min) if request.start_date else activity_min
        end = max(request.end_date, activity_max) if request.end_date else activity_max
    else:
        start = request.start_date
        end = request.end_date

    if start and end and start > end:
        raise ValueError("start_date 不能晚于 end_date")

    if start is not None and end is not None:
        span_days = (end - start).days + 1
        if span_days > 36600:  # ~100 years guard against accidental abuse
            raise ValueError("回测日期区间过长（超过 100 年），请检查 start_date/end_date")
        calendar_days: list[date_cls] = [start + timedelta(days=i) for i in range(span_days)]
    elif start is not None:
        calendar_days = [start]
    elif end is not None:
        calendar_days = [end]
    else:
        calendar_days = []

    # ---- schedule orders by day, preserving request (submission) order ----
    orders_by_day: dict[date_cls, list[int]] = {}
    for idx, order in enumerate(request.orders):
        orders_by_day.setdefault(order.date, []).append(idx)

    # ---- schedule dividends ----------------------------------------------
    # record-date close snapshots, filled chronologically before payment.
    record_quantity: dict[int, int] = {}

    # payment day -> list of dividend object indices
    payments_by_day: dict[date_cls, list[int]] = {}
    # correction day -> list of (dividend index, announcement index in sorted list)
    corrections_by_day: dict[date_cls, list[tuple[int, int]]] = {}

    sorted_announcements: list[list[Any]] = []
    latest_pre_pay_amount: list[int] = []
    applied_amount: list[int | None] = []

    for di, dv in enumerate(request.dividends):
        anns = sorted(dv.announcements, key=lambda a: a.date)
        sorted_announcements.append(anns)
        pre_pay = [a for a in anns if a.date <= dv.payment_date]
        # Schema validation guarantees at least one such announcement.
        latest_pre_pay_amount.append(pre_pay[-1].amount_per_share)
        applied_amount.append(None)
        payments_by_day.setdefault(dv.payment_date, []).append(di)
        for ai, ann in enumerate(anns):
            if ann.date > dv.payment_date:
                corrections_by_day.setdefault(ann.date, []).append((di, ai))

    # ---- result collectors ------------------------------------------------
    order_results: list[dict[str, Any]] = [None] * len(request.orders)  # type: ignore[list-item]
    dividend_flows: list[dict[str, Any]] = []
    daily_cash: list[dict[str, Any]] = []

    def positions_snapshot() -> dict[str, int]:
        return {sym: int(positions.get(sym, 0)) for sym in sorted(known_symbols)}

    def post_dividend_flow(
        *,
        dv_index: int,
        flow_kind: str,
        posting_date: date_cls,
        announcement_date: date_cls,
        amount_per_share: int,
        previous_amount_per_share: int | None,
        delta_per_share: int,
        quantity: int,
        amount: int,
        sequence: int,
    ) -> dict[str, Any]:
        nonlocal cash
        cash_before = cash
        cash += amount
        dv = request.dividends[dv_index]
        label = dividend_labels[dv_index]
        if flow_kind == "initial_payment":
            type_label = "派息入账"
        else:
            type_label = "更正补记" if amount >= 0 else "更正冲回"
        flow = {
            "sequence": sequence,
            "dividend_id": label,
            "symbol": dv.symbol,
            "posting_date": _d(posting_date),
            # common alias for "the date this cash flow hits the books"
            "date": _d(posting_date),
            "flow_type": flow_kind,
            "type": flow_kind,
            "type_label": type_label,
            "announcement_date": _d(announcement_date),
            "record_date": _d(dv.record_date),
            "payment_date": _d(dv.payment_date),
            "quantity": quantity,
            "record_date_quantity": quantity,
            "amount_per_share": amount_per_share,
            "previous_amount_per_share": previous_amount_per_share,
            "delta_per_share": delta_per_share,
            # signed cash amount actually posted (cents)
            "amount": amount,
            "dividend_amount": amount,
            "cash_amount": amount,
            "cash_before": cash_before,
            "cash_after": cash,
            "cash_balance_after": cash,
        }
        dividend_flows.append(flow)
        return flow

    flow_sequence = 0

    # ---- iterate days -----------------------------------------------------
    for day in calendar_days:
        cash_start = cash
        day_dividend_total = 0

        # 1) open: initial dividend payments
        for di in payments_by_day.get(day, []):
            dv = request.dividends[di]
            qty = record_quantity.get(di, 0)
            dps = latest_pre_pay_amount[di]
            amount = dps * qty
            applied_amount[di] = dps
            flow_sequence += 1
            post_dividend_flow(
                dv_index=di,
                flow_kind="initial_payment",
                posting_date=day,
                # The version that determined the payment: latest <= pay date.
                announcement_date=max(
                    a.date for a in sorted_announcements[di] if a.date <= dv.payment_date
                ),
                amount_per_share=dps,
                previous_amount_per_share=0,
                delta_per_share=dps,
                quantity=qty,
                amount=amount,
                sequence=flow_sequence,
            )
            day_dividend_total += amount

        # 1b) open: post-payment correction true-ups
        for di, ai in corrections_by_day.get(day, []):
            dv = request.dividends[di]
            ann = sorted_announcements[di][ai]
            previous = applied_amount[di]
            if previous is None:
                # Defensive: payment date is earlier than correction date, so
                # the initial posting must already have happened.
                previous = latest_pre_pay_amount[di]
            delta_dps = ann.amount_per_share - previous
            qty = record_quantity.get(di, 0)
            amount = delta_dps * qty
            applied_amount[di] = ann.amount_per_share
            flow_sequence += 1
            post_dividend_flow(
                dv_index=di,
                flow_kind="correction",
                posting_date=day,
                announcement_date=ann.date,
                amount_per_share=ann.amount_per_share,
                previous_amount_per_share=previous,
                delta_per_share=delta_dps,
                quantity=qty,
                amount=amount,
                sequence=flow_sequence,
            )
            day_dividend_total += amount

        cash_after_open = cash  # start + all opening dividend events

        # 2) orders in submission order
        day_trade_net = 0
        for idx in orders_by_day.get(day, []):
            order = request.orders[idx]
            symbol = order.symbol
            cash_before = cash
            position_before = positions.get(symbol, 0)
            notional = order.price * order.quantity

            base_result = {
                "index": idx,
                "sequence": idx,
                "order_id": order.order_id,
                "client_order_id": order.order_id,
                "id": order.order_id,
                "date": _d(order.date),
                "symbol": symbol,
                "side": order.side,
                "action": order.side,
                "price": order.price,
                "price_cents": order.price,
                "quantity": order.quantity,
                "qty": order.quantity,
                "notional": notional,
                "amount": notional,
                "required_cash": notional if order.side == "buy" else None,
                "cash_before": cash_before,
                "position_before": position_before,
            }

            if order.side == "buy":
                if cash >= notional:
                    cash -= notional
                    positions[symbol] = position_before + order.quantity
                    day_trade_net -= notional
                    order_results[idx] = {
                        **base_result,
                        "status": "filled",
                        "accepted": True,
                        "filled": True,
                        "rejected": False,
                        "reason_code": None,
                        "reason": None,
                        "message": f"全部成交：买入 {order.quantity} 股，成交金额 {notional} 分",
                        "cash_after": cash,
                        "position_after": positions[symbol],
                    }
                else:
                    order_results[idx] = {
                        **base_result,
                        "status": "rejected",
                        "accepted": False,
                        "filled": False,
                        "rejected": True,
                        "reason_code": "insufficient_cash",
                        "reason": "insufficient_cash",
                        "message": (
                            f"资金不足，整笔买单拒绝：所需 {notional} 分，可用现金 {cash} 分"
                        ),
                        "cash_after": cash,
                        "position_after": position_before,
                        "available_cash": cash,
                        "shortfall": notional - cash,
                    }
            else:  # sell
                if position_before >= order.quantity:
                    positions[symbol] = position_before - order.quantity
                    cash += notional
                    day_trade_net += notional
                    order_results[idx] = {
                        **base_result,
                        "status": "filled",
                        "accepted": True,
                        "filled": True,
                        "rejected": False,
                        "reason_code": None,
                        "reason": None,
                        "message": f"全部成交：卖出 {order.quantity} 股，成交金额 {notional} 分",
                        "cash_after": cash,
                        "position_after": positions[symbol],
                    }
                else:
                    order_results[idx] = {
                        **base_result,
                        "status": "rejected",
                        "accepted": False,
                        "filled": False,
                        "rejected": True,
                        "reason_code": "insufficient_position",
                        "reason": "insufficient_position",
                        "message": (
                            f"持仓不足，整笔卖单拒绝：需卖出 {order.quantity} 股，"
                            f"当前持仓 {position_before} 股"
                        ),
                        "cash_after": cash,
                        "position_after": position_before,
                        "available_quantity": position_before,
                        "shortfall_quantity": order.quantity - position_before,
                    }

        cash_end = cash

        # 3) close: record-date holdings determine the dividend
        for di, dv in enumerate(request.dividends):
            if dv.record_date == day:
                record_quantity[di] = positions.get(dv.symbol, 0)

        row = {
            "date": _d(day),
            "cash_start_of_day": cash_start,
            "cash_open": cash_start,
            "dividend_cash": day_dividend_total,
            "dividend_posted_at_open": day_dividend_total,
            "cash_after_open": cash_after_open,
            "cash_available_for_orders": cash_after_open,
            "trade_net_cash": day_trade_net,
            "trade_net_amount": day_trade_net,
            "cash_end_of_day": cash_end,
            "cash_close": cash_end,
            "cash_balance": cash_end,
            "cash": cash_end,
            "positions_end_of_day": positions_snapshot(),
            "positions_close": positions_snapshot(),
        }
        daily_cash.append(row)

    # Optionally restrict daily rows to dates that appear in the input.
    if daily_basis == "activity" and all_dates:
        wanted = {_d(d) for d in all_dates}
        daily_rows = [row for row in daily_cash if row["date"] in wanted]
    else:
        daily_rows = daily_cash

    filled = sum(1 for r in order_results if r["status"] == "filled")
    rejected = len(order_results) - filled
    buy_results = [r for r in order_results if r["side"] == "buy"]
    sell_results = [r for r in order_results if r["side"] == "sell"]

    final_positions = positions_snapshot()
    by_id = {
        r["order_id"]: r for r in order_results if r.get("order_id") is not None
    }
    report: dict[str, Any] = {
        "initial_cash": request.initial_cash,
        "final_cash": cash,
        "cash_balance": cash,
        "cash": cash,
        "final_positions": final_positions,
        "positions": final_positions,
        "final_holdings": [
            {"symbol": sym, "quantity": qty} for sym, qty in final_positions.items()
        ],
        "daily_cash": daily_rows,
        # friendly aliases for integrators looking for these names
        "daily_balances": daily_rows,
        "cash_balances": daily_rows,
        "daily_cash_balances": daily_rows,
        "balances": daily_rows,
        "dividend_flows": dividend_flows,
        "dividend_cash_flows": dividend_flows,
        "dividend_records": dividend_flows,
        # In a response, "dividends" means the posted dividend cash flows.
        "dividends": dividend_flows,
        "order_results": order_results,
        "instruction_results": order_results,
        "orders": order_results,
        "order_results_by_id": by_id,
        "summary": {
            "order_count": len(order_results),
            "orders_total": len(order_results),
            "filled_count": filled,
            "rejected_count": rejected,
            "buy_total": len(buy_results),
            "buy_filled": sum(1 for r in buy_results if r["status"] == "filled"),
            "buy_rejected": sum(1 for r in buy_results if r["status"] == "rejected"),
            "sell_total": len(sell_results),
            "sell_filled": sum(1 for r in sell_results if r["status"] == "filled"),
            "sell_rejected": sum(1 for r in sell_results if r["status"] == "rejected"),
            "dividend_flow_count": len(dividend_flows),
            "daily_row_count": len(daily_rows),
            "cash_change": cash - request.initial_cash,
        },
        "assumptions": [
            "所有金额均为整数分",
            "派息日开盘按当时（公告日期不晚于派息日）最新一版公告入账",
            "派息后的更正公告在其公布日开盘补记新旧每股金额差额，差额可为负并允许现金为负",
            "股息数量取登记日收盘（当日指令处理完毕后）持仓",
            "同日指令按请求中的提交顺序逐笔全额校验，资金/持仓不足则整笔拒绝",
            "不考虑佣金、印花税等交易费用；未提供交易所日历，按自然日逐日列示现金余额",
        ],
    }
    return report
