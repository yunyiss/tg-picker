"""cache_service 自检：缓存服务层可脱离 Tk 独立导入。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _run(code: str) -> str:
    env = os.environ.copy()
    env["TG_PICKER_DATA_DIR"] = tempfile.mkdtemp(prefix="tgp-cache-service-")
    return subprocess.check_output(
        [sys.executable, "-c", code], cwd=ROOT, env=env, text=True
    ).strip()


def test_cache_service_imports_without_tkinter():
    """服务层只依赖路径/领域模块，不应把 Tk 拖进来。"""
    assert _run(
        "import sys; from tgp.core import cache_service; "
        "print('tkinter' in sys.modules)"
    ) == "False"


def test_cache_artifacts_are_rebuildable_paths():
    """清理缓存只应包含缩略图、索引、抽帧临时目录。"""
    out = _run(
        "from tgp.core import cache_service as cs; "
        "print([p.name for p in cs.cache_artifacts()])"
    )
    assert out == "['cache_thumbs', 'cache_index.json', 'tmp_video']"
