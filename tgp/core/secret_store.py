"""本地凭据的静态保护。

``config.json`` 里存有 api_hash、手机号、代理串等敏感信息。它们的保护分两条路：

- **Windows**：用系统 DPAPI（``CryptProtectData``）加密，密文与当前 Windows
  账户绑定——换账户或把文件拷到别的机器都解不开。零第三方依赖，也不需要
  让用户再记一个主密码；代价是**配置不可跨机搬运**。
- **其它平台**：没有等价的系统密钥环时不做假加密（自带密钥写在同一目录等于
  没加密），改为依赖文件权限 ``0600``（见 ``ui_kit.save_config``）。

对外只暴露 :func:`protect` / :func:`unprotect`：认不出前缀的值原样返回，
因此旧版本留下的明文配置可以无缝读取，下次保存时才升级为密文。
"""
from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

# 带版本前缀，便于将来换算法时识别旧密文。
_PREFIX = "dpapi:v1:"
# 附加熵把密文绑定到本程序，避免同账户下其它程序"顺手"解密。
_ENTROPY = b"tg-picker/config"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    """Win32 ``DATA_BLOB``。"""

    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    """把 bytes 包成 DATA_BLOB；返回的 buffer 必须由调用方持有，否则内存会提前释放。"""
    buf = ctypes.create_string_buffer(data, max(len(data), 1))
    return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, *, encrypt: bool) -> bytes | None:
    """调用 DPAPI 加/解密；失败（含非 Windows）返回 ``None``。"""
    if sys.platform != "win32":
        return None
    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        in_blob, _in_buf = _blob(data)
        ent_blob, _ent_buf = _blob(_ENTROPY)
        out_blob = _DataBlob()
        fn = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
        ok = fn(ctypes.byref(in_blob), None, ctypes.byref(ent_blob),
                None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
        if not ok:
            return None
        try:
            return ctypes.string_at(out_blob.pbData, out_blob.cbData)
        finally:
            kernel32.LocalFree(out_blob.pbData)
    except (OSError, AttributeError):
        return None


class SecretProtectionError(RuntimeError):
    """Windows DPAPI 不可用；调用方不应把敏感字段以明文落盘。"""


def protect(text: str) -> str:
    """加密一个敏感字符串；非 Windows / 已是密文时原样返回。

    Windows 上 DPAPI 失败时抛 :class:`SecretProtectionError`，由调用方决定
    跳过持久化——绝不能静默退回明文。
    """
    if not text or text.startswith(_PREFIX) or sys.platform != "win32":
        return text
    blob = _dpapi(text.encode("utf-8"), encrypt=True)
    if blob is None:
        raise SecretProtectionError("DPAPI unavailable")
    return _PREFIX + base64.b64encode(blob).decode("ascii")


def unprotect(value: str) -> str:
    """解密 :func:`protect` 的产物；明文原样返回，解不开则返回空串。

    解不开（换机器、换账户、密文损坏）时返回空串而不是抛异常：界面把对应
    输入框留空，用户重新填一次即可，不会因为一份旧配置导致程序起不来。
    """
    if not isinstance(value, str) or not value.startswith(_PREFIX):
        return value
    try:
        blob = base64.b64decode(value[len(_PREFIX):], validate=True)
    except ValueError:
        return ""
    if sys.platform != "win32":
        return ""
    raw = _dpapi(blob, encrypt=False)
    if raw is None:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""
