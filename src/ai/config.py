"""AI 助手配置与本地持久化（与规则文件分离，避免导出规则泄露密钥）。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from ..portable import program_directory

AI_CONFIG_FILENAME = "ai_config.json"

PROVIDER_OPENAI = "openai"
PROVIDER_ANTHROPIC = "anthropic"
VALID_PROVIDERS = (PROVIDER_OPENAI, PROVIDER_ANTHROPIC)

PROVIDER_LABELS: list[tuple[str, str]] = [
    ("OpenAI 兼容（/chat/completions）", PROVIDER_OPENAI),
    ("Anthropic 原生（/v1/messages）", PROVIDER_ANTHROPIC),
]

# (展示名称, 协议, Base URL, 默认模型)
AI_PRESETS: list[tuple[str, str, str, str]] = [
    ("Claude (Anthropic)", PROVIDER_ANTHROPIC, "https://api.anthropic.com", "claude-sonnet-4-5"),
    ("OpenAI", PROVIDER_OPENAI, "https://api.openai.com/v1", "gpt-4o-mini"),
    ("DeepSeek", PROVIDER_OPENAI, "https://api.deepseek.com/v1", "deepseek-chat"),
    ("Gemini (Google)", PROVIDER_OPENAI, "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-2.5-flash"),
    ("OpenRouter", PROVIDER_OPENAI, "https://openrouter.ai/api/v1", "anthropic/claude-sonnet-4.5"),
    ("通义千问 (Qwen)", PROVIDER_OPENAI, "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
    ("Ollama (本地免 Key)", PROVIDER_OPENAI, "http://localhost:11434/v1", "qwen2.5:7b"),
    ("自定义 (OpenAI 兼容)", PROVIDER_OPENAI, "", ""),
]

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT = 30.0
DEFAULT_BATCH_SIZE = 25


def _clamp_float(value: object, default: float, low: float, high: float) -> float:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if num != num:  # NaN
        return default
    return max(low, min(high, num))


def _clamp_int(value: object, default: int, low: int, high: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        num = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _infer_provider(raw_provider: object, base_url: str) -> str:
    text = str(raw_provider or "").strip().lower()
    if text in VALID_PROVIDERS:
        return text
    try:
        host = (urlparse(base_url.strip()).hostname or "").lower()
    except ValueError:
        host = ""
    if host == "api.anthropic.com" or host.endswith(".anthropic.com"):
        return PROVIDER_ANTHROPIC
    return PROVIDER_OPENAI


@dataclass
class AIConfig:
    """AI 接口配置（支持 OpenAI 兼容协议与 Anthropic 原生 Messages API）。"""

    enabled: bool = False
    provider: str = PROVIDER_OPENAI
    base_url: str = DEFAULT_BASE_URL
    api_key: str = field(default="", repr=False)
    model: str = DEFAULT_MODEL
    timeout: float = DEFAULT_TIMEOUT
    batch_size: int = DEFAULT_BATCH_SIZE

    def normalized(self) -> AIConfig:
        base_url = str(self.base_url or "").strip()
        provider = _infer_provider(self.provider, base_url)
        return AIConfig(
            enabled=bool(self.enabled),
            provider=provider,
            base_url=base_url,
            api_key=str(self.api_key or "").strip(),
            model=str(self.model or "").strip(),
            timeout=_clamp_float(self.timeout, DEFAULT_TIMEOUT, 5.0, 180.0),
            batch_size=_clamp_int(self.batch_size, DEFAULT_BATCH_SIZE, 1, 100),
        )

    def to_dict(self) -> dict:
        clean = self.normalized()
        return {
            "enabled": clean.enabled,
            "provider": clean.provider,
            "base_url": clean.base_url,
            "api_key": clean.api_key,
            "model": clean.model,
            "timeout": clean.timeout,
            "batch_size": clean.batch_size,
        }


def default_ai_config_path() -> Path:
    return program_directory() / "data" / AI_CONFIG_FILENAME


def is_local_url(base_url: str) -> bool:
    try:
        host = (urlparse(base_url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host in ("localhost", "127.0.0.1", "::1")


def chat_completions_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if not url:
        return ""
    if url.lower().endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def anthropic_messages_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if not url:
        return ""
    lower = url.lower()
    if lower.endswith("/messages"):
        return url
    if lower.endswith("/v1"):
        return f"{url}/messages"
    return f"{url}/v1/messages"


def endpoint_url(config: AIConfig) -> str:
    clean = config.normalized()
    if clean.provider == PROVIDER_ANTHROPIC:
        return anthropic_messages_url(clean.base_url)
    return chat_completions_url(clean.base_url)


def is_configured(config: AIConfig, *, require_enabled: bool = True) -> bool:
    clean = config.normalized()
    if require_enabled and not clean.enabled:
        return False
    if not clean.base_url or not clean.model:
        return False
    parsed = urlparse(clean.base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    if not clean.api_key and (clean.provider == PROVIDER_ANTHROPIC or not is_local_url(clean.base_url)):
        return False
    return True


def load_ai_config(path: Path | str | None = None) -> AIConfig:
    target = Path(path) if path is not None else default_ai_config_path()
    if not target.is_file():
        return AIConfig()
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return AIConfig()
    if not isinstance(raw, dict):
        return AIConfig()
    base_url = str(raw.get("base_url", DEFAULT_BASE_URL))
    provider = _infer_provider(raw.get("provider"), base_url)
    return AIConfig(
        enabled=bool(raw.get("enabled", False)),
        provider=provider,
        base_url=base_url,
        api_key=str(raw.get("api_key", "")),
        model=str(raw.get("model", DEFAULT_MODEL)),
        timeout=_clamp_float(raw.get("timeout", DEFAULT_TIMEOUT), DEFAULT_TIMEOUT, 5.0, 180.0),
        batch_size=_clamp_int(raw.get("batch_size", DEFAULT_BATCH_SIZE), DEFAULT_BATCH_SIZE, 1, 100),
    ).normalized()


def save_ai_config(config: AIConfig, path: Path | str | None = None) -> Path:
    target = Path(path) if path is not None else default_ai_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(config.normalized().to_dict(), ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        try:
            os.chmod(tmp_name, 0o600)
        except OSError:
            pass
        os.replace(tmp_name, target)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return target
