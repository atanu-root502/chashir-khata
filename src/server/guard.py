"""The last stop before any spray advice. Code reads the farmer's own sentences, works out the dates and may refuse.

Gemini has no say here. Its dates can only add a reason to refuse. When it is unclear which plot a spray was on, it
counts for every plot.
"""
import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

from src.memory.memory import Said
from src.server import advisor, guardrails

TOPICS = ("sprays and medicines the farmer has put on a plot", "when the farmer will harvest or cut the paddy")
RELEVANT = r"spray|medicine|fungicide|pesticide|chemical|applied|harvest|cut|reap"  # facts worth a closer look

ROOM_FOR_NAME = advisor.MAX_NAME + 2
EXPERT_STEP = "কৃষি দপ্তরের কর্মীকে ক্ষেতটা দেখান"
LOOK_STEP = "ক্ষেত আবার দেখুন, রোগ থাকলে আমাকে জানান"
NO_INTERVAL = "এই ওষুধ কত দিন পরে আবার দেওয়া যায়, সেই তথ্য আমার কাছে নেই।"
WHICH_PLOT = "কোন জমিতে দিয়েছিলেন তা পরিষ্কার নয়, তাই সাবধানে না বলছি। অন্য জমির কথা হলে জমির নাম ধরে বলুন।"
UNSURE = "আগের স্প্রে আর এই জমির হিসেব মিলিয়ে নিতে পারছি না, তাই এখন ওষুধ বলছি না।"
MEMORY_DOWN = "খাতা এখন দেখতে পারছি না। আগে কবে স্প্রে করেছেন না জেনে ওষুধ বলছি না।"


def _bengali(pattern: str) -> re.Pattern:
    return re.compile(unicodedata.normalize("NFC", pattern), re.I)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


_WORD = r"[\u0980-\u09ff\u200c\u200d-]"
_MEDICINE = rf"(?:স্প্রে|ওষুধ|ঔষধ|ঔষুধ|{guardrails.CHEMICAL.pattern}){_WORD}*"
# "sprayed", "have put medicine", "was sprayed". Never "did not", "will" or "should".
_DONE = _bengali(rf"{_MEDICINE}\s+(?:(?!{_WORD}*(?:নি|না|নাই)(?!{_WORD})){_WORD}+\s+){{0,3}}?"
                 rf"(?:কর|দি|ছিট|ছড়|মার|মের|হয়|গে){_WORD}*(?:ছি|ছে|ছেন|ছিলাম|লাম)(?!{_WORD})")
_ASKED = _bengali(r"(?:^|\s)(?:কবে|কখন|কী|কি|কোন)(?:\s|$)")
_WILL = _bengali(rf"{_MEDICINE}\s+(?:{_WORD}+\s+){{0,3}}?(?:করব|করতে|করা যা|করা উচিত|দেব|দিব|দিতে|দেওয়া যা|লাগবে|মারব|ছিটাব)"
                 rf"(?!{_WORD}*\s+না(?!{_WORD}))")
_LONG_AGO = _bengali(r"(?:গত|আগের|গেল)\s*(?:বছর|মরসুম|মরশুম|সিজন|বার)")
_CUT = _bengali(r"কাট(?:ব|বো|তে|া|ার|াব)|তুলব|harvest")
_NOT_PADDY = _bengali(r"নালা|নালি|খাল|আল\s|আগাছা|ঘাস")

_NUMBERS = {_nfc(w): n for n, names in enumerate(
    "|এক|দুই দু|তিন|চার|পাঁচ|ছয় ছ|সাত|আট|নয় ন|দশ|এগারো|বারো|তেরো|চোদ্দো চোদ্দ|পনেরো পনের|ষোলো|সতেরো|আঠারো|উনিশ|কুড়ি বিশ|"
    "একুশ|বাইশ|তেইশ|চব্বিশ|পঁচিশ|ছাব্বিশ|সাতাশ|আঠাশ|উনত্রিশ|তিরিশ ত্রিশ".split("|")) for w in names.split()}
_NUMBER = r"([0-9০-৯]+|" + "|".join(sorted(_NUMBERS, key=len, reverse=True)) + r")"
_TO_LATIN = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_AGO = _bengali(rf"(?<!{_WORD}){_NUMBER}(?:\s*-?\s*{_NUMBER})?\s*(দিন|সপ্তাহ)\s*(?:আগে|হলো|হল|হয়ে)")
_AHEAD = _bengali(rf"(?<!{_WORD}){_NUMBER}(?:\s*-?\s*{_NUMBER})?\s*(দিন|সপ্তাহ)(?:ের)?\s*(?:পরে?|বাদে|মধ্যে|বাকি)")
_MONTHS = [_nfc(m) for m in advisor._MONTHS]
_MONTH_DAY = _bengali(rf"(?<!{_WORD}){_NUMBER}\s*(?:ই|শে)?\s*({'|'.join(_MONTHS)})")
_MONTH_FIRST = _bengali(rf"({'|'.join(_MONTHS)})(?:ের|র)?\s*{_NUMBER}")
_DAY_OF_MONTH = _bengali(rf"(?<!{_WORD}){_NUMBER}\s*তারিখ")


def _number(text: str) -> int:
    return _NUMBERS.get(text) or int(text.translate(_TO_LATIN)) if text in _NUMBERS or text.translate(_TO_LATIN).isdigit() else 0


def clauses(text: str) -> list[str]:
    return [c.strip() for c in re.split(r"[।?!,;\n]|\.(?=\s|$)", _nfc(text)) if c.strip()]


def _named_day(text: str, said: date, past: bool) -> date | None:
    """A date such as ১২ সেপ্টেম্বর or ১২ তারিখে: the last one before it was said, or the next one after."""
    if m := _MONTH_DAY.search(text) or _MONTH_FIRST.search(text):
        number, month = (m[1], m[2]) if m[2] in _MONTHS else (m[2], m[1])
        options = [(said.year + y, _MONTHS.index(month) + 1) for y in (-1, 0, 1)]
    elif m := _DAY_OF_MONTH.search(text):
        number = m[1]
        options = [((said.year * 12 + said.month - 1 + n) // 12, (said.month - 1 + n) % 12 + 1) for n in (-2, -1, 0, 1, 2)]
    else:
        return None
    days = []
    for year, month in options:
        try:
            days.append(date(year, month, _number(number)))
        except ValueError:
            pass  # such as 31 September
    return max((d for d in days if d <= said), default=None) if past else min((d for d in days if d >= said), default=None)


def _fewest(m: re.Match) -> int:
    """Days in ১০ দিন, দশ-বারো দিন or দুই সপ্তাহ. With two numbers, the smaller, which is the safer one."""
    return min(_number(x) for x in (m[1], m[2]) if x) * (7 if m[3] == "সপ্তাহ" else 1)


def spray_day(clause: str, said: date) -> date:
    if m := _AGO.search(clause):
        return said - timedelta(days=_fewest(m))
    if day := _named_day(clause, said, past=True):
        return day
    if _bengali(rf"(?<!{_WORD})(?:গতকাল|গতকালই|কাল|কালকে)(?!{_WORD})").search(clause):
        return said - timedelta(days=1)
    if _bengali(rf"(?<!{_WORD})পরশু(?!{_WORD})").search(clause):
        return said - timedelta(days=2)
    return said


def harvest_day(text: str, said: date) -> date | None:
    """The day the farmer says the paddy will be cut, when they give one."""
    for clause in clauses(text):
        if not _CUT.search(clause) or _NOT_PADDY.search(clause):
            continue
        if m := _AHEAD.search(clause):
            return said + timedelta(days=_fewest(m))
        if day := _named_day(clause, said, past=False):
            return day
        for words, days in (("আগামীকাল|কাল|কালকে|কালই", 1), ("পরশু", 2), ("আজ|আজই", 0),
                            (r"(?:সামনের|আগামী|পরের|এই)\s+সপ্তাহে", 7)):
            if _bengali(rf"(?<!{_WORD})(?:{words})(?!{_WORD})").search(clause):
                return said + timedelta(days=days)
    return None


_GENERIC = set(_nfc("""জমি ক্ষেত খেত মাঠ আমার আমাদের এই ওই সেই একটা অন্য আরেক আর ও বিঘা কাঠা একর ধান ধানের স্বর্ণ আমন বোরো আউশ আলু আলুর
    পাট পাটের সবজি সবজির উঁচু নিচু নীচু বড় ছোট নতুন পুরনো পুরোনো ভালো দূরের কাছের ধারের ধার পাশের পাশে পাড়ের পাড় পারের পার কাছে সামনের
    পেছনের পিছনের উপরের ওপরের নিচের নীচের মাঝের দিকের দিক এবার এখন আজ কাল গতকাল সব সারা""").split()) | set(_NUMBERS)
_FIELD = _nfc(r"(?:জমি|ক্ষেত|খেত|মাঠ)")


def landmarks(name: str) -> set[str]:
    """What sets a plot apart: নদীর in নদীর ধারের জমি. Empty when nothing does, such as দুই বিঘা ধানের জমি."""
    return {w for w in re.findall(rf"{_WORD}+", _nfc(name)) if w not in _GENERIC and len(w) > 2
            and not re.match(_FIELD, w) and not w.translate(_TO_LATIN).isdigit()}


def plots_in(text: str, known: set[str]) -> set[str]:
    """Landmarks of known plots that stand just before a word for field."""
    found = set()
    for m in re.finditer(rf"((?:{_WORD}+\s+){{1,3}}){_FIELD}", _nfc(text)):
        found |= {k for k in known for w in m[1].split() if len(w) > 2 and (w.startswith(k) or k.startswith(w))}
    return found


@dataclass
class Spray:
    day: date
    product: dict | None  # its agronomy.json entry, if it is one of ours
    plots: set[str]
    said: date
    words: str


def sprays_told(told: Iterable[Said], known: set[str], notes: str) -> list[Spray]:
    found = []
    for s in told:
        words, fact = _nfc(s.words), s.fact
        whole = next((line for _, line in advisor._MEMORY_LINE.findall(notes) if words and words in line), words)
        parts = clauses(words)
        for c in parts:
            m = _DONE.search(c)
            if not m or _ASKED.search(c[:m.end()]) or _LONG_AGO.search(whole):
                continue
            found.append(Spray(spray_day(c, s.day), advisor.product_in(c) or advisor.product_in(words) or advisor.product_in(fact),
                                plots_in(c, known) or plots_in(whole, known), s.day, words))
        denied = any(_ASKED.search(c) or _bengali(rf"{_MEDICINE}\s+(?:{_WORD}+\s+)?{_WORD}*(?:নি|নাই)(?!{_WORD})").search(c) for c in parts)
        if (not any(_DONE.search(c) for c in parts) and not denied and not _LONG_AGO.search(whole)
                and re.search(r"\bsprayed\b", fact, re.I) and not re.search(r"\b(?:not|never|last year)\b", fact, re.I)):
            # The farmer put it in words this file does not know, but Geniffy understood it as a spray.
            found.append(Spray(s.about or s.day, advisor.product_in(fact), plots_in(whole, known), s.day, words))
    return found


def asks_to_spray(words: str) -> bool:
    return any(_WILL.search(c) for c in clauses(words))


def _harvests(told: Iterable[Said], known: set[str], here: set[str]) -> list[date]:
    days = []
    for s in told:
        plots = plots_in(s.words, known)
        day = harvest_day(s.words, s.day)
        if not day and s.about and re.search(r"harvest|reap|\bcut\b", s.fact, re.I) and not re.search(r"\bharvested\b", s.fact, re.I):
            day = s.about
        if day and not _elsewhere(plots, here):
            days.append(day)
    return days


def _elsewhere(plots: set[str], here: set[str]) -> bool:
    return bool(plots and here and not plots & here)


def with_notes(said: Sequence[Said], notes: str) -> list[Said]:
    """Add what is only in the briefing, because Geniffy has not finished learning it."""
    facts, told = {s.fact for s in said}, list(said)
    for day, line in advisor._MEMORY_LINE.findall(_nfc(notes)):
        if line not in facts:
            bengali, day = re.search(r"[\u0980-\u09ff]", line), date.fromisoformat(day)
            told.append(Said(day, line if bengali else "", "" if bengali else line, day))
    return told


def check(answer: advisor.Answer, words: str, notes: str, said: Sequence[Said], plot_names: Iterable[str],
          today: date) -> advisor.Answer:
    """The same answer, or a refusal without any dose when this plot was sprayed too recently or is near harvest."""
    notes = _nfc(notes)
    told = [*with_notes(said, notes), Said(today, words)]
    known = set().union(*(landmarks(n) for n in plot_names)) if plot_names else set()
    here = plots_in(words, known)
    wanted = answer.treatment or answer.held

    sprays = sprays_told(told, known, notes)
    days_known = {s.day for s in sprays}
    if answer.last_spray and answer.last_spray not in days_known:
        sprays.append(Spray(answer.last_spray, None, set(), answer.last_spray, ""))
    blocks = [(s, until) for s in sprays if not _elsewhere(s.plots, here)
              for blocked, until in [_wait(s, wanted, today)] if blocked]
    # No known interval is the strictest, then the latest date. Between equals, prefer the one that names the medicine.
    last, until = max(blocks, default=(None, None), key=lambda b: (b[1] is None, b[1] or b[0].day, bool(b[0].product), bool(b[0].words)))

    harvests = [d for d in _harvests(told, known, here) if d >= today] + [answer.harvest] * bool(answer.harvest)
    harvest = min(harvests, default=None)
    days_before = wanted["pre_harvest_days"] if wanted else min(t["pre_harvest_days"] for t in advisor.TREATMENTS.values())
    first_chance = max(until or today, answer.when if answer.treatment else today)
    near = harvest is not None and (harvest - first_chance).days < days_before
    if not last and not near:
        return no_dose(answer, today, UNSURE) if answer.held else answer

    recent = _recent(last, until) if last else ""
    late = _near_harvest(harvest, days_before, today) if near else ""
    extra = [NO_INTERVAL] * bool(last and until is None)
    extra += [WHICH_PLOT] * bool(last and len(known) > 1 and not (last.plots and here))
    wait = bool(until and not near)
    return replace(answer, treatment=None, held=None, from_photo=False, advice=" ".join(x for x in (recent, late, *extra) if x),
                   speak=_with_office(late or recent, wait), whole=True, more=[], next_step=LOOK_STEP if wait else EXPERT_STEP, when=until if wait else today + timedelta(days=1),
                   sprayed=advisor.Record(last.said, "", words=last.words) if last and last.words and last.said < today else None)


def _wait(spray: Spray, wanted: dict | None, today: date) -> tuple[bool, date | None]:
    """Whether this spray is too recent for another, and from which day it is allowed. None: no source says."""
    days = (today - spray.day).days
    if not 0 <= days <= advisor.MAX_DAYS_AHEAD:
        return False, None
    own = spray.product["interval_days"] if spray.product else None
    if (wanted or spray.product) and (wanted or spray.product)["interval_days"] is None:
        return True, None
    gap = max(wanted["interval_days"] if wanted else 0, own or 0)
    if not gap:  # an unknown medicine, and none chosen now: use the longest interval in agronomy.json
        gap = max(t["interval_days"] or 0 for t in advisor.TREATMENTS.values())
    return days < gap, spray.day + timedelta(days=gap)


def _recent(spray: Spray, until: date | None) -> str:
    start = f"আপনি {advisor.bengali_date(spray.day)} তারিখে {spray.product['product_bn'] if spray.product else 'ওষুধ'} দিয়েছেন"
    if until:
        return f"{start}, {advisor.bengali_date(until)} এর আগে আবার দেবেন না।"
    return f"{start}, না জিজ্ঞেস করে আবার দেবেন না।"


def _near_harvest(harvest: date, days_before: int, today: date) -> str:
    left = (harvest - today).days
    if left <= 0:
        return "ধান কাটার সময় হয়ে গেছে, এখন আর ওষুধ দেবেন না।"
    return (f"ধান কাটার আর {advisor.bengali_number(left)} দিন বাকি। কাটার আগের {advisor.bengali_number(days_before)} দিনে "
            "স্প্রে করা যায় না, তাই এখন ওষুধ দেবেন না।")


def _with_office(refusal: str, wait: bool = False) -> str:
    """The refusal, and what to do tomorrow where there is room. With wait, it already names the day to look again."""
    longer = f"{refusal} {advisor.ASK_OFFICE}"
    return refusal if wait or len(longer) > advisor.MAX_SPOKEN - ROOM_FOR_NAME else longer


def no_dose(answer: advisor.Answer, today: date, why: str = MEMORY_DOWN) -> advisor.Answer:
    """No spray advice, because the farmer's past sprays could not be checked."""
    return replace(answer, treatment=None, held=None, from_photo=False, advice=why, speak=_with_office(why), whole=True, more=[],
                   next_step=EXPERT_STEP,
                   when=today + timedelta(days=1), sprayed=None)
