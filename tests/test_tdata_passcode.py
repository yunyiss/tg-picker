"""Telegram 7.3.1 本地密码（KD2 wrap）回归测试。

用合成 fixture 覆盖三条 KDF 路径，不依赖真实账号数据：

- KD2 + Argon2id（7.3.1 默认）
- KD2 + scrypt（低版本 OpenSSL 回退）
- 旧版 key_datas（三 QByteArray + PBKDF2），确认兼容未回退
"""
from __future__ import annotations

import hashlib
import os
import struct
import sys
from pathlib import Path

import pytest
from Crypto.Cipher import AES

from tgp.core import cache_source as cs
from tgp.core import tdata_passcode
from tgp.paths import VENDOR_DIR

if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))

from tg_scoop.exceptions import PasswordRequiredError  # noqa: E402
from tg_scoop.tdata_reader import (  # noqa: E402
    create_local_key,
    prepare_aes_oldmtp,
)

LOCAL_KEY = bytes(range(256))
SALT = b"s" * 32
TDF_VERSION = 7_003_001


def _qbytes(data: bytes) -> bytes:
    return len(data).to_bytes(4, "big") + data


def _ige_encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-256-IGE 加密（解密逻辑的逆运算，仅测试构造 fixture 用）。

    解密为 ``P[i] = D(C[i] ^ P[i-1]) ^ C[i-1]``，故加密为
    ``C[i] = E(P[i] ^ C[i-1]) ^ P[i-1]``——第二次异或必须在加密之后。
    """
    aes = AES.new(key, AES.MODE_ECB)
    out = bytearray()
    prev_c, prev_p = iv[:16], iv[16:]
    for off in range(0, len(data), 16):
        block = data[off:off + 16]
        x = bytes(a ^ b for a, b in zip(block, prev_c, strict=False))
        cipher = bytes(a ^ b for a, b in zip(aes.encrypt(x), prev_p, strict=False))
        out += cipher
        prev_c, prev_p = cipher, block
    return bytes(out)


def _encrypt_local(payload: bytes, key: bytes) -> bytes:
    """构造 tdesktop 的 local 加密块：msg_key + IGE 密文。"""
    plain = struct.pack("<I", 4 + len(payload)) + payload
    plain += b"\0" * ((-len(plain)) % 16)
    msg_key = hashlib.sha1(plain).digest()[:16]
    aes_key, aes_iv = prepare_aes_oldmtp(key, msg_key)
    return msg_key + _ige_encrypt(plain, aes_key, aes_iv)


def _tdf(payload: bytes) -> bytes:
    magic = b"TDF$"
    version = TDF_VERSION.to_bytes(4, "little")
    tail = hashlib.md5(
        payload + len(payload).to_bytes(4, "little") + version + magic
    ).digest()
    return magic + version + payload + tail


def _wrap(kind: int, memory: int, time_: int, parallel: int,
          salt: bytes, encrypted: bytes) -> bytes:
    return (
        struct.pack(">IIIII", 1, kind, memory, time_, parallel)
        + _qbytes(salt)
        + _qbytes(encrypted)
    )


def _kd2(wrap: bytes) -> bytes:
    # KD2 | version=2 | app_lock=1 | wrap_count=1 | wrap
    return b"KD2\0" + struct.pack(">III", 2, 1, 1) + wrap


def _kd2_payload(wrap: bytes) -> bytes:
    """key_datas 里 KD2 也是一个 QByteArray（长度前缀 + 内容）。"""
    return _qbytes(_kd2(wrap))


def _kd2_empty() -> bytes:
    """7.5.3 未设置本地密码时写入的空 KD2 占位块。"""
    # KD2 | version=2 | app_lock=0 | wrap_count=0
    return b"KD2\0" + struct.pack(">III", 2, 0, 0)


def _write_tdata(tmp_path: Path, key_datas: bytes) -> Path:
    tdata = tmp_path / "tdata"
    (tdata / "user_data" / "cache").mkdir(parents=True)
    (tdata / "key_datas").write_bytes(key_datas)
    return tdata


def _argon2_wrap(passcode: str, *, memory: int = 8192, time_: int = 1) -> bytes:
    from argon2.low_level import Type, hash_secret_raw

    key = hash_secret_raw(
        passcode.encode(), SALT,
        time_cost=time_, memory_cost=memory, parallelism=1,
        hash_len=256, type=Type.ID,
    )
    return _wrap(1, memory, time_, 1, SALT, _encrypt_local(LOCAL_KEY, key))


def test_kd2_argon2id_roundtrip(tmp_path: Path):
    tdata = _write_tdata(tmp_path, _tdf(_kd2_payload(_argon2_wrap("test-pass"))))
    assert tdata_passcode.has_kd2(tdata)
    assert tdata_passcode.read_kd2_local_key(tdata, "test-pass") == LOCAL_KEY


def test_kd2_argon2id_wrong_passcode(tmp_path: Path):
    tdata = _write_tdata(tmp_path, _tdf(_kd2_payload(_argon2_wrap("test-pass"))))
    with pytest.raises(tdata_passcode.PasscodeError) as info:
        tdata_passcode.read_kd2_local_key(tdata, "wrong-pass")
    assert info.value.kind == "wrong"


def test_kd2_empty_passcode_requires_password(tmp_path: Path):
    tdata = _write_tdata(tmp_path, _tdf(_kd2_payload(_argon2_wrap("test-pass"))))
    with pytest.raises(PasswordRequiredError):
        tdata_passcode.read_kd2_local_key(tdata, "")


def test_kd2_scrypt_roundtrip(tmp_path: Path):
    n, r, p = 1 << 14, 8, 1
    key = hashlib.scrypt(b"pw", salt=SALT, n=n, r=r, p=p, dklen=256)
    wrap = _wrap(2, n, r, p, SALT, _encrypt_local(LOCAL_KEY, key))
    tdata = _write_tdata(tmp_path, _tdf(_kd2_payload(wrap)))
    assert tdata_passcode.read_kd2_local_key(tdata, "pw") == LOCAL_KEY


def test_kd2_unknown_kdf_is_reported_as_unsupported(tmp_path: Path):
    wrap = _wrap(99, 8192, 1, 1, SALT, b"x" * 32)
    tdata = _write_tdata(tmp_path, _tdf(_kd2_payload(wrap)))
    with pytest.raises(tdata_passcode.PasscodeError) as info:
        tdata_passcode.read_kd2_local_key(tdata, "pw")
    assert info.value.kind == "unsupported"


def test_kd2_without_argon2_dependency_is_unsupported(tmp_path: Path, monkeypatch):
    tdata = _write_tdata(tmp_path, _tdf(_kd2_payload(_argon2_wrap("test-pass"))))
    monkeypatch.setattr(tdata_passcode, "_argon2", None)
    with pytest.raises(tdata_passcode.PasscodeError) as info:
        tdata_passcode.read_kd2_local_key(tdata, "test-pass")
    assert info.value.kind == "unsupported"


def test_parse_wraps_rejects_truncated_blob():
    with pytest.raises(ValueError):
        tdata_passcode.parse_wraps(b"KD2\0" + b"\0\0\0\2")


def test_parse_wraps_accepts_empty_kd2():
    """7.5.3 的 wrap_count=0 是合法占位块，不应再被当成损坏数据。"""
    assert tdata_passcode.parse_wraps(_kd2_empty()) == []


def test_empty_kd2_direct_read_is_rejected_clearly(tmp_path: Path):
    """直接读取空 KD2 应报“没有 wrap”，而不是误导成密码错误。"""
    tdata = _write_tdata(tmp_path, _tdf(_qbytes(_kd2_empty())))
    with pytest.raises(ValueError, match="no passcode wraps"):
        tdata_passcode.read_kd2_local_key(tdata, "")


def test_legacy_key_datas_still_works(tmp_path: Path):
    """旧格式不能被新分支误伤：仍走 tg-scoop 的 PBKDF2 路径。"""
    passcode = "pw"
    passcode_key = create_local_key(passcode.encode(), SALT)
    payload = (
        _qbytes(SALT)
        + _qbytes(_encrypt_local(LOCAL_KEY, passcode_key))
        + _qbytes(b"")
    )
    tdata = _write_tdata(tmp_path, _tdf(payload))
    assert not tdata_passcode.has_kd2(tdata)
    assert cs.get_reader(tdata, passcode).cache_roots()


def test_empty_kd2_without_passcode_uses_legacy_path(tmp_path: Path):
    """回归：7.5.3 无密码时的空 KD2 不能阻止正常的无密码读取。

    真实结构是旧的三段式 key_datas 后面追加一个 ``wrap_count=0`` 的 KD2；
    ``has_kd2`` 必须返回 False，让 ``CacheReader`` 回落 ``read_local_key("")``。
    """
    passcode_key = create_local_key(b"", SALT)
    legacy = (
        _qbytes(SALT)
        + _qbytes(_encrypt_local(LOCAL_KEY, passcode_key))
        + _qbytes(b"")
    )
    tdata = _write_tdata(tmp_path, _tdf(legacy + _qbytes(_kd2_empty())))

    assert not tdata_passcode.has_kd2(tdata)
    assert cs.get_reader(tdata, "").cache_roots()


def test_has_kd2_requires_an_actual_wrap(tmp_path: Path, monkeypatch):
    """多个 KD2 块时，只要有一个带 wrap 就仍按受密码保护处理。"""
    empty = _kd2_empty()
    protected = _kd2(_argon2_wrap("test-pass"))

    monkeypatch.setattr(tdata_passcode, "_read_blobs", lambda _t: [empty])
    assert not tdata_passcode.has_kd2(tmp_path)

    monkeypatch.setattr(tdata_passcode, "_read_blobs",
                        lambda _t: [empty, protected])
    assert tdata_passcode.has_kd2(tmp_path)


def test_empty_kd2_before_protected_block_still_reads(tmp_path: Path):
    """空 KD2 排在前面时，不能遮住后面真正带 wrap 的 KD2。"""
    passcode_key = create_local_key(b"", SALT)
    legacy = (
        _qbytes(SALT)
        + _qbytes(_encrypt_local(LOCAL_KEY, passcode_key))
        + _qbytes(b"")
    )
    key_datas = _tdf(
        legacy
        + _qbytes(_kd2_empty())
        + _qbytes(_kd2(_argon2_wrap("test-pass")))
    )
    tdata = _write_tdata(tmp_path, key_datas)

    assert tdata_passcode.has_kd2(tdata)
    assert tdata_passcode.read_kd2_local_key(tdata, "test-pass") == LOCAL_KEY


def test_cache_reader_maps_kd2_errors(tmp_path: Path):
    tdata = _write_tdata(tmp_path, _tdf(_kd2_payload(_argon2_wrap("test-pass"))))
    assert cs.get_reader(tdata, "test-pass").cache_roots()
    with pytest.raises(cs.WrongPasscodeError):
        cs.get_reader(tdata, "wrong-pass")
    with pytest.raises(cs.PasscodeRequiredError):
        cs.get_reader(tdata, "")


@pytest.mark.skipif(
    not os.environ.get("TGP_TDATA_PASSCODE"),
    reason="设置 TDATA_PATH 与 TGP_TDATA_PASSCODE 后跑真实带锁 tdata",
)
def test_real_tdata_with_passcode(tdata_dir: Path):
    """真实环境回归：用带本地密码的 tdata 派生密钥（默认跳过）。"""
    passcode = os.environ["TGP_TDATA_PASSCODE"]
    reader = cs.get_reader(tdata_dir, passcode)
    assert reader.cache_roots()
