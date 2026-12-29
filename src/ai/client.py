"""标准库 urllib 实现的 OpenAI 兼容 Chat Completions 客户端（零额外依赖）。"""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable
from urllib.parse import urlparse

from .config import AIConfig, chat_completions_url, is_configured, is_local_url


class AIError(RuntimeError):
    """面向用户的 AI 调用异常，不包含敏感密钥。"""


def _sanitize_secret(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def _extract_error_detail(raw_body: str, secret: str) -> str:
    detail = ""
    if raw_body:
        try:
            parsed = json.loads(raw_body)
        except json.JSONDecodeError:
            detail = raw_body.strip()
        else:
            if isinstance(parsed, dict):
                err = parsed.get("error")
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("type") or "")
                elif isinstance(err, str):
                    detail = err
                elif "message" in parsed:
                    detail = str(parsed["message"])
    detail = _sanitize_secret(detail, secret).strip()
    if len(detail) > 220:
        detail = detail[:220] + "…"
    return detail


def _extract_message_text(data: dict[str, Any]) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIError("AI 响应缺少 choices 内容。")
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in (None, "text") and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        text = "\n".join(parts).strip()
    else:
        text = ""
    if not text:
        raise AIError("AI 返回了空内容，请检查模型配置或重试。")
    return text


class AIClient:
    """轻量级 OpenAI 兼容 HTTP 客户端。"""

    def __init__(self, config: AIConfig, opener: Callable[..., Any] | None = None):
        self.config = config.normalized()
        self._opener = opener

    def _validate(self, *, require_enabled: bool) -> str:
        if require_enabled and not self.config.enabled:
            raise AIError("AI 助手尚未启用，请先在「AI 设置」中开启并保存。")
        url = chat_completions_url(self.config.base_url)
        parsed = urlparse(url)
        if not url or parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise AIError("Base URL 无效，请填写以 http:// 或 https:// 开头的 OpenAI 兼容地址。")
        if not self.config.model:
            raise AIError("请先填写模型名称（Model）。")
        if not self.config.api_key and not is_local_url(self.config.base_url):
            raise AIError("请先填写 API Key（本地 Ollama 地址可留空）。")
        if not is_configured(self.config, require_enabled=require_enabled):
            raise AIError("AI 配置不完整，请打开「AI 设置」检查。")
        return url

    def _post_json(self, url: str, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        open_fn = self._opener or urllib.request.urlopen
        try:
            with open_fn(req, timeout=self.config.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            try:
                err_body = err.read().decode("utf-8", errors="replace")
            except Exception:
                err_body = ""
            detail = _extract_error_detail(err_body, self.config.api_key)
            code = getattr(err, "code", 0)
            if code in (401, 403):
                msg = f"鉴权失败（HTTP {code}），请检查 API Key 是否有权限。"
            elif code == 404:
                msg = f"接口或模型不存在（HTTP 404），请检查 Base URL 与 Model。"
            elif code == 429:
                msg = "请求过于频繁或配额不足（HTTP 429），请稍后重试。"
            elif code >= 500:
                msg = f"AI 服务暂时异常（HTTP {code}），请稍后重试。"
            else:
                msg = f"AI 请求被拒绝（HTTP {code}）。"
            if detail:
                msg = f"{msg} 详情：{detail}"
            raise AIError(msg) from err
        except (TimeoutError, socket.timeout) as err:
            raise AIError(f"AI 请求超时（超过 {self.config.timeout:.0f} 秒），请检查网络或调大超时时间。") from err
        except urllib.error.URLError as err:
            reason = _sanitize_secret(str(getattr(err, "reason", err)), self.config.api_key)
            if isinstance(getattr(err, "reason", None), (TimeoutError, socket.timeout)):
                raise AIError(f"AI 请求超时（超过 {self.config.timeout:.0f} 秒），请检查网络或调大超时时间。") from err
            hint = "请确认本地 Ollama 服务已启动。" if is_local_url(self.config.base_url) else "请检查网络连接或 Base URL。"
            raise AIError(f"无法连接 AI 服务：{reason}。{hint}") from err
        except OSError as err:
            raise AIError(f"网络请求失败：{_sanitize_secret(str(err), self.config.api_key)}") from err

        try:
            text = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
            parsed = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise AIError("AI 服务返回的不是合法 JSON 响应，请检查 Base URL 是否兼容 OpenAI 接口。") from err
        if not isinstance(parsed, dict):
            raise AIError("AI 响应格式异常，期望 JSON 对象。")
        return parsed

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        json_mode: bool = False,
        max_tokens: int | None = None,
        require_enabled: bool = True,
    ) -> str:
        url = self._validate(require_enabled=require_enabled)
        payload: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            data = self._post_json(url, payload)
        except AIError as err:
            lower = str(err).lower()
            if json_mode and "http 400" in lower and ("response_format" in lower or "json_object" in lower or "format" in lower):
                payload.pop("response_format", None)
                data = self._post_json(url, payload)
            else:
                raise
        return _extract_message_text(data)

    def test_connection(self) -> str:
        start = time.monotonic()
        reply = self.chat(
            [
                {"role": "system", "content": "You are a connectivity check endpoint. Reply briefly with OK."},
                {"role": "user", "content": "OK"},
            ],
            temperature=0.0,
            max_tokens=16,
            require_enabled=False,
        )
        elapsed_ms = int((time.monotonic() - start) * 1000)
        snippet = reply.replace("\n", " ").strip()[:40]
        return f"连接成功（{elapsed_ms} ms，模型：{self.config.model}，回复：{snippet}）"
