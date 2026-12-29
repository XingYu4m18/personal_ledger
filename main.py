"""月度账单分析软件 —— 程序入口。

在 Windows 下通过 `python main.py` 运行，或打包为目录版 exe 后直接双击运行。
"""

from __future__ import annotations

import sys


def main() -> int:
    from PySide6.QtWidgets import QApplication, QMessageBox

    from src.portable import prepare_data
    from src.ui.main_window import MainWindow
    from src.ui.scroll_motion import ScrollInstaller
    from src.ui.theme import QSS, light_palette

    app = QApplication(sys.argv)
    scroll_installer = ScrollInstaller(app)
    app.installEventFilter(scroll_installer)
    app.setApplicationName("月度账单分析")
    app.setStyleSheet(QSS)
    app.setPalette(light_palette())

    try:
        prepare_data()
        window = MainWindow(config_path=None)
    except Exception as error:
        QMessageBox.critical(None, "打开账本失败", f"请确认程序目录可写。\n{error}")
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
