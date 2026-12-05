"""Telegram Desktop 7.3.1 本地密码（passcode wrap）兼容层。

背景：旧版 ``key_datas`` 只有 ``(salt, key_encrypted, info_encrypted)`` 三个
QByteArray，密钥用 ``SHA512 + PBKDF2-HMAC-SHA512`` 派生；7.3.1 起新增了
``KD2`` 结构，把本地密钥再包一层内存困难 KDF（Argon2id 或 scrypt）。

本模块只做两件事：

- 识别 ``key_datas`` 里的 ``KD2`` 块；
- 按 wrap 中记录的 KDF 参数派生密钥并解密，返回 256 字节 LocalKey。

不改 ``_vendor/tg_scoop`` 原样副本；旧格式仍由它处理。
"""
from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tgp.paths import VENDOR_DIR

KD2_MAGIC = b"KD2\0"
KIND_ARGON2ID = 1
KIND_SCRYPT = 2
KEY_SIZE = 256

_MAX_WRAPS = 8
_MAX_SALT = 1024
_MAX_ENCRYPTED = 1 << 16
_MAX_MEMORY = 262144
_MAX_TIME = 64
_MAX_PARALLEL = 16
_MAX_SCRYPT_MEM = 256 * 1024 * 1024

_argon2: Any = None
try:  # 可选依赖：缺失时 KD2/Argon2id 会给出明确错误，而不是崩溃
    from argon2 import low_level as _argon2_module
except ImportError:  # pragma: no cover - 正常安装 requirements 后不会走到
    pass
else:
    _argon2 = _argon2_module


class PasscodeError(Exception):
    """KD2 密码处理失败；``kind`` 为 ``wrong`` 或 ``unsupported``。"""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or kind)
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True)
class PasscodeWrap:
    """一条 passcode wrap：KDF 参数 + salt + 被包裹的本地密钥。"""

    kind: int
    memory: int
    time: int
    parallel: int
    salt: bytes
    encrypted: bytes


def _ensure_vendor() -> None:
    """把内置解密内核加入搜索路径（与 cache_source 的加载策略一致）。"""
    path = str(VENDOR_DIR)
    if path not in sys.path:
        sys.path.insert(0, path)


def _read_blobs(tdata: Path) -> list[bytes]:
    """读取 ``key_datas`` 内的全部 QByteArray。"""
    _ensure_vendor()
    from tg_scoop.tdata_reader import QtStreamReader, read_tdf_file

    tdf = read_tdf_file(Path(tdata) / "key_datas")
    reader = QtStreamReader(tdf.encrypted_data)
    blobs: list[bytes] = []
    for _ in range(_MAX_WRAPS + 3):
        try:
            blobs.append(reader.read_bytes())
        except Exception:
            break
    return blobs


def _find_kd2(tdata: Path) -> bytes | None:
    """返回 KD2 块；旧格式返回 ``None``。"""
    try:
        for blob in _read_blobs(Path(tdata)):
            if blob.startswith(KD2_MAGIC):
                return blob
    except Exception:
        return None
    return None


def has_kd2(tdata: Path) -> bool:
    """判断 tdata 是否使用新版 KD2 密钥结构。"""
    return _find_kd2(Path(tdata)) is not None


def _u32(data: bytes, pos: int) -> int:
    if pos + 4 > len(data):
        raise ValueError("truncated KD2 header")
    return int.from_bytes(data[pos:pos + 4], "big", signed=False)


def _qbytes(data: bytes, pos: int) -> tuple[bytes, int]:
    """读取 Qt QByteArray（4 字节大端长度 + 内容）。"""
    length = _u32(data, pos)
    pos += 4
    if length > len(data) - pos:
        raise ValueError("truncated KD2 blob")
    return data[pos:pos + length], pos + length


def parse_wraps(blob: bytes) -> list[PasscodeWrap]:
    """解析 KD2 块内的 passcode wrap 列表。

    布局（7.3.1 实测）::

        "KD2\\0" | version | app_lock | wrap_count
        repeat: flags | kind | memory | time | parallel | salt | encrypted
    """
    if not blob.startswith(KD2_MAGIC):
        raise ValueError("not a KD2 blob")
    version = _u32(blob, 4)
    if version != 2:
        raise PasscodeError("unsupported", f"KD2 v{version}")
    pos = 8
    _app_lock = _u32(blob, pos)
    count = _u32(blob, pos + 4)
    pos += 8
    if not 1 <= count <= _MAX_WRAPS:
        raise ValueError(f"bad KD2 wrap count: {count}")
    wraps: list[PasscodeWrap] = []
    for _ in range(count):
        _flags = _u32(blob, pos)
        kind = _u32(blob, pos + 4)
        memory = _u32(blob, pos + 8)
        time = _u32(blob, pos + 12)
        parallel = _u32(blob, pos + 16)
        pos += 20
        salt, pos = _qbytes(blob, pos)
        encrypted, pos = _qbytes(blob, pos)
        if not 8 <= len(salt) <= _MAX_SALT:
            raise ValueError(f"bad KD2 salt size: {len(salt)}")
        if not 32 <= len(encrypted) <= _MAX_ENCRYPTED:
            raise ValueError(f"bad KD2 encrypted size: {len(encrypted)}")
        wraps.append(PasscodeWrap(kind, memory, time, parallel, salt, encrypted))
    if pos != len(blob):
        raise ValueError(f"trailing bytes in KD2: {len(blob) - pos}")
    return wraps


def _derive(wrap: PasscodeWrap, passcode: str) -> bytes:
    """按 wrap 的 KDF 参数派生 256 字节密钥。"""
    if not (1 <= wrap.memory <= _MAX_MEMORY and 1 <= wrap.time <= _MAX_TIME
            and 1 <= wrap.parallel <= _MAX_PARALLEL):
        raise PasscodeError("unsupported", "bad KDF parameters")
    raw = passcode.encode("utf-8")
    if wrap.kind == KIND_ARGON2ID:
        if _argon2 is None:
            raise PasscodeError("unsupported", "argon2id (argon2-cffi missing)")
        return _argon2.hash_secret_raw(
            raw, wrap.salt,
            time_cost=wrap.time,
            memory_cost=wrap.memory,
            parallelism=wrap.parallel,
            hash_len=KEY_SIZE,
            type=_argon2.Type.ID,
        )
    if wrap.kind == KIND_SCRYPT:
        return hashlib.scrypt(
            raw, salt=wrap.salt,
            n=wrap.memory, r=wrap.time, p=wrap.parallel,
            dklen=KEY_SIZE, maxmem=_MAX_SCRYPT_MEM,
        )
    raise PasscodeError("unsupported", f"KDF kind {wrap.kind}")


def read_kd2_local_key(tdata: Path, passcode: str) -> bytes:
    """解密 KD2 wrap，返回 256 字节 LocalKey。

    Raises:
        PasswordRequiredError: 未提供密码（由调用方映射成界面文案）。
        PasscodeError: 密码错误或 KDF 不支持。
    """
    _ensure_vendor()
    from tg_scoop.exceptions import PasswordRequiredError
    from tg_scoop.tdata_reader import decrypt_local

    blob = _find_kd2(Path(tdata))
    if blob is None:
        raise ValueError("not a KD2 tdata")
    wraps = parse_wraps(blob)
    if not passcode:
        raise PasswordRequiredError(
            "this tdata is protected by a local passcode; rerun with --password"
        )
    last: PasscodeError | None = None
    for wrap in wraps:
        try:
            key = _derive(wrap, passcode)
            plain = decrypt_local(wrap.encrypted, key)
        except PasscodeError as exc:
            last = exc
            continue
        except Exception:
            # 校验失败：密码错误或数据损坏；换下一条 wrap 继续试
            continue
        if len(plain) == KEY_SIZE:
            return plain
        last = PasscodeError("unsupported", f"local key size {len(plain)}")
    if last is not None and last.kind == "unsupported":
        raise last
    raise PasscodeError("wrong")
