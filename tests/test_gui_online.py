"""在线挑选器 GUI 冒烟测试（不联网、不登录）。

覆盖：窗口构建、队列各分支、单元格创建与选中、语言切换、验证码回填。
另有 1 条无需显示器的用例，覆盖 Prompter 等待输入时不阻塞事件循环。
"""
from __future__ import annotations

import asyncio
import datetime
import os
import queue
import stat
import threading
import time

import pytest
from PIL import Image

from tgp import i18n
from tgp.core import online_core as oc
from tgp.ui import online_app as tp


class _FakeMsg:
    """假消息对象：仅用于构造一条 MediaItem。"""

    media = None


@pytest.mark.gui
def test_online_gui_builds_and_handles_messages(tk_root):
    app = tp.App(tk_root)

    # 队列分支：日志 / 忙碌态
    app.ui_q.put(("log", "冒烟测试：日志分支 OK"))
    app.ui_q.put(("busy", True))
    app.ui_q.put(("busy", False))

    # 单元格：创建 + 选中切换 + 计数
    item = tp.MediaItem(msg_id=999,
                        date=datetime.datetime(2026, 10, 10, 1, 2, 3),
                        kind="photo", size=12345, file_name=None,
                        mime="image/jpeg", msg=_FakeMsg())
    app.by_id[item.msg_id] = item
    app.items.append(item)
    app.add_item_cell(item)
    app.columns = 0
    app.relayout()

    app.toggle_item(item)
    assert item.selected is True
    assert "1" in app.b_dl.cget("text"), app.b_dl.cget("text")

    # 语言切换：只调 set_language（不调会写偏好的 on_lang_change）
    i18n.set_language("en")
    assert app.b_dl.cget("text") == "Save selected (1)", app.b_dl.cget("text")
    assert app.l_login.cget("text") == i18n.t("online.login.not_logged")
    i18n.set_language("zh")
    assert app.b_dl.cget("text") == i18n.t("online.download_btn", n=1)

    app.toggle_item(item)
    assert item.selected is False

    # prompt 分支：后台线程索要验证码 → 主线程回填
    result: dict[str, str | None] = {}

    def ask_later() -> None:
        result["v"] = asyncio.run_coroutine_threadsafe(
            app.worker.prompter.ask("code", "online.prompt.code",
                                   phone="+8613800000000"),
            app.worker.loop,
        ).result(timeout=10)

    def answer() -> None:
        app.e_prompt.insert(0, "12345")
        app.on_prompt_submit()

    threading.Thread(target=ask_later, daemon=True).start()
    tk_root.after(1500, answer)
    tk_root.after(20_000, tk_root.quit)          # 兜底，避免测试挂死
    tk_root.after(6000, tk_root.quit)
    tk_root.mainloop()

    assert result.get("v") == "12345", result
    app._on_close()


@pytest.mark.gui
def test_online_grid_virtualizes_large_lists(tk_root):
    """API 模式只应为可见区创建单元格，不能随条目数线性增长。"""
    app = tp.App(tk_root)
    try:
        for i in range(200):
            app.items.append(tp.MediaItem(
                msg_id=i + 1, date=datetime.datetime(2026, 10, 10),
                kind="photo", size=1000, file_name=None,
                mime="image/jpeg", msg=_FakeMsg()))
        app.columns = 0
        app.relayout()
        created = sum(1 for it in app.items if it.cell is not None)
        assert 0 < created < 50, f"应只创建可见单元格，实际创建 {created} 个"

        # 滚到底部：早期条目应被回收，末尾条目应被渲染
        app.canvas.yview_moveto(1.0)
        app.relayout()
        assert app.items[-1].cell is not None, "滚到底部后最后一条应被渲染"
        assert app.items[0].cell is None, "滚出可见区后第一条应被回收"
    finally:
        app._on_close()


def test_prompter_ask_does_not_block_event_loop():
    """回归（P0-2）：等待验证码/密码时，事件循环仍能推进其它协程。

    旧实现直接在事件循环线程上 ``Event.wait``，等待期间整个循环被占住，
    取消信号与其它协程都无法推进。这里在独立线程跑一个事件循环，发起 ask 后
    调度一个"心跳"协程——若循环被阻塞，心跳在 provide 之前永远不会执行。
    """
    ui_q: queue.Queue = queue.Queue()
    prompter = tp.Prompter(ui_q)
    loop = asyncio.new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    try:
        fut = asyncio.run_coroutine_threadsafe(
            prompter.ask("code", "online.prompt.code", phone="+8613800000000"), loop)
        msg = ui_q.get(timeout=5)
        assert msg[0] == "prompt", msg

        beat = threading.Event()

        async def beat_once() -> None:
            beat.set()

        asyncio.run_coroutine_threadsafe(beat_once(), loop)
        assert beat.wait(2), "等待输入时事件循环被阻塞（其它协程无法运行）"

        prompter.provide("12345")
        assert fut.result(timeout=5) == "12345"
    finally:
        loop.call_soon_threadsafe(loop.stop)
        runner.join(timeout=5)


def test_thumb_bytes_bounds_whole_file_fallback():
    """回归（API-1）：末档"整文件兜底"受体积上限约束，且视频/文件不再做整文件兜底。

    视频若不设限，封面取不到时会把 GB 级视频整份读进内存——而拿回的是原视频（不是
    图片，PIL 解不了），纯属白下载。照片的"整份原件"兜底则有意义，但超过
    ``WHOLE_FILE_MAX_BYTES``（或体积未知）也应放弃。
    """

    class FakeClient:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        async def download_media(self, msg, file=None, **kw):
            self.calls.append(dict(kw))
            return None                                         # 无数据 → 继续下一策略

    async def collect(kind: str, size: int | None) -> list[dict]:
        it = tp.MediaItem(msg_id=1, date=datetime.datetime(2026, 10, 10), kind=kind,
                          size=size, file_name=None, mime="", msg=_FakeMsg())
        worker = tp.Worker.__new__(tp.Worker)      # 不启动线程/事件循环，只用 _thumb_bytes
        worker.client = FakeClient()
        assert await worker._thumb_bytes(it) == b""
        return worker.client.calls

    assert asyncio.run(collect("video", 3 << 30)) == [{"thumb": -1}], "视频应只试内嵌封面"
    assert {} not in asyncio.run(collect("file", 1 << 30)), "文件也不做整文件兜底"
    assert {} not in asyncio.run(collect("photo", None)), "照片体积未知 → 不做整文件兜底"
    assert {} not in asyncio.run(collect("photo", tp.WHOLE_FILE_MAX_BYTES + 1)), "超上限应跳过"
    assert asyncio.run(collect("photo", 1024))[-1] == {}, "限内的照片仍可整文件兜底"


def test_download_one_cleans_partial_on_failure(tmp_path):
    """回归（N4）：下载中途失败时，输出目录里绝不能残留半截文件（含 .part）。"""

    class _BoomClient:
        async def download_media(self, msg, file=None, **kw):
            file.write(b"partial-bytes")           # 先落一点，再失败
            raise RuntimeError("network dropped")

    it = tp.MediaItem(msg_id=1, date=datetime.datetime(2026, 10, 10), kind="photo",
                      size=1, file_name="pic.jpg", mime="image/jpeg", msg=_FakeMsg())
    worker = tp.Worker.__new__(tp.Worker)           # 不起线程：只调 _download_one
    worker.client = _BoomClient()
    worker.post = lambda *a, **k: None

    with pytest.raises(RuntimeError):
        asyncio.run(worker._download_one(it, tmp_path))

    assert list(tmp_path.iterdir()) == [], "失败后输出目录应保持干净"


def test_download_one_renames_only_on_success(tmp_path):
    """成功路径：先写 .part，再原子改名；返回最终路径且无 .part 残留。"""

    class _OkClient:
        async def download_media(self, msg, file=None, **kw):
            file.write(b"hello-bytes")
            return None

    it = tp.MediaItem(msg_id=1, date=datetime.datetime(2026, 10, 10), kind="photo",
                      size=1, file_name="pic.jpg", mime="image/jpeg", msg=_FakeMsg())
    worker = tp.Worker.__new__(tp.Worker)
    worker.client = _OkClient()
    worker.post = lambda *a, **k: None

    path = asyncio.run(worker._download_one(it, tmp_path))

    assert path.parent == tmp_path
    assert path.suffix == ".jpg"
    assert path.read_bytes() == b"hello-bytes"
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name], "不应残留 .part"


@pytest.mark.gui
def test_online_double_click_confirms_before_download(tk_root, monkeypatch):
    """回归：双击缩略图必须**先弹确认**；取消则不下单，确认才提交下载。"""
    app = tp.App(tk_root)
    item = tp.MediaItem(msg_id=1, date=datetime.datetime(2026, 10, 10, 1, 2, 3),
                        kind="photo", size=1, file_name="pic.jpg",
                        mime="image/jpeg", msg=_FakeMsg())

    submitted: list[str] = []

    def fake_submit(coro, label=None):
        submitted.append(label)
        coro.close()                      # 避免 "coroutine was never awaited"

    app.worker.submit = fake_submit

    state = {"ret": False}
    messages: list[str] = []

    def fake_ask(title, message, **kw):
        messages.append(str(message))
        return state["ret"]

    monkeypatch.setattr(tp.messagebox, "askyesno", fake_ask)

    # 取消：不发起下载
    app.preview_item(item)
    assert messages, "双击应先弹确认对话框"
    assert str(tp.DEFAULT_OUT) in messages[0], "确认框里应显示目标目录"
    assert submitted == [], "取消确认后不应发起下载"

    # 确认：发起下载
    state["ret"] = True
    app.preview_item(item)
    assert submitted == [i18n.t("online.task.preview")], submitted
    app._on_close()


@pytest.mark.gui
def test_single_save_prompts_when_already_saved(tk_root, monkeypatch):
    """API 单条保存也要做去重提示，不能静默再存一份。"""
    app = tp.App(tk_root)
    item = tp.MediaItem(msg_id=2, date=datetime.datetime(2026, 10, 10),
                        kind="photo", size=1, file_name="dup.jpg",
                        mime="image/jpeg", msg=_FakeMsg())

    class _Known:
        def is_known(self, *_args):
            return True

    monkeypatch.setattr(tp.DedupeIndex, "load_default",
                        classmethod(lambda cls: _Known()))
    seen: list[str] = []
    monkeypatch.setattr(tp.messagebox, "askyesno",
                        lambda title, msg, **kw: seen.append(str(msg)) and False)

    app.preview_item(item)
    expected = i18n.t("dedupe.confirm_single", out=str(tp.DEFAULT_OUT),
                      name=tp.item_name(item))
    assert seen == [expected], seen
    assert app.busy is False
    app._on_close()


@pytest.mark.gui
def test_online_viewer_reuses_cached_original(tk_root):
    """本次运行已加载过原图时，再打开查看器应直接复用，不再请求下载。"""
    app = tp.App(tk_root)
    try:
        item = tp.MediaItem(msg_id=7, date=datetime.datetime(2026, 10, 10),
                            kind="photo", size=100, file_name=None,
                            mime="image/jpeg", msg=_FakeMsg())
        original = Image.new("RGB", (80, 60), "green")
        app._viewer_images.put(item.msg_id, original, True)

        result = app._viewer_thumb(item)
        assert result.image is original
        assert result.original is True
        assert result.note_key is None
        assert app._viewer_can_load(item) is True   # 缓存命中时由 original 标志隐藏按钮
    finally:
        app._on_close()


@pytest.mark.gui
def test_online_viewer_thumb_reports_oversized(tk_root):
    """超过原图上限时，首屏就应带「原图过大」提示，而不是悄悄隐藏按钮。"""
    app = tp.App(tk_root)
    try:
        item = tp.MediaItem(msg_id=1, date=datetime.datetime(2026, 10, 10),
                            kind="photo", size=oc.VIEWER_MAX_BYTES + 1,
                            file_name=None, mime="image/jpeg", msg=_FakeMsg())
        item.thumb = object()
        result = app._viewer_thumb(item)
        assert result.note_key == "viewer.original_too_large"
        assert app._viewer_can_load(item) is False
    finally:
        app._on_close()


@pytest.mark.gui
def test_online_single_done_notifies_viewer(tk_root):
    """查看器内的保存完成后，结果应回到查看器里提示。"""
    app = tp.App(tk_root)

    class _FakeViewer:
        def __init__(self):
            self.calls = []

        def winfo_exists(self):
            return True

        def show_notice(self, key, **kw):
            self.calls.append((key, kw))

        def close(self):
            pass

    viewer = _FakeViewer()
    app.viewer = viewer
    try:
        app._msg_single_done(("single_done", 1, "/tmp/a.jpg", None))
        assert viewer.calls == [("viewer.saved", {"name": "a.jpg"})]
        app._msg_single_done(("single_done", 1, None, "boom"))
        assert viewer.calls[-1] == ("viewer.save_failed", {"detail": "boom"})
    finally:
        app.viewer = None
        app._on_close()


@pytest.mark.gui
def test_online_cancel_viewer_loads(tk_root):
    """关闭/切换查看器时应取消在途的原图与预览请求。"""
    app = tp.App(tk_root)

    class _Future:
        def __init__(self):
            self.cancelled = False

        def done(self):
            return False

        def cancel(self):
            self.cancelled = True

    first, second = _Future(), _Future()
    app._viewer_future = first
    app._viewer_preview_future = second
    try:
        app._cancel_viewer_loads()
        assert first.cancelled and second.cancelled
        assert app._viewer_future is None
        assert app._viewer_preview_future is None
    finally:
        app._on_close()


@pytest.mark.gui
def test_online_open_dir_falls_back_to_clipboard(tk_root, tmp_path, monkeypatch):
    """打开目录失败时回退：把绝对路径写入剪贴板（不弹错、不崩）。"""
    app = tp.App(tk_root)
    out = tmp_path / "picked"
    out.mkdir()
    app.e_out.delete(0, "end")
    app.e_out.insert(0, str(out))
    monkeypatch.setattr(tp.ui_kit, "open_folder", lambda p: False)
    app.on_open_dir()
    assert app.root.clipboard_get() == str(out), "未回退复制绝对路径"
    app._on_close()


@pytest.mark.gui
def test_online_open_dir_warns_when_folder_missing(tk_root, tmp_path, monkeypatch):
    """目录不存在时提示先选目录，且不尝试打开。"""
    app = tp.App(tk_root)
    app.e_out.delete(0, "end")
    app.e_out.insert(0, str(tmp_path / "does-not-exist"))
    warns: list[str] = []
    monkeypatch.setattr(tp.messagebox, "showwarning",
                        lambda *a, **k: warns.append(str(a[-1])))
    opened: list[str] = []
    monkeypatch.setattr(tp.ui_kit, "open_folder",
                        lambda p: (opened.append(str(p)), True)[1])
    app.on_open_dir()
    assert warns, "目录不存在时应弹提示"
    assert opened == [], "目录不存在时不应尝试打开"
    app._on_close()


def test_parse_proxy_variants():
    """代理字符串解析：socks5 / http / 带账号密码 / 省略 scheme / 非法。"""
    assert tp.parse_proxy("") is None
    assert tp.parse_proxy("   ") is None
    assert tp.parse_proxy("127.0.0.1:7897") == ("socks5", "127.0.0.1", 7897)
    assert tp.parse_proxy("socks5://127.0.0.1:7897") == ("socks5", "127.0.0.1", 7897)
    assert tp.parse_proxy("http://127.0.0.1:10809") == ("http", "127.0.0.1", 10809)
    assert tp.parse_proxy("socks5://u:p@127.0.0.1:7897") == (
        "socks5", "127.0.0.1", 7897, True, "u", "p")
    assert tp.parse_proxy("not-a-proxy") is None, "缺端口应视为非法"
    assert tp.parse_proxy("ftp://127.0.0.1:21") is None, "不支持的协议应视为非法"


@pytest.mark.gui
def test_online_login_rejects_bad_proxy(tk_root, monkeypatch):
    """代理格式非法时应提示，且不提交登录任务。"""
    app = tp.App(tk_root)
    app.e_api_id.insert(0, "123")
    app.e_api_hash.insert(0, "x" * 32)
    app.e_phone.insert(0, "+8613800000000")
    app.e_proxy.insert(0, "not-a-proxy")
    warns: list[str] = []
    monkeypatch.setattr(tp.messagebox, "showwarning",
                        lambda *a, **k: warns.append(str(a[-1])))
    submitted: list[str] = []
    app.worker.submit = lambda coro, label=None: (submitted.append(label), coro.close())
    app.on_login()
    assert warns, "非法代理应弹提示"
    assert submitted == [], "非法代理不应提交登录"
    app._on_close()


@pytest.mark.gui
def test_online_load_requires_chat(tk_root, monkeypatch):
    """群/频道为空时应提示——此前会把空串直接提交给加载、用户只看到一条失败日志。"""
    app = tp.App(tk_root)
    app.e_chat.delete(0, "end")
    warns: list[str] = []
    monkeypatch.setattr(tp.messagebox, "showwarning",
                        lambda *a, **k: warns.append(str(a[-1])))
    submitted: list[str] = []
    app.worker.submit = lambda coro, label=None: (submitted.append(label), coro.close())
    app._do_load(more=False)
    assert warns, "空群/频道应弹提示"
    assert submitted == [], "空群/频道不应提交加载"
    app._on_close()


@pytest.mark.gui
def test_online_proxy_row_is_compact(tk_root):
    """代理属于低频项：收在「更多设置」里，提示文字与输入框同组。"""
    app = tp.App(tk_root)
    assert app.e_proxy.winfo_exists()
    assert app.e_proxy.master is app.more_frame
    texts = []

    def _walk(w):
        for c in w.winfo_children():
            if str(c.winfo_class()) == "TLabel":
                texts.append(str(c.cget("text")))
            _walk(c)

    _walk(app._login_frame)
    assert i18n.t("online.login.proxy_hint") in texts, "代理行应有小字提示"
    app._on_close()


@pytest.mark.gui
def test_log_drawer_hides_completely_when_collapsed(tk_root):
    """日志收起时把手与正文都要消失，不能留下黑边。"""
    app = tp.App(tk_root)
    drawer = app.log_drawer
    assert app.shell.logbar.winfo_manager() == ""
    assert drawer._body.winfo_manager() == ""
    assert drawer._grip.winfo_manager() == ""
    drawer.toggle()
    tk_root.update()
    assert app.shell.logbar.winfo_manager() == "pack"
    assert drawer._body.winfo_manager() == "pack"
    assert drawer._grip.winfo_manager() == "pack"
    drawer.toggle()
    tk_root.update()
    assert app.shell.logbar.winfo_manager() == "", "收起后整条日志栏都应移除"
    assert drawer._body.winfo_manager() == ""
    assert drawer._grip.winfo_manager() == ""
    app._on_close()


@pytest.mark.gui
def test_log_drawer_can_be_dragged_taller_and_collapsed(tk_root):
    """手动拖拽：向上变大，拖到底直接收起。"""
    from types import SimpleNamespace
    app = tp.App(tk_root)
    drawer = app.log_drawer
    drawer.toggle()
    tk_root.update()
    start = int(drawer.txt.cget("height"))
    line = drawer._line_px()
    drawer._drag_start(SimpleNamespace(y_root=600))
    drawer._drag_move(SimpleNamespace(y_root=600 - line * 3))
    assert int(drawer.txt.cget("height")) == start + 3, "向上拖应增加行数"
    drawer._drag_move(SimpleNamespace(y_root=6000))
    assert drawer._body.winfo_manager() == "", "拖到底应直接收起"
    assert app.shell.logbar.winfo_manager() == "", "拖到底应整条移除"
    app._on_close()


def test_online_login_button_below_credentials(tk_root):
    """登录按钮在凭据输入框下方；登录状态单独成行，登录后可整块收起。"""
    app = tp.App(tk_root)
    assert app.b_login.master is not app.e_api_id.master, "登录按钮应在凭据输入框下方"
    assert app.b_login.master.master is app.login_form
    assert app.l_login.master is app.login_status, "登录状态应独立于登录表单"
    app._on_close()


@pytest.mark.gui
def test_online_sidebar_switches_after_login(tk_root):
    """未登录只显示账号与保存设置；登录后收起表单并出现加载分组。"""
    app = tp.App(tk_root)
    try:
        load = app.shell.sections["online.section.load"]
        save = app.shell.sections["online.section.save"]
        assert load.winfo_manager() == "", "未登录不应显示加载分组"
        assert save.winfo_manager() == "pack", "保存设置应始终可见"
        assert app.login_form.winfo_manager() == "pack"
        assert app.login_status.winfo_manager() == ""

        app._msg_logged_in(("logged_in", "Alice"))
        tk_root.update_idletasks()
        assert load.winfo_manager() == "pack", "登录后应出现加载分组"
        assert app.login_form.winfo_manager() == "", "登录后表单应收起"
        assert app.login_status.winfo_manager() == "pack"
        assert app.l_login.cget("text") == i18n.t("online.logged_in", who="Alice")

        # 切换账号：表单重新展开，按钮变成「收起」；再点恢复状态行
        assert app.b_switch_account.cget("text") == i18n.t(
            "online.login.switch_account")
        app.b_switch_account.invoke()
        assert app.login_form.winfo_manager() == "pack"
        assert app.b_switch_account.cget("text") == i18n.t("online.login.collapse")
        app.b_switch_account.invoke()
        assert app.login_form.winfo_manager() == ""
    finally:
        app._on_close()


@pytest.mark.gui
def test_online_credentials_fields_align_vertically(tk_root):
    """登录表单统一纵向排布：三个输入框同列对齐、宽度一致。"""
    app = tp.App(tk_root)
    tk_root.update()                     # 需要真实几何
    row1 = app.e_api_id.master
    assert app.e_api_hash.master is row1 and app.e_phone.master is row1
    xs = {app.e_api_id.winfo_x(), app.e_api_hash.winfo_x(), app.e_phone.winfo_x()}
    assert len(xs) == 1, f"三个凭据输入框应左对齐（实际 x={xs}）"
    widths = {app.e_api_id.winfo_width(), app.e_api_hash.winfo_width(),
              app.e_phone.winfo_width()}
    assert len(widths) == 1, f"三个凭据输入框应等宽（实际 {widths}）"
    app._on_close()


@pytest.mark.gui
def test_online_login_passes_parsed_proxy(tk_root, monkeypatch):
    """填了代理时，登录任务应带上解析后的 proxy 参数（保持原功能逻辑）。"""
    app = tp.App(tk_root)
    # 同上：清掉启动时回填的值，避免依赖"本用例排在第几个"
    for entry in (app.e_api_id, app.e_api_hash, app.e_phone, app.e_proxy):
        entry.delete(0, "end")
    app.e_api_id.insert(0, "123")
    app.e_api_hash.insert(0, "y" * 32)
    app.e_phone.insert(0, "+8613800000000")
    app.e_proxy.insert(0, "127.0.0.1:7897")
    captured = {}

    def fake_login(api_id, api_hash, phone, proxy=None):
        captured.update(api_id=api_id, api_hash=api_hash, phone=phone, proxy=proxy)

        async def _noop() -> None:
            return None

        return _noop()

    app.worker.login = fake_login
    app.worker.submit = lambda coro, label=None: coro.close()
    app.on_login()
    assert captured["proxy"] == ("socks5", "127.0.0.1", 7897)
    assert captured["api_id"] == 123
    assert captured["phone"] == "+8613800000000"
    app._on_close()


def test_mask_proxy_hides_credentials():
    """带 user:pass 的代理串在显示 / 记日志前必须掩码（否则密码会落到日志文件里）。"""
    assert tp.mask_proxy("http://user:pass@127.0.0.1:8080") == \
        "http://***:***@127.0.0.1:8080"
    assert tp.mask_proxy("user:pass@1.2.3.4:1080") == "***:***@1.2.3.4:1080"
    assert tp.mask_proxy("socks5://127.0.0.1:7897") == "socks5://127.0.0.1:7897"
    assert tp.mask_proxy("") == ""


def test_harden_session_file_permissions(tmp_path, monkeypatch):
    """会话文件等同登录凭证：写入后应把权限收到 0600（POSIX 可验证；Windows 为 no-op）。"""
    monkeypatch.setattr(oc, "SESSION_PATH", str(tmp_path / "tg_picker_session"))
    oc.harden_session_file()                      # 文件不存在时不应报错

    sess = tmp_path / "tg_picker_session.session"
    sess.write_text("x", encoding="utf-8")
    sess.chmod(0o644)
    oc.harden_session_file()
    assert sess.exists(), "收权限不应影响文件本身"
    if os.name == "posix":
        assert stat.S_IMODE(sess.stat().st_mode) == 0o600, "会话文件权限应收到 0600"


@pytest.mark.gui
def test_api_close_stops_worker_loop(tk_root):
    """回归：关闭窗口应断开连接并停掉后台事件循环（旧实现 loop 永不停止）。"""
    app = tp.App(tk_root)
    assert app.worker.loop.is_running()
    app._on_close()
    deadline = time.time() + 5
    while time.time() < deadline and app.worker.loop.is_running():
        time.sleep(0.05)
    assert not app.worker.loop.is_running(), "关闭后后台事件循环应停止"


@pytest.mark.gui
def test_login_log_line_uses_masked_proxy(tk_root):
    """回归：登录时那条「使用代理」日志必须渲染**掩码后**的串。

    旧实现把用户输入的原文写进日志 ⇒ 带 user:pass 的代理会把密码落进
    `data/logs/tg_picker.log`。这里断言日志与该为掩码后的渲染**完全相等**。
    """
    raw = "http://alice:s3cret@127.0.0.1:8080"
    app = tp.App(tk_root)
    # 先清空：会话共享同一个临时数据目录，前面的用例可能把代理存进 config.json，
    # 启动时会被回填到输入框，直接 insert 会拼成一个无效串（用例就变成"看执行顺序"）
    for entry in (app.e_api_id, app.e_api_hash, app.e_phone, app.e_proxy):
        entry.delete(0, "end")
    app.e_api_id.insert(0, "123")
    app.e_api_hash.insert(0, "y" * 32)
    app.e_phone.insert(0, "+8613800000000")
    app.e_proxy.insert(0, raw)
    logged: list[str] = []
    app.log = logged.append                      # 拦下界面日志（= 写进日志文件的内容）
    app.worker.login = lambda *a, **kw: asyncio.sleep(0)
    app.worker.submit = lambda coro, label=None: coro.close()
    app.on_login()

    assert logged == [i18n.t("online.log.proxy_set", proxy=tp.mask_proxy(raw))]
    assert "s3cret" not in logged[0] and "alice" not in logged[0], "凭据不得进日志"
    assert "127.0.0.1:8080" in logged[0], "主机端口应当保留（便于排查连不上）"
    app._on_close()


@pytest.mark.gui
def test_session_file_is_hardened_at_startup_and_after_login(tk_root, monkeypatch):
    """回归：会话文件权限既要在启动时收，也要在每次登录成功后收。

    （`harden_session_file` 自身的行为由 `test_harden_session_file_permissions`
    覆盖；这里只断言"接线"没漏——漏接就等于没加固。）
    """
    calls: list[int] = []
    monkeypatch.setattr(tp, "harden_session_file", lambda: calls.append(1))
    app = tp.App(tk_root)
    assert calls, "启动时应收紧一次会话文件权限"
    before = len(calls)
    app._msg_logged_in(("logged_in", "someone"))
    assert len(calls) == before + 1, "登录成功后应再收紧一次"
    app._on_close()