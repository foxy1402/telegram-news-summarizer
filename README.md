# Telegram News Summarizer (GHCR :latest)

One report per day.

- Reads public channel posts using `TELEGRAM_USER_SESSION_STRING` (2nd Telegram account).
- Ranks only highest-priority news with LLM.
- Sends concise morning report via bot token to your main account/chat.
- Keeps local DB for 1 day only.
- Supports report modes controlled by Telegram command `/mode`.

## Auto GHCR publish on push

This repo now includes [`.github/workflows/ghcr.yml`](.github/workflows/ghcr.yml).

Behavior:
- On every push to `main`, GitHub Actions builds and pushes:
  - `ghcr.io/foxy1402/telegram-news-summarizer:latest`
  - `ghcr.io/foxy1402/telegram-news-summarizer:sha-<shortsha>`
- Multi-arch is published: `linux/amd64` and `linux/arm64`.

You do not need to run `docker push` manually after that.

If you saw only `:sha-...` in deploy logs, that usually means your service is pinned to a digest/tag from a previous deploy. Set image explicitly to `:latest` and redeploy.

## Deploy using latest image

Use this image in your platform/service:
- `ghcr.io/foxy1402/telegram-news-summarizer:latest`

Important persistent storage step:
- Create a persistent volume/disk and set mount path to `/news_data`.
- Keep env var `DATA_DIR=/news_data`.
- If you choose another mount path, set `DATA_DIR` to exactly the same path.

Minimal compose example:

```yaml
services:
  news-bot:
    image: ghcr.io/foxy1402/telegram-news-summarizer:latest
    restart: unless-stopped
    env_file:
      - .env
    volumes:
      - ./news_data:/news_data
```

## Get Telegram API credentials and session string

Prerequisites on your PC:
- Python installed (Python 3.10+ recommended).
- Project dependencies installed:

```bash
python -m pip install -r requirements.txt
```

1. Go to [https://my.telegram.org/](https://my.telegram.org/) and sign in with the Telegram account you want to use as the reader account.
2. Open `API development tools`.
3. Create an app (any app title/short name is fine).
4. Copy values into your `.env`:
   - `TELEGRAM_API_ID=`
   - `TELEGRAM_API_HASH=`
5. Link the reader account with a QR code (Telegram no longer sends login codes to third-party clients, so QR login is the way in):

```bash
python scripts/generate_user_session.py
```

6. Enter the same `TELEGRAM_API_ID` and `TELEGRAM_API_HASH` when prompted, then scan the QR code that is printed with the reader account's app: **Telegram → Settings → Devices → Link Desktop Device**. The QR is also written to `session_login_qr.png` and opens automatically on Windows/macOS/Linux desktops. If the account has two-step verification, the script asks for that password.
7. Copy the printed output to `.env` (and to your deploy secrets):
   - `TELEGRAM_USER_SESSION_STRING=...`

The script verifies the new string with a throwaway in-memory client before printing it, so a printed string is a working one. If `session_maker.session` already exists in the folder and still works, the script re-exports its string instead of asking you to scan again; pass `--fresh` to delete that file and link again.

Run this on your own PC. The container never logs in interactively, it only consumes `TELEGRAM_USER_SESSION_STRING`.

Optional cleanup after generation (these files are created in the folder you ran the script from):
- `session_maker.session`
- `session_maker.session-journal`
- `session_login_qr.png`

## Required env vars

```env
TELEGRAM_API_ID=
TELEGRAM_API_HASH=
TELEGRAM_USER_SESSION_STRING=
TELEGRAM_BOT_TOKEN=
TARGET_CHAT_IDS=123456789,-1001234567890
MODE_CHANGER_ID=123456789
CHANNEL_USERNAMES=cnn,bbcnews,reuters
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_API_KEY=
OPENAI_MODEL=gpt-4o-mini
REPORT_LANGUAGE=English
SUMMARY_SEND_TIME_UTC=00:10
DATA_DIR=/news_data
```

## Summary size controls

```env
SUMMARY_MIN_ITEMS=5
SUMMARY_MAX_ITEMS_IN_REPORT=10
SUMMARY_CATEGORY_COUNT=3
SUMMARY_ITEM_WORD_LIMIT=35
SUMMARY_MAX_ITEMS=80
SUMMARY_MAX_CHARS_PER_ITEM=700
OVERALL_CHUNK_SIZE=120
OVERALL_MAX_CHARS_PER_ITEM=500
MODE_BOTH_DELAY_SECONDS=60
BACKFILL_PER_CHANNEL_LIMIT=500
RETENTION_DAYS=1
```

## Report modes (`/mode`)

Default mode is `top_news`.

Only `MODE_CHANGER_ID` user can change mode:
- `/mode` -> show current mode
- `/mode top_news` -> ranked top-priority items only
- `/mode overall_summary` -> overall condensed day summary using all stored posts for yesterday
- `/mode both` -> send `top_news`, wait `MODE_BOTH_DELAY_SECONDS`, then send `overall_summary`

Notes:
- Reports are delivered to all chat IDs in `TARGET_CHAT_IDS` (comma separated).
- Backward compatibility: if `TARGET_CHAT_IDS` is empty, bot falls back to single `TARGET_CHAT_ID`.
- If `MODE_CHANGER_ID` is empty, `/mode` command is disabled.

## Reliability controls

```env
LLM_TIMEOUT_SECONDS=120
LLM_RETRY_BASE_SECONDS=2
LLM_RETRY_MAX_SECONDS=120
LLM_RETRY_MAX_ATTEMPTS=60
TELEGRAM_SEND_RETRY_BASE_SECONDS=2
TELEGRAM_SEND_RETRY_MAX_SECONDS=60
TELEGRAM_SEND_RETRY_MAX_ATTEMPTS=20
```

LLM call behavior:
- Retries timeout, network errors, `429`, and `5xx`.
- Stops after `LLM_RETRY_MAX_ATTEMPTS` and sends a fallback report.

Telegram send behavior:
- Retries transient send failures with exponential backoff.
- Handles `FloodWait` by sleeping the required seconds.

## Mixed-language channels

Yes, channels can be mixed language (English, Vietnamese, etc.).
Use:
- `REPORT_LANGUAGE=English` for English output
- `REPORT_LANGUAGE=Vietnamese` for Vietnamese output

The bot will ingest mixed-language source posts and ask LLM to output the final report in your chosen report language.

## Notes

- `tgcrypto` is intentionally not required in this image to improve cross-platform build reliability (`amd64` and `arm64`). Pyrogram still works without it (slower crypto path).

## Where you read the report

You read it on your main account in:
- DM with your bot (if your user ID is included in `TARGET_CHAT_IDS`), or
- your chosen group (if that group ID is included in `TARGET_CHAT_IDS`).
