"""SQLite: one row per farmer (consent, demo clock, a small profile), and which village and worker belong together.

The profile is only a cache. Geniffy is the farmer's memory, and advice is never based on this file.
shared_farmers() is the only way from a worker to a farmer.
"""
import json
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PATH = Path(__file__).parents[2] / "state.sqlite3"  # in the project folder, not with the code
INDIA = ZoneInfo("Asia/Kolkata")
MAX_PLOTS = 20
UNNAMED = "জমি"  # a plot the farmer has not named

TENANTS = """CREATE TABLE IF NOT EXISTS tenants (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, join_code TEXT NOT NULL UNIQUE COLLATE NOCASE)"""
WORKERS = "CREATE TABLE IF NOT EXISTS workers (telegram_id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL)"
ADDED = {  # farmers columns that older tables don't have yet
    "lite": "INTEGER NOT NULL DEFAULT 0",
    "tenant_id": "INTEGER", "share_with_worker": "INTEGER NOT NULL DEFAULT 0",
    "next_due": "TEXT", "next_kind": "TEXT", "storm_alert": "TEXT",
    "follow_up_on": "TEXT", "follow_up_spray": "TEXT"}
TABLE = """CREATE TABLE IF NOT EXISTS farmers (
    telegram_id INTEGER PRIMARY KEY, name TEXT, created_at TEXT NOT NULL, last_seen TEXT NOT NULL,
    consent INTEGER NOT NULL DEFAULT 0, demo_date TEXT, plots TEXT NOT NULL DEFAULT '[]')"""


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
    db.execute(TENANTS)
    db.execute(WORKERS)
    if old:
        db.execute("INSERT INTO farmers(telegram_id, created_at, last_seen, consent, demo_date) "
                   "SELECT id, ?, ?, COALESCE(consent, 0), day FROM farmers_v1", (_now(), _now()))
        db.execute("DROP TABLE farmers_v1")
        columns = set()
    for name in ADDED.keys() - columns:
        db.execute(f"ALTER TABLE farmers ADD COLUMN {name} {ADDED[name]}")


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
    if not yes:
        _set(user_id, "share_with_worker", 0)  # without consent there is nothing to share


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


def set_next(user_id: int, due: date, kind: str) -> None:
    """When the farmer's next step is due, and which kind it is. Never its wording, which Gemini may have written."""
    _set(user_id, "next_due", due.isoformat())
    _set(user_id, "next_kind", kind)


def set_storm_alert(user_id: int, day: date) -> None:
    _set(user_id, "storm_alert", day.isoformat())


def set_follow_up(user_id: int, due: date | None, spray_day: date | None = None) -> None:
    """When the bot asks first how a spray worked, and which spray's day. None cancels it. Never the medicine's name:
    that is read again from the farmer's own words in memory when the day comes."""
    _set(user_id, "follow_up_on", due.isoformat() if due else None)
    _set(user_id, "follow_up_spray", spray_day.isoformat() if spray_day and due else None)


def waiting_follow_ups() -> list[dict]:
    """Farmers with a follow-up still to be sent, who have agreed to be kept. Whether it is due depends on their clock."""
    return [f for f in consenting() if f["follow_up_on"]]


def consenting() -> list[dict]:
    """Every real farmer who said yes. Made-up farmers are never messaged."""
    with _db() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM farmers WHERE consent=1 AND telegram_id >= 0 ORDER BY telegram_id").fetchall()
    return [dict(row) | {"plots": json.loads(row["plots"])} for row in rows]


# ---- Villages ----

def add_tenant(name: str, join_code: str) -> int:
    """Create a village, or rename the one that has this code."""
    with _db() as db:
        db.execute("INSERT INTO tenants(name, join_code) VALUES(?, ?) ON CONFLICT(join_code) DO UPDATE SET name=excluded.name",
                   (name, join_code))
        return db.execute("SELECT id FROM tenants WHERE join_code=?", (join_code,)).fetchone()[0]


def tenant_by_code(join_code: str) -> dict | None:
    return _tenant("SELECT id, name FROM tenants WHERE join_code=?", join_code.strip())


def tenant_of_farmer(user_id: int) -> dict | None:
    return _tenant("SELECT t.id, t.name FROM farmers f JOIN tenants t ON t.id = f.tenant_id WHERE f.telegram_id=?", user_id)


def tenant_of_worker(worker_id: int) -> dict | None:
    return _tenant("SELECT t.id, t.name FROM workers w JOIN tenants t ON t.id = w.tenant_id WHERE w.telegram_id=?", worker_id)


def _tenant(query: str, value) -> dict | None:
    with _db() as db:
        row = db.execute(query, (value,)).fetchone()
    return {"id": row[0], "name": row[1]} if row else None


def sync_workers(worker_ids: str) -> list[str]:
    """Make the workers table match WORKER_IDS: telegram_id:join_code, separated by commas.

    Anyone no longer listed loses access. Returns the entries that could not be used. The code may be left out only
    when there is exactly one village.
    """
    problems = []
    with _db() as db:
        codes = {code.upper(): i for i, code in db.execute("SELECT id, join_code FROM tenants")}
        db.execute("DELETE FROM workers")
        for entry in filter(None, (e.strip() for e in worker_ids.split(","))):
            worker, _, code = (x.strip() for x in entry.partition(":"))
            tenant = codes.get(code.upper()) if code else next(iter(codes.values())) if len(codes) == 1 else None
            if not (worker.isascii() and worker.isdigit() and tenant):
                problems.append(entry)
                continue
            db.execute("INSERT OR REPLACE INTO workers VALUES(?, ?)", (int(worker), tenant))
    return problems


def join(user_id: int, tenant_id: int) -> None:
    """Link a farmer to a village. Sharing always starts as no, also when they move from another village."""
    with _db() as db:
        db.execute("UPDATE farmers SET share_with_worker = CASE WHEN tenant_id IS ? THEN share_with_worker ELSE 0 END, "
                   "tenant_id=? WHERE telegram_id=?", (tenant_id, tenant_id, user_id))


def set_share(user_id: int, tenant_id: int, yes: bool) -> bool:
    """The farmer's separate yes or no. It counts only for the village they were asked about and are still in."""
    with _db() as db:
        return db.execute("UPDATE farmers SET share_with_worker=? WHERE telegram_id=? AND tenant_id=? AND consent=1",
                          (int(yes), user_id, tenant_id)).rowcount == 1


def shared_farmers(worker_id: int) -> list[dict]:
    """Farmers this worker may see: in the worker's own village, with both consents. Nobody else is ever returned."""
    with _db() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT f.* FROM workers w JOIN farmers f ON f.tenant_id = w.tenant_id "
                          "WHERE w.telegram_id=? AND f.consent=1 AND f.share_with_worker=1 ORDER BY f.created_at, f.telegram_id",
                          (worker_id,)).fetchall()
    return [dict(row) | {"plots": json.loads(row["plots"])} for row in rows]


def is_synthetic(user_id: int) -> bool:
    """Made-up farmers have negative ids, which no Telegram user has, so nothing can reach a real person by mistake."""
    return user_id < 0


def may_see(worker_id: int, farmer_id: int) -> bool:
    """Asked again just before each farmer is read or messaged, because they can say no at any moment."""
    return any(f["telegram_id"] == farmer_id for f in shared_farmers(worker_id))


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
