"""Password encryption for config.json with Windows DPAPI (readable only by the same Windows user)."""

import base64
import logging
import sys

PREFIX = "dpapi:"


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    func.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                     ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    func.restype = wintypes.BOOL
    buffer = ctypes.create_string_buffer(data, len(data))
    source, result = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), Blob()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not func(ctypes.byref(source), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel32.LocalFree(result.data)


def protect(password: str) -> str:
    if not password or sys.platform != "win32":
        return password
    try:
        sealed = _dpapi(password.encode("utf-8"), True)
        if _dpapi(sealed, False).decode("utf-8") != password:
            raise ValueError("verification failed")
        return PREFIX + base64.b64encode(sealed).decode("ascii")
    except Exception as e:
        logging.warning("Password could not be encrypted, saving it as before: %s", e)
        return password


def unprotect(stored: str) -> str:
    if not isinstance(stored, str) or not stored.startswith(PREFIX):
        return stored
    try:
        return _dpapi(base64.b64decode(stored[len(PREFIX):]), False).decode("utf-8")
    except Exception as e:
        logging.error("A saved password cannot be read by this Windows user; enter it again: %s", e)
        return ""
