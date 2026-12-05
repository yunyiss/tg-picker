"""查看器图片缓存的纯逻辑测试（LRU、字节上限、原图优先）。"""
from __future__ import annotations

from PIL import Image

from tgp.ui.image_cache import ImageCache


def _img(w: int = 10, h: int = 10, color: str = "red") -> Image.Image:
    return Image.new("RGB", (w, h), color)


def test_put_get_and_original_wins() -> None:
    cache = ImageCache(max_items=3, max_bytes=10_000)
    thumb = _img()
    cache.put("a", thumb, False)
    hit = cache.get("a")
    assert hit is not None and hit[0] is thumb and hit[1] is False

    original = _img(20, 20)
    cache.put("a", original, True)
    hit = cache.get("a")
    assert hit is not None and hit[0] is original and hit[1] is True

    # 后来的预览不能把原图降级
    cache.put("a", _img(5, 5), False)
    hit = cache.get("a")
    assert hit is not None and hit[0] is original and hit[1] is True


def test_evicts_by_item_count() -> None:
    cache = ImageCache(max_items=2, max_bytes=10_000)
    for i in range(3):
        cache.put(i, _img(), True)
    assert cache.get(0) is None
    assert cache.get(1) is not None
    assert cache.get(2) is not None
    assert len(cache) == 2


def test_evicts_by_byte_budget() -> None:
    # 10x10 RGB ≈ 300 字节；上限 700 只能放两张
    cache = ImageCache(max_items=10, max_bytes=700)
    for key in ("a", "b", "c"):
        cache.put(key, _img(), True)
    assert len(cache) == 2
    assert cache.get("a") is None
    assert cache.get("c") is not None


def test_single_oversized_image_is_not_cached() -> None:
    cache = ImageCache(max_items=10, max_bytes=100)
    cache.put("big", _img(), True)
    assert cache.get("big") is None


def test_clear() -> None:
    cache = ImageCache()
    cache.put("a", _img(), True)
    cache.clear()
    assert cache.get("a") is None
    assert len(cache) == 0
