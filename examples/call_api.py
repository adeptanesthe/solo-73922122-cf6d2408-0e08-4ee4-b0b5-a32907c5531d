#!/usr/bin/env python3
"""Directly callable local example for the dividend backtest API.

Stdlib-only so it runs with plain Python 3.9+::

    # 1) start the API (locally):
    uvicorn app.main:app --port 8000
    #    or:  docker compose up --build

    # 2) in another terminal:
    python3 examples/call_api.py
    python3 examples/call_api.py --base-url http://127.0.0.1:8000 --path /api/v1/backtest

It POSTs ``examples/request.json`` and prints daily cash, dividend flows and
per-order results, then checks the key dividend-timing expectations.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_REQUEST = HERE / "request.json"


def post_json(base_url: str, path: str, payload: dict) -> dict:
    url = base_url.rstrip("/") + path
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} from {url}\n{detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"无法连接 {url}: {exc.reason}\n请先启动 API：uvicorn app.main:app --port 8000 "
            "或 docker compose up --build"
        ) from exc


def get_json(base_url: str, path: str) -> dict:
    url = base_url.rstrip("/") + path
    with urllib.request.urlopen(url, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def print_report(report: dict) -> None:
    print("=" * 78)
    print(f"backtest_id={report['backtest_id']}  "
          f"initial_cash={report['initial_cash']}  final_cash={report['final_cash']} (cents)")
    print(f"final_positions={report['final_positions']}")
    print("-" * 78)
    print("逐日现金余额 (cents)")
    print(f"{'date':<12}{'start':>10}{'dividend':>10}{'trade_net':>11}{'close':>11}")
    for row in report["daily_cash"]:
        print(f"{row['date']:<12}{row['cash_start_of_day']:>10}"
              f"{row['dividend_cash']:>10}{row['trade_net_cash']:>11}"
              f"{row['cash_end_of_day']:>11}")

    print("-" * 78)
    print("股息流水")
    for f in report["dividend_flows"]:
        print(f"{f['posting_date']} {f['flow_type']:<15} dps={f['amount_per_share']:>3} "
              f"delta={f['delta_per_share']:>3} qty={f['quantity']:>5} "
              f"amount={f['amount']:>7} cash_after={f['cash_after']}")

    print("-" * 78)
    print("每笔指令结果")
    for o in report["order_results"]:
        print(f"#{o['index']} {o['date']} {o['side']:<4} {o['quantity']:>4}@{o['price']:<4} "
              f"{o['status']:<8} {o['reason_code'] or '':<20} cash_after={o['cash_after']}")
    print("=" * 78)


def check_expectations(report: dict) -> list[str]:
    """Key-flow assertions for examples/request.json. Returns failures."""
    failures: list[str] = []

    def expect(name: str, actual, wanted) -> None:
        if actual != wanted:
            failures.append(f"{name}: expected {wanted!r}, got {actual!r}")

    results = {o["order_id"]: o for o in report["order_results"]}
    expect("buy-before-pay status", results["buy-before-pay-rejected"]["status"], "rejected")
    expect("buy-before-pay reason", results["buy-before-pay-rejected"]["reason_code"],
           "insufficient_cash")
    expect("buy-payday-1 status", results["buy-payday-1-filled"]["status"], "filled")
    expect("buy-payday-2 status", results["buy-payday-2-filled"]["status"], "filled")
    expect("buy-payday-3 status", results["buy-payday-3-rejected"]["status"], "rejected")
    expect("buy-after-clawback status",
           results["buy-after-clawback-rejected"]["status"], "rejected")
    expect("sell-oversize status", results["sell-oversize-rejected"]["status"], "rejected")
    expect("sell-all status", results["sell-all-filled"]["status"], "filled")

    flows = report["dividend_flows"]
    expect("flow count", len(flows), 2)
    expect("record-date quantity", flows[0]["quantity"], 1600)
    expect("initial dividend amount", flows[0]["amount"], 80000)
    expect("correction amount", flows[1]["amount"], -8000)
    expect("final cash", report["final_cash"], 234400)
    expect("final position", report["final_positions"].get("600000"), 0)

    # The stored-report endpoint should return the same report.
    stored = get_json(args.base_url, f"/api/v1/backtests/{report['backtest_id']}")
    expect("stored report final_cash", stored["final_cash"], report["final_cash"])
    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--path", default="/api/v1/backtest")
    parser.add_argument("--request-file", default=str(DEFAULT_REQUEST))
    args = parser.parse_args()

    payload = json.loads(Path(args.request_file).read_text(encoding="utf-8"))
    report = post_json(args.base_url, args.path, payload)
    print_report(report)
    failures = check_expectations(report)
    if failures:
        print("自检未通过:")
        for item in failures:
            print(" -", item)
        sys.exit(1)
    print("关键流程自检全部通过 ✔  (派息前买单被拒、派息日开盘现金到账后买单成交、")
    print("   更正冲回使现金为负且后续买单被拒、超额卖单被整笔拒绝、此前成交保留)")
