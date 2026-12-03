"""统一启动入口（根目录薄壳）。

保留这个文件是为了让 ``run.cmd`` 继续用 ``%~dp0launcher.py`` 调用；
真正的界面在 :mod:`tgp.ui.launcher`。
"""
from __future__ import annotations

from tgp.ui.launcher import main

if __name__ == "__main__":
    main()
