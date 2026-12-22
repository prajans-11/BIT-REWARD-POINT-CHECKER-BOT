# BIT Reward Point Checker Bot

![Live Bot Rating](https://img.shields.io/endpoint?url=https%3A%2F%2Fbit-reward-point-checker-bot.vercel.app%2Fapi%2Frating)

A fast, lightweight Telegram bot built for **Bannari Amman Institute of Technology (BIT)** students to check their reward points, redemption history, current balance, and semester redemption deadlines in seconds.

> Built by **Prajan** (2026 Batch) to help fellow college mates save time checking reward points and stay on top of deadlines.

## Features

- **Instant Points Lookup** — Send a roll number to get cumulative points, redeemed points, class average, balance, and status.
- **Live Redemption Deadlines** — Automatically pulls IP 1 / IP 2 deadlines from Google Sheets (with caching and fallback dates).
- **Saved Roll Number** — Remembers a user's last checked roll number for one-tap checks via `/start` and `My Last Report`.
- **5-Star Review & Feedback** — Interactive unchecked 5-star inline rating with `ForceReply` feedback note collection and a live admin dashboard.
- **Admin Tools** — `/stats`, `/exportusers` (CSV), `/broadcast`, `/broadcastreview`, `/reviews`, and `/dbstatus`.

## Tech Stack

| Layer | Technology |
| --- | --- |
| **Language** | Python 3 |
| **Bot Framework** | `python-telegram-bot` (v20.7, async) |
| **Web / Webhook** | FastAPI + Uvicorn (serverless on Vercel) |
| **Database** | MongoDB (`pymongo`) |
| **HTTP Client** | `aiohttp` (async API & Google Sheets CSV fetching) |
| **Config** | `python-dotenv` |

## What I Learned Building This

- Designing and deploying a **webhook-based Telegram bot** on serverless infrastructure (Vercel + FastAPI lifespan/lazy init).
- Managing **async I/O** (`aiohttp`, `asyncio.to_thread`) so external API calls and DB queries stay fast and non-blocking.
- Handling **stateless serverless UX** by storing user state (last roll number, pending feedback notes) in MongoDB instead of memory.
- Building **interactive Telegram UIs** with `InlineKeyboardMarkup`, pagination callbacks, and `ForceReply` input placeholders.
- **Caching live spreadsheet data** safely with graceful fallbacks when upstream sheets fail.
- Operating a real student-facing bot: admin analytics, CSV exports, HTML escaping, rate-limited broadcasts, and collecting user feedback.

## Environment Variables

```env
BOT_TOKEN=your_telegram_bot_token
SHEET_API_URL=your_google_sheet_api_endpoint
MONGO_URI=your_mongodb_connection_string
MONGO_DB=Reward-Bot
WEBHOOK_URL=https://your-app.vercel.app/api/webhook
ADMIN_ID=your_telegram_user_id
```

## Local Run

```bash
pip install -r requirements.txt
uvicorn api.bot:app --reload
```
