"""去重索引与保存跳过逻辑的纯逻辑测试。"""
from __future__ import annotations

import asyncio
import queue
from datetime import datetime
from pathlib import Path

from tgp.core import cache_source as cs
from tgp.core import online_core as oc
from tgp.core.dedupe import DedupeIndex, item_key
from tgp.core.save_report import SaveReport


class _ChunkReader:
    """桩：把固定明文分块返回，避免依赖真实 tdata。"""

    def __init__(self, data: bytes, calls: list[str] | None = None) -> None:
        self.data = data
        self.calls = calls if calls is not None else []

    def iter_decrypted(self, path: Path, chunk_size: int = 1 << 20):
        self.calls.append(str(path))
        yield self.data


def _cache_item(rel: str, size: int = 5) -> cs.MediaItem:
    entry = cs.CacheEntry(
        cache_path=Path(rel), rel=rel, label="cache",
        mtime=datetime(2026, 1, 2, 3, 4, 5).timestamp(),
        enc_size=size, kind="image", ext=".jpg", size=size, thumb_key=rel[:8],
    )
    return cs.MediaItem(entry=entry)


def test_index_roundtrip_and_identity(tmp_path: Path):
    path = tmp_path / "dedupe.json"
    saved = tmp_path / "a.jpg"
    saved.write_bytes(b"x")
    index = DedupeIndex.load(path)
    assert not index.is_known("cache", "a", 10)
    index.record("cache", "a", 10, "abc", "a.jpg", output_path=str(saved))
    index.save()

    loaded = DedupeIndex.load(path)
    assert loaded.is_known("cache", "a", 10)
    assert loaded.digest_known("abc")
    assert loaded.existing_path("abc") == str(saved)
    assert not loaded.digest_known("zzz")
    assert item_key("cache", "a", 10) == "cache|a|10"

    # 用户手动删掉输出文件后，不应再被历史记录跳过
    saved.unlink()
    assert not loaded.is_known("cache", "a", 10)
    assert not loaded.digest_known("abc")
    assert loaded.existing_path("abc") is None


def test_cache_save_skips_identity_and_digest(tmp_path: Path):
    index = DedupeIndex.load(tmp_path / "dedupe.json")
    reader = _ChunkReader(b"hello")
    a, b = _cache_item("a"), _cache_item("b")
    report = SaveReport("cache")

    ok, fail = cs.save_items(
        [a, b], tmp_path / "out", Path("tdata"), "", reader=reader,
        report=report, dedupe=index, skip_known=True)
    assert (ok, fail) == (1, 0)
    assert [e.status for e in report.entries] == ["ok", "skipped"]
    files = list((tmp_path / "out").glob("*.jpg"))
    assert len(files) == 1, "内容重复的第二份应被删除"

    # 再保存一次：身份命中，不应再解密
    calls = reader.calls.copy()
    report2 = SaveReport("cache")
    ok2, _ = cs.save_items(
        [a], tmp_path / "out", Path("tdata"), "", reader=reader,
        report=report2, dedupe=index, skip_known=True)
    assert ok2 == 0
    assert report2.skipped_count == 1
    assert reader.calls == calls, "已记录的身份不应再次解密"

    # 手动删除输出文件后，再保存应重新写出，而不是永久跳过
    for f in (tmp_path / "out").glob("*.jpg"):
        f.unlink()
    report3 = SaveReport("cache")
    ok3, fail3 = cs.save_items(
        [a], tmp_path / "out", Path("tdata"), "", reader=reader,
        report=report3, dedupe=index, skip_known=True)
    assert (ok3, fail3) == (1, 0)
    assert report3.skipped_count == 0
    assert list((tmp_path / "out").glob("*.jpg")), "删除后应能重新保存"


def _api_item(msg_id: int, size: int) -> oc.MediaItem:
    return oc.MediaItem(
        msg_id=msg_id, date=datetime(2026, 1, 2), kind="photo", size=size,
        file_name=None, mime="image/jpeg", msg=object())


class _FakeClient:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.calls = 0

    async def download_media(self, _msg, file=None, **_kw):
        self.calls += 1
        file.write(self.data)
        return file


def test_api_download_skips_duplicate_content(tmp_path: Path):
    data = b"hello"
    worker = oc.Worker(queue.Queue())
    index = DedupeIndex.load(tmp_path / "dedupe.json")
    try:
        worker.client = _FakeClient(data)
        asyncio.run(worker.download_items(
            [_api_item(1, len(data)), _api_item(2, len(data))], tmp_path / "out",
            dedupe=index, skip_known=True))
    finally:
        worker.shutdown()

    messages = list(worker.ui_q.queue)
    done = next(m for m in messages if m[0] == "download_done")
    assert done[2] == 1 and done[3] == 0          # ok / fail
    report = SaveReport.load(Path(done[4]))
    assert [e.status for e in report.entries] == ["ok", "skipped"]
    assert len(list((tmp_path / "out").glob("*.jpg"))) == 1


def test_api_download_resaves_after_output_deleted(tmp_path: Path):
    data = b"hello"
    worker = oc.Worker(queue.Queue())
    index = DedupeIndex.load(tmp_path / "dedupe.json")
    item = _api_item(1, len(data))
    try:
        worker.client = _FakeClient(data)
        asyncio.run(worker.download_items(
            [item], tmp_path / "out", dedupe=index, skip_known=True))
        for f in (tmp_path / "out").glob("*.jpg"):
            f.unlink()
        asyncio.run(worker.download_items(
            [item], tmp_path / "out", dedupe=index, skip_known=True))
    finally:
        worker.shutdown()

    messages = list(worker.ui_q.queue)
    done = [m for m in messages if m[0] == "download_done"][-1]
    assert done[2] == 1 and done[3] == 0
    assert list((tmp_path / "out").glob("*.jpg")), "删除后应能重新下载"
