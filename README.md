# Telegram desk

Local app for Telegram Web windows that are already open in AdsPower or Linken Sphere.

It attaches to each open Telegram window and reads the photo, name, number, username, and bio from the already open session, then reports that profile to the 21snaps dashboard. The Telegram window stays where it is.

On the local desk page, the VPS name starts as `UNKNOWN`. When you save a VPS later, such as `127.0.0.1:7777`, the same Telegram cards update to that VPS. 21snaps groups the cards by VPS.

Dashboard: https://21snaps.laravel.cloud/tg-desk

## Leads

The desk claims waiting leads from the 21snaps dashboard. A lead can have a username, a name, a Telegram id, or any mix of those. Lookup tries the username first, then the Telegram id, then an exact unique name.

## Windows

1. Open AdsPower and leave the Telegram profiles open.
2. Double-click `run.bat`.

`run.bat` finds a real Python install. If Windows only has the Microsoft Store shortcut, it tries to install Python. If Windows policy blocks that installer, it sets up a local Python inside the desk folder instead. Then it installs what the desk needs and starts it. It does not open a browser. Open http://127.0.0.1:8765 yourself if you want the local desk page. The local table shows each profile's wait, PEER_FLOOD pause, and resume time. Each row has an Include checkbox. Uncheck it to keep that Telegram open but skip it when the desk pulls leads. `start.bat` does the same thing as `run.bat`.

The account cards show up on the 21snaps dashboard.

## Mac

```bash
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
python3 desk.py
```

The desk pulls account groups from the 21snaps settings page. Default keeps the original daily add range and wait. Each account can use its own group. After a restart, the desk also reloads each account's adds-today count, daily cap, wait, and cooldown from 21snaps.

Start pulls the next waiting username from 21snaps, looks that person up inside the already open Telegram, then asks 21snaps for a new OpenAI text opener and sends only that text. Photos are not sent. Each account handles one lead at a time. If Telegram has no exact match, the lead is marked not found and the account waits before the next search. A failed lookup or send also waits instead of racing through the next usernames. If Telegram returns PEER_FLOOD, the desk keeps that claimed lead, pauses the account for one hour, and retries the same lead until it can send. If Telegram returns FLOOD_WAIT, the desk holds the same lead and waits for the time Telegram asked for.

Each open AdsPower or Linken window is a separate browser. The desk finds those windows and attaches to each one. The browsers do not connect to the desk on their own. A sending account can work without a Telegram username. The desk then tracks it by phone or Telegram id, and the card shows the account name with “No username set.” The desk still reports each logged-in account's Telegram id to 21snaps. A queued person can also be stored with a name and Telegram id when they have no username.
