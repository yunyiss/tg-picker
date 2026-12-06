"""保存报告（manifest）纯逻辑测试：写入、读取、哈希与重名处理。"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

from tgp.core.save_report import SaveReport


def test_report_roundtrip_and_counts(tmp_path: Path) -> None:
    report = SaveReport("cache")
    report.add("rel/a.jpg", "a.jpg", "ok", output_path=str(tmp_path / "a.jpg"),
               size=3, sha256="abc123", elapsed_ms=12)
    report.add("rel/b.jpg", "b.jpg", "failed", error="OSError: disk full")
    report.add("rel/c.jpg", "c.jpg", "cancelled")
    path = report.write(tmp_path)
    assert path is not None and path.name.startswith("save-report-")

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert raw["source"] == "cache"
    assert len(raw["entries"]) == 3

    loaded = SaveReport.load(path)
    assert loaded.source == "cache"
    assert loaded.ok_count == 1
    assert len(loaded.failed_entries) == 1
    assert loaded.cancelled_count == 1
    assert loaded.failed_entries[0].error == "OSError: disk full"


def test_report_has_issues_only_when_not_all_ok(tmp_path: Path) -> None:
    report = SaveReport("cache")
    report.add("a", "a.jpg", "ok")
    assert not report.has_issues, "全部成功时不应生成报告文件"
    report.add("b", "b.jpg", "skipped")
    assert report.has_issues
    report.add("c", "c.jpg", "cancelled")
    assert report.has_issues


def test_report_sha256_file(tmp_path: Path) -> None:
    target = tmp_path / "x.bin"
    target.write_bytes(b"hello")
    assert SaveReport.sha256_file(target) == hashlib.sha256(b"hello").hexdigest()


def test_report_empty_is_not_written(tmp_path: Path) -> None:
    assert SaveReport("api").write(tmp_path) is None


def test_report_same_second_gets_unique_filename(tmp_path: Path) -> None:
    started = datetime(2026, 1, 2, 3, 4, 5)
    first = SaveReport("cache")
    first.started_at = started
    first.add("a", "a.jpg", "ok")
    second = SaveReport("cache")
    second.started_at = started
    second.add("b", "b.jpg", "ok")

    p1 = first.write(tmp_path)
    p2 = second.write(tmp_path)
    assert p1 is not None and p2 is not None
    assert p1 != p2
    assert p2.name.endswith("-1.json")
