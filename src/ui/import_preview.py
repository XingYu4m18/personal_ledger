"""在独立的流水和规则副本上检查本次导入，并支持可选的 AI 未匹配项归类。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSplitter,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..ai import (
    AIClient,
    AISuggestion,
    classify_unmatched,
    default_ai_config_path,
    filter_unmatched_expenses,
    is_configured,
    load_ai_config,
    promote_suggestion_to_rule,
)
from ..models import Transaction, unique_key
from ..rules.engine import RuleEngine
from ..transfers import apply_transfers
from .ai_dialog import AISettingsDialog, AIWorker, detach_worker
from .icons import icon
from .rules_page import RulesPage
from .table_page import TransactionModel, _COLS
from .theme import COLOR_ACCENT, COLOR_GREEN, COLOR_RED, COLOR_TEXT_DIM
from .widgets import FittedColumns

_AI_COLS = [
    ("AI 建议", "ai_category"),
    ("置信度", "ai_confidence"),
    ("AI 理由", "ai_reason"),
]
_BASE_COL_COUNT = len(_COLS)


class PreviewTransactionModel(TransactionModel):
    """在标准交易列之后附加可选的 AI 建议列，不影响主账单明细表。"""

    def __init__(self):
        super().__init__(show_checkbox=False)
        self._suggestions: dict[str, AISuggestion] = {}
        self._ai_sort: tuple[str, Qt.SortOrder] | None = None

    def set_suggestions(self, suggestions: dict[str, AISuggestion]) -> None:
        self._suggestions = dict(suggestions)
        if self._rows:
            left = self.index(0, _BASE_COL_COUNT)
            right = self.index(len(self._rows) - 1, self.columnCount() - 1)
            self.dataChanged.emit(left, right)
        if self._ai_sort is not None:
            self._apply_ai_sort()

    def suggestion_for(self, txn: Transaction) -> AISuggestion | None:
        return self._suggestions.get(unique_key(txn))

    def transaction_at(self, row: int) -> Transaction | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def column_options(self):
        base = super().column_options()
        extra = [
            (_BASE_COL_COUNT + i, label, key, False)
            for i, (label, key) in enumerate(_AI_COLS)
        ]
        return base + extra

    def columnCount(self, parent=QModelIndex()) -> int:
        return _BASE_COL_COUNT + len(_AI_COLS)

    def preferred_widths(self, table, available):
        ai_widths = []
        metrics = table.fontMetrics()
        samples = {"ai_category": "生活服务", "ai_confidence": "高 100%", "ai_reason": "餐饮外卖订单"}
        for i, (label, key) in enumerate(_AI_COLS):
            col = _BASE_COL_COUNT + i
            if table.isColumnHidden(col):
                ai_widths.append(0)
            else:
                header_w = table.horizontalHeader().fontMetrics().horizontalAdvance(label) + 32
                ai_widths.append(max(metrics.horizontalAdvance(samples[key]) + 28, header_w))
        base_available = max(120, available - sum(ai_widths))
        base_widths = super().preferred_widths(table, base_available)[:_BASE_COL_COUNT]
        return base_widths + ai_widths

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole and section >= _BASE_COL_COUNT:
            return _AI_COLS[section - _BASE_COL_COUNT][0]
        return super().headerData(section, orientation, role)

    def _apply_ai_sort(self) -> None:
        if self._ai_sort is None:
            return
        key, order = self._ai_sort

        def keyfn(t: Transaction):
            sug = self._suggestions.get(unique_key(t))
            if key == "ai_confidence":
                return sug.confidence if sug else -1.0
            if key == "ai_category":
                return sug.category if sug else ""
            return sug.reason if sug else ""

        self._rows.sort(key=keyfn, reverse=(order == Qt.DescendingOrder))
        self.layoutChanged.emit()

    def sort(self, column: int, order=Qt.AscendingOrder) -> None:
        if column >= _BASE_COL_COUNT:
            key = _AI_COLS[column - _BASE_COL_COUNT][1]
            self._ai_sort = (key, order)
            self._sort_column = None
            self._apply_ai_sort()
            return
        self._ai_sort = None
        super().sort(column, order)

    def apply_filter(self) -> None:
        super().apply_filter()
        if self._ai_sort is not None:
            self._apply_ai_sort()

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        if index.column() < _BASE_COL_COUNT:
            return super().data(index, role)

        txn = self._rows[index.row()]
        sug = self._suggestions.get(unique_key(txn))
        key = _AI_COLS[index.column() - _BASE_COL_COUNT][1]
        if sug is None:
            return None

        if role == Qt.DisplayRole:
            if key == "ai_category":
                return sug.category
            if key == "ai_confidence":
                return sug.confidence_label
            return sug.reason

        if role == Qt.ToolTipRole:
            tip = f"AI 建议：{sug.category}（{sug.confidence_label}）"
            if sug.reason:
                tip += f"\n理由：{sug.reason}"
            if sug.suggested_keyword:
                tip += f"\n建议规则关键字：{sug.suggested_keyword}"
            if txn.manual_category is not None or txn.category:
                tip += "\n当前已有规则或手动分类，不会自动覆盖。"
            return tip

        if role == Qt.ForegroundRole:
            if key == "ai_confidence":
                if sug.confidence >= 0.8:
                    return QColor(COLOR_GREEN)
                if sug.confidence >= 0.55:
                    return QColor(COLOR_ACCENT)
                return QColor(COLOR_RED)
            if key == "ai_category":
                if txn.manual_category is not None or txn.category:
                    return QColor(COLOR_TEXT_DIM)
                return QColor(COLOR_ACCENT)
            return QColor(COLOR_TEXT_DIM)

        if role == Qt.TextAlignmentRole:
            if key in ("ai_category", "ai_confidence"):
                return int(Qt.AlignCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)
        return None


class ImportPreview(QDialog):
    def __init__(self, rows, keys, config, messages, parent=None, *, ai_config_path: Path | str | None = None):
        super().__init__(parent)
        self.setWindowTitle("核对账单与分类")
        self.resize(1220, 860)
        self.config_path = None
        self.ai_config_path = Path(ai_config_path) if ai_config_path is not None else default_ai_config_path()
        self.all_rows = rows
        self.transactions = [row for row in rows if unique_key(row) in keys]
        self.engine = RuleEngine(config)
        self.ai_suggestions: dict[str, AISuggestion] = {}
        self._ai_worker: AIWorker | None = None
        self._ai_columns_shown = False

        layout = QVBoxLayout(self)
        summary = QLabel("\n".join(messages))
        summary.setWordWrap(True)
        layout.addWidget(summary)

        split = QSplitter(Qt.Vertical)
        layout.addWidget(split, 1)

        top = QWidget()
        detail = QVBoxLayout(top)
        detail.setContentsMargins(0, 0, 0, 0)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("本次账单与预计分类"))
        self.unmatched_label = QLabel("")
        self.unmatched_label.setObjectName("hint")
        bar.addWidget(self.unmatched_label)
        bar.addStretch(1)

        self.btn_ai_classify = QPushButton(icon("sparkles"), "AI 归类未匹配项")
        self.btn_ai_classify.setToolTip("仅将未被本地规则与平台映射命中的支出分批发送给 AI 建议分类")
        self.btn_ai_classify.clicked.connect(self._run_ai_classify)
        bar.addWidget(self.btn_ai_classify)

        self.btn_apply_selected = QPushButton("应用选中建议")
        self.btn_apply_selected.setEnabled(False)
        self.btn_apply_selected.clicked.connect(self._apply_selected_suggestion)
        bar.addWidget(self.btn_apply_selected)

        self.btn_apply_high = QPushButton("应用高置信建议")
        self.btn_apply_high.setToolTip("仅对仍未分类且无手动修改的记录应用置信度 ≥ 75% 的 AI 建议")
        self.btn_apply_high.setEnabled(False)
        self.btn_apply_high.clicked.connect(self._apply_high_confidence_suggestions)
        bar.addWidget(self.btn_apply_high)

        self.btn_promote_rule = QPushButton("保存为本地规则")
        self.btn_promote_rule.setToolTip("将选中行的 AI 建议保存为持久化本地规则，以后导入零成本自动命中")
        self.btn_promote_rule.setEnabled(False)
        self.btn_promote_rule.clicked.connect(self._promote_selected_to_rule)
        bar.addWidget(self.btn_promote_rule)

        self.btn_ai_settings = QPushButton(icon("settings"), "AI 设置")
        self.btn_ai_settings.clicked.connect(self._open_ai_settings)
        bar.addWidget(self.btn_ai_settings)
        detail.addLayout(bar)

        self.ai_status = QLabel("")
        self.ai_status.setObjectName("hint")
        self.ai_status.setWordWrap(True)
        self.ai_status.hide()
        detail.addWidget(self.ai_status)

        self.table = QTableView()
        self.model = PreviewTransactionModel()
        self.table.setModel(self.model)
        self.table.setSortingEnabled(True)
        self.table.verticalHeader().hide()
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_context_menu)
        self.columns = FittedColumns(self.table, profile="importPreview")
        self.table.selectionModel().selectionChanged.connect(lambda *_: self._update_action_buttons())
        detail.addWidget(self.table)
        split.addWidget(top)

        self.rules = RulesPage()
        self.rules.set_main(self)
        self.rules.uncat_box.hide()
        for widget in (self.rules.btn_save, self.rules.btn_save_as, self.rules.file_label):
            widget.hide()
        split.addWidget(self.rules)
        split.setSizes([380, 390])

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.addButton("确定导入", QDialogButtonBox.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.reclassify()
        self.rules.refresh()

    def _set_ai_status(self, text: str, color: str = COLOR_TEXT_DIM) -> None:
        if not text:
            self.ai_status.hide()
            self.ai_status.setText("")
            return
        self.ai_status.setText(text)
        self.ai_status.setStyleSheet(f"color: {color}; font-size: 12px;")
        self.ai_status.show()

    def _reveal_ai_columns(self) -> None:
        if self._ai_columns_shown:
            return
        self._ai_columns_shown = True
        self.columns.busy = True
        for i in range(len(_AI_COLS)):
            self.table.setColumnHidden(_BASE_COL_COUNT + i, False)
        self.columns.busy = False
        self.columns.fit()

    def _selected_transactions(self) -> list[Transaction]:
        rows = sorted({idx.row() for idx in self.table.selectionModel().selectedRows()})
        txns = []
        for row in rows:
            t = self.model.transaction_at(row)
            if t is not None:
                txns.append(t)
        return txns

    def _update_action_buttons(self) -> None:
        selected = self._selected_transactions()
        has_sel_sug = any(unique_key(t) in self.ai_suggestions for t in selected)
        has_high = any(
            t.is_expense
            and t.manual_category is None
            and not t.category
            and (sug := self.ai_suggestions.get(unique_key(t))) is not None
            and sug.confidence >= 0.75
            for t in self.transactions
        )
        self.btn_apply_selected.setEnabled(has_sel_sug)
        self.btn_promote_rule.setEnabled(has_sel_sug)
        self.btn_apply_high.setEnabled(has_high)

    def _update_unmatched_badge(self) -> None:
        unmatched = filter_unmatched_expenses(self.transactions, self.engine)
        self.unmatched_label.setText(f"· 未匹配支出 {len(unmatched)} 笔")

    def _open_ai_settings(self) -> None:
        dialog = AISettingsDialog(self.ai_config_path, self)
        if dialog.exec() == QDialog.Accepted:
            self._set_ai_status("AI 设置已保存。", COLOR_GREEN)

    def _run_ai_classify(self) -> None:
        if self._ai_worker is not None and self._ai_worker.isRunning():
            return
        unmatched = filter_unmatched_expenses(self.transactions, self.engine)
        if not unmatched:
            self._set_ai_status("当前没有未匹配的支出记录，无需调用 AI。", COLOR_GREEN)
            return

        cfg = load_ai_config(self.ai_config_path)
        if not is_configured(cfg):
            self._set_ai_status(
                "AI 助手尚未启用或配置不完整，请先点击「AI 设置」配置接口（不影响正常导入）。",
                COLOR_RED,
            )
            return

        client = AIClient(cfg)
        self.btn_ai_classify.setEnabled(False)
        self._set_ai_status(f"正在调用 AI 归类 {len(unmatched)} 笔未匹配支出（每批 {cfg.batch_size} 笔）…", COLOR_TEXT_DIM)

        worker = AIWorker(lambda: classify_unmatched(self.transactions, self.engine, client))
        worker.succeeded.connect(self._on_ai_classify_ok)
        worker.failed.connect(self._on_ai_classify_err)
        worker.finished.connect(self._on_ai_classify_done)
        self._ai_worker = worker
        worker.start()

    def _on_ai_classify_done(self) -> None:
        self._ai_worker = None
        self.btn_ai_classify.setEnabled(True)

    def _on_ai_classify_ok(self, result: object) -> None:
        suggestions, warnings = result  # type: ignore[misc]
        self.ai_suggestions.update(suggestions)
        self.model.set_suggestions(self.ai_suggestions)
        if self.ai_suggestions:
            self._reveal_ai_columns()
        self._update_action_buttons()
        msg = f"已生成 {len(suggestions)} 条 AI 建议（未自动覆盖已有规则或手动分类），请核对后应用或保存为本地规则。"
        if warnings:
            msg += "\n" + "；".join(warnings)
            self._set_ai_status(msg, COLOR_ACCENT)
        else:
            self._set_ai_status(msg, COLOR_GREEN)

    def _on_ai_classify_err(self, err: str) -> None:
        self._set_ai_status(f"AI 归类未完成：{err}（不影响正常导入与本地规则）", COLOR_RED)

    def apply_suggestion(self, txn: Transaction, *, overwrite_manual: bool = False) -> bool:
        """将已确认的 AI 建议应用到单笔支出（默认不覆盖手动修改或规则命中）。"""
        sug = self.ai_suggestions.get(unique_key(txn))
        if sug is None or not txn.is_expense:
            return False
        if not overwrite_manual and (txn.manual_category is not None or txn.category):
            return False
        if sug.category not in self.engine.categories:
            return False
        txn.manual_category = sug.category
        return True

    def _apply_selected_suggestion(self) -> None:
        applied = 0
        skipped = 0
        for txn in self._selected_transactions():
            if self.apply_suggestion(txn, overwrite_manual=False):
                applied += 1
            else:
                skipped += 1
        if applied:
            self.reclassify()
        msg = f"已应用 {applied} 条 AI 建议。"
        if skipped:
            msg += f" 跳过 {skipped} 条已有规则/手动分类或无建议的记录。"
        self._set_ai_status(msg, COLOR_GREEN if applied else COLOR_TEXT_DIM)

    def _apply_high_confidence_suggestions(self, threshold: float = 0.75) -> None:
        applied = 0
        for txn in self.transactions:
            sug = self.ai_suggestions.get(unique_key(txn))
            if sug is None or sug.confidence < threshold:
                continue
            if self.apply_suggestion(txn, overwrite_manual=False):
                applied += 1
        if applied:
            self.reclassify()
            self._set_ai_status(
                f"已应用 {applied} 条高置信度 AI 建议（≥ {round(threshold * 100)}%）。未覆盖任何已有规则或手动分类。",
                COLOR_GREEN,
            )
        else:
            self._set_ai_status("没有可应用的高置信度未分类建议。", COLOR_TEXT_DIM)

    def promote_row_to_rule(self, txn: Transaction) -> tuple[dict, bool]:
        """一键将某条 AI 建议提升为本地持久化规则并立即重分类。"""
        sug = self.ai_suggestions.get(unique_key(txn))
        category = sug.category if sug is not None else txn.category
        if not category:
            raise ValueError("该交易暂无 AI 建议分类。")
        config = self.engine.sync_config()
        rule, created = promote_suggestion_to_rule(config, txn, category, sug)
        self.engine = RuleEngine(config)
        self.ai_suggestions.pop(unique_key(txn), None)
        self.model.set_suggestions(self.ai_suggestions)
        self.reclassify()
        self.rules.refresh()
        return rule, created

    def _promote_selected_to_rule(self) -> None:
        selected = self._selected_transactions()
        if not selected:
            return
        created_names = []
        existed = 0
        errors = []
        for txn in selected:
            if unique_key(txn) not in self.ai_suggestions:
                continue
            try:
                rule, created = self.promote_row_to_rule(txn)
            except ValueError as err:
                errors.append(str(err))
                continue
            if created:
                created_names.append(f"{rule['keyword']} → {rule['category']}")
            else:
                existed += 1
        parts = []
        if created_names:
            parts.append(f"已保存 {len(created_names)} 条本地规则：" + "，".join(created_names[:3]))
        if existed:
            parts.append(f"{existed} 条同款规则已存在")
        if errors:
            parts.append("；".join(errors))
        color = COLOR_RED if (errors and not created_names) else COLOR_GREEN
        self._set_ai_status("。".join(parts) or "未选中包含 AI 建议的记录。", color)

    def _table_context_menu(self, position) -> None:
        index = self.table.indexAt(position)
        if not index.isValid():
            return
        if not self.table.selectionModel().isRowSelected(index.row()):
            self.table.selectRow(index.row())
        selected = self._selected_transactions()
        has_sug = any(unique_key(t) in self.ai_suggestions for t in selected)
        if not has_sug:
            return
        menu = QMenu(self.table)
        menu.addAction("应用 AI 建议分类", self._apply_selected_suggestion)
        menu.addAction("保存为本地规则", self._promote_selected_to_rule)
        menu.exec(self.table.viewport().mapToGlobal(position))

    def reclassify(self):
        self.engine = RuleEngine(self.engine.sync_config())
        apply_transfers(self.all_rows, self.engine.config.get("own_cards", []))
        self.engine.classify_all(self.all_rows)
        self.model.set_data(self.transactions)
        self._update_unmatched_badge()
        self._update_action_buttons()
        return True

    def load_config(self, config, path):
        config.setdefault("own_cards", self.engine.config.get("own_cards", []))
        self.engine = RuleEngine(config)

    def persist(self):
        return self.reclassify()

    def done(self, result: int) -> None:
        detach_worker(self._ai_worker)
        self._ai_worker = None
        super().done(result)
