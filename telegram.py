"""Read the logged-in Telegram Web account from an open browser, and send an opener."""

from __future__ import annotations

import base64
import json
import time
import urllib.request
from urllib.parse import quote, unquote, urlparse, urlunparse

from playwright.sync_api import sync_playwright
from websocket import create_connection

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


class UserNotFound(RuntimeError):
    pass


class WorkerNotReady(RuntimeError):
    pass


class PeerFlood(RuntimeError):
    pass


class LeadSkipped(RuntimeError):
    """A person who should not get an opener: a bot, a deleted account, or someone already messaged."""

    def __init__(self, message: str, chatted: bool = False, country: str = ""):
        super().__init__(message)
        self.chatted = bool(chatted)
        self.country = str(country or "")


class FloodWait(RuntimeError):
    def __init__(self, message: str, seconds: int = 60):
        super().__init__(message)
        self.seconds = max(30, int(seconds))


# Web K keeps its managers on the page. Resolve the username and send there,
# without opening Search or switching the visible chat.
K_SEND_JS = r"""
async ({ username, userId, name, messages, parts, send, chatId }) => {
  const managers = window.rootScope && window.rootScope.managers;
  if (!managers || !managers.appUsersManager || !managers.appMessagesManager) {
    return { ok: false, error: 'Telegram Web K is not ready.' };
  }
  const clean = String(username || '').replace(/^@/, '');
  const wantId = String(userId || '').replace(/\D+/g, '');
  const wantName = String(name || '').replace(/\s+/g, ' ').trim();
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const errText = (err) => {
    if (!err) return '';
    if (typeof err === 'string') return err;
    return String(err.type || err.message || err);
  };
  const missing = (text) => /USERNAME_NOT_OCCUPIED|USERNAME_INVALID|USERNAME_NOT_FOUND/i.test(text);

  const userNameOf = (user) => [user && (user.first_name || user.firstName), user && (user.last_name || user.lastName)].filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
  const searchUsers = async (query) => {
    if (!managers.appUsersManager.searchContacts) return [];
    const found = await managers.appUsersManager.searchContacts(query, 20);
    const ids = [...(found && found.my_results || []), ...(found && found.results || [])];
    return ids.map((id) => managers.appUsersManager.getUser(id)).filter((user) => user && user.id != null);
  };
  let peer;
  if (send && chatId && managers.appUsersManager.getUser) {
    peer = managers.appUsersManager.getUser(chatId) || managers.appUsersManager.getUser(Number(chatId));
  }
  if ((peer == null || peer === false) && clean) {
    try {
      peer = await managers.appUsersManager.resolveUsername(clean);
    } catch (err) {
      const text = errText(err);
      if (missing(text)) return { ok: false, notFound: true, error: 'No exact match for @' + clean };
      return { ok: false, error: text || 'Username lookup failed.' };
    }
    if (peer == null || peer === false) return { ok: false, notFound: true, error: 'No exact match for @' + clean };
  }
  if (!clean && (peer == null || peer === false) && wantId) {
    const users = await searchUsers(wantId);
    peer = users.find((user) => String(user.id) === wantId) || null;
    if (!peer && managers.appUsersManager.getUser) {
      const cached = managers.appUsersManager.getUser(wantId);
      if (cached && String(cached.id) === wantId && (cached.first_name || cached.last_name || cached.username || cached.access_hash)) peer = cached;
    }
  }
  if (!clean && (peer == null || peer === false) && wantName) {
    const users = await searchUsers(wantName);
    const matches = users.filter((user) => userNameOf(user).toLowerCase() === wantName.toLowerCase());
    if (matches.length === 1) peer = matches[0];
    else if (matches.length > 1) return { ok: false, error: 'More than one Telegram user matches that name.' };
  }
  if (peer == null || peer === false) return { ok: false, notFound: true, error: 'No exact match for ' + (clean ? '@' + clean : (wantId ? ('id ' + wantId) : (wantName || 'lead'))) };

  let peerId = peer;
  let kind = 'user';
  if (typeof peer === 'object') {
    kind = peer._ || (peer.pFlags && peer.pFlags.bot ? 'user' : 'user');
    if (peer._ && peer._ !== 'user') return { ok: false, error: (clean ? '@' + clean : (wantId || wantName || 'lead')) + ' is not a user.' };
    const id = peer.id;
    if (id && typeof id === 'object' && typeof id.toPeerId === 'function') peerId = id.toPeerId(false);
    else peerId = id;
  }
  if (peerId == null || peerId === '') return { ok: false, notFound: true, error: 'No exact match for ' + (clean ? '@' + clean : (wantId || wantName || 'lead')) };
  if (!send) {
    const label = clean ? '@' + clean : (wantId || wantName || 'lead');
    const quick = (work) => Promise.race([Promise.resolve().then(work).catch(() => null), sleep(8000).then(() => null)]);
    const user = typeof peer === 'object' ? peer : ((await quick(() => managers.appUsersManager.getUser(peerId))) || {});
    const flags = user.pFlags || {};
    if (flags.bot) return { ok: false, skip: true, error: label + ' is a bot.' };
    if (flags.deleted) return { ok: false, skip: true, error: label + ' is a deleted account.' };
    const past = managers.appMessagesManager.getHistory && await quick(() => managers.appMessagesManager.getHistory({ peerId, limit: 1 }));
    if (past && Number(past.count) > 0) return { ok: false, skip: true, chatted: true, error: 'This account already has a chat with ' + label + '.' };
    const full = managers.appProfileManager && await quick(() => managers.appProfileManager.getProfile(peerId));
    const profile = { name: userNameOf(user), bio: String((full && full.about) || ''), country: String((full && full.settings && full.settings.phone_country) || '') };
    return { ok: true, chatId: String(peerId), accessHash: String(user.access_hash || ''), kind, profile };
  }

  const bytesOf = (data) => {
    const raw = atob(String(data || ''));
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  };
  const sendParts = Array.isArray(parts) && parts.length
    ? parts
    : (messages || []).map((text) => ({ type: 'text', text: String(text || '') }));
  for (const part of sendParts) {
    if (!part || part.type === 'text') {
      await managers.appMessagesManager.sendText({ peerId, text: String((part && part.text) || '') });
    } else {
      if (!managers.appMessagesManager.sendFile) return { ok: false, error: 'Telegram Web K cannot send media.' };
      const mime = String(part.mime || 'application/octet-stream');
      const file = new File([bytesOf(part.data)], String(part.filename || 'media'), { type: mime });
      await managers.appMessagesManager.sendFile({ peerId, file, isMedia: true, caption: '' });
    }
    await sleep(800);
  }
  return { ok: true, chatId: String(peerId), kind };
}
"""


PING_JS = r"""
async () => {
  if (typeof self.onmessage !== 'function') return false;
  return await new Promise((resolve) => {
    const messageId = 'desk-ping-' + Date.now().toString(16);
    const orig = self.postMessage;
    const timer = setTimeout(() => {
      self.postMessage = orig;
      resolve(false);
    }, 1500);
    self.postMessage = function(data) {
      try {
        const payloads = data && data.payloads || [];
        for (const payload of payloads) {
          if (payload && payload.messageId === messageId && payload.type === 'methodResponse') {
            clearTimeout(timer);
            self.postMessage = orig;
            resolve(true);
            break;
          }
        }
      } catch (e) {}
      return orig.apply(this, arguments);
    };
    self.onmessage({ data: { payloads: [{ type: 'ping', messageId }] } });
  });
}
"""


# Web A keeps the logged-in API inside a GramJS worker. Call that worker
# directly so the open chat on screen does not change.
A_WORKER_JS = r"""
async ({ username, userId, name, messages, parts, send, chatId, accessHash }) => {
  let watchChatId = '';
  let sendError = '';
  const nativePost = self.postMessage.bind(self);
  const foundUsers = [];
  const collectSendFailure = (data) => {
    const payloads = data && data.payloads || [];
    for (const payload of payloads) {
      if (!payload || payload.type !== 'updates' || !Array.isArray(payload.updates)) continue;
      for (const update of payload.updates) {
        if (!update) continue;
        if (update['@type'] === 'updateEntities' && update.users && typeof update.users === 'object') {
          for (const user of Object.values(update.users)) {
            if (user && user.id != null) foundUsers.push(user);
          }
        }
        if (update['@type'] !== 'updateMessageSendFailed') continue;
        if (watchChatId && String(update.chatId) !== String(watchChatId)) continue;
        sendError = String(update.error || 'Telegram rejected the message.');
      }
    }
  };
  self.postMessage = function(data, transfer) {
    try { collectSendFailure(data); } catch (e) {}
    return nativePost(data, transfer);
  };
  const call = (name, args, withCallback) => new Promise((resolve, reject) => {
    const messageId = 'desk-' + Date.now().toString(16) + '-' + Math.random().toString(16).slice(2);
    const orig = self.postMessage;
    const timer = setTimeout(() => {
      self.postMessage = orig;
      reject(new Error('Telegram worker timed out.'));
    }, 60000);
    self.postMessage = function(data, transfer) {
      try {
        collectSendFailure(data);
        const payloads = data && data.payloads || [];
        for (const payload of payloads) {
          if (!payload || payload.messageId !== messageId || payload.type !== 'methodResponse') continue;
          clearTimeout(timer);
          self.postMessage = orig;
          if (payload.error) {
            const err = new Error(payload.error.message || 'Telegram call failed.');
            err.code = payload.error.code;
            reject(err);
          } else {
            resolve(payload.response);
          }
          break;
        }
      } catch (e) {}
      return orig.apply(this, arguments);
    };
    if (typeof self.onmessage !== 'function') {
      clearTimeout(timer);
      self.postMessage = orig;
      reject(new Error('Telegram worker is not ready.'));
      return;
    }
    self.onmessage({ data: { payloads: [{ type: 'callMethod', messageId, name, args, withCallback: !!withCallback }] } });
  });

  try {
  const clean = String(username || '').replace(/^@/, '');
  const wantId = String(userId || '').replace(/\D+/g, '');
  const wantName = String(name || '').replace(/\s+/g, ' ').trim();
  const missing = (text) => /USERNAME_NOT_OCCUPIED|USERNAME_INVALID|USERNAME_NOT_FOUND/i.test(text);
  const label = clean ? ('@' + clean) : (wantId ? ('id ' + wantId) : (wantName || 'lead'));
  const userNameOf = (user) => [user && (user.firstName || user.first_name), user && (user.lastName || user.last_name)].filter(Boolean).join(' ').replace(/\s+/g, ' ').trim();
  const lookupUsername = async () => {
    let last = '';
    for (let i = 0; i < 2; i++) {
      try {
        return await call('getChatByUsername', [clean]);
      } catch (err) {
        last = String(err && err.message || err || '');
        if (missing(last)) throw err;
        if (i === 0) await new Promise((resolve) => setTimeout(resolve, 1400 + Math.floor(Math.random() * 900)));
      }
    }
    throw new Error(last || 'Username lookup failed.');
  };
  const chatFromUser = async (user) => {
    if (!user || user.id == null || !user.accessHash) return null;
    try {
      await call('fetchChat', [{ type: 'user', user: { id: String(user.id), accessHash: String(user.accessHash) } }]);
    } catch (e) {}
    return {
      id: String(user.id),
      accessHash: String(user.accessHash),
      type: 'chatTypePrivate',
      title: userNameOf(user),
    };
  };
  const searchUsers = async (query) => {
    foundUsers.length = 0;
    const result = await call('searchChats', [{ query }]);
    const ids = new Set([...(result && result.accountResultIds || []), ...(result && result.globalResultIds || [])].map(String));
    for (let i = 0; i < 8; i++) {
      const matched = foundUsers.filter((user) => user && (!ids.size || ids.has(String(user.id))));
      if (matched.length) return matched;
      await new Promise((resolve) => setTimeout(resolve, 150));
    }
    return foundUsers.filter((user) => user && user.id != null);
  };
  let resolved;
  let chat;
  let person = null;
  const cachedId = String(chatId || '');
  const cachedHash = String(accessHash || '');
  if (send && cachedId && cachedHash) {
    chat = { id: cachedId, accessHash: cachedHash, type: 'chatTypePrivate', title: label };
  }
  if (!chat && clean) {
    try {
      resolved = await lookupUsername();
      chat = resolved && resolved.chat;
      person = (resolved && resolved.user) || null;
    } catch (err) {
      const text = String(err && err.message || err || '');
      if (missing(text)) return { ok: false, notFound: true, error: 'No exact match for ' + label };
      return { ok: false, error: text || 'Username lookup failed.' };
    }
    if (!chat || chat.id == null) return { ok: false, notFound: true, error: 'No exact match for ' + label };
  }
  if (!chat && !clean && wantId) {
    const users = await searchUsers(wantId);
    const match = users.find((user) => String(user.id) === wantId);
    person = match || null;
    chat = await chatFromUser(match);
  }
  if (!chat && !clean && wantName) {
    const users = await searchUsers(wantName);
    const matches = users.filter((user) => userNameOf(user).toLowerCase() === wantName.toLowerCase());
    person = matches[0] || null;
    if (matches.length === 1) chat = await chatFromUser(matches[0]);
    else if (matches.length > 1) return { ok: false, error: 'More than one Telegram user matches that name.' };
  }
  if (!chat || chat.id == null) return { ok: false, notFound: true, error: 'No exact match for ' + label };
  if (chat.type && chat.type !== 'chatTypePrivate') return { ok: false, error: label + ' is not a user.' };
  person = person || foundUsers.find((user) => String(user.id) === String(chat.id)) || {};
  const profile = { name: userNameOf(person), bio: '', country: '' };
  if (!send || !cachedHash) {
    const skip = (error, chatted) => ({ ok: false, skip: true, chatted: !!chatted, country: profile.country, error });
    if (person.type === 'userTypeBot' || person.isBot) return skip(label + ' is a bot.');
    if (person.type === 'userTypeDeleted' || person.isDeleted) return skip(label + ' is a deleted account.');
    if (person.isSelf) return skip(label + ' is this account itself.');
    try {
      const full = await call('fetchFullUser', [{ id: String(chat.id), accessHash: chat.accessHash }]);
      const info = (full && full.fullInfo) || {};
      profile.bio = String(info.bio || '');
      profile.country = String((info.settings && info.settings.phoneCountry) || '');
      if (info.isContactRequirePremium) return skip('This user only accepts messages from Premium accounts.');
    } catch (e) {}
    if (chat.accessHash) {
      let past = [];
      try {
        const history = await call('fetchMessages', [{ chat, threadId: -1, offsetId: 0, addOffset: 0, limit: 5 }]);
        past = Array.isArray(history) ? history : ((history && history.messages) || []);
      } catch (e) {}
      if (past.some((msg) => msg && !(msg.content && msg.content.action))) return skip('This account already has a chat with ' + label + '.', true);
    }
  }
  if (!chat.accessHash) return { ok: false, error: 'Telegram found ' + label + ' but the chat is incomplete.' };
  if (!send) return { ok: true, chatId: String(chat.id), accessHash: String(chat.accessHash), kind: chat.type || 'chatTypePrivate', profile };
  watchChatId = String(chat.id);

  const textOf = (msg) => {
    const content = msg && msg.content;
    const text = content && content.text;
    if (typeof text === 'string') return text;
    return text && text.text ? String(text.text) : '';
  };
  const sameText = (left, right) => String(left || '').replace(/\s+/g, ' ').trim() === String(right || '').replace(/\s+/g, ' ').trim();

  const rowsOf = (history) => Array.isArray(history) ? history : ((history && history.messages) || []);
  const loadRows = async () => rowsOf(await call('fetchMessages', [{ chat, threadId: -1, offsetId: 0, addOffset: 0, limit: 12 }]));
  const outgoingIds = (rows) => new Set(rows.filter((msg) => msg && msg.isOutgoing).map((msg) => msg.id));
  const finishedMedia = (msg) => {
    if (!msg || msg.sendingState) return false;
    const content = msg.content || {};
    const media = content.photo || content.video || content.audio || content.voice || content.document;
    if (!media || !media.id || media.id === 'temp') return false;
    if (content.photo) return Array.isArray(media.sizes) && media.sizes.length > 0;
    return true;
  };
  const bytesOf = (data) => {
    const raw = atob(String(data || ''));
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  };
  const imageQuick = async (blob) => {
    try {
      if (typeof createImageBitmap === 'function') {
        const bmp = await createImageBitmap(blob);
        const quick = { width: bmp.width, height: bmp.height };
        if (bmp.close) bmp.close();
        return quick;
      }
    } catch (e) {}
    return { width: 1280, height: 720 };
  };
  const confirmNew = async (before, check) => {
    for (let i = 0; i < 20; i++) {
      if (sendError) return false;
      await new Promise((resolve) => setTimeout(resolve, 500));
      try {
        const rows = await loadRows();
        if (rows.some((msg) => msg && msg.isOutgoing && !before.has(msg.id) && check(msg))) return true;
      } catch (e) {}
    }
    return false;
  };
  const failSend = (fallback) => ({ ok: false, error: sendError || fallback });

  const sendParts = Array.isArray(parts) && parts.length
    ? parts
    : (messages || []).map((text) => ({ type: 'text', text: String(text || '') }));
  for (const part of sendParts) {
    sendError = '';
    let before = new Set();
    try { before = outgoingIds(await loadRows()); } catch (e) {}
    if (!part || part.type === 'text') {
      const want = String((part && part.text) || '');
      // Web A sendMessage finishes the server send and returns nothing.
      // A rejected send is reported as updateMessageSendFailed, not as a thrown call.
      await call('sendMessage', [{ chat, text: want }]);
      await new Promise((resolve) => setTimeout(resolve, 300));
      if (sendError) return failSend(sendError);
      if (!await confirmNew(before, (msg) => sameText(textOf(msg), want))) {
        return failSend('Telegram did not confirm the message.');
      }
    } else {
      const mime = String(part.mime || (part.type === 'video' ? 'video/mp4' : part.type === 'audio' ? 'audio/mpeg' : 'image/jpeg'));
      const blob = new Blob([bytesOf(part.data)], { type: mime });
      const blobUrl = URL.createObjectURL(blob);
      const quick = part.type === 'image' ? await imageQuick(blob) : { width: 1280, height: 720, duration: 1 };
      const attachment = {
        filename: String(part.filename || (part.type === 'video' ? 'video.mp4' : part.type === 'audio' ? 'audio.mp3' : 'photo.jpg')),
        blobUrl,
        mimeType: mime,
        size: blob.size,
        quick,
      };
      if (part.type === 'audio') attachment.audio = { duration: 1 };
      try {
        await call('sendMessage', [{ chat, text: '', attachment }], true);
        await new Promise((resolve) => setTimeout(resolve, 300));
        if (sendError) return failSend(sendError);
        if (!await confirmNew(before, finishedMedia)) return failSend('Telegram did not finish uploading the media.');
      } finally {
        URL.revokeObjectURL(blobUrl);
      }
    }
  }
  return { ok: true, chatId: String(chat.id), kind: chat.type || 'chatTypePrivate' };
  } finally {
    self.postMessage = nativePost;
  }
}
"""


# Reads the chat list only. It does not open a chat or mark anything as read.
A_REPLIES_JS = r"""
async ({ leads }) => {
  const nativePost = self.postMessage.bind(self);
  const call = (name, args) => new Promise((resolve, reject) => {
    const messageId = 'desk-' + Date.now().toString(16) + '-' + Math.random().toString(16).slice(2);
    const orig = self.postMessage;
    const timer = setTimeout(() => { self.postMessage = orig; reject(new Error('Telegram worker timed out.')); }, 20000);
    self.postMessage = function(data) {
      for (const payload of (data && data.payloads) || []) {
        if (!payload || payload.messageId !== messageId || payload.type !== 'methodResponse') continue;
        clearTimeout(timer);
        self.postMessage = orig;
        if (payload.error) reject(new Error(payload.error.message || 'Telegram call failed.'));
        else resolve(payload.response);
      }
      return orig.apply(this, arguments);
    };
    self.onmessage({ data: { payloads: [{ type: 'callMethod', messageId, name, args }] } });
  });
  const real = (msg) => msg && typeof msg === 'object' && !(msg.content && msg.content.action);
  const textOf = (msg) => {
    const text = msg.content && msg.content.text;
    return String((text && text.text) || (typeof text === 'string' ? text : '')).replace(/\s+/g, ' ').trim();
  };
  const chats = {};
  const last = {};
  const idByName = {};
  const keepLast = (id, msg) => { if (real(msg) && (!last[id] || Number(msg.id) > Number(last[id].id))) last[id] = msg; };
  const keepName = (id, row) => {
    for (const item of (row && row.usernames) || []) if (item && item.username) idByName[String(item.username).toLowerCase()] = id;
    if (row && row.username) idByName[String(row.username).toLowerCase()] = id;
  };
  try {
    let arg = { limit: 100 };
    for (let page = 0; page < 3; page++) {
      const result = await call('fetchChats', [arg]);
      const rows = (result && result.chats) || [];
      let fresh = 0;
      for (const chat of rows) {
        if (!chats[String(chat.id)]) fresh++;
        chats[String(chat.id)] = chat;
        keepName(String(chat.id), chat);
        keepLast(String(chat.id), chat.lastMessage);
      }
      for (const user of (result && result.users) || []) keepName(String(user.id), user);
      for (const msg of (result && result.messages) || []) if (msg) keepLast(String(msg.chatId), msg);
      for (const [id, msg] of Object.entries((result && result.lastMessageByChatId) || {})) keepLast(id, msg);
      if (rows.length < 100 || !fresh || result.nextOffsetDate == null) break;
      const peer = rows.find((chat) => String(chat.id) === String(result.nextOffsetPeerId)) || rows[rows.length - 1];
      arg = { limit: 100, offsetDate: result.nextOffsetDate, offsetId: result.nextOffsetId, offsetPeer: peer };
    }
    const replied = [];
    for (const lead of leads) {
      const id = idByName[String(lead.username || '').toLowerCase()];
      const msg = id && last[id];
      if (!msg) continue;
      if (!msg.isOutgoing) { replied.push(lead.id); continue; }
      // Our opener is still the last message, so there is no reply yet.
      if (textOf(msg) === String(lead.opener || '').replace(/\s+/g, ' ').trim()) continue;
      try {
        const history = await call('fetchMessages', [{ chat: chats[id], threadId: -1, offsetId: 0, addOffset: 0, limit: 20 }]);
        const rows = Array.isArray(history) ? history : ((history && history.messages) || []);
        if (rows.some((row) => real(row) && !row.isOutgoing)) replied.push(lead.id);
      } catch (e) {}
    }
    return { ok: true, ids: replied };
  } finally {
    self.postMessage = nativePost;
  }
}
"""


def _debug_http(endpoint: str) -> str:
    raw = str(endpoint or "").strip()
    if raw.startswith("ws://") or raw.startswith("wss://"):
        parsed = urlparse(raw)
        scheme = "https" if raw.startswith("wss://") else "http"
        return f"{scheme}://{parsed.hostname}:{parsed.port}"
    return raw.rstrip("/")


def _is_api_worker_url(url: str) -> bool:
    url = str(url or "")
    if "web.telegram.org" not in url:
        return False
    skip = (
        "service.worker",
        "sharedState",
        "index.worker",
        "gpuCanvas",
        "fasttext",
        "decoderWorker",
        "waveWorker",
        "videoProcessing",
    )
    if any(part in url for part in skip):
        return False
    return "/worker-" in url or url.rstrip("/").endswith("/worker.js")


def _json_rows(endpoint: str) -> list:
    try:
        base = _debug_http(endpoint)
        with urllib.request.urlopen(base + "/json/list", timeout=5) as resp:
            rows = json.loads(resp.read().decode() or "[]")
        return rows if isinstance(rows, list) else []
    except Exception:
        return []


def _worker_debugger_url(endpoint: str) -> str:
    for row in _json_rows(endpoint):
        url = str(row.get("url") or "")
        if row.get("type") != "worker" or not _is_api_worker_url(url):
            continue
        debugger = str(row.get("webSocketDebuggerUrl") or "")
        if debugger:
            return debugger
    return ""


def _worker_debugger_from_browser(browser, endpoint: str) -> str:
    found = _worker_debugger_url(endpoint)
    if found:
        return found
    try:
        session = browser.new_browser_cdp_session()
        targets = session.send("Target.getTargets").get("targetInfos") or []
    except Exception:
        return ""
    target_id = ""
    for target in targets:
        if target.get("type") == "worker" and _is_api_worker_url(target.get("url") or ""):
            target_id = str(target.get("targetId") or "")
            if target_id:
                break
    if not target_id:
        return ""
    for row in _json_rows(endpoint):
        if str(row.get("id") or "") == target_id and row.get("webSocketDebuggerUrl"):
            return str(row.get("webSocketDebuggerUrl"))
    parsed = urlparse(_debug_http(endpoint))
    if not parsed.hostname or not parsed.port:
        return ""
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return f"{scheme}://{parsed.hostname}:{parsed.port}/devtools/page/{target_id}"


def _browser_ws_url(endpoint: str) -> str:
    raw = str(endpoint or "").strip()
    if raw.startswith("ws://") or raw.startswith("wss://"):
        return raw
    base = raw.rstrip("/")
    with urllib.request.urlopen(base + "/json/version", timeout=5) as resp:
        body = json.loads(resp.read().decode() or "{}")
    return str(body.get("webSocketDebuggerUrl") or "")


class _Cdp:
    def __init__(self, url: str, timeout: float = 90):
        self.ws = create_connection(url, timeout=timeout, suppress_origin=True)
        self.next_id = 0

    def call(self, method: str, params: dict | None = None, session_id: str | None = None, timeout: float = 15) -> dict:
        self.next_id += 1
        current = self.next_id
        message = {"id": current, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        self.ws.send(json.dumps(message))
        deadline = time.time() + timeout
        while time.time() < deadline:
            raw = json.loads(self.ws.recv())
            if raw.get("id") != current:
                continue
            if raw.get("error"):
                raise RuntimeError(str(raw.get("error"))[:180])
            return raw.get("result") or {}
        raise RuntimeError("Browser debug call timed out.")

    def close(self) -> None:
        self.ws.close()


def _cdp_value(result: dict):
    if result.get("exceptionDetails"):
        details = result.get("exceptionDetails") or {}
        text = ((details.get("exception") or {}).get("description") or details.get("text") or "Telegram worker failed.")
        raise RuntimeError(str(text)[:180])
    return (result.get("result") or {}).get("value")


def _attach_api_worker(cdp: _Cdp) -> tuple[str, int]:
    targets = cdp.call("Target.getTargets").get("targetInfos") or []
    workers = [target for target in targets if target.get("type") == "worker"]
    for target in workers:
        url = str(target.get("url") or "")
        if url and "web.telegram.org" not in url and not url.startswith("blob:"):
            continue
        try:
            attached = cdp.call("Target.attachToTarget", {
                "targetId": target.get("targetId"),
                "flatten": True,
            })
            session_id = str(attached.get("sessionId") or "")
            if not session_id:
                continue
            probed = cdp.call("Runtime.evaluate", {
                "expression": "(" + PING_JS + ")()",
                "awaitPromise": True,
                "returnByValue": True,
            }, session_id=session_id, timeout=5)
            if _cdp_value(probed) is True:
                return session_id, len(workers)
        except Exception:
            continue
    return "", len(workers)


def _deliver_web_a(endpoint: str, payload: dict, script: str = A_WORKER_JS) -> dict:
    ws_url = _browser_ws_url(endpoint)
    if not ws_url:
        raise WorkerNotReady("Telegram Web A worker is not ready.")
    cdp = _Cdp(ws_url)
    try:
        session_id = ""
        worker_count = 0
        for _ in range(40):
            session_id, worker_count = _attach_api_worker(cdp)
            if session_id:
                break
            time.sleep(0.25)
        if not session_id:
            raise WorkerNotReady(
                "Telegram Web A worker is not ready. Saw " + str(worker_count) + " worker(s)."
            )
        result = cdp.call("Runtime.evaluate", {
            "expression": "(" + script + ")(" + json.dumps(payload) + ")",
            "awaitPromise": True,
            "returnByValue": True,
        }, session_id=session_id, timeout=120)
        value = _cdp_value(result)
        return value if isinstance(value, dict) else {}
    finally:
        cdp.close()


def _worker_evaluate(debugger_url: str, payload: dict) -> dict:
    ws = create_connection(debugger_url, timeout=90, suppress_origin=True)
    try:
        expression = "(" + A_WORKER_JS + ")(" + json.dumps(payload) + ")"
        ws.send(json.dumps({
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
            },
        }))
        deadline = time.time() + 120
        while time.time() < deadline:
            raw = json.loads(ws.recv())
            if raw.get("id") != 1:
                continue
            result = raw.get("result") or {}
            if raw.get("error"):
                raise RuntimeError(str(raw["error"])[:180])
            details = result.get("exceptionDetails") or {}
            if details:
                text = ((details.get("exception") or {}).get("description") or details.get("text") or "Telegram worker failed.")
                raise RuntimeError(str(text)[:180])
            value = (result.get("result") or {}).get("value")
            return value if isinstance(value, dict) else {}
        raise RuntimeError("Telegram worker timed out.")
    finally:
        ws.close()


def _is_web_k(page) -> bool:
    url = page.url or ""
    if "/k/" in url:
        return True
    try:
        return bool(page.evaluate("() => !!(window.rootScope && window.rootScope.managers)"))
    except Exception:
        return False


def _encoded_url(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    path = quote(parsed.path, safe="/")
    return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, parsed.query, parsed.fragment))


def prepare_parts(opener: dict) -> list[dict]:
    raw_parts = opener.get("parts") if isinstance(opener, dict) else None
    if not isinstance(raw_parts, list) or not raw_parts:
        raw_parts = [{"type": "text", "content": text} for text in (opener.get("messages") or [])]
    prepared = []
    for part in raw_parts:
        if not isinstance(part, dict):
            continue
        kind = str(part.get("type") or "")
        content = str(part.get("content") or part.get("text") or "").strip()
        if kind == "text" and content:
            prepared.append({"type": "text", "text": content})
        elif kind in {"image", "video", "audio"} and content:
            prepared.append(_download_media(kind, content))
    if not prepared:
        raise RuntimeError("Opener had nothing to send.")
    return prepared


def parts_text(parts: list[dict]) -> str:
    lines = []
    for part in parts or []:
        kind = str((part or {}).get("type") or "")
        if kind == "text":
            lines.append(str(part.get("text") or ""))
        elif kind == "image":
            lines.append("[photo]")
        elif kind == "video":
            lines.append("[video]")
        elif kind == "audio":
            lines.append("[audio]")
    return "\n".join(line for line in lines if line)


def _download_media(kind: str, url: str) -> dict:
    encoded = _encoded_url(url)
    req = urllib.request.Request(
        encoded,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/140.0.0.0 Safari/537.36"
            )
        },
    )
    with urllib.request.urlopen(req, timeout=40) as resp:
        data = resp.read()
        mime = str(resp.headers.get("Content-Type") or "").split(";")[0].strip()
    if not data:
        raise RuntimeError("Capital media download was empty.")
    if len(data) > 20_000_000:
        raise RuntimeError("Capital media is too large to send.")
    if not mime or mime == "application/octet-stream":
        mime = {"image": "image/jpeg", "video": "video/mp4", "audio": "audio/mpeg"}[kind]
    name = unquote(urlparse(encoded).path.rsplit("/", 1)[-1] or "")
    if not name or "." not in name:
        name = {"image": "photo.jpg", "video": "video.mp4", "audio": "audio.mp3"}[kind]
    return {
        "type": kind,
        "mime": mime,
        "filename": name,
        "data": base64.b64encode(data).decode("ascii"),
    }


def lead_label(lead: dict | str) -> str:
    if isinstance(lead, str):
        clean = lead.strip().lstrip("@")
        return ("@" + clean) if clean else "lead"
    username = str(lead.get("username") or "").strip().lstrip("@")
    if username:
        return "@" + username
    user_id = "".join(ch for ch in str(lead.get("user_id") or "") if ch.isdigit())
    if user_id:
        return "id " + user_id
    name = " ".join(str(lead.get("name") or "").split())
    return name or "lead"


def _deliver(endpoint: str, lead: dict | str, messages: list[str], send: bool, parts: list[dict] | None = None, resolved: dict | None = None) -> dict:
    if isinstance(lead, str):
        lead = {"username": lead}
    username = str(lead.get("username") or "").strip().lstrip("@")
    user_id = "".join(ch for ch in str(lead.get("user_id") or "") if ch.isdigit())
    name = " ".join(str(lead.get("name") or "").split())
    if not username and not user_id and not name:
        raise UserNotFound("Lead has no username, name, or Telegram id.")
    payload = {
        "username": username,
        "userId": user_id,
        "name": name,
        "messages": list(messages or []),
        "parts": list(parts or []),
        "send": bool(send),
        "chatId": str((resolved or {}).get("chatId") or ""),
        "accessHash": str((resolved or {}).get("accessHash") or ""),
    }
    with sync_playwright() as play:
        browser = play.chromium.connect_over_cdp(endpoint)
        page = _telegram_page(browser)
        if page is None:
            raise RuntimeError("No Telegram tab in this browser.")

        if _is_web_k(page):
            result = page.evaluate(K_SEND_JS, payload) or {}
        else:
            try:
                result = _deliver_web_a(endpoint, payload)
            except WorkerNotReady:
                raise
            except Exception:
                debugger = ""
                for _ in range(40):
                    debugger = _worker_debugger_from_browser(browser, endpoint)
                    if debugger:
                        break
                    page.wait_for_timeout(250)
                if not debugger:
                    raise WorkerNotReady("Telegram Web A worker is not ready.")
                result = _worker_evaluate(debugger, payload)

    if result.get("skip"):
        raise LeadSkipped(str(result.get("error") or "Skipped."), bool(result.get("chatted")), str(result.get("country") or ""))
    if result.get("notFound"):
        raise UserNotFound(result.get("error") or ("Telegram found no exact match for " + lead_label(lead)))
    error = str(result.get("error") or "")
    upper = error.upper()
    if "PEER_FLOOD" in upper:
        raise PeerFlood(error or "PEER_FLOOD")
    if "FLOOD_WAIT" in upper:
        digits = "".join(ch for ch in error if ch.isdigit())
        raise FloodWait(error or "FLOOD_WAIT", int(digits) if digits else 60)
    if not result.get("ok"):
        raise RuntimeError(error or "Telegram send failed.")
    return result


def resolve_username(endpoint: str, lead: dict | str) -> dict:
    return _deliver(endpoint, lead, [], send=False)


def send_opener(endpoint: str, lead: dict | str, messages: list[str], parts: list[dict] | None = None, resolved: dict | None = None) -> None:
    """Pass the lookup result as resolved so the same person is not searched twice."""
    _deliver(endpoint, lead, messages, send=True, parts=parts, resolved=resolved)


def find_replies(endpoint: str, leads: list[dict]) -> dict:
    """Lead ids that wrote back. Telegram Web K is not supported."""
    if not any("telegram.org/a" in str(row.get("url") or "") for row in _json_rows(endpoint) if row.get("type") == "page"):
        return {"ids": []}
    return _deliver_web_a(endpoint, {"leads": leads}, A_REPLIES_JS)
