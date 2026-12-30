"""Protect saved KEC credentials with Windows DPAPI for the current user."""

from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(value: bytes, *, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise OSError("Windows DPAPI unavailable")
    crypt32 = ctypes.WinDLL("crypt32")
    kernel32 = ctypes.WinDLL("kernel32")
    free = kernel32.LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    operation = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    operation.argtypes = [
        ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob), ctypes.c_void_p,
        ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob),
    ]
    operation.restype = wintypes.BOOL
    data = (ctypes.c_ubyte * len(value)).from_buffer_copy(value)
    source = _Blob(len(data), data)
    result = _Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN only. Never use machine-wide protection.
        if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise OSError("Windows DPAPI failed")
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(data, 0, len(data))
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            free(result.data)


def protect_password(password: str) -> str:
    try:
        return base64.b64encode(_dpapi(password.encode("utf-8"), protect=True)).decode("ascii")
    except (OSError, ValueError):
        raise ValueError("无法使用当前 Windows 用户加密凭据，账号未保存") from None


def unprotect_password(protected: str) -> str:
    try:
        data = base64.b64decode(protected, validate=True)
        return _dpapi(data, protect=False).decode("utf-8")
    except (OSError, ValueError):
        raise ValueError("当前 Windows 用户无法读取此凭据，请在设置中重新填写密码或授权码") from None
