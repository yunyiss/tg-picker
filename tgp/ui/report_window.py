"""保存报告窗口：展示每条媒体的保存结果，并提供重试失败项入口。

两模式共用。报告本身由 ``tgp.core.save_report.SaveReport`` 生成，本窗口只负责
展示与动作，不参与保存流程。
"""
from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from tgp import ui_kit
from tgp.core.save_report import ReportEntry, SaveReport
from tgp.i18n import t
from tgp.ui.style import BG, FG, PANEL, SUB
from tgp.ui_kit import FONT, human_size

_STATUS_KEYS = {
    "ok": "report.status_ok",
    "failed": "report.status_failed",
    "cancelled": "report.status_cancelled",
    "skipped": "report.status_skipped",
}


def _status_text(status: str) -> str:
    key = _STATUS_KEYS.get(status)
    if key is None:
        return status
    return t(key)


def _format_entry(entry: ReportEntry) -> str:
    parts = [f"[{_status_text(entry.status)}] {entry.name}"]
    if entry.size is not None:
        parts.append(human_size(entry.size))
    if entry.elapsed_ms is not None:
        parts.append(f"{entry.elapsed_ms} ms")
    if entry.sha256:
        parts.append(entry.sha256[:12])
    if entry.output_path:
        parts.append(entry.output_path)
    if entry.error:
        parts.append(entry.error)
    return "  ".join(parts)


def report_log_lines(report: SaveReport) -> list[str]:
    """把报告压缩成适合日志抽屉展示的几行（只列非成功项）。"""
    lines = [t("report.log_summary", ok=report.ok_count,
               fail=len(report.failed_entries), skipped=report.skipped_count,
               cancelled=report.cancelled_count)]
    for entry in report.entries:
        if entry.status == "ok":
            continue
        lines.append(t("report.log_entry", status=_status_text(entry.status),
                       name=entry.name, error=entry.error or ""))
    return lines


class ReportWindow(tk.Toplevel):
    """显示一次保存报告；可选地把失败项交给重试回调。"""

    def __init__(
        self,
        master: tk.Misc,
        report: SaveReport,
        *,
        on_retry: Callable[[list[str]], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.report = report
        self._on_retry = on_retry
        self.title(t("report.title"))
        self.configure(bg=BG)
        self.geometry("820x480")
        self.minsize(560, 320)
        try:
            self.transient(master)
        except tk.TclError:
            pass

        source_key = "report.source_cache" if report.source == "cache" else "report.source_api"
        header = tk.Label(
            self,
            text=t("report.summary", source=t(source_key), ok=report.ok_count,
                   fail=len(report.failed_entries), cancelled=report.cancelled_count,
                   skipped=report.skipped_count),
            bg=PANEL, fg=FG, anchor="w", padx=14, pady=10,
            font=(FONT, 10, "bold"),
        )
        header.pack(fill="x")
        self._header = header

        body = tk.Frame(self, bg=BG)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        self.txt = tk.Text(
            body, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", bd=0,
            wrap="none", font=(FONT, 9), padx=10, pady=8,
        )
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=scroll.set)
        self.txt.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        lines = [_format_entry(e) for e in report.entries]
        if report.path is not None:
            lines.append("")
            lines.append(t("report.saved", path=report.path))
        self.txt.insert("1.0", "\n".join(lines) if lines else "-")
        self.txt.configure(state="disabled")

        bar = ttk.Frame(self, style="TFrame")
        bar.pack(fill="x", padx=12, pady=(0, 12))
        failed_ids = [e.item_id for e in report.failed_entries]
        if failed_ids and on_retry is not None:
            ttk.Button(
                bar, text=t("report.retry_failed", n=len(failed_ids)),
                command=lambda: self._retry(failed_ids),
            ).pack(side="left")
        ttk.Button(bar, text=t("report.open_dir"), command=self._open_dir).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar, text=t("report.close"), command=self.destroy).pack(side="right")

    def _retry(self, item_ids: list[str]) -> None:
        if self._on_retry is None:
            return
        self.destroy()
        self._on_retry(item_ids)

    def _open_dir(self) -> None:
        target = self.report.path.parent if self.report.path is not None else None
        if target is None or ui_kit.open_folder(target):
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(str(target))
        except tk.TclError:
            pass
        self._header.configure(text=t("report.open_failed"))
        self._header.configure(fg=SUB)
