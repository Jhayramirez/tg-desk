"""Move Linken's Sticky Notes box to the right side of every open Linken browser. Windows only.

Linken draws the box inside its browser window, so Windows cannot move it directly. This looks for
the box on the screen and drags it: first with messages sent to that browser only, and if Linken
ignores those, with the real mouse. Moving the mouse yourself stops it.
"""

from __future__ import annotations

import ctypes
import re
import struct
import sys
import time
import zlib
from pathlib import Path

MARGIN = 14
# Tabs and address bar, before the page starts.
TOOLBAR = 88
PICTURE = Path(__file__).resolve().parent / "note_check.png"
# Shades of the box: L its light top bar, D its dark body, R the grey corner that resizes it.
SHADES = bytes(
    ord("L") if 0xE8 <= n <= 0xF4 else ord("D") if 0x38 <= n <= 0x43 else ord("R") if 0xC8 <= n <= 0xD8 else ord(".")
    for n in range(256)
)


class Stopped(RuntimeError):
    pass


class Windows:
    """The few Windows calls this needs."""

    def __init__(self):
        from ctypes import wintypes as w

        self.w = w
        u = self.u = ctypes.WinDLL("user32", use_last_error=True)
        g = self.g = ctypes.WinDLL("gdi32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        number, pointer = ctypes.c_int, ctypes.c_void_p
        for library, name, result, args in [
            (u, "EnumWindows", w.BOOL, [self.callback, w.LPARAM]),
            (u, "IsWindowVisible", w.BOOL, [w.HWND]),
            (u, "IsIconic", w.BOOL, [w.HWND]),
            (u, "GetWindowThreadProcessId", w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
            (u, "GetClassNameW", number, [w.HWND, w.LPWSTR, number]),
            (u, "GetWindowTextW", number, [w.HWND, w.LPWSTR, number]),
            (u, "GetWindowRect", w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
            (u, "GetClientRect", w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
            (u, "ClientToScreen", w.BOOL, [w.HWND, ctypes.POINTER(w.POINT)]),
            (u, "GetWindow", w.HWND, [w.HWND, w.UINT]),
            (u, "GetAncestor", w.HWND, [w.HWND, w.UINT]),
            (u, "GetForegroundWindow", w.HWND, []),
            (u, "WindowFromPoint", w.HWND, [w.POINT]),
            (u, "ShowWindowAsync", w.BOOL, [w.HWND, number]),
            (u, "SetWindowPos", w.BOOL, [w.HWND, w.HWND] + [number] * 4 + [w.UINT]),
            (u, "PostMessageW", w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
            (u, "SetCursorPos", w.BOOL, [number, number]),
            (u, "GetCursorPos", w.BOOL, [ctypes.POINTER(w.POINT)]),
            (u, "mouse_event", None, [w.DWORD, w.DWORD, w.DWORD, w.DWORD, pointer]),
            (u, "GetDC", pointer, [w.HWND]),
            (u, "ReleaseDC", number, [w.HWND, pointer]),
            (g, "CreateCompatibleDC", pointer, [pointer]),
            (g, "CreateCompatibleBitmap", pointer, [pointer, number, number]),
            (g, "SelectObject", pointer, [pointer, pointer]),
            (g, "BitBlt", w.BOOL, [pointer] + [number] * 4 + [pointer, number, number, w.DWORD]),
            (g, "GetDIBits", number, [pointer, pointer, w.UINT, w.UINT, pointer, pointer, w.UINT]),
            (g, "DeleteObject", w.BOOL, [pointer]),
            (g, "DeleteDC", w.BOOL, [pointer]),
        ]:
            call = getattr(library, name)
            call.restype, call.argtypes = result, args
        try:
            # Without this, Windows gives wrong sizes on a screen set to 125% or 150%.
            u.SetThreadDpiAwarenessContext.restype = pointer
            u.SetThreadDpiAwarenessContext.argtypes = [pointer]
            u.SetThreadDpiAwarenessContext(pointer(-4))
            u.GetDpiForWindow.restype, u.GetDpiForWindow.argtypes = w.UINT, [w.HWND]
        except AttributeError:
            pass

    def top(self) -> list[dict]:
        handles: list[int] = []

        def add(handle, _):
            if self.u.IsWindowVisible(handle) and not self.u.GetWindow(handle, 4):
                handles.append(int(handle))
            return True

        self.u.EnumWindows(self.callback(add), 0)
        rows = []
        for handle in handles:
            pid, rect = self.w.DWORD(), self.w.RECT()
            name, title = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256)
            self.u.GetWindowThreadProcessId(handle, ctypes.byref(pid))
            self.u.GetClassNameW(handle, name, 256)
            self.u.GetWindowTextW(handle, title, 256)
            self.u.GetWindowRect(handle, ctypes.byref(rect))
            rows.append({
                "handle": handle, "pid": pid.value, "kind": name.value, "title": title.value,
                "size": (rect.right - rect.left, rect.bottom - rect.top),
            })
        return rows

    def scale(self, handle: int) -> float:
        try:
            return (self.u.GetDpiForWindow(handle) or 96) / 96
        except AttributeError:
            return 1.0

    def minimized(self, handle: int) -> bool:
        return bool(self.u.IsIconic(handle))

    def show(self, handle: int, minimized: bool) -> None:
        self.u.ShowWindowAsync(handle, 7 if minimized else 4)

    def front(self) -> int:
        return int(self.u.GetForegroundWindow() or 0)

    def above(self, handle: int, on: bool) -> None:
        """Put a window on top of the others, or let it go back to normal."""
        self.u.SetWindowPos(handle, -1 if on else -2, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)

    def area(self, handle: int) -> tuple[int, int, int, int]:
        rect, corner = self.w.RECT(), self.w.POINT(0, 0)
        self.u.GetClientRect(handle, ctypes.byref(rect))
        self.u.ClientToScreen(handle, ctypes.byref(corner))
        return corner.x, corner.y, corner.x + rect.right, corner.y + rect.bottom

    def picture(self, area: tuple[int, int, int, int]) -> bytes:
        """The screen inside this area, 4 bytes per pixel: blue, green, red, unused."""
        left, top, right, bottom = area
        width, height = right - left, bottom - top
        screen = self.u.GetDC(None)
        memory = self.g.CreateCompatibleDC(screen)
        bitmap = self.g.CreateCompatibleBitmap(screen, width, height)
        before = self.g.SelectObject(memory, bitmap)
        try:
            self.g.BitBlt(memory, 0, 0, width, height, screen, left, top, 0x00CC0020)
            self.g.SelectObject(memory, before)
            header = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0), 64)
            data = ctypes.create_string_buffer(width * height * 4)
            self.g.GetDIBits(screen, bitmap, 0, height, data, header, 0)
            return data.raw
        finally:
            self.g.DeleteObject(bitmap)
            self.g.DeleteDC(memory)
            self.u.ReleaseDC(None, screen)

    def send(self, handle: int, message: int, x: int, y: int, held: bool) -> None:
        """A mouse message for this one browser. The real mouse does not move."""
        left, top, _, _ = self.area(handle)
        spot = ((y - top) & 0xFFFF) << 16 | ((x - left) & 0xFFFF)
        ctypes.set_last_error(0)
        if not self.u.PostMessageW(handle, message, 1 if held else 0, spot):
            raise PermissionError(ctypes.get_last_error())

    def cursor(self) -> tuple[int, int]:
        spot = self.w.POINT()
        self.u.GetCursorPos(ctypes.byref(spot))
        return spot.x, spot.y

    def point(self, x: int, y: int) -> None:
        self.u.SetCursorPos(x, y)

    def button(self, down: bool) -> None:
        self.u.mouse_event(0x0002 if down else 0x0004, 0, 0, 0, None)

    def under(self, x: int, y: int) -> int:
        found = self.u.WindowFromPoint(self.w.POINT(x, y))
        return int(self.u.GetAncestor(found, 2) or 0) if found else 0


def find(data: bytes, width: int, height: int, scale: float) -> dict | None:
    """The note box in a picture. Nothing unless its top bar, dots, dark body and grey corner all match."""
    rows = [data[y * width * 4 + 1:(y + 1) * width * 4:4].translate(SHADES) for y in range(height)]
    shortest = int(100 * scale)
    light, dark = re.compile(b"L{%d,}" % shortest), re.compile(b"D{%d,}" % shortest)
    near = int(12 * scale)  # The corners are round.
    found = []
    for y in range(4, height - 20):
        if b"D" * shortest not in rows[y]:
            continue
        for body in dark.finditer(rows[y]):
            left, right = body.span()
            bar = next((one for up in (1, 2, 3) for one in light.finditer(rows[y - up])
                        if abs(one.start() - left) <= near and abs(one.end() - right) <= near), None)
            same = any(one["top"] < y < one["bottom"] and one["left"] < (left + right) // 2 < one["right"] for one in found)
            if same or not bar or right - left > 1200 * scale:
                continue
            # Up the top bar, away from its dots and buttons.
            side, top = left + int(12 * scale), y - 3
            while top > 0 and rows[top - 1][side] == ord("L"):
                top -= 1
            if not 14 * scale <= y - top <= 50 * scale:
                continue
            middle = rows[(top + y) // 2]
            center = (left + right) // 2
            dots = middle[center - int(30 * scale):center + int(30 * scale)]
            if not re.search(rb"L[^L]+L+[^L]+L+[^L]+L", dots):
                continue
            # Down the right side to the grey corner. That is where the box ends.
            start, corner = max(0, right - int(24 * scale)), []
            for line in range(y + int(12 * scale), height):
                one = re.search(b"R{%d,}" % int(7 * scale), rows[line][start:right + near])
                if one:
                    corner.append((one.start() + start, one.end() + start, line))
                elif corner:
                    if len(corner) >= 8 * scale:
                        break
                    corner = []
            if not 8 * scale <= len(corner) <= 24 * scale:
                continue
            bottom = corner[-1][2]
            # Left of its text the body is plain dark all the way.
            edge = [rows[line][left + int(3 * scale)] for line in range(y + 2, bottom - near)]
            if not edge or edge.count(ord("D")) < 0.9 * len(edge):
                continue
            found.append({
                "left": left, "top": top, "right": right, "bottom": bottom + 1,
                "bar": (center, (top + y) // 2),
                "grip": ((corner[0][0] + corner[0][1]) // 2, (corner[0][2] + corner[-1][2]) // 2),
            })
    return found[0] if len(found) == 1 else None


def save_picture(data: bytes, width: int, height: int) -> None:
    raw = bytearray()
    for y in range(height):
        row = data[y * width * 4:(y + 1) * width * 4]
        line = bytearray(width * 3)
        line[0::3], line[1::3], line[2::3] = row[2::4], row[1::4], row[0::4]
        raw += b"\0" + line
    part = lambda kind, body: struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    PICTURE.write_bytes(b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                        + part(b"IDAT", zlib.compress(bytes(raw), 6)) + part(b"IEND", b""))


class Mover:
    def __init__(self, win, width: int, height: int):
        self.win, self.width, self.height = win, width, height
        self.real_mouse = False
        self.last = None

    def look(self, handle: int, tries: int = 1) -> dict | None:
        """Where the box is now, in screen positions."""
        for _ in range(tries):
            time.sleep(0.35)
            area = self.win.area(handle)
            width, height = area[2] - area[0], area[3] - area[1]
            if width < 200 or height < 200:
                continue
            data = self.win.picture(area)
            self.last = (data, width, height)
            box = find(data, width, height, self.win.scale(handle))
            if box:
                x, y = area[:2]
                return {**box, "left": box["left"] + x, "right": box["right"] + x, "top": box["top"] + y, "bottom": box["bottom"] + y,
                        "bar": (box["bar"][0] + x, box["bar"][1] + y), "grip": (box["grip"][0] + x, box["grip"][1] + y)}
        return None

    def drag(self, handle: int, start: tuple[int, int], by: tuple[int, int]) -> None:
        path = [(start[0] + by[0] * step // 10, start[1] + by[1] * step // 10) for step in range(11)]
        if not self.real_mouse:
            self.win.send(handle, 0x0200, *start, False)
            self.win.send(handle, 0x0201, *start, True)
            try:
                for spot in path:
                    time.sleep(0.02)
                    self.win.send(handle, 0x0200, *spot, True)
            finally:
                self.win.send(handle, 0x0202, *path[-1], False)
            return
        if self.win.under(*start) != handle:
            raise RuntimeError("covered")
        self.win.point(*start)
        time.sleep(0.05)
        self.win.button(True)
        try:
            at = start
            for spot in path:
                time.sleep(0.02)
                now = self.win.cursor()
                if abs(now[0] - at[0]) > 3 or abs(now[1] - at[1]) > 3:
                    raise Stopped()
                self.win.point(*spot)
                at = spot
            time.sleep(0.05)
        finally:
            self.win.button(False)

    def pull(self, handle: int, box: dict, part: str, by: tuple[int, int]) -> dict | None:
        """Drag one part of the box, and use the real mouse when Linken ignored the messages."""
        if max(abs(by[0]), abs(by[1])) <= 3:
            return box
        edges = ("left", "top") if part == "bar" else ("right", "bottom")
        self.drag(handle, box[part], by)
        now = self.look(handle, 3)
        if self.real_mouse or not now:
            return now
        # Half of the way counts: Linken may stop the box at an edge.
        gone = sum(abs(now[edge] - box[edge]) for edge in edges)
        if gone >= (abs(by[0]) + abs(by[1])) / 2:
            return now
        self.real_mouse = True
        want = [box[edge] + step for edge, step in zip(edges, by)]
        self.drag(handle, now[part], (want[0] - now[edges[0]], want[1] - now[edges[1]]))
        return self.look(handle, 3)

    def place(self, handle: int) -> str:
        box = self.look(handle, 4)
        if not box:
            return "none"
        left, top, right, bottom = self.win.area(handle)
        scale = self.win.scale(handle)
        gap = int(MARGIN * scale)
        ceiling = top + int(TOOLBAR * scale) + gap
        wide = min(int(self.width * scale), right - left - 2 * gap)
        tall = min(int(self.height * scale), bottom - ceiling - gap)
        want = {"left": right - gap - wide, "top": ceiling, "right": right - gap, "bottom": ceiling + tall}
        close = lambda one: all(abs(one[edge] - want[edge]) <= 12 * scale for edge in want)
        if close(box):
            return "moved"
        # Make room first, then stretch it, then put it exactly in place.
        for part, edges in (("bar", ("left", "top")), ("grip", ("right", "bottom")), ("bar", ("right", "top"))):
            box = self.pull(handle, box, part, tuple(want[edge] - box[edge] for edge in edges))
            if not box:
                return "lost"
        return "moved" if close(box) else "kept"


def main_windows(win, pids: list[int]) -> list[dict]:
    mains = {}
    for one in win.top():
        if one["pid"] not in pids or not one["kind"].startswith("Chrome_WidgetWin"):
            continue
        hidden = win.minimized(one["handle"])
        if not hidden and one["size"][0] <= 400 * win.scale(one["handle"]):
            continue
        rank = (bool(one["title"]), hidden, one["size"][0] * one["size"][1])
        if one["pid"] not in mains or rank > mains[one["pid"]][0]:
            mains[one["pid"]] = (rank, one)
    return [one for _, one in mains.values()]


def move_all(pids: list[int], width: int, height: int, only_one: bool = False, progress=lambda text: None, win=None) -> dict:
    if win is None:
        if sys.platform != "win32":
            raise RuntimeError("This button only works on Windows.")
        win = Windows()
    done = {"moved": 0, "none": 0, "refused": 0, "kept": 0, "lost": 0, "covered": 0, "stopped": False, "picture": False}
    mains = main_windows(win, pids)
    mover = Mover(win, width, height)
    before, mouse = win.front(), win.cursor()
    unclear = None
    tried = 0
    for main in mains:
        if only_one and (tried >= 5 or tried > done["none"]):
            break
        tried += 1
        progress(f"Moving notes… {tried}/{len(mains)}. Do not touch the mouse.")
        handle = main["handle"]
        hidden = win.minimized(handle)
        if hidden:
            win.show(handle, False)
            time.sleep(0.5)
        win.above(handle, True)
        try:
            result = mover.place(handle)
        except Stopped:
            done["stopped"] = True
            break
        except PermissionError:
            result = "refused"
        except RuntimeError:
            result = "covered"
        finally:
            win.above(handle, False)
            if hidden:
                win.show(handle, True)
        done[result] += 1
        if result != "moved" and not unclear:
            unclear = mover.last
    if mover.real_mouse and not done["stopped"]:
        win.point(*mouse)
    if before:
        # Bring the helper's page back on top.
        win.above(before, True)
        win.above(before, False)
    if unclear:
        save_picture(*unclear)
        done["picture"] = True
    return {**done, "browsers": len(mains), "tried": tried}


def words(done: dict) -> str:
    if not done["browsers"]:
        return "No open Linken browser window was found."
    said = [f"Moved the note in {done['moved']} of {done['tried']} Linken browsers."]
    if done["stopped"]:
        said.append("Stopped, because the mouse was moved. Press again to continue.")
    if done["none"]:
        said.append(f"No note box was seen in {done['none']}. Open it with the note button at the top right of that browser, then press again.")
    if done["refused"]:
        said.append(f"Windows refused {done['refused']}. Close this helper, right-click start.bat and choose Run as administrator.")
    if done["kept"]:
        said.append(f"{done['kept']} did not keep the new size or place.")
    if done["lost"] or done["covered"]:
        said.append(f"{done['lost'] + done['covered']} got covered or closed while it moved.")
    if done["picture"]:
        said.append("A picture of the first problem is in the capital-helper folder: note_check.png.")
    return " ".join(said)
