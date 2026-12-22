# api/bot.py

import os
import aiohttp
import asyncio
import json
import csv
import io
import html
from fastapi import FastAPI, Request
from fastapi.responses import Response
from datetime import datetime, timedelta
from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ForceReply,
    BotCommand,
    BotCommandScopeDefault,
    BotCommandScopeChat,
)
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters
)
from dotenv import load_dotenv
from contextlib import asynccontextmanager

# local imports
from api.models import (
    upsert_user,
    create_user_if_missing,
    save_report,
    get_last_report,
    upsert_review_rating,
    upsert_review_note,
    get_user_review,
    get_rating_summary,
    set_awaiting_review_note,
    is_awaiting_review_note,
    mark_update_processed,
)

# --- Load environment variables ---
load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN")
SHEET_API_URL = os.getenv("SHEET_API_URL", "")
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "https://bit-reward-point-checker-bot.vercel.app/api/webhook")   
PORT = int(os.environ.get("PORT", 5000))
ADMIN_ID = int(os.getenv("ADMIN_ID", "7679681280"))

if not BOT_TOKEN:
    # Fail gracefully in serverless logs — don't crash deployment immediately
    print("WARNING: BOT_TOKEN is not set. Bot will not initialize properly until BOT_TOKEN is provided.")

# --- Telegram Bot ---
app_bot = None
APP_BOT_INITIALIZED = False
if BOT_TOKEN:
    app_bot = ApplicationBuilder().token(BOT_TOKEN).build()

def get_main_keyboard(user_id=None):
    keyboard = [
        [KeyboardButton("🔍 Check Points"), KeyboardButton("🕒 My Last Report")],
        [KeyboardButton("⭐ Rate Bot")]
    ]
    if user_id is not None and int(user_id) == ADMIN_ID:
        keyboard.append([KeyboardButton("📊 Stats"), KeyboardButton("⭐ Reviews")])
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

async def setup_bot_menus(bot):
    user_commands = [
        BotCommand("start", "Start the bot & check saved roll"),
        BotCommand("lastreport", "View your last reward points report"),
        BotCommand("review", "Rate the bot & share feedback"),
        BotCommand("cancel", "Cancel current action"),
    ]
    admin_commands = user_commands + [
        BotCommand("stats", "View user stats dashboard"),
        BotCommand("reviews", "View bot ratings & feedback"),
        BotCommand("broadcast", "Broadcast a news message to all users"),
        BotCommand("broadcastreview", "Send 5-star review request to all users"),
        BotCommand("exportusers", "Export users database as CSV"),
        BotCommand("dbstatus", "Check database connection status"),
    ]
    await bot.set_my_commands(user_commands, scope=BotCommandScopeDefault())
    await bot.set_my_commands(admin_commands, scope=BotCommandScopeChat(chat_id=ADMIN_ID))

# --- Helper to ignore bots ---
def is_bot(user):
    return getattr(user, "is_bot", False)

# ======================== TELEGRAM HANDLERS ========================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user):
        return
    now = datetime.utcnow()
    await create_user_if_missing(user.id, user.username, now)
    
    # Check if user has a saved roll number in DB
    try:
        from api.db import get_collection
        import asyncio
        users_col = get_collection("users")
        doc = await asyncio.to_thread(users_col.find_one, {"user_id": int(user.id)})
        last_roll = doc.get("last_roll") if doc else None
    except Exception:
        last_roll = None
        
    reply_markup = get_main_keyboard(user.id)
    
    if last_roll:
        inline_kb = [
            [
                InlineKeyboardButton(f"📊 Check {last_roll}", callback_data=f"check_saved_{last_roll}"),
                InlineKeyboardButton("✏️ Different Roll", callback_data="check_another")
            ]
        ]
        inline_markup = InlineKeyboardMarkup(inline_kb)
        try:
            await update.message.reply_html(
                f"👋 <b>Welcome back, {user.first_name}!</b>\n\n"
                f"I found your saved Roll Number: <code>{last_roll}</code>\n\n"
                f"Would you like to check your points for this roll number?",
                reply_markup=reply_markup
            )
            await update.message.reply_html(
                "👇 Choose an action below:",
                reply_markup=inline_markup
            )
        except Exception:
            pass
    else:
        try:
            await update.message.reply_html(
                f"👋 <b>Welcome to BIT Reward Point Checker, {user.first_name}!</b>\n\n"
                f"Keep track of your reward points, redemptions, and current balance easily.\n\n"
                f"📝 <i>Please send your Roll Number (e.g. <code>7376221CS259</code>) to fetch your report.</i>",
                reply_markup=reply_markup
            )
        except Exception:
            pass

async def get_stats_message_and_keyboard(page: int):
    from api.db import get_collection
    import asyncio
    
    users_col = get_collection("users")
    total_users = await asyncio.to_thread(users_col.count_documents, {})
    
    page_size = 10
    total_pages = max(1, (total_users + page_size - 1) // page_size)
    
    # Clamp page
    if page < 1:
        page = 1
    elif page > total_pages:
        page = total_pages
        
    skip = (page - 1) * page_size
    users = await asyncio.to_thread(
        lambda: list(users_col.find({}).sort("last_seen", -1).skip(skip).limit(page_size))
    )
    
    msg_text = f"📊 <b>Admin Stats Dashboard</b>\n"
    msg_text += f"👥 <b>Total Users:</b> <code>{total_users}</code>\n"
    msg_text += f"───────────────────\n"
    msg_text += f"👤 <b>Recent Users (Page {page}/{total_pages}):</b>\n\n"
    
    for idx, u in enumerate(users, start=skip + 1):
        username = u.get("username")
        username_str = f"@{username}" if username else f"ID: {u.get('user_id')}"
        last_seen = u.get("last_seen")
        last_seen_str = last_seen.strftime("%b %d, %H:%M") if last_seen else "Unknown"
        total_reqs = u.get("total_requests", 0)
        
        last_rep = u.get("last_report")
        last_roll = u.get("last_roll")
        if last_rep:
            name = last_rep.get("studentName", "-")
            roll = last_rep.get("roll", "-")
            checked_str = f"{roll} ({name})"
        elif last_roll:
            checked_str = f"{last_roll}"
        else:
            checked_str = "None"
            
        msg_text += (
            f"<b>{idx}. {username_str}</b>\n"
            f" ├ 🕒 Last seen: <code>{last_seen_str}</code>\n"
            f" ├ 📈 Requests: <code>{total_reqs}</code>\n"
            f" └ 🔍 Checked: <code>{checked_str}</code>\n\n"
        )
        
    # Build inline keyboard for navigation
    keyboard = []
    nav_row = []
    
    if page > 1:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"stats_page_{page-1}"))
    
    nav_row.append(InlineKeyboardButton(f"📄 {page}/{total_pages}", callback_data="stats_noop"))
    
    if page < total_pages:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"stats_page_{page+1}"))
        
    keyboard.append(nav_row)
    markup = InlineKeyboardMarkup(keyboard)
    
    return msg_text, markup

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user) or user.id != ADMIN_ID:
        await update.message.reply_text("❌ You are not authorized.")
        return
    try:
        msg_text, markup = await get_stats_message_and_keyboard(page=1)
        await update.message.reply_html(msg_text, reply_markup=markup)
    except Exception as e:
        await update.message.reply_text(f"⚠️ DB/Stats error: {e}")

async def export_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user) or user.id != ADMIN_ID:
        await update.message.reply_text("❌ You are not authorized.")
        return
    try:
        from api.db import get_collection
        import asyncio
        import io
        import csv
        
        users_col = get_collection("users")
        users = await asyncio.to_thread(lambda: list(users_col.find({})))
        
        # Build CSV in memory
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["User ID", "Username", "Last Seen", "Total Requests", "Last Roll", "Last Name", "Last Balance"])
        
        for u in users:
            last_rep = u.get("last_report") or {}
            writer.writerow([
                u.get("user_id"),
                u.get("username") or "",
                u.get("last_seen"),
                u.get("total_requests", 0),
                last_rep.get("roll") or "",
                last_rep.get("studentName") or "",
                last_rep.get("balance") or 0
            ])
            
        output.seek(0)
        # Send as document
        bio = io.BytesIO(output.getvalue().encode('utf-8'))
        bio.name = "users_report.csv"
        await context.bot.send_document(
            chat_id=update.effective_chat.id,
            document=bio,
            filename="users_report.csv",
            caption=f"📊 Current User Database Report ({len(users)} users)"
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Export failed: {e}")

async def broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user) or user.id != ADMIN_ID:
        await update.message.reply_text("❌ You are not authorized to use this command.")
        return
    msg = " ".join(context.args)
    if not msg:
        await update.message.reply_text("❌ Please provide a message to broadcast.")
        return
    try:
        from api.db import get_collection
        users_col = get_collection("users")
        # fetch unique user ids to prevent duplicate sends (1 attempt per user, no retries)
        raw_ids = await asyncio.to_thread(users_col.distinct, "user_id")
        user_ids = [int(uid) for uid in raw_ids if uid is not None]
    except Exception:
        await update.message.reply_text("⚠️ DB error. Set MONGO_URI and ensure access to enable broadcast.")
        return

    sem = asyncio.Semaphore(10)

    async def _send_one(uid: int) -> bool:
        async with sem:
            try:
                await context.bot.send_message(chat_id=uid, text=f"📢 Broadcast:\n{msg}")
                return True
            except Exception:
                return False

    results = await asyncio.gather(*(_send_one(uid) for uid in user_ids))
    sent_count = sum(1 for ok in results if ok)
    failed_count = len(results) - sent_count
    await update.message.reply_text(
        f"✅ Message sent to {sent_count} unique users."
        + (f" ({failed_count} failed/blocked)" if failed_count else "")
    )

# ======================== REVIEW & FEEDBACK FLOW ========================

def build_review_message(selected_rating=None, note=None):
    text = (
        "<b>Hey mate! 👋</b>\n\n"
        "Thank you so much for using my bot! I really hope you're happy with it "
        "and found it fast enough to check your reward points. ⚡\n\n"
        "Please rate the bot out of 5 below so I can see how helpful it has been, "
        "and feel free to share a small note or feedback!\n\n"
        "— <b>Your BIT boy, Prajan</b> (2026 passed out) 🎓\n"
        "<i>Wishing you a successful education and the very best placement! 🌟</i>"
    )
    if selected_rating:
        filled = "★" * selected_rating + "☆" * (5 - selected_rating)
        text += f"\n\n✅ <b>Your rating:</b> {selected_rating}/5  {filled}"
    else:
        text += "\n\n👇 <i>Tap a star below to rate:</i>"
    if note:
        safe_note = html.escape(note)
        text += f"\n📝 <b>Your note:</b> <i>{safe_note}</i>"
    return text

def build_review_keyboard(selected_rating=0, has_note=False):
    stars_row = [
        InlineKeyboardButton(
            "★" if i <= selected_rating else "☆",
            callback_data=f"rate_{i}"
        )
        for i in range(1, 6)
    ]
    note_label = "✏️ Edit Feedback Note" if has_note else "📝 Add Feedback Note"
    return InlineKeyboardMarkup([
        stars_row,
        [InlineKeyboardButton(note_label, callback_data="add_review_note")]
    ])

async def review_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user):
        return
    existing = await get_user_review(user.id)
    rating = (existing.get("rating") or 0) if existing else 0
    note = existing.get("note") if existing else None
    await update.message.reply_html(
        build_review_message(selected_rating=rating or None, note=note),
        reply_markup=build_review_keyboard(selected_rating=rating, has_note=bool(note))
    )

async def broadcast_review(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user) or user.id != ADMIN_ID:
        await update.message.reply_text("❌ You are not authorized to use this command.")
        return
    try:
        from api.db import get_collection
        users_col = get_collection("users")
        # fetch unique user ids so nobody receives duplicate review messages
        raw_ids = await asyncio.to_thread(users_col.distinct, "user_id")
        user_ids = [int(uid) for uid in raw_ids if uid is not None]
    except Exception:
        await update.message.reply_text("⚠️ DB error. Set MONGO_URI and ensure access to enable broadcast.")
        return

    msg_text = build_review_message(selected_rating=None, note=None)
    reply_markup = build_review_keyboard(selected_rating=0, has_note=False)

    sem = asyncio.Semaphore(10)

    async def _send_one(uid: int) -> bool:
        async with sem:
            try:
                await context.bot.send_message(
                    chat_id=uid,
                    text=msg_text,
                    parse_mode="HTML",
                    reply_markup=reply_markup
                )
                return True
            except Exception:
                return False

    results = await asyncio.gather(*(_send_one(uid) for uid in user_ids))
    sent_count = sum(1 for ok in results if ok)
    failed_count = len(results) - sent_count

    await update.message.reply_text(
        f"✅ Review request sent to {sent_count} unique users."
        + (f" ({failed_count} failed/blocked)" if failed_count else "")
    )

async def get_reviews_message_and_keyboard(page: int):
    from api.db import get_collection

    reviews_col = get_collection("reviews")
    all_reviews = await asyncio.to_thread(
        lambda: list(reviews_col.find({}).sort("updated_at", -1))
    )

    total_reviews = len(all_reviews)
    ratings = [r["rating"] for r in all_reviews if isinstance(r.get("rating"), int) and 1 <= r["rating"] <= 5]
    avg_rating = (sum(ratings) / len(ratings)) if ratings else 0.0

    counts = {i: 0 for i in range(1, 6)}
    for val in ratings:
        counts[val] += 1

    msg_text = "⭐ <b>Bot Reviews Dashboard</b>\n"
    msg_text += f"📝 <b>Total Responses:</b> <code>{total_reviews}</code>\n"
    msg_text += f"📊 <b>Average Rating:</b> <code>{avg_rating:.2f} / 5.00</code> ({len(ratings)} rated)\n"
    if ratings:
        dist = " • ".join(f"{s}★:{counts[s]}" for s in range(5, 0, -1))
        msg_text += f"📈 <b>Breakdown:</b> {dist}\n"
    msg_text += "───────────────────\n"

    page_size = 8
    total_pages = max(1, (total_reviews + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))

    if not all_reviews:
        msg_text += "\n<i>No reviews submitted yet.</i>"
    else:
        skip = (page - 1) * page_size
        page_items = all_reviews[skip:skip + page_size]
        msg_text += f"💬 <b>Reviews (Page {page}/{total_pages}):</b>\n\n"
        for idx, r in enumerate(page_items, start=skip + 1):
            uname = r.get("username")
            fname = r.get("first_name")
            if uname:
                who = f"@{html.escape(uname)}"
            elif fname:
                who = f"{html.escape(fname)} (ID: {r.get('user_id')})"
            else:
                who = f"ID: {r.get('user_id')}"

            rating_val = r.get("rating")
            if isinstance(rating_val, int) and 1 <= rating_val <= 5:
                stars_str = "★" * rating_val + "☆" * (5 - rating_val) + f" ({rating_val}/5)"
            else:
                stars_str = "Not rated"

            note = r.get("note")
            note_str = f"<i>{html.escape(note)}</i>" if note else "<i>—</i>"

            updated_at = r.get("updated_at")
            time_str = updated_at.strftime("%b %d, %H:%M") if updated_at else "Unknown"

            msg_text += (
                f"<b>{idx}. {who}</b>\n"
                f" ├ ⭐ {stars_str}\n"
                f" ├ 💬 {note_str}\n"
                f" └ 🕒 <code>{time_str}</code>\n\n"
            )

    nav_row = []
    if page > 1:
        nav_row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"reviews_page_{page-1}"))
    nav_row.append(InlineKeyboardButton(f"📄 {page}/{total_pages}", callback_data="reviews_noop"))
    if page < total_pages:
        nav_row.append(InlineKeyboardButton("Next ▶️", callback_data=f"reviews_page_{page+1}"))

    return msg_text, InlineKeyboardMarkup([nav_row])

async def reviews_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user) or user.id != ADMIN_ID:
        await update.message.reply_text("❌ You are not authorized.")
        return
    try:
        msg_text, markup = await get_reviews_message_and_keyboard(page=1)
        await update.message.reply_html(msg_text, reply_markup=markup)
    except Exception as e:
        await update.message.reply_text(f"⚠️ DB/Reviews error: {e}")

# Fallback/default dates in case sheet fetching fails
DEFAULT_REDEMPTION_DATES = {
    "S7": {"ip1": "29.08.2026", "ip2": "17.10.2026"},
    "S5": {"ip1": "29.08.2026", "ip2": "17.10.2026"},
    "S3": {"ip1": "31.08.2026", "ip2": "23.10.2026"},
    "S1": {"ip1": "Not scheduled (-)", "ip2": "Not scheduled (-)"}
}

# Cache structure
_dates_cache = None
_cache_expiry = None
CACHE_DURATION = timedelta(minutes=10)

DETAILS_SHEET_CSV_URL = "https://docs.google.com/spreadsheets/d/1w6OQ5E0Gus-3eaSErrB3TSBof2MxBwkkHz4X5Hcx-2w/export?format=csv&gid=409527497"

async def fetch_live_redemption_dates():
    global _dates_cache, _cache_expiry
    now = datetime.utcnow()
    
    if _dates_cache and _cache_expiry and now < _cache_expiry:
        return _dates_cache
        
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(DETAILS_SHEET_CSV_URL, timeout=10) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP Status {resp.status}")
                csv_text = await resp.text()
                
        # Parse CSV
        reader = csv.reader(io.StringIO(csv_text))
        rows = list(reader)
        
        sem_row_idx = -1
        sem_cols = {}
        
        for r_idx, row in enumerate(rows):
            row_cleaned = [c.strip() for c in row]
            if "Redemption Dates" in row_cleaned:
                sem_row_idx = r_idx
                start_col = row_cleaned.index("Redemption Dates") + 1
                for c_idx in range(start_col, len(row_cleaned)):
                    val = row_cleaned[c_idx].upper()
                    if val in ["S7", "S5", "S3", "S1"]:
                        sem_cols[val] = c_idx
                break
                
        if sem_row_idx == -1 or not sem_cols:
            raise ValueError("Could not locate 'Redemption Dates' row or sem columns in CSV")
            
        ip1_row = None
        ip2_row = None
        
        for row in rows:
            row_cleaned = [c.strip() for c in row]
            if any("Last Day for IP 1" in cell or "IP 1 Redemption" in cell for cell in row_cleaned):
                ip1_row = row_cleaned
            elif any("Last Day for IP 2" in cell or "IP 2 Redemption" in cell for cell in row_cleaned):
                ip2_row = row_cleaned
                
        if not ip1_row or not ip2_row:
            raise ValueError("Could not find IP 1 or IP 2 deadline rows in CSV")
            
        # Extract dates
        new_dates = {}
        for sem in ["S7", "S5", "S3", "S1"]:
            col_idx = sem_cols.get(sem)
            if col_idx is not None and col_idx < len(ip1_row) and col_idx < len(ip2_row):
                ip1_val = ip1_row[col_idx].strip() if ip1_row[col_idx] and ip1_row[col_idx].strip() != "-" else "Not scheduled (-)"
                ip2_val = ip2_row[col_idx].strip() if ip2_row[col_idx] and ip2_row[col_idx].strip() != "-" else "Not scheduled (-)"
                new_dates[sem] = {
                    "ip1": ip1_val,
                    "ip2": ip2_val
                }
            else:
                new_dates[sem] = {
                    "ip1": "Not scheduled (-)" if sem == "S1" else DEFAULT_REDEMPTION_DATES[sem]["ip1"],
                    "ip2": "Not scheduled (-)" if sem == "S1" else DEFAULT_REDEMPTION_DATES[sem]["ip2"]
                }
                
        _dates_cache = new_dates
        _cache_expiry = now + CACHE_DURATION
        print("Successfully updated redemption dates from live Google Sheet CSV.")
        return _dates_cache
        
    except Exception as e:
        print(f"Error fetching live redemption dates: {e}. Using cached/fallback dates.")
        if _dates_cache:
            return _dates_cache
        return DEFAULT_REDEMPTION_DATES

async def get_redemption_dates(year):
    # Convert year to string and clean it
    yr_str = str(year).strip().upper()
    
    # Fetch current dates mapping
    dates_map = await fetch_live_redemption_dates()
    
    # Mapping based on semester / year
    if yr_str in ["IV", "4", "4TH"]:
        sem = "S7"
    elif yr_str in ["III", "3", "3RD"]:
        sem = "S5"
    elif yr_str in ["II", "2", "2ND", "II L", "II-L", "2 L", "2-L", "IIL"]:
        sem = "S3"
    elif yr_str in ["I", "1", "1ST"]:
        sem = "S1"
    else:
        return None
        
    dates = dates_map.get(sem)
    if not dates:
        return None
        
    return {
        "sem": sem,
        "ip1": dates.get("ip1", "Not scheduled (-)"),
        "ip2": dates.get("ip2", "Not scheduled (-)")
    }

async def format_report(data):
    # Emojis for status
    status = data.get('status', '-').strip()
    status_lower = status.lower()
    
    if "pass" in status_lower or "active" in status_lower:
        status_emoji = "✅"
    elif "fail" in status_lower or "inactive" in status_lower:
        status_emoji = "❌"
    elif "warn" in status_lower or "suspend" in status_lower:
        status_emoji = "⚠️"
    else:
        status_emoji = "ℹ️"
    
    html = (
        f"💳 <b>𝗥𝗘𝗪𝗔𝗥𝗗 𝗣𝗢𝗜𝗡𝗧𝗦 🚀</b>\n"
        f"───────────────────\n"
        f"👤 <b>Student:</b> {data.get('studentName', '-')}\n"
        f"🆔 <b>Roll No:</b> <code>{data.get('roll', '-')}</code>\n"
        f"🏢 <b>Dept:</b> {data.get('department', '-')} ({data.get('year', '-')} Year)\n"
        f"🤝 <b>Mentor:</b> {data.get('mentor', '-')}\n\n"
        
        f"📊 <b>𝗣𝗢𝗜𝗡𝗧𝗦 𝗦𝗨𝗠𝗠𝗔𝗥𝗬</b>\n"
        f" ├ 🌟 <b>Cumulative:</b> <code>{data.get('cumPoints', 0)}</code> pts\n"
        f" ├ 🛍️ <b>Redeemed:</b> <code>{data.get('redeemed', 0)}</code> pts\n"
        f" ├ 📈 <b>Class Average:</b> <code>{data.get('yearAvg', 0)}</code> pts\n"
        f" └ 💰 <b>Balance:</b> <b>{data.get('balance', 0)}</b> pts • {status_emoji} <b>{status}</b>\n\n"
    )
    
    redemption = await get_redemption_dates(data.get('year'))
    if redemption:
        html += (
            f"📅 <b>𝗥𝗘𝗗𝗘𝗠𝗣𝗧𝗜𝗢𝗡 𝗗𝗘𝗔𝗗𝗟𝗜𝗡𝗘𝗦 ({redemption['sem']})</b>\n"
            f" ├ ⏳ <b>IP 1 Limit:</b> <code>{redemption['ip1']}</code>\n"
            f" └ ⌛ <b>IP 2 Limit:</b> <code>{redemption['ip2']}</code>\n\n"
        )
        
    html += "───────────────────"
    return html

async def fetch_and_send_report(chat_id: int, user, roll: str, context: ContextTypes.DEFAULT_TYPE, reply_to_message_id: int = None):
    try:
        wait_msg = await context.bot.send_message(chat_id=chat_id, text="⏳ Fetching your data...", reply_to_message_id=reply_to_message_id)
    except Exception:
        wait_msg = None

    if not SHEET_API_URL:
        msg_text = "❌ SHEET_API_URL is not configured."
        if wait_msg:
            await wait_msg.edit_text(msg_text)
        else:
            await context.bot.send_message(chat_id=chat_id, text=msg_text)
        return

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(SHEET_API_URL.rstrip("/"), params={"rollNo": roll}, timeout=15) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    raise RuntimeError(f"Upstream {resp.status}: {text[:200]}")
                data = await resp.json()
    except Exception as e:
        msg_text = f"❌ Error calling API: {e}"
        if wait_msg:
            await wait_msg.edit_text(msg_text)
        else:
            await context.bot.send_message(chat_id=chat_id, text=msg_text)
        return

    if not data.get("success"):
        msg_text = "❌ " + (data.get("error") or "Student not found.")
        if wait_msg:
            await wait_msg.edit_text(msg_text)
        else:
            await context.bot.send_message(chat_id=chat_id, text=msg_text)
        return

    # save report in mongo
    try:
        await save_report(user.id, roll, data["data"])
    except Exception as e:
        msg_text = f"❌ DB error: {e}"
        if wait_msg:
            await wait_msg.edit_text(msg_text)
        else:
            await context.bot.send_message(chat_id=chat_id, text=msg_text)
        return

    # Format and send report
    keyboard = [
        [
            InlineKeyboardButton("Check another roll", callback_data="check_another"),
            InlineKeyboardButton("Contact Admin", url="https://t.me/testbitbot1")
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    try:
        if wait_msg:
            await wait_msg.edit_text(text=await format_report(data["data"]), parse_mode="HTML", reply_markup=reply_markup)
        else:
            await context.bot.send_message(chat_id=chat_id, text=await format_report(data["data"]), parse_mode="HTML", reply_markup=reply_markup)
    except Exception:
        pass

async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user

    if query.data.startswith("rate_"):
        try:
            rating = int(query.data.split("rate_")[1])
            if rating < 1 or rating > 5:
                raise ValueError("Invalid rating")
        except Exception:
            await query.answer("Invalid rating.", show_alert=True)
            return

        await upsert_review_rating(user.id, user.username, user.first_name, rating)
        existing = await get_user_review(user.id)
        note = existing.get("note") if existing else None
        await query.answer(f"Thanks! You rated {rating}/5 ⭐")
        try:
            await query.message.edit_text(
                text=build_review_message(selected_rating=rating, note=note),
                parse_mode="HTML",
                reply_markup=build_review_keyboard(selected_rating=rating, has_note=bool(note))
            )
        except Exception:
            pass
        return

    if query.data == "add_review_note":
        await query.answer()
        await set_awaiting_review_note(user.id, True)
        await query.message.reply_html(
            "📝 <b>Share a small note / feedback!</b>\n\n"
            "Type your feedback in the message bar below and tap <b>Send</b> 👇\n"
            "Your feedback means a lot to Prajan! 🙌\n\n"
            "<i>(Send /cancel if you want to skip.)</i>",
            reply_markup=ForceReply(
                selective=True,
                input_field_placeholder="Write your feedback note here..."
            )
        )
        return

    if query.data == "cancel_review_note":
        await query.answer("Cancelled")
        await set_awaiting_review_note(user.id, False)
        try:
            await query.message.edit_text("❌ Feedback note cancelled.")
        except Exception:
            pass
        return

    await query.answer()
    if query.data == "check_another":
        await query.message.reply_html("📩 Please send your Roll Number (e.g. <code>7376221CS259</code>) to fetch your report.")
    elif query.data.startswith("check_saved_"):
        roll = query.data.split("check_saved_")[1]
        await fetch_and_send_report(update.effective_chat.id, query.from_user, roll, context)
    elif query.data.startswith("stats_page_"):
        if query.from_user.id != ADMIN_ID:
            # We don't edit the message for unauthorized users; just send them an alert
            await context.bot.send_message(chat_id=update.effective_chat.id, text="❌ You are not authorized to view admin stats.")
            return
        page = int(query.data.split("stats_page_")[1])
        try:
            msg_text, markup = await get_stats_message_and_keyboard(page)
            await query.message.edit_text(text=msg_text, parse_mode="HTML", reply_markup=markup)
        except Exception as e:
            print(f"Error handling stats page callback: {e}")
    elif query.data == "stats_noop":
        pass
    elif query.data.startswith("reviews_page_"):
        if query.from_user.id != ADMIN_ID:
            await context.bot.send_message(chat_id=update.effective_chat.id, text="❌ You are not authorized to view reviews.")
            return
        page = int(query.data.split("reviews_page_")[1])
        try:
            msg_text, markup = await get_reviews_message_and_keyboard(page)
            await query.message.edit_text(text=msg_text, parse_mode="HTML", reply_markup=markup)
        except Exception as e:
            print(f"Error handling reviews page callback: {e}")
    elif query.data == "reviews_noop":
        pass

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user):
        return
    text = update.message.text.strip()
    if not text:
        return
        
    if text == "🔍 Check Points":
        await set_awaiting_review_note(user.id, False)
        await update.message.reply_html(
            "📩 Please send your Roll Number (e.g. <code>7376221CS259</code>) to fetch your report."
        )
        return
    elif text == "🕒 My Last Report":
        await set_awaiting_review_note(user.id, False)
        await last_report(update, context)
        return
    elif text == "⭐ Rate Bot":
        await set_awaiting_review_note(user.id, False)
        await review_command(update, context)
        return
    elif text == "📊 Stats" and user.id == ADMIN_ID:
        await set_awaiting_review_note(user.id, False)
        await stats(update, context)
        return
    elif text == "⭐ Reviews" and user.id == ADMIN_ID:
        await set_awaiting_review_note(user.id, False)
        await reviews_dashboard(update, context)
        return

    # If the user clicked "Add Feedback Note", capture this message as their review note
    if await is_awaiting_review_note(user.id):
        await upsert_review_note(user.id, user.username, user.first_name, text)
        await set_awaiting_review_note(user.id, False)
        existing = await get_user_review(user.id)
        rating = existing.get("rating") if existing else None
        rating_line = f"\n⭐ Rating: <b>{rating}/5</b>" if rating else "\n<i>Tip: You can also tap a star on the message above to rate out of 5!</i>"
        await update.message.reply_html(
            "🙏 <b>Thank you so much for your feedback, mate!</b>\n"
            f"Your note has been saved.{rating_line}\n\n"
            "Wishing you a successful education and the very best placement! 🌟",
            reply_markup=get_main_keyboard(user.id)
        )
        # Notify admin about the new feedback
        try:
            who = f"@{html.escape(user.username)}" if user.username else f"{html.escape(user.first_name or 'User')} (ID: {user.id})"
            stars = f"{'★' * rating}{'☆' * (5 - rating)} ({rating}/5)" if rating else "Not rated yet"
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"💌 <b>New Bot Feedback Received!</b>\n\n"
                    f"👤 <b>From:</b> {who}\n"
                    f"⭐ <b>Rating:</b> {stars}\n"
                    f"📝 <b>Note:</b> <i>{html.escape(text)}</i>"
                ),
                parse_mode="HTML"
            )
        except Exception:
            pass
        return

    await fetch_and_send_report(update.effective_chat.id, user, text, context, reply_to_message_id=update.message.message_id)

async def last_report(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user):
        return
    data = await get_last_report(user.id)
    if not data:
        await update.message.reply_text("❌ No previous report found. Send your roll number first.")
        return
    keyboard = [
        [
            InlineKeyboardButton("Check another roll", callback_data="check_another"),
            InlineKeyboardButton("Contact Admin", url="https://t.me/testbitbot1")
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text(await format_report(data), parse_mode="HTML", reply_markup=reply_markup)

async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if is_bot(user):
        return
    if await is_awaiting_review_note(user.id):
        await set_awaiting_review_note(user.id, False)
        await update.message.reply_text("❌ Feedback note cancelled.", reply_markup=get_main_keyboard(user.id))
    else:
        await update.message.reply_text("Nothing to cancel.", reply_markup=get_main_keyboard(user.id))

# Register handlers only if bot is initialized
if app_bot is not None:
    app_bot.add_handler(CommandHandler("start", start))
    app_bot.add_handler(CommandHandler("stats", stats))
    app_bot.add_handler(CommandHandler("exportusers", export_users))
    app_bot.add_handler(CommandHandler("broadcast", broadcast))
    app_bot.add_handler(CommandHandler("broadcastreview", broadcast_review))
    app_bot.add_handler(CommandHandler("reviews", reviews_dashboard))
    app_bot.add_handler(CommandHandler("review", review_command))
    app_bot.add_handler(CommandHandler("cancel", cancel_command))
    app_bot.add_handler(CommandHandler("lastreport", last_report))
    app_bot.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), handle_message))
    app_bot.add_handler(CallbackQueryHandler(button_callback))
    # /dbstatus command to diagnose DB connectivity
    async def dbstatus(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if is_bot(update.effective_user) or update.effective_user.id != ADMIN_ID:
            await update.message.reply_text("❌ You are not authorized.")
            return
        try:
            from api.db import ping_db_sync, get_collection
            import asyncio
            pong = await asyncio.to_thread(ping_db_sync)
            users_col = get_collection("users")
            total = await asyncio.to_thread(users_col.count_documents, {})
            await update.message.reply_text(f"✅ DB OK: {pong}. Users: {total}")
        except Exception as e:
            await update.message.reply_text(f"❌ DB error: {e}")
    app_bot.add_handler(CommandHandler("dbstatus", dbstatus))
    # swallow errors so serverless loop shutdown doesn't bubble up
    async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
        try:
            err = getattr(context, "error", None)
            print("Telegram handler error:", err)
        except Exception:
            pass
    app_bot.add_error_handler(on_error)

# ======================== FASTAPI app with lifespan ========================

@asynccontextmanager
async def lifespan(app: FastAPI):
    # do not crash if MONGO not present — raise clear message instead
    from api.db import get_db
    try:
        _ = get_db()  # verifies connection
    except Exception as e:
        print("DB connection failed at startup:", e)
        # allow function to still boot (so we can see logs), but return early
    # initialize telegram bot and set webhook only if token present
    try:
        global APP_BOT_INITIALIZED
        if app_bot is not None and not APP_BOT_INITIALIZED:
            await app_bot.initialize()
            APP_BOT_INITIALIZED = True
        if BOT_TOKEN and WEBHOOK_URL and app_bot is not None:
            await app_bot.bot.set_webhook(WEBHOOK_URL)
            print("Bot webhook set to", WEBHOOK_URL)
            try:
                await setup_bot_menus(app_bot.bot)
                print("Bot command menus configured for user and admin scopes")
            except Exception as menu_err:
                print("Menu setup error:", menu_err)
        else:
            print("Skipping set_webhook because BOT_TOKEN or WEBHOOK_URL missing")
    except Exception as e:
        print("Telegram init error:", e)
    yield
    # no DB pool to close (motor handles connections), but we include cleanups if necessary

app = FastAPI(lifespan=lifespan)

# root route for quick test
@app.get("/")
async def home():
    return {"status": "running", "message": "Vercel FastAPI Telegram Bot ✅"}

# webhook endpoint
@app.post("/api/webhook")
async def telegram_webhook(request: Request):
    if app_bot is None:
        return {"status": "error", "message": "BOT_TOKEN not configured"}, 500
    # Ensure lazy initialization in case startup lifecycle didn't run yet in serverless
    global APP_BOT_INITIALIZED
    if not APP_BOT_INITIALIZED:
        try:
            await app_bot.initialize()
            APP_BOT_INITIALIZED = True
        except Exception as e:
            return {"status": "error", "message": f"Bot init failed: {e}"}, 500
    try:
        data = await request.json()
    except Exception:
        return {"status": "bad request"}, 400
    update = Update.de_json(data, app_bot.bot)
    # Deduplicate Telegram webhook retries (e.g. if a broadcast takes > timeout)
    is_new = await mark_update_processed(update.update_id)
    if not is_new:
        return {"status": "duplicate_skipped"}
    # Await processing to keep the event loop alive in serverless
    await app_bot.process_update(update)
    return {"status": "ok"}

# convenience GET to verify webhook URL in a browser
@app.get("/api/webhook")
async def webhook_info():
    return {"status": "ok", "message": "Send POST requests from Telegram to this endpoint"}

# public anonymous rating stats (Shields.io endpoint compatible)
@app.get("/api/rating")
async def rating_json():
    summary = await get_rating_summary()
    count = summary["count"]
    avg = summary["average"]
    if count == 0:
        msg = "No ratings yet"
        color = "lightgrey"
    else:
        word = "rating" if count == 1 else "ratings"
        msg = f"{avg:.1f}/5 ★ ({count} {word})"
        if avg >= 4.0:
            color = "brightgreen"
        elif avg >= 3.0:
            color = "yellowgreen"
        elif avg >= 2.0:
            color = "orange"
        else:
            color = "red"
    return {
        "schemaVersion": 1,
        "label": "bot rating",
        "message": msg,
        "color": color,
        "average": avg,
        "count": count,
    }

# direct SVG live rating badge for GitHub README
@app.get("/api/rating-badge.svg")
async def rating_badge_svg():
    summary = await get_rating_summary()
    count = summary["count"]
    avg = summary["average"]
    label = "Bot Rating"
    if count == 0:
        value = "No ratings yet"
        color = "#9f9f9f"
    else:
        word = "review" if count == 1 else "reviews"
        value = f"{avg:.1f}/5 ★ ({count} {word})"
        if avg >= 4.0:
            color = "#2ea44f"
        elif avg >= 3.0:
            color = "#97ca00"
        elif avg >= 2.0:
            color = "#fe7d37"
        else:
            color = "#e05d44"

    safe_label = html.escape(label)
    safe_value = html.escape(value)
    label_w = max(72, len(label) * 7 + 16)
    value_w = max(92, len(value) * 7 + 20)
    total_w = label_w + value_w
    label_x = label_w / 2
    value_x = label_w + value_w / 2

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{total_w}" height="24" role="img" aria-label="{safe_label}: {safe_value}">'
        f'<linearGradient id="s" x2="0" y2="100%">'
        f'<stop offset="0" stop-color="#bbb" stop-opacity=".1"/>'
        f'<stop offset="1" stop-opacity=".1"/>'
        f'</linearGradient>'
        f'<clipPath id="r"><rect width="{total_w}" height="24" rx="4" fill="#fff"/></clipPath>'
        f'<g clip-path="url(#r)">'
        f'<rect width="{label_w}" height="24" fill="#24292e"/>'
        f'<rect x="{label_w}" width="{value_w}" height="24" fill="{color}"/>'
        f'<rect width="{total_w}" height="24" fill="url(#s)"/>'
        f'</g>'
        f'<g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" font-size="11.5" font-weight="600">'
        f'<text x="{label_x}" y="16">{safe_label}</text>'
        f'<text x="{value_x}" y="16">{safe_value}</text>'
        f'</g>'
        f'</svg>'
    )
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=300, s-maxage=300"}
    )

# Vercel detects ASGI apps by the exported `app` variable; no extra handler needed.

# local dev support
if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
