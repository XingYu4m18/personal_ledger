"""月度收支聚合摘要与 AI 消费分析（不含原始个人身份信息、卡号或单号）。"""

from __future__ import annotations

import json
import re
import statistics
from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any, Iterable

from ..models import Transaction
from .client import AIClient

_PII_MASK_RE = re.compile(r"(?:\*{2,}\d{2,}|尾号\s*\d{3,4}|\d{6,})")


def _sanitize_label(text: str, fallback: str = "(未命名)") -> str:
    cleaned = _PII_MASK_RE.sub("[已脱敏]", str(text or "")).strip()
    if not cleaned:
        return fallback
    return cleaned[:40]


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, monthrange(year, month)[1])


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = (year * 12 + (month - 1)) + delta
    return total // 12, (total % 12) + 1


def resolve_target_period(
    txns: Iterable[Transaction],
    period: tuple[date, date] | None = None,
) -> tuple[date, date, str, bool]:
    """解析目标分析周期，返回 (start, end, label, is_single_calendar_month)。"""
    if period is not None:
        start, end = period
        first, last = _month_bounds(start.year, start.month)
        is_single = (start == first and end == last)
        label = f"{start.year:04d}-{start.month:02d}" if is_single else f"{start} 至 {end}"
        return start, end, label, is_single

    dated = [t.time.date() for t in txns if t.time]
    anchor = max(dated) if dated else date.today()
    first, last = _month_bounds(anchor.year, anchor.month)
    return first, last, f"{anchor.year:04d}-{anchor.month:02d}", True


def _previous_period(start: date, end: date, is_single_month: bool) -> tuple[date, date, str]:
    if is_single_month:
        py, pm = _shift_month(start.year, start.month, -1)
        p_start, p_end = _month_bounds(py, pm)
        return p_start, p_end, f"{py:04d}-{pm:02d}"
    span_days = max(1, (end - start).days + 1)
    p_end = start - timedelta(days=1)
    p_start = p_end - timedelta(days=span_days - 1)
    return p_start, p_end, f"{p_start} 至 {p_end}"


def _filter_range(txns: list[Transaction], start: date, end: date) -> list[Transaction]:
    return [t for t in txns if t.time and start <= t.time.date() <= end]


def _pct_change(current: float, previous: float) -> float | None:
    if previous <= 0:
        return None
    return round((current - previous) / previous * 100, 1)


def _detect_recurring(txns: list[Transaction], end_date: date) -> list[dict[str, Any]]:
    """基于近 6 个月聚合结果识别疑似固定订阅/周期性支出。"""
    sy, sm = _shift_month(end_date.year, end_date.month, -5)
    window_start = date(sy, sm, 1)
    by_merchant: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    merchant_cat: dict[str, Counter] = defaultdict(Counter)

    for txn in txns:
        if not txn.is_expense or not txn.time or txn.net_amount <= 0:
            continue
        d = txn.time.date()
        if not (window_start <= d <= end_date):
            continue
        name = _sanitize_label(txn.counterparty, "")
        if not name:
            continue
        by_merchant[name][txn.month].append(float(txn.net_amount))
        merchant_cat[name][txn.category_display] += 1

    recurring: list[dict[str, Any]] = []
    for merchant, month_amounts in by_merchant.items():
        if len(month_amounts) < 2:
            continue
        # 高频日用商家（单月超过 2 笔）通常不是固定订阅
        if any(len(vals) > 2 for vals in month_amounts.values()):
            continue
        monthly_totals = [round(sum(vals), 2) for vals in month_amounts.values()]
        mean_amt = sum(monthly_totals) / len(monthly_totals)
        if mean_amt <= 0:
            continue
        spread = (max(monthly_totals) - min(monthly_totals)) / mean_amt
        if spread > 0.15:
            continue
        top_cat = merchant_cat[merchant].most_common(1)[0][0]
        recurring.append({
            "merchant": merchant,
            "category": top_cat,
            "months_seen": len(month_amounts),
            "avg_monthly_amount": round(mean_amt, 2),
        })

    recurring.sort(key=lambda item: (-item["months_seen"], -item["avg_monthly_amount"]))
    return recurring[:10]


def build_monthly_summary_payload(
    txns: Iterable[Transaction],
    period: tuple[date, date] | None = None,
) -> dict[str, Any]:
    """构建脱敏后的月度/区间聚合统计，绝不包含卡号、单号、账号或原始流水全表。"""
    all_txns = list(txns)
    start, end, label, is_single = resolve_target_period(all_txns, period)
    p_start, p_end, p_label = _previous_period(start, end, is_single)

    current_rows = _filter_range(all_txns, start, end)
    prev_rows = _filter_range(all_txns, p_start, p_end)

    cur_exp = [t for t in current_rows if t.is_expense]
    cur_inc = [t for t in current_rows if t.is_income]
    prev_exp = [t for t in prev_rows if t.is_expense]
    prev_inc = [t for t in prev_rows if t.is_income]

    expense_total = round(sum(t.net_amount for t in cur_exp), 2)
    income_total = round(sum(t.net_amount for t in cur_inc), 2)
    prev_expense_total = round(sum(t.net_amount for t in prev_exp), 2)
    prev_income_total = round(sum(t.net_amount for t in prev_inc), 2)
    days = max(1, (end - start).days + 1)

    cat_sum: Counter = Counter()
    cat_cnt: Counter = Counter()
    for t in cur_exp:
        cat_sum[t.category_display] += t.net_amount
        cat_cnt[t.category_display] += 1

    prev_cat_sum: Counter = Counter()
    for t in prev_exp:
        prev_cat_sum[t.category_display] += t.net_amount

    categories = [
        {
            "category": name,
            "amount": round(amt, 2),
            "count": cat_cnt[name],
            "share_pct": round(amt / expense_total * 100, 1) if expense_total > 0 else 0.0,
        }
        for name, amt in cat_sum.most_common()
    ]

    all_cats = set(cat_sum) | set(prev_cat_sum)
    category_deltas = []
    for name in all_cats:
        cur_val = round(cat_sum[name], 2)
        prev_val = round(prev_cat_sum[name], 2)
        delta = round(cur_val - prev_val, 2)
        if abs(delta) < 0.01:
            continue
        category_deltas.append({
            "category": name,
            "current": cur_val,
            "previous": prev_val,
            "delta": delta,
            "delta_pct": _pct_change(cur_val, prev_val),
        })
    category_deltas.sort(key=lambda item: -abs(item["delta"]))

    merchant_sum: Counter = Counter()
    merchant_cnt: Counter = Counter()
    merchant_cat: dict[str, Counter] = defaultdict(Counter)
    for t in cur_exp:
        name = _sanitize_label(t.counterparty, "(无商家)")
        merchant_sum[name] += t.net_amount
        merchant_cnt[name] += 1
        merchant_cat[name][t.category_display] += 1

    top_merchants = [
        {
            "merchant": name,
            "amount": round(amt, 2),
            "count": merchant_cnt[name],
            "category": merchant_cat[name].most_common(1)[0][0],
        }
        for name, amt in merchant_sum.most_common(12)
    ]

    # 异常支出检测：大额单笔 + 环比显著上涨分类
    amounts = [float(t.net_amount) for t in cur_exp if t.net_amount > 0]
    median_amt = statistics.median(amounts) if amounts else 0.0
    large_threshold = max(200.0, median_amt * 3.0)
    large_expenses = [
        {
            "date": t.time.strftime("%Y-%m-%d") if t.time else "",
            "category": t.category_display,
            "merchant": _sanitize_label(t.counterparty, "(无商家)"),
            "amount": round(t.net_amount, 2),
            "ratio_to_median": round(t.net_amount / median_amt, 1) if median_amt > 0 else None,
        }
        for t in sorted(cur_exp, key=lambda x: -x.net_amount)
        if t.net_amount >= large_threshold
    ][:8]

    category_spikes = [
        d for d in category_deltas
        if d["delta"] >= 100.0 and (d["delta_pct"] is None or d["delta_pct"] >= 30.0)
    ][:6]

    recurring = _detect_recurring(all_txns, end)

    return {
        "period_label": label,
        "previous_period_label": p_label,
        "totals": {
            "expense": expense_total,
            "expense_count": len(cur_exp),
            "income": income_total,
            "income_count": len(cur_inc),
            "balance": round(income_total - expense_total, 2),
            "daily_avg_expense": round(expense_total / days, 2),
            "uncategorized_count": sum(1 for t in cur_exp if not t.category),
        },
        "mom_deltas": {
            "prev_expense": prev_expense_total,
            "expense_delta": round(expense_total - prev_expense_total, 2),
            "expense_pct": _pct_change(expense_total, prev_expense_total),
            "prev_income": prev_income_total,
            "income_delta": round(income_total - prev_income_total, 2),
            "income_pct": _pct_change(income_total, prev_income_total),
            "category_deltas": category_deltas[:8],
        },
        "categories": categories,
        "top_merchants": top_merchants,
        "anomalies": {
            "large_expense_threshold": round(large_threshold, 2),
            "large_expenses": large_expenses,
            "category_spikes": category_spikes,
        },
        "recurring_subscriptions": recurring,
    }


def analyze_period(
    txns: Iterable[Transaction],
    client: AIClient,
    period: tuple[date, date] | None = None,
) -> tuple[str, dict[str, Any]]:
    """基于脱敏聚合数据调用 AI 生成可读的月度财务分析报告。"""
    payload = build_monthly_summary_payload(txns, period)
    system_prompt = (
        "你是一位理性、克制的个人财务分析助手。请仅依据提供的脱敏聚合统计 JSON 生成简体中文 Markdown 分析报告。\n"
        "请包含以下小节（每节精炼清晰、给出具体数字，不要杜撰未提供的明细）：\n"
        "1. **本月概览与环比变化**\n"
        "2. **支出结构亮点**\n"
        "3. **异常与大额消费提醒**\n"
        "4. **疑似固定订阅 / 周期扣费**\n"
        "5. **下月可执行建议**（2~4 条具体行动项）\n"
        "若某项数据为空（例如上期无数据或无疑似订阅），请如实说明。"
    )
    user_content = json.dumps(payload, ensure_ascii=False, indent=2)
    report = client.chat(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        temperature=0.3,
    )
    return report, payload
