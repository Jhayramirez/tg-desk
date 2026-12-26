"""Move Linken's Sticky Notes box to the right side of every open Linken browser. Windows only.

It asks Windows to move the box, so the mouse is never used and no browser comes to the front.
"""

from __future__ import annotations

import ctypes
import re
import sys
import time

MARGIN = 14


class Windows:
    """The few Windows calls this needs."""

    def __init__(self):
        from ctypes import wintypes as w

        self.w = w
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        for name, result, args in [
            ("EnumWindows", w.BOOL, [self.callback, w.LPARAM]),
            ("EnumChildWindows", w.BOOL, [w.HWND, self.callback, w.LPARAM]),
            ("IsWindowVisible", w.BOOL, [w.HWND]),
            ("IsIconic", w.BOOL, [w.HWND]),
            ("GetWindowThreadProcessId", w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
            ("GetClassNameW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
            ("GetWindowTextW", ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
            ("GetWindowRect", w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
            ("GetClientRect", w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
            ("ClientToScreen", w.BOOL, [w.HWND, ctypes.POINTER(w.POINT)]),
            ("ScreenToClient", w.BOOL, [w.HWND, ctypes.POINTER(w.POINT)]),
            ("GetWindow", w.HWND, [w.HWND, w.UINT]),
            ("ShowWindowAsync", w.BOOL, [w.HWND, ctypes.c_int]),
            ("SetWindowPos", w.BOOL, [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]),
            ("SendMessageTimeoutW", w.LPARAM, [w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT, ctypes.c_void_p]),
        ]:
            call = getattr(u, name)
            call.restype, call.argtypes = result, args
        try:
            # Without this, Windows gives wrong sizes on a screen set to 125% or 150%.
            u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
            u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            u.GetDpiForWindow.restype, u.GetDpiForWindow.argtypes = w.UINT, [w.HWND]
        except AttributeError:
            pass

    def _describe(self, handle: int, child: bool) -> dict:
        pid, rect = self.w.DWORD(), self.w.RECT()
        name, title = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
        self.u.GetWindowThreadProcessId(handle, ctypes.byref(pid))
        self.u.GetClassNameW(handle, name, 256)
        if not child:
            self.u.GetWindowTextW(handle, title, 256)
        self.u.GetWindowRect(handle, ctypes.byref(rect))
        return {
            "handle": handle, "pid": pid.value, "kind": name.value, "title": title.value, "child": child,
            "owner": 0 if child else int(self.u.GetWindow(handle, 4) or 0),
            "rect": (rect.left, rect.top, rect.right, rect.bottom),
        }

    def _list(self, start) -> list[int]:
        found: list[int] = []

        def add(handle, _):
            if self.u.IsWindowVisible(handle):
                found.append(int(handle))
            return True

        start(self.callback(add))
        return found

    def top(self) -> list[dict]:
        return [self._describe(one, False) for one in self._list(lambda add: self.u.EnumWindows(add, 0))]

    def inside(self, handle: int) -> list[dict]:
        return [self._describe(one, True) for one in self._list(lambda add: self.u.EnumChildWindows(handle, add, 0))]

    def scale(self, handle: int) -> float:
        try:
            return (self.u.GetDpiForWindow(handle) or 96) / 96
        except AttributeError:
            return 1.0

    def minimized(self, handle: int) -> bool:
        return bool(self.u.IsIconic(handle))

    def show(self, handle: int, minimized: bool) -> None:
        # Both leave the window you are using in front.
        self.u.ShowWindowAsync(handle, 7 if minimized else 4)

    def area(self, handle: int) -> tuple[int, int, int, int]:
        rect, corner = self.w.RECT(), self.w.POINT(0, 0)
        self.u.GetClientRect(handle, ctypes.byref(rect))
        self.u.ClientToScreen(handle, ctypes.byref(corner))
        return corner.x, corner.y, corner.x + rect.right, corner.y + rect.bottom

    def rect(self, handle: int) -> tuple[int, int, int, int]:
        return self._describe(handle, True)["rect"]

    def place(self, box: dict, parent: int, left: int, top: int, width: int, height: int) -> int:
        """Move the box. Gives back 0, or the Windows error number."""
        if box["child"]:
            corner = self.w.POINT(left, top)
            self.u.ScreenToClient(parent, ctypes.byref(corner))
            left, top = corner.x, corner.y
        # Tell the box a move starts and ends, as a real drag does, so Linken can save the new place.
        self.u.SendMessageTimeoutW(box["handle"], 0x0231, 0, 0, 2, 1000, None)
        ctypes.set_last_error(0)
        moved = self.u.SetWindowPos(box["handle"], None, left, top, width, height, 0x0004 | 0x0010 | 0x0200)
        problem = 0 if moved else (ctypes.get_last_error() or -1)
        self.u.SendMessageTimeoutW(box["handle"], 0x0232, 0, 0, 2, 1000, None)
        return problem


def size(one: dict) -> tuple[int, int]:
    left, top, right, bottom = one["rect"]
    return right - left, bottom - top


def pick(boxes: list[dict], main: dict, scale: float) -> dict | None:
    """The note box, or nothing when it is not clear which one it is."""
    fits = []
    for one in boxes:
        width, height = size(one)
        if one["handle"] == main["handle"] or not one["kind"].startswith("Chrome_WidgetWin"):
            continue
        if 120 * scale <= width <= 1000 * scale and 60 * scale <= height <= 1600 * scale and width * height < 0.7 * size(main)[0] * size(main)[1]:
            fits.append(one)
    named = [one for one in fits if re.search(r"note|description", one["title"], re.I)]
    fits = named or fits
    return fits[0] if len(fits) == 1 else None


def move_all(pids: list[int], width: int, height: int, progress=lambda text: None, win=None) -> dict:
    """Counts of what happened, plus a short description of what was seen where no box was found."""
    if win is None:
        if sys.platform != "win32":
            raise RuntimeError("This button only works on Windows.")
        win = Windows()
    done = {"moved": 0, "none": 0, "refused": 0, "kept": 0, "seen": ""}
    mains = []
    for pid in dict.fromkeys(pids):
        own = [one for one in win.top() if one["pid"] == pid and not one["owner"] and one["kind"].startswith("Chrome_WidgetWin")]
        big = [one for one in own if win.minimized(one["handle"]) or size(one)[0] > 400 * win.scale(one["handle"])]
        titled = [one for one in big if one["title"]] or big
        if titled:
            mains.append(max(titled, key=lambda one: (win.minimized(one["handle"]), size(one)[0] * size(one)[1])))
    for number, main in enumerate(mains, 1):
        progress(f"Moving notes… {number}/{len(mains)}")
        hidden = win.minimized(main["handle"])
        if hidden:
            win.show(main["handle"], False)
            time.sleep(0.8)
        try:
            main = {**main, "rect": win.rect(main["handle"])}
            scale = win.scale(main["handle"])
            children = win.inside(main["handle"])
            boxes = [one for one in win.top() if one["pid"] == main["pid"] and one["handle"] != main["handle"]] + children
            box = pick(boxes, main, scale)
            if not box:
                done["none"] += 1
                if not done["seen"]:
                    done["seen"] = "; ".join(f"{one['kind'][:32]} {size(one)[0]}x{size(one)[1]}" for one in boxes[:10]) or "nothing extra"
                continue
            left, top, right, bottom = win.area(main["handle"])
            # The page itself starts below the tabs and the address bar.
            pages = [one["rect"] for one in children if one["kind"] == "Chrome_RenderWidgetHostHWND" and size(one)[0] > 0.6 * (right - left)]
            top = max(top, pages[0][1]) if pages else top + int(100 * scale)
            gap = int(MARGIN * scale)
            wide = min(int(width * scale), right - left - 2 * gap)
            tall = min(int(height * scale), bottom - top - 2 * gap)
            want = (right - gap - wide, top + gap, right - gap, top + gap + tall)
            problem = win.place(box, main["handle"], want[0], want[1], wide, tall)
            time.sleep(0.3)
            now = win.rect(box["handle"])
            if problem:
                done["refused"] += 1
            elif all(abs(a - b) <= 12 * scale for a, b in zip(now, want)):
                done["moved"] += 1
            else:
                done["kept"] += 1
        finally:
            if hidden:
                win.show(main["handle"], True)
    return {**done, "browsers": len(mains)}


def words(done: dict) -> str:
    if not done["browsers"]:
        return "No open Linken browser window was found."
    said = [f"Moved the note in {done['moved']} of {done['browsers']} Linken browsers."]
    if done["none"]:
        said.append(f"In {done['none']} the note box was not found. Open it with the note button at the top right of that browser, close other small popups there, then press again. (Seen: {done['seen']})")
    if done["refused"]:
        said.append(f"Windows refused {done['refused']}. Close this helper, right-click start.bat and choose Run as administrator.")
    if done["kept"]:
        said.append(f"{done['kept']} did not keep the new size or place.")
    return " ".join(said)
