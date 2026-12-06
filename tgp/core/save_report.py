"""保存报告（manifest）：记录每条媒体的保存结果。

报告只落在用户指定的输出目录，包含源、条目标识、输出路径、大小、SHA-256、
状态、失败原因与耗时；不写凭据、消息正文或任何会话数据。

本模块不依赖 Tk，缓存模式与 API 模式共用；写入采用同目录临时文件 + 原子替换。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

REPORT_VERSION = 1
_HASH_CHUNK = 1 << 20


@dataclass
class ReportEntry:
    """一条保存结果。"""

    item_id: str
    name: str
    status: str                    # ok / failed / cancelled
    output_path: str | None = None
    size: int | None = None
    sha256: str | None = None
    error: str | None = None
    elapsed_ms: int | None = None


@dataclass
class SaveReport:
    """一次保存任务的报告；可先累积条目，结束后 :meth:`write` 落盘。"""

    source: str                    # cache / api
    entries: list[ReportEntry] = field(default_factory=list)
    started_at: datetime = field(default_factory=datetime.now)
    finished_at: datetime | None = None
    path: Path | None = None

    def add(
        self,
        item_id: str,
        name: str,
        status: str,
        *,
        output_path: str | None = None,
        size: int | None = None,
        sha256: str | None = None,
        error: str | None = None,
        elapsed_ms: int | None = None,
    ) -> None:
        self.entries.append(ReportEntry(
            item_id=str(item_id), name=str(name), status=status,
            output_path=output_path, size=size, sha256=sha256,
            error=error, elapsed_ms=elapsed_ms,
        ))

    @property
    def ok_count(self) -> int:
        return sum(1 for e in self.entries if e.status == "ok")

    @property
    def failed_entries(self) -> list[ReportEntry]:
        return [e for e in self.entries if e.status == "failed"]

    @property
    def cancelled_count(self) -> int:
        return sum(1 for e in self.entries if e.status == "cancelled")

    @property
    def skipped_count(self) -> int:
        return sum(1 for e in self.entries if e.status == "skipped")

    @property
    def has_issues(self) -> bool:
        """是否有失败/跳过/取消等非成功条目。

        全部成功时不写报告文件，避免在输出目录留下大量 JSON；只有需要排查或
        重试时才落盘并弹出报告窗口。
        """
        return any(e.status != "ok" for e in self.entries)

    def write(self, out_dir: Path) -> Path | None:
        """把报告写到 out_dir；没有条目时返回 None。"""
        if not self.entries:
            return None
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        self.finished_at = datetime.now()
        stamp = self.started_at.strftime("%Y%m%d-%H%M%S")
        path = out_dir / f"save-report-{stamp}.json"
        for n in range(1, 1000):
            if not path.exists():
                break
            path = out_dir / f"save-report-{stamp}-{n}.json"
        else:  # pragma: no cover - 同一秒内 1000 份报告几乎不可能
            raise OSError(f"cannot allocate report filename in {out_dir}")

        payload = {
            "version": REPORT_VERSION,
            "source": self.source,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "finished_at": self.finished_at.isoformat(timespec="seconds"),
            "entries": [asdict(e) for e in self.entries],
        }
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(out_dir))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, path)
        finally:
            try:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            except OSError:
                pass
        self.path = path
        return path

    @classmethod
    def load(cls, path: Path) -> SaveReport:
        """读取一份已落盘报告（供报告窗口/重试使用）。"""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        report = cls(source=str(data.get("source", "")))
        started = data.get("started_at")
        if isinstance(started, str):
            try:
                report.started_at = datetime.fromisoformat(started)
            except ValueError:
                pass
        for raw in data.get("entries", []):
            if not isinstance(raw, dict):
                continue
            report.entries.append(ReportEntry(
                item_id=str(raw.get("item_id", "")),
                name=str(raw.get("name", "")),
                status=str(raw.get("status", "")),
                output_path=raw.get("output_path"),
                size=raw.get("size"),
                sha256=raw.get("sha256"),
                error=raw.get("error"),
                elapsed_ms=raw.get("elapsed_ms"),
            ))
        report.path = Path(path)
        return report

    @staticmethod
    def sha256_file(path: Path) -> str:
        """计算文件 SHA-256；读取失败由调用方处理。"""
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(_HASH_CHUNK):
                digest.update(chunk)
        return digest.hexdigest()
