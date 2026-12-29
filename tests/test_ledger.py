"""核心账本、解析、退款、划转、数据库与界面烟雾测试。"""

from __future__ import annotations

import csv
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import openpyxl

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from src.database import LedgerDatabase
from src.ledger import import_bills
from src.models import (
    DIRECTION_EXPENSE,
    DIRECTION_INCOME,
    DIRECTION_NEUTRAL,
    PLATFORM_ALIPAY,
    PLATFORM_WECHAT,
    Transaction,
    unique_key,
)
from src.parser import parse_file
from src.portable import program_directory
from src.refunds import manual_candidates, reconcile
from src.rules.engine import RuleEngine
from src.rules.schema import default_config
from src.storage import summary_stats
from src.transfers import apply_transfers
from src.ui.charts import Chart
from src.ui.main_window import MainWindow


def _write_alipay_csv(path: Path, rows: list[list[str]]) -> None:
    headers = [
        "交易时间", "交易分类", "交易对方", "对方账号", "商品说明",
        "收/支", "金额", "收/付款方式", "交易状态", "交易订单号", "商家订单号", "备注",
    ]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["支付宝交易明细列表"])
        writer.writerow(headers)
        writer.writerows(rows)


def _write_wechat_xlsx(path: Path, rows: list[list[object]]) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["微信支付账单明细"])
    ws.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    for row in rows:
        ws.append(row)
    wb.save(path)


class CoreLedgerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_alipay_closed_income_excluded_while_closed_expense_reconciles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            aug_csv = Path(tmp) / "支付宝交易明细(202608).csv"
            sep_csv = Path(tmp) / "支付宝交易明细(202609).csv"
            # 8月导出时仍为“交易成功”的跨月待退支出 + 一笔关闭收入 + 一笔未付款关闭支出
            _write_alipay_csv(aug_csv, [
                ["2026-08-20 12:00:00", "日用百货", "测试商家A", "a@test", "商品A", "支出", "50.00", "余额", "交易成功", "ALI001", "M001", ""],
                ["2026-08-21 12:00:00", "收入", "买家甲", "b@test", "闲置物品", "收入", "3.00", "余额", "交易关闭", "ALI002", "M002", ""],
                ["2026-08-22 12:00:00", "日用百货", "测试商家B", "c@test", "未付款订单", "不计收支", "20.00", "余额", "交易关闭", "ALI003", "M003", ""],
            ])
            # 9月出现跨月全额退款，同时包含一笔部分退款演示
            _write_alipay_csv(sep_csv, [
                ["2026-09-10 09:00:00", "退款", "测试商家A", "a@test", "退款-商品A", "不计收支", "50.00", "余额", "退款成功", "ALI001_20260910", "M001", ""],
                ["2026-09-11 10:00:00", "餐饮美食", "测试餐厅", "d@test", "套餐", "支出", "100.00", "余额", "交易成功", "ALI004", "M004", ""],
                ["2026-09-12 10:00:00", "退款", "测试餐厅", "d@test", "部分退差价", "不计收支", "25.00", "余额", "退款成功", "ALI004_part", "M004", ""],
            ])
            rows, _ = import_bills([], [str(aug_csv), str(sep_csv)])
            stats = summary_stats(rows)
            self.assertEqual(stats["支出总额"], 75.00)
            self.assertEqual(stats["收入总额"], 0.00)

            by_id = {r.txn_id: r for r in rows}
            self.assertEqual(by_id["ALI001"].accounting_direction, DIRECTION_NEUTRAL)
            self.assertEqual(by_id["ALI001"].net_amount, 0.0)
            self.assertEqual(by_id["ALI002"].accounting_direction, DIRECTION_NEUTRAL)
            self.assertEqual(by_id["ALI002"].category_display, "不计收支")
            self.assertEqual(by_id["ALI004"].accounting_direction, DIRECTION_EXPENSE)
            self.assertEqual(by_id["ALI004"].net_amount, 75.0)

            # 重复导入幂等且保留手动分类
            by_id["ALI004"].manual_category = "吃喝"
            rows2, _ = import_bills(rows, [str(aug_csv), str(sep_csv)])
            self.assertEqual(len(rows2), len(rows))
            self.assertEqual(next(r for r in rows2 if r.txn_id == "ALI004").manual_category, "吃喝")

    def test_wechat_ambiguous_refund_stays_pending_until_manual_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wx = Path(tmp) / "微信支付账单流水文件(202610).xlsx"
            _write_wechat_xlsx(wx, [
                ["2026-10-01 10:00:00", "商户消费", "同金额小店", "咖啡", "支出", "18.00", "零钱", "支付成功", "WX1", "M1", "/"],
                ["2026-10-02 10:00:00", "商户消费", "同金额小店", "咖啡", "支出", "18.00", "零钱", "支付成功", "WX2", "M2", "/"],
                ["2026-10-03 10:00:00", "微信退款", "同金额小店", "咖啡", "收入", "18.00", "零钱", "已全额退款", "WX_R1", "", "/"],
            ])
            rows = parse_file(str(wx)).transactions
            reconcile(rows)
            refund = next(r for r in rows if r.txn_id == "WX_R1")
            self.assertEqual(refund.refund_note, "退款待匹配")
            cands = manual_candidates(rows, refund)
            self.assertEqual(len(cands), 2)

            refund.manual_payment_key = unique_key(cands[0])
            reconcile(rows)
            self.assertTrue(refund.refund_note.startswith("关联原支付："))
            self.assertEqual(summary_stats(rows)["支出总额"], 18.00)

    def test_own_card_transfers_and_rule_priority(self) -> None:
        t_transfer = Transaction(
            time=datetime(2026, 11, 1, 9, 0, 0),
            amount=500.0,
            direction=DIRECTION_NEUTRAL,
            counterparty="",
            goods="零钱提现到银行卡",
            txn_type="零钱提现",
            platform=PLATFORM_WECHAT,
            payment_method="工商银行(1234)",
            status="已到账",
            txn_id="T1",
        )
        t_fee = Transaction(
            time=datetime(2026, 11, 1, 9, 0, 1),
            amount=0.5,
            direction=DIRECTION_EXPENSE,
            counterparty="微信支付",
            goods="零钱提现手续费",
            txn_type="零钱提现",
            platform=PLATFORM_WECHAT,
            payment_method="零钱",
            status="支付成功",
            txn_id="T2",
        )
        t_coffee = Transaction(
            time=datetime(2026, 11, 1, 10, 0, 0),
            amount=25.0,
            direction=DIRECTION_EXPENSE,
            counterparty="瑞幸咖啡",
            goods="拿铁",
            txn_type="商户消费",
            platform=PLATFORM_WECHAT,
            status="支付成功",
            txn_id="T3",
        )
        apply_transfers([t_transfer, t_fee, t_coffee], [["工商银行", "1234"]])
        self.assertEqual(t_transfer.own_card, "工商银行（1234）")
        self.assertEqual(t_fee.own_card, "")

        cfg = default_config()
        cfg["rules"] = [
            {"name": "低优先级", "enabled": True, "priority": 10, "match_field": "counterparty", "match_mode": "contains", "keyword": "咖啡", "category": "购物"},
            {"name": "高优先级", "enabled": True, "priority": 20, "match_field": "counterparty", "match_mode": "contains", "keyword": "瑞幸", "category": "吃喝"},
        ]
        engine = RuleEngine(cfg)
        engine.classify_all([t_transfer, t_fee, t_coffee])
        self.assertEqual(t_coffee.category, "吃喝")
        self.assertEqual(t_fee.category, "")

    def test_database_rolling_backup_and_revision_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "ledger.sqlite3"
            db1 = LedgerDatabase(db_path)
            t1 = Transaction(time=datetime(2026, 11, 1, 8, 0, 0), amount=10.0, direction=DIRECTION_EXPENSE, counterparty="A", platform=PLATFORM_ALIPAY, txn_id="D1")
            t2 = Transaction(time=datetime(2026, 11, 1, 9, 0, 0), amount=20.0, direction=DIRECTION_EXPENSE, counterparty="B", platform=PLATFORM_ALIPAY, txn_id="D2")
            cfg = default_config()
            db1.save([t1, t2], cfg, None)

            # 另一连接检测版本冲突
            db2 = LedgerDatabase(db_path)
            loaded, _ = db2.load()
            self.assertEqual(len(loaded), 2)
            # 触发删除前滚动备份并验证最多保留 5 份
            for _ in range(7):
                db2.save([loaded[0]], cfg, None)
                loaded_again, _ = db2.load()
                db2.save(loaded_again + [t2], cfg, None)
            backups = list((Path(tmp) / "backups").glob("ledger-*.sqlite3"))
            self.assertLessEqual(len(backups), 5)
            self.assertGreaterEqual(len(backups), 1)

            with self.assertRaises(RuntimeError):
                db1.save([t1], cfg, None)

    def test_program_directory_workspace_vs_standalone(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        self.assertEqual(program_directory(), repo_root)

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "个人账本-独立版" / "个人账本.exe"
            fake_exe.parent.mkdir(parents=True, exist_ok=True)
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(fake_exe)):
                self.assertEqual(program_directory(), fake_exe.parent.resolve())

            output_exe = repo_root / "output" / "个人账本-test" / "个人账本.exe"
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(output_exe)):
                self.assertEqual(program_directory(), repo_root)

    def test_ui_merchant_drilldown_and_direction_display(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            win = MainWindow(database_path=Path(tmp) / "ui.sqlite3")
            t_exp = Transaction(time=datetime(2026, 11, 5, 12, 0, 0), amount=35.0, direction=DIRECTION_EXPENSE, counterparty="测试食堂", goods="午饭", platform=PLATFORM_WECHAT, txn_id="U1")
            t_closed_inc = Transaction(time=datetime(2026, 11, 6, 12, 0, 0), amount=3.0, direction=DIRECTION_INCOME, counterparty="买家", goods="闲置", platform=PLATFORM_ALIPAY, status="交易关闭", txn_id="U2")
            win.transactions = [t_exp, t_closed_inc]
            win.reclassify()
            win.stats_page.resize(900, 650)
            win.stats_page._merchant_clicked(0, 0)
            self.assertEqual(win.nav.currentRow(), 1)
            self.assertEqual(win.table_page.search_edit.text(), "测试食堂")
            self.assertEqual(win.table_page.model.rowCount(), 1)

            # 清空筛选后检查关闭收入在表格“方向”列显示为“不计收支”
            win.table_page.clear_filters()
            directions = [win.table_page.model.data(win.table_page.model.index(r, 3)) for r in range(win.table_page.model.rowCount())]
            self.assertEqual(directions, ["支出", "不计收支"])
            win.close()

    def test_table_preserves_scroll_and_ring_chart_legend_fits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            win = MainWindow(database_path=Path(tmp) / "scroll.sqlite3")
            win.resize(1000, 500)
            win.transactions = [
                Transaction(
                    time=datetime(2026, 11, 1, 10, i % 60, 0),
                    amount=10.0 + i,
                    direction=DIRECTION_EXPENSE,
                    counterparty=f"商家{i}",
                    goods="商品",
                    platform=PLATFORM_WECHAT,
                    txn_id=f"S{i}",
                )
                for i in range(60)
            ]
            win.reclassify()
            win.nav.setCurrentRow(1)
            win.show()
            QApplication.processEvents()

            vbar = win.table_page.table.verticalScrollBar()
            vbar.setValue(min(200, vbar.maximum()))
            before = vbar.value()
            self.assertGreater(before, 0)
            target_txn = win.transactions[25]
            win.table_page._assign_category("吃喝", [target_txn])
            self.assertEqual(vbar.value(), before)
            win.close()

        chart = Chart(ring=True)
        chart.set_items([(f"分类{i}", float(100 - i * 10)) for i in range(6)])
        for w, h in [(320, 210), (220, 260)]:
            chart.resize(w, h)
            chart.grab()
            self.assertEqual(len(chart.targets), 12)
            for path, _, _ in chart.targets:
                rect = path.boundingRect()
                self.assertLessEqual(rect.bottom(), h + 4)

        clicked = []
        chart.selected.connect(clicked.append)
        legend_pt = chart.targets[1][0].boundingRect().center()
        ev = QMouseEvent(QEvent.MouseButtonRelease, QPointF(legend_pt), QPointF(legend_pt), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
        chart.mouseReleaseEvent(ev)
        self.assertEqual(clicked, ["分类0"])


if __name__ == "__main__":
    unittest.main()
