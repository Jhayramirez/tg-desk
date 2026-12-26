"""Find already-open AdsPower and Linken browsers. Does not launch them."""

from __future__ import annotations

import json
import urllib.error
import urllib.request


def _get(url: str, timeout: float = 4):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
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
            "browser": "AdsPower",
            "profile": str(item.get("user_id") or item.get("name") or "profile"),
            "endpoint": ws,
        })
    return rows, True


def linken(port: int) -> tuple[list[dict], bool]:
    try:
        sessions = _get(f"http://127.0.0.1:{int(port)}/sessions")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError):
        return [], False

    rows = []
    for item in sessions if isinstance(sessions, list) else []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").lower()
        debug = item.get("debug_port") or item.get("debugPort")
        if status not in {"running", "started", "open"} and not debug:
            continue
        if not debug:
            continue
        rows.append({
            "browser": "Linken",
            "profile": str(item.get("name") or item.get("uuid") or "session"),
            "endpoint": f"http://127.0.0.1:{int(debug)}",
        })
    return rows, True


def discover(config: dict) -> tuple[list[dict], bool]:
    ads_rows, ads_ok = adspower(config.get("adspower") or "http://local.adspower.net:50325")
    linken_rows, linken_ok = linken(config.get("linken_port") or 40080)
    return ads_rows + linken_rows, bool(ads_ok or linken_ok)


def open_browsers(config: dict) -> list[dict]:
    rows, _ = discover(config)
    return rows
