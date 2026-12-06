"""保存报告窗口的轻量 GUI 回归。"""
from __future__ import annotations

import pytest

from tgp.core.save_report import SaveReport
from tgp.ui.report_window import ReportWindow


@pytest.mark.gui
def test_report_window_shows_entries_and_retries(tk_root, tmp_path):
    report = SaveReport("cache")
    report.add("rel/a.jpg", "a.jpg", "ok", output_path=str(tmp_path / "a.jpg"), size=3)
    report.add("rel/b.jpg", "b.jpg", "failed", error="disk full")
    report.path = tmp_path / "save-report.json"

    calls: list[list[str]] = []
    win = ReportWindow(tk_root, report, on_retry=lambda ids: calls.append(ids))
    try:
        tk_root.update()
        text = win.txt.get("1.0", "end")
        assert "a.jpg" in text and "b.jpg" in text
        win._retry(["rel/b.jpg"])
        assert calls == [["rel/b.jpg"]]
    finally:
        try:
            win.destroy()
        except Exception:
            pass
