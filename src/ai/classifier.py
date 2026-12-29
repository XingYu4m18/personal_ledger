"""未匹配支出批量 AI 归类与本地规则提升工具。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from ..models import Transaction, unique_key
from ..rules.engine import RuleEngine
from ..rules.schema import normalize_rule
from .client import AIClient, AIError

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_SANITIZE_DIGITS_RE = re.compile(r"(?:\*{2,}\d{2,}|\d{6,})")


@dataclass
class AISuggestion:
    """单条未匹配交易的 AI 分类建议（不直接覆盖规则或手动分类）。"""

    category: str
    confidence: float
    reason: str
    suggested_keyword: str = ""

    @property
    def confidence_label(self) -> str:
        if self.confidence >= 0.8:
            return f"高 {round(self.confidence * 100)}%"
        if self.confidence >= 0.55:
            return f"中 {round(self.confidence * 100)}%"
        return f"低 {round(self.confidence * 100)}%"


def _scrub_text(text: str, limit: int) -> str:
    cleaned = _SANITIZE_DIGITS_RE.sub("", str(text or "")).strip()
    return cleaned[:limit]


def filter_unmatched_expenses(txns: Iterable[Transaction], engine: RuleEngine) -> list[Transaction]:
    """仅筛选未被本地规则、平台映射或手动分类覆盖的有效支出。"""
    result: list[Transaction] = []
    for txn in txns:
        if not txn.is_expense:
            continue
        if txn.manual_category is not None:
            continue
        if txn.category and txn.category in engine.categories:
            continue
        if engine.applied_rule_index(txn) is not None:
            continue
        result.append(txn)
    return result


def chunk_transactions(txns: list[Transaction], batch_size: int = 25) -> list[list[Transaction]]:
    size = max(1, min(int(batch_size or 25), 100))
    return [txns[i : i + size] for i in range(0, len(txns), size)]


def _strip_json_fences(raw_text: str) -> str:
    text = (raw_text or "").strip()
    match = _CODE_FENCE_RE.search(text)
    if match:
        return match.group(1).strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return text


def _load_json_lenient(raw_text: str) -> Any:
    """优先直接解析 JSON，支持从代码块或轻微前缀文字中提取 JSON 对象/数组。"""
    cleaned = _strip_json_fences(raw_text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        for open_ch, close_ch in (("{", "}"), ("[", "]")):
            start = cleaned.find(open_ch)
            end = cleaned.rfind(close_ch)
            if start != -1 and end > start:
                try:
                    return json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    continue
        raise


def _build_messages(batch: list[Transaction], categories: list[str]) -> list[dict[str, str]]:
    items = [
        {
            "id": idx,
            "amount": round(t.net_amount, 2),
            "counterparty": _scrub_text(t.counterparty, 60),
            "goods": _scrub_text(t.goods, 80),
            "type": str(t.txn_type or "")[:30],
            "platform": str(t.platform_label or "")[:16],
            "original_category": str(t.original_category or "")[:30],
        }
        for idx, t in enumerate(batch)
    ]
    system_prompt = (
        "你是个人记账分类助手。请把输入的每笔未分类支出归入给定分类列表中的一个。\n"
        "严格要求：\n"
        "1. 只返回合法 JSON 对象，不要包含解释文字或 Markdown。\n"
        '2. 输出格式：{"items":[{"id":0,"category":"分类名","confidence":0.85,"reason":"简短中文理由","keyword":"建议商家关键字"}]}\n'
        "3. category 必须严格等于给定 categories 中的某一项；若难以判断请选最接近项并降低 confidence。\n"
        "4. confidence 为 0 到 1 之间的小数；reason 不超过 25 个汉字；keyword 为适合以后做包含匹配的简短商家/商品关键字。\n"
        "5. 必须为每个输入 id 返回一条记录。"
    )
    user_payload = {
        "categories": list(categories),
        "transactions": items,
    }
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
    ]


def parse_classification_response(
    raw_text: str,
    valid_categories: Iterable[str],
    expected_ids: set[int],
) -> dict[int, AISuggestion]:
    """严格解析 AI 返回的分类 JSON，过滤非法 id 与虚构分类。"""
    try:
        parsed = _load_json_lenient(raw_text)
    except json.JSONDecodeError as err:
        raise AIError("AI 返回的分类结果不是合法 JSON，请更换模型或重试。") from err

    if isinstance(parsed, dict):
        items = parsed.get("items")
        if items is None:
            items = parsed.get("results")
        if not isinstance(items, list):
            raise AIError("AI 返回的 JSON 缺少 items 数组。")
    elif isinstance(parsed, list):
        items = parsed
    else:
        raise AIError("AI 返回的分类结构不符合约定 JSON 格式。")

    allowed = set(valid_categories)
    suggestions: dict[int, AISuggestion] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            continue
        if raw_id not in expected_ids:
            continue
        category = str(entry.get("category") or "").strip()
        if category not in allowed:
            continue
        raw_conf = entry.get("confidence", 0.5)
        try:
            confidence = float(raw_conf) if not isinstance(raw_conf, bool) else 0.5
        except (TypeError, ValueError):
            confidence = 0.5
        if confidence != confidence:
            confidence = 0.5
        confidence = max(0.0, min(1.0, confidence))
        reason = str(entry.get("reason") or "").strip()[:80]
        keyword = str(entry.get("keyword") or "").strip()[:40]
        suggestions[raw_id] = AISuggestion(
            category=category,
            confidence=confidence,
            reason=reason,
            suggested_keyword=keyword,
        )
    return suggestions


def classify_unmatched(
    txns: list[Transaction],
    engine: RuleEngine,
    client: AIClient,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[str, AISuggestion], list[str]]:
    """分批调用 AI 归类未匹配支出，返回 (unique_key -> AISuggestion, 警告列表)。"""
    targets = filter_unmatched_expenses(txns, engine)
    if not targets:
        return {}, []
    if not engine.categories:
        raise AIError("当前账本没有可用的消费分类，请先在「规则管理」中添加分类。")

    batches = chunk_transactions(targets, client.config.batch_size)
    suggestions: dict[str, AISuggestion] = {}
    warnings: list[str] = []
    first_error: AIError | None = None

    for index, batch in enumerate(batches, start=1):
        if on_progress is not None:
            on_progress(index, len(batches))
        messages = _build_messages(batch, engine.categories)
        try:
            raw_reply = client.chat(messages, temperature=0.1, json_mode=True)
            parsed = parse_classification_response(
                raw_reply,
                engine.categories,
                set(range(len(batch))),
            )
        except AIError as err:
            if first_error is None:
                first_error = err
            warnings.append(f"第 {index}/{len(batches)} 批失败：{err}")
            continue
        skipped = len(batch) - len(parsed)
        if skipped > 0:
            warnings.append(f"第 {index}/{len(batches)} 批有 {skipped} 笔未返回有效分类（已跳过）。")
        for local_id, suggestion in parsed.items():
            suggestions[unique_key(batch[local_id])] = suggestion

    if not suggestions and first_error is not None:
        raise first_error
    return suggestions, warnings


def extract_rule_keyword(txn: Transaction, suggestion: AISuggestion | None = None) -> tuple[str, str]:
    """返回最适合保存为本地规则的 (match_field, keyword)，保证能命中当前交易。"""
    counterparty = (txn.counterparty or "").strip()
    goods = (txn.goods or "").strip()
    hint = (suggestion.suggested_keyword if suggestion else "").strip()

    if hint:
        if counterparty and hint in counterparty:
            return "counterparty", hint
        if goods and hint in goods:
            return "goods", hint
    if counterparty:
        return "counterparty", counterparty
    if goods:
        return "goods", goods
    return "counterparty", ""


def build_rule_from_suggestion(
    txn: Transaction,
    category: str,
    existing_rules: list[dict[str, Any]],
    suggestion: AISuggestion | None = None,
) -> tuple[dict[str, Any], bool]:
    """根据 AI 建议构建可持久化的本地规则（复用 rules/schema.py），并返回是否已存在同款规则。"""
    cat = (category or "").strip()
    if not cat:
        raise ValueError("分类不能为空。")
    match_field, keyword = extract_rule_keyword(txn, suggestion)
    if not keyword:
        raise ValueError("该交易缺少商家或商品信息，无法生成关键字规则。")

    for rule in existing_rules:
        if (
            rule.get("match_field", "counterparty") == match_field
            and rule.get("match_mode", "contains") == "contains"
            and rule.get("keyword") == keyword
            and rule.get("category") == cat
        ):
            return normalize_rule(rule), True

    prefix = "商家" if match_field == "counterparty" else "商品"
    rule = normalize_rule({
        "name": f"AI-{prefix}-{keyword}",
        "enabled": True,
        "priority": 10,
        "match_field": match_field,
        "match_mode": "contains",
        "keyword": keyword,
        "category": cat,
    })
    return rule, False


def promote_suggestion_to_rule(
    config: dict[str, Any],
    txn: Transaction,
    category: str,
    suggestion: AISuggestion | None = None,
) -> tuple[dict[str, Any], bool]:
    """将单条建议写入规则配置字典，返回 (rule, created)。"""
    categories = config.setdefault("categories", [])
    cat = (category or "").strip()
    if cat and cat not in categories:
        categories.append(cat)
    rules = config.setdefault("rules", [])
    rule, exists = build_rule_from_suggestion(txn, cat, rules, suggestion)
    if exists:
        return rule, False
    rules.append(rule)
    total = len(rules)
    for i, item in enumerate(rules):
        item["priority"] = (total - i) * 10
    return rule, True
