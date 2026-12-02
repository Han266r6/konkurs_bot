import json
import os
import secrets
import sqlite3
import threading
import time

DB_PATH = os.environ.get("DATA_PATH", "giveaways.db")
_lock = threading.Lock()


def _conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with _lock, _conn() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS giveaways (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                post_text TEXT NOT NULL,
                main_channel TEXT NOT NULL,
                sponsor_channels TEXT NOT NULL DEFAULT '[]',
                default_winners INTEGER NOT NULL DEFAULT 2,
                status TEXT NOT NULL DEFAULT 'active',
                channel_message_id INTEGER,
                created_at INTEGER NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS participants (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                giveaway_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                first_name TEXT NOT NULL DEFAULT '',
                ticket_number INTEGER NOT NULL,
                joined_at INTEGER NOT NULL,
                UNIQUE(giveaway_id, user_id)
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS admin_states (
                user_id INTEGER PRIMARY KEY,
                step TEXT NOT NULL DEFAULT 'idle',
                data_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        db.commit()


def set_state(user_id: int, step: str, data: dict | None = None):
    payload = json.dumps(data or {}, ensure_ascii=False)
    with _lock, _conn() as db:
        db.execute(
            """
            INSERT INTO admin_states (user_id, step, data_json)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET step = excluded.step, data_json = excluded.data_json
            """,
            (user_id, step, payload),
        )
        db.commit()


def get_state(user_id: int):
    with _lock, _conn() as db:
        row = db.execute(
            "SELECT step, data_json FROM admin_states WHERE user_id = ?", (user_id,)
        ).fetchone()
    if not row:
        return "idle", {}
    return row["step"], json.loads(row["data_json"] or "{}")


def create_giveaway(
    title: str,
    post_text: str,
    main_channel: dict,
    sponsor_channels: list[dict],
    default_winners: int = 2,
) -> int:
    with _lock, _conn() as db:
        cur = db.execute(
            """
            INSERT INTO giveaways (title, post_text, main_channel, sponsor_channels, default_winners, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'active', ?)
            """,
            (
                title,
                post_text,
                json.dumps(main_channel, ensure_ascii=False),
                json.dumps(sponsor_channels, ensure_ascii=False),
                max(1, default_winners),
                int(time.time()),
            ),
        )
        db.commit()
        return cur.lastrowid


def set_channel_message_id(giveaway_id: int, message_id: int):
    with _lock, _conn() as db:
        db.execute(
            "UPDATE giveaways SET channel_message_id = ? WHERE id = ?",
            (message_id, giveaway_id),
        )
        db.commit()


def _row_to_gw(db, row):
    cnt = db.execute(
        "SELECT COUNT(*) FROM participants WHERE giveaway_id = ?", (row["id"],)
    ).fetchone()[0]
    return {
        "id": row["id"],
        "title": row["title"],
        "post_text": row["post_text"],
        "main_channel": json.loads(row["main_channel"]),
        "sponsor_channels": json.loads(row["sponsor_channels"]),
        "default_winners": row["default_winners"],
        "status": row["status"],
        "channel_message_id": row["channel_message_id"],
        "participants_count": cnt,
    }


def get_giveaway(giveaway_id: int):
    with _lock, _conn() as db:
        row = db.execute("SELECT * FROM giveaways WHERE id = ?", (giveaway_id,)).fetchone()
        return _row_to_gw(db, row) if row else None


def list_giveaways(active_only: bool = False):
    query = "SELECT * FROM giveaways"
    if active_only:
        query += " WHERE status = 'active'"
    query += " ORDER BY id DESC LIMIT 20"
    with _lock, _conn() as db:
        rows = db.execute(query).fetchall()
        return [_row_to_gw(db, r) for r in rows]


def add_participant(giveaway_id: int, user_id: int, username: str, first_name: str):
    with _lock, _conn() as db:
        existing = db.execute(
            "SELECT ticket_number FROM participants WHERE giveaway_id = ? AND user_id = ?",
            (giveaway_id, user_id),
        ).fetchone()
        total = db.execute(
            "SELECT COUNT(*) FROM participants WHERE giveaway_id = ?", (giveaway_id,)
        ).fetchone()[0]
        if existing:
            return False, existing["ticket_number"], total

        ticket = total + 1
        db.execute(
            """
            INSERT INTO participants (giveaway_id, user_id, username, first_name, ticket_number, joined_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (giveaway_id, user_id, username or "", first_name or "Участник", ticket, int(time.time())),
        )
        db.commit()
        return True, ticket, ticket


def get_user_participations(user_id: int):
    with _lock, _conn() as db:
        rows = db.execute(
            """
            SELECT g.title, p.ticket_number, g.status
            FROM participants p
            JOIN giveaways g ON g.id = p.giveaway_id
            WHERE p.user_id = ?
            ORDER BY p.id DESC
            """,
            (user_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def pick_winners(giveaway_id: int, requested_count: int):
    with _lock, _conn() as db:
        rows = db.execute(
            "SELECT user_id, username, first_name, ticket_number FROM participants WHERE giveaway_id = ?",
            (giveaway_id,),
        ).fetchall()
        pool = [dict(r) for r in rows]
        if not pool:
            return [], 0

        count = max(1, min(len(pool), requested_count))
        winners = secrets.SystemRandom().sample(pool, count)
        db.execute("UPDATE giveaways SET status = 'completed' WHERE id = ?", (giveaway_id,))
        db.commit()
        return winners, len(pool)
