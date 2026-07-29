from __future__ import annotations

from decimal import Decimal


FIXED_INCOME_TARGET = 0.02
WATCH_CONCENTRATION = 0.15
HIGH_CONCENTRATION = 0.25


def _number(value) -> float:
    return float(Decimal(str(value or "0")))


def _available_annualized(result: dict, minimum_days: int = 90) -> float | None:
    if not result.get("available") or result.get("coverage_days", 0) < minimum_days:
        return None
    return result.get("annualized_rate")


def product_recommendation(product: dict, portfolio_value: float) -> dict:
    value = _number(product.get("market_value_cny"))
    share = value / portfolio_value if portfolio_value else 0
    if product.get("visibility") == "closed" or value <= 0:
        return {
            "level": "closed", "label": "已清仓", "priority": -1,
            "reason": "当前市值为零。", "action": "保留历史记录，无需日常跟踪。",
            "confidence": "high", "portfolio_share": share, "rules": ["closed_position"],
        }

    lifetime = (product.get("returns") or {}).get("lifetime_xirr") or {}
    actual = product.get("my_snapshot_return") or {}
    markets = product.get("market_windows") or {}
    market_1m = markets.get("1m") or {}
    market_3m = markets.get("3m") or {}
    risk_6m = (product.get("risk_windows") or {}).get("6m") or {}
    if not lifetime.get("available"):
        reason = lifetime.get("reason") or "缺少完整持有期数据。"
        label = "现金流待补" if "现金流" in reason or "交易" in reason else "快照待补" if "快照" in reason else "数据待补"
        return {
            "level": "missing", "label": label, "priority": 1, "reason": reason,
            "action": "先补齐首次买入或缺失现金流，再判断是否调整。",
            "confidence": "low", "portfolio_share": share, "annual_gap_cny": 0,
            "rules": ["data_quality_gate"],
        }

    lifetime_rate = lifetime.get("annualized_rate")
    recent_rate = _available_annualized(actual)
    market_3m_rate = _available_annualized(market_3m, minimum_days=60)
    income_like = product.get("asset_class") == "固收" or product.get("name") == "7日理财+"
    reasons: list[str] = []
    rules: list[str] = []
    level = "keep"
    annual_gap = 0.0

    if income_like:
        lifetime_low = lifetime_rate is not None and lifetime_rate < FIXED_INCOME_TARGET
        recent_low = recent_rate is not None and recent_rate < FIXED_INCOME_TARGET
        market_low = market_3m_rate is not None and market_3m_rate < FIXED_INCOME_TARGET
        if lifetime_low:
            reasons.append(f"完整年化 {lifetime_rate:.2%} 低于固收观察线 {FIXED_INCOME_TARGET:.2%}")
            rules.append("fixed_income_lifetime_below_target")
        if recent_low:
            reasons.append(f"个人最近实际区间年化 {recent_rate:.2%} 仍低于观察线")
            rules.append("fixed_income_recent_below_target")
        if market_low:
            reasons.append(f"产品近3月折算年化 {market_3m_rate:.2%} 低于观察线")
            rules.append("fixed_income_market_below_target")
        weak_signals = sum((lifetime_low, recent_low, market_low))
        level = "review" if weak_signals >= 2 else "watch" if weak_signals == 1 else "keep"
        annual_gap = value * max(0, FIXED_INCOME_TARGET - (lifetime_rate or 0))
        if market_1m.get("available") and market_1m.get("rate", 0) <= -0.01:
            level = "review" if level == "watch" else "watch" if level == "keep" else level
            reasons.append(f"产品近1月收益 {market_1m['rate']:.2%}，固收产品短期回撤偏大")
            rules.append("fixed_income_short_drawdown")
    else:
        lifetime_low = lifetime_rate is not None and lifetime_rate < 0
        recent_low = recent_rate is not None and recent_rate < 0
        market_weak = market_1m.get("available") and market_1m.get("rate", 0) <= -0.08
        drawdown_high = risk_6m.get("available") and risk_6m.get("max_drawdown", 0) <= -0.15
        if lifetime_low:
            reasons.append(f"完整年化 {lifetime_rate:.2%} 为负")
            rules.append("lifetime_negative")
        if recent_low:
            reasons.append(f"个人最近实际区间年化 {recent_rate:.2%} 为负")
            rules.append("recent_negative")
        if market_weak:
            reasons.append(f"产品近1月收益 {market_1m['rate']:.2%}，短期波动较大")
            rules.append("market_one_month_weak")
        if drawdown_high:
            reasons.append(f"近6月最大回撤 {risk_6m['max_drawdown']:.2%}")
            rules.append("six_month_drawdown")
        weak_signals = sum((lifetime_low, recent_low, market_weak, drawdown_high))
        level = "review" if lifetime_low and recent_low or weak_signals >= 3 else "watch" if weak_signals else "keep"

    if recent_rate is None and level == "keep":
        level = "watch"
        reasons.append("完整持有期可计算，但近期个人快照不足")
        rules.append("recent_personal_data_missing")
    if share >= HIGH_CONCENTRATION:
        level = "review"
        reasons.append(f"当前占组合 {share:.1%}，集中度较高")
        rules.append("high_concentration")
    elif share >= WATCH_CONCENTRATION:
        level = "watch" if level == "keep" else level
        reasons.append(f"当前占组合 {share:.1%}")
        rules.append("concentration_watch")
    if not reasons:
        reasons.append(
            f"完整年化 {lifetime_rate:.2%}"
            + (f"，个人最近实际区间年化 {recent_rate:.2%}" if recent_rate is not None else "")
            + "，未触发当前复盘规则"
        )
    if annual_gap >= 1:
        reasons.append(f"按当前市值估算，与 2% 观察线的年度差额约 ¥{annual_gap:,.0f}")

    labels = {"keep": "状态良好", "watch": "继续观察", "review": "优先复盘"}
    priorities = {"keep": 0, "watch": 2, "review": 3}
    actions = {
        "keep": "维持持有，按既定频率复盘。",
        "watch": "暂不凭单一短期数据交易；下次快照重点核对近期收益与风险。",
        "review": "优先核对持有目的、赎回限制和可替代产品，再决定是否调整。",
    }
    confidence = "high" if recent_rate is not None and market_3m.get("available") else "medium"
    return {
        "level": level,
        "label": labels[level],
        "priority": priorities[level],
        "reason": "；".join(reasons) + "。",
        "action": actions[level],
        "confidence": confidence,
        "portfolio_share": share,
        "annual_gap_cny": round(annual_gap, 2),
        "rules": rules,
    }


def portfolio_review(products: list[dict], lifetime: dict, snapshot: dict) -> dict:
    active = [product for product in products if product.get("visibility") == "active"]
    counts = {
        level: sum(product.get("recommendation", {}).get("level") == level for product in active)
        for level in ("review", "watch", "keep", "missing")
    }
    largest = max(
        active,
        key=lambda item: item.get("recommendation", {}).get("portfolio_share", 0),
        default=None,
    )
    review_items = sorted(
        (item for item in active if item.get("recommendation", {}).get("level") == "review"),
        key=lambda item: item.get("recommendation", {}).get("priority", 0),
        reverse=True,
    )
    if counts["review"]:
        level, title = "review", f"{counts['review']} 项需要优先复盘"
    elif counts["watch"]:
        level, title = "watch", f"组合可继续持有，{counts['watch']} 项需要观察"
    else:
        level, title = "keep", "组合未触发优先复盘条件"
    details = []
    if lifetime.get("annualized_rate") is not None:
        details.append(f"组合完整年化 {lifetime['annualized_rate']:.2%}")
    if snapshot.get("available"):
        details.append(f"最近实际区间收益 {snapshot['rate']:.2%}")
    if largest:
        details.append(
            f"最大单品 {largest['name']} 占比 "
            f"{largest.get('recommendation', {}).get('portfolio_share', 0):.1%}"
        )
    if counts["missing"]:
        details.append(f"{counts['missing']} 项需先补数据")
    return {
        "level": level,
        "title": title,
        "detail": "；".join(details) + "。",
        "counts": counts,
        "top_actions": [
            {
                "product_id": item["id"],
                "name": item["name"],
                "reason": item["recommendation"]["reason"],
                "action": item["recommendation"]["action"],
            }
            for item in review_items[:3]
        ],
    }
