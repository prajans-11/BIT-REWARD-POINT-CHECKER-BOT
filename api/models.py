# api/models.py
from datetime import datetime
from typing import Optional
import asyncio
from pymongo.errors import DuplicateKeyError
from api.db import get_collection

async def upsert_user(user_id: int, username: Optional[str], last_seen: datetime, last_report: dict = None):
    query = {"user_id": int(user_id)}
    update = {
        "$set": {"username": username, "last_seen": last_seen},
        "$inc": {"total_requests": 1}
    }
    if last_report is not None:
        update["$set"]["last_report"] = last_report
    try:
        users_col = get_collection("users")
        await asyncio.to_thread(users_col.update_one, query, update, upsert=True)
    except Exception:
        # DB not configured or unreachable; ignore to keep bot responsive
        return

async def create_user_if_missing(user_id: int, username: Optional[str], last_seen: datetime):
    try:
        users_col = get_collection("users")
        await asyncio.to_thread(
            users_col.update_one,
            {"user_id": int(user_id)},
            {
                "$setOnInsert": {
                    "user_id": int(user_id),
                    "username": username,
                    "last_seen": last_seen,
                    "total_requests": 0,
                    "last_report": None,
                    "last_roll": None
                }
            },
            upsert=True
        )
    except Exception:
        return

async def mark_update_processed(update_id: int) -> bool:
    """Atomically claim a Telegram update_id. Returns True if new, False if duplicate retry."""
    if update_id is None:
        return True
    try:
        col = get_collection("processed_updates")
        await asyncio.to_thread(
            col.insert_one,
            {"_id": int(update_id), "created_at": datetime.utcnow()}
        )
        return True
    except DuplicateKeyError:
        return False
    except Exception:
        # If DB is temporarily unavailable, don't drop legitimate updates
        return True

async def save_report(user_id: int, roll_no: str, report: dict):
    now = datetime.utcnow()
    doc = {
        "user_id": int(user_id),
        "roll_no": roll_no,
        "report": report,
        "created_at": now
    }
    try:
        reports_col = get_collection("reports")
        res = await asyncio.to_thread(reports_col.insert_one, doc)
        users_col = get_collection("users")
        await asyncio.to_thread(
            users_col.update_one,
            {"user_id": int(user_id)},
            {
                "$set": {"last_report": report, "last_seen": now, "last_roll": roll_no},
                "$inc": {"total_requests": 1}
            },
            upsert=True
        )
        return str(res.inserted_id)
    except Exception:
        return None

async def get_last_report(user_id: int):
    try:
        users_col = get_collection("users")
        user = await asyncio.to_thread(users_col.find_one, {"user_id": int(user_id)})
        if not user:
            return None
        return user.get("last_report")
    except Exception:
        return None

# --- Review & Feedback helpers ---

async def upsert_review_rating(user_id: int, username: Optional[str], first_name: Optional[str], rating: int):
    now = datetime.utcnow()
    query = {"user_id": int(user_id)}
    update = {
        "$set": {
            "username": username,
            "first_name": first_name,
            "rating": int(rating),
            "updated_at": now
        },
        "$setOnInsert": {
            "user_id": int(user_id),
            "note": None,
            "created_at": now
        }
    }
    try:
        reviews_col = get_collection("reviews")
        await asyncio.to_thread(reviews_col.update_one, query, update, upsert=True)
        return True
    except Exception:
        return False

async def upsert_review_note(user_id: int, username: Optional[str], first_name: Optional[str], note: str):
    now = datetime.utcnow()
    query = {"user_id": int(user_id)}
    update = {
        "$set": {
            "username": username,
            "first_name": first_name,
            "note": note,
            "updated_at": now
        },
        "$setOnInsert": {
            "user_id": int(user_id),
            "rating": None,
            "created_at": now
        }
    }
    try:
        reviews_col = get_collection("reviews")
        await asyncio.to_thread(reviews_col.update_one, query, update, upsert=True)
        return True
    except Exception:
        return False

async def get_user_review(user_id: int):
    try:
        reviews_col = get_collection("reviews")
        return await asyncio.to_thread(reviews_col.find_one, {"user_id": int(user_id)})
    except Exception:
        return None

async def get_rating_summary():
    """Return aggregate anonymous rating stats (no user PII)."""
    try:
        reviews_col = get_collection("reviews")
        docs = await asyncio.to_thread(
            lambda: list(reviews_col.find({}, {"rating": 1, "_id": 0}))
        )
        ratings = [
            d["rating"] for d in docs
            if isinstance(d.get("rating"), int) and 1 <= d["rating"] <= 5
        ]
        count = len(ratings)
        avg = round(sum(ratings) / count, 1) if count else 0.0
        return {
            "average": avg,
            "count": count,
            "total_responses": len(docs)
        }
    except Exception:
        return {"average": 0.0, "count": 0, "total_responses": 0}

async def set_awaiting_review_note(user_id: int, awaiting: bool):
    try:
        users_col = get_collection("users")
        update = {
            "$set": {
                "awaiting_review_note": bool(awaiting),
                "awaiting_review_note_at": datetime.utcnow() if awaiting else None
            }
        }
        await asyncio.to_thread(users_col.update_one, {"user_id": int(user_id)}, update, upsert=True)
        return True
    except Exception:
        return False

async def is_awaiting_review_note(user_id: int, max_age_minutes: int = 30) -> bool:
    try:
        users_col = get_collection("users")
        doc = await asyncio.to_thread(
            users_col.find_one,
            {"user_id": int(user_id)},
            {"awaiting_review_note": 1, "awaiting_review_note_at": 1}
        )
        if not doc or not doc.get("awaiting_review_note"):
            return False
        ts = doc.get("awaiting_review_note_at")
        if ts and (datetime.utcnow() - ts).total_seconds() > max_age_minutes * 60:
            # Stale prompt; clear it automatically
            await set_awaiting_review_note(user_id, False)
            return False
        return True
    except Exception:
        return False
