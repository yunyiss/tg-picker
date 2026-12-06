"""与界面无关的通用工具与共享常量。

放在独立的**叶子模块**里（只依赖 ``i18n``；视频占位图另用 Pillow 生成，均非 GUI 依赖，
也不依赖 tdata 解密模块），这样两个入口都能安全复用：

- ``cache_source`` / ``cache_picker`` 需要文件与数值格式化；
- ``tg_picker`` 刻意不与 ``cache_source`` 耦合（否则会被拖入 tdata 解密与
  ``_vendor`` 依赖链），所以工具函数不能塞进 ``cache_source``。

配色：两个 GUI 共用 ``ui_style`` 里的深色主题色板（原先各自写死、观感不一致，
已收敛为一处）；缩略图边长仍各自决定（缓存挑选器 140px、在线挑选器 150px）。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageOps

from tgp.i18n import t

# 界面字体：两个 GUI 原先把同一字面量各写一遍，这里收敛为一处。
# release 产出 Windows / macOS / Linux 三平台包，而 "Microsoft YaHei UI" 只存在于
# Windows——在非 Windows 上会被 Tk 回退成默认字体，观感与设计不符。故按平台各给一个
# 存在率高、气质接近的 CJK 字族；若该平台仍缺此字体，Tk 自身会再回退默认字体。
if sys.platform == "win32":
    FONT = "Microsoft YaHei UI"
elif sys.platform == "darwin":
    FONT = "PingFang SC"
else:
    FONT = "Noto Sans CJK SC"

# ---------------------------------------------------------------------------
# 缩略图卡片的共用几何（缓存模式与 API 模式**同源**）
#
# 两个模式的卡片外观必须一致。此前 tg_picker 自持一套尺寸（卡片 168x205、
# 缩略图 150、无图片方框），与缓存模式（卡片 164x196、缩略图 140、144 方框）
# 不一致，观感上 API 卡片偏大、缩略图偏挤。数值收敛到此处后，两边只能同时变。
# ---------------------------------------------------------------------------
CARD_W, CARD_H = 188, 218      # 卡片实际绘制尺寸
GAP = 12                       # 相邻卡片之间的间隙
IMG_BOX = 168                  # 卡片内图片方框边长（缩略图在其中居中）
THUMB = 160                    # 缩略图边长上限（生成的缩略图不超过它）
CORNER = 12                    # 卡片圆角半径

# ---------------------------------------------------------------------------
# 视频卡片标记：角标几何/配色 + 灰色占位图（缓存模式与 API 模式**同源**）
#
# 两个模式的视频卡片必须给出同一套可视标记——图右下角一个黑底「视频」角标；
# 封面/首帧取不到（或尚在生成）时用同一张灰色占位图顶上。数值收敛到此处后，
# 两边只能同时变，杜绝"一处改了另一处没跟上"的漂移。
# ---------------------------------------------------------------------------
TAG_W, TAG_H = 38, 19          # 角标尺寸
TAG_RADIUS = 5                 # 角标圆角半径
TAG_INSET = 4                  # 角标距图片右下边缘的内缩
TAG_BG = "#0d0d10"             # 角标底色（贴在图上的深色块）
TAG_FG = "#e8e8ec"             # 角标文字色
TAG_FONT_SIZE = 8              # 角标字号


def human_size(n: int | None) -> str:
    """把字节数格式化成可读文本（如 ``1.5 MB``）；falsy 值返回 ``-``。"""
    if not n:
        return "-"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def unique_path(path: Path) -> Path:
    """目标已存在时追加 ``(1)``/``(2)``… 后缀，绝不覆盖已有文件。"""
    path = Path(path)
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for i in range(1, 100000):
        cand = path.with_name(f"{stem} ({i}){suffix}")
        if not cand.exists():
            return cand
    raise RuntimeError(t("common.err_name_conflict", name=path.name))


def rounded_pts(x1: float, y1: float, x2: float, y2: float, r: int,
                seg: int = 6) -> list[float]:
    """生成圆角矩形轮廓的点列（四角按 ``seg`` 段采样圆弧），供 Canvas 多边形使用。

    Frame 与 Canvas 的直角 rectangle 都画不出圆角；两个挑选器的卡片因此都改用
    这个点列 + ``create_polygon(smooth=False)`` 绘制，圆角半径才真实、外观才一致。

    注意：早期版本每个角只给 2 个锚点、依赖 ``smooth=True`` 插值，实测视觉半径
    只有 3-4px（远小于设定值）；故这里按 ``seg`` 段采样圆弧、以 ``smooth=False``
    直接连线。
    """
    import math

    pts: list[float] = []
    corners = (
        (x2 - r, y1 + r, -math.pi / 2),   # 右上
        (x2 - r, y2 - r, 0.0),            # 右下
        (x1 + r, y2 - r, math.pi / 2),    # 左下
        (x1 + r, y1 + r, math.pi),        # 左上
    )
    for cx, cy, start in corners:
        for i in range(seg + 1):
            a = start + (math.pi / 2) * i / seg
            pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
    return pts


def oriented(im: Image.Image) -> Image.Image:
    """按 EXIF 方向把照片转正；没有方向信息时原样返回。

    手机照片常见 ``Orientation=6/8``（需要旋转 90°），不做这一步在查看器里
    会横躺。Pillow 的 ``exif_transpose`` 同时处理旋转与镜像，且会移除方向标记，
    重复调用是幂等的。
    """
    try:
        return ImageOps.exif_transpose(im) or im
    except Exception:
        return im


def round_corners(im: Image.Image, radius: int = 8) -> Image.Image:
    """把缩略图裁成圆角（圆外填成图片内衬色），与卡片圆角语言一致。

    Tk 的 Canvas 不能裁剪图片，故在转 ``PhotoImage`` 前用 Pillow 打一次圆角遮罩。
    每次缩略图只处理一次，开销可忽略；非方形缩略图同样适用。
    """
    if radius <= 1:
        return im
    w, h = im.size
    if w < radius * 2 or h < radius * 2:
        return im
    # 延迟导入：ui_style 依赖本模块的 FONT，模块级导入会形成环
    from tgp.ui.style import MAT

    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, w - 1, h - 1], radius=radius, fill=255)
    out = Image.new("RGB", (w, h), ImageColor.getrgb(MAT))
    out.paste(im.convert("RGB"), (0, 0), mask)
    return out


def video_placeholder() -> Image.Image:
    """视频的灰色占位图（灰底 + 线框 + 播放三角），封面/首帧取不到或尚未生成时使用。

    刻意放在这个**共用叶子模块**里：两个挑选器共用同一张图，观感才一致。纯 Pillow
    （不涉 Tk），调用方自行包成 ``ImageTk.PhotoImage`` 并按需缓存。
    """
    n = THUMB
    im = Image.new("RGB", (n, n), (44, 45, 52))
    d = ImageDraw.Draw(im)
    c = n // 2
    hw, hh = n // 5, n // 7
    d.rounded_rectangle([c - hw, c - hh, c + hw, c + hh], radius=n // 14,
                        outline=(138, 141, 150), width=max(2, n // 60))
    d.polygon([(c - n // 14, c - n // 9), (c - n // 14, c + n // 9),
               (c + n // 8, c)], fill=(186, 189, 197))
    return im


# ---------------------------------------------------------------------------
# 硬件检测与并发档位推荐（移植自上游 tg-scoop 的 hardware.py）
#
# 检测是**提示性质**：任何异常都按"未知"处理，永不阻断主流程；仅标准库。
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class HardwareInfo:
    """检测结果；未知字段为 None。"""

    cores: int | None
    ram_gb: float | None


def _detect_ram_gb() -> float | None:
    """读取物理内存总量（GB），任何失败返回 None。"""
    try:
        if sys.platform == "win32":
            import ctypes

            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = _MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return None
            return stat.ullTotalPhys / (1 << 30)
        if sys.platform == "darwin":
            out = subprocess.run(
                ["sysctl", "-n", "hw.memsize"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            return int(out.stdout.strip()) / (1 << 30)
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / (1 << 20)  # kB -> GB
        return None
    except Exception:  # noqa: BLE001 —— 检测是提示性质，任何异常都按未知处理
        return None


def detect_hardware() -> HardwareInfo:
    """检测 CPU 核数与内存；失败字段为 None，永不抛异常。"""
    try:
        cores = os.cpu_count()
    except Exception:  # noqa: BLE001 —— 同上，检测失败按未知处理
        cores = None
    return HardwareInfo(cores=cores, ram_gb=_detect_ram_gb())


def recommended_workers(info: HardwareInfo) -> int:
    """推荐并发线程数：min(cores-1, 8)；低内存（<4GB）收敛到 2；保底 1。"""
    if not info.cores or info.cores <= 1:
        return 1
    workers = max(1, min(info.cores - 1, 8))
    if info.ram_gb is not None and info.ram_gb < 4:
        workers = min(2, workers)
    return workers


def gear_workers(key: str, info: HardwareInfo, recommended: int | None = None) -> int:
    """性能档位内部键 → 并发线程数（保守 1 / 均衡推荐 / 极速满核）。

    **低配钳制**（避免线程数过高导致运行异常）：核数未知 → 1；内存 <4GB 时
    「极速」收敛到推荐值，不跑满核。
    """
    rec = recommended if recommended is not None else recommended_workers(info)
    if key == "conservative":
        return 1
    if key == "turbo":
        if not info.cores:
            return 1
        if info.ram_gb is not None and info.ram_gb < 4:
            return max(1, rec)
        return max(1, info.cores)
    return max(1, rec)


# ---------------------------------------------------------------------------
# 系统集成：用文件管理器打开目录
# ---------------------------------------------------------------------------
def _child_env() -> dict[str, str]:
    """给外部程序准备一份干净环境。

    PyInstaller 冻结后会往 ``LD_LIBRARY_PATH``（Linux）/ ``DYLD_*``（macOS）里注入
    包私有库路径；子进程继承它就会去加载我们包内的库而崩溃——这是"点打开目录
    毫无反应"的常见成因之一。
    """
    env = dict(os.environ)
    for key in (
        "LD_LIBRARY_PATH", "LD_PRELOAD",
        "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH",
        "PYTHONHOME", "PYTHONPATH",
    ):
        env.pop(key, None)
    return env


def _launch(cmd: list[str], env: dict[str, str]) -> bool:
    """启动外部程序，并判断它**是否真的起来了**。

    只看 ``Popen`` 有没有抛错是不够的：进程起得来却立刻以非 0 退出（没有可用的
    文件管理器、mime 默认处理器指向不存在的程序等）同样是失败，必须让调用方
    知道，才能走剪贴板兜底、给用户反馈。
    """
    try:
        proc = subprocess.Popen(
            cmd, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    try:
        # 只留很短的启动观察窗口：文件管理器正常会长期运行，超过窗口即视为成功。
        # 原先等 1.5 秒会在 Linux 上把 Tk 主线程卡住；0.2 秒足以捕获“立刻非 0 退出”。
        return proc.wait(timeout=0.2) == 0
    except subprocess.TimeoutExpired:
        return True                          # 仍在运行（文件管理器窗口）→ 成功


# Linux 上按顺序尝试的"真正的文件管理器"（桌面自带的最优先）。
# 不能只依赖 ``xdg-open <目录>``：``inode/directory`` 的 mime 默认处理器可能是
# 搜索工具（Kali 上实测就是 org.xfce.Catfish）甚至指向不存在的程序，于是
# "打开目录"没反应。
_LINUX_FILE_MANAGERS = (
    "thunar", "nautilus", "nemo", "dolphin", "caja", "pcmanfm", "pcmanfm-qt",
)


def open_folder(path: Path) -> bool:
    """用系统文件管理器打开目录；成功返回 ``True``。

    失败（本机对 shell open 受限、没有可用文件管理器等）返回 ``False``，
    由调用方决定兜底方式（缓存挑选器会回退为把绝对路径写入剪贴板）。

    打开目录是**有意的用户动作**，故交给系统外壳执行；但要**验证它真的成功**，
    否则失败会表现为"点了没反应"。
    """
    path = Path(path)
    if sys.platform == "win32":
        try:
            os.startfile(path)
        except OSError:
            return False
        return True

    target = str(path)
    env = _child_env()
    if sys.platform == "darwin":
        return _launch(["open", target], env)

    exe = next((p for fm in _LINUX_FILE_MANAGERS if (p := shutil.which(fm))), None)
    if exe is not None and _launch([exe, target], env):
        return True
    return _launch(["xdg-open", target], env)


# ---------------------------------------------------------------------------
# 日志：写入文件（带轮转），并在无控制台时接管 stdout / stderr
# ---------------------------------------------------------------------------
LOG_NAME = "tg_picker"              # 三个入口共用同一个日志器
_LOG_MAX_BYTES = 2 * 1024 * 1024    # 单个日志文件上限 2 MiB
_LOG_BACKUPS = 3                    # 保留的历史文件数

# 运行时登记的敏感串（api_hash、手机号、代理密码等）。日志落盘前统一替换成
# ``***``：异常栈、第三方库的报错都可能顺手带出凭据，逐处小心不如出口兜底。
_SECRETS: set[str] = set()
_MIN_SECRET_LEN = 6                 # 过短的串（如验证码）替换会误伤普通数字


def register_secret(value: str | None) -> None:
    """登记一个敏感串；之后写日志时它会被替换成 ``***``。"""
    if isinstance(value, str):
        value = value.strip()
        if len(value) >= _MIN_SECRET_LEN:
            _SECRETS.add(value)


def clear_secrets() -> None:
    """清空登记表（仅供测试；正常运行时登记一次、进程结束即消失）。"""
    _SECRETS.clear()


class _SecretFilter(logging.Filter):
    """在日志出口把已登记的敏感串替换成掩码。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if not _SECRETS:
            return True
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = message
        for secret in sorted(_SECRETS, key=len, reverse=True):
            redacted = redacted.replace(secret, "***")
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


class _LogWriter:
    """把 ``print()`` / traceback 的输出喂给 logging（pythonw 无控制台时使用）。

    逐行转发：stdout 记为 INFO、stderr 记为 ERROR（traceback 走 stderr）。
    """

    def __init__(self, logger: logging.Logger, level: int) -> None:
        self._logger = logger
        self._level = level
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line:
                self._logger.log(self._level, line)
        return len(text)

    def flush(self) -> None:
        if self._buf:
            self._logger.log(self._level, self._buf)
            self._buf = ""


def enable_file_log(log_path: Path) -> Path | None:
    """把日志写入文件（带轮转），并在无控制台时接管 ``stdout`` / ``stderr``。

    为什么放在 Python 侧、而不是让 ``.cmd`` 做 ``>log`` 重定向：

    - ``pythonw`` 启动的进程没有控制台，``sys.stdout`` / ``sys.stderr`` 都是 ``None``，
      任何 traceback 与 ``print(..., file=sys.stderr)`` 都会**无声丢失**；
    - 批处理的重定向依赖句柄继承与引号，在 Windows 上很容易出岔子——本项目刚因为
      ``.cmd`` 里的非 ASCII 踩过坑，这里不再让 shell 承担这类职责。

    只在**没有控制台**时接管（``sys.stderr`` 为 ``None``，或已被本函数接过）；
    从终端用 ``python.exe`` 运行时保留控制台输出，方便开发调试。重复调用（例如启动后
    用户又改了数据目录、需要把日志改指到新位置）会把日志**改指到新路径**且不叠加 handler；
    用 :class:`~logging.handlers.RotatingFileHandler` 做轮转，避免日志无限增长。
    返回日志文件路径；未接管时返回 ``None``。
    """
    # 有真实控制台（python.exe）时不接管；但若 stdout/stderr 已是本模块的 _LogWriter，
    # 说明此前已接管过——此时允许再次调用，把日志改指到新路径（见上）。
    if sys.stderr is not None and not isinstance(sys.stderr, _LogWriter):
        return None
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(LOG_NAME)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    # 同一进程内重复调用时不叠加 handler：先关掉旧文件再开新的
    for old in list(logger.handlers):
        logger.removeHandler(old)
        try:
            old.close()
        except Exception:
            pass
    handler = RotatingFileHandler(
        log_path, maxBytes=_LOG_MAX_BYTES, backupCount=_LOG_BACKUPS,
        encoding="utf-8", errors="replace",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    handler.addFilter(_SecretFilter())
    logger.addHandler(handler)

    sys.stdout = _LogWriter(logger, logging.INFO)
    sys.stderr = _LogWriter(logger, logging.ERROR)
    return log_path


def load_config(path: Path) -> dict:
    """读取 JSON 配置。

    文件不存在时静默返回空 dict；文件损坏时告警到 stderr 后同样返回空 dict
    ——配置不可用不应让整个工具起不来。
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception as exc:
        print(f"[config] 读取 {path} 失败：{exc}", file=sys.stderr)
        return {}
    return data if isinstance(data, dict) else {}


def save_config(path: Path, data: dict, merge: bool = True,
                mode: int | None = None) -> None:
    """写回 JSON 配置。

    ``merge=True``（默认）时先读旧内容再合并，避免覆盖其它键；``mode`` 非空时
    写后设置文件权限（在线挑选器的配置含凭据，用 ``0o600``）。写入失败只告警，
    不影响正在进行的操作。

    **注意 ``mode`` 只在 POSIX 上构成访问控制**：Windows 的 ``os.chmod`` 只能切换
    只读位，无法限制其它用户读取。也就是说 Windows 下"凭据受 0600 保护"并不成立，
    实际防护取决于数据目录自身的 ACL（README「安全边界」已写明）。
    """
    path = Path(path)
    try:
        merged = load_config(path) if merge else {}
        merged.update(data)
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(merged, ensure_ascii=False, indent=2)
        # 先写同目录临时文件再原子替换：写到一半断电/崩溃时，旧配置仍是完好的，
        # 不会留下半截 JSON 让下次启动读不回凭据。
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if mode is not None:
                os.chmod(tmp_name, mode)
            os.replace(tmp_name, path)
        finally:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        if mode is not None:
            path.chmod(mode)
    except Exception as exc:
        print(f"[config] 写入 {path} 失败：{exc}", file=sys.stderr)