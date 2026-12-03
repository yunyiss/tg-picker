"""online_core 自检：核心逻辑可脱离 Tk 界面独立导入与测试。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(code: str) -> str:
    env = os.environ.copy()
    env["TG_PICKER_DATA_DIR"] = tempfile.mkdtemp(prefix="tgp-core-")
    return subprocess.check_output(
        [sys.executable, "-c", code], cwd=ROOT, env=env, text=True
    ).strip()


def test_online_core_imports_without_tkinter():
    """核心层不应把 Tk 拖进来，否则仍无法在无显示器环境复用/测试。"""
    assert _run(
        "import sys; from tgp.core import online_core; "
        "print('tkinter' in sys.modules)"
    ) == "False"


def test_online_core_proxy_and_naming_helpers():
    """核心工具函数可在无 GUI 下直接使用。"""
    out = _run(
        "from tgp.core import online_core as oc; "
        "print(oc.parse_proxy('127.0.0.1:7897')); "
        "print(oc.mask_proxy('http://user:pass@127.0.0.1:8080')); "
        "print(oc.sanitize('a/b:c'))"
    )
    lines = out.splitlines()
    assert lines[0] == "('socks5', '127.0.0.1', 7897)"
    assert lines[1] == "http://***:***@127.0.0.1:8080"
    assert lines[2] == "a_b_c"
