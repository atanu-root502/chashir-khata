"""The village view: what an extension worker sees, and the alerts they send.

Each farmer is looked at alone. look() gets one farmer's row and what was read from that farmer's own Geniffy space, and
gives one View. Nothing here merges farmers, and who may be looked at is decided only by state.shared_farmers().
No Gemini: every line is the farmer's own sentence or comes from code.
"""
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date

import advisor
import guard
import mandi
import storm
from memory import Said

KINDS = {"spray": "স্প্রে করা", "look": "ক্ষেত দেখে জানানো", "storm": "ঝড়ের প্রস্তুতি"}
CROPS = {"ধান": "ধান", "আলু": "আলু", "সরষে": "সরষে", "সর্ষে": "সরষে", "সরিষা": "সরষে", "পাট": "পাট", "সবজি": "সবজি", "বেগুন": "বেগুন",
         "টমেটো": "টমেটো", "লঙ্কা": "লঙ্কা", "তিল": "তিল", "মুগ": "মুগ", "মসুর": "মসুর"}
MAX_DAMAGE = 2  # reports shown per farmer, newest first
STORM_HOLD_DAYS = 2  # no spray this long after a storm alert; the playbook's 48 hours

_CROP = "|".join(sorted(CROPS, key=len, reverse=True))
_GONE = re.compile(rf"({_CROP})\S*\s+(?:আর\s+)?(?:কেটে|কাটা|তুলে|নেই|উঠে|ছিল)")
_SIZE = re.compile(r"[\u0980-\u09ff\d.]+\s+(?:বিঘা|কাঠা|একর|শতক)(?:র)?\s+")
_NOT = re.compile(unicodedata.normalize("NFC", r"(?:নি|না|নাই|নেই)(?![\u0980-\u09ff])"))


@dataclass
class View:
    """What one farmer agreed to share."""
    id: int  # for sending only, never shown
    name: str
    plots: list[storm.Plot] = field(default_factory=list)  # those that flooded or lie low first
    crops: dict[str, str] = field(default_factory=dict)  # plot name -> crops on it
    spray: guard.Spray | None = None
    damage: list[Said] = field(default_factory=list)
    due: date | None = None
    due_kind: str = ""
    read: bool = True  # False when their space could not be read just now

    def overdue(self, today: date) -> bool:
        return bool(self.due and self.due < today)

    @property
    def flooded(self) -> bool:
        return any(p.risk for p in self.plots)


def look(farmer: dict, said: Sequence[Said], notes: str, today: date) -> View:
    """One farmer, from their own space. The profile only gives the plots' names and the due date."""
    due = date.fromisoformat(farmer["next_due"]) if farmer["next_due"] else None
    view = View(farmer["telegram_id"], farmer["name"] or "নাম জানাননি", due=due, due_kind=KINDS.get(farmer["next_kind"], ""))
    told = [s for s in guard.with_notes(said, notes) if s.day <= today]
    names = [p["name"] for p in farmer["plots"]]
    marks = {n: guard.landmarks(n) for n in names}
    known = set().union(*marks.values())
    by_message: dict[str, set[str]] = {}

    def plots_in(words: str) -> set[str]:  # a size may stand between the plot's name and the word for field
        return guard.plots_in(_SIZE.sub("", words), known)

    for s in told:
        by_message.setdefault(s.source, set()).update(plots_in(s.words))

    def about(s: Said, name: str) -> bool:
        here = plots_in(s.words)
        if not here and s.source:  # Geniffy cut the message into pieces, and the plot is in another one
            rest = by_message[s.source]
            here = rest if sum(bool(m & rest) for m in marks.values()) == 1 else set()
        return bool(marks[name] & here) or (len(names) == 1 and not here)

    for name in names:
        mine = [s for s in told if about(s, name)]
        if not mine:
            continue  # the space says nothing about it
        risks = [s for s in mine if _is_damage(s)]
        crops = next((c for s in sorted(mine, key=lambda s: s.day, reverse=True) if (c := _crops(s.words))), "")
        harvests = [d for s in mine if (d := guard.harvest_day(s.words, s.day)) and d >= today]
        risk = max(risks, key=lambda s: s.day, default=None)
        view.plots.append(storm.Plot(name, advisor.Record(risk.day, risk.fact, words=_sentence(risk.words)) if risk else None,
                                     min(harvests, default=None)))
        view.crops[name] = crops
    view.plots.sort(key=lambda p: p.risk is None)
    view.spray = max((s for s in guard.sprays_told(told, known, notes) if s.day <= today),
                     key=lambda s: (s.day, bool(s.product), bool(s.plots)), default=None)
    seen = set()
    for s in sorted((s for s in told if _is_damage(s) and s.words), key=lambda s: s.day, reverse=True):
        if not any(_sentence(s.words) in other or other in _sentence(s.words) for other in seen):
            seen.add(_sentence(s.words))
            view.damage.append(s)
    view.damage = view.damage[:MAX_DAMAGE]
    return view


def unread(farmer: dict) -> View:
    return View(farmer["telegram_id"], farmer["name"] or "নাম জানাননি", read=False)


def _sentence(words: str) -> str:
    """The part of a message that tells of the damage, so that nothing else in it is shown."""
    parts = [p.strip() for p in re.split(r"(?<=[।?!\n])", words) if p.strip()]
    return " ".join(p for p in parts if storm.at_risk(p)) or words


def _is_damage(s: Said) -> bool:
    if not s.words:
        return bool(storm.at_risk(s.fact)) and not re.search(r"\b(?:not|never|no)\b", s.fact, re.I)
    return any(storm.at_risk(c) and not _NOT.search(c) for c in guard.clauses(s.words))


def _crops(words: str) -> str:
    words = _GONE.sub(" ", unicodedata.normalize("NFC", words))
    return ", ".join(dict.fromkeys(CROPS[c] for c in re.findall(rf"(?<![\u0980-\u09ff])({_CROP})", words)))


def describe(village: str, views: list[View], today: date) -> list[str]:
    """The worker's messages: a summary, then one block per farmer, the overdue and flood-hit first."""
    late, wet = sum(v.overdue(today) for v in views), sum(v.flooded for v in views)
    n = advisor.bengali_number
    head = (f"🏡 {village}, {advisor.bengali_date(today)}\n{n(len(views))} জন চাষি আপনাকে দেখার অনুমতি দিয়েছেন।\n"
            f"⏰ কাজ বাকি পড়ে আছে: {n(late)} জনের\n🌊 জমি ডুবেছে বা নিচু: {n(wet)} জনের")
    ordered = sorted(views, key=lambda v: (not v.overdue(today), not v.flooded))
    return [head, *(_block(v, today) for v in ordered)]


def _block(v: View, today: date) -> str:
    day = advisor.bengali_date
    lines = [f"👤 {v.name}" + " ⏰" * v.overdue(today) + " 🌊" * v.flooded]
    if not v.read:
        return f"{lines[0]}\nএঁর খাতা এখন পড়া গেল না। একটু পরে আবার দেখুন।"
    for p in v.plots:
        lines.append(f"🌾 {p.name}: {v.crops[p.name] or 'ফসল জানা নেই'}" + (" 🌊 ডুবেছে বা নিচু" if p.risk else ""))
    if not v.plots:
        lines.append("🌾 জমির কথা এখনও বলেননি")
    if v.spray:
        lines.append(f"💊 শেষ স্প্রে: {day(v.spray.day)}, {v.spray.product['product_bn'] if v.spray.product else 'ওষুধের নাম জানা নেই'}")
    else:
        lines.append("💊 শেষ স্প্রে: খাতায় নেই")
    lines += [f"⚠️ {day(s.day)} বলেছেন: “{_sentence(s.words)}”" for s in v.damage]
    if v.due:
        late = f"⏰ বাকি পড়ে আছে, {day(v.due)} করার কথা ছিল" if v.overdue(today) else day(v.due)
        lines.append(f"👉 পরের কাজ: {late}: {v.due_kind}")
    else:
        lines.append("👉 পরের কাজ: এখনও ঠিক হয়নি")
    return "\n".join(lines)


def storm_alert(v: View, village: str, text: str, today: date) -> advisor.Answer:
    """The playbook, starting with this farmer's own flood-prone plot. The worker's words are quoted, not followed."""
    answer = storm.plan(v.plots, None, today, v.read)
    answer.advice = f"⛈️ {village} থেকে ঝড়ের সতর্কবার্তা: “{text}”\n\n{answer.advice}"
    room = advisor.MAX_SPOKEN - guard.ROOM_FOR_NAME  # the 48-hour warning comes last and must never be cut off
    heard = (f"ঝড়ের সতর্কতা, {answer.speak}", answer.speak, f"ঝড়ের সতর্কতা। {storm.STEPS['delay']['say_bn']}")
    answer.speak = next(s for s in heard if len(s) <= room)
    # The farmer's own past flood comes before the note on forecasts. The storage step has no source, so it gives way first.
    ranks = {advisor.QUOTE: 1, storm.NO_FORECAST: 2, storm.STEPS["storage"]["do_bn"]: 4}
    answer.more = [(0, f"গ্রামের কৃষিকর্মী বলছেন: “{text}”"), *((ranks.get(part, rank), part) for rank, part in answer.more)]
    return answer


def mandi_alert(v: View, village: str, today: date) -> advisor.Answer | None:
    """Only for crops this farmer grows, and only when a price moved enough. None when there is nothing to say."""
    grown = {key for key, name in mandi.CROPS.items() if any(name in c.split(", ") for c in v.crops.values())}
    moves = mandi.big_moves(grown)
    return mandi.alert(moves, village, today) if moves else None
