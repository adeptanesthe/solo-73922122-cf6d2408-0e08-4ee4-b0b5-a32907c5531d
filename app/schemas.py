"""Pydantic request/response schemas for the offline backtest API.

All money / price / per-share amounts are **integer cents** (分).
Quantities are whole shares (long-only, no fractional shares).

The request models accept a few common field-name variants so the API can be
called with either the canonical names used in ``examples/request.json`` or
close variants (``code`` instead of ``symbol``, ``qty``/``volume`` instead of
``quantity``, ...).
"""

from __future__ import annotations

from datetime import date as date_cls
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, AliasChoices, field_validator, model_validator

DEFAULT_SYMBOL = "DEFAULT"

Side = Literal["buy", "sell"]
DailyBasis = Literal["calendar", "activity"]


def _parse_date(value: Any) -> date_cls:
    """Accept ``YYYY-MM-DD``, ISO datetimes (date part only) and ``YYYYMMDD`` ints."""
    if isinstance(value, date_cls):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        text = str(value)
        if len(text) == 8:
            return date_cls(int(text[:4]), int(text[4:6]), int(text[6:8]))
    if isinstance(value, str):
        text = value.strip()
        if len(text) == 8 and text.isdigit():
            return date_cls(int(text[:4]), int(text[4:6]), int(text[6:8]))
        if "T" in text:
            text = text.split("T", 1)[0]
        elif " " in text:
            text = text.split(" ", 1)[0]
        return date_cls.fromisoformat(text)
    raise ValueError("日期必须是 YYYY-MM-DD 字符串或 YYYYMMDD 整数")


def _symbol(value: Any) -> str:
    if value is None:
        return DEFAULT_SYMBOL
    text = str(value).strip()
    return text or DEFAULT_SYMBOL


def _normalize_side(value: Any) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        if value == 1:
            return "buy"
        if value == 2:
            return "sell"
    if not isinstance(value, str):
        raise ValueError("side 必须是 buy 或 sell")
    token = value.strip().lower()
    mapping = {
        "buy": "buy",
        "b": "buy",
        "1": "buy",
        "买入": "buy",
        "买": "buy",
        "buy order": "buy",
        "sell": "sell",
        "s": "sell",
        "2": "sell",
        "卖出": "sell",
        "卖": "sell",
        "sell order": "sell",
    }
    if token in mapping:
        return mapping[token]
    # Chinese tokens were lower-cased (no-op for CJK); check raw stripped too.
    raw = value.strip()
    if raw in mapping:
        return mapping[raw]
    raise ValueError(f"无法识别的买卖方向: {value!r}（应为 buy/sell 或 买入/卖出）")


class PositionIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    symbol: str = Field(
        default=DEFAULT_SYMBOL,
        validation_alias=AliasChoices("symbol", "code", "ticker", "security_code", "stock_code", "stock", "name"),
    )
    quantity: int = Field(
        validation_alias=AliasChoices("quantity", "qty", "shares", "volume", "vol", "holdings", "amount")
    )

    @field_validator("symbol", mode="before")
    @classmethod
    def _norm_symbol(cls, v: Any) -> str:
        return _symbol(v)

    @field_validator("quantity")
    @classmethod
    def _quantity_non_negative(cls, v: int) -> int:
        if v < 0:
            raise ValueError("期初持仓不能为负数（仅支持多头持仓）")
        return v


class OrderIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    order_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("order_id", "id", "client_order_id", "ref", "client_id"),
    )
    date: date_cls = Field(
        validation_alias=AliasChoices("date", "order_date", "trade_date", "submit_date", "datetime", "timestamp")
    )
    symbol: str = Field(
        default=DEFAULT_SYMBOL,
        validation_alias=AliasChoices(
            "symbol", "code", "ticker", "security_code", "stock_code", "stock", "instrument"
        ),
    )
    side: Side = Field(validation_alias=AliasChoices("side", "action", "direction", "order_side", "type", "bs"))
    price: int = Field(
        gt=0,
        validation_alias=AliasChoices("price", "price_cents", "limit_price", "order_price", "entrust_price"),
        description="委托价格，整数分/股",
    )
    quantity: int = Field(
        gt=0,
        validation_alias=AliasChoices(
            "quantity", "qty", "shares", "volume", "vol", "order_quantity", "amount", "entrust_amount"
        ),
        description="委托数量，整数股",
    )

    @field_validator("symbol", mode="before")
    @classmethod
    def _norm_symbol(cls, v: Any) -> str:
        return _symbol(v)

    @field_validator("date", mode="before")
    @classmethod
    def _coerce_date(cls, v: Any) -> date_cls:
        return _parse_date(v)

    @field_validator("side", mode="before")
    @classmethod
    def _coerce_side(cls, v: Any) -> str:
        return _normalize_side(v)

    @field_validator("price", "quantity", mode="before")
    @classmethod
    def _reject_bool_and_coerce_whole_numbers(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("金额/数量必须是整数，不能是布尔值")
        if isinstance(v, float):
            if not v.is_integer():
                raise ValueError("金额使用整数分，不接受带小数的数值")
            return int(v)
        return v


class AnnouncementIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    date: date_cls = Field(
        validation_alias=AliasChoices("date", "announcement_date", "announce_date", "publish_date", "published_at")
    )
    amount_per_share: int = Field(
        ge=0,
        validation_alias=AliasChoices(
            "amount_per_share", "dividend_per_share", "dps", "per_share_amount", "cash_per_share", "amount", "value"
        ),
        description="该版公告的每股现金股息，整数分",
    )

    @field_validator("date", mode="before")
    @classmethod
    def _coerce_date(cls, v: Any) -> date_cls:
        return _parse_date(v)

    @field_validator("amount_per_share", mode="before")
    @classmethod
    def _coerce_amount(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("每股金额必须是整数分")
        if isinstance(v, float):
            if not v.is_integer():
                raise ValueError("每股金额使用整数分，不接受带小数的数值")
            return int(v)
        return v


class DividendIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    dividend_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("dividend_id", "id", "code", "event_id"),
    )
    symbol: str = Field(
        default=DEFAULT_SYMBOL,
        validation_alias=AliasChoices(
            "symbol", "code", "ticker", "security_code", "stock_code", "stock", "instrument"
        ),
    )
    record_date: date_cls = Field(
        validation_alias=AliasChoices("record_date", "registration_date", "record_day", "equity_record_date")
    )
    payment_date: date_cls = Field(
        validation_alias=AliasChoices("payment_date", "pay_date", "dividend_payment_date", "cash_date")
    )
    announcements: list[AnnouncementIn] = Field(
        min_length=1,
        validation_alias=AliasChoices("announcements", "versions", "announcement_versions", "notices"),
    )

    @field_validator("symbol", mode="before")
    @classmethod
    def _norm_symbol(cls, v: Any) -> str:
        return _symbol(v)

    @field_validator("record_date", "payment_date", mode="before")
    @classmethod
    def _coerce_dates(cls, v: Any) -> date_cls:
        return _parse_date(v)

    @model_validator(mode="after")
    def _check_constraints(self) -> "DividendIn":
        if not self.record_date < self.payment_date:
            raise ValueError(
                f"登记日({self.record_date.isoformat()})必须早于派息日({self.payment_date.isoformat()})"
            )
        ann_dates = [a.date for a in self.announcements]
        seen: set[date_cls] = set()
        for d in ann_dates:
            if d in seen:
                raise ValueError(f"同一股息每天至多公布一版，但 {d.isoformat()} 出现了多版公告")
            seen.add(d)
        first_announcement = min(ann_dates)
        if first_announcement > self.payment_date:
            raise ValueError(
                f"首次公告日期({first_announcement.isoformat()})最迟必须在派息日"
                f"({self.payment_date.isoformat()})当天或之前"
            )
        return self


class BacktestRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    initial_cash: int = Field(
        validation_alias=AliasChoices(
            "initial_cash", "cash", "starting_cash", "init_cash", "initial_cash_cents",
            "opening_cash", "initial_capital", "capital", "cash_cents",
        ),
        description="期初现金，整数分",
    )
    initial_positions: dict[str, int] = Field(
        default_factory=dict,
        validation_alias=AliasChoices(
            "initial_positions", "positions", "holdings", "opening_positions",
            "initial_holdings", "initial_position", "position",
        ),
    )
    orders: list[OrderIn] = Field(
        default_factory=list,
        validation_alias=AliasChoices("orders", "instructions", "trades", "order_list"),
    )
    dividends: list[DividendIn] = Field(
        default_factory=list,
        validation_alias=AliasChoices("dividends", "cash_dividends", "dividend_events", "dividend_list"),
    )
    start_date: date_cls | None = Field(
        default=None,
        validation_alias=AliasChoices("start_date", "from_date", "begin_date"),
    )
    end_date: date_cls | None = Field(
        default=None,
        validation_alias=AliasChoices("end_date", "to_date", "through_date"),
    )

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _coerce_optional_dates(cls, v: Any) -> Any:
        if v in (None, ""):
            return None
        return _parse_date(v)

    @field_validator("initial_cash", mode="before")
    @classmethod
    def _coerce_cash(cls, v: Any) -> Any:
        if isinstance(v, bool):
            raise ValueError("initial_cash 必须是整数分")
        if isinstance(v, float):
            if not v.is_integer():
                raise ValueError("initial_cash 使用整数分，不接受带小数的数值")
            return int(v)
        return v

    @field_validator("initial_positions", mode="before")
    @classmethod
    def _normalize_positions(cls, v: Any) -> dict[str, int]:
        if v is None:
            return {}
        # A bare number means "quantity of the single default instrument".
        if isinstance(v, int) and not isinstance(v, bool):
            if v < 0:
                raise ValueError("期初持仓不能为负数（仅支持多头持仓）")
            return {DEFAULT_SYMBOL: v}
        if isinstance(v, dict):
            normalized: dict[str, int] = {}
            for key, value in v.items():
                if isinstance(value, dict):
                    qty = value.get("quantity", value.get("qty", value.get("shares", value.get("volume"))))
                    sym = value.get("symbol", value.get("code", key))
                else:
                    sym, qty = key, value
                if isinstance(qty, bool) or not isinstance(qty, int):
                    if isinstance(qty, float) and qty.is_integer():
                        qty = int(qty)
                    else:
                        raise ValueError(f"持仓 {sym!r} 的数量必须是整数")
                if qty < 0:
                    raise ValueError(f"持仓 {sym!r} 不能为负数（仅支持多头持仓）")
                normalized[_symbol(sym)] = qty
            return normalized
        if isinstance(v, list):
            result: dict[str, int] = {}
            for item in v:
                if isinstance(item, PositionIn):
                    pos = item
                elif isinstance(item, dict):
                    pos = PositionIn.model_validate(item)
                elif isinstance(item, (list, tuple)) and len(item) == 2:
                    pos = PositionIn(symbol=str(item[0]), quantity=int(item[1]))  # type: ignore[arg-type]
                else:
                    raise ValueError("持仓项必须是 {symbol, quantity} 对象或 [symbol, quantity]")
                if pos.symbol in result:
                    result[pos.symbol] += pos.quantity
                else:
                    result[pos.symbol] = pos.quantity
            return result
        raise ValueError("initial_positions 必须是 {symbol: quantity} 或持仓对象列表")
