"""HTTP-level tests using FastAPI's in-process TestClient."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

EXAMPLE = json.loads((Path(__file__).resolve().parent.parent / "examples" / "request.json").read_text())


def test_health_and_root():
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert client.get("/").status_code == 200


@pytest.mark.parametrize("path", [
    "/api/v1/backtest",
    "/api/v1/backtests",
    "/api/backtest",
    "/backtest",
])
def test_example_scenario_on_all_path_aliases(path):
    r = client.post(path, json=EXAMPLE)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["final_cash"] == 234400
    assert data["final_positions"]["600000"] == 0
    by_id = {o["order_id"]: o for o in data["order_results"]}
    assert by_id["buy-before-pay-rejected"]["status"] == "rejected"
    assert by_id["buy-payday-1-filled"]["status"] == "filled"
    assert by_id["buy-after-clawback-rejected"]["status"] == "rejected"
    assert [f["amount"] for f in data["dividend_flows"]] == [80000, -8000]
    assert data["backtest_id"].startswith("bt_")


def test_stored_report_retrievable_and_404_for_unknown():
    r = client.post("/api/v1/backtest", json=EXAMPLE)
    bt_id = r.json()["backtest_id"]
    got = client.get(f"/api/v1/backtests/{bt_id}")
    assert got.status_code == 200
    assert got.json()["backtest_id"] == bt_id
    assert client.get("/api/v1/backtests/bt_doesnotexist").status_code == 404


def test_invalid_dividend_constraint_returns_422():
    bad = {
        "initial_cash": 100,
        "dividends": [{
            "record_date": "2024-01-10",
            "payment_date": "2024-01-01",
            "announcements": [{"date": "2023-12-31", "amount_per_share": 1}],
        }],
    }
    r = client.post("/api/v1/backtest", json=bad)
    assert r.status_code == 422
    detail = json.dumps(r.json()["detail"], ensure_ascii=False)
    assert "登记日" in detail or "早于派息日" in detail


def test_missing_initial_cash_is_422():
    r = client.post("/api/v1/backtest", json={"orders": []})
    assert r.status_code == 422


def test_inverted_explicit_range_returns_422_not_500():
    r = client.post("/api/v1/backtest", json={
        "initial_cash": 1,
        "start_date": "2024-02-10",
        "end_date": "2024-02-01",
    })
    assert r.status_code == 422
    assert "start_date" in r.json()["detail"]


def test_activity_basis_query_param():
    r = client.post("/api/v1/backtest?daily_basis=activity", json=EXAMPLE)
    assert r.status_code == 200
    dates = {row["date"] for row in r.json()["daily_cash"]}
    # Example input dates only; calendar gap days like 2024-06-08/09 absent.
    assert "2024-06-03" in dates
    assert "2024-06-08" not in dates
    assert "2024-06-09" not in dates


def test_openapi_docs_available():
    assert client.get("/docs").status_code == 200
    spec = client.get("/openapi.json").json()
    assert "/api/v1/backtest" in spec["paths"]
