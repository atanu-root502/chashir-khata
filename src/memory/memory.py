"""The only file that talks to Geniffy. One space per farmer: user_<telegram_user_id>."""
import logging
import re
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from difflib import SequenceMatcher
from functools import lru_cache
from zoneinfo import ZoneInfo

from geniffy import Geniffy, GeniffyError, NotFoundError

log = logging.getLogger("memory")

NOTHING_KNOWN = "Nothing is known about this user yet."
INDIA = "Asia/Kolkata"
OVERVIEW = "What are this farmer's plots, crops, sowing dates, sprays, disease and storm damage?"


@lru_cache(maxsize=1)
def _client() -> Geniffy:
    return Geniffy(timeout=20)  # reads GENIFFY_API_KEY; one shared client per process


@contextmanager
def _logged(action: str):
    """Log every Geniffy failure with its X-Request-ID, then let the caller decide what to do."""
    try:
        yield
    except GeniffyError as e:
        log.error("geniffy %s failed: %s status=%s X-Request-ID=%s",
                  action, type(e).__name__, e.status, e.request_id)
        raise


def _space_name(user_id) -> str:
    return f"user_{user_id}"


def space_for(user_id):
    return _client().space(_space_name(user_id))


def recall(user_id, cue: str) -> str:
    with _logged("briefing"):
        return space_for(user_id).briefing(cue=cue) or NOTHING_KNOWN


def _dated(text: str, day: date) -> str:
    return f"[{day.isoformat()}] {text}"


def remember(user_id, farmer_words: str, day: date):
    """Save what the farmer said, dated by the demo clock. Never pass a model reply here."""
    today = datetime.now(ZoneInfo(INDIA)).date()
    with _logged("add"):
        return space_for(user_id).memories.add(
            messages=[{"role": "user", "content": _dated(farmer_words, day)}],
            said_at=day if day < today else None,  # Geniffy refuses dates in the future
            timezone=INDIA,
        )


def correct(user_id, old_fact: str, farmer_words: str, day: date) -> bool:
    """Retire an outdated fact in favour of the farmer's new words. False when no stored fact clearly matches.

    Geniffy dates a correction by the real day, so also remember() the same words to give them their own date.
    """
    best = _closest(user_id, old_fact)
    if best is None:
        return False
    with _logged("correct"):
        space_for(user_id).memories.correct(best.id, _dated(farmer_words, day))
    return True


def _closest(user_id, fact: str):
    """The stored memory that says this, or None when none clearly does."""
    with _logged("search"):
        found = space_for(user_id).search(fact, limit=5)
    best = max(found, key=lambda m: _similarity(m.text, fact), default=None)
    return best if best and _similarity(best.text, fact) >= 0.6 else None


def farmer_words(user_id, fact: str) -> str | None:
    """The farmer's own sentence behind a stored fact."""
    best = _closest(user_id, fact)
    if best is None:
        return None
    with _logged("get"):
        quote = space_for(user_id).memories.get(best.id).memory.quote or ""
    return re.sub(r"^\[[\d-]+\]\s*", "", quote).strip() or None


@dataclass
class Said:
    """One thing the farmer told the bot."""
    day: date  # when they said it, by the demo clock
    words: str  # their own sentence
    fact: str = ""  # how Geniffy wrote it down, in English
    about: date | None = None  # the day it is about, when Geniffy knows the exact one
    source: str = ""  # sentences from the same message have the same one


def said_about(user_id, topics: Sequence[str], relevant: str) -> list[Said]:
    """The farmer's own sentences on these topics. relevant is a pattern that a fact must match to be looked up."""
    space, found = space_for(user_id), {}
    with _logged("search"):
        for topic in topics:
            found |= {m.id: m for m in space.search(topic, limit=25) if re.search(relevant, m.text, re.I)}
    with _logged("get"):
        return [_said(space.memories.get(i).memory, m.text) for i, m in found.items()]


def everything_said(user_id) -> list[Said]:
    """Every current memory in this one farmer's space, with their own sentences."""
    memories = space_for(user_id).memories
    with _logged("list"):
        found = list(memories.iter())
    with _logged("get"):
        return [_said(memories.get(m.id).memory, m.text) for m in found]


def _said(m, fact: str) -> Said:
    quote, about = m.quote or "", re.fullmatch(r"\d{4}-\d\d-\d\d", m.date or "")
    dated = re.match(r"\[(\d{4}-\d\d-\d\d)\]\s*", quote)  # the demo clock's date, added by remember()
    day = date.fromisoformat(dated[1] if dated else (m.said_at or m.learned_at)[:10])
    return Said(day, quote[dated.end():] if dated else quote, fact, date.fromisoformat(m.date) if about else None,
                str(getattr(getattr(m, "source", None), "id", None) or ""))


def name_fact(name: str) -> str:
    return f"আমার নাম {name}।"


def correct_name(user_id, old: str, new: str, day: date) -> bool:
    """Retire the farmer's old name. Found by their own words, because Geniffy rewords and transliterates names."""
    with _logged("search"):
        memories = space_for(user_id).memories
        found = [m for m in space_for(user_id).search("the farmer's own name", limit=10)
                 if name_fact(old) in (memories.get(m.id).memory.quote or "")]
    with _logged("correct"):
        for m in found:
            memories.correct(m.id, _dated(name_fact(new), day))
    return bool(found)


def _similarity(a: str, b: str) -> float:
    a, b = a.casefold().strip(), b.casefold().strip()
    if a and a in b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def context(user_id, question: str = OVERVIEW) -> str:
    with _logged("context"):
        return space_for(user_id).context(question, with_sources=False)


def forget(user_id) -> None:
    """Erase the farmer's whole space. It is fine if nothing was ever saved."""
    with _logged("forget_space"):
        try:
            _client().forget_space(_space_name(user_id))
        except NotFoundError:
            pass
