"""FastAPI entrypoint: dividend-aware offline stock backtest API.

Run locally:
    uvicorn app.main:app --reload --port 8000

Then open http://127.0.0.1:8000/docs for the interactive schema.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import __version__
from .engine import run_backtest
from .schemas import BacktestRequest

app = FastAPI(
    title="股息到账成交核验 · 离线股票回测 API",
    description=(
        "输入期初现金、多头持仓、带日期/价格/数量的买卖指令，以及现金股息的"
        "登记日、派息日和分版公告（金额均为整数分）。\n\n"
        "- 股息数量 = 登记日收盘持仓（含当日指令）\n"
        "- 派息日开盘按当时最新公告入账\n"
        "- 派息后的更正公告在公布日开盘补记差额（可为负，允许现金变负，保留已成交）\n"
        "- 同日指令按提交顺序逐笔全额校验；资金不足的买单 / 持仓不足的卖单整笔拒绝\n"
        "- 返回逐日现金余额、股息流水和每笔指令结果"
    ),
    version=__version__,
)

# Browser-based local examples may call the API directly.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Very small in-memory store so POST /api/v1/backtests can return an id and
# callers can later GET the report.  Resets with the process/container.
_RESULT_STORE: dict[str, dict[str, Any]] = {}
_STORE_LIMIT = 200


@app.get("/", tags=["meta"])
def root() -> dict[str, Any]:
    return {
        "service": "dividend-backtest-api",
        "version": __version__,
        "docs": "/docs",
        "health": "/health",
        "endpoints": {
            "run_backtest": "POST /api/v1/backtest (also /api/v1/backtests, /api/backtest, /backtest)",
            "get_stored_report": "GET /api/v1/backtests/{backtest_id}",
            "example_request": "GET /examples/request.json (see repository examples/ dir)",
        },
        "money_unit": "integer cents (分)",
    }


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


def _execute(payload: BacktestRequest, daily_basis: Literal["calendar", "activity"]) -> JSONResponse:
    try:
        report = run_backtest(payload, daily_basis=daily_basis)
    except ValueError as exc:
        # Defensive domain-rule errors that are not covered by schema checks.
        return JSONResponse(status_code=422, content={"detail": str(exc)})
    backtest_id = "bt_" + uuid.uuid4().hex[:16]
    report["backtest_id"] = backtest_id

    # FIFO-ish bound on the in-memory store.
    if len(_RESULT_STORE) >= _STORE_LIMIT:
        oldest = next(iter(_RESULT_STORE))
        _RESULT_STORE.pop(oldest, None)
    _RESULT_STORE[backtest_id] = report
    return JSONResponse(content=report)


@app.post("/api/v1/backtest", tags=["backtest"], summary="运行回测并返回完整报告")
@app.post("/api/v1/backtests", tags=["backtest"], summary="运行回测（REST 资源路径，响应同 /api/v1/backtest）")
@app.post("/api/backtest", include_in_schema=False)
@app.post("/backtest", include_in_schema=False)
def post_backtest(
    payload: BacktestRequest,
    daily_basis: Literal["calendar", "activity"] = Query(
        default="calendar",
        description="daily_cash 的行口径：calendar=区间内每个自然日；activity=仅输入中出现的日期",
    ),
) -> JSONResponse:
    return _execute(payload, daily_basis)


@app.get("/api/v1/backtests/{backtest_id}", tags=["backtest"], summary="按 id 取回本次进程内保存的回测报告")
def get_backtest(backtest_id: str) -> JSONResponse:
    report = _RESULT_STORE.get(backtest_id)
    if report is None:
        return JSONResponse(
            status_code=404,
            content={"detail": f"未找到 backtest_id={backtest_id}（服务重启后内存记录会清空）"},
        )
    return JSONResponse(content=report)
