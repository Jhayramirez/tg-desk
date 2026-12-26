"""Capital AI helper: list the open browsers on this PC, log Capital AI in with one key, and set its model and preset.

Runs on its own from this folder. It only closes and reopens a browser when "Reopen" is pressed for it,
and it never replaces a key that is already saved in a browser. Keys, models and presets go through
Capital AI's own popup, opened as a background tab, the same way they are set by hand.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import browsers
import cdp

ROOT = Path(__file__).resolve().parent
KEY_PATH = ROOT / "capital_key.txt"
# Where the first version of this helper kept the key.
OLD_KEY_PATH = ROOT.parent / "capital_key.txt"
ADSPOWER = "http://local.adspower.net:50325"
PORT = 8770
API = "https://api.capitalbot.ai"
# Comes from the "key" in the extension's manifest, so it is the same in every browser.
EXTENSION_ID = "iifpommohcogpkehkhgfhklbglfnjdgk"

LOCK = threading.Lock()
STATE: dict = {"rows": [], "busy": "", "note": "", "manager_ok": True, "linken": {"ok": True}, "scanned_at": 0}
ENDPOINTS: dict[str, str] = {}
ITEMS: dict[str, dict] = {}
KEYS: dict[str, str] = {}
ADS_NAMES: dict[str, str] = {}
LICENSES: dict[str, tuple[float, dict]] = {}
CATALOG: dict = {"key": "", "models": [], "presets": []}

READ_JS = r"""
(async () => {
  if (!globalThis.chrome || !chrome.storage || !chrome.storage.local) return { ok: false };
  const data = await chrome.storage.local.get(['license_key']);
  return { ok: true, key: String(data.license_key || ''), version: chrome.runtime.getManifest().version };
})()
"""

# Runs inside Capital AI's own popup page.
POPUP_JS = r"""
(async (job) => {
  const $ = (id) => document.getElementById(id);
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const until = async (check, ms) => {
    for (const end = Date.now() + ms; Date.now() < end; await sleep(200)) { const value = await check(); if (value) return value; }
    return null;
  };
  const seen = (id) => !!$(id) && getComputedStyle($(id)).display !== 'none';
  const said = [];
  window.alert = (text) => { said.push(String(text)); };
  window.confirm = (text) => { said.push(String(text)); return false; };
  const problem = (text) => ({ ok: false, error: text + (said.length ? ' Capital AI said: ' + said.join(' ').slice(0, 120) : '') });
  const savedKey = async () => String((await chrome.storage.local.get(['license_key'])).license_key || '');

  if (!await until(() => $('license-key') && $('settings'), 20000)) return problem('The Capital AI popup did not load.');
  if (job.key) {
    if (await savedKey()) return { ok: true, added: false };
    if (!await until(() => seen('main'), 8000)) return problem('The login box did not show.');
    // A person may have logged in while the popup was loading.
    if (await savedKey()) return { ok: true, added: false };
    const input = $('license-key');
    input.value = job.key;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    $('submit').click();
    if (!await until(async () => seen('settings') && await savedKey(), 30000)) return problem('Capital AI did not accept the login.');
    return { ok: true, added: true };
  }

  // The popup can show its settings for a moment even when nobody is logged in.
  if (!await savedKey()) return { ok: true, loggedOut: true };
  if (!await until(() => seen('settings'), 15000)) return problem('The Capital AI settings did not show.');
  const box = { model: 'modeldropdown-selectmenu', preset: 'presetdropdown-selectmenu' };
  const label = (kind) => { const el = document.querySelector('#' + box[kind] + ' .sBtn-text'); return el ? el.textContent.trim() : ''; };
  const ownText = (el) => [...el.childNodes].filter((node) => node.nodeType === 3).map((node) => node.textContent).join('').trim();
  const choices = (kind, name) => [...document.querySelectorAll('#' + box[kind] + ' .options li')]
    .map((li) => [li, ...li.querySelectorAll('*')].find((el) => ownText(el) === name)).filter(Boolean);
  await until(() => $('account').value.trim() && document.querySelector('#' + box.preset + ' .options li'), 10000);
  const account = $('account').value.trim();
  const result = () => ({ ok: true, account, model: label('model'), preset: label('preset') });
  if (!job.model && !job.preset) { await sleep(800); return result(); }
  if (!account) return problem('Capital AI does not see a Snapchat account. Make Snapchat the active tab there.');
  for (const kind of ['model', 'preset']) {
    const name = job[kind];
    if (!name || label(kind) === name) continue;
    if (!await until(() => choices(kind, name).length, 10000)) return problem('No ' + kind + ' named "' + name + '" in this browser.');
    const found = choices(kind, name);
    if (found.length > 1) return problem('More than one ' + kind + ' is named "' + name + '".');
    document.querySelector('#' + box[kind] + ' .select-btn').click();
    await sleep(300);
    found[0].click();
    if (!await until(() => label(kind) === name, 10000)) return problem('The ' + kind + ' did not change.');
    // Capital AI saves the choice after the label changes.
    await sleep(2500);
  }
  return result();
})
"""


def set_state(**values) -> None:
    with LOCK:
        STATE.update(values)


def tail(key: str) -> str:
    return "…" + key[-4:] if key else ""


def saved_key() -> str:
    try:
        return KEY_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def is_snapchat(url: str) -> bool:
    return bool(re.match(r"https?://([a-z0-9-]+\.)*snapchat\.com(/|$)", str(url or ""), re.I))


def fill_ads_names(ids: list[str]) -> None:
    """AdsPower lists open browsers by id only. It allows about one name request per second."""
    missing = {profile for profile in ids if profile not in ADS_NAMES}
    for page in range(1, 101):
        if not missing:
            return
        rows = None
        for _ in range(3):
            try:
                body = browsers._get(f"{ADSPOWER}/api/v1/user/list?page={page}&page_size=100", timeout=10) or {}
            except (urllib.error.URLError, TimeoutError, ValueError, OSError):
                return
            time.sleep(1.2)
            if body.get("code") == 0:
                rows = (body.get("data") or {}).get("list") or []
                break
        if not rows:
            return
        for row in rows:
            profile = str(row.get("user_id") or "")
            ADS_NAMES[profile] = str(row.get("name") or "").strip() or "No. " + str(row.get("serial_number") or profile)
            missing.discard(profile)


def capital_post(path: str, key: str, **extra) -> dict:
    request = urllib.request.Request(
        API + path,
        data=json.dumps({"licensekey": key, **extra}).encode(),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "License-Key": key,
            "Origin": "https://capitalbot.ai",
            "Referer": "https://capitalbot.ai/",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode() or "{}")


def license_info(key: str) -> dict:
    """Status, plan, expiry and credits. Free to ask. The same key is asked once every 5 minutes."""
    if not key:
        return {}
    cached = LICENSES.get(key)
    if cached and time.time() - cached[0] < 300:
        return cached[1]
    try:
        row = capital_post("/api/user/license-info", key).get("license")
    except urllib.error.HTTPError as exc:
        if exc.code not in (400, 401, 403, 404):
            return {"error": "Capital AI did not answer."}
        row = None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return {"error": "Capital AI did not answer."}
    if not isinstance(row, dict) or not row.get("id"):
        info = {"error": "Capital AI does not know this key.", "unknown": True}
    else:
        info = {
            "status": str(row.get("status") or ""),
            "plan": str(row.get("subscription_tier") or ""),
            "expires": row.get("expiration") if isinstance(row.get("expiration"), (int, float)) else None,
            "credits": row.get("credits_v2"),
        }
    LICENSES[key] = (time.time(), info)
    return info


def load_catalog() -> dict:
    """Model and preset names on the saved key."""
    key = saved_key()
    if key and CATALOG["key"] != key:
        try:
            body = capital_post("/getModelsAndPresets", key, includeArchived=False)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return CATALOG
        data = body.get("data") or body
        for kind in ("models", "presets"):
            names = {str(row.get("name") or "").strip() for row in data.get(kind) or [] if isinstance(row, dict) and not row.get("archived")}
            CATALOG[kind] = sorted(names - {""}, key=str.lower)
        CATALOG["key"] = key
    return CATALOG


class Browser:
    """One debugger connection to an open browser."""

    def __init__(self, endpoint: str):
        self.cdp = cdp.Connection(cdp.browser_url(endpoint))
        self.opened: list[str] = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        for target in self.opened:
            try:
                self.cdp.call("Target.closeTarget", {"targetId": target})
            except Exception:
                pass
        self.cdp.close()

    def targets(self) -> list[dict]:
        return self.cdp.call("Target.getTargets").get("targetInfos") or []

    def snapchat(self) -> dict | None:
        rows = [row for row in self.targets() if row.get("type") == "page" and is_snapchat(row.get("url"))]
        return next((row for row in rows if "/web" in row["url"] or "//web." in row["url"]), rows[0] if rows else None)

    def run(self, target_id: str, script: str, timeout: float = 20):
        session = self.cdp.call("Target.attachToTarget", {"targetId": target_id, "flatten": True}).get("sessionId")
        try:
            return cdp.value(self.cdp.call("Runtime.evaluate", {
                "expression": script, "awaitPromise": True, "returnByValue": True,
            }, session_id=session, timeout=timeout))
        finally:
            try:
                self.cdp.call("Target.detachFromTarget", {"sessionId": session})
            except Exception:
                pass

    def extension_tab(self, path: str) -> str:
        """A background tab inside the extension. It closes again when this connection ends."""
        made = self.cdp.call("Target.createTarget", {"url": f"chrome-extension://{EXTENSION_ID}/{path}", "background": True})
        self.opened.append(str(made.get("targetId") or ""))
        return self.opened[-1]

    def in_tab(self, path: str, script: str, timeout: float) -> dict:
        tab = self.extension_tab(path)
        for _ in range(25):
            ready = self.run(tab, "location.protocol === 'chrome-extension:' && document.readyState === 'complete' ? 'ok' : location.protocol")
            if ready == "ok":
                return self.run(tab, script, timeout) or {}
            if ready == "chrome-error:":
                break
            time.sleep(0.2)
        return {"ok": False, "missing": True}

    def read(self) -> dict:
        for row in self.targets():
            if row.get("type") == "service_worker" and str(row.get("url")).startswith(f"chrome-extension://{EXTENSION_ID}/"):
                try:
                    return self.run(row["targetId"], READ_JS) or {}
                except Exception:
                    break
        # The extension is asleep. This page runs none of its code.
        return self.in_tab("manifest.json", READ_JS, 20)

    def popup(self, **job) -> dict:
        return self.in_tab("popup/popup.html", POPUP_JS + "(" + json.dumps(job) + ")", 90)


def read_browser(item: dict) -> dict:
    row = {
        "id": item["id"],
        "browser": item["browser"],
        "name": ADS_NAMES.get(item["profile"], item["profile"]) if item["browser"] == "AdsPower" else item["profile"],
        "profile": item["profile"],
        "snapchat": "",
        "state": "error",
        "key": "",
        "license": {},
        "account": "",
        "model": "",
        "preset": "",
        "detail": "",
    }
    with LOCK:
        ITEMS[row["id"]] = item
        ENDPOINTS[row["id"]] = item["endpoint"]
        KEYS[row["id"]] = ""
    if not item["endpoint"]:
        waiting = item.get("status") == "warmup"
        row["state"] = "warmup" if waiting else "no_port"
        row["detail"] = "Linken is warming this one up. Scan again when it is done." if waiting else "Select it and press Reopen to connect."
        return row
    key = ""
    try:
        with Browser(item["endpoint"]) as browser:
            tab = browser.snapchat()
            row["snapchat"] = str(tab.get("url") or "").split("?")[0] if tab else ""
            found = browser.read()
        if not found.get("ok"):
            row["state"] = "no_extension"
        else:
            key = str(found.get("key") or "").strip()
            row["state"] = "has_key" if key else "no_key"
            row["key"] = tail(key)
    except Exception as exc:
        row["detail"] = "Could not read this browser. " + str(exc)[:120]
    with LOCK:
        KEYS[row["id"]] = key
    row["license"] = license_info(key)
    row["same_key"] = bool(key) and key == saved_key()
    return row


def scan() -> None:
    set_state(busy="Looking for open browsers…", note="")
    try:
        found, manager_ok, linken = browsers.discover(ADSPOWER)
        set_state(linken=linken)
        ads = [item["profile"] for item in found if item["browser"] == "AdsPower"]
        if any(profile not in ADS_NAMES for profile in ads):
            set_state(busy="Getting AdsPower names…")
            fill_ads_names(ads)
        ids = {item["id"] for item in found}
        # Browsers already on the page stay there while they are read again.
        rows = {row["id"]: row for row in STATE["rows"] if row["id"] in ids}
        listed = lambda: sorted(rows.values(), key=lambda one: one["name"].lower())
        done = 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            for row in pool.map(read_browser, found):
                rows[row["id"]] = row
                done += 1
                set_state(busy=f"Reading browsers… {done}/{len(found)}", rows=listed())
        set_state(rows=listed(), manager_ok=manager_ok, scanned_at=int(time.time()))
    except Exception as exc:
        set_state(note="Scan failed. " + str(exc)[:160])
    finally:
        set_state(busy="")


def login(row_id: str, reload_tab: bool) -> dict:
    key = saved_key()
    with Browser(ENDPOINTS[row_id]) as browser:
        done = browser.popup(key=key)
        if done.get("missing"):
            return {"state": "no_extension", "result": "Capital AI is not installed here."}
        if not done.get("ok"):
            return {"result": str(done.get("error") or "The login failed.")}
        current = str(browser.read().get("key") or "")
        with LOCK:
            KEYS[row_id] = current
        change = {"state": "has_key", "key": tail(current), "license": license_info(current), "same_key": current == key}
        if not done.get("added"):
            return {**change, "result": "Skipped. It already has a key."}
        tab = browser.snapchat() if reload_tab else None
        if tab:
            browser.run(tab["targetId"], "location.reload()")
        return {**change, "result": "Key added.", "good": True}


def settings(row_id: str, model: str, preset: str) -> dict:
    """Set the model and preset, then open the popup again to see what was really saved. Blank means leave it."""
    with Browser(ENDPOINTS[row_id]) as browser:
        if model or preset:
            done = browser.popup(model=model, preset=preset)
            if not done.get("ok"):
                return {"result": str(done.get("error") or "Nothing was changed.")}
            if done.get("loggedOut"):
                return {"result": "Capital AI is logged out here."}
        now = browser.popup()
        if not now.get("ok"):
            return {"result": str(now.get("error") or "Could not open Capital AI.")}
        if now.get("loggedOut"):
            return {"result": "Capital AI is logged out here."}
    change = {name: str(now.get(name) or "") for name in ("account", "model", "preset")}
    if not (model or preset):
        return {**change, "result": "", "good": True}
    saved = (not model or change["model"] == model) and (not preset or change["preset"] == preset)
    return {**change, "result": "Saved." if saved else "Capital AI did not keep the change.", "good": saved}


def reopen(row_id: str) -> dict:
    item = ITEMS[row_id]
    address = browsers.reopen(item["uuid"], item["api_port"])
    time.sleep(4)  # Let its tabs load first.
    row = read_browser({**item, "endpoint": address})
    return {**row, "result": "Reopened." if row["snapchat"] else "Reopened. Open Snapchat here, then scan again.", "good": True}


def reopen_many(ids: list[str]) -> None:
    """One at a time, and stop at the first problem so the other browsers stay open."""
    good = 0
    try:
        for number, row_id in enumerate(ids, 1):
            set_state(busy=f"Reopening Linken browsers… {number}/{len(ids)}")
            try:
                change = reopen(row_id)
            except Exception as exc:
                change = {"result": str(exc)[:160]}
            fine = change.pop("good", False)
            good += fine
            with LOCK:
                for row in STATE["rows"]:
                    if row["id"] == row_id:
                        row.update(change)
            if not fine:
                break
        left = len(ids) - number
        set_state(note=f"Reopened {good} of {len(ids)}." + (f" Stopped at a problem, so {left} stayed open as they were." if not fine and left else ""))
    finally:
        set_state(busy="")


def run_many(title: str, ids: list[str], work, *args) -> None:
    good = done = 0

    def one(row_id: str) -> tuple[str, dict]:
        try:
            return row_id, work(row_id, *args)
        except Exception as exc:
            return row_id, {"result": "Failed. " + str(exc)[:120]}

    try:
        set_state(busy=f"{title}… 0/{len(ids)}")
        with ThreadPoolExecutor(max_workers=3) as pool:
            for row_id, change in pool.map(one, ids):
                done += 1
                good += bool(change.pop("good", False))
                with LOCK:
                    for row in STATE["rows"]:
                        if row["id"] == row_id:
                            row.update(change)
                set_state(busy=f"{title}… {done}/{len(ids)}")
        set_state(note=f"{title}: {good} of {len(ids)} done.")
    finally:
        set_state(busy="")


def start_job(work, *args) -> bool:
    with LOCK:
        if STATE["busy"]:
            return False
        STATE["busy"] = "Starting…"
        STATE["note"] = ""
    threading.Thread(target=work, args=args, daemon=True).start()
    return True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def reply(self, code: int, body, kind: str = "application/json") -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
        except OSError:
            return

    def local(self) -> bool:
        return self.headers.get("Host") in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}

    def do_GET(self):
        if not self.local():
            return self.reply(403, {"error": "Open this page on this PC."})
        if self.path == "/api/state":
            with LOCK:
                state = json.loads(json.dumps(STATE))
            return self.reply(200, {**state, "saved_key": tail(saved_key()), "models": CATALOG["models"], "presets": CATALOG["presets"]})
        if self.path == "/":
            return self.reply(200, (ROOT / "page.html").read_bytes(), "text/html; charset=utf-8")
        return self.reply(404, {"error": "Not found."})

    def do_POST(self):
        # Other websites cannot send this header, so they cannot press these buttons.
        if not self.local() or self.headers.get("X-Capital-Helper") != "1":
            return self.reply(403, {"error": "Open this page on this PC."})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return self.reply(400, {"error": "Bad request."})
        busy = {"error": "Wait for the current step to finish."}
        if self.path == "/api/scan":
            return self.reply(200, {"ok": True}) if start_job(scan) else self.reply(409, busy)
        if self.path == "/api/key":
            key = str(body.get("key") or "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,120}", key):
                return self.reply(422, {"error": "That does not look like a Capital AI key."})
            LICENSES.pop(key, None)
            info = license_info(key)
            if info.get("error"):
                return self.reply(422, {"error": info["error"] + " The key was not saved."})
            KEY_PATH.write_text(key + "\n", encoding="utf-8")
            load_catalog()
            with LOCK:
                for row in STATE["rows"]:
                    row["same_key"] = KEYS.get(row["id"]) == key
            return self.reply(200, {"ok": True, "license": info})
        if self.path == "/api/linken-port":
            port = str(body.get("port") or "").strip()
            if not port.isdigit() or not 1 <= int(port) <= 65535:
                return self.reply(422, {"error": "Type the Api port number from Linken's settings."})
            browsers.PORT_PATH.write_text(port, encoding="utf-8")
            return self.reply(200, {"ok": True}) if start_job(scan) else self.reply(409, busy)
        if self.path == "/api/reopen":
            with LOCK:
                fits = {row["id"] for row in STATE["rows"] if row["state"] == "no_port"}
            ids = [row_id for row_id in dict.fromkeys(map(str, body.get("ids") or [])) if row_id in fits]
            if not ids:
                return self.reply(422, {"error": "None of the selected browsers needs reopening."})
            return self.reply(200, {"ok": True}) if start_job(reopen_many, ids) else self.reply(409, busy)
        if self.path in {"/api/add", "/api/settings"}:
            adding = self.path == "/api/add"
            with LOCK:
                fits = {row["id"] for row in STATE["rows"] if row["state"] == ("no_key" if adding else "has_key") and (adding or row["snapchat"])}
            ids = [row_id for row_id in dict.fromkeys(map(str, body.get("ids") or [])) if row_id in fits]
            if not ids:
                return self.reply(422, {"error": "None of the selected browsers fits this button."})
            if adding:
                if not saved_key():
                    return self.reply(422, {"error": "Save your Capital AI key first."})
                started = start_job(run_many, "Adding the key", ids, login, bool(body.get("reload")))
            else:
                model, preset = str(body.get("model") or "").strip(), str(body.get("preset") or "").strip()
                started = start_job(run_many, "Setting model and preset" if model or preset else "Checking model and preset", ids, settings, model, preset)
            return self.reply(200, {"ok": True}) if started else self.reply(409, busy)
        return self.reply(404, {"error": "Not found."})


def already_running() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/state", timeout=2) as response:
            return response.status == 200
    except (urllib.error.URLError, OSError):
        return False


def main() -> None:
    if already_running():
        print("The Capital AI helper is already open. Showing its page.")
        webbrowser.open(f"http://127.0.0.1:{PORT}")
        return
    if OLD_KEY_PATH.exists() and not KEY_PATH.exists():
        OLD_KEY_PATH.replace(KEY_PATH)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Capital AI helper on http://127.0.0.1:{PORT}")
    print("Keep this window open while you use it.")
    start_job(scan)
    threading.Thread(target=load_catalog, daemon=True).start()
    threading.Timer(1, webbrowser.open, [f"http://127.0.0.1:{PORT}"]).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
