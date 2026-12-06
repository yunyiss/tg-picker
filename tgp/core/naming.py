"""输出文件命名模板（缓存模式与 API 模式共用）。

模板只描述**扩展名之前的部分**，扩展名由调用方追加；留空则沿用原来的默认命名。
可用占位符：

    {stem}      原文件名（去扩展名），无原名时是调用方给的默认名
    {date}      YYYY-MM-DD
    {time}      HHMMSS
    {datetime}  YYYYMMDD_HHMMSS
    {msg_id}    消息编号（缓存模式为短哈希）
    {kind}      image / video / file
    {size}      人类可读大小（如 1.2MB）

未知占位符原样保留；渲染结果仍会经过 Windows 文件名净化。
"""
from __future__ import annotations

import re
from datetime import datetime

_ILLEGAL = '<>:"/\\|?*'
# Windows 保留设备名：即使带扩展名（如 CON.jpg）也建不出来，统一加前缀规避。
_RESERVED_NAMES = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_TOKEN_RE = re.compile(r"\{(stem|date|time|datetime|msg_id|kind|size)\}")


def sanitize(name: str, maxlen: int = 120) -> str:
    """把字符串净化成 Windows 可用的文件名片段。

    除非法字符、控制字符与结尾的点/空格外，还要规避 ``CON`` / ``NUL`` /
    ``COM1`` 这类保留设备名——它们即使带扩展名也无法创建。
    """
    cleaned = "".join("_" if (c in _ILLEGAL or ord(c) < 32) else c for c in name)
    cleaned = cleaned.rstrip(" .")[:maxlen]
    if not cleaned:
        return "unnamed"
    if cleaned.split(".", 1)[0].upper() in _RESERVED_NAMES:
        cleaned = "_" + cleaned[:maxlen - 1]
    return cleaned


def human_size(size: int | None) -> str:
    """把字节数格式化成适合放进文件名的短形式（1.2MB）。"""
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)}B"
            return f"{value:.1f}{unit}"
        value /= 1024
    return f"{int(value)}B"  # pragma: no cover - 循环必然返回


def render_name(
    template: str,
    *,
    stem: str,
    when: datetime | None,
    msg_id: object,
    kind: str,
    size: int | None,
    ext: str,
) -> str:
    """按模板渲染输出文件名（含扩展名）。

    ``template`` 为空/仅空白时返回 ``sanitize(stem) + ext``，与旧行为一致。
    模板里若已显式写出相同扩展名，不重复追加。
    """
    base_stem = sanitize(stem)
    text = (template or "").strip()
    if not text:
        return f"{base_stem}{ext}"

    moment = when or datetime.now()
    values = {
        "stem": base_stem,
        "date": moment.strftime("%Y-%m-%d"),
        "time": moment.strftime("%H%M%S"),
        "datetime": moment.strftime("%Y%m%d_%H%M%S"),
        "msg_id": str(msg_id or ""),
        "kind": kind or "",
        "size": human_size(size),
    }
    rendered = _TOKEN_RE.sub(lambda m: values[m.group(1)], text).strip()
    name = sanitize(rendered or base_stem)
    if ext and not name.lower().endswith(ext.lower()):
        name += ext
    return name
