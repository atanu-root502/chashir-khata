"""One SQLite row per farmer: consent, the demo clock, and a small profile to show back to them.

The profile is only a cache. Geniffy is the farmer's memory, and advice is never based on this file.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PATH = Path(__file__).with_name("state.sqlite3")
INDIA = ZoneInfo("Asia/Kolkata")
MAX_PLOTS = 20
UNNAMED = "জমি"  # a plot the farmer has not named

TABLE = """CREATE TABLE IF NOT EXISTS farmers (
    telegram_id INTEGER PRIMARY KEY, name TEXT, created_at TEXT NOT NULL, last_seen TEXT NOT NULL,
    consent INTEGER NOT NULL DEFAULT 0, demo_date TEXT, plots TEXT NOT NULL DEFAULT '[]',
    lite INTEGER NOT NULL DEFAULT 0)"""


@contextmanager
def _db():
    db = sqlite3.connect(PATH)
    try:
        db.execute("PRAGMA secure_delete = ON")  # /forget overwrites the row, not just unlinks it
        with db:  # one transaction
            db.execute("BEGIN IMMEDIATE")
            _upgrade(db)
            yield db
    finally:
        db.close()


def _upgrade(db: sqlite3.Connection) -> None:
    """Create the table, or bring an older one up to date. Nothing that was saved is lost."""
    columns = {row[1] for row in db.execute("PRAGMA table_info(farmers)")}
    old = columns and "telegram_id" not in columns
    if old:
        db.execute("ALTER TABLE farmers RENAME TO farmers_v1")
    db.execute(TABLE)
    if old:
        db.execute("INSERT INTO farmers(telegram_id, created_at, last_seen, consent, demo_date) "
                   "SELECT id, ?, ?, COALESCE(consent, 0), day FROM farmers_v1", (_now(), _now()))
        db.execute("DROP TABLE farmers_v1")
    elif columns and "lite" not in columns:
        db.execute("ALTER TABLE farmers ADD COLUMN lite INTEGER NOT NULL DEFAULT 0")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _set(user_id: int, column: str, value) -> None:
    with _db() as db:
        db.execute(f"INSERT INTO farmers(telegram_id, created_at, last_seen, {column}) VALUES(?,?,?,?) "
                   f"ON CONFLICT(telegram_id) DO UPDATE SET {column}=excluded.{column}, last_seen=excluded.last_seen",
                   (user_id, _now(), _now(), value))


def profile(user_id: int) -> dict | None:
    """Everything kept here about one farmer, or None."""
    with _db() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM farmers WHERE telegram_id=?", (user_id,)).fetchone()
    return dict(row) | {"plots": json.loads(row["plots"])} if row else None


def has_consent(user_id: int) -> bool:
    return bool((profile(user_id) or {}).get("consent"))


def set_consent(user_id: int, yes: bool) -> None:
    _set(user_id, "consent", int(yes))


def today(user_id: int) -> date:
    """The farmer's simulated date if /date set one, else the real date in India."""
    day = (profile(user_id) or {}).get("demo_date")
    return date.fromisoformat(day) if day else datetime.now(INDIA).date()


def set_today(user_id: int, day: date | None) -> None:
    _set(user_id, "demo_date", day.isoformat() if day else None)


def set_name(user_id: int, name: str | None) -> None:
    """None means the bot is waiting for a name. Empty means it asked and the farmer did not give one."""
    _set(user_id, "name", name)


def is_lite(user_id: int) -> bool:
    """Text only, for a farmer on a weak or costly connection."""
    return bool((profile(user_id) or {}).get("lite"))


def set_lite(user_id: int, on: bool) -> None:
    _set(user_id, "lite", int(on))


def touch(user_id: int) -> None:
    """Note that the farmer was here. Never creates a row."""
    with _db() as db:
        db.execute("UPDATE farmers SET last_seen=? WHERE telegram_id=?", (_now(), user_id))


def add_plots(user_id: int, heard: list[dict]) -> None:
    """Merge plots the farmer just described. A new size or crop replaces the old one; gaps keep what was known."""
    known = (profile(user_id) or {}).get("plots", [])
    for plot in heard:
        name = plot["name"] or (known[0]["name"] if len(known) == 1 else "" if known else UNNAMED)
        if not name:
            continue  # several plots, and no way to tell which one is meant
        match = next((p for p in known if p["name"] == name), None)
        if match is None and len(known) == 1 and known[0]["name"] == UNNAMED:
            match = known[0]  # the farmer has now named it
            match["name"] = name
        if match is None:
            match = {"name": name, "size": None, "unit": None, "crop": ""}
            known.append(match)
        if plot["size"]:
            match["size"], match["unit"] = plot["size"], plot["unit"]
        match["crop"] = plot["crop"] or match["crop"]
    if heard:
        _set(user_id, "plots", json.dumps(known[:MAX_PLOTS], ensure_ascii=False))


def clear(user_id: int) -> None:
    with _db() as db:
        db.execute("DELETE FROM farmers WHERE telegram_id=?", (user_id,))
