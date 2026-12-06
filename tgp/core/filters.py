"""媒体筛选表达式（缓存模式与 API 模式共用）。

表达式由分号或换行分隔，支持：

    size>=10MB            大小（B/KB/MB/GB/TB，可写小数）
    date>=2026-01-01      日期（YYYY-MM-DD / YYYY/MM/DD）
    kind=image,video      类型（image/photo 等价、video、file）
    ext=jpg,png           扩展名（可省略前导点）
    name~关键词            文件名包含关键词（忽略大小写）

留空表示不筛选。解析失败抛 :class:`FilterError`，由界面翻译成用户可读提示。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

_CLAUSE_RE = re.compile(r"^\s*([A-Za-z_]+)\s*(>=|<=|!=|=|~|>|<)\s*(.*)$")
_SIZE_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB)?$", re.IGNORECASE)
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d")
_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024 ** 2,
               "GB": 1024 ** 3, "TB": 1024 ** 4}
_KIND_ALIASES = {"photo": "image", "picture": "image",
                 "image": "image", "video": "video", "file": "file"}


class FilterError(ValueError):
    """筛选表达式无法解析；``code`` 供界面映射成文案。"""

    def __init__(self, code: str, clause: str = "", detail: str = "") -> None:
        super().__init__(f"{code}: {clause} {detail}".strip())
        self.code = code
        self.clause = clause
        self.detail = detail


def normalize_kind(kind: str) -> str:
    """把 photo/image 统一成 image，供筛选与展示共用。"""
    return _KIND_ALIASES.get((kind or "").lower(), (kind or "").lower())


@dataclass(frozen=True)
class MediaQuery:
    """一条已解析的筛选条件；空集合/None 表示该维度不限制。"""

    kinds: frozenset[str] = frozenset()
    exts: frozenset[str] = frozenset()
    min_size: int | None = None
    max_size: int | None = None
    min_date: date | None = None
    max_date: date | None = None
    name: str = ""

    def matches(self, *, size: int | None, when: datetime | date | None,
                kind: str, ext: str, name: str) -> bool:
        if self.kinds and normalize_kind(kind) not in self.kinds:
            return False
        ext_norm = (ext or "").lstrip(".").lower()
        if self.exts and ext_norm not in self.exts:
            return False
        value = size or 0
        if self.min_size is not None and value < self.min_size:
            return False
        if self.max_size is not None and value > self.max_size:
            return False
        if self.min_date is not None or self.max_date is not None:
            day = when.date() if isinstance(when, datetime) else when
            if day is None:
                return False
            if self.min_date is not None and day < self.min_date:
                return False
            if self.max_date is not None and day > self.max_date:
                return False
        return not (self.name and self.name not in (name or "").lower())


def parse_filter(text: str) -> MediaQuery | None:
    """解析表达式；空表达式返回 ``None``（不过滤）。"""
    clauses = [c.strip() for c in re.split(r"[;\n]", text or "") if c.strip()]
    if not clauses:
        return None

    kinds: set[str] = set()
    exts: set[str] = set()
    min_size = max_size = None
    min_date = max_date = None
    name = ""

    for clause in clauses:
        match = _CLAUSE_RE.match(clause)
        if match is None:
            raise FilterError("syntax", clause)
        field, op, value = (part.strip() for part in match.groups())
        if op == "!=":
            raise FilterError("syntax", clause)
        key = field.lower()
        if key == "type":
            key = "kind"
        elif key == "format":
            key = "ext"
        if key == "size":
            min_size, max_size = _parse_size(op, value, clause, min_size, max_size)
        elif key == "date":
            min_date, max_date = _parse_date(op, value, clause, min_date, max_date)
        elif key == "kind":
            kinds = _parse_kinds(value, clause)
        elif key == "ext":
            exts = _parse_exts(value, clause)
        elif key == "name":
            if op not in ("=", "~") or not value:
                raise FilterError("syntax", clause)
            name = value.lower()
        else:
            raise FilterError("field", clause, field)

    return MediaQuery(
        kinds=frozenset(kinds), exts=frozenset(exts),
        min_size=min_size, max_size=max_size,
        min_date=min_date, max_date=max_date, name=name,
    )


def _parse_size(op: str, value: str, clause: str,
                cur_min: int | None, cur_max: int | None) -> tuple[int | None, int | None]:
    match = _SIZE_RE.match(value)
    if match is None:
        raise FilterError("size", clause, value)
    amount = float(match.group(1))
    unit = (match.group(2) or "B").upper()
    size = int(amount * _SIZE_UNITS[unit])
    if op in (">", ">="):
        return max(cur_min or 0, size + (1 if op == ">" else 0)), cur_max
    if op in ("<", "<="):
        limit = size - (1 if op == "<" else 0)
        return cur_min, min(cur_max, limit) if cur_max is not None else limit
    return size, size


def _parse_date(op: str, value: str, clause: str,
                cur_min: date | None, cur_max: date | None) -> tuple[date | None, date | None]:
    parsed: date | None = None
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(value, fmt).date()
            break
        except ValueError:
            continue
    if parsed is None:
        raise FilterError("date", clause, value)
    if op in (">", ">="):
        day = parsed + timedelta(days=1) if op == ">" else parsed
        return max(cur_min, day) if cur_min else day, cur_max
    if op in ("<", "<="):
        day = parsed - timedelta(days=1) if op == "<" else parsed
        return cur_min, min(cur_max, day) if cur_max else day
    return parsed, parsed


def _parse_kinds(value: str, clause: str) -> set[str]:
    parts = {p.strip().lower() for p in re.split(r"[|,]", value) if p.strip()}
    if not parts:
        raise FilterError("kind", clause, value)
    unknown = parts - set(_KIND_ALIASES)
    if unknown:
        raise FilterError("kind", clause, ",".join(sorted(unknown)))
    return {_KIND_ALIASES[p] for p in parts}


def _parse_exts(value: str, clause: str) -> set[str]:
    parts = {p.strip().lstrip(".").lower()
             for p in re.split(r"[|,]", value) if p.strip()}
    if not parts:
        raise FilterError("field", clause, value)
    return parts
