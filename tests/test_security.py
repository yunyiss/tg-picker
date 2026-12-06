"""质量与安全回归：凭据加密、日志脱敏、配置原子写入、文件名净化。"""
from __future__ import annotations

import json
import logging
import stat
import sys
from datetime import datetime
from pathlib import Path

import pytest

from tgp import ui_kit
from tgp.core import online_core, secret_store


def _close_log_handlers() -> None:
    logger = logging.getLogger(ui_kit.LOG_NAME)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()


@pytest.fixture(autouse=True)
def _isolate_secret_state():
    """每个用例前后清空日志 handler 与已登记敏感串，避免互相污染。"""
    _close_log_handlers()
    ui_kit.clear_secrets()
    yield
    _close_log_handlers()
    ui_kit.clear_secrets()


# ---------------------------------------------------------------------------
# 文件名净化
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["CON", "con", "NUL", "COM1", "lpt9"])
def test_sanitize_avoids_windows_reserved_device_names(name: str):
    """保留设备名即使带扩展名也无法创建，须加前缀。"""
    assert online_core.sanitize(name).startswith("_")


def test_sanitize_strips_illegal_chars_and_trailing_dots():
    assert online_core.sanitize("a/b:c") == "a_b_c"
    assert online_core.sanitize("name...") == "name"
    assert online_core.sanitize("\x01x") == "_x"


def test_sanitize_falls_back_for_empty_name():
    assert online_core.sanitize("...") == "unnamed"


def test_item_name_for_reserved_stem_is_writable_on_windows():
    """Telegram 传来的 CON.jpg 不能原样落盘。"""
    item = online_core.MediaItem(
        msg_id=1, date=datetime(2026, 1, 1),
        kind="photo", size=1, file_name="CON.jpg", mime="image/jpeg", msg=object(),
    )
    assert online_core.item_name(item).startswith("_CON")


# ---------------------------------------------------------------------------
# DPAPI / 跨平台降级
# ---------------------------------------------------------------------------
def test_secret_store_roundtrip_on_windows_else_passthrough():
    value = "0123456789abcdef0123456789abcdef"      # 形似 api_hash
    protected = secret_store.protect(value)
    if sys.platform == "win32":
        assert protected.startswith("dpapi:v1:")
        assert protected != value
        assert secret_store.unprotect(protected) == value
        assert secret_store.unprotect(secret_store.protect(value)) == value
    else:
        assert protected == value, "非 Windows 不做假加密，交给文件权限"
        assert secret_store.unprotect(value) == value
        # 从 Windows 拷来的密文在其它平台解不开：返回空串让用户重填
        assert secret_store.unprotect("dpapi:v1:AAAA") == ""


def test_secret_store_tolerates_corrupted_ciphertext():
    assert secret_store.unprotect("dpapi:v1:not-base64!") == ""
    assert secret_store.unprotect("plain-text") == "plain-text"


def test_protect_refuses_plaintext_when_dpapi_unavailable(monkeypatch):
    """Windows 上 DPAPI 失败时必须报错，绝不能静默把凭据写成明文。"""
    monkeypatch.setattr(secret_store, "sys",
                        type("_WinSys", (), {"platform": "win32"}))
    monkeypatch.setattr(secret_store, "_dpapi", lambda *_a, **_k: None)
    with pytest.raises(secret_store.SecretProtectionError):
        secret_store.protect("secret-value-123")


def test_secret_store_does_not_double_encrypt():
    once = secret_store.protect("secret-value-123")
    assert secret_store.protect(once) == once


# ---------------------------------------------------------------------------
# 配置文件
# ---------------------------------------------------------------------------
def test_online_config_encrypts_secret_fields(tmp_path: Path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(online_core, "CONFIG_PATH", path)
    online_core.save_config({
        "api_id": 12345,
        "api_hash": "0123456789abcdef0123456789abcdef",
        "phone": "+8613800000000",
        "proxy": "socks5://user:pass@127.0.0.1:1080",
    })

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["api_id"] == 12345, "api_id 不敏感，保持明文"
    if sys.platform == "win32":
        for key in ("api_hash", "phone", "proxy"):
            assert raw[key].startswith("dpapi:v1:"), f"{key} 应加密落盘"

    cfg = online_core.load_config()
    assert cfg["api_hash"] == "0123456789abcdef0123456789abcdef"
    assert cfg["phone"] == "+8613800000000"
    assert cfg["proxy"] == "socks5://user:pass@127.0.0.1:1080"


def test_online_config_skips_secret_when_dpapi_unavailable(tmp_path: Path, monkeypatch):
    """DPAPI 不可用时宁可丢字段，也不能把 api_hash/手机号明文写盘。"""
    path = tmp_path / "config.json"
    monkeypatch.setattr(online_core, "CONFIG_PATH", path)

    def fail(_text: str) -> str:
        raise secret_store.SecretProtectionError("no dpapi")

    monkeypatch.setattr(secret_store, "protect", fail)
    online_core.save_config({
        "api_id": 12345,
        "api_hash": "should-not-be-plain",
        "phone": "+8613800000000",
        "proxy": "socks5://user:pass@127.0.0.1:1080",
    })
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["api_id"] == 12345
    for key in ("api_hash", "phone", "proxy"):
        assert key not in raw, f"{key} 不应以明文落盘"


def test_online_config_reads_legacy_plaintext(tmp_path: Path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"api_hash": "legacy-hash", "phone": "+10000000000"}),
                    encoding="utf-8")
    monkeypatch.setattr(online_core, "CONFIG_PATH", path)
    cfg = online_core.load_config()
    assert cfg["api_hash"] == "legacy-hash"
    assert cfg["phone"] == "+10000000000"


def test_save_config_is_atomic_and_leaves_no_temp_files(tmp_path: Path):
    path = tmp_path / "nested" / "config.json"
    ui_kit.save_config(path, {"a": 1})
    ui_kit.save_config(path, {"b": 2})
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1, "b": 2}
    leftovers = [p for p in path.parent.iterdir() if p.suffix == ".tmp"]
    assert leftovers == []


def test_save_config_keeps_old_content_when_replace_fails(tmp_path, monkeypatch):
    """写入中途失败时旧配置必须完好，不能留下半截 JSON。"""
    path = tmp_path / "config.json"
    ui_kit.save_config(path, {"a": 1})

    def boom(_src, _dst):
        raise OSError("disk full")

    monkeypatch.setattr(ui_kit.os, "replace", boom)
    ui_kit.save_config(path, {"a": 2})

    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    assert [p for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 的 chmod 不构成访问控制")
def test_save_config_restricts_permissions_on_posix(tmp_path: Path):
    path = tmp_path / "config.json"
    ui_kit.save_config(path, {"a": 1}, mode=0o600)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# 日志脱敏
# ---------------------------------------------------------------------------
def test_file_log_redacts_registered_secrets(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ui_kit.sys, "stdout", None)
    monkeypatch.setattr(ui_kit.sys, "stderr", None)
    log = ui_kit.enable_file_log(tmp_path / "logs" / "a.log")
    assert log is not None

    secret = "+8613800000000"
    ui_kit.register_secret(secret)
    logging.getLogger(ui_kit.LOG_NAME).error("login failed for %s", secret)

    text = log.read_text(encoding="utf-8")
    assert secret not in text
    assert "***" in text


def test_short_values_are_not_registered_as_secrets():
    """验证码这类短数字不该被全局替换，否则日志里的普通数字会被误伤。"""
    ui_kit.register_secret("1234")
    assert ui_kit._SECRETS == set()
