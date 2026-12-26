"""Bring one open browser window to the front."""

from __future__ import annotations

import sys


def raise_window(pid: int, title: str = "") -> bool:
    """Windows only flashes the taskbar when a background program asks for focus, so raise the window directly."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    for name in ("IsWindowVisible", "IsIconic", "SetForegroundWindow"):
        getattr(user32, name).argtypes = [wintypes.HWND]

    windows = []

    def collect(hwnd, _):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            text = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(hwnd, text, 512)
            if text.value:
                windows.append((hwnd, text.value))
        return True

    user32.EnumWindows(callback(collect), 0)
    if not windows:
        return False
    hwnd = next((item[0] for item in windows if title and title in item[1]), windows[0][0])
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    keep_place = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
    raised = user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, keep_place)  # on top of everything
    user32.SetWindowPos(hwnd, wintypes.HWND(-2), 0, 0, 0, 0, keep_place)  # but do not stay pinned there
    user32.SetForegroundWindow(hwnd)
    return bool(raised)


def reveal(browser) -> None:
    """Show this browser's Snapchat tab, or its first tab."""
    pages = [row for row in browser.targets() if row.get("type") == "page"]
    page = browser.snapchat() or (pages[0] if pages else None)
    if page is None:
        raise RuntimeError("This browser has no open tab.")
    target = {"targetId": page["targetId"]}
    try:
        window = browser.cdp.call("Browser.getWindowForTarget", target)
        if (window.get("bounds") or {}).get("windowState") == "minimized":
            browser.cdp.call("Browser.setWindowBounds", {"windowId": window["windowId"], "bounds": {"windowState": "normal"}})
    except RuntimeError:
        pass
    browser.cdp.call("Target.activateTarget", target)
    if sys.platform == "win32":
        rows = browser.cdp.call("SystemInfo.getProcessInfo").get("processInfo") or []
        pid = next((int(row["id"]) for row in rows if row.get("type") == "browser"), 0)
        if not pid or not raise_window(pid, str(page.get("title") or "")):
            raise RuntimeError("Windows did not let it come to the front. Click its taskbar icon.")
