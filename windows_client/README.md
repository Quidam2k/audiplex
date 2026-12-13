# Audiplex PC renderer (#2021)

Headless tray client that makes a Windows PC a playback target on the Audiplex
playback bus, Spotify-Connect style. The DJ (or the tray menu) transfers
playback to it; while it is the active device, bus commands play here instead
of on the phone. When it isn't active it just polls and never takes commands.

- Needs VLC installed (64-bit, matching Python). Python deps live in a venv (#3921, global pip is blocked):
  `C:\Python311\python -m venv .venv` then `.venv\Scripts\python -m pip install -r requirements.txt`.
- Config: `%APPDATA%\AudiplexPC\config.json`
  `{"base_url": "http://192.168.1.x:8100", "token": "...", "device_id": "pc-solace", "device_name": "Solace"}`
  (env overrides: `AUDIPLEX_PC_URL`, `AUDIPLEX_PC_TOKEN`, `AUDIPLEX_DEVICE_ID`, `AUDIPLEX_DEVICE_NAME`).
- Token: `cd server && python -m audiplex.create_service_token --username pc-solace` (one account per PC).
- Run: `.venv\Scripts\pythonw -m audiplex_pc` from this folder (`--debug` for verbose logging).
  Log: `%APPDATA%\AudiplexPC\audiplex_pc.log`.
- UI: tray icon only. Left-click opens a small now-playing / transfer window.

Audio streams through a loopback proxy (`proxy.py`) that adds the Bearer
header, since the server takes no `?token=` query auth.
Music plus the sleep engine (#3435): `bed_play`/`bed_volume`/`bed_stop` run a looping bed on a
second VLC player (DirectSound output: VLC's default mmdevice output shares one volume per
process, so a fade would mute the bed too), and `sleep_timer` crossfades the main player into
it like the phone does. Isolated check: `python scripts/e2e_sleep_isolated.py` (never :8100).
Media keys (#3921): play/pause/next/previous keys and the Windows media overlay via SMTC
(`media_keys.py`, winrt packages). Without winrt installed they are simply off.
Tests: `.venv\Scripts\python -m pytest tests`.

## No install: a named browser tab (#2021)
Any computer can be a speaker without this tray client. Open Audiplex /web, choose
Play on > "Name this computer..." and type its name (say Athena). While that tab stays
open it sits on the bus as `web-athena` / "Athena", idle until the DJ moves music to it
(`dj_transfer("Athena")`). It plays music only: no beds, books, sleep fade or ducking
under Talk. Isolated check: `python scripts/e2e_named_tab_isolated.py` (headless, never :8100).
