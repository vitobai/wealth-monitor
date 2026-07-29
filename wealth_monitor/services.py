from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from math import exp, log, sqrt
from statistics import stdev


WINDOW_DAYS = {"1m": 30, "3m": 91, "6m": 183, "1y": 365}
WINDOW_LABELS = {"1m": "近1月", "3m": "近3月", "6m": "近6月", "1y": "近1年", "custom": "自定义"}
WINDOW_TOLERANCE = {"1m": 7, "3m": 14, "6m": 21, "1y": 30, "custom": 7}


def iso_today() -> str:
    return date.today().isoformat()


def parse_day(value: str | None, default: date | None = None) -> date:
    if value:
        return date.fromisoformat(value)
    return default or date.today()


def period(window: str, as_of: str | None, start: str | None = None, end: str | None = None) -> tuple[date, date, int]:
    end_day = parse_day(end or as_of)
    if window == "custom":
        if not start:
            raise ValueError("自定义区间需要 start 日期")
        start_day = parse_day(start)
        return start_day, end_day, WINDOW_TOLERANCE["custom"]
    if window not in WINDOW_DAYS:
        raise ValueError("window 必须是 1m、3m、6m、1y 或 custom")
    return end_day - timedelta(days=WINDOW_DAYS[window]), end_day, WINDOW_TOLERANCE[window]


def as_float(value: str | Decimal | int | float | None) -> float:
    return float(Decimal(str(value or "0")))


def days_between(left: str, right: str) -> int:
    return (date.fromisoformat(right) - date.fromisoformat(left)).days


def annualize(rate: float, coverage_days: int, minimum_days: int = 30) -> float | None:
    if coverage_days < minimum_days or rate <= -1:
        return None
    return (1 + rate) ** (365 / coverage_days) - 1


def annualization_quality(coverage_days: int) -> dict:
    if coverage_days < 30:
        return {"level": "unavailable", "label": "区间短于30天，不折算年化"}
    if coverage_days < 90:
        return {"level": "low", "label": "短期折算，波动可能被放大"}
    if coverage_days < 365:
        return {"level": "medium", "label": "中期折算"}
    return {"level": "high", "label": "覆盖至少一年"}


def nearest_snapshot(conn: sqlite3.Connection, product_id: str, target: date, tolerance: int) -> dict | None:
    row = conn.execute(
        """SELECT *, ABS(julianday(as_of_date)-julianday(?)) AS distance
           FROM snapshots WHERE product_id=?
           ORDER BY distance ASC, as_of_date DESC LIMIT 1""",
        (target.isoformat(), product_id),
    ).fetchone()
    if not row or (tolerance and row["distance"] > tolerance) or (not tolerance and row["distance"] != 0):
        return None
    return dict(row)


def latest_snapshot(conn: sqlite3.Connection, product_id: str, end_day: date) -> dict | None:
    row = conn.execute(
        "SELECT * FROM snapshots WHERE product_id=? AND as_of_date<=? ORDER BY as_of_date DESC, id DESC LIMIT 1",
        (product_id, end_day.isoformat()),
    ).fetchone()
    return dict(row) if row else None


def event_cashflow(event: dict) -> float | None:
    kind = (event["event_type"] or "").lower()
    amount = as_float(event["cash_cny"])
    fee = as_float(event.get("fee_cny"))
    if "转换" in kind or "cross-ta" in kind:
        return fee
    if any(word in kind for word in ("买", "申购", "认购", "转入", "buy", "purchase", "deposit")):
        return amount + fee
    if any(word in kind for word in ("费用", "手续费", "fee")):
        return amount + fee
    if any(word in kind for word in ("卖", "赎回", "强赎", "分红", "转出", "sell", "redeem", "withdraw", "dividend")):
        return -amount + fee
    return None


def product_event_cashflow(event: dict) -> float | None:
    kind = (event["event_type"] or "").lower()
    if "转换" in kind or "cross-ta" in kind:
        amount = as_float(event["cash_cny"])
        fee = as_float(event.get("fee_cny"))
        return (-amount if as_float(event.get("shares")) < 0 else amount) + fee
    return event_cashflow(event)


def my_interval_return(conn: sqlite3.Connection, product_id: str, window: str, as_of: str | None, start: str | None = None, end: str | None = None) -> dict:
    target_start, target_end, tolerance = period(window, as_of, start, end)
    first = nearest_snapshot(conn, product_id, target_start, tolerance)
    last = nearest_snapshot(conn, product_id, target_end, tolerance) if window == "custom" else latest_snapshot(conn, product_id, target_end)
    base = {"requested_start": target_start.isoformat(), "requested_end": target_end.isoformat(), "window": window}
    if not last:
        return base | {"available": False, "reason": "缺少截至日持仓快照"}
    if not first:
        closest = conn.execute(
            "SELECT as_of_date FROM snapshots WHERE product_id=? ORDER BY ABS(julianday(as_of_date)-julianday(?)) LIMIT 1",
            (product_id, target_start.isoformat()),
        ).fetchone()
        return base | {"available": False, "reason": "起始快照不在允许偏差内", "latest_snapshot_date": last["as_of_date"],
                       "nearest_comparable_date": closest["as_of_date"] if closest else None}
    start_value, end_value = as_float(first["market_value_cny"]), as_float(last["market_value_cny"])
    if start_value <= 0 or last["as_of_date"] <= first["as_of_date"]:
        return base | {"available": False, "reason": "起始市值为零或快照日期无效"}
    events = [dict(row) for row in conn.execute(
        "SELECT * FROM events WHERE product_id=? AND event_date>? AND event_date<=? ORDER BY event_date",
        (product_id, first["as_of_date"], last["as_of_date"]),
    )]
    flows = [(event["event_date"], product_event_cashflow(event)) for event in events]
    if any(amount is None for _, amount in flows):
        return base | {"available": False, "reason": "区间内存在无法归类的交易流水"}
    duration = max(days_between(first["as_of_date"], last["as_of_date"]), 1)
    total_flow = sum(amount for _, amount in flows)
    weighted = sum(amount * (duration - days_between(first["as_of_date"], when)) / duration for when, amount in flows)
    denominator = start_value + weighted
    if denominator <= 0:
        return base | {"available": False, "reason": "现金流调整后基数无效"}
    rate = (end_value - start_value - total_flow) / denominator
    annualized = annualize(rate, duration)
    method = "现金流调整收益（Modified Dietz）" if flows else "快照收益"
    return base | {"available": True, "rate": rate, "annualized_rate": annualized, "method": method,
                   "actual_start": first["as_of_date"], "actual_end": last["as_of_date"], "coverage_days": duration,
                   "start_value": start_value, "end_value": end_value, "recorded_cashflow_cny": total_flow,
                   "profit_cny": end_value - start_value - total_flow,
                   "adjusted_capital_cny": denominator, "cashflow_count": len(flows),
                   "annualization_quality": annualization_quality(duration),
                   "data_status": "已记录现金流" if flows else "仅快照"}


def preferred_quote_kind(conn: sqlite3.Connection, product_id: str) -> str:
    return "cumulative" if conn.execute(
        "SELECT 1 FROM nav_quotes WHERE product_id=? AND quote_kind='cumulative' LIMIT 1", (product_id,)
    ).fetchone() else "unit"


def product_interval_return(conn: sqlite3.Connection, product_id: str, window: str, as_of: str | None, start: str | None = None, end: str | None = None) -> dict:
    target_start, target_end, _ = period(window, as_of, start, end)
    quote_kind = preferred_quote_kind(conn, product_id)
    start_quote = conn.execute(
        """SELECT * FROM nav_quotes WHERE product_id=? AND quote_kind=? AND nav_date<=?
           ORDER BY nav_date DESC, revision DESC LIMIT 1""",
        (product_id, quote_kind, target_start.isoformat()),
    ).fetchone()
    end_quote = conn.execute(
        """SELECT * FROM nav_quotes WHERE product_id=? AND quote_kind=? AND nav_date<=?
           ORDER BY nav_date DESC, revision DESC LIMIT 1""",
        (product_id, quote_kind, target_end.isoformat()),
    ).fetchone()
    base = {"requested_start": target_start.isoformat(), "requested_end": target_end.isoformat(), "window": window}
    if not start_quote or not end_quote:
        return base | {"available": False, "reason": "缺少公开历史净值"}
    start_nav, end_nav = as_float(start_quote["nav"]), as_float(end_quote["nav"])
    duration = days_between(start_quote["nav_date"], end_quote["nav_date"])
    if start_nav <= 0 or duration <= 0:
        return base | {"available": False, "reason": "净值日期或数值无效"}
    rate = end_nav / start_nav - 1
    return base | {"available": True, "rate": rate, "annualized_rate": annualize(rate, duration),
                   "actual_start": start_quote["nav_date"], "actual_end": end_quote["nav_date"], "coverage_days": duration,
                   "method": "公开历史累计净值（含分红）" if quote_kind == "cumulative" else "公开历史单位净值",
                   "quote_kind": quote_kind, "source": end_quote["source"],
                   "annualization_quality": annualization_quality(duration),
                   "data_status": "已确认" if end_quote["confirmed"] else "第三方公开数据"}


def risk_metrics(conn: sqlite3.Connection, product_id: str, window: str, as_of: str | None,
                 start: str | None = None, end: str | None = None) -> dict:
    target_start, target_end, _ = period(window, as_of, start, end)
    quote_kind = preferred_quote_kind(conn, product_id)
    rows = conn.execute(
        """WITH ranked AS (
             SELECT nav,nav_date,ROW_NUMBER() OVER (PARTITION BY nav_date ORDER BY revision DESC) AS rank
             FROM nav_quotes WHERE product_id=? AND quote_kind=? AND nav_date BETWEEN ? AND ?
           ) SELECT nav,nav_date FROM ranked WHERE rank=1 ORDER BY nav_date""",
        (product_id, quote_kind, target_start.isoformat(), target_end.isoformat()),
    )
    values = [as_float(row["nav"]) for row in rows]
    if len(values) < 20:
        return {"available": False, "reason": "净值样本不足", "observations": len(values)}
    daily_returns = [right / left - 1 for left, right in zip(values, values[1:]) if left > 0]
    peak, max_drawdown = values[0], 0.0
    for value in values:
        peak = max(peak, value)
        max_drawdown = min(max_drawdown, value / peak - 1)
    return {"available": True, "annualized_volatility": stdev(daily_returns) * sqrt(252),
            "max_drawdown": max_drawdown, "observations": len(values), "quote_kind": quote_kind}


def xirr_roots(cashflows: list[tuple[date, float]]) -> list[float]:
    if not any(value < 0 for _, value in cashflows) or not any(value > 0 for _, value in cashflows):
        return []
    start = min(day for day, _ in cashflows)

    def npv(rate: float) -> float:
        return sum(value / (1 + rate) ** ((day - start).days / 365) for day, value in cashflows)

    # Search evenly in log(1+r), which covers losses near -100% and large positive IRRs.
    lower, upper, steps = log(0.0001), log(1001), 800
    rates = [exp(lower + (upper - lower) * index / steps) - 1 for index in range(steps + 1)]
    roots: list[float] = []
    low, low_value = rates[0], npv(rates[0])
    for high in rates[1:]:
        high_value = npv(high)
        if abs(low_value) < 1e-8:
            roots.append(low)
        elif low_value * high_value < 0:
            left, right = low, high
            left_value = low_value
            for _ in range(100):
                middle = (left + right) / 2
                middle_value = npv(middle)
                if abs(middle_value) < 1e-8:
                    left = right = middle
                    break
                if left_value * middle_value <= 0:
                    right = middle
                else:
                    left, left_value = middle, middle_value
            roots.append((left + right) / 2)
        low, low_value = high, high_value
    if abs(low_value) < 1e-8:
        roots.append(low)
    unique: list[float] = []
    for root in roots:
        if not any(abs(root - existing) <= 1e-7 * max(1, abs(existing)) for existing in unique):
            unique.append(root)
    return unique


def xirr_diagnostic(cashflows: list[tuple[date, float]]) -> tuple[float | None, str | None]:
    roots = xirr_roots(cashflows)
    if not roots:
        return None, "现金流无法求解 XIRR"
    if len(roots) > 1:
        return None, "现金流存在多个可能的 XIRR，无法给出唯一真实年化"
    return roots[0], None


def xirr(cashflows: list[tuple[date, float]]) -> float | None:
    return xirr_diagnostic(cashflows)[0]


def lifetime_xirr(conn: sqlite3.Connection, product_id: str, as_of: str | None) -> dict:
    end_day = parse_day(as_of)
    latest = latest_snapshot(conn, product_id, end_day)
    if not latest:
        return {"available": False, "reason": "缺少当前持仓快照"}
    events = [dict(row) for row in conn.execute("SELECT * FROM events WHERE product_id=? AND event_date<=? ORDER BY event_date", (product_id, latest["as_of_date"]))]
    normalized = [(date.fromisoformat(event["event_date"]), product_event_cashflow(event)) for event in events]
    if not normalized or any(amount is None for _, amount in normalized):
        return {"available": False, "reason": "交易类型不完整，无法计算完整持有期 XIRR"}
    flows = [(day, -amount) for day, amount in normalized]
    flows.append((date.fromisoformat(latest["as_of_date"]), as_float(latest["market_value_cny"])))
    rate, xirr_error = xirr_diagnostic(flows)
    if rate is None:
        return {"available": False, "reason": xirr_error}
    contributions = sum(amount for _, amount in normalized if amount > 0)
    withdrawals = -sum(amount for _, amount in normalized if amount < 0)
    cumulative_profit = as_float(latest["market_value_cny"]) + withdrawals - contributions
    actual_start = min(day for day, _ in normalized).isoformat()
    duration = days_between(actual_start, latest["as_of_date"])
    return {"available": True, "annualized_rate": rate, "actual_start": min(day for day, _ in normalized).isoformat(),
            "actual_end": latest["as_of_date"], "method": "XIRR（基于已录入现金流）", "contributions_cny": contributions,
            "withdrawals_cny": withdrawals, "current_value_cny": as_float(latest["market_value_cny"]), "cashflow_count": len(normalized),
            "coverage_days": duration, "annualization_quality": annualization_quality(duration),
            "cumulative_profit_cny": cumulative_profit, "cumulative_rate": cumulative_profit / contributions if contributions else None,
            "data_status": "结果依赖买入、卖出、费用和现金分红是否完整录入"}


def return_bundle(conn: sqlite3.Connection, product_id: str, window: str, as_of: str | None, start: str | None = None, end: str | None = None) -> dict:
    return {"product_interval": product_interval_return(conn, product_id, window, as_of, start, end),
            "my_interval": my_interval_return(conn, product_id, window, as_of, start, end),
            "lifetime_xirr": lifetime_xirr(conn, product_id, as_of),
            "risk": risk_metrics(conn, product_id, window, as_of, start, end)}


# Compatibility imports preserve the service API while keeping data access and policy separate.
from .market_data import refresh_nav  # noqa: E402,F401
from .recommendations import portfolio_review, product_recommendation  # noqa: E402,F401
