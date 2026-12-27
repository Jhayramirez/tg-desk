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
import notes
import reveal

ROOT = Path(__file__).resolve().parent
KEY_PATH = ROOT / "capital_key.txt"
# Where the first version of this helper kept the key.
OLD_KEY_PATH = ROOT.parent / "capital_key.txt"
ADSPOWER = "http://local.adspower.net:50325"
PORT = 8770
API = "https://api.capitalbot.ai"
# The usual ID, from the "key" in the extension's manifest. A browser can install it under another one.
EXTENSION_ID = "iifpommohcogpkehkhgfhklbglfnjdgk"

LOCK = threading.Lock()
STATE: dict = {"rows": [], "busy": "", "note": "", "manager_ok": True, "linken": {"ok": True}, "notes": "", "scanned_at": 0}
ENDPOINTS: dict[str, str] = {}
ITEMS: dict[str, dict] = {}
KEYS: dict[str, str] = {}
# Browser address -> (extension ID, popup page). A browser gets a new address each time it starts.
EXTENSIONS: dict[str, tuple[str, str]] = {}
ADS_NAMES: dict[str, str] = {}
LICENSES: dict[str, tuple[float, dict]] = {}
CANCEL = threading.Event()
CATALOG: dict = {"key": "", "models": [], "presets": []}

READ_JS = r"""
(async () => {
  if (!globalThis.chrome || !chrome.storage || !chrome.storage.local) return { ok: false };
  const data = await chrome.storage.local.get(['license_key']);
  return { ok: true, key: String(data.license_key || ''), version: chrome.runtime.getManifest().version };
})()
"""

# Is this extension Capital AI, whatever its ID is?
WHO_JS = r"""
(() => {
  if (!globalThis.chrome || !chrome.runtime || !chrome.runtime.getManifest) return null;
  const about = chrome.runtime.getManifest();
  const popup = String((about.action || about.browser_action || {}).default_popup || 'popup/popup.html');
  return { ours: /capital\s*-?\s*(ai|bot)/i.test(about.name) || JSON.stringify(about).includes('capitalbot.ai'), name: about.name, popup: popup.replace(/^\//, '') };
})()
"""

# Runs on the browser's own extensions page.
LIST_JS = r"""
(async () => {
  if (!globalThis.chrome || !chrome.developerPrivate) return null;
  const rows = await chrome.developerPrivate.getExtensionsInfo({ includeDisabled: true, includeTerminated: true });
  return rows.map((row) => ({ id: row.id, name: row.name, on: row.state === 'ENABLED' }));
})()
"""

# Capital AI only sees the account of the Snapchat tab that is in front in its window. This switches to that
# tab without bringing the window up. Given a tab number, it goes back to that tab instead.
FRONT_JS = r"""
(async (back) => {
  if (!globalThis.chrome || !chrome.tabs) return {};
  if (back) { try { await chrome.tabs.update(back, { active: true }); } catch (e) {} return {}; }
  const tabs = (await chrome.tabs.query({})).filter((tab) => /^https?:\/\/([a-z0-9-]+\.)*snapchat\.com(\/|$)/i.test(tab.url || ''));
  const chat = tabs.filter((tab) => /\/web|\/\/web\./.test(tab.url));
  const best = chat.find((tab) => tab.active) || chat[0] || tabs.find((tab) => tab.active) || tabs[0];
  if (!best) return {};
  let before = 0;
  if (!best.active) {
    const [front] = await chrome.tabs.query({ active: true, windowId: best.windowId });
    before = front ? front.id : 0;
    await chrome.tabs.update(best.id, { active: true });
  }
  // A sleeping tab loads again when it is shown.
  for (const end = Date.now() + 15000; Date.now() < end; await new Promise((resolve) => setTimeout(resolve, 300))) {
    if ((await chrome.tabs.get(best.id)).status === 'complete') break;
  }
  if (before || best.discarded) await new Promise((resolve) => setTimeout(resolve, 2000));
  return { before };
})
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
  await until(() => $('account').value.trim() && document.querySelector('#' + box.preset + ' .options li'), job.press === 'stop' ? 4000 : 15000);
  const account = $('account').value.trim();
  // Before anything is picked, the dropdowns show their own names.
  const chosen = (kind) => (/^(select |choose |setting )?(a )?(model|preset)s?$/i.test(label(kind)) ? '' : label(kind));
  // One button starts and stops. Its text says what a press would do.
  const button = $('swipeBtn');
  const running = () => { const says = button ? button.textContent.trim() : ''; return /^(stop|pause)/i.test(says) ? 'yes' : /^(start|resume)/i.test(says) ? 'no' : ''; };
  const result = () => ({ ok: true, account, model: chosen('model'), preset: chosen('preset'), running: running() });
  if (job.press) {
    await sleep(1500);
    if (!running()) return problem('The Start button in Capital AI was not recognised, so it was not pressed.');
    if (job.press === 'start') {
      const missing = [['Account', account], ['Model', chosen('model')], ['Preset', chosen('preset')]].filter((one) => !one[1]).map((one) => one[0]);
      if (missing.length) return { ...result(), ok: false, error: 'Not started. Not set yet: ' + missing.join(', ') + '.' };
    }
    const want = job.press === 'start' ? 'yes' : 'no';
    if (running() === want) return { ...result(), already: true };
    if (button.disabled) return problem('The button in Capital AI is turned off right now.');
    window.close = () => {};
    button.click();
    await until(() => running() === want, 10000);
    await sleep(1500);
    return said.length && running() !== want ? problem('Capital AI did not ' + job.press + '.') : result();
  }
  if (!job.model && !job.preset) { await sleep(1500); return result(); }
  if (!account) return problem('Capital AI does not see a Snapchat account.');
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
        self.address = cdp.browser_url(endpoint)
        self.cdp = cdp.Connection(self.address)
        # Why Capital AI was not found, in plain words.
        self.why = ""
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

    def open_tab(self, url: str) -> str:
        """A background tab. It closes again when this connection ends."""
        extra = {}
        try:
            # Some browsers keep their tabs in a separate context, and the extension lives there too.
            separate = self.cdp.call("Target.getBrowserContexts").get("browserContextIds") or []
            home = (self.snapchat() or {}).get("browserContextId")
            if home in separate:
                extra = {"browserContextId": home}
        except RuntimeError:
            pass
        made = self.cdp.call("Target.createTarget", {"url": url, "background": True, **extra})
        self.opened.append(str(made.get("targetId") or ""))
        return self.opened[-1]

    def in_page(self, url: str, script: str, timeout: float = 20):
        """Run a script in a new background tab. None when the browser does not open that page."""
        tab = self.open_tab(url)
        scheme = url.split("//")[0]
        end = time.time() + 20
        while time.time() < end:
            try:
                ready = self.run(tab, "document.readyState === 'complete' ? location.protocol : ''")
            except RuntimeError:
                ready = ""  # The page is still changing.
            if ready == scheme:
                return self.run(tab, script, timeout)
            if ready == "chrome-error:":
                return None
            time.sleep(0.2)
        raise RuntimeError("It is too slow right now. Scan again.")

    def try_id(self, found_id: str) -> tuple[str, str] | None:
        about = self.in_page(f"chrome-extension://{found_id}/manifest.json", WHO_JS)
        return (found_id, about["popup"]) if about and about.get("ours") else None

    def find_extension(self) -> tuple[str, str] | None:
        # 1. Extensions that are awake.
        for row in self.targets():
            match = re.match(r"chrome-extension://([a-z]{32})/", str(row.get("url")))
            if match and row.get("type") in {"service_worker", "background_page"}:
                try:
                    about = self.run(row["targetId"], WHO_JS, 5)
                except Exception:
                    continue
                if about and about.get("ours"):
                    return match.group(1), about["popup"]
        # 2. The usual ID.
        found = self.try_id(EXTENSION_ID)
        if found:
            return found
        # 3. The browser's own list of extensions.
        try:
            rows = self.in_page("chrome://extensions/", LIST_JS)
        except RuntimeError:
            rows = None
        if rows is None:
            self.why = "This browser does not show its extension list."
        else:
            named = [row for row in rows if re.search(r"capital", row["name"], re.I)]
            for row in named:
                found = self.try_id(row["id"]) if row["on"] else None
                if found:
                    return found
            if any(not row["on"] for row in named):
                self.why = "Capital AI is there but turned off. Turn it on in this browser's extensions page."
            elif named:
                self.why = "Capital AI is there, but this browser blocks its page."
            else:
                self.why = "Extensions seen here: " + (", ".join(row["name"][:30] for row in rows[:8]) or "none") + "."
        # 4. The mark an extension leaves on an open Snapchat page.
        tab = self.snapchat()
        for found_id in self.cdp.page_extensions(tab["targetId"]) if tab else []:
            found = self.try_id(found_id)
            if found:
                return found
        return None

    def extension(self) -> tuple[str, str] | None:
        if self.address not in EXTENSIONS:
            found = self.find_extension()
            if not found:
                return None
            EXTENSIONS[self.address] = found
        return EXTENSIONS[self.address]

    def read(self) -> dict:
        found = self.extension()
        if not found:
            return {"ok": False, "missing": True}
        for row in self.targets():
            if row.get("type") == "service_worker" and str(row.get("url")).startswith(f"chrome-extension://{found[0]}/"):
                try:
                    return self.run(row["targetId"], READ_JS) or {}
                except Exception:
                    break
        # The extension is asleep. This page runs none of its code.
        return self.in_page(f"chrome-extension://{found[0]}/manifest.json", READ_JS) or {"ok": False}

    def in_extension(self, script: str):
        found = self.extension()
        return self.in_page(f"chrome-extension://{found[0]}/manifest.json", script, 25) if found else None

    def no_account(self) -> str:
        """Why Capital AI has no account to show, as far as the open tab tells."""
        tab = self.snapchat()
        if not tab:
            return "No account: Snapchat is not open here."
        if "/web" not in tab["url"] and "//web." not in tab["url"]:
            return "No account: Snapchat is logged out or not on its chat page. Press Reveal to check."
        return "No account: Capital AI is not working on this Snapchat page yet. Press Reveal, reload Snapchat, then Check current."

    def popup(self, **job) -> dict:
        found = self.extension()
        if not found:
            return {"ok": False, "missing": True}
        done = self.in_page(f"chrome-extension://{found[0]}/{found[1]}", POPUP_JS + "(" + json.dumps(job) + ")", 90)
        return done or {"ok": False, "error": "This browser did not open the Capital AI popup."}


def read_browser(item: dict) -> dict:
    row = {
        "id": item["id"],
        "browser": item["browser"],
        "name": ADS_NAMES.get(item["profile"], item["profile"]) if item["browser"] == "AdsPower" else item["profile"],
        "profile": item["profile"],
        "no_name": item.get("no_name", ""),
        "snapchat": "",
        "state": "error",
        "key": "",
        "license": {},
        "account": "",
        "model": "",
        "preset": "",
        "running": "",
        "detail": "",
    }
    with LOCK:
        ITEMS[row["id"]] = item
        ENDPOINTS[row["id"]] = item["endpoint"]
        KEYS[row["id"]] = ""
    if not item["endpoint"] and not item.get("uuid"):
        row["detail"] = "Open, but there is no way to connect to it."
        return row
    if not item["endpoint"]:
        waiting = item.get("status") == "warmup"
        row["state"] = "warmup" if waiting else "no_port"
        row["detail"] = "Linken is warming this one up. Scan again when it is done." if waiting else "Select it and press Reopen to connect."
        return row
    key = ""
    was = next((one for one in STATE["rows"] if one["id"] == row["id"]), {})
    try:
        with Browser(item["endpoint"]) as browser:
            tab = browser.snapchat()
            row["snapchat"] = str(tab.get("url") or "").split("?")[0] if tab else ""
            found = browser.read()
        if found.get("missing"):
            row["state"] = "no_extension"
            row["detail"] = browser.why
        elif not found.get("ok"):
            row["detail"] = "Capital AI is there, but its saved key could not be read. Scan again."
        else:
            key = str(found.get("key") or "").strip()
            row["state"] = "has_key" if key else "no_key"
            row["key"] = tail(key)
            # Only the popup knows the account, so keep the one it gave last time.
            if key and tail(key) == was.get("key"):
                row["account"] = was.get("account") or ""
    except Exception as exc:
        row["detail"] = "Could not read this browser. " + str(exc)[:120]
    with LOCK:
        KEYS[row["id"]] = key
    row["license"] = license_info(key)
    row["same_key"] = bool(key) and key == saved_key()
    return row


def scan() -> None:
    """List the open browsers, then read the account, model, preset and Start/Stop state of those that are ready."""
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
        ready = [row["id"] for row in listed() if row["state"] == "has_key" and row["snapchat"]]
        if ready:
            run_many("Reading account, model, preset and bot", ready, settings, "", "")
    except Exception as exc:
        set_state(note="Scan failed. " + str(exc)[:160])
    finally:
        set_state(busy="")


def login(row_id: str, reload_tab: bool) -> dict:
    key = saved_key()
    with Browser(ENDPOINTS[row_id]) as browser:
        done = browser.popup(key=key)
        if done.get("missing"):
            return {"state": "no_extension", "result": "Capital AI was not found here."}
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
    with Browser(ENDPOINTS[row_id]) as browser:
        try:
            before = (browser.in_extension(FRONT_JS + "(0)") or {}).get("before")
        except RuntimeError:
            before = 0  # Capital AI can still work without this step.
        try:
            change = use_popup(browser, model, preset)
            if "account" in change and not change["account"] or "does not see a Snapchat account" in change["result"]:
                change = {**change, "result": browser.no_account(), "good": False}
                change.pop("account", None)  # Keep the one from last time on the card.
            return change
        finally:
            if before:
                browser.in_extension(FRONT_JS + f"({int(before)})")


def use_popup(browser: Browser, model: str, preset: str) -> dict:
    """Set the model and preset, then open the popup again to see what was really saved. Blank means leave it."""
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
    change = {name: str(now.get(name) or "") for name in ("account", "model", "preset", "running")}
    if not (model or preset):
        return {**change, "result": "", "good": True}
    saved = (not model or change["model"] == model) and (not preset or change["preset"] == preset)
    return {**change, "result": "Saved." if saved else "Capital AI did not keep the change.", "good": saved}


def press(row_id: str, what: str) -> dict:
    """Start or stop Capital AI. Start needs an account, a model and a preset. It never presses a button that would do the opposite."""
    word = "Started." if what == "start" else "Stopped."
    with Browser(ENDPOINTS[row_id]) as browser:
        try:
            # After a start, Snapchat stays the front tab, as when it is started by hand.
            before = (browser.in_extension(FRONT_JS + "(0)") or {}).get("before")
        except RuntimeError:
            before = 0
        try:
            try:
                done = browser.popup(press=what)
            except RuntimeError:
                done = {"ok": True}  # The popup may close itself on a press. The look below tells what happened.
            seen = {name: str(done[name] or "") for name in ("account", "model", "preset", "running") if done.get(name) or name != "account" and name in done}
            if done.get("missing") or done.get("loggedOut"):
                return {"result": "Capital AI is logged out here." if done.get("loggedOut") else "Capital AI was not found here."}
            if not done.get("ok"):
                error = str(done.get("error") or "Nothing was pressed.")
                return {**seen, "result": error + (" " + browser.no_account() if "Account" in error else "")}
            if done.get("already"):
                return {**seen, "result": "Already running." if what == "start" else "Already stopped.", "good": True}
            time.sleep(3)
            now = browser.popup(peek=True)
            running = str(now.get("running") or "")
            if running == ("yes" if what == "start" else "no"):
                return {**seen, "running": running, "result": word, "good": True}
            return {**seen, "running": running, "result": f"Pressed, but Capital AI does not show it as {word[:-1].lower()}. Press Reveal to check."}
        finally:
            if before and what == "stop":
                browser.in_extension(FRONT_JS + f"({int(before)})")


def show(row_id: str) -> str:
    """Bring this browser to the front. Gives back what went wrong, if anything."""
    item = ITEMS.get(row_id)
    if not item:
        return "This browser is not on the list anymore. Scan again."
    try:
        if ENDPOINTS.get(row_id):
            with Browser(ENDPOINTS[row_id]) as browser:
                reveal.reveal(browser)
        elif not item.get("pid") or not reveal.raise_window(item["pid"]):
            return f"{item['profile']} is not connected yet, so it cannot be revealed. Reopen it first."
    except Exception as exc:
        return "Could not reveal it. " + str(exc)[:120]
    return ""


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


def move_notes(width: int, height: int, only_one: bool) -> None:
    set_state(busy="Looking for Linken notes…", notes="")
    try:
        pids = [int(row["pid"]) for row in browsers.processes() if browsers.is_window(row) and row.get("pid")]
        said = notes.words(notes.move_all(pids, width, height, only_one, lambda text: set_state(busy=text)))
    except Exception as exc:
        said = "The notes were not moved. " + str(exc)[:160]
    set_state(notes=said, busy="")


def run_many(title: str, ids: list[str], work, *args) -> None:
    good = done = 0

    CANCEL.clear()

    def one(row_id: str) -> tuple[str, dict]:
        if CANCEL.is_set():
            return row_id, {"result": "Cancelled before this one."}
        try:
            return row_id, work(row_id, *args)
        except Exception as exc:
            return row_id, {"result": "Failed. " + str(exc)[:120]}

    try:
        set_state(busy=f"{title}… 0/{len(ids)}", can_cancel=True)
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
        set_state(busy="", can_cancel=False)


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
        if self.path == "/api/notes":
            try:
                width, height = int(body.get("width")), int(body.get("height"))
            except (TypeError, ValueError):
                width = height = 0
            if not 150 <= width <= 900 or not 100 <= height <= 1500:
                return self.reply(422, {"error": "Use a width of 150 to 900 and a height of 100 to 1500."})
            return self.reply(200, {"ok": True}) if start_job(move_notes, width, height, body.get("one") is True) else self.reply(409, busy)
        if self.path == "/api/reveal":
            error = show(str(body.get("id") or ""))
            return self.reply(422, {"error": error}) if error else self.reply(200, {"ok": True})
        if self.path == "/api/reopen":
            with LOCK:
                fits = {row["id"] for row in STATE["rows"] if row["state"] == "no_port"}
            ids = [row_id for row_id in dict.fromkeys(map(str, body.get("ids") or [])) if row_id in fits]
            if not ids:
                return self.reply(422, {"error": "None of the selected browsers needs reopening."})
            return self.reply(200, {"ok": True}) if start_job(reopen_many, ids) else self.reply(409, busy)
        if self.path == "/api/cancel":
            CANCEL.set()
            return self.reply(200, {"ok": True})
        if self.path == "/api/press":
            what = body.get("what")
            if what not in ("start", "stop"):
                return self.reply(400, {"error": "Bad request."})
            with LOCK:
                fits = {row["id"] for row in STATE["rows"] if row["state"] == "has_key" and row["snapchat"]}
            ids = [row_id for row_id in dict.fromkeys(map(str, body.get("ids") or [])) if row_id in fits]
            if not ids:
                return self.reply(422, {"error": "Select browsers that are logged in and have Snapchat open."})
            started = start_job(run_many, "Starting Capital AI" if what == "start" else "Stopping Capital AI", ids, press, what)
            return self.reply(200, {"ok": True}) if started else self.reply(409, busy)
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
                started = start_job(run_many, "Setting model and preset" if model or preset else "Reading account, model, preset and bot", ids, settings, model, preset)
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
