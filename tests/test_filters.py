"""筛选表达式纯逻辑测试（不依赖 tdata / 网络）。"""
from __future__ import annotations

from datetime import date, datetime

import pytest

from tgp.core.filters import FilterError, MediaQuery, normalize_kind, parse_filter


def test_empty_expression_means_no_filter():
    assert parse_filter("") is None
    assert parse_filter("  ;\n ") is None


def test_parse_all_supported_fields():
    q = parse_filter(
        "size>=10MB; date>=2026-01-01; kind=image,video; ext=jpg,png; name~Abc")
    assert q is not None
    assert q.min_size == 10 * 1024 ** 2
    assert q.min_date == date(2026, 1, 1)
    assert q.kinds == frozenset({"image", "video"})
    assert q.exts == frozenset({"jpg", "png"})
    assert q.name == "abc"


def test_matches_normalizes_kind_ext_and_name():
    q = parse_filter("kind=image; ext=.jpg; name~holiday")
    assert q is not None
    assert q.matches(size=10, when=datetime(2026, 5, 1), kind="photo",
                     ext=".JPG", name="Summer Holiday 01.jpg")
    assert not q.matches(size=10, when=datetime(2026, 5, 1), kind="video",
                         ext=".mp4", name="holiday.mp4")
    assert normalize_kind("photo") == "image"


def test_date_and_size_boundaries():
    q = parse_filter("date=2026-02-03; size<=1KB")
    assert q is not None
    assert q.matches(size=1024, when=datetime(2026, 2, 3, 23, 59), kind="image",
                     ext=".jpg", name="a")
    assert not q.matches(size=1025, when=datetime(2026, 2, 3), kind="image",
                         ext=".jpg", name="a")
    assert not q.matches(size=100, when=datetime(2026, 2, 4), kind="image",
                         ext=".jpg", name="a")


def test_strict_greater_adds_one_byte():
    q = parse_filter("size>1KB")
    assert isinstance(q, MediaQuery)
    assert q.min_size == 1025


def test_unknown_field_and_bad_values_raise_codes():
    cases = {
        "foo=1": "field",
        "size<=abc": "size",
        "date>=2026-13-01": "date",
        "kind=audio": "kind",
        "no-operator": "syntax",
        "size!=1KB": "syntax",
    }
    for text, code in cases.items():
        with pytest.raises(FilterError) as exc:
            parse_filter(text)
        assert exc.value.code == code
