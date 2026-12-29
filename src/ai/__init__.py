"""可选的 OpenAI 兼容 AI 助手模块。

仅在用户显式触发且已配置启用时调用外部或本地模型，不替代本地规则引擎。
"""

from .analyzer import analyze_period, build_monthly_summary_payload, resolve_target_period
from .classifier import (
    AISuggestion,
    build_rule_from_suggestion,
    chunk_transactions,
    classify_unmatched,
    extract_rule_keyword,
    filter_unmatched_expenses,
    parse_classification_response,
    promote_suggestion_to_rule,
)
from .client import AIClient, AIError
from .config import (
    AI_CONFIG_FILENAME,
    AI_PRESETS,
    PROVIDER_ANTHROPIC,
    PROVIDER_LABELS,
    PROVIDER_OPENAI,
    AIConfig,
    anthropic_messages_url,
    chat_completions_url,
    default_ai_config_path,
    endpoint_url,
    is_configured,
    is_local_url,
    load_ai_config,
    save_ai_config,
)

__all__ = [
    "AI_CONFIG_FILENAME",
    "AI_PRESETS",
    "PROVIDER_ANTHROPIC",
    "PROVIDER_LABELS",
    "PROVIDER_OPENAI",
    "AIClient",
    "AIConfig",
    "AIError",
    "AISuggestion",
    "analyze_period",
    "anthropic_messages_url",
    "build_monthly_summary_payload",
    "build_rule_from_suggestion",
    "chat_completions_url",
    "chunk_transactions",
    "classify_unmatched",
    "default_ai_config_path",
    "endpoint_url",
    "extract_rule_keyword",
    "filter_unmatched_expenses",
    "is_configured",
    "is_local_url",
    "load_ai_config",
    "parse_classification_response",
    "promote_suggestion_to_rule",
    "resolve_target_period",
    "save_ai_config",
]
