"""可携带数据目录：源码直跑与项目 output 下构建版共用根目录 data/，独立分发版使用程序旁 data/。"""
from pathlib import Path
import sys


def program_directory():
    if not getattr(sys, "frozen", False):
        return Path(__file__).resolve().parents[1]
    exe_dir = Path(sys.executable).resolve().parent
    if exe_dir.parent.name == "output" and (exe_dir.parents[1] / "main.py").is_file():
        return exe_dir.parents[1]
    return exe_dir


def prepare_data():
    target = program_directory() / "data"
    target.mkdir(parents=True, exist_ok=True)
    return target
