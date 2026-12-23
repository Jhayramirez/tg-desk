# Telegram desk

Local app for Telegram Web windows that are already open in AdsPower or Linken Sphere.

It attaches to each open Telegram window and reads the photo, name, number, username, and bio from the already open session, then reports that profile to the 21snaps dashboard. The Telegram window stays where it is.

On the local desk page, the VPS name starts as `UNKNOWN`. When you save a VPS later, such as `127.0.0.1:7777`, the same Telegram cards update to that VPS. 21snaps groups the cards by VPS.

Dashboard: https://21snaps.laravel.cloud/tg-desk

## Usernames

For now the list is hardcoded in `config.json`:

```json
"lead_source": "hardcoded",
"usernames": ["exampleuser"]
```

Later, set `"lead_source"` to `"snaps"` and the desk will claim usernames from the 21snaps dashboard.

## Windows

1. Install Python from python.org and tick **Add python.exe to PATH**.
2. Open AdsPower and leave the Telegram profiles open.
3. Double-click `run.bat`.

`run.bat` installs what the desk needs, starts it, and opens http://127.0.0.1:8765.

Then open http://127.0.0.1:8765 on that PC. The account cards show up on the 21snaps dashboard.

## Mac

```bash
python3 -m pip install -r requirements.txt
python3 -m playwright install chromium
python3 desk.py
```

The desk pulls Capital AI model, preset, daily add range, and intervals from the 21snaps settings page.

Start pulls the next waiting username from 21snaps, searches `@username`, opens the exact match, sends the opener, and marks that username done. If Telegram has no exact match, the username is marked not found.
