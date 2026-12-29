"""AI 助手相关对话框与后台请求线程。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTextBrowser,
    QVBoxLayout,
)

from ..ai import (
    AI_PRESETS,
    PROVIDER_ANTHROPIC,
    PROVIDER_LABELS,
    AIClient,
    AIConfig,
    AIError,
    default_ai_config_path,
    is_local_url,
    load_ai_config,
    save_ai_config,
)
from .theme import COLOR_GREEN, COLOR_RED, COLOR_TEXT_DIM

_ACTIVE_WORKERS: set[AIWorker] = set()


class AIWorker(QThread):
    """在后台线程执行 AI 网络请求，避免阻塞桌面界面。"""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, task: Callable[[], object]):
        super().__init__(None)
        self._task = task
        self._detached = False
        _ACTIVE_WORKERS.add(self)
        self.finished.connect(self._cleanup)

    def _cleanup(self) -> None:
        _ACTIVE_WORKERS.discard(self)
        self.deleteLater()

    def detach(self) -> None:
        self._detached = True

    def run(self) -> None:
        try:
            result = self._task()
        except AIError as err:
            if not self._detached:
                self.failed.emit(str(err))
        except Exception as err:  # noqa: BLE001
            if not self._detached:
                self.failed.emit(f"AI 请求异常：{err}")
        else:
            if not self._detached:
                self.succeeded.emit(result)


def detach_worker(worker: AIWorker | None, wait_ms: int = 200) -> None:
    """窗口关闭时安全标记忽略回调并短时间等待，避免销毁运行中的 QThread 崩溃。"""
    if worker is None:
        return
    worker.detach()
    try:
        if worker.isRunning():
            worker.wait(wait_ms)
    except RuntimeError:
        pass


class AISettingsDialog(QDialog):
    """多协议 AI 助手配置与连接测试对话框（OpenAI 兼容 + Anthropic 原生）。"""

    def __init__(self, config_path: Path | str | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 助手设置（可选）")
        self.setMinimumWidth(540)
        self.config_path = Path(config_path) if config_path is not None else default_ai_config_path()
        self._config = load_ai_config(self.config_path)
        self._worker: AIWorker | None = None
        self._build_ui()
        self._load_into_form(self._config)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(12)

        intro = QLabel(
            "直接支持 Claude (Anthropic 原生)、OpenAI、DeepSeek、Gemini、OpenRouter、通义千问及本地 Ollama。\n"
            "仅在点击「AI 归类未匹配项」或「生成本月分析」时调用，不会替代本地规则引擎。"
        )
        intro.setObjectName("hint")
        intro.setWordWrap(True)
        root.addWidget(intro)

        form = QFormLayout()
        form.setSpacing(10)

        self.enabled_check = QCheckBox("启用 AI 助手")
        form.addRow("", self.enabled_check)

        self.preset_combo = QComboBox()
        for label, provider, base_url, model in AI_PRESETS:
            self.preset_combo.addItem(label, (provider, base_url, model))
        self.preset_combo.currentIndexChanged.connect(self._apply_preset)
        form.addRow("快捷预设", self.preset_combo)

        self.provider_combo = QComboBox()
        for label, value in PROVIDER_LABELS:
            self.provider_combo.addItem(label, value)
        self.provider_combo.currentIndexChanged.connect(self._update_placeholders)
        form.addRow("接口协议", self.provider_combo)

        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("例如：https://api.anthropic.com 或 https://api.openai.com/v1")
        self.base_url_edit.textChanged.connect(self._update_placeholders)
        form.addRow("Base URL", self.base_url_edit)

        key_row = QHBoxLayout()
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.toggle_key_btn = QPushButton("显示")
        self.toggle_key_btn.setCheckable(True)
        self.toggle_key_btn.toggled.connect(
            lambda checked: (
                self.api_key_edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password),
                self.toggle_key_btn.setText("隐藏" if checked else "显示"),
            )
        )
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(self.toggle_key_btn)
        form.addRow("API Key", key_row)

        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("可按服务商填写任意模型名，如 claude-sonnet-4-5 / gpt-4o-mini / deepseek-chat")
        form.addRow("Model", self.model_edit)

        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(5.0, 180.0)
        self.timeout_spin.setSingleStep(5.0)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("超时时间", self.timeout_spin)

        self.batch_spin = QSpinBox()
        self.batch_spin.setRange(1, 100)
        self.batch_spin.setSuffix(" 笔/批")
        self.batch_spin.setToolTip("归类未匹配项时每批发送的最大交易笔数，用于控制 Token 与单次耗时")
        form.addRow("每批条数", self.batch_spin)

        root.addLayout(form)

        privacy = QLabel(
            f"隐私与费用说明：配置保存在 {self.config_path}（与规则文件分离，不随规则导出且已在 .gitignore 忽略）。"
            "请求不会携带银行卡号、交易单号或账号信息。"
        )
        privacy.setObjectName("hint")
        privacy.setWordWrap(True)
        root.addWidget(privacy)

        test_row = QHBoxLayout()
        self.test_btn = QPushButton("测试连接")
        self.test_btn.clicked.connect(self._test_connection)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.status_label, 1)
        root.addLayout(test_row)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText("保存设置")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _update_placeholders(self) -> None:
        provider = self.provider_combo.currentData()
        base_url = self.base_url_edit.text().strip()
        if provider == PROVIDER_ANTHROPIC:
            self.api_key_edit.setPlaceholderText("sk-ant-...（仅保存在本地 data/ai_config.json）")
        elif is_local_url(base_url):
            self.api_key_edit.setPlaceholderText("本地 Ollama 可留空")
        else:
            self.api_key_edit.setPlaceholderText("sk-...（仅保存在本地 data/ai_config.json）")

    def _load_into_form(self, cfg: AIConfig) -> None:
        self.enabled_check.setChecked(cfg.enabled)
        p_idx = max(0, self.provider_combo.findData(cfg.provider))
        self.provider_combo.blockSignals(True)
        self.provider_combo.setCurrentIndex(p_idx)
        self.provider_combo.blockSignals(False)
        self.base_url_edit.setText(cfg.base_url)
        self.api_key_edit.setText(cfg.api_key)
        self.model_edit.setText(cfg.model)
        self.timeout_spin.setValue(cfg.timeout)
        self.batch_spin.setValue(cfg.batch_size)

        matched_idx = len(AI_PRESETS) - 1
        norm_url = cfg.base_url.rstrip("/")
        for idx, (_, preset_provider, preset_url, _) in enumerate(AI_PRESETS):
            if preset_url and preset_url.rstrip("/") == norm_url and preset_provider == cfg.provider:
                matched_idx = idx
                break
        self.preset_combo.blockSignals(True)
        self.preset_combo.setCurrentIndex(matched_idx)
        self.preset_combo.blockSignals(False)
        self._update_placeholders()

    def _apply_preset(self, index: int) -> None:
        data = self.preset_combo.itemData(index)
        if not data:
            return
        provider, base_url, model = data
        p_idx = self.provider_combo.findData(provider)
        if p_idx >= 0:
            self.provider_combo.setCurrentIndex(p_idx)
        if base_url:
            self.base_url_edit.setText(base_url)
        if model:
            self.model_edit.setText(model)
        self._update_placeholders()

    def current_config(self) -> AIConfig:
        return AIConfig(
            enabled=self.enabled_check.isChecked(),
            provider=str(self.provider_combo.currentData() or "openai"),
            base_url=self.base_url_edit.text(),
            api_key=self.api_key_edit.text(),
            model=self.model_edit.text(),
            timeout=self.timeout_spin.value(),
            batch_size=self.batch_spin.value(),
        ).normalized()

    def _set_status(self, text: str, color: str = COLOR_TEXT_DIM) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet(f"color: {color}; font-size: 12px;")

    def _test_connection(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        cfg = self.current_config()
        self.test_btn.setEnabled(False)
        self._set_status("正在测试连接…", COLOR_TEXT_DIM)
        client = AIClient(cfg)
        worker = AIWorker(client.test_connection)
        worker.succeeded.connect(self._on_test_ok)
        worker.failed.connect(self._on_test_err)
        worker.finished.connect(self._on_test_done)
        self._worker = worker
        worker.start()

    def _on_test_ok(self, msg: object) -> None:
        self._set_status(str(msg), COLOR_GREEN)

    def _on_test_err(self, err: str) -> None:
        self._set_status(err, COLOR_RED)

    def _on_test_done(self) -> None:
        self._worker = None
        self.test_btn.setEnabled(True)

    def _save(self) -> None:
        cfg = self.current_config()
        try:
            save_ai_config(cfg, self.config_path)
        except OSError as err:
            self._set_status(f"保存失败：{err}", COLOR_RED)
            return
        self._config = cfg
        self.accept()

    def done(self, result: int) -> None:
        detach_worker(self._worker)
        self._worker = None
        super().done(result)


class AIAnalysisDialog(QDialog):
    """展示月度 AI 消费分析报告及脱敏聚合摘要（方便透明核对）。"""

    def __init__(self, report_markdown: str, payload: dict, parent=None):
        super().__init__(parent)
        self.report_markdown = report_markdown
        self.payload = payload
        period_label = payload.get("period_label", "")
        self.setWindowTitle(f"AI 消费分析 · {period_label}" if period_label else "AI 消费分析")
        self.resize(760, 620)
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(12)

        head = QHBoxLayout()
        period_label = self.payload.get("period_label", "当前周期")
        prev_label = self.payload.get("previous_period_label", "")
        subtitle = f"分析周期：{period_label}"
        if prev_label:
            subtitle += f"（对比上期：{prev_label}）"
        title = QLabel(subtitle)
        title.setObjectName("sectionTitle")
        head.addWidget(title)
        head.addStretch()
        badge = QLabel("仅使用脱敏聚合统计生成")
        badge.setObjectName("hint")
        head.addWidget(badge)
        root.addLayout(head)

        self.viewer = QTextBrowser()
        self.viewer.setOpenExternalLinks(False)
        self.viewer.setMarkdown(self.report_markdown)
        root.addWidget(self.viewer, 1)

        self.payload_view = QPlainTextEdit()
        self.payload_view.setReadOnly(True)
        self.payload_view.setMaximumHeight(190)
        self.payload_view.setPlainText(json.dumps(self.payload, ensure_ascii=False, indent=2))
        self.payload_view.hide()
        root.addWidget(self.payload_view)

        actions = QHBoxLayout()
        self.toggle_payload_btn = QPushButton("查看发送的聚合摘要")
        self.toggle_payload_btn.setCheckable(True)
        self.toggle_payload_btn.toggled.connect(
            lambda checked: (
                self.payload_view.setVisible(checked),
                self.toggle_payload_btn.setText("隐藏聚合摘要" if checked else "查看发送的聚合摘要"),
            )
        )
        self.copy_btn = QPushButton("复制报告")
        self.copy_btn.clicked.connect(self._copy_report)
        self.copy_hint = QLabel("")
        self.copy_hint.setObjectName("hint")
        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)

        actions.addWidget(self.toggle_payload_btn)
        actions.addWidget(self.copy_btn)
        actions.addWidget(self.copy_hint, 1)
        actions.addWidget(close_btn)
        root.addLayout(actions)

    def _copy_report(self) -> None:
        QApplication.clipboard().setText(self.report_markdown)
        self.copy_hint.setText("已复制到剪贴板")
