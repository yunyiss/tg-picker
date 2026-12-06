"""打包脚本的结构自检（不需要显示器，也不用真的跑 PyInstaller）。

发布包是"独立可执行包"，里面**内置了裁剪版 ffmpeg（LGPL）**——所以"随包带上
LICENSE 与第三方声明"不是可选项，而是对外分发的前提。这里用源码级断言把它钉住：
`packaging/build_app.py` 里必须有这两个 ``--add-data``，且声明文件确实存在并写明
了 ffmpeg 的许可与源码获取方式。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_build_bundles_license_and_third_party_notices():
    """回归：发布包必须随附 LICENSE 与第三方声明（内置 ffmpeg 是 LGPL）。"""
    script = (ROOT / "packaging" / "build_app.py").read_text(encoding="utf-8")
    assert "'LICENSE'" in script, "build_app.py 应把 LICENSE 打进包里"
    assert "'THIRD-PARTY-NOTICES.txt'" in script, "build_app.py 应把第三方声明打进包里"
    assert "'licenses'" in script, "build_app.py 应把完整第三方许可文本打进包里"


def test_third_party_notices_covers_bundled_ffmpeg():
    """声明文件要真的能支撑合规：写明 ffmpeg 的许可、源码与重建方式。"""
    notice = (ROOT / "THIRD-PARTY-NOTICES.txt").read_text(encoding="utf-8")
    assert "LGPL" in notice, "应写明 ffmpeg 的 LGPL 许可"
    assert "ffmpeg.org" in notice, "应给出 ffmpeg 源码获取地址"
    assert "build_ffmpeg.sh" in notice, "应说明如何用仓库里的配方重建同一份二进制"
    assert (ROOT / "LICENSE").is_file(), "仓库根应有 LICENSE（会随包分发）"


def test_bundled_license_texts_exist():
    """发布包随附的完整许可文本必须真实存在，不能只有名称/链接。"""
    licenses = ROOT / "licenses"
    assert licenses.is_dir(), "应有 licenses/ 目录"
    for name in (
        "Python-LICENSE.txt",
        "Tcl-LICENSE.txt",
        "Tk-LICENSE.txt",
        "Pillow-LICENSE.txt",
        "pycryptodome-LICENSE.rst",
        "argon2-cffi-LICENSE.txt",
        "Telethon-LICENSE.txt",
        "PySocks-LICENSE.txt",
        "python-socks-LICENSE.txt",
        "LGPL-2.1.txt",
        "Apache-2.0.txt",
    ):
        assert (licenses / name).is_file(), f"缺少许可文本：{name}"


def test_build_collects_pillow_tk_bridge():
    """回归（Linux/mac 打包后缩略图全不显示）：必须显式收集 PIL._tkinter_finder。

    Pillow 的 ``ImageTk`` 是在 ``PhotoImage()`` 里**惰性**导入这个模块的；PyInstaller
    的 hook 在 Linux 上不会自动带上它，于是打包后每次 PIL→Tk 转换都抛
    ``ModuleNotFoundError``、被上层静默吞掉 → 缩略图与视频占位全部显示不出来
    （Windows 因 hook 差异会顺带收集，故未暴露）。这里用源码级断言把它钉住。
    """
    script = (ROOT / "packaging" / "build_app.py").read_text(encoding="utf-8")
    assert '"PIL._tkinter_finder"' in script, "build_app.py 必须显式收集 PIL._tkinter_finder"


def test_release_workflow_is_versioned_and_checksummed():
    """发布流程：产物名带版本与平台，附 SHA-256，创建 draft Release。"""
    wf = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "tg-picker-${VER}-${{ matrix.slug }}" in wf, "zip 名应带版本与平台"
    assert "SHA256SUMS.txt" in wf, "应生成校验文件"
    assert "softprops/action-gh-release@v2" in wf
    assert "draft: true" in wf, "Release 应先以 draft 创建，人工确认后发布"
    assert 'test "v$VER" = "$GITHUB_REF_NAME"' in wf, "gate 应校验 tag 与版本号一致"
