"""cache_source 自检：定位解密内核、派生 LocalKey、枚举/解密/嗅探、索引读写。

除索引与命名外都需要真实 tdata（用 ``tdata_dir`` fixture，缺失即 skip）。
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

import pytest

from tgp.core import cache_source as cs


def test_find_decryptor_src_points_to_vendor():
    """解密内核应能定位到项目内置的 _vendor（保证自包含，不依赖外部目录）。"""
    src = cs.find_decryptor_src()
    assert src is not None, "找不到解密模块（应存在 _vendor/tg_scoop）"
    assert (src / "tg_scoop" / "cache_decryptor.py").is_file()


def test_default_cache_name_format():
    """默认文件名形如 tg_日期_时间_哈希8位.扩展名，且不依赖真实 tdata。"""
    entry = cs.CacheEntry(
        cache_path=Path("dummy"), rel="1/0/0s", label="cache",
        mtime=datetime(2026, 10, 10, 1, 50, 25).timestamp(),
        enc_size=1, kind="image", ext=".jpg", size=1,
        thumb_key="abcdef1234567890",
    )
    name = cs.default_cache_name(entry)
    assert re.fullmatch(r"tg_\d{8}_\d{6}_abcdef12\.jpg", name), name


def test_sniff_recognizes_media_types():
    """类型嗅探按文件头判断，不依赖真实数据。"""
    assert cs.sniff(b"\xff\xd8\xff\xe0" + b"\x00" * 8) == ("image", ".jpg")
    assert cs.sniff(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8) == ("image", ".png")
    assert cs.sniff(b"\x00\x00\x00\x18ftypmp42") == ("video", ".mp4")
    assert cs.sniff(b"\x00\x00\x00\x18ftypqt  ") == ("video", ".mov")
    assert cs.sniff(b"RIFF\x00\x00\x00\x00AVI ") == ("video", ".avi")
    # EBML 容器：webm / mkv 靠 DocType 区分（缺失时默认 mkv），这样才能分别勾选
    assert cs.sniff(b"\x1a\x45\xdf\xa3" + b"\x00" * 20 + b"webm") == ("video", ".webm")
    assert cs.sniff(b"\x1a\x45\xdf\xa3" + b"\x00" * 20 + b"matroska") == ("video", ".mkv")
    assert cs.sniff(b"\x1a\x45\xdf\xa3" + b"\x00" * 40) == ("video", ".mkv")
    assert cs.sniff(b"not-a-media!") is None


def test_local_key_and_cache_roots(tdata_dir: Path):
    """能派生 LocalKey 并找到缓存根目录（只读，不修改 tdata）。"""
    reader = cs.CacheReader(tdata_dir)
    roots = reader.cache_roots()
    assert roots, "没有找到缓存目录"
    assert all(r.is_dir() for r in roots)


def test_enumerate_decrypt_sniff_and_thumb(tdata_dir: Path):
    """枚举缓存文件，抽样解密 + 嗅探 + 生成缩略图（图片应能出图）。"""
    reader = cs.CacheReader(tdata_dir)
    entries = reader.entries()
    assert entries, "没枚举到缓存文件"

    ok = fail = thumbs = 0
    for ent in entries[:400]:
        try:
            data = reader.decrypt(ent.cache_path)
        except Exception:
            fail += 1
            continue
        hit = cs.sniff(data)
        if hit is None:
            continue
        kind, _ext = hit
        ok += 1
        if thumbs == 0 and kind == "image":
            if cs.make_thumb(data, kind) is not None:
                thumbs += 1

    assert ok > 0, "一个媒体都没解出来"
    assert fail == 0, f"有解密失败：{fail}"
    assert thumbs > 0, "缩略图一张都没生成"


def test_index_roundtrip_and_invalidation(tdata_dir: Path, tmp_path: Path):
    """索引读写正常；tdata 路径变化后索引应失效。"""
    index_path = tmp_path / "idx.json"
    entries = {"x": {"kind": "image", "ext": ".jpg", "size": 1, "mtime": 1.0}}

    cs.save_index(index_path, tdata_dir, entries)
    got = cs.load_index(index_path, tdata_dir)
    assert got.get("x", {}).get("kind") == "image", got

    other = tmp_path / "别的tdata"
    assert cs.load_index(index_path, other) == {}, "tdata 路径变化后索引应失效"


def test_corrupt_index_falls_back_to_empty(tmp_path: Path):
    """索引文件损坏时应安全回退为空 dict，而不是抛错。"""
    bad = tmp_path / "bad.json"
    bad.write_text("{ 这不是合法 JSON", encoding="utf-8")
    assert cs.load_index(bad, tmp_path) == {}


def test_index_skips_malformed_records(tmp_path: Path):
    """单条索引记录字段损坏时只跳过该条，不能拖垮整次扫描。"""
    index_path = tmp_path / "idx.json"
    index_path.write_text(json.dumps({
        "tdata": str(tmp_path),
        "entries": {
            "ok": {"kind": "image", "ext": ".jpg", "size": 1, "mtime": 1.0},
            "bad_size": {"kind": "image", "ext": ".jpg", "size": None, "mtime": 1.0},
            "bad_mtime": {"kind": "image", "ext": ".jpg", "size": 1, "mtime": "x"},
            "bad_kind": {"kind": 3, "ext": ".jpg", "size": 1, "mtime": 1.0},
            "not_dict": 3,
        },
    }), encoding="utf-8")
    got = cs.load_index(index_path, tmp_path)
    assert set(got) == {"ok"}
    assert got["ok"]["mtime"] == 1.0


def test_entries_reports_cache_root_enumeration_error(tmp_path: Path, monkeypatch):
    """缓存根枚举失败不能被静默当成空目录；记录错误供界面提示并保留旧索引。"""
    reader = object.__new__(cs.CacheReader)
    reader.tdata = tmp_path

    def boom(_root):
        raise OSError("permission denied")
        yield  # pragma: no cover

    reader._iter_cache_files = boom
    monkeypatch.setattr(cs.CacheReader, "cache_roots",
                        lambda _self: [tmp_path / "cache"])
    assert reader.entries() == []
    assert reader.entries_errors
    assert "permission denied" in reader.entries_errors[0]


def test_prepare_keeps_index_when_cache_root_fails(tmp_path: Path, monkeypatch):
    """目录读取失败时本次结果不完整，不能覆盖旧索引。"""
    class _FakeReader:
        entries_errors = ["cache: PermissionError: denied"]

        def entries(self):
            return []

    monkeypatch.setattr(cs, "get_reader", lambda *_a, **_k: _FakeReader())
    saved: list[tuple] = []
    monkeypatch.setattr(cs, "save_index", lambda *a, **_k: saved.append(a))

    entries, stats = cs.prepare(tmp_path, "", tmp_path / "idx", tmp_path / "thumbs")
    assert entries == []
    assert stats["entries_errors"]
    assert saved == [], "枚举失败时不应写入新索引"


def test_prepare_marks_cancelled_scan(tmp_path: Path, monkeypatch):
    """取消扫描必须带标记返回，界面才能显示已取消而不是读取完成。"""
    class _FakeReader:
        entries_errors: list[str] = []

        def entries(self):
            return []

    monkeypatch.setattr(cs, "get_reader", lambda *_a, **_k: _FakeReader())
    cancel = threading.Event()
    cancel.set()
    entries, stats = cs.prepare(
        tmp_path, "", tmp_path / "idx", tmp_path / "thumbs", cancel_event=cancel)
    assert entries == []
    assert stats.get("cancelled") is True


def test_tdata_is_read_only(tdata_dir: Path, tmp_path: Path):
    """读取缓存不得改动 tdata 内任何文件（用 binlog 的 mtime 校验）。

    索引与缩略图一律写到 tmp_path，**绝不**落到 tdata 里面。
    """
    binlog = tdata_dir / "user_data" / "cache" / "1" / "binlog"
    if not binlog.exists():
        pytest.skip("该 tdata 没有 binlog，无法校验只读性")
    before = binlog.stat().st_mtime
    cs.prepare(
        tdata_dir, "",
        index_path=tmp_path / "readonly_idx.json",
        thumb_dir=tmp_path / "readonly_thumbs",
    )
    assert binlog.stat().st_mtime == before, "binlog 被改动了（应当只读）"


def test_get_reader_reuses_same_instance(tdata_dir: Path, monkeypatch):
    """同一 ``(tdata, passcode)`` 复用同一个 CacheReader（避免重复派生 LocalKey）。

    回归：扫描内部（``prepare``）与 GUI 扫描完成后回填 reader 曾各自新建一次
    ``CacheReader``，使 PBKDF2 的 LocalKey 派生白跑两遍。
    """
    calls: list[tuple[str, str]] = []
    real = cs.CacheReader

    def counting(tdata, passcode=""):
        calls.append((str(tdata), passcode))
        return real(tdata, passcode)

    monkeypatch.setattr(cs, "CacheReader", counting)
    monkeypatch.setattr(cs, "_READER_CACHE", {})

    r1 = cs.get_reader(tdata_dir, "")
    r2 = cs.get_reader(tdata_dir, "")
    assert r1 is r2, "同一 (tdata, passcode) 应复用同一个 reader"
    assert len(calls) == 1, f"LocalKey 应只派生一次，实际 {len(calls)} 次：{calls}"


def test_video_thumb_streams_chunks_and_cleans_temp(tmp_path: Path, monkeypatch):
    """视频缩略图应把分块明文流式写入临时文件，而不是先拼成完整 bytes。"""
    seen: dict[str, object] = {}

    def fake_extract(path: str):
        seen["data"] = Path(path).read_bytes()
        seen["exists_during"] = Path(path).exists()
        return None

    monkeypatch.setattr(cs, "_extract_video_frame", fake_extract)
    result = cs.make_video_thumb_from_chunks((b"abc", b"def"), temp_dir=tmp_path)

    assert result is None
    assert seen["data"] == b"abcdef"
    assert seen["exists_during"] is True
    assert list(tmp_path.iterdir()) == [], "临时文件应被清理"


def test_video_thumb_cleans_temp_when_chunks_fail(tmp_path: Path):
    """分块迭代中途抛异常时，临时文件也必须被清理。"""

    def bad_chunks():
        yield b"abc"
        raise OSError("simulated decrypt failure")

    with pytest.raises(OSError):
        cs.make_video_thumb_from_chunks(bad_chunks(), temp_dir=tmp_path)
    assert list(tmp_path.iterdir()) == [], "失败时不应留下临时文件"


def test_prepare_progress_callback_passes_counts_only(tdata_dir: Path, tmp_path: Path):
    """回归（P1-6）：领域层只回传进度数字，不拼装面向用户的文案。

    ``prepare`` 的 progress_cb 应始终以 ``(done, total)`` 两个参数回调；旧行为
    多传一个已格式化好的文案，界面便无法随语言切换重渲染这条进度。
    """
    seen: list[tuple] = []
    cancel = threading.Event()

    def progress(*args):
        seen.append(args)
        cancel.set()          # 只需验证回调签名，不必把整份 tdata 扫完

    cs.prepare(
        tdata_dir, "",
        index_path=tmp_path / "prog_idx.json",
        thumb_dir=tmp_path / "prog_thumbs",
        progress_cb=progress,
        cancel_event=cancel,
    )
    assert seen, "prepare 未回调进度"
    assert all(len(a) == 2 for a in seen), (
        f"进度回调应只传 (done, total)，实际参数个数：{sorted({len(a) for a in seen})}"
    )


def test_job_window_never_submits_everything_at_once():
    """回归（内存峰值）：`_JobWindow` 只能"消费一个补一个"，不得一次性提交全部待办。

    以前是 ``{idx: pool.submit(...) for idx in jobs}``：超大缓存会瞬间创建成千上万个
    future（线程数虽受 ``max_workers`` 限制，但 future 与任务闭包本身占内存）。这里用
    桩线程池直接盯住"在途数量 ≤ 窗口大小"这条性质。
    """

    class _StubFuture:
        def result(self) -> dict:
            return {"status": "ok"}

    class _StubPool:
        def __init__(self) -> None:
            self.submitted: list[int] = []

        def submit(self, fn, idx: int) -> _StubFuture:
            self.submitted.append(idx)
            return _StubFuture()

    jobs = list(range(20))
    pool = _StubPool()
    window = cs._JobWindow(pool, lambda i: None, jobs, 4)

    window.fill()
    assert pool.submitted == [0, 1, 2, 3], (
        f"预填应恰好填满窗口，而不是一次提交全部：{pool.submitted}"
    )

    taken = 0
    for idx in jobs:
        window.take(idx)
        taken += 1
        assert len(pool.submitted) - taken <= 4, "在途任务数不得超过窗口大小"
    assert pool.submitted == jobs, "最终每个待办都应被提交过"


def test_oversized_media_raises_specific_error(tdata_dir: Path, monkeypatch):
    """LOG-1：明文超过 ``MAX_DECRYPT_BYTES`` 时抛 ``MediaTooLargeError``（``CacheError`` 子类）。

    单列类型是为了让界面能把"体积过大"与其它解密失败区分开、给出针对性提示；
    仍是 ``CacheError`` 子类，故既有 ``except CacheError`` 处理保持兼容。
    """
    monkeypatch.setattr(cs, "MAX_DECRYPT_BYTES", 1)      # 任何非空文件都算"过大"
    reader = cs.CacheReader(tdata_dir)
    entry = reader.entries()[0]
    with pytest.raises(cs.MediaTooLargeError) as excinfo:
        reader.decrypt(entry.cache_path)
    assert isinstance(excinfo.value, cs.CacheError)
    with pytest.raises(cs.MediaTooLargeError):
        next(reader.iter_decrypted(entry.cache_path))


def test_iter_decrypted_matches_whole_decrypt(tdata_dir: Path):
    """LOG-2：分块解密与整份解密逐字节一致（导出改流式后输出不变）。"""
    reader = cs.CacheReader(tdata_dir)
    checked = 0
    for entry in reader.entries()[:40]:
        whole = reader.decrypt(entry.cache_path)
        assert b"".join(reader.iter_decrypted(entry.cache_path)) == whole, entry.rel
        checked += 1
    assert checked > 0, "没有可校验的缓存文件"


def test_process_one_logs_failure_reason(tmp_path: Path):
    """扫描单条失败时必须把**原因**写进日志（此前是静默 ``except``，界面只给计数）。"""

    class _BoomReader:
        def read_head_and_size(self, path):
            raise OSError("模拟读取失败")

    class _Collect(logging.Handler):
        def __init__(self, sink: list[logging.LogRecord]) -> None:
            super().__init__()
            self._sink = sink

        def emit(self, record: logging.LogRecord) -> None:
            self._sink.append(record)

    records: list[logging.LogRecord] = []
    sink = _Collect(records)
    cs._log.addHandler(sink)                      # 直接挂在模块日志器上，不受 propagate 影响
    try:
        entry = cs.CacheEntry(cache_path=Path("dummy"), rel="1/0/0s", label="cache",
                              mtime=0.0, enc_size=1)
        result = cs._process_one(entry, _BoomReader(), tmp_path, "key", None)
    finally:
        cs._log.removeHandler(sink)

    assert result == {"status": "failed"}
    assert any("读取缓存文件失败" in r.getMessage() for r in records), "失败原因应留痕"