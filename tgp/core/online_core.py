"""API 模式的核心逻辑（无 Tk 依赖）。

从 ``tg_picker.py`` 拆出，包含：
- 媒体类型识别、命名、代理解析、会话权限收紧；
- Telethon 后台线程 ``Worker`` 与验证码索要 ``Prompter``；
- 配置读写。

界面（``tg_picker.App``）只负责布局、事件与渲染；本模块可独立导入、
在无显示器环境下测试。
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import queue
import re
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

from PIL import Image
from telethon import TelegramClient, errors, functions
from telethon.tl.types import (
    DocumentAttributeFilename,
    DocumentAttributeSticker,
    DocumentAttributeVideo,
    MessageMediaDocument,
    MessageMediaPhoto,
)

from tgp import app_paths, ui_kit
from tgp.core import secret_store
from tgp.core.dedupe import DedupeIndex
from tgp.core.naming import render_name, sanitize
from tgp.core.save_report import SaveReport
from tgp.i18n import t
from tgp.ui_kit import THUMB, unique_path

# 凭据/会话统一落在「数据目录」（便携=程序旁 data/，否则用户目录）
DATA_DIR = app_paths.data_dir()
CONFIG_PATH = DATA_DIR / "config.json"
SESSION_PATH = str(DATA_DIR / "tg_picker_session")

SCAN_BATCH = 100     # 每次向服务器取多少条消息
SCAN_MAX_MSGS = 6000  # 单次"加载"最多扫描多少条消息，防失控
# 等待用户填写验证码/密码的上限（秒）。只是"界面已不可用"时的安全网：
# 没有它，后台协程会永久阻塞在 Event.wait() 上，busy 永不复位。
PROMPT_TIMEOUT = 300
# 缩略图并发抓取路数：逐条串行 + 每条 sleep 时，一批 500 条要白等 25 秒。
# 改为 N 路并发，控速 sleep 放在并发名额**之外**，兼顾速度与服务端温和度。
THUMB_CONCURRENCY = 3
# 照片"整份原件兜底"的体积上限：超过（或体积未知）就放弃——宁可显示占位图，
# 也不把大文件整份读进内存。视频 / 文件则**不做**整文件兜底（见 _thumb_bytes）。
WHOLE_FILE_MAX_BYTES = 16 * 1024 * 1024
# 查看器「按需加载原图」的上限：超过就不下载（宁可让用户看缩略图）。
VIEWER_MAX_BYTES = 32 * 1024 * 1024
VIEWER_MAX_PIXELS = 80_000_000
# 查看器原图下载的超时（秒）：断网时底层连接可能重试很久，界面不能无限等。
VIEWER_DOWNLOAD_TIMEOUT = 90
# 打开查看器时自动拉的中等预览：体积小、失败就继续用 160px 缩略图。
VIEWER_PREVIEW_BYTES = 8 * 1024 * 1024
VIEWER_PREVIEW_TIMEOUT = 30

_log = logging.getLogger("tg_picker")


class OriginalTooLargeError(Exception):
    """查看器原图超过体积或像素上限。"""


class OriginalTimeoutError(Exception):
    """查看器原图下载超时。"""

IMAGE_EXT = {"image/jpeg": ".jpg", "image/png": ".png",
             "image/webp": ".webp", "image/gif": ".gif"}
VIDEO_EXT = {"video/mp4": ".mp4", "video/webm": ".webm",
             "video/quicktime": ".mov", "video/x-matroska": ".mkv"}

_PROXY_KINDS = {"socks5": "socks5", "socks4": "socks4", "http": "http", "https": "http"}


# --------------------------------------------------------------------------
# 配置
# --------------------------------------------------------------------------
# 需要静态加密的字段（api_id 只是应用编号，单独泄露无意义，保持明文便于排查）。
_SECRET_KEYS = ("api_hash", "phone", "proxy")


def _register_secrets(cfg: dict) -> None:
    """把配置里的凭据登记给日志出口，避免异常栈把明文带进日志文件。"""
    ui_kit.register_secret(cfg.get("api_hash"))
    ui_kit.register_secret(cfg.get("phone"))
    proxy = cfg.get("proxy")
    if isinstance(proxy, str) and proxy:
        parsed = parse_proxy(proxy)
        if parsed is not None and len(parsed) == 6:
            ui_kit.register_secret(parsed[5])      # 代理密码


def load_config() -> dict:
    """读取本工具的本地配置（路径固定为 config.json）。

    敏感字段在 Windows 上是 DPAPI 密文，这里统一解密后再交给界面；
    旧版本留下的明文原样返回（下次保存时自动升级为密文）。
    """
    cfg = ui_kit.load_config(CONFIG_PATH)
    for key in _SECRET_KEYS:
        value = cfg.get(key)
        if isinstance(value, str):
            cfg[key] = secret_store.unprotect(value)
    _register_secrets(cfg)
    return cfg


def save_config(data: dict) -> None:
    """把配置合并写回 config.json。

    敏感字段先加密（Windows DPAPI，其它平台退化为明文）再落盘，并把文件权限
    收紧到 0o600（仅当前用户可读写；Windows 上该位只影响只读属性）。
    """
    payload = dict(data)
    for key in _SECRET_KEYS:
        value = payload.get(key)
        if not isinstance(value, str):
            continue
        try:
            payload[key] = secret_store.protect(value)
        except secret_store.SecretProtectionError:
            # 绝不能把凭据明文写进 config.json；本次跳过该字段（旧密文仍会被 merge 保留）。
            payload.pop(key, None)
            _log.warning("DPAPI 不可用，未持久化敏感字段：%s", key)
    ui_kit.save_config(CONFIG_PATH, payload, mode=0o600)


# --------------------------------------------------------------------------
# 工具函数
# --------------------------------------------------------------------------
def classify(msg) -> str | None:
    """判断消息媒体类型：photo / video / file；非媒体或贴纸/音频返回 None。"""
    media = getattr(msg, "media", None)
    if media is None:
        return None
    if isinstance(media, MessageMediaPhoto):
        return "photo"
    if isinstance(media, MessageMediaDocument):
        doc = getattr(media, "document", None)
        if doc is None:
            return None
        attrs = getattr(doc, "attributes", []) or []
        if any(isinstance(a, DocumentAttributeSticker) for a in attrs):
            return None  # 贴纸不计入图片
        mime = (getattr(doc, "mime_type", "") or "").lower()
        if mime.startswith("image/"):
            return "photo"
        if mime.startswith("video/") or any(isinstance(a, DocumentAttributeVideo) for a in attrs):
            return "video"
        if mime.startswith("audio/"):
            return None
        return "file"
    return None


def original_name(msg) -> str | None:
    """取原始文件名（文档类才有）。"""
    doc = getattr(msg, "document", None)
    if doc is None:
        return None
    for a in getattr(doc, "attributes", []) or []:
        if isinstance(a, DocumentAttributeFilename):
            return a.file_name
    return None


def mime_of(msg) -> str:
    try:
        f = msg.file
        return (f.mime_type or "") if f else ""
    except Exception:
        return ""


def size_of(msg) -> int | None:
    try:
        f = msg.file
        return f.size if f else None
    except Exception:
        return None


@dataclass
class MediaItem:
    """一条可挑选的媒体（含界面渲染用的可选字段）。"""

    msg_id: int
    date: datetime
    kind: str
    size: int | None
    file_name: str | None
    mime: str
    msg: object
    selected: bool = False
    thumb: object = None          # PIL.Image
    photo: object = None          # ImageTk.PhotoImage（必须持有引用）
    cell: object = None           # 单元格 Canvas（自绘圆角卡片）
    card: object = None           # 卡片底：圆角多边形图元
    img: object = None            # 缩略图图元
    img_txt: object = None        # 占位文字（载入中 / 无预览）
    tag: object = None            # 视频角标：黑底圆角块
    tag_txt: object = None        # 视频角标文字（「视频」）
    info: object = None           # 底部信息文字（日期 · 大小）
    info_size: object = None      # 底部信息文字（大小，右对齐）
    band: object = None           # 底部信息带（悬停 / 选中时浮出）
    check: object = None          # 左上角常显勾选框（未选中空圈）
    badge_ring: object = None     # 选中徽标：外圈（内容区底色）
    badge: object = None          # 选中徽标：强调色圆底
    badge_txt: object = None      # 选中徽标：白色对勾
    thumb_failed: bool = False    # 缩略图确实取不到（用于语言切换时刷新"无预览"）


def ext_for(item: MediaItem) -> str:
    """决定输出扩展名。"""
    if item.file_name:
        suffix = Path(item.file_name).suffix
        if suffix:
            return suffix
    mime = (item.mime or "").lower()
    if item.kind == "photo":
        return IMAGE_EXT.get(mime, ".jpg")
    if item.kind == "video":
        return VIDEO_EXT.get(mime, ".mp4")
    return ".bin"


def item_name(it: MediaItem, template: str = "") -> str:
    """条目落盘用的文件名（**不含目录**）。

    双击确认与真正下载共用同一套命名，避免两处规则漂移。
    ``template`` 为空时保持原有命名；非空时按模板渲染（见 :mod:`tgp.core.naming`）。
    """
    date = it.date if isinstance(it.date, datetime) else datetime.now()
    ext = ext_for(it)
    if it.file_name:
        stem = sanitize(Path(it.file_name).stem)
    else:
        stem = f"{it.kind}_{date:%Y%m%d_%H%M%S}_{it.msg_id}"
    if not (template or "").strip():
        return f"{stem}{ext}"
    kind = "image" if it.kind == "photo" else it.kind
    return render_name(
        template, stem=stem, when=date, msg_id=it.msg_id, kind=kind,
        size=it.size, ext=ext,
    )


def parse_proxy(text: str) -> tuple | None:
    """把代理字符串解析成 Telethon 的 ``proxy`` 参数；无法解析返回 ``None``。

    支持 ``host:port``（默认按 socks5）、``socks5://host:port``、
    ``http://user:pass@host:port`` 等写法。
    """
    text = (text or "").strip()
    if not text:
        return None
    try:
        u = urlsplit(text if "://" in text else f"socks5://{text}")
        kind = _PROXY_KINDS.get(u.scheme.lower())
        if kind is None or not u.hostname or not u.port:
            return None
    except ValueError:
        return None
    if u.username:
        return (kind, u.hostname, u.port, True,
                unquote(u.username), unquote(u.password or ""))
    return (kind, u.hostname, u.port)


def mask_proxy(text: str) -> str:
    """把代理串里的账号密码掩码后再显示 / 记日志（凭据不该进日志文件）。

    ``http://user:pass@host:port`` → ``http://***:***@host:port``；
    ``user:pass@host:port`` → ``***:***@host:port``；不含凭据的原样返回。
    """
    text = (text or "").strip()
    creds, at, host = text.rpartition("@")
    if not at:
        return text
    scheme = creds.split("://", 1)[0] + "://" if "://" in creds else ""
    return f"{scheme}***:***@{host}"


def resolve_proxy_text() -> str:
    """代理来源优先级：环境变量 ``TG_PICKER_PROXY`` > 配置里的 ``proxy``。"""
    env = os.environ.get("TG_PICKER_PROXY", "").strip()
    if env:
        return env
    value = load_config().get("proxy")
    return value.strip() if isinstance(value, str) else ""


def harden_session_file() -> None:
    """把 Telethon 会话文件的权限收紧到「仅本人可读写」。

    该文件是明文 SQLite、内含登录密钥，等同登录凭证；而它由 Telethon 自己创建、
    不设权限，POSIX 上会跟随 umask（常见 0644 ⇒ 同机其它用户可读即可接管账号）。
    因此启动时与登录成功后各收一次权限（含 SQLite 的 ``-journal`` / ``-wal`` 兄弟文件）。

    **只在 POSIX 上真正生效**：Windows 的 ``os.chmod`` 只能切换只读位、不构成访问
    控制，Windows 下的保护取决于数据目录自身的 ACL（见 README「安全边界」）。
    文件不存在或收权限失败一律忽略——这是加固，不该影响使用。
    """
    for suffix in ("", "-journal", "-wal"):
        path = Path(f"{SESSION_PATH}.session{suffix}")
        try:
            if path.exists():
                path.chmod(0o600)
        except OSError:
            pass


# --------------------------------------------------------------------------
# 后台线程：Telethon 事件循环 + 与 GUI 的队列通信
# --------------------------------------------------------------------------
class Prompter:
    """让后台协程能向 GUI 索要输入（验证码/两步密码）。"""

    def __init__(self, ui_q: queue.Queue) -> None:
        self.ui_q = ui_q
        self._event = threading.Event()
        self._value: str | None = None

    async def ask(self, kind: str, key: str, **kw) -> str | None:
        """后台协程调用：发请求并**等待** GUI 回填；超时或界面已关闭返回 None。

        传的是**语言键 + 参数**而不是成文文案，这样界面切换语言时能按
        新语言重渲染这条待填写的提示。

        等待放在**独立线程**里（``asyncio.to_thread``）：若直接在事件循环线程上
        ``Event.wait``，等待期间整个循环都会被占住——取消信号、其它协程都无法
        推进。仍必须带超时：界面已销毁（或用户一直不提交）而事件永不 set 时，
        不能让它永久挂住。
        """
        self._event.clear()
        self._value = None
        self.ui_q.put(("prompt", kind, key, kw))
        return await asyncio.to_thread(self._wait_value)

    def _wait_value(self) -> str | None:
        """在独立线程里阻塞等待 GUI 回填；超时返回 None。"""
        if not self._event.wait(timeout=PROMPT_TIMEOUT):
            return None
        return self._value

    def provide(self, value: str | None) -> None:
        """GUI 线程调用：回填结果并唤醒后台。"""
        self._value = value
        self._event.set()


class Worker:
    """在独立线程里跑 asyncio，GUI 通过 submit() 投递协程。"""

    def __init__(self, ui_q: queue.Queue) -> None:
        self.ui_q = ui_q
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        self.client: TelegramClient | None = None
        self.prompter = Prompter(ui_q)
        self.cancel = threading.Event()

    # ----- 基础设施 -----
    def _run_loop(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def shutdown(self) -> None:
        """关闭窗口时收尾：断开 Telegram 连接（顺带 flush 会话文件）并停掉后台循环。

        以前只置取消位就销毁窗口：``loop.run_forever()`` 永不停止、客户端也不
        ``disconnect()``，会话文件与套接字都不是干净关闭（仅靠 daemon 线程在进程
        退出时兜底）。这里把「断开 → 停循环」串成**一个协程**，并短暂等待它完成
        （最多约 3 秒），保证顺序（先断开、后停循环）。
        """
        async def _shutdown() -> None:
            client, self.client = self.client, None
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            self.loop.stop()

        if not self.loop.is_running():
            return
        try:
            # 关闭窗口时短暂等待断开完成，避免进程先退出导致会话文件未干净收尾。
            fut = asyncio.run_coroutine_threadsafe(_shutdown(), self.loop)
            fut.result(timeout=3)
        except Exception:
            pass
        try:
            self.thread.join(timeout=1.0)
        except Exception:
            pass

    def submit(self, coro, label: str | None = None) -> None:
        """把协程投递到后台事件循环；未捕获的异常兜底记入日志并复位忙碌态。"""
        label = label or t("online.task.default")
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def _done(f):
            try:
                f.result()
            except Exception as exc:  # 理论上协程内部已捕获，这里是兜底
                self.ui_q.put(("log", t("online.log.submit_err", label=label,
                                        name=exc.__class__.__name__, exc=exc)))
                self.ui_q.put(("log", traceback.format_exc()))
                self.ui_q.put(("busy", False))

        fut.add_done_callback(_done)

    def post(self, *msg) -> None:
        """从后台线程向 GUI 投递一条消息（消息名对应 App._msg_<名>）。"""
        self.ui_q.put(msg)

    async def _drop_client(self) -> None:
        """断开并丢弃当前客户端，避免重登时同一 session 上并存两个连接。"""
        client, self.client = self.client, None
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception:
            pass

    # ----- 登录 -----
    async def login(self, api_id: int, api_hash: str, phone: str,
                    proxy: tuple | None = None) -> None:
        """连接并登录；需要验证码/两步密码时经 Prompter 向界面索要。

        ``proxy`` 为 Telethon 的代理参数（见 :func:`parse_proxy`）；``None`` 表示直连。
        全程响应取消：收到取消（或等待输入超时）即中止并复位忙碌态。
        """
        logged_in = False
        try:
            self.cancel.clear()          # 上一次的取消不应影响本次登录
            await self._drop_client()    # 重登前先断开旧连接，避免 session 写冲突
            # 本次输入的凭据也登记脱敏：登录失败时异常信息里可能带出手机号/哈希。
            ui_kit.register_secret(api_hash)
            ui_kit.register_secret(phone)
            if proxy is not None and len(proxy) == 6:
                ui_kit.register_secret(proxy[5])
            self.post("log", t("online.log.connecting", api_id=api_id))
            self.client = TelegramClient(SESSION_PATH, api_id, api_hash, proxy=proxy)
            await self.client.connect()

            if self.cancel.is_set():
                self.post("log", t("online.log.cancelled"))
                return

            if not await self.client.is_user_authorized():
                self.post("log", t("online.log.requesting_code"))
                sent = await self.client.send_code_request(phone)
                if self.cancel.is_set():
                    self.post("log", t("online.log.cancelled"))
                    return
                code = await self.prompter.ask("code", "online.prompt.code", phone=phone)
                if not code:
                    self.post("log", t("online.log.cancelled"))
                    return
                try:
                    await self.client.sign_in(
                        phone=phone, code=code.strip(), phone_code_hash=sent.phone_code_hash
                    )
                except errors.SessionPasswordNeededError:
                    pw = await self.prompter.ask("password", "online.prompt.password")
                    if not pw:
                        self.post("log", t("online.log.cancelled"))
                        return
                    await self.client.sign_in(password=pw)

            if self.cancel.is_set():
                self.post("log", t("online.log.cancelled"))
                return

            me = await self.client.get_me()
            who = " ".join(
                x for x in [getattr(me, "first_name", None),
                            getattr(me, "last_name", None)] if x
            )
            self.post("log", t("online.log.login_ok", who=who or t("online.log.unnamed"),
                               username=getattr(me, "username", None) or "-"))
            save_config({"api_id": api_id, "api_hash": api_hash, "phone": phone})
            self.post("logged_in", who)
            logged_in = True
        except errors.PhoneCodeInvalidError:
            self.post("log", t("online.log.code_invalid"))
        except errors.PhoneCodeExpiredError:
            self.post("log", t("online.log.code_expired"))
        except errors.PasswordHashInvalidError:
            self.post("log", t("online.log.password_invalid"))
        except Exception as exc:
            self.post("log", t("online.log.login_failed",
                               name=exc.__class__.__name__, exc=exc))
        finally:
            if not logged_in:
                await self._drop_client()
            self.post("busy", False)

    # ----- 解析聊天 -----
    async def _resolve(self, chat: str):
        """把用户输入的群/频道标识（@用户名、t.me 链接、邀请链接、数字 ID）解析为实体。"""
        raw = (chat or "").strip()
        if not raw:
            raise ValueError(t("online.log.need_chat"))
        client = self.client
        if client is None:
            raise ValueError(t("online.log.need_login"))
        # 从链接里抠出标识
        m = re.search(r"(?:t\.me|telegram\.me)/(?:joinchat/|\+)?([^/?#\s]+)", raw, re.I)
        invite = None
        if m:
            token = m.group(1)
            is_invite = ("+" in raw) or ("joinchat" in raw.lower())
            if is_invite and re.fullmatch(r"[A-Za-z0-9_-]{10,}", token):
                invite = token
            else:
                raw = token
        if raw.startswith("@"):
            raw = raw[1:]
        if invite:
            self.post("log", t("online.log.invite"))
            try:
                res = await client(functions.messages.ImportChatInviteRequest(hash=invite))
            except errors.UserAlreadyParticipantError:
                # 已在群里：用 messages.CheckChatInvite 拿 chat_id
                info = await client(functions.messages.CheckChatInviteRequest(hash=invite))
                chat_obj = getattr(info, "chat", None)
                if chat_obj is None:
                    raise
                return chat_obj
            chats = getattr(res, "chats", None)
            if not chats:
                # 此时 raw 仍是完整邀请链接，拿它去 get_entity 必然失败，
                # 所以直接报错并提示改用 @用户名 / 数字 ID。
                raise ValueError(t("online.log.invite_failed"))
            return chats[0]
        if re.fullmatch(r"-?\d+", raw):
            return await client.get_entity(int(raw))
        return await client.get_entity(raw)

    # ----- 加载媒体列表 -----
    async def load_media(self, chat: str, target: int, kinds: set[str],
                         offset_id: int | None) -> None:
        """持续翻页直到收集到 target 个目标类型媒体（或消息耗尽）。"""
        try:
            if self.client is None or not await self.client.is_user_authorized():
                self.post("log", t("online.log.need_login"))
                self.post("busy", False)
                return
            self.cancel.clear()
            entity = await self._resolve(chat)
            self.post("log", t("online.log.entity",
                               title=getattr(entity, "title", None)
                               or getattr(entity, "username", None) or entity.id))

            items: list[MediaItem] = []
            seen: set[int] = set()
            cursor = offset_id or 0
            scanned = 0
            reached_end = False
            while len(items) < target and scanned < SCAN_MAX_MSGS and not self.cancel.is_set():
                batch = await self.client.get_messages(entity, limit=SCAN_BATCH, offset_id=cursor)
                if not batch:
                    reached_end = True
                    break
                scanned += len(batch)
                last_id = None
                for msg in batch:
                    if msg is None:
                        continue
                    last_id = msg.id if last_id is None else min(last_id, msg.id)
                    if msg.id in seen:
                        continue
                    seen.add(msg.id)
                    kind = classify(msg)
                    if kind is None or kind not in kinds:
                        continue
                    fname = original_name(msg)
                    items.append(
                        MediaItem(
                            msg_id=msg.id,
                            date=getattr(msg, "date", datetime.now()),
                            kind=kind,
                            size=size_of(msg),
                            file_name=fname,
                            mime=mime_of(msg),
                            msg=msg,
                        )
                    )
                    if len(items) >= target:
                        break
                self.post("log", t("online.log.scanning", scanned=scanned, found=len(items)))
                if last_id is None:
                    reached_end = True
                    break  # 本页没有可用消息，终止
                cursor = last_id
                if len(batch) < SCAN_BATCH:
                    reached_end = True
                    break  # 已经到底

            if not items:
                self.post("log", t("online.log.no_match"))
            else:
                self.post("log", t("online.log.batch", n=len(items)))
            # 只有“确实取到聊天末尾”才禁用“继续加载”；扫满 SCAN_MAX_MSGS 时
            # 仍允许用当前 cursor 继续往后翻，避免大群被误判为没有更多。
            self.post("media_loaded", items, cursor, reached_end)
            await self.load_thumbs(items)
        except errors.UsernameNotOccupiedError:
            self.post("log", t("online.log.no_such_user"))
        except errors.ChannelPrivateError:
            self.post("log", t("online.log.private"))
        except errors.ChatAdminRequiredError:
            self.post("log", t("online.log.admin_required"))
        except ValueError as exc:
            self.post("log", str(exc))
        except Exception as exc:
            self.post("log", t("online.log.load_failed",
                               name=exc.__class__.__name__, exc=exc))
        finally:
            self.post("busy", False)

    # ----- 缩略图 -----
    async def _thumb_bytes(self, it: MediaItem) -> bytes:
        """按媒体类型挑合适的缩略图尺寸，多种策略依次尝试；都失败则返回空字节。

        照片：先取小图、再取大图，最后才退回"整份原件"——原图一定是图片、能出图，故这条
        兜底有意义，但用 ``it.size`` 设了体积上限（``WHOLE_FILE_MAX_BYTES``），超限或体积
        未知即放弃。
        视频 / 文件：**只取内嵌封面**（``thumb=-1``）。末档"整份原件"拿回的是原视频 / 原文档
        （不是图片，PIL 解不了），既出不了缩略图，又会把 GB 级视频整份读进内存——故不再兜底
        （取不到就交给界面显示占位图）。
        """
        if it.kind == "photo":
            strategies: list[dict] = [{"thumb": 1}, {"thumb": 0}, {}]
        else:
            strategies = [{"thumb": -1}]
        client = self.client
        if client is None:
            return b""
        size = it.size
        for kw in strategies:
            # 末档"整文件兜底"（不带 thumb 参数）体积不受控：未知或过大一律跳过
            if not kw and (size is None or size > WHOLE_FILE_MAX_BYTES):
                continue
            try:
                buf = io.BytesIO()
                got = await client.download_media(it.msg, file=buf, **kw)
                data = buf.getvalue() if got is not None else b""
                if data:
                    return data
            except Exception:
                continue
        return b""

    async def fetch_original(
            self, it: MediaItem,
            progress_cb: Callable[[int, int | None], None] | None = None
    ) -> Image.Image | None:
        """按需拉取一张图片的原图（供查看器使用）。

        不走 ``post`` / ``busy``：调用方（查看器的工作线程）通过
        ``run_coroutine_threadsafe`` 直接等待返回值，避免与批处理任务的状态机
        互相干扰。``progress_cb`` 会在下载过程中收到 ``(已下载字节, 总字节)``；
        超过 ``VIEWER_MAX_BYTES`` 或像素上限时抛 :class:`OriginalTooLargeError`。
        """
        if it.kind != "photo":
            return None
        if it.size is not None and it.size > VIEWER_MAX_BYTES:
            raise OriginalTooLargeError
        client = self.client
        if client is None:
            raise RuntimeError("Telegram client is not connected")

        class _LimitedBuffer(io.BytesIO):
            """内存缓冲上限：原图体积未知时也不能让下载无限占用内存。"""

            def write(self, data: bytes) -> int:  # type: ignore[override]
                if self.tell() + len(data) > VIEWER_MAX_BYTES:
                    raise OriginalTooLargeError
                return super().write(data)

        def _on_progress(current: int, total: int | None) -> None:
            if (total is not None and total > VIEWER_MAX_BYTES) or current > VIEWER_MAX_BYTES:
                raise OriginalTooLargeError
            if progress_cb is not None:
                try:
                    progress_cb(current, total)
                except Exception:
                    pass

        buf = _LimitedBuffer()
        try:
            await asyncio.wait_for(
                client.download_media(it.msg, file=buf,
                                      progress_callback=_on_progress),
                timeout=VIEWER_DOWNLOAD_TIMEOUT,
            )
        except TimeoutError as exc:
            raise OriginalTimeoutError from exc
        data = buf.getvalue()
        if not data:
            return None
        if len(data) > VIEWER_MAX_BYTES:
            raise OriginalTooLargeError
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > VIEWER_MAX_PIXELS:
                raise OriginalTooLargeError
            im.load()
            return ui_kit.oriented(im).convert("RGB")

    async def fetch_preview(self, it: MediaItem) -> Image.Image | None:
        """拉一张较大的预览图（Telegram 的 thumb=0），用于打开查看器时的自动升级。

        比 160px 缩略图清晰得多，但远小于原图；失败/超限一律返回 ``None``，
        由界面继续显示原缩略图，不向用户报错。
        """
        if it.kind != "photo":
            return None
        client = self.client
        if client is None:
            return None
        buf = io.BytesIO()
        try:
            await asyncio.wait_for(
                client.download_media(it.msg, file=buf, thumb=0),
                timeout=VIEWER_PREVIEW_TIMEOUT,
            )
        except Exception:
            return None
        data = buf.getvalue()
        if not data or len(data) > VIEWER_PREVIEW_BYTES:
            return None
        try:
            with Image.open(io.BytesIO(data)) as im:
                im.load()
                return ui_kit.oriented(im).convert("RGB")
        except Exception:
            return None

    async def load_thumbs(self, items: list[MediaItem]) -> None:
        """并发拉取缩略图并投递给界面；取不到的投 None（界面显示"无预览"）。

        信号量限制并发路数（``THUMB_CONCURRENCY``），每条仍保留温和节流，但
        ``sleep`` 放在信号量**之外**——否则每条都要占着名额睡，并发会退化成串行。
        整批 ``gather`` 等齐后再返回，与调用方（``busy`` 复位）的语义保持一致。
        """
        sem = asyncio.Semaphore(THUMB_CONCURRENCY)

        async def one(it: MediaItem) -> None:
            if self.cancel.is_set():
                return
            async with sem:
                try:
                    data = await self._thumb_bytes(it)
                    if not data:
                        raise ValueError("无缩略图数据")
                    with Image.open(io.BytesIO(data)) as raw:
                        img = ui_kit.oriented(raw).convert("RGB")
                    img.thumbnail((THUMB, THUMB), Image.Resampling.LANCZOS)
                    self.post("thumb", it.msg_id, img)
                except Exception:
                    self.post("thumb", it.msg_id, None)
            await asyncio.sleep(0.05)  # 温和控速（不占并发名额）

        await asyncio.gather(*(one(it) for it in items))

    # ----- 下载 -----
    async def _download_one(self, it: MediaItem, out_dir: Path,
                            name_template: str = "") -> Path:
        """下载一个媒体原件到 out_dir，返回路径。带 FloodWait 重试。

        先写同目录下的临时文件（``<名>.part``），**成功后再原子改名**到最终路径——
        这样中途失败/取消时，输出目录里不会留下"看着正常、其实是半截"的坏文件。
        """
        date = it.date if isinstance(it.date, datetime) else datetime.now()
        path = unique_path(out_dir / sanitize(item_name(it, name_template), 150))
        tmp = unique_path(path.with_name(path.name + ".part"))
        client = self.client
        if client is None:
            raise RuntimeError("Telegram client is not connected")

        try:
            for attempt in (1, 2):
                try:
                    with open(tmp, "wb") as f:
                        await client.download_media(it.msg, file=f)
                    try:
                        ts = date.timestamp()
                        os.utime(tmp, (ts, ts))
                    except OSError:
                        pass
                    os.replace(tmp, path)      # 原子落位：只有完整文件才出现在最终路径
                    return path
                except errors.FloodWaitError as exc:
                    if attempt == 2:
                        raise
                    self.post("log", t("online.log.rate_wait", seconds=exc.seconds))
                    await asyncio.sleep(exc.seconds + 1)
            raise RuntimeError("unreachable")
        finally:
            # 成功时 tmp 已被 os.replace 移走（删除会因文件不存在而静默失败）；
            # 失败/取消时清掉半截临时文件。
            try:
                os.remove(tmp)
            except OSError:
                pass

    async def download_items(self, items: list[MediaItem], out_dir: Path,
                             name_template: str = "",
                             dedupe: DedupeIndex | None = None,
                             skip_known: bool = False) -> None:
        """批量下载原件到 out_dir；逐个报进度，结束投递 download_done。"""
        report = SaveReport("api")
        try:
            out_dir = Path(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            self.cancel.clear()
            total = len(items)
            ok = fail = 0
            self.post("log", t("online.log.dl_start", n=total, out=out_dir))
            for idx, it in enumerate(items, 1):
                if self.cancel.is_set():
                    for rest in items[idx - 1:]:
                        report.add(str(rest.msg_id), item_name(rest, name_template),
                                   "cancelled")
                    self.post("log", t("online.log.dl_cancel", ok=ok, left=total - idx + 1))
                    break
                name = item_name(it, name_template)
                started = time.monotonic()
                self.post("progress", idx - 1, total, name)
                if (dedupe is not None and skip_known
                        and dedupe.is_known("api", it.msg_id, it.size)):
                    report.add(str(it.msg_id), name, "skipped")
                    self.post("log", t("online.log.dl_item_skipped",
                                       idx=idx, total=total, name=name))
                    self.post("progress", idx, total, name)
                    continue
                try:
                    path = await self._download_one(it, out_dir, name_template)
                    size = digest = None
                    try:
                        size = path.stat().st_size
                        digest = SaveReport.sha256_file(path)
                    except OSError:
                        pass
                    existing = (dedupe.existing_path(digest, exclude=str(path))
                                if (dedupe and skip_known) else None)
                    if dedupe is not None and existing is not None:
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                        dedupe.record("api", it.msg_id, it.size, digest, name,
                                      output_path=existing)
                        report.add(str(it.msg_id), name, "skipped", sha256=digest)
                        self.post("log", t("online.log.dl_item_skipped",
                                           idx=idx, total=total, name=name))
                    else:
                        ok += 1
                        if dedupe is not None:
                            dedupe.record("api", it.msg_id, it.size, digest, name,
                                          output_path=str(path))
                        report.add(
                            str(it.msg_id), name, "ok",
                            output_path=str(path), size=size, sha256=digest,
                            elapsed_ms=int((time.monotonic() - started) * 1000),
                        )
                        self.post("log", t("online.log.dl_item_ok",
                                           idx=idx, total=total, name=path.name))
                except errors.FloodWaitError as exc:
                    fail += 1
                    report.add(
                        str(it.msg_id), name, "failed",
                        error=f"FloodWait {exc.seconds}s",
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
                    self.post("log", t("online.log.dl_item_flood",
                                       idx=idx, total=total, seconds=exc.seconds))
                except Exception as exc:
                    fail += 1
                    report.add(
                        str(it.msg_id), name, "failed",
                        error=f"{exc.__class__.__name__}: {exc}",
                        elapsed_ms=int((time.monotonic() - started) * 1000),
                    )
                    self.post("log", t("online.log.dl_item_err", idx=idx, total=total,
                                       name=exc.__class__.__name__, exc=exc))
                self.post("progress", idx, total, name)
                await asyncio.sleep(0.35)  # 温和控速，避免触发限流
            if dedupe is not None:
                dedupe.save()
            try:
                report_path = (report.write(out_dir)
                               if report.has_issues else None)
            except OSError:
                report_path = None
            self.post("log", t("online.log.dl_done", ok=ok, fail=fail))
            self.post("download_done", out_dir, ok, fail,
                      str(report_path) if report_path is not None else None,
                      report.skipped_count)
        except Exception as exc:
            self.post("log", t("online.log.dl_interrupted",
                               name=exc.__class__.__name__, exc=exc))
        finally:
            self.post("busy", False)

    async def download_single(self, it: MediaItem, out_dir: Path,
                              name_template: str = "",
                              dedupe: DedupeIndex | None = None) -> None:
        """双击预览：把这一条原件下载到输出目录。"""
        path: Path | None = None
        err: str | None = None
        report = SaveReport("api")
        started = time.monotonic()
        try:
            out_dir = Path(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            path = await self._download_one(it, out_dir, name_template)
            size = digest = None
            try:
                size = path.stat().st_size
                digest = SaveReport.sha256_file(path)
            except OSError:
                pass
            if dedupe is not None:
                dedupe.record("api", it.msg_id, it.size, digest,
                              item_name(it, name_template),
                              output_path=str(path))
            report.add(
                str(it.msg_id), item_name(it, name_template), "ok",
                output_path=str(path), size=size, sha256=digest,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            self.post("log", t("online.log.downloaded", path=path))
        except Exception as exc:
            err = f"{exc.__class__.__name__}: {exc}"
            report.add(
                str(it.msg_id), item_name(it, name_template), "failed", error=err,
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
            self.post("log", t("online.log.dl_single_failed",
                               name=exc.__class__.__name__, exc=exc))
        finally:
            if dedupe is not None:
                dedupe.save()
            try:
                report_path = (report.write(out_dir)
                               if report.has_issues else None)
            except OSError:
                report_path = None
            self.post("single_done", it.msg_id,
                      str(path) if path is not None else None, err,
                      str(report_path) if report_path is not None else None)
            self.post("busy", False)
