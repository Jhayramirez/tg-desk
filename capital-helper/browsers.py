"""Find already-open AdsPower and Linken browsers. Only reopen() ever closes or starts one."""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

LINKEN_PORT = 40080
ROOT = Path(__file__).resolve().parent
PORT_PATH = ROOT / "linken_port.txt"
SAVED_PATH = ROOT / "linken_browsers.json"
OPEN = {"running", "automationrunning", "warmup", "started", "open"}
# These calls stay on this PC, so a proxy set in Windows must not catch them.
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url: str, timeout: float = 4, data: dict | None = None):
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    req = urllib.request.Request(url, headers=headers, data=None if data is None else json.dumps(data).encode())
    with LOCAL.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode() or "null")


def adspower(base: str) -> tuple[list[dict], bool]:
    bases = []
    for candidate in [base, "http://local.adspower.net:50325", "http://127.0.0.1:50325"]:
        candidate = (candidate or "").rstrip("/")
        if candidate and candidate not in bases:
            bases.append(candidate)

    body = None
    for candidate in bases:
        try:
            body = _get(candidate + "/api/v1/browser/local-active")
            break
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            continue
    if body is None:
        return [], False

    rows = []
    for item in (body or {}).get("data", {}).get("list", []) or []:
        ws = ((item.get("ws") or {}).get("puppeteer")) or ""
        if not ws:
            continue
        rows.append({
            "id": "AdsPower:" + str(item.get("user_id") or item.get("name") or "profile"),
            "browser": "AdsPower",
            "profile": str(item.get("user_id") or item.get("name") or "profile"),
            "endpoint": ws,
        })
    return rows, True


def api(port: int, path: str, data: dict | None = None, timeout: float = 5):
    """One call to Linken's own local API."""
    return _get(f"http://127.0.0.1:{int(port)}{path}", timeout, data)


def debugger(port: int) -> str:
    """The debugger address behind this port, or nothing. It is new every time a browser starts."""
    try:
        body = _get(f"http://127.0.0.1:{int(port)}/json/version", timeout=2)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError, http.client.HTTPException):
        return ""
    return str(body.get("webSocketDebuggerUrl") or "") if isinstance(body, dict) else ""


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def remember(uuid: str, address: str) -> None:
    saved = _read(SAVED_PATH)
    saved = saved if isinstance(saved, dict) else {}
    saved[uuid] = address
    SAVED_PATH.write_text(json.dumps(saved), encoding="utf-8")


def _remembered(uuid: str) -> str:
    """The address from an earlier reopen, only while that same browser is still running."""
    saved = _read(SAVED_PATH)
    address = str((saved if isinstance(saved, dict) else {}).get(uuid) or "")
    port = re.match(r"ws://127\.0\.0\.1:(\d+)/", address)
    return address if port and debugger(int(port.group(1))) == address else ""


# Linken's own processes and the ports they listen on. Chrome's helper processes are left out.
PROCESS_PS = r"""
$found = @(Get-CimInstance Win32_Process | Where-Object { ($_.ExecutablePath -match 'linken' -or $_.CommandLine -match 'linken') -and $_.CommandLine -notmatch '--type=' -and $_.Name -notmatch 'powershell|python|cmd.exe' })
$open = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue)
$rows = @($found | ForEach-Object { $id = $_.ProcessId; [pscustomobject]@{ pid = $id; name = $_.Name; cmd = $_.CommandLine; ports = @($open | Where-Object { $_.OwningProcess -eq $id } | ForEach-Object { [int]$_.LocalPort } | Sort-Object -Unique) } })
ConvertTo-Json -InputObject $rows -Depth 4 -Compress
"""


def processes() -> list[dict]:
    if sys.platform != "win32":
        return []
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", PROCESS_PS],
            capture_output=True, timeout=40, creationflags=0x08000000,
        )
        rows = json.loads(done.stdout.decode("utf-8", "replace").strip() or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    # Windows PowerShell sometimes wraps a list as {"value": [...], "Count": n}.
    plain = lambda one: one["value"] if isinstance(one, dict) and "value" in one else one
    rows = plain(rows)
    rows = rows if isinstance(rows, list) else [rows]
    for row in rows:
        ports = plain(row.get("ports") or [])
        row["ports"] = ports if isinstance(ports, list) else [ports]
        row["cmd"] = str(row.get("cmd") or "")
    return rows


def is_window(row: dict) -> bool:
    return "--user-data-dir" in row["cmd"] or str(row.get("name")).lower() == "chrome.exe"


def _sessions(ports: list[int]) -> tuple[int, list[dict], str]:
    """The first port that answers like Linken's API, its sessions, and what went wrong if none did."""
    problem = "off"
    for port in dict.fromkeys(ports):
        try:
            body = api(port, "/sessions")
        except urllib.error.HTTPError:
            problem = "refused" if port in ports[:2] else problem
            continue
        except (urllib.error.URLError, TimeoutError, ValueError, OSError, http.client.HTTPException):
            continue
        if isinstance(body, list):
            return port, [row for row in body if isinstance(row, dict)], ""
    return 0, [], problem


def linken() -> tuple[list[dict], dict]:
    """Every open Linken session. One without an endpoint is open, but Linken gave no way to connect to it."""
    running = processes()
    windows = [row for row in running if is_window(row)]
    saved_port = _read(PORT_PATH)
    wanted = saved_port if isinstance(saved_port, int) else LINKEN_PORT
    port, sessions, problem = _sessions([wanted, LINKEN_PORT] + [one for row in running if row not in windows for one in row["ports"]])
    # Windows that can already be connected to, by debugger address.
    ready = {address: row["cmd"].lower() for row in windows for one in row["ports"] for address in [debugger(one)] if address}

    rows = []
    for item in sessions:
        uuid = str(item.get("uuid") or "")
        status = str(item.get("status") or "").lower()
        if not uuid or status not in OPEN:
            continue
        given = item.get("debug_port") or item.get("debugPort")
        address = next((one for one, cmd in ready.items() if uuid.lower() in cmd or uuid.lower().replace("-", "") in cmd), "")
        address = address or (debugger(given) if given else "") or _remembered(uuid)
        ready.pop(address, None)
        pid = next((row.get("pid") for row in windows if uuid.lower() in row["cmd"].lower() or uuid.lower().replace("-", "") in row["cmd"].lower()), 0)
        rows.append({
            "id": "Linken:" + uuid, "browser": "Linken", "profile": str(item.get("name") or uuid),
            "endpoint": address, "uuid": uuid, "api_port": port, "status": status, "pid": int(pid or 0),
        })
    for address in ready:
        number = address.split("/")[2].rsplit(":", 1)[-1]
        rows.append({"id": "Linken:port:" + number, "browser": "Linken", "profile": "Linken port " + number, "endpoint": address})
    return rows, {"ok": bool(port), "port": port or wanted, "problem": problem, "windows": len(windows)}


def reopen(uuid: str, port: int) -> str:
    """Close one Linken session and start it again through Linken, which then gives a way to connect."""
    try:
        if api(port, "/sessions/capabilities", {"uuid": uuid}).get("cdp") is False:
            raise RuntimeError("This is a Safari session. It was left open, because this helper cannot use it.")
    except (urllib.error.URLError, TimeoutError, ValueError, AttributeError, OSError, http.client.HTTPException):
        pass  # Older Linken versions do not have this question.
    try:
        api(port, "/sessions/stop", {"uuid": uuid}, timeout=60)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        raise RuntimeError("Linken did not close this browser. Nothing else was done.")
    except ValueError:
        pass  # Closed, with an empty or plain text answer.
    for _ in range(60):
        status = next((str(row.get("status") or "").lower() for row in _sessions([port])[1] if row.get("uuid") == uuid), "")
        if status and status not in OPEN:
            break
        time.sleep(1)
    else:
        raise RuntimeError("This browser did not finish closing. Check it in Linken.")
    try:
        given = int(api(port, "/sessions/start", {"uuid": uuid, "headless": False}, timeout=120).get("debug_port") or 0)
    except (urllib.error.URLError, TimeoutError, ValueError, TypeError, AttributeError, OSError, http.client.HTTPException):
        raise RuntimeError("This browser closed but did not open again. Open it in Linken.")
    for _ in range(40):
        address = debugger(given) if given else ""
        if address:
            remember(uuid, address)
            return address
        time.sleep(1)
    raise RuntimeError("Linken opened it again, but gave no way to connect.")


def discover(adspower_url: str) -> tuple[list[dict], bool, dict]:
    ads_rows, ads_ok = adspower(adspower_url)
    linken_rows, info = linken()
    return ads_rows + linken_rows, bool(ads_ok or info["ok"] or linken_rows), info
