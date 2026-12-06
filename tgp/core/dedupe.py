"""保存历史索引（去重）。

记录「来源 + 条目标识 + 大小」与文件 SHA-256，保存前据此跳过重复项。
索引落在数据目录的 ``dedupe.json``，写入采用临时文件 + 原子替换；
文件损坏/不可写时退化为「没有历史记录」，不影响正常保存。

本模块不依赖 Tk，缓存模式与 API 模式共用。
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from tgp import app_paths

INDEX_NAME = "dedupe.json"
VERSION = 1


def default_path() -> Path:
    """索引文件路径（数据目录下，随便携/用户目录走）。"""
    return app_paths.data_dir() / INDEX_NAME


def item_key(source: str, item_id: object, size: int | None) -> str:
    """身份键：同一来源、同一条目、同一大小视为同一条媒体。"""
    return f"{source}|{item_id}|{int(size or 0)}"


def _exists(path: object) -> bool:
    """记录的输出文件是否仍然存在（用户可能已手动删除）。"""
    if not isinstance(path, str) or not path:
        return False
    try:
        return Path(path).is_file()
    except OSError:
        return False


def _same_path(left: object, right: str) -> bool:
    """两个路径是否指向同一位置（Windows 下忽略大小写）。"""
    try:
        return (os.path.normcase(os.path.abspath(str(left)))
                == os.path.normcase(os.path.abspath(right)))
    except (OSError, ValueError):
        return False


class DedupeIndex:
    """已保存媒体索引；内存中维护身份键与摘要集合，落盘由调用方触发。"""

    def __init__(self, path: Path | None = None,
                 items: dict[str, dict[str, Any]] | None = None) -> None:
        self.path = Path(path) if path is not None else default_path()
        self._items: dict[str, dict[str, Any]] = dict(items or {})
        self.dirty = False

    @classmethod
    def load(cls, path: Path | None = None) -> DedupeIndex:
        """读取索引；不存在或损坏时返回空索引。"""
        index = cls(path)
        try:
            raw = json.loads(index.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return index
        items = raw.get("items") if isinstance(raw, dict) else None
        if not isinstance(items, dict):
            return index
        index._items = {
            str(k): v for k, v in items.items() if isinstance(v, dict)
        }
        return index

    @classmethod
    def load_default(cls) -> DedupeIndex:
        return cls.load(default_path())

    def is_known(self, source: str, item_id: object, size: int | None) -> bool:
        """该条目之前是否成功保存过，且输出文件仍然存在。"""
        entry = self._items.get(item_key(source, item_id, size))
        return bool(entry and _exists(entry.get("output_path")))

    def existing_path(self, digest: str | None,
                      exclude: str | None = None) -> str | None:
        """相同内容仍存在的输出路径；没有则返回 ``None``。

        ``exclude`` 用于排除**本次刚写出**的文件：重新保存被手动删除的媒体时，
        新文件会复用同一文件名，若不排除就会被误判为历史重复。
        """
        if not digest:
            return None
        for entry in self._items.values():
            if entry.get("sha256") != str(digest):
                continue
            path = entry.get("output_path")
            if not _exists(path):
                continue
            if exclude is not None and _same_path(path, exclude):
                continue
            return str(path)
        return None

    def digest_known(self, digest: str | None) -> bool:
        """相同内容（SHA-256）是否已经保存过，且文件仍然存在。"""
        return self.existing_path(digest) is not None

    def record(self, source: str, item_id: object, size: int | None,
               digest: str | None, name: str = "",
               output_path: str | None = None) -> None:
        """登记一次保存结果；``digest`` 可为空（哈希失败时仍记身份）。

        ``output_path`` 用于下次判断「文件是否还在」：用户手动删除后，
        同一媒体应允许重新保存，而不是被历史记录永久跳过。
        """
        key = item_key(source, item_id, size)
        self._items[key] = {
            "sha256": digest or "",
            "name": name,
            "output_path": output_path or "",
            "saved_at": datetime.now().isoformat(timespec="seconds"),
        }
        self.dirty = True

    def save(self) -> None:
        """原子写回索引；失败静默忽略（去重只是优化，不能影响保存）。"""
        if not self.dirty:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp",
                dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"version": VERSION, "items": self._items}, f,
                              ensure_ascii=False, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_name, self.path)
            finally:
                try:
                    if os.path.exists(tmp_name):
                        os.unlink(tmp_name)
                except OSError:
                    pass
            self.dirty = False
        except OSError:
            pass
