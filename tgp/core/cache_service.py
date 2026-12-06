"""本地缓存模式的服务层（无 Tk 依赖）。

把路径常量与「扫描 / 清理 / 配置」从 ``cache_picker`` 抽出，GUI 只负责
布局、事件与渲染；本模块可独立导入与测试。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from tgp import app_paths, ui_kit
from tgp.core import cache_source as cs

DATA_DIR = app_paths.data_dir()
CONFIG_PATH = DATA_DIR / "cache_config.json"
THUMB_DIR = DATA_DIR / "cache_thumbs"
INDEX_PATH = DATA_DIR / "cache_index.json"
VIDEO_TMP_DIR = DATA_DIR / "tmp_video"   # 视频抽帧的临时目录（用完即删）
EXPORT_DIR = app_paths.export_dir()      # 默认导出目录：与 API 模式共用同一个


def load_cache(tdata: Path, passcode: str, progress_cb=None, cancel_event=None,
               exts: tuple[str, ...] | None = None, workers: int = 1):
    """读取并解析缓存，返回 (条目, 统计)。

    ``exts`` 为可选的输出格式过滤（扩展名集合，None=不过滤），只在嗅探命中后
    按格式早停；``workers`` 为读盘/解密的并发线程数（来自界面「性能档位」）。
    两者均见 :func:`cache_source.prepare`。
    """
    return cs.prepare(
        tdata=tdata,
        passcode=passcode,
        index_path=INDEX_PATH,
        thumb_dir=THUMB_DIR,
        progress_cb=progress_cb,
        cancel_event=cancel_event,
        exts=exts,
        workers=workers,
    )


def cache_artifacts() -> list[Path]:
    """本工具产生的、**可安全删除且会自动重建**的缓存路径。

    只包含缩略图缓存、索引、抽帧临时目录——用户自己保存出来的媒体绝不在此列。
    """
    return [THUMB_DIR, INDEX_PATH, VIDEO_TMP_DIR]


def cache_bytes(paths: list[Path] | None = None) -> int:
    """统计上述缓存占用的字节数（目录递归累加）。"""
    total = 0
    for p in (cache_artifacts() if paths is None else paths):
        p = Path(p)
        try:
            if p.is_dir():
                total += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            elif p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def clean_cache(size: int | None = None) -> int:
    """删除缓存并返回释放的字节数；单个路径删失败不影响其它。

    ``size`` 可由调用方预先在后台统计后传入，避免清理时再遍历一次目录。
    """
    freed = cache_bytes() if size is None else size
    for p in cache_artifacts():
        p = Path(p)
        try:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            elif p.is_file():
                p.unlink()
        except OSError:
            continue
    return freed


def load_config() -> dict:
    """读取本工具的本地配置（路径固定为 cache_config.json）。"""
    return ui_kit.load_config(CONFIG_PATH)


def save_config(data: dict) -> None:
    """把配置合并写回 cache_config.json（失败只告警，不影响运行）。"""
    ui_kit.save_config(CONFIG_PATH, data)
