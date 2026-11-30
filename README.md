# Darkself Railway deployment

This Telegram bot is configured to start with `python bot.py` using `railway.json`.

## Required Railway variables

Set these in the Railway service's Variables panel. Do not commit their values:

- `API_ID`
- `API_HASH`
- `BOT_TOKEN`
- `ROOT_ADMIN` (your numeric Telegram user ID)

`PREMIUM_BOT_TOKEN` is optional.

## Persistent data

The bot stores runtime data under `DATA_DIR`, falling back to Railway's `RAILWAY_VOLUME_MOUNT_PATH` when available. Attach a persistent Railway Volume mounted at `/data` and set `DATA_DIR=/data` to retain data and sessions across redeploys.
