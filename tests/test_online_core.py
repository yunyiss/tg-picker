"""online_core 自检：核心逻辑可脱离 Tk 界面独立导入与测试。"""
from __future__ import annotations

import asyncio
import datetime
import io
import os
import queue
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from PIL import Image

from tgp.core import online_core as oc
from tgp.core.save_report import SaveReport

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


# ---------------------------------------------------------------------------
# 查看器按需加载原图（打桩，不联网）
# ---------------------------------------------------------------------------
class _FakeClient:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.calls = 0

    async def download_media(self, _msg, file=None, **_kw):
        self.calls += 1
        if file is not None:
            file.write(self.data)
        return file


class _FailingClient:
    async def download_media(self, _msg, file=None, **_kw):
        raise OSError("disk full")


def _photo(size: int | None = None, kind: str = "photo") -> oc.MediaItem:
    return oc.MediaItem(
        msg_id=1, date=datetime.datetime(2026, 10, 10), kind=kind,
        size=size, file_name=None, mime="image/jpeg", msg=object(),
    )


def test_download_items_writes_report_only_on_issues(tmp_path) -> None:
    """全部成功时不写报告；出现失败时才生成 manifest 并随 download_done 回传。"""
    data = b"hello"
    worker = oc.Worker(queue.Queue())
    try:
        worker.client = _FakeClient(data)
        asyncio.run(worker.download_items([_photo(size=len(data))], tmp_path))
        done = [m for m in list(worker.ui_q.queue)
                if m[0] == "download_done"][-1]
        assert done[2] == 1 and done[3] == 0
        assert done[4] is None, "全部成功时不应生成报告文件"

        worker.client = _FailingClient()
        asyncio.run(worker.download_items([_photo(size=len(data))], tmp_path))
    finally:
        worker.shutdown()

    done = [m for m in list(worker.ui_q.queue)
            if m[0] == "download_done"][-1]
    assert done[2] == 0 and done[3] == 1
    assert done[4] is not None, "有失败时应生成报告，供报告窗口重试"
    report = SaveReport.load(Path(done[4]))
    assert report.source == "api"
    assert report.failed_entries
    assert report.entries[0].status == "failed"


def test_fetch_original_rejects_oversized_by_metadata() -> None:
    worker = oc.Worker(queue.Queue())
    try:
        client = _FakeClient(b"")
        worker.client = client
        with pytest.raises(oc.OriginalTooLargeError):
            asyncio.run(worker.fetch_original(
                _photo(size=oc.VIEWER_MAX_BYTES + 1)))
        assert client.calls == 0, "超限时不应发起下载"
    finally:
        worker.shutdown()


def test_fetch_original_decodes_image() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (3, 2), "red").save(buf, "PNG")
    data = buf.getvalue()
    worker = oc.Worker(queue.Queue())
    try:
        worker.client = _FakeClient(data)
        img = asyncio.run(worker.fetch_original(_photo(size=len(data))))
        assert img is not None
        assert img.size == (3, 2)
        assert img.mode == "RGB"
    finally:
        worker.shutdown()


def test_fetch_original_skips_video_and_requires_client() -> None:
    worker = oc.Worker(queue.Queue())
    try:
        assert asyncio.run(worker.fetch_original(
            _photo(kind="video"))) is None
        with pytest.raises(RuntimeError):
            asyncio.run(worker.fetch_original(_photo()))
    finally:
        worker.shutdown()


def test_fetch_preview_decodes_image() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (5, 4), "green").save(buf, "PNG")
    data = buf.getvalue()
    worker = oc.Worker(queue.Queue())
    try:
        worker.client = _FakeClient(data)
        img = asyncio.run(worker.fetch_preview(_photo(size=100)))
        assert img is not None
        assert img.size == (5, 4)
        assert asyncio.run(worker.fetch_preview(
            _photo(kind="video"))) is None
    finally:
        worker.shutdown()


def test_fetch_original_reports_progress() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(buf, "PNG")
    data = buf.getvalue()
    seen: list[tuple[int, int | None]] = []

    class _ProgressClient:
        async def download_media(self, _msg, file=None,
                                 progress_callback=None, **_kw):
            if progress_callback is not None:
                progress_callback(5, 10)
                progress_callback(10, 10)
            file.write(data)
            return file

    worker = oc.Worker(queue.Queue())
    try:
        worker.client = _ProgressClient()
        img = asyncio.run(worker.fetch_original(
            _photo(size=len(data)),
            progress_cb=lambda current, total: seen.append((current, total))))
        assert img is not None
        assert seen == [(5, 10), (10, 10)]
    finally:
        worker.shutdown()


def test_fetch_original_aborts_when_unknown_size_exceeds_limit(monkeypatch) -> None:
    """体积未知时也不能无界下载：超过上限应立即中止并抛特定异常。"""
    monkeypatch.setattr(oc, "VIEWER_MAX_BYTES", 10)

    class _OversizedClient:
        async def download_media(self, _msg, file=None,
                                 progress_callback=None, **_kw):
            file.write(b"x" * 11)
            return file

    worker = oc.Worker(queue.Queue())
    try:
        worker.client = _OversizedClient()
        with pytest.raises(oc.OriginalTooLargeError):
            asyncio.run(worker.fetch_original(_photo(size=None)))
    finally:
        worker.shutdown()


def test_fetch_original_times_out(monkeypatch) -> None:
    """断网时底层连接可能长时间不返回：必须有明确超时，界面才能提示重试。"""
    monkeypatch.setattr(oc, "VIEWER_DOWNLOAD_TIMEOUT", 0.05)

    class _SlowClient:
        async def download_media(self, _msg, file=None, **_kw):
            await asyncio.sleep(10)
            return file

    worker = oc.Worker(queue.Queue())
    try:
        worker.client = _SlowClient()
        with pytest.raises(oc.OriginalTimeoutError):
            asyncio.run(worker.fetch_original(_photo(size=100)))
    finally:
        worker.shutdown()
