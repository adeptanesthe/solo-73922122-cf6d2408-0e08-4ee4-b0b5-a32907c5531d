# 股息到账成交核验 · 离线股票回测 API

量化研究员用来回答一个问题：**股息到账前后，策略的买单到底能不能成交？**

FastAPI 实现的确定性离线回测服务。输入期初现金、多头持仓、带日期/价格/数量的
买卖指令，以及现金股息的登记日、派息日和分版公告；输出逐日现金余额、股息流水
和每笔指令的成交/拒绝结果。

> 所有金额（现金、价格、每股股息、成交金额）一律为 **整数分**，全程整数运算，
> 不使用浮点。数量为整数股，仅支持多头。

---

## 1. 核心业务规则（时间线）

对每个自然日 `D`，严格按以下顺序处理：

1. **开盘 — 股息事件入账**
   - `D == 派息日`：按**当时最新一版公告**（公告日期 `<= 派息日` 中日期最晚的一版，
     含派息日当天公告）的每股金额 × **登记日收盘持仓**，贷记现金。
   - `D` 是**派息日之后**某版更正公告的公布日：开盘补记差额
     `(本版每股金额 − 上一版已入账每股金额) × 登记日收盘股数`。
     差额可为负（下调/冲回），**允许现金变负，此前已成交的指令保留、不回滚**。
2. **盘中 — 处理当日指令**：按指令在请求数组中的顺序（即提交顺序）逐笔处理。
   - 买单：当且仅当 `现金 >= price × quantity` 时**整笔成交**并扣款、增持仓；
     否则**整笔拒绝**，现金/持仓不变（不做部分成交）。
   - 卖单：当且仅当 `持仓 >= quantity` 时**整笔成交**；否则**整笔拒绝**。
   - 不考虑佣金、印花税等额外费用（需求未提及）。
3. **收盘 — 登记日快照**：若 `D` 是某笔股息的登记日，则记录当日指令全部处理完后
   的收盘持仓，作为该股息的计息股数。因此**登记日当天买入成交的股份享受股息，
   当天被拒的买单不享受**。

输入约束（违反返回 `422` 并给出中文原因）：

- 登记日严格早于派息日；
- 至少一版公告，且首次公告日期不晚于派息日；
- 同一股息每个日期至多一版公告；
- 价格/数量为正整数，公告每股金额为非负整数，期初持仓非负。

未提供交易所日历，因此 `daily_cash` 默认按区间内**每个自然日**（含周末）列示，
无事件的日期余额顺延；可用 `?daily_basis=activity` 改为仅列输入中出现的日期。

---

## 2. 目录结构

```
.
├── app/
│   ├── main.py          # FastAPI 路由、CORS、进程内结果存储
│   ├── schemas.py       # 请求模型、字段别名与业务校验
│   └── engine.py        # 纯回测引擎（确定性整数运算）
├── tests/
│   ├── test_engine.py   # 引擎关键流程单测
│   └── test_api.py      # HTTP 接口测试（TestClient）
├── examples/
│   ├── request.json     # 覆盖全部关键流程的示例输入
│   ├── call_api.py      # 仅用标准库、可直接运行的调用+自检脚本
│   └── call_api.sh      # curl + json.tool 示例
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── requirements-dev.txt
├── pytest.ini
└── Makefile
```

---

## 3. 快速开始

### 方式 A：Docker Compose（推荐）

```bash
docker compose up --build
# 或后台运行： docker compose up --build -d
```

服务监听 `http://127.0.0.1:8000`：

- 交互式文档（Swagger UI）：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/health>

Compose 内置 healthcheck（轮询 `/health`）。若本机 8000 端口被占用，修改
`docker-compose.yml` 中 `"8000:8000"` 左侧端口即可。

### 方式 B：本地 Python 虚拟环境

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

---

## 4. 可直接调用的本地示例

服务启动后，另开终端：

```bash
# 标准库 Python 脚本：发请求、打印三张表、并自动核对关键数字
python3 examples/call_api.py

# 或 curl 脚本
bash examples/call_api.sh
```

也可以直接 curl：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/backtest \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request.json
```

### 示例讲了什么故事（金额单位：分）

期初现金 `60000`，持有 `600000` 1000 股；登记日 `2024-06-04`，派息日 `2024-06-10`：

| 日期 | 事件 | 结果 |
|---|---|---|
| 06-03 | 买 200@100 | 成交，现金 40000 |
| 06-04（登记日） | 买 400@100 | 成交，现金 0，收盘持仓 **1600** 股 |
| 06-04 | 再买 100@100 | 同日提交顺序在后，现金 0 → **整笔拒绝** |
| 06-07（派息前） | 买 100@100（需 10000） | 现金 0 → **拒绝**（股息到账前买不了） |
| 06-10（派息日） | 开盘按最新版 50 分/股 × 1600 | 入账 **+80000** |
| 06-10 | 买 500@100 / 买 300@100 | 依次成交，现金回到 0；第 3 笔 1 股买单被拒 |
| 06-12 | 更正公告改为 45 分/股，开盘补差额 −5×1600 | **−8000，现金 −8000（允许为负）** |
| 06-12 | 买 10@100 | 现金为负 → **拒绝** |
| 06-13 | 卖 2401 股 | 持仓 2400 → **整笔拒绝（持仓不足）** |
| 06-13 | 卖 2400@101 | 成交 +242400，**期末现金 234400**，持仓 0 |

`examples/call_api.py` 会断言上述全部结果，通过时输出
`关键流程自检全部通过 ✔`。

---

## 5. API 说明

### `POST /api/v1/backtest`（另有别名）

等价路径：`/api/v1/backtests`、`/api/backtest`、`/backtest`。
查询参数 `daily_basis=calendar|activity`（默认 `calendar`）。

请求体（规范字段；模型同时接受常见别名，如 `code/ticker`、`qty/volume`、
`cash/capital`、中文 `side: "买入"/"卖出"`、`YYYYMMDD` 整数日期等）：

```jsonc
{
  "initial_cash": 60000,                 // 整数分
  "initial_positions": [                  // 也接受 {"600000": 1000} 或裸整数 1000
    { "symbol": "600000", "quantity": 1000 }
  ],
  "orders": [
    {
      "order_id": "optional-id",          // 可选，原样回显
      "date": "2024-06-07",               // YYYY-MM-DD
      "symbol": "600000",                 // 可省略，归入 DEFAULT 单一标的
      "side": "buy",                      // buy/sell，也接受 买入/卖出、B/S、1/2
      "price": 100,                       // 整数分/股，> 0
      "quantity": 100                     // 整数股，> 0
    }
  ],
  "dividends": [
    {
      "dividend_id": "div-1",
      "symbol": "600000",
      "record_date": "2024-06-04",
      "payment_date": "2024-06-10",
      "announcements": [
        { "date": "2024-05-28", "amount_per_share": 40 },
        { "date": "2024-06-10", "amount_per_share": 50 },
        { "date": "2024-06-12", "amount_per_share": 45 }
      ]
    }
  ],
  "start_date": "2024-05-01",             // 可选，扩展逐日区间起点
  "end_date": "2024-06-30"                // 可选，扩展逐日区间终点
}
```

响应主要字段（为便于对接，同时给了若干别名字段，内容为同一份数据）：

```jsonc
{
  "backtest_id": "bt_...",                // 同时存入进程内存储
  "initial_cash": 60000,
  "final_cash": 234400,
  "final_positions": { "600000": 0 },

  "daily_cash": [                         // 别名 daily_balances / cash_balances / balances
    {
      "date": "2024-06-10",
      "cash_start_of_day": 0,             // 开盘股息入账前
      "dividend_cash": 80000,             // 开盘入账的股息/补记差额合计（带符号）
      "cash_after_open": 80000,           // 当日指令可用现金
      "trade_net_cash": -80000,           // 当日成交收付净额（卖-买）
      "cash_end_of_day": 0,               // = cash_start + dividend + trade_net
      "cash_balance": 0,                  // cash_end_of_day 的别名
      "positions_end_of_day": { "600000": 2400 }
    }
  ],

  "dividend_flows": [                     // 别名 dividend_cash_flows / dividend_records / dividends
    {
      "dividend_id": "div-600000-2023",
      "symbol": "600000",
      "posting_date": "2024-06-10",       // 入账日（= 派息日 或 更正公告日）
      "flow_type": "initial_payment",     // 或 correction
      "announcement_date": "2024-06-10",
      "quantity": 1600,                   // 登记日收盘股数
      "amount_per_share": 50,
      "previous_amount_per_share": 0,
      "delta_per_share": 50,
      "amount": 80000,                    // 实际入账（带符号，整数分）
      "cash_after": 80000
    }
  ],

  "order_results": [                      // 别名 instruction_results / orders
    {
      "index": 3,
      "order_id": "buy-before-pay-rejected",
      "date": "2024-06-07",
      "side": "buy",
      "price": 100, "quantity": 100,
      "notional": 10000,
      "status": "rejected",               // filled | rejected
      "accepted": false, "filled": false, "rejected": true,
      "reason_code": "insufficient_cash", // 或 insufficient_position；成交为 null
      "message": "资金不足，整笔买单拒绝：所需 10000 分，可用现金 0 分",
      "cash_before": 0, "cash_after": 0,
      "position_before": 1600, "position_after": 1600,
      "required_cash": 10000, "shortfall": 10000
    }
  ],
  "order_results_by_id": { "...": "..." },

  "summary": {
    "order_count": 10, "filled_count": 6, "rejected_count": 4,
    "buy_rejected": 3, "sell_rejected": 1, "...": "..."
  }
}
```

### `GET /api/v1/backtests/{backtest_id}`

按 id 取回本次进程内保存的报告（容器重启后清空；未知 id 返回 `404`）。

### `GET /health`

返回 `{"status":"ok",...}`，供 Compose healthcheck / 负载均衡使用。

---

## 6. 测试与自测

```bash
pip install -r requirements-dev.txt
PYTHONPATH=. pytest          # 或 make test
```

共 33 个用例（其中 1 个包含 60 组固定随机种子的不变量校验），覆盖：

- 资金恰好足够可成交、不足整笔拒绝、拒绝后现金/持仓不变、缺口字段；
- 卖单持仓不足整笔拒绝、恰好卖尽可成交；
- 同日指令严格按提交顺序（先卖后买释放现金）；
- 登记日收盘持仓包含当日成交买单、排除被拒买单；
- 派息日采用最晚公告（含派息日当天公告）；
- **派息开盘现金到账后，当日买单可用其成交**（核心问题）；
- 更正公告链式补差额、负差额把现金打成负数、负现金下买单被拒、
  此前成交保留、后续卖单仍可成交；
- 零持仓股息流水、多标的隔离；
- 自然日连续性与余额勾稽（`期末 = 期初 + 股息 + 交易净额`，且次日期初 = 当日期末）；
- `activity` 口径、显式区间；
- 全部输入约束的 `422`；中文字段/别名/裸持仓数等兼容形态；
- 4 个路径别名、存储取回、404、`/docs`、示例场景端到端数字。

---

## 7. 交付说明：已实现 / 已验证 / 未完成

### 已实现

- FastAPI 服务、Swagger 文档、CORS、healthcheck、进程内按 id 取回报告；
- 完整时间线引擎：登记日收盘快照 → 派息日开盘按最新公告入账 →
  派息后更正公告公布日开盘补差额（可负、现金可负、不回滚已成交）→
  同日按提交顺序全额校验的买卖处理；
- 逐日现金余额（期初/股息/交易净额/期末/收盘持仓，自然日或活动日两种口径）；
- 带完整审计字段的股息流水与每笔指令结果（状态、原因码、中文说明、
  前后现金/持仓、缺口）；
- 整数分运算；输入校验与中文 422 错误；常见字段别名与中文枚举兼容；
- `Dockerfile` + `docker-compose.yml`（含 healthcheck）；
- `examples/request.json`、仅用标准库的 `call_api.py`（带关键数字自检）、
  `call_api.sh`、Makefile 与本 README；
- 31 个 pytest 用例全部通过。

### 已验证（交付前在本环境实际执行）

- `pytest`：**33 passed**（含 60 组随机场景的资金守恒/余额勾稽/决策一致性校验）；
- 用与镜像相同的启动命令 `uvicorn app.main:app --host 0.0.0.0 --port 8000`
  实际起服务，`GET /health` 200，示例脚本自检全部通过，期末现金 `234400`、
  两笔股息 `[80000, -8000]` 与全部指令状态符合预期；
- 4 个 POST 路径别名、存储报告 `GET .../{id}`、未知 id 404、非法输入 422、
  `/docs` 200 均经真实 HTTP 调用验证；
- 用全新 venv 按 `requirements.txt` 干净安装并成功启动（模拟镜像构建的
  pip 层与 CMD）；
- `docker-compose.yml` 通过 YAML 解析与服务/端口/healthcheck 字段检查。

### 未完成 / 受环境限制未验证

- **本沙箱内没有 Docker CLI/守护进程**，因此未能在这里真实执行
  `docker compose up --build`；Docker 构建步骤已用“全新 venv +
  `pip install -r requirements.txt` + 同一 uvicorn CMD”等价验证，
  Compose 文件仅做了静态校验。首次在有 Docker 的机器上构建时需联网拉取
  `python:3.11-slim` 与 pip 依赖。
- 未实现用户体系、持久化数据库、行情/撮合与手续费模型——需求未要求；
  报告存储为进程内字典，重启即清空。
- 未接真实交易日历：按自然日逐日列示；如后续需要仅交易日，可在引擎中
  注入日历（当前用 `daily_basis=activity` 可近似只看输入日期）。
