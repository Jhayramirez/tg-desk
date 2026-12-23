"""Read the logged-in Telegram Web account from an open browser, and send an opener."""

from __future__ import annotations

import time

from playwright.sync_api import sync_playwright

PROFILE_CACHE: dict[str, tuple[float, dict]] = {}
PROFILE_CACHE_SECONDS = 90

READ_JS = r"""
async () => {
  const text = (document.body && document.body.innerText || '').toLowerCase();
  const frozen = text.includes('account is frozen') || text.includes('your account was frozen') || text.includes('frozen account') || text.includes('account has been frozen') || text.includes('freezed') || text.includes('account freeze');
  const banned = text.includes('phone number is banned') || text.includes('account is banned') || text.includes('this account is banned');
  let screenLocked = false;
  try {
    const flag = localStorage.getItem('tt-is-screen-locked');
    screenLocked = flag === '1' || flag === 'true';
  } catch (e) {}
  const locked = screenLocked || text.includes('account is locked') || text.includes('enter your passcode') || text.includes('enter passcode') || text.includes('session locked');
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
    const chosen = names.find((row) => row && row.username && (row.isActive === true || row.active === true))
      || names.find((row) => row && row.username && row.isActive !== false && row.active !== false)
      || names.find((row) => row && row.username);
    return chosen ? String(chosen.username).replace(/^@/, '') : '';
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
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i) || '';
      if (!/account|auth|me|self|session/i.test(key)) continue;
      const value = parse(localStorage.getItem(key) || '');
      const cand = value && typeof value === 'object' ? (value.userId || value.id || value.user_id || value.meId || value.selfId) : null;
      if (cand && /^\d+$/.test(String(cand))) { userId = String(cand); break; }
    }
  } catch (e) {}

  let bio = '';
  const candidates = new Map();
  let selfFlagId = '';
  const seen = new Set();
  let budget = 120000;
  const keyScore = (k) => {
    if (/message|dialog|history|sticker|emoji|draft|media|file|photo_/i.test(k)) return 2;
    if (/user|account|auth|self|profile|fullinfo/i.test(k)) return 0;
    return 1;
  };
  const isUserLike = (v, keyHint) => {
    if (!v || typeof v !== 'object') return false;
    const id = String(v.id || v.userId || v.user_id || (/^\d+$/.test(String(keyHint || '')) ? keyHint : ''));
    if (!/^\d+$/.test(id)) return false;
    return !!(v.first_name || v.firstName || v.last_name || v.lastName || v.name || v.phone || v.phoneNumber || v.username || (v.usernames && v.usernames.length) || v.about || v.bio);
  };
  const mergeInto = (target, src) => {
    for (const k of Object.keys(src)) {
      const val = src[k];
      if (val === undefined || val === null || val === '' || (Array.isArray(val) && !val.length)) continue;
      if (k === 'usernames' && Array.isArray(val)) {
        if (val.some((row) => row && row.username)) target.usernames = val;
        continue;
      }
      if (typeof val === 'object') { if (target[k] === undefined) target[k] = val; continue; }
      if (target[k] === undefined || target[k] === '') target[k] = val;
    }
    return target;
  };
  const consider = (value, depth, keyHint) => {
    if (!value || typeof value !== 'object' || depth > 7 || budget <= 0) return;
    if (seen.has(value)) return;
    seen.add(value);
    budget--;
    try {
      if (Array.isArray(value)) {
        const arr = value.length > 2000 ? value.slice(0, 2000) : value;
        for (const item of arr) {
          if (item && typeof item === 'object') consider(item, depth + 1, keyHint);
        }
        return;
      }
      if (value.currentUserId && /^\d+$/.test(String(value.currentUserId))) {
        userId = String(value.currentUserId);
      }
      if (value.users && typeof value.users === 'object' && value.users.byId && typeof value.users.byId === 'object') {
        const byId = value.users.byId;
        const fullById = (value.users.fullInfoById && typeof value.users.fullInfoById === 'object') ? value.users.fullInfoById : {};
        const targetId = userId || selfFlagId;
        if (targetId && byId[targetId]) {
          candidates.set(targetId, mergeInto(candidates.get(targetId) || {}, byId[targetId]));
        }
        if (targetId && fullById[targetId]) {
          candidates.set(targetId, mergeInto(candidates.get(targetId) || {}, fullById[targetId]));
        }
        for (const uid of Object.keys(byId)) {
          const u = byId[uid];
          if (u && typeof u === 'object' && (u.isSelf === true || u.self === true || (u.pFlags && u.pFlags.self))) {
            selfFlagId = String(u.id || uid);
            candidates.set(selfFlagId, mergeInto(candidates.get(selfFlagId) || {}, u));
            if (fullById[selfFlagId]) {
              candidates.set(selfFlagId, mergeInto(candidates.get(selfFlagId) || {}, fullById[selfFlagId]));
            }
          }
        }
        return;
      }
      if (isUserLike(value, keyHint)) {
        const id = String(value.id || value.userId || value.user_id || keyHint);
        const merged = mergeInto(candidates.get(id) || {}, value);
        candidates.set(id, merged);
        const selfFlag = !!(((value.pFlags && value.pFlags.self) || value.isSelf === true || value.self === true || value.isOwn === true));
        if (selfFlag && !selfFlagId) selfFlagId = id;
      }
      const keys = Object.keys(value).sort((a, b) => keyScore(a) - keyScore(b));
      for (const k of keys) {
        if (keyScore(k) === 2) continue;
        consider(value[k], depth + 1, k);
        if (budget <= 0) return;
      }
    } catch (e) {}
  };
  const chosenId = () => {
    if (selfFlagId && candidates.has(selfFlagId)) return selfFlagId;
    if (userId && candidates.has(userId)) return userId;
    return '';
  };
  const selfReady = () => {
    const id = chosenId();
    if (!id) return false;
    const u = candidates.get(id);
    return !!(u && usernameOf(u) && (u.phone || u.phoneNumber) && (u.first_name || u.firstName) && (u.about || u.bio));
  };
  const pickSelf = () => {
    const id = chosenId();
    if (id) return candidates.get(id);
    let best = null;
    let bestScore = -1;
    for (const u of candidates.values()) {
      if (!(u.phone || u.phoneNumber)) continue;
      let s = 0;
      if (usernameOf(u)) s += 4;
      if (u.first_name || u.firstName || u.name) s += 2;
      if (u.photo || u.avatarUri || u.avatar) s += 1;
      if (u.about || u.bio) s += 1;
      if (s > bestScore) { bestScore = s; best = u; }
    }
    return best;
  };

  try {
    const keys = [];
    for (let i = 0; i < localStorage.length; i++) keys.push(localStorage.key(i) || '');
    keys.sort((a, b) => {
      const score = (k) => (/^(account\d*|user_auth|tt-global-state|current_account)$/i.test(k) ? 0 : 1);
      return score(a) - score(b);
    });
    for (const key of keys) {
      consider(parse(localStorage.getItem(key) || ''), 0, key);
      if (selfReady()) break;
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
      const preferred = stores.filter((store) => /user|account|session|auth|peer|state/i.test(store));
      const rest = stores.filter((store) => !preferred.includes(store) && !/message|dialog|history|file|blob|media/i.test(store));
      for (const store of preferred.concat(rest)) {
        const rows = await readStore(db, store);
        consider(rows, 0, store);
        if (selfReady()) break;
      }
      db.close();
      if (selfReady()) break;
    }
  } catch (e) {}

  let profile = pickSelf();

  try {
    const managers = window.rootScope && window.rootScope.managers;
    if (managers && managers.appUsersManager && managers.appUsersManager.getSelf) {
      const self = await timeout(managers.appUsersManager.getSelf(), 4000);
      if (self && typeof self === 'object') {
        profile = mergeInto(Object.assign({}, profile || {}), self);
        if (self.id) userId = String(self.id);
      }
    }
    if (managers && managers.appProfileManager && managers.appProfileManager.getProfile && userId) {
      const full = await timeout(managers.appProfileManager.getProfile(Number(userId) || userId), 5000);
      if (full && full.about) bio = String(full.about);
    }
    if (!bio && profile && (profile.about || profile.bio)) bio = String(profile.about || profile.bio);
  } catch (e) {}

  let username = usernameOf(profile);
  let first = (profile && (profile.first_name || profile.firstName)) || '';
  let last = (profile && (profile.last_name || profile.lastName)) || '';
  let phone = (profile && (profile.phone || profile.phoneNumber)) || '';
  if (profile && (profile.id || profile.userId || profile.user_id)) userId = String(profile.id || profile.userId || profile.user_id);

  let photo = '';
  const avatar = document.querySelector('.btn-menu-toggle img, .sidebar-header img.avatar-photo, #column-left .sidebar-header img, .LeftMainHeader img');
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
  if (!photo && profile) {
    const uri = profile.avatarUri || profile.avatarUrl || (typeof profile.avatar === 'string' ? profile.avatar : '');
    if (uri) photo = await photoFromSrc(uri);
  }
  if (!photo && userId && typeof caches !== 'undefined') {
    try {
      const cache = await timeout(caches.open('tt-media-avatars'), 1500);
      if (cache) {
        const keys = await timeout(cache.keys(), 1500) || [];
        const match = keys.find((req) => req && req.url && req.url.includes('avatar' + userId));
        if (match) {
          const resp = await timeout(cache.match(match), 1500);
          if (resp) {
            const blob = await timeout(resp.blob(), 1500);
            if (blob) {
              const data = await blobToData(blob);
              if (data.startsWith('data:image')) photo = data;
            }
          }
        }
      }
    } catch (e) {}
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

  const name = ((first + ' ' + last).trim() || (profile && profile.name) || '').trim();
  let status = 'ok';
  let detail = '';
  if (banned) { status = 'banned'; detail = 'Telegram says this account is banned.'; }
  else if (frozen) { status = 'frozen'; detail = 'Telegram says this account is frozen.'; }
  else if (locked) { status = 'locked'; detail = 'Telegram account or screen is locked.'; }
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
    clean = str(username or "").strip().lstrip("@")
    with sync_playwright() as play:
        browser = play.chromium.connect_over_cdp(endpoint)
        page = _telegram_page(browser)
        if page is None:
            raise RuntimeError("No Telegram tab in this browser.")

        box_sel = '#editable-message-text, .input-message-input[contenteditable="true"], div[contenteditable="true"][aria-label*="Message"]'
        base = "https://web.telegram.org/a/" if "/a/" in (page.url or "") else "https://web.telegram.org/k/"

        # Try direct hash open first.
        try:
            page.evaluate("(u) => { location.hash = '#@' + u; }", clean)
        except Exception:
            page.goto(f"{base}#@{clean}", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(2500)

        box = page.locator(box_sel).last
        opened = False
        try:
            opened = box.is_visible()
        except Exception:
            opened = False

        # Fallback: search @username in the Telegram search bar (needed on Web A).
        if not opened:
            search = page.locator('#telegram-search-input, .input-search-input, input[placeholder="Search"]').first
            search.wait_for(state="visible", timeout=8000)
            search.click()
            search.fill("")
            search.fill("@" + clean)
            page.wait_for_timeout(2500)

            clicked = False
            for sel in [".ListItem.chat-item-clickable.search-result", ".search-result", ".chatlist-chat"]:
                try:
                    loc = page.locator(sel).first
                    if loc.is_visible():
                        loc.click(timeout=8000)
                        clicked = True
                        break
                except Exception:
                    continue
            if not clicked:
                try:
                    clicked = page.evaluate(
                        """() => {
                          const el = document.querySelector('.search-result, .ListItem.chat-item-clickable');
                          if (el) { el.click(); return true; }
                          return false;
                        }"""
                    )
                except Exception:
                    clicked = False
            if not clicked:
                raise RuntimeError("Telegram search found no user @" + clean)
            page.wait_for_timeout(1800)

        body = (page.inner_text("body") or "").lower()
        if "no user" in body or "username not found" in body or "doesn't exist" in body:
            raise RuntimeError("Telegram has no user @" + clean)

        box = page.locator(box_sel).last
        box.wait_for(state="visible", timeout=15000)
        for message in messages:
            box.click()
            page.keyboard.insert_text(message)
            page.wait_for_timeout(250)
            page.keyboard.press("Enter")
            page.wait_for_timeout(900)
