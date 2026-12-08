"""Read a Windows client area's rendered pixels even when another window covers it."""
import ctypes as C
from contextlib import ExitStack
from ctypes import wintypes as W

from PIL import Image


class BitmapHeader(C.Structure):
    _fields_ = [
        ("size", W.DWORD), ("width", W.LONG), ("height", W.LONG),
        ("planes", W.WORD), ("bits", W.WORD), ("compression", W.DWORD),
        ("image_size", W.DWORD), ("x_resolution", W.LONG), ("y_resolution", W.LONG),
        ("used_colors", W.DWORD), ("important_colors", W.DWORD),
    ]


def capture_client(hwnd, width, height):
    if width <= 0 or height <= 0:
        raise RuntimeError("炉石窗口没有可读取的客户区")

    user = C.WinDLL("user32", use_last_error=True)
    gdi = C.WinDLL("gdi32", use_last_error=True)
    user.PrintWindow.argtypes = [W.HWND, W.HDC, W.UINT]
    gdi.CreateCompatibleDC.argtypes = [W.HDC]
    gdi.CreateCompatibleDC.restype = W.HDC
    gdi.CreateDIBSection.argtypes = [
        W.HDC, C.POINTER(BitmapHeader), W.UINT, C.POINTER(C.c_void_p), W.HANDLE, W.DWORD,
    ]
    gdi.CreateDIBSection.restype = W.HBITMAP
    gdi.SelectObject.argtypes = [W.HDC, W.HGDIOBJ]
    gdi.SelectObject.restype = W.HGDIOBJ
    gdi.DeleteObject.argtypes = [W.HGDIOBJ]
    gdi.DeleteDC.argtypes = [W.HDC]

    with ExitStack() as cleanup:
        dc = gdi.CreateCompatibleDC(None)
        if not dc:
            raise C.WinError(C.get_last_error())
        cleanup.callback(gdi.DeleteDC, dc)
        # A negative DIB height yields top-down rows. 32-bit rows need no padding.
        header = BitmapHeader(C.sizeof(BitmapHeader), width, -height, 1, 32)
        pixels = C.c_void_p()
        bitmap = gdi.CreateDIBSection(dc, C.byref(header), 0, C.byref(pixels), None, 0)
        if not bitmap:
            raise C.WinError(C.get_last_error())
        cleanup.callback(gdi.DeleteObject, bitmap)
        previous = gdi.SelectObject(dc, bitmap)
        if not previous:
            raise C.WinError(C.get_last_error())
        cleanup.callback(gdi.SelectObject, dc, previous)
        pw_client_only, pw_render_full_content = 1, 2
        if not user.PrintWindow(hwnd, dc, pw_client_only | pw_render_full_content):
            raise RuntimeError("Windows 无法读取炉石窗口的游戏画面")
        if not gdi.GdiFlush():
            raise RuntimeError("Windows 无法完成炉石画面复制")
        return Image.frombytes("RGB", (width, height), C.string_at(pixels, width * height * 4), "raw", "BGRX")
