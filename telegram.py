"""Read the logged-in Telegram Web account from an open browser, and send an opener."""

from __future__ import annotations

import time

from playwright.sync_api import sync_playwright

PROFILE_CACHE: dict[str, tuple[float, dict]] = {}
PROFILE_CACHE_SECONDS = 90

READ_JS = r"""
async () => {
  const text = (document.body && document.body.innerText || '').toLowerCase();
  const frozen = text.includes('account is frozen') || text.includes('your account was frozen') || text.includes('frozen account');
  const banned = text.includes('phone number is banned') || text.includes('account is banned') || text.includes('this account is banned');
  const loggedOut = !!document.querySelector('input[type="tel"], .input-field-input') && (text.includes('log in') || text.includes('sign in') || text.includes('your phone'));

  const parse = (raw) => {
    try { return JSON.parse(raw); } catch (e) { return null; }
  };
  const timeout = (promise, ms) => Promise.race([
    Promise.resolve(promise),
    new Promise((resolve) => setTimeout(() => resolve(null), ms)),
  ]);
  const usernameOf = (user) => {
    if (!user || typeof user !== 'object') return '';
    if (user.username) return String(user.username).replace(/^@/, '');
    const names = Array.isArray(user.usernames) ? user.usernames : [];
    const active = names.find((row) => row && row.username && (!row.pFlags || row.pFlags.active !== false));
    return active && active.username ? String(active.username).replace(/^@/, '') : '';
  };
  const blobToData = (blob) => new Promise((resolve) => {
    try {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => resolve('');
      reader.readAsDataURL(blob);
    } catch (e) { resolve(''); }
  });
  const photoFromSrc = async (src) => {
    if (!src) return '';
    if (src.startsWith('data:')) return src;
    try {
      const blob = await timeout(fetch(src).then((res) => res.blob()), 2500);
      if (!blob) return '';
      const data = await blobToData(blob);
      return data.startsWith('data:image') ? data : '';
    } catch (e) { return ''; }
  };

  let userId = '';
  try {
    const auth = parse(localStorage.getItem('user_auth') || '');
    if (auth && auth.id) userId = String(auth.id);
    const current = parse(localStorage.getItem('current_account') || '1') || 1;
    const account = parse(localStorage.getItem('account' + current) || '');
    if (!userId && account && (account.userId || account.id)) userId = String(account.userId || account.id);
  } catch (e) {}

  let profile = null;
  let bio = '';
  const consider = (value, depth) => {
    if (!value || typeof value !== 'object' || depth > 5 || profile) return;
    if (Array.isArray(value)) {
      value.slice(0, 80).forEach((item) => consider(item, depth + 1));
      return;
    }
    const id = String(value.id || value.userId || value.user_id || '');
    const named = value.first_name || value.firstName || value.last_name || value.lastName || value.phone || value.username || (value.usernames && value.usernames.length);
    const self = !!(value.pFlags && value.pFlags.self) || value.isSelf === true || value.self === true || (userId && id === userId && named);
    if (self && named) {
      profile = value;
      if (!userId && id) userId = id;
      return;
    }
    if (value.user) consider(value.user, depth + 1);
    if (value.users) consider(value.users, depth + 1);
  };

  try {
    for (let i = 0; i < localStorage.length; i++) {
      consider(parse(localStorage.getItem(localStorage.key(i)) || ''), 0);
      if (profile) break;
    }
  } catch (e) {}

  const readStore = (db, store) => timeout(new Promise((resolve) => {
    try {
      if (!db.objectStoreNames.contains(store)) { resolve([]); return; }
      const tx = db.transaction(store, 'readonly');
      const req = tx.objectStore(store).getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => resolve([]);
    } catch (e) { resolve([]); }
  }), 2000).then((rows) => rows || []);
  const openDb = (name) => timeout(new Promise((resolve) => {
    try {
      const req = indexedDB.open(name);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => resolve(null);
      req.onblocked = () => resolve(null);
    } catch (e) { resolve(null); }
  }), 2000);

  try {
    const listed = indexedDB.databases ? await timeout(indexedDB.databases(), 2000) || [] : [];
    const names = listed.map((info) => info && info.name).filter(Boolean);
    if (!names.length) names.push('tweb', 'tweb-account-1', 'tt-data');
    for (const name of names) {
      const db = await openDb(name);
      if (!db) continue;
      const stores = Array.from(db.objectStoreNames);
      const preferred = stores.filter((store) => /user|account|session|auth|peer/i.test(store));
      const rest = stores.filter((store) => !preferred.includes(store) && !/message|dialog|history|file|blob|media/i.test(store));
      for (const store of preferred.concat(rest)) {
        const rows = await readStore(db, store);
        consider(rows, 0);
        if (profile) break;
      }
      db.close();
      if (profile) break;
    }
  } catch (e) {}

  try {
    const managers = window.rootScope && window.rootScope.managers;
    if (managers && managers.appUsersManager && managers.appUsersManager.getSelf) {
      const self = await timeout(managers.appUsersManager.getSelf(), 4000);
      if (self && typeof self === 'object') {
        profile = Object.assign({}, profile || {}, self);
        if (self.id) userId = String(self.id);
      }
    }
    if (managers && managers.appProfileManager && managers.appProfileManager.getProfile && userId) {
      const full = await timeout(managers.appProfileManager.getProfile(Number(userId) || userId), 5000);
      if (full && full.about) bio = String(full.about);
    }
    if (!bio && profile && profile.about) bio = String(profile.about);
  } catch (e) {}

  let username = usernameOf(profile);
  let first = (profile && (profile.first_name || profile.firstName)) || '';
  let last = (profile && (profile.last_name || profile.lastName)) || '';
  let phone = (profile && profile.phone) || '';
  if (profile && profile.id) userId = String(profile.id);

  let photo = '';
  const avatar = document.querySelector('.btn-menu-toggle img, .sidebar-header img.avatar-photo, .avatar-photo, #column-left .sidebar-header img, .chatlist-top img');
  if (avatar && avatar.src) {
    try {
      const canvas = document.createElement('canvas');
      canvas.width = 160;
      canvas.height = 160;
      canvas.getContext('2d').drawImage(avatar, 0, 0, 160, 160);
      photo = canvas.toDataURL('image/jpeg', 0.86);
    } catch (e) {
      photo = await photoFromSrc(avatar.src);
    }
  }
  if (!photo) {
    try {
      const managers = window.rootScope && window.rootScope.managers;
      const userPhoto = profile && profile.photo;
      if (managers && managers.appAvatarsManager && managers.appAvatarsManager.loadAvatar && userId && userPhoto && userPhoto._ !== 'userProfilePhotoEmpty') {
        const url = await timeout(managers.appAvatarsManager.loadAvatar(Number(userId) || userId, userPhoto, 'photo_small'), 4000);
        photo = await photoFromSrc(typeof url === 'string' ? url : '');
      }
    } catch (e) {}
  }

  const name = (first + ' ' + last).trim();
  let status = 'ok';
  let detail = '';
  if (banned) { status = 'banned'; detail = 'Telegram says this account is banned.'; }
  else if (frozen) { status = 'frozen'; detail = 'Telegram says this account is frozen.'; }
  else if (loggedOut) { status = 'logged_out'; detail = 'Telegram is on the login screen.'; }
  else if (!username && !phone && !userId && !name) { status = 'unknown'; detail = 'Telegram is open, but the account was not visible yet.'; }

  return {
    username,
    name,
    phone: String(phone || ''),
    user_id: userId,
    photo,
    bio,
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
    cached = PROFILE_CACHE.get(endpoint)
    if cached and time.time() - cached[0] < PROFILE_CACHE_SECONDS:
        profile = cached[1]
        if profile.get("name") and (profile.get("phone") or profile.get("user_id")):
            return dict(profile)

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
                "bio": "",
                "status": "no_telegram",
                "detail": "No Telegram tab in this browser.",
                "url": "",
            }

        try:
            data = page.evaluate(READ_JS) or {}
        except Exception as exc:
            data = {
                "username": "",
                "name": "",
                "phone": "",
                "user_id": "",
                "photo": "",
                "bio": "",
                "status": "unknown",
                "detail": str(exc)[:180],
                "url": page.url or "",
            }
        data["bio"] = data.get("bio") or ""

        PROFILE_CACHE[endpoint] = (time.time(), dict(data))
        return data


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
