"""Local settings per farmer: consent and the demo clock. Nothing the farmer says is kept here."""
import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PATH = Path(__file__).with_name("state.sqlite3")


def _db() -> sqlite3.Connection:
    db = sqlite3.connect(PATH, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS farmers (id INTEGER PRIMARY KEY, consent INTEGER DEFAULT 0, day TEXT)")
    return db


def has_consent(user_id: int) -> bool:
    row = _db().execute("SELECT consent FROM farmers WHERE id=?", (user_id,)).fetchone()
    return bool(row and row[0])


def set_consent(user_id: int, yes: bool) -> None:
    _db().execute("INSERT INTO farmers(id, consent) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET consent=excluded.consent",
                  (user_id, int(yes)))


def today(user_id: int) -> date:
    """The farmer's simulated date if /date set one, else the real date in India."""
    row = _db().execute("SELECT day FROM farmers WHERE id=?", (user_id,)).fetchone()
    return date.fromisoformat(row[0]) if row and row[0] else datetime.now(ZoneInfo("Asia/Kolkata")).date()


def set_today(user_id: int, day: date | None) -> None:
    _db().execute("INSERT INTO farmers(id, day) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET day=excluded.day",
                  (user_id, day.isoformat() if day else None))


def clear(user_id: int) -> None:
    _db().execute("DELETE FROM farmers WHERE id=?", (user_id,))
