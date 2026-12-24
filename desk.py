#!/usr/bin/env python3
"""Local Telegram desk. Open AdsPower or Linken browsers stay open; this attaches to them."""

from __future__ import annotations

import json
import multiprocessing
import random
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import browsers
import telegram
CONFIG = json.loads((ROOT / "config.json").read_text())
LEADS_PATH = ROOT / "leads.json"
DESK_ID_PATH = ROOT / "desk_id.txt"
EXCLUDED_PATH = ROOT / "excluded.json"


def desk_id() -> str:
    if DESK_ID_PATH.exists():
        saved = DESK_ID_PATH.read_text().strip()
        if saved:
            return saved
    generated = uuid.uuid4().hex[:12]
    DESK_ID_PATH.write_text(generated + "\n")
    return generated
STATE = {
    "running": False,
    "lead_source": CONFIG.get("lead_source") or "snaps",
    "vps": str(CONFIG.get("vps") or "UNKNOWN"),
    "accounts": [],
    "leads": [],
    "settings": {},
    "log": [],
    "scanning": False,
    "scanned": False,
    "browser_manager_ok": True,
    "open_browsers": 0,
}
LOCK = threading.Lock()
SCAN_LOCK = threading.Lock()
LIMITS_LOCK = threading.Lock()
REPORT_LOCK = threading.Lock()
ACCOUNT_LIMITS: dict[str, dict] = {}
ACTIVITY: dict[str, str] = {}
BUSY_ENDPOINTS: set[str] = set()
CHECKPOINTS_READY = False
LAST_PUSH_STATE = ""
LAST_SETTINGS_STATE = ""
SCAN_WORKERS = 6


def note(text: str) -> None:
    with LOCK:
        STATE["log"] = ([time.strftime("%H:%M:%S") + "  " + text] + STATE["log"])[:80]


def snaps(path: str, payload: dict | None = None):
    url = CONFIG["snaps_url"].rstrip("/") + path
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/140.0.0.0 Safari/537.36"
            ),
            "X-Tg-Desk-Secret": CONFIG["secret"],
        },
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=70) as resp:
            return resp.status, read_json(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, read_json(exc.read().decode())
    except urllib.error.URLError as exc:
        return 0, {"reason": str(exc.reason)[:180]}


def read_json(body: str) -> dict:
    start = body.find("{")
    if start < 0:
        return {"reason": body[:180]}
    try:
        parsed = json.loads(body[start:])
    except json.JSONDecodeError:
        return {"reason": body[:180]}
    return parsed if isinstance(parsed, dict) else {"reason": body[:180]}


def clean_username(value: str) -> str:
    return str(value or "").strip().lstrip("@").lower()


def account_key(row: dict | str) -> str:
    if isinstance(row, str):
        return clean_username(row)
    username = clean_username(row.get("username") or "")
    if username:
        return username
    phone = "".join(ch for ch in str(row.get("phone") or "") if ch.isdigit())
    if phone:
        return "phone" + phone
    user_id = str(row.get("user_id") or "").strip()
    if user_id:
        return "id" + user_id
    return ""


def clean_vps(value: str) -> str:
    text = " ".join(str(value or "").split())[:80]
    return text or "UNKNOWN"


def current_vps() -> str:
    return clean_vps(CONFIG.get("vps") or STATE.get("vps") or "UNKNOWN")


def save_vps(value: str) -> str:
    reload_config()
    vps = clean_vps(value)
    CONFIG["vps"] = vps
    (ROOT / "config.json").write_text(json.dumps(CONFIG, indent=2) + "\n")
    with LOCK:
        STATE["vps"] = vps
        found = list(STATE["accounts"])
    note("VPS set to " + vps + ". Existing accounts will update.")
    report_accounts(found)
    return vps


def reload_config() -> None:
    CONFIG.clear()
    CONFIG.update(json.loads((ROOT / "config.json").read_text()))
    STATE["lead_source"] = CONFIG.get("lead_source") or "snaps"
    STATE["vps"] = clean_vps(CONFIG.get("vps") or "UNKNOWN")


def load_leads() -> list[dict]:
    reload_config()
    saved = []
    if LEADS_PATH.exists():
        try:
            saved = json.loads(LEADS_PATH.read_text())
        except json.JSONDecodeError:
            saved = []
    by_name = {
        clean_username(row.get("username")): row
        for row in saved
        if isinstance(row, dict) and clean_username(row.get("username"))
    }
    leads = []
    for raw in CONFIG.get("usernames") or []:
        username = clean_username(raw)
        if not username:
            continue
        row = by_name.get(username) or {"username": username, "status": "waiting", "note": ""}
        row["username"] = username
        leads.append(row)
    LEADS_PATH.write_text(json.dumps(leads, indent=2) + "\n")
    with LOCK:
        STATE["leads"] = leads
    return leads


def save_leads(leads: list[dict]) -> None:
    LEADS_PATH.write_text(json.dumps(leads, indent=2) + "\n")
    with LOCK:
        STATE["leads"] = leads


def settings() -> dict:
    global LAST_SETTINGS_STATE
    code, body = snaps("/api/tg-desk/settings")
    if code == 200 and body.get("daily_min") is not None:
        with LOCK:
            STATE["settings"] = body
        return body
    reason = str(body.get("reason") or body.get("message") or body.get("title") or "")[:120]
    state = f"{code}:{reason}"
    if state != LAST_SETTINGS_STATE:
        LAST_SETTINGS_STATE = state
        note(f"21snaps settings pull failed (HTTP {code})" + (f": {reason}" if reason else "") + ". Using saved settings.")
    fallback = {
        "daily_min": 8,
        "daily_max": 15,
        "interval_min": 180,
        "interval_max": 420,
        "model_id": 428,
        "preset_id": 3817,
    }
    with LOCK:
        if not STATE["settings"]:
            STATE["settings"] = fallback
        return STATE["settings"]


def apply_checkpoints(rows: list) -> None:
    today = date.today().isoformat()
    utc_today = time.strftime("%Y-%m-%d", time.gmtime())
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        username = clean_username(row.get("username") or "")
        if not username:
            continue
        day = str(row.get("adds_on") or "")[:10] or today
        same_day = day in {today, utc_today}
        cap = row.get("adds_cap")
        next_at = row.get("next_add_unix") or 0
        conf = settings()
        with LIMITS_LOCK:
            ACCOUNT_LIMITS[username] = {
                "day": today,
                "adds": int(row.get("adds_today") or 0) if same_day else 0,
                "cap": cap_from_row(row, conf, cap if same_day else None),
                "daily_min": int(row.get("daily_min") if row.get("daily_min") is not None else conf["daily_min"]),
                "daily_max": int(row.get("daily_max") if row.get("daily_max") is not None else conf["daily_max"]),
                "interval_min": int(row.get("interval_min") or conf["interval_min"]),
                "interval_max": int(row.get("interval_max") or conf["interval_max"]),
                "next_at": float(next_at) if next_at else 0,
                "hold": str(row.get("hold_reason") or "").upper() if str(row.get("hold_reason") or "").upper() in {"PEER_FLOOD", "FLOOD_WAIT"} and float(next_at or 0) > time.time() else "",
            }


def pull_checkpoints() -> bool:
    global CHECKPOINTS_READY
    code, body = snaps("/api/tg-desk/checkpoints?desk_id=" + desk_id())
    if code != 200:
        return CHECKPOINTS_READY
    apply_checkpoints(body.get("checkpoints") or [])
    CHECKPOINTS_READY = True
    return True


def cap_from_row(row: dict, conf: dict, cap) -> int:
    if cap is None:
        daily_max = int(row.get("daily_max") if row.get("daily_max") is not None else conf["daily_max"])
        daily_min = int(row.get("daily_min") if row.get("daily_min") is not None else conf["daily_min"])
        if daily_max <= 0:
            return 0
        return random.randint(max(0, daily_min), daily_max)
    return int(cap)


def fresh_limits(username: str) -> dict:
    conf = settings()
    current = ACCOUNT_LIMITS.get(username) or {}
    daily_max = int(current.get("daily_max") if current.get("daily_max") is not None else conf["daily_max"])
    daily_min = int(current.get("daily_min") if current.get("daily_min") is not None else conf["daily_min"])
    return {
        "day": date.today().isoformat(),
        "adds": 0,
        "cap": 0 if daily_max <= 0 else random.randint(max(0, daily_min), daily_max),
        "interval_min": int(current.get("interval_min") or conf["interval_min"]),
        "interval_max": int(current.get("interval_max") or conf["interval_max"]),
        "next_at": 0,
        "hold": "",
    }


def load_excluded() -> set[str]:
    if not EXCLUDED_PATH.exists():
        return set()
    try:
        saved = json.loads(EXCLUDED_PATH.read_text())
    except json.JSONDecodeError:
        return set()
    if not isinstance(saved, list):
        return set()
    return {str(item).strip() for item in saved if str(item).strip()}


def save_excluded(keys: set[str]) -> None:
    EXCLUDED_PATH.write_text(json.dumps(sorted(keys), indent=2) + "\n")


def is_excluded(account: str) -> bool:
    return bool(account) and account in load_excluded()


def set_account_included(account: str, included: bool) -> None:
    account = str(account or "").strip()
    if not account:
        return
    keys = load_excluded()
    if included:
        keys.discard(account)
        note(account + " is included again.")
    else:
        keys.add(account)
        note(account + " is excluded from pulling.")
    save_excluded(keys)


def allow_account(username: str) -> str:
    today = date.today().isoformat()
    with LIMITS_LOCK:
        limits = ACCOUNT_LIMITS.get(username)
        needs_checkpoint = not limits or limits.get("day") != today
    if needs_checkpoint:
        if not CHECKPOINTS_READY and not pull_checkpoints():
            return "Waiting for the 21snaps wait checkpoint."
        with LIMITS_LOCK:
            limits = ACCOUNT_LIMITS.get(username)
            if not limits or limits.get("day") != today:
                limits = fresh_limits(username)
                ACCOUNT_LIMITS[username] = limits
            cap = int(limits.get("cap") or 0)
            adds = int(limits.get("adds") or 0)
            next_at = float(limits.get("next_at") or 0)
    else:
        with LIMITS_LOCK:
            limits = ACCOUNT_LIMITS.get(username) or {}
            cap = int(limits.get("cap") or 0)
            adds = int(limits.get("adds") or 0)
            next_at = float(limits.get("next_at") or 0)
    if cap > 0 and adds >= cap:
        return "Daily add cap reached."
    if time.time() < next_at:
        return "Waiting for the next interval."
    return ""


def mark_account(username: str, counted: bool, cooldown: bool = True) -> None:
    with LIMITS_LOCK:
        limits = ACCOUNT_LIMITS.setdefault(username, fresh_limits(username))
        if counted:
            limits["adds"] += 1
        if cooldown:
            wait_min = int(limits.get("interval_min") or settings()["interval_min"])
            wait_max = int(limits.get("interval_max") or settings()["interval_max"])
            if wait_max < wait_min:
                wait_max = wait_min
            limits["next_at"] = time.time() + random.randint(wait_min, wait_max)
            limits["hold"] = ""
        else:
            limits["next_at"] = 0
            limits["hold"] = ""


def wait_account(username: str, seconds: int) -> None:
    with LIMITS_LOCK:
        limits = ACCOUNT_LIMITS.setdefault(username, fresh_limits(username))
        limits["next_at"] = time.time() + max(15, int(seconds))
        limits["hold"] = ""


def pause_account(username: str, seconds: int = 3600, reason: str = "PEER_FLOOD") -> None:
    with LIMITS_LOCK:
        limits = ACCOUNT_LIMITS.setdefault(username, fresh_limits(username))
        limits["next_at"] = time.time() + max(30, int(seconds))
        limits["hold"] = reason
    snaps("/api/tg-desk/pause", {"account": username, "seconds": max(30, int(seconds)), "reason": reason})


def set_activity(account: str, text: str) -> None:
    if not account:
        return
    with LOCK:
        if text:
            ACTIVITY[account] = text
        else:
            ACTIVITY.pop(account, None)
        for row in STATE.get("accounts") or []:
            if account_key(row) == account:
                row["activity"] = text


def scan() -> list[dict]:
    with SCAN_LOCK:
        with LOCK:
            STATE["scanning"] = True
        try:
            return _scan()
        finally:
            with LOCK:
                STATE["scanning"] = False
                STATE["scanned"] = True


def heartbeat(browser_manager_ok: bool | None = None, open_browsers: int | None = None) -> None:
    with LOCK:
        ok = STATE.get("browser_manager_ok", True) if browser_manager_ok is None else browser_manager_ok
        count = STATE.get("open_browsers", 0) if open_browsers is None else open_browsers
        STATE["browser_manager_ok"] = bool(ok)
        STATE["open_browsers"] = int(count or 0)
    snaps("/api/tg-desk/heartbeat", {
        "desk_id": desk_id(),
        "vps": current_vps(),
        "browser_manager_ok": bool(ok),
        "open_browsers": int(count or 0),
    })


def heartbeat_loop() -> None:
    while True:
        try:
            heartbeat()
        except Exception as exc:
            note(str(exc)[:180])
        time.sleep(15)


def browser_job_entry(payload: dict, queue) -> None:
    try:
        queue.put(execute_browser_job(payload))
    except Exception as exc:
        queue.put({"ok": False, "error": "error", "detail": str(exc)[:180]})


def execute_browser_job(payload: dict) -> dict:
    kind = str(payload.get("kind") or "")
    endpoint = str(payload.get("endpoint") or "")
    lead = payload.get("lead") or {}
    try:
        if kind == "inspect":
            return {"ok": True, "data": telegram.inspect(endpoint)}
        if kind == "resolve":
            return {"ok": True, "data": telegram.resolve_username(endpoint, lead)}
        if kind == "send":
            telegram.send_opener(endpoint, lead, payload.get("messages") or [], payload.get("parts") or [])
            return {"ok": True, "data": {}}
        return {"ok": False, "error": "error", "detail": "Unknown browser job."}
    except telegram.UserNotFound as exc:
        return {"ok": False, "error": "not_found", "detail": str(exc)[:180]}
    except telegram.WorkerNotReady as exc:
        return {"ok": False, "error": "worker", "detail": str(exc)[:180]}
    except telegram.FloodWait as exc:
        return {"ok": False, "error": "flood_wait", "detail": str(exc)[:180], "seconds": int(exc.seconds)}
    except telegram.PeerFlood as exc:
        return {"ok": False, "error": "peer_flood", "detail": str(exc)[:180]}
    except Exception as exc:
        return {"ok": False, "error": "error", "detail": str(exc)[:180]}


def stop_browser_job(proc) -> None:
    if not proc.is_alive():
        proc.join(1)
        return
    proc.terminate()
    proc.join(5)
    if proc.is_alive():
        proc.kill()
        proc.join(2)


def run_browser_job(payload: dict, timeout: int = 90) -> dict:
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    proc = ctx.Process(target=browser_job_entry, args=(payload, queue))
    proc.start()
    result = None
    deadline = time.time() + max(1, int(timeout))
    while result is None and time.time() < deadline:
        try:
            result = queue.get(timeout=0.25)
        except Exception:
            if proc.is_alive():
                continue
            try:
                result = queue.get(timeout=1)
            except Exception as exc:
                stop_browser_job(proc)
                raise RuntimeError("Browser action ended without a result.") from exc
    if result is None:
        stop_browser_job(proc)
        raise TimeoutError("Browser action timed out.")
    stop_browser_job(proc)
    if result.get("ok"):
        return result.get("data") or {}
    kind = str(result.get("error") or "")
    detail = str(result.get("detail") or "Browser action failed.")
    if kind == "not_found":
        raise telegram.UserNotFound(detail)
    if kind == "worker":
        raise telegram.WorkerNotReady(detail)
    if kind == "flood_wait":
        raise telegram.FloodWait(detail, int(result.get("seconds") or 60))
    if kind == "peer_flood":
        raise telegram.PeerFlood(detail)
    raise RuntimeError(detail)


def set_endpoint_busy(endpoint: str, busy: bool) -> None:
    if not endpoint:
        return
    with LOCK:
        if busy:
            BUSY_ENDPOINTS.add(endpoint)
        else:
            BUSY_ENDPOINTS.discard(endpoint)


def inspect_browser(item: dict) -> dict:
    endpoint = str(item.get("endpoint") or "")
    with LOCK:
        busy = endpoint in BUSY_ENDPOINTS
        previous = next((dict(row) for row in (STATE.get("accounts") or []) if row.get("endpoint") == endpoint), None)
    if busy and previous:
        return previous
    row = dict(item)
    try:
        row.update(run_browser_job({"kind": "inspect", "endpoint": endpoint}, timeout=45))
    except Exception as exc:
        if previous:
            row.update(previous)
        row.update({"status": "error", "detail": str(exc)[:180]})
        if previous:
            for key in ("username", "name", "phone", "user_id", "photo", "bio", "url", "endpoint", "browser", "profile"):
                if previous.get(key):
                    row[key] = previous[key]
    return row


def _scan() -> list[dict]:
    found = []
    pull_checkpoints()
    open_list, manager_ok = browsers.discover(CONFIG)
    heartbeat(manager_ok, len(open_list))
    if open_list:
        workers = min(SCAN_WORKERS, len(open_list))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(inspect_browser, item) for item in open_list]
            for fut in as_completed(futures):
                found.append(fut.result())
                with LOCK:
                    STATE["accounts"] = list(found)

    report_accounts(found, browser_manager_ok=manager_ok, open_browsers=len(open_list))

    with LOCK:
        STATE["accounts"] = found
    load_leads()
    settings()
    return found


def publish_accounts() -> None:
    with LOCK:
        found = list(STATE.get("accounts") or [])
        manager_ok = bool(STATE.get("browser_manager_ok", True))
        open_browsers = int(STATE.get("open_browsers") or len(found))
    if found:
        report_accounts(found, browser_manager_ok=manager_ok, open_browsers=open_browsers, include_photos=False)


def report_accounts(found: list[dict], browser_manager_ok: bool = True, open_browsers: int | None = None, include_photos: bool = True) -> None:
    global LAST_PUSH_STATE
    with REPORT_LOCK:
        _report_accounts(found, browser_manager_ok, open_browsers, include_photos)


def _report_accounts(found: list[dict], browser_manager_ok: bool = True, open_browsers: int | None = None, include_photos: bool = True) -> None:
    global LAST_PUSH_STATE
    report = []
    for row in found:
        username = clean_username(row.get("username") or "")
        phone = "".join(ch for ch in str(row.get("phone") or "") if ch.isdigit())
        user_id = str(row.get("user_id") or "")
        key = account_key(row)
        if not key:
            continue
        with LIMITS_LOCK:
            limits = dict(ACCOUNT_LIMITS.get(key) or {})
        item = {
            "username": username,
            "name": row.get("name") or "",
            "phone": phone,
            "user_id": user_id,
            "photo": (row.get("photo") or "") if include_photos else "",
            "bio": row.get("bio") or "",
            "browser": row.get("browser"),
            "profile": row.get("profile"),
            "vps": current_vps(),
            "status": row.get("status"),
            "detail": row.get("activity") or row.get("detail"),
        }
        if limits:
            item["adds_today"] = int(limits.get("adds") or 0)
            item["adds_cap"] = limits.get("cap")
            item["next_add_at"] = int(limits["next_at"]) if limits.get("next_at") else None
        report.append(item)
    open_count = len(found) if open_browsers is None else int(open_browsers)
    with LOCK:
        STATE["browser_manager_ok"] = bool(browser_manager_ok)
        STATE["open_browsers"] = open_count
    payload = {
        "desk_id": desk_id(),
        "vps": current_vps(),
        "browser_manager_ok": bool(browser_manager_ok),
        "open_browsers": open_count,
        "accounts": report,
    }
    code, body = snaps("/api/tg-desk/accounts", payload)
    if code == 200:
        apply_checkpoints(body.get("checkpoints") or [])
    reason = ""
    if code != 200:
        reason = str(body.get("reason") or body.get("message") or body.get("title") or "")[:120]
    state = f"{code}:{len(report)}:{int(bool(browser_manager_ok))}:{reason}"
    if state != LAST_PUSH_STATE:
        LAST_PUSH_STATE = state
        if code == 200:
            note(f"Synced {len(report)} account(s) to 21snaps (HTTP {code}).")
        else:
            note(f"Push to 21snaps failed (HTTP {code})" + (f": {reason}" if reason else "") + ".")


def next_hardcoded_lead(leads: list[dict]) -> dict | None:
    for row in leads:
        if row.get("status") == "waiting":
            return row
    return None


def process_account(row: dict) -> None:
    account = account_key(row)
    if not account or not STATE["running"]:
        return
    leads = load_leads()
    if STATE["lead_source"] == "snaps":
        code, body = snaps("/api/tg-desk/claim", {"account": account})
        lead = (body or {}).get("lead")
        if code != 200 or not lead:
            return
        target = lead
        lead_id = lead["id"]
    else:
        with LOCK:
            lead = next_hardcoded_lead(leads)
            if not lead:
                note("No hardcoded usernames waiting.")
                return
            lead["status"] = "processing"
            lead["claimed_by"] = account
            save_leads(leads)
        target = lead
        lead_id = None

    label = ("@" + row["username"]) if row.get("username") else (row.get("name") or account)
    target_label = telegram.lead_label(target)
    endpoint = str(row.get("endpoint") or "")
    set_activity(account, "Looking up " + target_label)
    set_endpoint_busy(endpoint, True)
    publish_accounts()
    note(f"{label} looking up {target_label}")
    try:
        time.sleep(random.randint(3, 8))

        try:
            run_browser_job({"kind": "resolve", "endpoint": row["endpoint"], "lead": target}, timeout=90)
        except TimeoutError:
            wait_account(account, random.randint(25, 50))
            note(f"Lookup timed out for {target_label}. Keeping it processing and waiting before retry.")
            return
        except telegram.UserNotFound:
            finish_lead(leads, lead, lead_id, "not_found", "Telegram found no exact match for " + target_label + ".", "")
            wait_account(account, random.randint(90, 180))
            note(f"{target_label} was not found. Cooling down before the next search.")
            return
        except telegram.WorkerNotReady:
            wait_account(account, random.randint(25, 50))
            note(f"Telegram worker was not ready for {target_label}. Keeping it processing and waiting before retry.")
            return
        except telegram.FloodWait as exc:
            pause_account(account, max(60, int(exc.seconds) + random.randint(8, 25)), "FLOOD_WAIT")
            note(f"Telegram asked {label} to wait after looking up {target_label}. Holding the lead.")
            return
        except telegram.PeerFlood:
            pause_account(account, 3600)
            note(f"PEER_FLOOD on {label}. Holding {target_label} and pausing for 1 hour.")
            return
        except Exception as exc:
            finish_lead(leads, lead, lead_id, "failed", str(exc)[:180], "")
            wait_account(account, random.randint(50, 120))
            note(f"Lookup failed for {target_label}: {exc}")
            return

        time.sleep(random.randint(5, 12))
        set_activity(account, "Writing opener for " + target_label)
        publish_accounts()
        opener_code, opener = snaps("/api/tg-desk/opener", {
            "account": account,
            "username": target.get("username") or "",
            "name": target.get("name") or "",
            "user_id": target.get("user_id") or "",
        })
        if opener_code != 200 or not opener.get("ok"):
            reason = (opener or {}).get("error") or "Opener failed."
            finish_lead(leads, lead, lead_id, "failed", reason, "")
            wait_account(account, random.randint(50, 120))
            note(reason)
            return

        text = str(((opener.get("messages") or [""])[0]) or "").strip()
        if not text:
            finish_lead(leads, lead, lead_id, "failed", "Opener had no text.", "")
            wait_account(account, random.randint(50, 120))
            note("Opener had no text.")
            return

        try:
            parts = [{"type": "text", "text": text}]
            time.sleep(random.randint(4, 11))
            set_activity(account, "Sending to " + target_label)
            publish_accounts()
            run_browser_job({
                "kind": "send",
                "endpoint": row["endpoint"],
                "lead": target,
                "messages": [text],
                "parts": parts,
            }, timeout=90)
        except TimeoutError:
            wait_account(account, random.randint(25, 50))
            note(f"Send timed out for {target_label}. Keeping it processing and waiting before retry.")
            return
        except telegram.UserNotFound:
            finish_lead(leads, lead, lead_id, "not_found", "Telegram found no exact match for " + target_label + ".", "")
            wait_account(account, random.randint(90, 180))
            note(f"{target_label} was not found. Cooling down before the next search.")
            return
        except telegram.WorkerNotReady:
            wait_account(account, random.randint(25, 50))
            note(f"Telegram worker was not ready for {target_label}. Keeping it processing and waiting before retry.")
            return
        except telegram.FloodWait as exc:
            pause_account(account, max(60, int(exc.seconds) + random.randint(8, 25)), "FLOOD_WAIT")
            note(f"Telegram asked {label} to wait. Holding {target_label}.")
            return
        except telegram.PeerFlood:
            pause_account(account, 3600)
            note(f"PEER_FLOOD on {label}. Holding {target_label} and pausing for 1 hour.")
            return
        except Exception as exc:
            if "PEER_FLOOD" in str(exc).upper():
                pause_account(account, 3600)
                note(f"PEER_FLOOD on {label}. Holding {target_label} and pausing for 1 hour.")
                return
            if "FLOOD_WAIT" in str(exc).upper():
                digits = "".join(ch for ch in str(exc) if ch.isdigit())
                pause_account(account, max(60, int(digits) if digits else 60), "FLOOD_WAIT")
                note(f"Telegram asked {label} to wait. Holding {target_label}.")
                return
            finish_lead(leads, lead, lead_id, "failed", str(exc)[:180], "")
            wait_account(account, random.randint(50, 120))
            note(f"Send failed for {target_label}: {exc}")
            return

        finish_lead(leads, lead, lead_id, "done", "Opener sent.", text)
        mark_account(account, True)
        note(f"Sent opener to {target_label}")
    finally:
        set_endpoint_busy(endpoint, False)
        set_activity(account, "")
        publish_accounts()


def work_once() -> None:
    with LOCK:
        accounts = list(STATE.get("accounts") or [])
        scanned = bool(STATE.get("scanned"))
    if not scanned or not accounts:
        accounts = scan()
    random.shuffle(accounts)
    ready = []
    for row in accounts:
        account = account_key(row)
        if row.get("status") != "ok" or not account:
            continue
        if is_excluded(account) or allow_account(account):
            continue
        with LOCK:
            busy = account in ACTIVITY
        if busy:
            continue
        ready.append(row)
    if not ready:
        return
    note(f"Starting {len(ready)} ready account(s) together.")
    with ThreadPoolExecutor(max_workers=len(ready)) as pool:
        futures = [pool.submit(process_account, row) for row in ready]
        for fut in as_completed(futures):
            try:
                fut.result()
            except Exception as exc:
                note(str(exc)[:180])


def decorate_accounts(accounts: list) -> list[dict]:
    now = time.time()
    rows = []
    for row in accounts or []:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        username = account_key(row)
        with LIMITS_LOCK:
            limits = dict(ACCOUNT_LIMITS.get(username) or {})
        next_at = float(limits.get("next_at") or 0)
        wait = max(0, int(next_at - now)) if next_at else 0
        hold = str(limits.get("hold") or "")
        waiting_checkpoint = bool(username) and not limits and not CHECKPOINTS_READY
        activity = str(row.get("activity") or ACTIVITY.get(username) or "")
        if hold and wait <= 0:
            hold = ""
            if username and username in ACCOUNT_LIMITS:
                ACCOUNT_LIMITS[username]["hold"] = ""
        cap = int(limits.get("cap") or 0)
        adds = int(limits.get("adds") or 0)
        item["adds_today"] = adds
        item["adds_cap"] = cap
        item["resume_unix"] = int(next_at) if next_at and wait > 0 else None
        item["wait_seconds"] = wait
        item["included"] = not is_excluded(username)
        item["account_key"] = username
        if waiting_checkpoint:
            item["wait_state"] = "blocked"
            item["wait_label"] = "Syncing wait"
        elif not item["included"]:
            item["wait_state"] = "blocked"
            item["wait_label"] = "Excluded"
        elif hold == "PEER_FLOOD" and wait > 0:
            item["wait_state"] = "peer_flood"
            item["wait_label"] = "PEER_FLOOD pause"
        elif hold == "FLOOD_WAIT" and wait > 0:
            item["wait_state"] = "cooldown"
            item["wait_label"] = "Telegram wait"
        elif cap > 0 and adds >= cap:
            item["wait_state"] = "capped"
            item["wait_label"] = "Daily cap reached"
        elif wait > 0:
            item["wait_state"] = "cooldown"
            item["wait_label"] = "Cooldown"
        elif activity:
            item["wait_state"] = "cooldown"
            item["wait_label"] = activity
        elif row.get("status") == "ok":
            item["wait_state"] = "ready"
            item["wait_label"] = "Ready"
        else:
            item["wait_state"] = "blocked"
            item["wait_label"] = str(row.get("status") or "—")
        rows.append(item)
    return rows


def finish_lead(leads: list[dict], lead: dict, lead_id, status: str, note_text: str, opener: str) -> None:
    if lead_id is not None:
        snaps("/api/tg-desk/finish", {"id": lead_id, "status": status, "note": note_text, "opener": opener})
        return
    lead["status"] = status
    lead["note"] = note_text
    lead["opener"] = opener
    save_leads(leads)


def scan_loop() -> None:
    while True:
        try:
            scan()
        except Exception as exc:
            note(str(exc)[:180])
        time.sleep(8)


def loop() -> None:
    while True:
        try:
            if STATE["running"]:
                work_once()
            else:
                scan()
        except Exception as exc:
            note(str(exc)[:180])
        time.sleep(random.randint(3, 5) if STATE["running"] else random.randint(11, 19))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, body: bytes, kind: str) -> None:
        try:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) in {10053, 10054} or exc.errno in {32, 104}:
                return
            raise

    def do_GET(self):
        if self.path == "/api/state":
            load_leads()
            with LOCK:
                payload_state = dict(STATE)
                payload_state["accounts"] = decorate_accounts(STATE.get("accounts") or [])
                payload = json.dumps(payload_state).encode()
            self._send(200, payload, "application/json")
            return
        page = (ROOT / "web" / "index.html").read_bytes()
        self._send(200, page, "text/html; charset=utf-8")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        body = json.loads(raw or b"{}")
        if self.path == "/api/start":
            if not STATE["running"]:
                STATE["running"] = True
                note("Worker started.")
        elif self.path == "/api/stop":
            if STATE["running"]:
                STATE["running"] = False
                note("Worker stopped.")
        elif self.path == "/api/scan":
            scan()
        elif self.path == "/api/vps":
            save_vps(body.get("vps") or "")
        elif self.path == "/api/include":
            set_account_included(str(body.get("account") or ""), bool(body.get("included")))
        self._send(200, b'{"ok":true}', "application/json")


def main() -> None:
    load_leads()
    pull_checkpoints()
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    threading.Thread(target=scan_loop, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    port = int(CONFIG.get("port") or 8765)
    print(f"Telegram desk on http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
