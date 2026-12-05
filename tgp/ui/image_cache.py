"""查看器用到的原图/中等预览内存缓存。

关闭查看器后，已加载的原图如果立刻丢弃，再次打开就要重新解密/下载。
这里用一个小容量 LRU 在**进程内**保留最近几张图：

- 按解码后的 RGB 字节数估算占用，超过上限就淘汰最久未用的；
- 原图优先：同一张图已经有原图时，后来到达的预览不会把它降级；
- 线程安全：读图发生在查看器工作线程，写入发生在下载/解密线程。
"""
from __future__ import annotations

import threading
from collections import OrderedDict

from PIL import Image


class ImageCache:
    """带条数 + 字节上限的线程安全 LRU。"""

    def __init__(self, max_items: int = 3,
                 max_bytes: int = 128 * 1024 * 1024) -> None:
        self._max_items = max(1, max_items)
        self._max_bytes = max(1, max_bytes)
        self._items: OrderedDict[object, tuple[Image.Image, bool]] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    @staticmethod
    def _nbytes(image: Image.Image) -> int:
        return image.width * image.height * 3

    def get(self, key: object) -> tuple[Image.Image, bool] | None:
        """返回 ``(图片, 是否为原图)``；命中时顺便刷新 LRU 顺序。"""
        with self._lock:
            hit = self._items.get(key)
            if hit is None:
                return None
            self._items.move_to_end(key)
            return hit

    def put(self, key: object, image: Image.Image, original: bool) -> None:
        """写入一张图；同一键已有原图时，预览不会把它覆盖掉。"""
        size = self._nbytes(image)
        if size > self._max_bytes:
            return
        with self._lock:
            old = self._items.get(key)
            if old is not None:
                if old[1] and not original:
                    self._items.move_to_end(key)
                    return
                self._items.pop(key)
                self._bytes -= self._nbytes(old[0])
            self._items[key] = (image, original)
            self._bytes += size
            while (len(self._items) > self._max_items
                   or self._bytes > self._max_bytes):
                _, (evicted, _) = self._items.popitem(last=False)
                self._bytes -= self._nbytes(evicted)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
