"""Engine-level tests for dividend timing and order fill/reject semantics."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.engine import run_backtest
from app.schemas import BacktestRequest


def req(payload: dict) -> BacktestRequest:
    return BacktestRequest.model_validate(payload)


def order_map(report: dict) -> dict:
    return {o["order_id"] or f"#{o['index']}": o for o in report["order_results"]}


# ---------------------------------------------------------------------------
# Order / cash / position basics
# ---------------------------------------------------------------------------

def test_buy_fills_when_cash_sufficient_and_rejects_in_full_otherwise():
    report = run_backtest(req({
        "initial_cash": 15000,
        "initial_positions": {"AAA": 100},
        "orders": [
            {"order_id": "b1", "date": "2024-01-02", "symbol": "AAA",
             "side": "buy", "price": 100, "quantity": 100},   # cost 10000 -> fill
            {"order_id": "b2", "date": "2024-01-02", "symbol": "AAA",
             "side": "buy", "price": 100, "quantity": 100},   # cost 10000 > 5000 -> reject
        ],
    }))
    om = order_map(report)
    assert om["b1"]["status"] == "filled"
    assert om["b1"]["cash_after"] == 5000
    assert om["b1"]["position_after"] == 200
    assert om["b2"]["status"] == "rejected"
    assert om["b2"]["reason_code"] == "insufficient_cash"
    # rejected order leaves cash and position untouched
    assert om["b2"]["cash_after"] == 5000
    assert om["b2"]["position_after"] == 200
    assert om["b2"]["required_cash"] == 10000
    assert om["b2"]["shortfall"] == 5000
    assert report["final_cash"] == 5000
    assert report["final_positions"]["AAA"] == 200


def test_buy_with_exact_cash_fills():
    report = run_backtest(req({
        "initial_cash": 10000,
        "orders": [
            {"date": "2024-01-02", "symbol": "A", "side": "buy",
             "price": 100, "quantity": 100},
        ],
    }))
    assert report["order_results"][0]["status"] == "filled"
    assert report["final_cash"] == 0
    assert report["final_positions"]["A"] == 100


def test_sell_requires_full_holding_and_oversize_sell_rejected():
    report = run_backtest(req({
        "initial_cash": 0,
        "initial_positions": {"A": 50},
        "orders": [
            {"order_id": "s1", "date": "2024-01-03", "symbol": "A",
             "side": "sell", "price": 200, "quantity": 60},
            {"order_id": "s2", "date": "2024-01-03", "symbol": "A",
             "side": "sell", "price": 200, "quantity": 50},
        ],
    }))
    om = order_map(report)
    assert om["s1"]["status"] == "rejected"
    assert om["s1"]["reason_code"] == "insufficient_position"
    assert om["s1"]["available_quantity"] == 50
    assert om["s1"]["shortfall_quantity"] == 10
    assert om["s2"]["status"] == "filled"
    assert om["s2"]["cash_after"] == 10000
    assert om["s2"]["position_after"] == 0
    assert report["final_positions"]["A"] == 0


def test_same_day_orders_follow_submission_order():
    # Sell first frees cash, then buy can fill; reverse order would reject.
    report = run_backtest(req({
        "initial_cash": 0,
        "initial_positions": {"A": 10},
        "orders": [
            {"order_id": "sell-first", "date": "2024-03-01", "symbol": "A",
             "side": "sell", "price": 100, "quantity": 10},
            {"order_id": "buy-after", "date": "2024-03-01", "symbol": "A",
             "side": "buy", "price": 100, "quantity": 10},
        ],
    }))
    om = order_map(report)
    assert om["sell-first"]["status"] == "filled"
    assert om["buy-after"]["status"] == "filled"
    assert report["final_cash"] == 0
    assert report["final_positions"]["A"] == 10


# ---------------------------------------------------------------------------
# Dividend mechanics
# ---------------------------------------------------------------------------

def _dividend_payload(**overrides) -> dict:
    payload = {
        "initial_cash": 0,
        "initial_positions": {"A": 1000},
        "orders": [],
        "dividends": [{
            "dividend_id": "d1",
            "symbol": "A",
            "record_date": "2024-06-04",
            "payment_date": "2024-06-10",
            "announcements": [
                {"date": "2024-06-01", "amount_per_share": 50},
            ],
        }],
    }
    return payload


def test_dividend_uses_record_date_close_holdings_including_today_orders():
    payload = _dividend_payload()
    payload["initial_cash"] = 100_000
    payload["orders"] = [
        # record-date morning buy settles into the close snapshot
        {"date": "2024-06-04", "symbol": "A", "side": "buy",
         "price": 1, "quantity": 200},
        # ...but this one is rejected and must not count
        {"date": "2024-06-04", "symbol": "A", "side": "buy",
         "price": 10_000_000, "quantity": 999},
    ]
    report = run_backtest(req(payload))
    flow = report["dividend_flows"][0]
    assert flow["quantity"] == 1200
    assert flow["amount"] == 60000  # 50 cents * 1200


def test_payment_uses_latest_announcement_including_payment_date_version():
    payload = _dividend_payload()
    payload["dividends"][0]["announcements"] = [
        {"date": "2024-06-01", "amount_per_share": 40},
        {"date": "2024-06-08", "amount_per_share": 45},
        {"date": "2024-06-10", "amount_per_share": 50},
    ]
    report = run_backtest(req(payload))
    flow = report["dividend_flows"][0]
    assert flow["flow_type"] == "initial_payment"
    assert flow["amount_per_share"] == 50
    assert flow["amount"] == 50_000


def test_dividend_credits_at_payment_open_and_funds_same_day_buy():
    # Cash 0 before payment: pre-pay buy rejected, payday buy filled.
    payload = _dividend_payload()
    payload["dividends"][0]["announcements"] = [
        {"date": "2024-06-10", "amount_per_share": 50},  # 50,000 cents
    ]
    payload["orders"] = [
        {"order_id": "pre", "date": "2024-06-07", "symbol": "A",
         "side": "buy", "price": 100, "quantity": 100},   # 10,000, cash 0 -> no
        {"order_id": "pay", "date": "2024-06-10", "symbol": "A",
         "side": "buy", "price": 100, "quantity": 100},    # after +50,000 -> yes
    ]
    report = run_backtest(req(payload))
    om = order_map(report)
    assert om["pre"]["status"] == "rejected"
    assert om["pay"]["status"] == "filled"
    assert om["pay"]["cash_before"] == 50_000
    assert om["pay"]["cash_after"] == 40_000

    pay_row = next(r for r in report["daily_cash"] if r["date"] == "2024-06-10")
    assert pay_row["cash_start_of_day"] == 0
    assert pay_row["dividend_cash"] == 50_000
    assert pay_row["cash_after_open"] == 50_000
    assert pay_row["cash_end_of_day"] == 40_000


def test_negative_correction_posts_delta_allows_negative_cash_keeps_fills():
    payload = _dividend_payload()
    payload["initial_cash"] = 0
    payload["dividends"][0]["announcements"] = [
        {"date": "2024-06-10", "amount_per_share": 50},
        {"date": "2024-06-12", "amount_per_share": 45},  # -5 * 1000 = -5000
    ]
    payload["orders"] = [
        {"order_id": "payday-buy", "date": "2024-06-10", "symbol": "A",
         "side": "buy", "price": 10, "quantity": 4900},  # spends 49,000 -> cash 1,000
        {"order_id": "after-cut-buy", "date": "2024-06-12", "symbol": "A",
         "side": "buy", "price": 1, "quantity": 1},      # clawback makes cash -4,000 -> reject
        {"order_id": "later-sell", "date": "2024-06-13", "symbol": "A",
         "side": "sell", "price": 10, "quantity": 5900}, # initial 1000 + 4900
    ]
    report = run_backtest(req(payload))
    flows = report["dividend_flows"]
    assert len(flows) == 2
    correction = flows[1]
    assert correction["flow_type"] == "correction"
    assert correction["previous_amount_per_share"] == 50
    assert correction["amount_per_share"] == 45
    assert correction["delta_per_share"] == -5
    assert correction["amount"] == -5000
    # 50,000 dividend - 49,000 buy = 1,000; then -5,000 clawback -> -4,000
    assert correction["cash_after"] == -4_000

    cut_row = next(r for r in report["daily_cash"] if r["date"] == "2024-06-12")
    assert cut_row["cash_after_open"] == -4_000
    assert cut_row["cash_end_of_day"] == -4_000  # rejected buy changes nothing

    om = order_map(report)
    assert om["payday-buy"]["status"] == "filled"       # preserved
    assert om["after-cut-buy"]["status"] == "rejected"
    assert om["after-cut-buy"]["reason_code"] == "insufficient_cash"
    assert om["later-sell"]["status"] == "filled"       # sells don't need cash
    # -4,000 + 59,000 sale = 55,000
    assert report["final_cash"] == 55_000
    assert report["final_positions"]["A"] == 0


def test_positive_correction_and_chained_versions():
    payload = _dividend_payload()
    payload["dividends"][0]["announcements"] = [
        {"date": "2024-06-10", "amount_per_share": 10},
        {"date": "2024-06-11", "amount_per_share": 12},  # +2*1000 = +2000
        {"date": "2024-06-12", "amount_per_share": 11},  # -1*1000 = -1000
    ]
    report = run_backtest(req(payload))
    amounts = [f["amount"] for f in report["dividend_flows"]]
    assert amounts == [10_000, 2_000, -1_000]
    assert report["final_cash"] == 11_000


def test_zero_holding_on_record_date_yields_zero_flow():
    payload = _dividend_payload()
    payload["initial_positions"] = {}
    report = run_backtest(req(payload))
    assert report["dividend_flows"][0]["quantity"] == 0
    assert report["dividend_flows"][0]["amount"] == 0


def test_multiple_symbols_are_isolated():
    report = run_backtest(req({
        "initial_cash": 100000,
        "initial_positions": {"A": 100, "B": 100},
        "orders": [
            {"date": "2024-01-02", "symbol": "A", "side": "buy",
             "price": 1000, "quantity": 100},  # exactly all cash
            {"date": "2024-01-02", "symbol": "B", "side": "buy",
             "price": 1, "quantity": 1},       # no cash left -> reject
        ],
        "dividends": [
            {"symbol": "A", "record_date": "2024-01-02", "payment_date": "2024-01-05",
             "announcements": [{"date": "2024-01-05", "amount_per_share": 7}]},
            {"symbol": "B", "record_date": "2024-01-02", "payment_date": "2024-01-05",
             "announcements": [{"date": "2024-01-05", "amount_per_share": 3}]},
        ],
    }))
    # A record close = 200 (buy filled), B = 100 (buy rejected)
    qty = {f["symbol"]: f["quantity"] for f in report["dividend_flows"]}
    assert qty == {"A": 200, "B": 100}
    amounts = {f["symbol"]: f["amount"] for f in report["dividend_flows"]}
    assert amounts == {"A": 1400, "B": 300}


# ---------------------------------------------------------------------------
# Daily balances
# ---------------------------------------------------------------------------

def test_daily_rows_cover_every_calendar_day_and_chain_balances():
    report = run_backtest(req({
        "initial_cash": 1000,
        "orders": [
            {"date": "2024-01-02", "side": "buy", "price": 10, "quantity": 10},
        ],
        "dividends": [{
            "record_date": "2024-01-03",
            "payment_date": "2024-01-05",
            "announcements": [{"date": "2024-01-04", "amount_per_share": 2}],
        }],
    }))
    dates = [r["date"] for r in report["daily_cash"]]
    # min date 2024-01-02 (order) ... max 2024-01-05 (payment)
    assert dates == ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05"]
    for prev, row in zip(report["daily_cash"], report["daily_cash"][1:]):
        assert row["cash_start_of_day"] == prev["cash_end_of_day"]
        assert row["cash_end_of_day"] == (
            row["cash_start_of_day"] + row["dividend_cash"] + row["trade_net_cash"]
        )
    assert report["daily_cash"][-1]["cash_end_of_day"] == report["final_cash"]


def test_activity_basis_only_keeps_input_dates():
    report = run_backtest(
        req({
            "initial_cash": 1000,
            "orders": [{"date": "2024-01-02", "side": "buy", "price": 10, "quantity": 1}],
            "dividends": [{
                "record_date": "2024-01-03",
                "payment_date": "2024-01-08",  # gap days 04-07
                "announcements": [{"date": "2024-01-03", "amount_per_share": 1}],
            }],
        }),
        daily_basis="activity",
    )
    dates = {r["date"] for r in report["daily_cash"]}
    assert "2024-01-02" in dates
    assert "2024-01-03" in dates
    assert "2024-01-08" in dates
    assert "2024-01-05" not in dates  # random gap day removed


def test_explicit_range_adds_extra_days():
    report = run_backtest(req({
        "initial_cash": 500,
        "start_date": "2023-12-30",
        "end_date": "2024-01-03",
        "orders": [{"date": "2024-01-02", "side": "buy", "price": 10, "quantity": 1}],
    }))
    dates = [r["date"] for r in report["daily_cash"]]
    assert dates[0] == "2023-12-30"
    assert dates[-1] == "2024-01-03"
    assert len(dates) == 5


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def test_record_date_must_be_before_payment_date():
    with pytest.raises(ValidationError):
        req({
            "initial_cash": 1,
            "dividends": [{
                "record_date": "2024-01-10",
                "payment_date": "2024-01-10",
                "announcements": [{"date": "2024-01-01", "amount_per_share": 1}],
            }],
        })


def test_first_announcement_must_not_be_after_payment():
    with pytest.raises(ValidationError):
        req({
            "initial_cash": 1,
            "dividends": [{
                "record_date": "2024-01-05",
                "payment_date": "2024-01-10",
                "announcements": [{"date": "2024-01-11", "amount_per_share": 1}],
            }],
        })


def test_duplicate_announcement_date_rejected():
    with pytest.raises(ValidationError):
        req({
            "initial_cash": 1,
            "dividends": [{
                "record_date": "2024-01-05",
                "payment_date": "2024-01-10",
                "announcements": [
                    {"date": "2024-01-09", "amount_per_share": 1},
                    {"date": "2024-01-09", "amount_per_share": 2},
                ],
            }],
        })


def test_bad_side_and_non_positive_quantity_rejected():
    with pytest.raises(ValidationError):
        req({"initial_cash": 1, "orders": [
            {"date": "2024-01-02", "side": "hold", "price": 1, "quantity": 1}]})
    with pytest.raises(ValidationError):
        req({"initial_cash": 1, "orders": [
            {"date": "2024-01-02", "side": "buy", "price": 1, "quantity": 0}]})


def test_chinese_side_and_field_aliases_accepted():
    parsed = req({
        "cash": "10000",
        "positions": {"600000": 1000},
        "instructions": [
            {"id": "x", "trade_date": "2024-01-02", "code": "600000",
             "action": "买入", "price_cents": 10, "volume": 100},
        ],
        "cash_dividends": [],
    })
    assert parsed.initial_cash == 10000
    assert parsed.initial_positions == {"600000": 1000}
    o = parsed.orders[0]
    assert o.side == "buy" and o.quantity == 100 and o.order_id == "x"


def test_list_positions_form_accepted():
    parsed = req({
        "initial_cash": 1,
        "initial_positions": [{"code": "X", "qty": 5}, ["Y", 7]],
    })
    assert parsed.initial_positions == {"X": 5, "Y": 7}


def test_bare_number_positions_and_blank_symbol_merge_into_default():
    parsed = req({"initial_cash": 1, "initial_positions": 1000})
    assert parsed.initial_positions == {"DEFAULT": 1000}

    report = run_backtest(req({
        "initial_cash": 100000,
        "initial_positions": {"": 1000},
        "orders": [{"date": 20240502, "side": 1, "price": 10, "quantity": 100}],
        "dividends": [{
            "record_date": "2024-05-02", "payment_date": "2024-05-06",
            "announcements": [{"date": "20240506", "amount_per_share": 5}],
        }],
    }))
    # blank position key, default order/dividend symbol all merge
    assert report["dividend_flows"][0]["quantity"] == 1100
    assert report["order_results"][0]["side"] == "buy"
    assert report["order_results"][0]["date"] == "2024-05-02"


def test_bookkeeping_invariants_across_seeded_random_scenarios():
    import random

    rng = random.Random(20240610)
    for _ in range(60):
        symbols = ["A", "B"]
        initial_positions = {s: rng.randrange(0, 500) for s in symbols}
        initial_cash = rng.choice([0, 5000, 50000, 500000])
        orders = []
        day = 1
        for i in range(rng.randrange(1, 25)):
            day += rng.choice([0, 1, 1, 2, 3])
            month_day = min(28, day)
            orders.append({
                "order_id": f"o{i}",
                "date": f"2024-03-{month_day:02d}",
                "symbol": rng.choice(symbols),
                "side": rng.choice(["buy", "sell"]),
                "price": rng.choice([1, 10, 100, 1000]),
                "quantity": rng.choice([1, 10, 50, 100, 1000]),
            })
        dividends = [{
            "symbol": "A",
            "record_date": "2024-03-10",
            "payment_date": "2024-03-15",
            "announcements": [
                {"date": "2024-03-01", "amount_per_share": rng.randrange(0, 20)},
                {"date": "2024-03-15", "amount_per_share": rng.randrange(0, 20)},
                {"date": "2024-03-20", "amount_per_share": rng.randrange(0, 20)},
            ],
        }]
        report = run_backtest(req({
            "initial_cash": initial_cash,
            "initial_positions": initial_positions,
            "orders": orders,
            "dividends": dividends,
        }))

        # every order yields a result, decision consistent with pre-trade state
        assert len(report["order_results"]) == len(orders)
        for r in report["order_results"]:
            if r["side"] == "buy":
                if r["status"] == "filled":
                    assert r["cash_before"] >= r["required_cash"]
                else:
                    assert r["cash_before"] < r["required_cash"]
            else:
                if r["status"] == "filled":
                    assert r["position_before"] >= r["quantity"]
                else:
                    assert r["position_before"] < r["quantity"]
            assert r["position_after"] >= 0

        # daily chain and accounting identity
        rows = report["daily_cash"]
        for prev, row in zip(rows, rows[1:]):
            assert row["cash_start_of_day"] == prev["cash_end_of_day"]
        for row in rows:
            assert row["cash_end_of_day"] == (
                row["cash_start_of_day"] + row["dividend_cash"] + row["trade_net_cash"]
            )
            assert all(q >= 0 for q in row["positions_end_of_day"].values())

        # total conservation: cash = initial + signed trades + signed flows
        trade_cash = sum(
            (-1 if r["side"] == "buy" else 1) * r["notional"]
            for r in report["order_results"] if r["status"] == "filled"
        )
        div_cash = sum(f["amount"] for f in report["dividend_flows"])
        assert report["final_cash"] == initial_cash + trade_cash + div_cash
        assert report["daily_cash"][-1]["cash_end_of_day"] == report["final_cash"]