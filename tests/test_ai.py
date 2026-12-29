"""AI 助手模块与界面集成单元测试（全部使用 Mock HTTP 响应，无真实网络请求）。"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
from datetime import date, datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from src.ai import (
    AI_PRESETS,
    PROVIDER_ANTHROPIC,
    PROVIDER_OPENAI,
    AIClient,
    AIConfig,
    AIError,
    AISuggestion,
    analyze_period,
    anthropic_messages_url,
    build_monthly_summary_payload,
    build_rule_from_suggestion,
    chat_completions_url,
    chunk_transactions,
    classify_unmatched,
    endpoint_url,
    filter_unmatched_expenses,
    is_configured,
    is_local_url,
    load_ai_config,
    parse_classification_response,
    promote_suggestion_to_rule,
    save_ai_config,
)
from src.models import (
    DIRECTION_EXPENSE,
    DIRECTION_INCOME,
    DIRECTION_NEUTRAL,
    PLATFORM_ALIPAY,
    PLATFORM_WECHAT,
    Transaction,
    unique_key,
)
from src.rules.engine import RuleEngine
from src.rules.schema import default_config
from src.ui.ai_dialog import AIAnalysisDialog, AISettingsDialog
from src.ui.import_preview import ImportPreview, _BASE_COL_COUNT
from src.ui.main_window import MainWindow


class _FakeResponse:
    def __init__(self, payload: dict | str):
        self._bytes = (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if isinstance(payload, dict)
            else payload.encode("utf-8")
        )

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args) -> None:
        return None


def _make_txn(
    txn_id: str,
    *,
    when: datetime = datetime(2026, 11, 10, 12, 0, 0),
    amount: float = 35.0,
    direction: str = DIRECTION_EXPENSE,
    counterparty: str = "测试商家",
    goods: str = "商品",
    txn_type: str = "商户消费",
    original_category: str = "",
    payment_method: str = "工商银行储蓄卡(6222)",
    platform: str = PLATFORM_WECHAT,
    merchant_id: str = "M99887766",
    manual_category: str | None = None,
) -> Transaction:
    return Transaction(
        time=when,
        amount=amount,
        direction=direction,
        counterparty=counterparty,
        goods=goods,
        txn_type=txn_type,
        platform=platform,
        original_category=original_category,
        payment_method=payment_method,
        status="支付成功",
        txn_id=txn_id,
        merchant_id=merchant_id,
        manual_category=manual_category,
    )


class AIConfigAndClientTests(unittest.TestCase):
    def test_url_normalization_and_local_detection(self) -> None:
        self.assertEqual(chat_completions_url("https://api.openai.com/v1"), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(chat_completions_url("https://api.deepseek.com/v1/"), "https://api.deepseek.com/v1/chat/completions")
        self.assertEqual(
            chat_completions_url("https://example.com/custom/chat/completions"),
            "https://example.com/custom/chat/completions",
        )
        self.assertEqual(chat_completions_url(""), "")
        self.assertTrue(is_local_url("http://localhost:11434/v1"))
        self.assertTrue(is_local_url("http://127.0.0.1:11434/v1"))
        self.assertFalse(is_local_url("https://api.openai.com/v1"))

    def test_config_roundtrip_clamping_and_secret_repr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ai_config.json"
            secret = "sk-super-secret-value-123"
            cfg = AIConfig(
                enabled=True,
                base_url="https://api.deepseek.com/v1",
                api_key=secret,
                model="deepseek-chat",
                timeout=999.0,
                batch_size=500,
            )
            self.assertNotIn(secret, repr(cfg))
            save_ai_config(cfg, path)
            loaded = load_ai_config(path)
            self.assertTrue(loaded.enabled)
            self.assertEqual(loaded.api_key, secret)
            self.assertEqual(loaded.timeout, 180.0)
            self.assertEqual(loaded.batch_size, 100)

            path.write_text("{corrupt json", encoding="utf-8")
            fallback = load_ai_config(path)
            self.assertFalse(fallback.enabled)

    def test_is_configured_rules(self) -> None:
        remote_no_key = AIConfig(enabled=True, base_url="https://api.openai.com/v1", api_key="", model="gpt-4o-mini")
        self.assertFalse(is_configured(remote_no_key))
        local_no_key = AIConfig(enabled=True, base_url="http://localhost:11434/v1", api_key="", model="qwen2.5:7b")
        self.assertTrue(is_configured(local_no_key))
        disabled = AIConfig(enabled=False, base_url="http://localhost:11434/v1", api_key="", model="qwen2.5:7b")
        self.assertFalse(is_configured(disabled, require_enabled=True))
        self.assertTrue(is_configured(disabled, require_enabled=False))

    def test_client_posts_openai_payload_and_sanitizes_errors(self) -> None:
        captured: list[tuple[str, dict, dict]] = []

        def fake_opener(req, timeout=30):
            captured.append((req.full_url, dict(req.headers), json.loads(req.data.decode("utf-8"))))
            return _FakeResponse({"choices": [{"message": {"content": [{"type": "text", "text": "OK"}]}}]})

        cfg = AIConfig(enabled=True, base_url="https://api.example.com/v1/", api_key="sk-test-secret", model="demo-m")
        client = AIClient(cfg, opener=fake_opener)
        msg = client.test_connection()
        self.assertIn("连接成功", msg)
        self.assertEqual(captured[0][0], "https://api.example.com/v1/chat/completions")
        self.assertEqual(captured[0][1].get("Authorization"), "Bearer sk-test-secret")
        self.assertEqual(captured[0][2]["model"], "demo-m")

        # HTTP 400 response_format fallback retry
        calls = []

        def fallback_opener(req, timeout=30):
            body = json.loads(req.data.decode("utf-8"))
            calls.append(body)
            if "response_format" in body:
                err_payload = json.dumps({"error": {"message": "unsupported response_format"}}).encode("utf-8")
                raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(err_payload))
            return _FakeResponse({"choices": [{"message": {"content": '{"items":[]}'}}]})

        reply = AIClient(cfg, opener=fallback_opener).chat([{"role": "user", "content": "hi"}], json_mode=True)
        self.assertEqual(reply, '{"items":[]}')
        self.assertEqual(len(calls), 2)
        self.assertNotIn("response_format", calls[1])

        # HTTP 401 error never leaks api key
        def auth_fail_opener(req, timeout=30):
            err_payload = json.dumps({"error": {"message": "Invalid key sk-test-secret"}}).encode("utf-8")
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(err_payload))

        with self.assertRaises(AIError) as ctx:
            AIClient(cfg, opener=auth_fail_opener).chat([{"role": "user", "content": "hi"}])
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn("sk-test-secret", str(ctx.exception))

        # Offline / URLError graceful failure
        def offline_opener(req, timeout=30):
            raise urllib.error.URLError("connection refused")

        with self.assertRaises(AIError) as ctx2:
            AIClient(cfg, opener=offline_opener).chat([{"role": "user", "content": "hi"}])
        self.assertIn("无法连接", str(ctx2.exception))

        # Ollama omits Authorization header when api_key empty
        local_headers: dict = {}

        def local_opener(req, timeout=30):
            local_headers.update(req.headers)
            return _FakeResponse({"choices": [{"message": {"content": "hello"}}]})

        local_cfg = AIConfig(enabled=True, base_url="http://localhost:11434/v1", api_key="", model="qwen2.5:7b")
        self.assertEqual(AIClient(local_cfg, opener=local_opener).chat([{"role": "user", "content": "hi"}]), "hello")
        self.assertNotIn("Authorization", local_headers)

    def test_anthropic_url_inference_headers_payload_and_response(self) -> None:
        self.assertEqual(anthropic_messages_url("https://api.anthropic.com"), "https://api.anthropic.com/v1/messages")
        self.assertEqual(anthropic_messages_url("https://api.anthropic.com/v1/"), "https://api.anthropic.com/v1/messages")
        self.assertEqual(
            anthropic_messages_url("https://gateway.example.com/v1/messages"),
            "https://gateway.example.com/v1/messages",
        )
        self.assertEqual(anthropic_messages_url(""), "")

        # Backward-compat loading infers anthropic from api.anthropic.com
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ai_config.json"
            path.write_text(
                json.dumps({"enabled": True, "base_url": "https://api.anthropic.com", "api_key": "sk-ant-demo", "model": "claude-sonnet-4-5"}),
                encoding="utf-8",
            )
            loaded = load_ai_config(path)
            self.assertEqual(loaded.provider, PROVIDER_ANTHROPIC)
            self.assertEqual(endpoint_url(loaded), "https://api.anthropic.com/v1/messages")

        # Anthropic requires API key even on localhost
        local_ant = AIConfig(enabled=True, provider=PROVIDER_ANTHROPIC, base_url="http://localhost:8080", api_key="", model="claude")
        self.assertFalse(is_configured(local_ant))

        captured: list[tuple[str, dict, dict]] = []

        def ant_opener(req, timeout=30):
            captured.append((req.full_url, {k.lower(): v for k, v in req.headers.items()}, json.loads(req.data.decode("utf-8"))))
            return _FakeResponse({
                "content": [
                    {"type": "text", "text": "好的，结果如下："},
                    {"type": "text", "text": '```json\n{"items":[{"id":0,"category":"吃喝","confidence":0.9,"reason":"外卖"}]}\n```'},
                ]
            })

        ant_cfg = AIConfig(
            enabled=True,
            provider=PROVIDER_ANTHROPIC,
            base_url="https://api.anthropic.com",
            api_key="sk-ant-secret-999",
            model="claude-sonnet-4-5",
        )
        reply = AIClient(ant_cfg, opener=ant_opener).chat(
            [
                {"role": "system", "content": "System rule A"},
                {"role": "system", "content": "System rule B"},
                {"role": "user", "content": "classify"},
            ],
            temperature=0.1,
            json_mode=True,
        )
        url, headers, body = captured[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers.get("x-api-key"), "sk-ant-secret-999")
        self.assertEqual(headers.get("anthropic-version"), "2023-06-01")
        self.assertNotIn("authorization", headers)
        self.assertEqual(body["system"], "System rule A\n\nSystem rule B")
        self.assertEqual(body["messages"], [{"role": "user", "content": "classify"}])
        self.assertNotIn("response_format", body)
        self.assertEqual(body["max_tokens"], 4096)

        parsed = parse_classification_response(reply, ["吃喝", "购物"], {0})
        self.assertEqual(parsed[0].category, "吃喝")
        self.assertEqual(parsed[0].confidence, 0.9)

        # HTTP 401 masks Anthropic secret
        def ant_auth_err(req, timeout=30):
            err_payload = json.dumps({"error": {"type": "authentication_error", "message": "bad key sk-ant-secret-999"}}).encode("utf-8")
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(err_payload))

        with self.assertRaises(AIError) as ctx:
            AIClient(ant_cfg, opener=ant_auth_err).chat([{"role": "user", "content": "hi"}])
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn("sk-ant-secret-999", str(ctx.exception))

        # Empty text blocks raise AIError
        def ant_empty(req, timeout=30):
            return _FakeResponse({"content": [{"type": "thinking", "thinking": "hmm"}]})

        with self.assertRaises(AIError):
            AIClient(ant_cfg, opener=ant_empty).chat([{"role": "user", "content": "hi"}])


class AIClassifierAndPromotionTests(unittest.TestCase):
    def test_filter_only_unmatched_expenses(self) -> None:
        cfg = default_config()
        cfg["rules"] = [
            {"name": "瑞幸", "enabled": True, "priority": 100, "match_field": "counterparty", "match_mode": "contains", "keyword": "瑞幸", "category": "吃喝"},
        ]
        cfg["type_mapping"] = {"红包": "人际往来"}
        cfg["platform_category_mapping"] = {"交通出行": "交通"}
        engine = RuleEngine(cfg)

        t_rule = _make_txn("1", counterparty="瑞幸咖啡")
        t_manual = _make_txn("2", counterparty="神秘小店", manual_category="购物")
        t_type = _make_txn("3", counterparty="好友", txn_type="红包")
        t_plat = _make_txn("4", counterparty="滴滴", platform=PLATFORM_ALIPAY, original_category="交通出行")
        t_income = _make_txn("5", counterparty="工资", direction=DIRECTION_INCOME)
        t_neutral = _make_txn("6", counterparty="提现", direction=DIRECTION_NEUTRAL)
        t_unmatched = _make_txn("7", counterparty="未知便利店", goods="饭团")

        txns = [t_rule, t_manual, t_type, t_plat, t_income, t_neutral, t_unmatched]
        engine.classify_all(txns)
        filtered = filter_unmatched_expenses(txns, engine)
        self.assertEqual([t.txn_id for t in filtered], ["7"])

    def test_parse_classification_response_strict_validation(self) -> None:
        raw = """```json
        {"items": [
          {"id": 0, "category": "吃喝", "confidence": 1.5, "reason": "便利店早餐", "keyword": "便利店"},
          {"id": 1, "category": "不存在的分类", "confidence": 0.9, "reason": "幻觉分类"},
          {"id": true, "category": "购物", "confidence": 0.9, "reason": "布尔id"},
          {"id": 99, "category": "购物", "confidence": 0.9, "reason": "越界id"},
          {"id": 2, "category": "交通", "confidence": -0.2, "reason": "地铁"}
        ]}
        ```"""
        parsed = parse_classification_response(raw, ["吃喝", "购物", "交通"], {0, 1, 2})
        self.assertEqual(set(parsed.keys()), {0, 2})
        self.assertEqual(parsed[0].confidence, 1.0)
        self.assertEqual(parsed[0].suggested_keyword, "便利店")
        self.assertEqual(parsed[2].confidence, 0.0)

        with self.assertRaises(AIError):
            parse_classification_response("not json at all", ["吃喝"], {0})
        with self.assertRaises(AIError):
            parse_classification_response('{"foo": 1}', ["吃喝"], {0})

    def test_classify_unmatched_chunks_anonymizes_and_handles_partial_failure(self) -> None:
        cfg = default_config()
        engine = RuleEngine(cfg)
        txns = [
            _make_txn("TXN_SECRET_1", counterparty="全家便利店", goods="早餐", merchant_id="MER_SECRET_1", payment_method="招行(8899)"),
            _make_txn("TXN_SECRET_2", counterparty="星巴克", goods="拿铁", merchant_id="MER_SECRET_2", payment_method="工行(1234)"),
            _make_txn("TXN_SECRET_3", counterparty="地铁卡", goods="充值", merchant_id="MER_SECRET_3", payment_method="零钱"),
        ]
        engine.classify_all(txns)
        self.assertEqual(len(chunk_transactions(txns, 2)), 2)

        sent_bodies: list[str] = []

        def opener(req, timeout=30):
            body = json.loads(req.data.decode("utf-8"))
            user_text = body["messages"][1]["content"]
            sent_bodies.append(user_text)
            if len(sent_bodies) == 1:
                reply = {"items": [
                    {"id": 0, "category": "吃喝", "confidence": 0.9, "reason": "便利店食品", "keyword": "全家"},
                    {"id": 1, "category": "吃喝", "confidence": 0.95, "reason": "咖啡饮品", "keyword": "星巴克"},
                ]}
                return _FakeResponse({"choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}]})
            err_payload = json.dumps({"error": {"message": "rate limit"}}).encode("utf-8")
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(err_payload))

        ai_cfg = AIConfig(enabled=True, base_url="https://api.example.com/v1", api_key="k", model="m", batch_size=2)
        suggestions, warnings = classify_unmatched(txns, engine, AIClient(ai_cfg, opener=opener))
        self.assertEqual(len(sent_bodies), 2)
        joined_sent = "\n".join(sent_bodies)
        for secret in ("TXN_SECRET", "MER_SECRET", "8899", "1234", "payment_method"):
            self.assertNotIn(secret, joined_sent)
        self.assertEqual(len(suggestions), 2)
        self.assertEqual(suggestions[unique_key(txns[0])].category, "吃喝")
        self.assertEqual(len(warnings), 1)
        self.assertIn("429", warnings[0])

    def test_promote_suggestion_to_rule_persists_and_hits_future_import(self) -> None:
        cfg = default_config()
        txn = _make_txn("P1", counterparty="全家便利店(人民路店)", goods="三明治")
        sug = AISuggestion(category="吃喝", confidence=0.92, reason="便利店餐饮", suggested_keyword="全家便利店")

        rule, created = promote_suggestion_to_rule(cfg, txn, "吃喝", sug)
        self.assertTrue(created)
        self.assertEqual(rule["match_field"], "counterparty")
        self.assertEqual(rule["keyword"], "全家便利店")

        # Duplicate promotion is idempotent
        _, created_again = promote_suggestion_to_rule(cfg, txn, "吃喝", sug)
        self.assertFalse(created_again)

        # Future transaction hits local rule with zero AI calls
        future = _make_txn("P2", counterparty="全家便利店(南京路店)", goods="咖啡")
        engine = RuleEngine(cfg)
        engine.classify_all([future])
        self.assertEqual(future.category, "吃喝")
        self.assertEqual(filter_unmatched_expenses([future], engine), [])

        # Fallback to goods when counterparty empty
        no_merchant = _make_txn("P3", counterparty="", goods="滴滴快车行程")
        rule2, exists2 = build_rule_from_suggestion(no_merchant, "交通", cfg["rules"], AISuggestion("交通", 0.8, "打车", "不存在的词"))
        self.assertFalse(exists2)
        self.assertEqual(rule2["match_field"], "goods")
        self.assertEqual(rule2["keyword"], "滴滴快车行程")


class AIAnalyzerTests(unittest.TestCase):
    def test_monthly_summary_payload_aggregates_and_strips_pii(self) -> None:
        cfg = default_config()
        engine = RuleEngine(cfg)
        txns = [
            # Previous month (Oct 2026)
            _make_txn("O1", when=datetime(2026, 10, 5, 10, 0), amount=30.0, counterparty="云音乐会员", goods="包月", payment_method="建行(4321)"),
            _make_txn("O2", when=datetime(2026, 10, 8, 12, 0), amount=100.0, counterparty="超市", goods="食材"),
            _make_txn("O3", when=datetime(2026, 10, 12, 12, 0), amount=3000.0, direction=DIRECTION_INCOME, counterparty="公司发薪"),
            # Target month (Nov 2026)
            _make_txn("N1", when=datetime(2026, 11, 5, 10, 0), amount=32.0, counterparty="云音乐会员", goods="包月", payment_method="建行(4321)"),
            _make_txn("N2", when=datetime(2026, 11, 9, 12, 0), amount=450.0, counterparty="超市", goods="大采购"),
            _make_txn("N3", when=datetime(2026, 11, 10, 9, 0), amount=20.0, counterparty="早餐铺", goods="包子"),
            _make_txn("N4", when=datetime(2026, 11, 11, 9, 0), amount=22.0, counterparty="早餐铺", goods="豆浆"),
            _make_txn("N5", when=datetime(2026, 11, 12, 9, 0), amount=19.0, counterparty="早餐铺", goods="油条"),
            _make_txn("SENSITIVE_ORDER_ID", when=datetime(2026, 11, 15, 14, 0), amount=880.0, counterparty="商户13812345678 尾号9988", goods="家电"),
        ]
        # Assign categories directly for aggregation test
        for t in txns:
            if t.counterparty == "云音乐会员":
                t.category = "娱乐"
            elif t.counterparty == "超市":
                t.category = "购物"
            elif t.counterparty == "早餐铺":
                t.category = "吃喝"
            elif "商户" in t.counterparty:
                t.category = "数码电器"

        payload = build_monthly_summary_payload(txns, period=(date(2026, 11, 1), date(2026, 11, 30)))
        self.assertEqual(payload["period_label"], "2026-11")
        self.assertEqual(payload["previous_period_label"], "2026-10")
        self.assertEqual(payload["totals"]["expense"], 1423.0)
        self.assertEqual(payload["mom_deltas"]["prev_expense"], 130.0)
        self.assertEqual(payload["mom_deltas"]["expense_delta"], 1293.0)

        # Recurring subscription detects 云音乐会员 (2 months, ~6.5% spread), excludes daily 早餐铺 (3 txns in Nov)
        rec_names = [r["merchant"] for r in payload["recurring_subscriptions"]]
        self.assertIn("云音乐会员", rec_names)
        self.assertNotIn("早餐铺", rec_names)

        # Anomalies flag large expense (880) and category spike (购物 +350, 数码电器 +880)
        large_amounts = [item["amount"] for item in payload["anomalies"]["large_expenses"]]
        self.assertIn(880.0, large_amounts)
        spike_cats = [item["category"] for item in payload["anomalies"]["category_spikes"]]
        self.assertIn("购物", spike_cats)

        # Verify strict PII scrubbing
        serialized = json.dumps(payload, ensure_ascii=False)
        for leak in ("13812345678", "9988", "4321", "SENSITIVE_ORDER_ID", "M99887766", "payment_method"):
            self.assertNotIn(leak, serialized)

        # Analyze period with mocked HTTP client
        def opener(req, timeout=30):
            return _FakeResponse({"choices": [{"message": {"content": "## 本月概览\n支出 **¥1423.00**"}}]})

        report, out_payload = analyze_period(
            txns,
            AIClient(AIConfig(enabled=True, base_url="http://localhost:11434/v1", model="qwen"), opener=opener),
            period=(date(2026, 11, 1), date(2026, 11, 30)),
        )
        self.assertIn("1423.00", report)
        self.assertEqual(out_payload["period_label"], "2026-11")


class AIUIIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_settings_and_analysis_dialogs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "ai_config.json"
            dlg = AISettingsDialog(cfg_path)
            preset_names = [label for label, *_ in AI_PRESETS]
            for expected in ("Claude (Anthropic)", "OpenAI", "DeepSeek", "Gemini (Google)", "OpenRouter", "通义千问 (Qwen)", "Ollama (本地免 Key)", "自定义 (OpenAI 兼容)"):
                self.assertIn(expected, preset_names)

            # Switching to Claude preset fills native Anthropic protocol, base URL, and model
            claude_idx = dlg.preset_combo.findText("Claude (Anthropic)")
            dlg.preset_combo.setCurrentIndex(claude_idx)
            self.assertEqual(dlg.provider_combo.currentData(), PROVIDER_ANTHROPIC)
            self.assertEqual(dlg.base_url_edit.text(), "https://api.anthropic.com")
            self.assertIn("claude", dlg.model_edit.text().lower())
            self.assertIn("sk-ant-", dlg.api_key_edit.placeholderText())

            # Switching to DeepSeek preset switches back to OpenAI-compatible protocol
            ds_idx = dlg.preset_combo.findText("DeepSeek")
            dlg.preset_combo.setCurrentIndex(ds_idx)
            self.assertEqual(dlg.provider_combo.currentData(), PROVIDER_OPENAI)
            self.assertEqual(dlg.base_url_edit.text(), "https://api.deepseek.com/v1")

            dlg.enabled_check.setChecked(True)
            dlg.api_key_edit.setText("sk-ui-test")
            dlg.model_edit.setText("deepseek-chat")
            dlg._save()
            saved = load_ai_config(cfg_path)
            self.assertTrue(saved.enabled)
            self.assertEqual(saved.provider, PROVIDER_OPENAI)
            self.assertEqual(saved.model, "deepseek-chat")
            self.assertEqual(saved.api_key, "sk-ui-test")

            analysis_dlg = AIAnalysisDialog("# 报告标题\n\n一切正常。", {"period_label": "2026-11", "totals": {"expense": 100}})
            self.assertFalse(analysis_dlg.payload_view.isVisible())
            analysis_dlg.toggle_payload_btn.setChecked(True)
            self.assertIn("2026-11", analysis_dlg.payload_view.toPlainText())
            analysis_dlg.close()

    def test_import_preview_ai_flow_and_rule_promotion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "ai_config.json"
            cfg = default_config()
            cfg["rules"] = [
                {"name": "瑞幸", "enabled": True, "priority": 100, "match_field": "counterparty", "match_mode": "contains", "keyword": "瑞幸", "category": "吃喝"},
            ]
            t_matched = _make_txn("M1", counterparty="瑞幸咖啡", goods="拿铁")
            t_manual = _make_txn("M2", counterparty="神秘书店", goods="书籍", manual_category="教育培训")
            t_unmatched = _make_txn("M3", counterparty="盒马鲜生", goods="水果")
            rows = [t_matched, t_manual, t_unmatched]
            keys = {unique_key(t) for t in rows}

            preview = ImportPreview(rows, keys, cfg, ["测试导入"], ai_config_path=cfg_path)
            # Unconfigured AI degrades gracefully without blocking
            preview._run_ai_classify()
            self.assertFalse(preview.ai_status.isHidden())
            self.assertIn("AI 设置", preview.ai_status.text())

            # Simulated AI suggestions arrive
            suggestions = {
                unique_key(t_unmatched): AISuggestion("吃喝", 0.91, "生鲜超市采购", "盒马鲜生"),
                unique_key(t_matched): AISuggestion("购物", 0.99, "不应覆盖规则", "瑞幸"),
                unique_key(t_manual): AISuggestion("娱乐", 0.99, "不应覆盖手动", "书店"),
            }
            preview._on_ai_classify_ok((suggestions, []))
            self.assertFalse(preview.table.isColumnHidden(_BASE_COL_COUNT))
            self.assertEqual(preview.model.data(preview.model.index(2, _BASE_COL_COUNT), Qt.DisplayRole), "吃喝")
            self.assertEqual(preview.model.data(preview.model.index(2, _BASE_COL_COUNT + 1), Qt.DisplayRole), "高 91%")

            # High-confidence apply never overwrites rule matches or manual edits
            preview._apply_high_confidence_suggestions(0.75)
            self.assertEqual(t_matched.category, "吃喝")
            self.assertIsNone(t_matched.manual_category)
            self.assertEqual(t_manual.manual_category, "教育培训")
            self.assertEqual(t_unmatched.manual_category, "吃喝")

            # Promote unmatched row to persistent local rule
            t_unmatched.manual_category = None
            t_unmatched.category = ""
            preview.ai_suggestions[unique_key(t_unmatched)] = AISuggestion("吃喝", 0.91, "生鲜超市采购", "盒马鲜生")
            rule, created = preview.promote_row_to_rule(t_unmatched)
            self.assertTrue(created)
            self.assertEqual(rule["keyword"], "盒马鲜生")
            self.assertEqual(t_unmatched.category, "吃喝")
            self.assertEqual(filter_unmatched_expenses(preview.transactions, preview.engine), [])
            self.assertIn("未匹配支出 0 笔", preview.unmatched_label.text())
            self.assertEqual(preview.rules.table.rowCount(), 2)
            preview.close()

    def test_main_window_ai_wiring_and_stats_unconfigured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ui.sqlite3"
            win = MainWindow(database_path=db_path)
            self.assertEqual(win.ai_config_path, db_path.resolve().with_name("ai_config.json"))
            self.assertTrue(hasattr(win, "btn_ai_settings"))
            win.stats_page.refresh([_make_txn("S1", counterparty="便利店")])
            win.stats_page._run_ai_analysis()
            self.assertFalse(win.stats_page.ai_status.isHidden())
            self.assertIn("AI 设置", win.stats_page.ai_status.text())
            # Teardown cleanly detaches any active worker
            from src.ui.ai_dialog import AIWorker
            import time
            worker = AIWorker(lambda: time.sleep(0.05) or "done")
            win.stats_page._ai_worker = worker
            worker.start()
            win.close()
            self.assertIsNone(win.stats_page._ai_worker)
            worker.wait(500)


if __name__ == "__main__":
    unittest.main()
