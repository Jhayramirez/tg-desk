"""Read the logged-in Telegram Web account from an open browser, and send an opener."""

from __future__ import annotations

from playwright.sync_api import sync_playwright

READ_JS = """
async () => {
  const text = (document.body && document.body.innerText || '').toLowerCase();
  const frozen = text.includes('account is frozen') || text.includes('your account was frozen') || text.includes('frozen account');
  const banned = text.includes('phone number is banned') || text.includes('account is banned') || text.includes('this account is banned');
  const loggedOut = !!document.querySelector('input[type="tel"], .input-field-input') && (text.includes('log in') || text.includes('sign in') || text.includes('your phone'));

  const parse = (raw) => {
    try { return JSON.parse(raw); } catch (e) { return null; }
  };

  let userId = '';
  try {
    const auth = parse(localStorage.getItem('user_auth') || '');
    if (auth && auth.id) userId = String(auth.id);
    const current = parse(localStorage.getItem('current_account') || '1') || 1;
    const account = parse(localStorage.getItem('account' + current) || '');
    if (!userId && account && account.userId) userId = String(account.userId);
  } catch (e) {}

  const readStore = (db, store) => new Promise((resolve) => {
    try {
      if (!db.objectStoreNames.contains(store)) { resolve([]); return; }
      const tx = db.transaction(store, 'readonly');
      const req = tx.objectStore(store).getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => resolve([]);
    } catch (e) { resolve([]); }
  });

  const openDb = (name) => new Promise((resolve) => {
    try {
      const req = indexedDB.open(name);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
    } catch (e) { resolve(null); }
  });

  let profile = null;
  try {
    const dbs = indexedDB.databases ? await indexedDB.databases() : [];
    for (const info of dbs) {
      const name = info && info.name || '';
      if (!/^tweb/i.test(name) && name !== 'tt-data') continue;
      const db = await openDb(name);
      if (!db) continue;
      for (const store of Array.from(db.objectStoreNames)) {
        if (!/user/i.test(store)) continue;
        const rows = await readStore(db, store);
        for (const row of rows) {
          const user = row && (row.user || row);
          if (!user || typeof user !== 'object') continue;
          const id = String(user.id || user.user_id || '');
          const self = !!(user.pFlags && user.pFlags.self) || (userId && id === userId);
          if (self) { profile = user; break; }
        }
        if (profile) break;
      }
      db.close();
      if (profile) break;
    }
  } catch (e) {}

  let username = (profile && profile.username) || '';
  let first = (profile && (profile.first_name || profile.firstName)) || '';
  let last = (profile && (profile.last_name || profile.lastName)) || '';
  let phone = (profile && profile.phone) || '';
  if (profile && profile.id) userId = String(profile.id);

  if (!username) {
    try {
      for (let i = 0; i < localStorage.length; i++) {
        const value = localStorage.getItem(localStorage.key(i)) || '';
        const match = value.match(/"username"\\s*:\\s*"([A-Za-z0-9_]{4,32})"/);
        if (match) { username = match[1]; break; }
      }
    } catch (e) {}
  }

  const avatar = document.querySelector('.btn-menu-toggle img, .sidebar-header img.avatar-photo, .avatar-photo, .profile-avatars img, #column-left img.avatar-photo, .chatlist-top img');
  let photo = '';
  if (avatar && avatar.src) {
    try {
      const canvas = document.createElement('canvas');
      const size = 160;
      canvas.width = size;
      canvas.height = size;
      canvas.getContext('2d').drawImage(avatar, 0, 0, size, size);
      photo = canvas.toDataURL('image/jpeg', 0.86);
    } catch (e) {
      photo = avatar.src.startsWith('data:') ? avatar.src : '';
    }
  }

  const name = (first + ' ' + last).trim();
  let status = 'ok';
  let detail = '';
  if (banned) { status = 'banned'; detail = 'Telegram says this account is banned.'; }
  else if (frozen) { status = 'frozen'; detail = 'Telegram says this account is frozen.'; }
  else if (loggedOut) { status = 'logged_out'; detail = 'Telegram is on the login screen.'; }
  else if (!username && !phone && !userId) { status = 'unknown'; detail = 'Telegram is open, but the account was not visible yet.'; }

  return {
    username,
    name,
    phone: String(phone || ''),
    user_id: userId,
    photo,
    status,
    detail,
    url: location.href,
  };
}
"""


def _telegram_page(browser):
    for context in browser.contexts:
        for page in context.pages:
            if "telegram.org" in (page.url or ""):
                return page
    return None


def inspect(endpoint: str) -> dict:
    with sync_playwright() as play:
        browser = play.chromium.connect_over_cdp(endpoint)
        page = _telegram_page(browser)
        if page is None:
            return {
                "username": "",
                "name": "",
                "phone": "",
                "user_id": "",
                "photo": "",
                "status": "no_telegram",
                "detail": "No Telegram tab in this browser.",
                "url": "",
            }
        return page.evaluate(READ_JS)


def send_opener(endpoint: str, username: str, messages: list[str]) -> None:
    with sync_playwright() as play:
        browser = play.chromium.connect_over_cdp(endpoint)
        page = _telegram_page(browser)
        if page is None:
            raise RuntimeError("No Telegram tab in this browser.")

        page.goto(f"https://web.telegram.org/k/#@{username}", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2500)
        body = (page.inner_text("body") or "").lower()
        if "no user" in body or "username not found" in body or "doesn't exist" in body:
            raise RuntimeError("Telegram has no user @" + username)

        box = page.locator('.input-message-input[contenteditable="true"], #editable-message-text, div[contenteditable="true"]').last
        box.wait_for(timeout=15000)
        for message in messages:
            box.click()
            box.fill(message)
            page.keyboard.press("Enter")
            page.wait_for_timeout(800)
