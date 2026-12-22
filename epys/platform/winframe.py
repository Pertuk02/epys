"""Native window frame for the Epys window on Windows.

The window is a normal sizable WinForms form (so Windows treats it as a real
top-level window: Aero Snap, drag-to-top maximise, drag-away restore, Win+arrows,
correct maximise to the monitor work area). Its visible frame and caption are
removed by subclassing WM_NCCALCSIZE, and the page's title bar becomes a native
caption through WebView2's non-client region support (CSS ``app-region: drag``).

Pure helpers are testable anywhere; everything touching Win32/pythonnet is
guarded and returns False/None off Windows or on any failure.
"""

from __future__ import annotations

import logging
import sys

log = logging.getLogger("epys")

IS_WINDOWS = sys.platform == "win32"

WM_NCCALCSIZE = 0x0083
WM_NCLBUTTONDOWN = 0x00A1
WS_THICKFRAME = 0x00040000
GWL_STYLE = -16
SM_CXFRAME, SM_CYFRAME, SM_CXPADDEDBORDER = 32, 33, 92
SWP_FRAMECHANGED = 0x0020
SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0004, 0x0010
SUBCLASS_ID = 0x455059  # "EPY"

_HIT_TEST = {"w": 10, "e": 11, "n": 12, "nw": 13, "ne": 14, "s": 15, "sw": 16, "se": 17}

# ctypes callbacks must stay referenced for the life of the window
_keep: list = []


def hit_test_for(edge: str) -> int | None:
    """HT* code the OS sizing loop expects for a window edge/corner."""
    return _HIT_TEST.get(edge)


def should_inset(zoomed: bool, style: int) -> bool:
    """A maximised sizable window overhangs the monitor by its (invisible) frame, so its
    client area must be inset; fullscreen (no WS_THICKFRAME) must not be."""
    return bool(zoomed) and bool(style & WS_THICKFRAME)


def maximized_inset(frame_x: int, frame_y: int, padded: int) -> tuple[int, int]:
    return frame_x + padded, frame_y + padded


def _hwnd(form) -> int:
    handle = getattr(form, "Handle", None)
    if handle is None:
        return 0
    return int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)


def _user32():
    import ctypes
    from ctypes import wintypes

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.IsZoomed.argtypes = [wintypes.HWND]
    u.IsZoomed.restype = wintypes.BOOL
    u.ReleaseCapture.restype = wintypes.BOOL
    u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.SendMessageW.restype = ctypes.c_ssize_t
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindowLongW.restype = ctypes.c_long
    return u


def _on_ui_thread(form, fn, wait: bool) -> None:
    """Run fn on the WinForms UI thread (pythonnet delegate)."""
    if not getattr(form, "InvokeRequired", False):
        fn()
        return
    from System import Action  # type: ignore[import-not-found]

    (form.Invoke if wait else form.BeginInvoke)(Action(fn))


def _install_subclass(hwnd: int) -> bool:
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    comctl32 = ctypes.WinDLL("comctl32")
    LRESULT = ctypes.c_ssize_t
    SUBCLASSPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                      wintypes.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
    comctl32.SetWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, ctypes.c_size_t,
                                           ctypes.c_size_t]
    comctl32.SetWindowSubclass.restype = wintypes.BOOL
    comctl32.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                         wintypes.LPARAM]
    comctl32.DefSubclassProc.restype = LRESULT
    try:
        get_dpi = user32.GetDpiForWindow
        metric = user32.GetSystemMetricsForDpi
    except AttributeError:  # pre-1607 Windows
        get_dpi, metric = None, None

    def sm(index: int, dpi: int) -> int:
        return metric(index, dpi) if metric else user32.GetSystemMetrics(index)

    def proc(h, msg, wparam, lparam, _uid, _data):
        if msg == WM_NCCALCSIZE and wparam:
            try:
                style = user32.GetWindowLongW(h, GWL_STYLE)
                if should_inset(user32.IsZoomed(h), style):
                    dpi = get_dpi(h) if get_dpi else 96
                    dx, dy = maximized_inset(sm(SM_CXFRAME, dpi), sm(SM_CYFRAME, dpi),
                                             sm(SM_CXPADDEDBORDER, dpi))
                    rect = ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT)).contents
                    rect.left += dx
                    rect.right -= dx
                    rect.top += dy
                    rect.bottom -= dy
            except Exception:
                pass
            return 0  # the whole window is client area: no caption, no visible frame
        return comctl32.DefSubclassProc(h, msg, wparam, lparam)

    cb = SUBCLASSPROC(proc)
    if not comctl32.SetWindowSubclass(hwnd, cb, SUBCLASS_ID, 0):
        return False
    _keep.append(cb)
    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0,
                        SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
    return True


def _enable_drag_regions(form) -> None:
    """WebView2: treat CSS `app-region: drag` as a native caption (move, Snap, double-click)."""
    webview = getattr(form, "webview", None)
    if webview is None:
        return

    def apply(*_):
        try:
            webview.CoreWebView2.Settings.IsNonClientRegionSupportEnabled = True
        except Exception:
            log.warning("WebView2 runtime without non-client region support: update WebView2")

    if getattr(webview, "CoreWebView2", None) is not None:
        apply()
    else:
        webview.CoreWebView2InitializationCompleted += apply


def install(form, maximize: bool = False) -> bool:
    """Call on the UI thread before the form is first shown (pywebview `before_show`)."""
    if not IS_WINDOWS:
        return False
    try:
        hwnd = _hwnd(form)  # forces handle creation
        if not hwnd or not _install_subclass(hwnd):
            return False
        _enable_drag_regions(form)
        if maximize:
            from System.Windows.Forms import FormWindowState  # type: ignore[import-not-found]

            form.WindowState = FormWindowState.Maximized
        return True
    except Exception:
        log.exception("native window frame not installed")
        return False


def start_resize(form, edge: str) -> bool:
    """Hand an edge/corner drag to the OS sizing loop (smooth, Snap-aware)."""
    code = hit_test_for(edge)
    if not IS_WINDOWS or code is None or form is None:
        return False
    try:
        hwnd = _hwnd(form)
        if not hwnd:
            return False

        def go():
            u = _user32()
            u.ReleaseCapture()
            u.SendMessageW(hwnd, WM_NCLBUTTONDOWN, code, 0)

        _on_ui_thread(form, go, wait=False)
        return True
    except Exception:
        log.exception("native resize failed")
        return False


def is_zoomed(form) -> bool | None:
    """True when Windows has the window maximised; None when unknown (not Windows)."""
    if not IS_WINDOWS or form is None:
        return None
    try:
        hwnd = _hwnd(form)
        return bool(_user32().IsZoomed(hwnd)) if hwnd else None
    except Exception:
        return None
