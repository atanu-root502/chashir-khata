"""Storm warnings: a preparation plan for this farmer's own plots.

Code picks the steps from storm_playbook.json, their order, and which plot comes first: the one the farmer's own sentences
say went under water or lies low. Gemini says what is in memory about each plot and may reword a step. Every plot must be
backed by a line in memory, and a reworded step that loses its meaning is dropped.
"""
import json
import logging
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from src.memory.memory import Said
from src.server import advisor, guard, guardrails

log = logging.getLogger("storm")

BOOK = json.loads(Path(__file__).with_name("storm_playbook.json").read_text("utf-8"))
STEPS = {s["id"]: s for s in BOOK["steps"]}
CUE = ("Past cyclone, storm, flood and waterlogging damage on each plot, low-lying plots, the list of all plots, "
       "and when each will be harvested.")
MAX_STEP = 160

INTRO = "ঝড় আসার আগে এই কাজগুলো পরপর করুন।"
NO_MEMORY = "খাতা এখন খুলতে পারছি না, তাই জমির নাম ধরে বলতে পারছি না।"
NO_FORECAST = "ঝড় কখন আসবে আমি জানি না। রেডিও বা সরকারি সতর্কবার্তা শুনুন।"


def _bengali(pattern: str) -> re.Pattern:
    return re.compile(unicodedata.normalize("NFC", pattern), re.I)  # ড় and য় can each be typed in two ways


_STORM = _bengali(r"ঝড়|সাইক্লোন|নিম্নচাপ|তুফান|(?:ভারী|ভারি|প্রবল|অতি)\s*(?:বৃষ্টি|বর্ষণ)|cyclone|storm|heavy rain")
_WATER = _bengali(r"flood|waterlog|submerg|inundat|drown|under ?water|water (?:enter|came|stood|got)|low[- ]?l[ay]|low ground|"
                  r"ডুব|বন্যা|জল (?:ঢুক|জম|উঠ|দাঁড়)|নিচু|নীচু")
_AT_RISK = _bengali(rf"{_WATER.pattern}|damag|ক্ষতি|নষ্ট")
_NOT = _bengali(r"(?:নি|না|নাই|নেই)(?![\u0980-\u09ff])")
_SIZE = re.compile(r"[\u0980-\u09ff\d.]+\s+(?:বিঘা|কাঠা|একর|শতক)(?:র)?\s+")
TOPICS = ("flooding, waterlogging, storm damage or low-lying land on one of the farmer's plots",)
RELEVANT = _AT_RISK.pattern  # facts worth a closer look
_DO_SPRAY = _bengali(r"(?:স্প্রে|ওষুধ|সার)\s+(?:করুন|দিন|ছিটিয়ে|ছড়িয়ে)")

SCHEMA = {
    "type": "object",
    "properties": {
        "storm": {"type": "string", "enum": ["coming", "past", "none"],
                  "description": "coming: the farmer has news of a storm or heavy rain, or asks how to prepare. "
                                 "past: they only tell of one that is over. none: neither."},
        "plots": {"type": "array", "description": "Every plot of this farmer, from memory or their words.",
                  "items": {"type": "object", "required": ["name", "line", "risk_line", "harvest_date"], "properties": {
                      "name": {"type": "string", "description": "Short Bengali name for where it is, ending in জমি."},
                      "line": {"type": "string", "description": "One line about this plot, copied exactly."},
                      "risk_line": {"type": "string", "description": "The line saying this very plot flooded, was "
                                    "damaged or lies low, copied exactly. Else empty."},
                      "harvest_date": {"type": "string", "description": "YYYY-MM-DD if the farmer gave it, else empty."}}}},
        "steps": {"type": "object", "required": list(STEPS),
                  "properties": {i: {"type": "string", "description": s["do_en"]} for i, s in STEPS.items()}},
    },
    "required": ["storm", "plots", "steps"],
}


@dataclass
class Plot:
    name: str
    risk: advisor.Record | None = None  # what memory says about flooding, damage or low ground
    harvest: date | None = None


def at_risk(text: str) -> bool:
    """Whether a line tells of flooding, damage or low ground."""
    return bool(_AT_RISK.search(unicodedata.normalize("NFC", text)))


def is_damage(s: Said) -> bool:
    """Whether this reports flooding, damage or low ground, and does not deny it."""
    if not s.words:
        return at_risk(s.fact) and not re.search(r"\b(?:not|never|no)\b", s.fact, re.I)
    return any(at_risk(c) and not _NOT.search(c) for c in guard.clauses(s.words))


def sentence(words: str) -> str:
    """The part of a message that tells of the damage, so that nothing else in it is shown."""
    parts = [p.strip() for p in re.split(r"(?<=[।?!\n])", words) if p.strip()]
    return " ".join(p for p in parts if at_risk(p)) or words


def where(told: Sequence[Said], names: Sequence[str]) -> list[set[str]]:
    """For each thing told, the plots its own words name. Empty when they name none of these."""
    marks = {n: guard.landmarks(n) for n in names}
    known = set().union(*marks.values())
    here = [guard.plots_in(_SIZE.sub("", s.words), known) for s in told]  # a size may stand before the word for field
    by_message: dict[str, set[str]] = {}
    for s, found in zip(told, here):
        by_message.setdefault(s.source, set()).update(found)

    def named(s: Said, found: set[str]) -> set[str]:
        if found or not s.source:
            return {n for n in names if marks[n] & found}
        # Geniffy cut the message into pieces, and the plot is in another one
        rest = {n for n in names if marks[n] & by_message[s.source]}
        return rest if len(rest) == 1 else set()
    return [named(s, found) for s, found in zip(told, here)]


def worst(reports: Sequence[Said]) -> advisor.Record | None:
    """The report that says most about a storm: water or low ground before other damage, then the newest."""
    s = max((s for s in reports if is_damage(s)), key=lambda s: (_wet(s.words or s.fact), s.day), default=None)
    return advisor.Record(s.day, s.fact or s.words, words=sentence(s.words)) if s else None


def _wet(text: str) -> bool:
    return bool(_WATER.search(unicodedata.normalize("NFC", text)))


def _rank(p: Plot) -> int:
    """Plots that went under water or lie low, then those with other damage, then the rest."""
    return 2 if p.risk is None else 0 if _wet(p.risk.words or p.risk.fact) else 1


def mentioned(words: str) -> bool:
    return bool(_STORM.search(unicodedata.normalize("NFC", words)))


async def prepare(memory: str, words: str, today: date, memory_ok: bool = True,
                  plot_names: Sequence[str] = (), said: Sequence[Said] = ()) -> advisor.Answer | None:
    """The plan, or None when no storm is coming and the usual advice applies.

    said is what the farmer told earlier about floods and low ground, in their own words. Raises GeminiOffline when no
    model could be reached. If Gemini only gives unusable replies, the plan is still given, with the plots code knows.
    """
    known = plot_names if memory_ok else ()
    said_now = f"- [{today.isoformat()}] {' '.join(words.split())}"
    notes = f"{memory}\n{said_now}" if memory_ok else said_now
    offline = True
    for model, thinking, seconds in advisor.attempts():
        try:
            raw = await advisor._gemini(model, thinking, seconds, _prompt(memory, today, plot_names),
                                        guardrails.farmer_words(words), SCHEMA)
            if not isinstance(raw, dict) or raw.get("storm") not in ("coming", "past", "none"):
                raise advisor.BadAnswer("unreadable storm reply")
            if raw["storm"] != "coming":
                return None
            return plan(plots(raw, notes, today, known, said), raw.get("steps"), today, memory_ok)
        except (advisor.AdvisorError, advisor.BadAnswer) as e:
            offline = offline and isinstance(e, advisor.GeminiOffline)
            log.warning("%s storm plan failed: %s", model, e)
    if offline:
        raise advisor.GeminiOffline("no model could be reached")
    return plan(plots({}, notes, today, known, said), None, today, memory_ok)


def _prompt(memory: str, today: date, plot_names: Sequence[str]) -> str:
    steps = "\n".join(f"- {s['id']}: {s['do_en']} In Bengali: {s['do_bn']}" for s in STEPS.values())
    return f"""You help a farm diary for small farmers in West Bengal. Today is {today.isoformat()}.
The farmer mentioned a storm or heavy rain. Decide whether one is coming, list the farmer's plots, and word the
steps below.

plots: the ones that flooded, were damaged or lie low come first. Copy line and risk_line exactly from the memory or the
farmer's words. Never invent a plot, and never move one plot's flood to another.
Names already in use: {", ".join(plot_names) or "none"}. Reuse one for the same plot.

steps: say each step in one short, simple Bengali sentence, at most 90 characters. Keep its meaning and its numbers, and
add no other number, no other advice, no chemical name and no forecast.
- drain: begin with the name of the first plot, and say if it went under water before. Name no other plot.
- harvest: name a plot only if its harvest is at most {BOOK['near_harvest_days']} days away.
{steps}

{guardrails.WORDS_RULE}

{guardrails.memory_notes(memory)}"""


def plots(raw: dict, notes: str, today: date, known: Sequence[str] = (), said: Sequence[Said] = ()) -> list[Plot]:
    """Plots that memory or the farmer's words really mention. plan() puts them in order.

    known are the plot names in the profile. Gemini sometimes leaves a plot out, so code adds those it missed. It also
    leaves a flood out or puts it on the wrong plot, so the farmer's own sentences decide, and Gemini only where they
    name no plot.
    """
    found: list[Plot] = []
    for p in raw.get("plots") or []:
        if not isinstance(p, dict):
            continue
        name = unicodedata.normalize("NFC", str(p.get("name") or "")).strip(" ।")
        if (not re.fullmatch(r"[\u0980-\u09ff\u200c\u200d\s-]{2,36}", name) or guardrails.names_chemical(name)
                or not advisor.find_line(str(p.get("line") or ""), notes, today) or any(name == f.name for f in found)):
            continue
        risk = advisor.find_line(str(p.get("risk_line") or ""), notes, today)
        try:
            harvest = advisor._day(p, "harvest_date")
        except advisor.BadAnswer:
            harvest = None
        found.append(Plot(name, risk if risk and is_damage(Said(risk.day, risk.words, risk.fact)) else None,
                          harvest if harvest and harvest >= today else None))
    for name in known:
        marks = guard.landmarks(name)
        if marks and not any(marks & guard.landmarks(p.name) for p in found):
            found.append(Plot(name))
    told = [s for s in guard.with_notes(said, notes) if s.day <= today and is_damage(s)]
    about = where(told, [p.name for p in found])
    placed = {text for s, names in zip(told, about) if names for text in (s.fact, s.words) if text}
    sure = []
    for p in found:
        if own := worst([s for s, names in zip(told, about) if p.name in names]):
            p.risk = own
            sure.append(p)
        elif p.risk and p.risk.fact in placed:
            p.risk = None  # the farmer said this about another plot
    return sure + [p for p in found if p not in sure]


def plan(found: list[Plot], wording: dict | None, today: date, memory_ok: bool = True) -> advisor.Answer:
    """Pick the steps, put each on the right plot, and write the answer. The plot that flooded or lies low always leads."""
    found = sorted(found, key=_rank)  # keeps the given order between equals
    near = [p for p in found if p.harvest and p.harvest <= today + timedelta(days=BOOK["near_harvest_days"])]
    all_far = bool(found) and not near and all(p.harvest for p in found)
    wording = wording if isinstance(wording, dict) else {}
    said = {}
    for step in BOOK["steps"]:
        if step["use_when"] == "near_harvest" and all_far:
            continue
        where = (near if step["use_when"] == "near_harvest" else found) if step["names_plots"] else []
        said[step["id"]] = _worded(step, str(wording.get(step["id"]) or ""), where, found)
    others = ", ".join(p.name for p in found[1:])
    lines = [f"{advisor.bengali_number(n)}. {text}" + (f" তারপর একই কাজ: {others}।" if key == "drain" and others else "")
             for n, (key, text) in enumerate(said.items(), 1)]
    first = found[0].name if found else "নিচু জমি"
    warning = STEPS["delay"]["say_bn"]  # always heard, so a long first sentence gives way to the playbook's own
    spoken = said["drain"]
    spoken = f"আজই {spoken}" if spoken.startswith("আগে ") else f"আজই করুন, {spoken}"
    if len(f"{spoken} {warning}") > advisor.MAX_SPOKEN - guard.ROOM_FOR_NAME:
        spoken = f"আজই {_worded(STEPS['drain'], '', found, found)}"
    risk = found[0].risk if found else None
    # To be heard, the steps are always in the playbook's own short wording.
    heard = [(0, _worded(s, "", (near if s["use_when"] == "near_harvest" else found) if s["names_plots"] else [], found))
             for s in BOOK["steps"] if s["id"] in said]
    more = [(0, NO_MEMORY if not memory_ok else ""), (2, advisor.QUOTE), heard[0], (3, f"তারপর একই কাজ: {others}।" if others else ""), *heard[1:], (1, NO_FORECAST)]
    return advisor.Answer(INTRO if memory_ok else f"{INTRO} {NO_MEMORY}", f"{first}: {STEPS['drain']['do_bn']}", today,
                          speak=f"{spoken} {warning}", whole=True, more=more, plan=["\n".join(lines), NO_FORECAST],
                          flooded=risk)


def _worded(step: dict, said: str, where: list[Plot], known: list[Plot]) -> str:
    """Gemini's wording if it keeps the step's meaning and its plot, else the playbook's own."""
    said = unicodedata.normalize("NFC", said).strip()
    named = sorted((said.find(p.name), p.name) for p in known if p.name in said)
    others = set().union(*(guard.landmarks(p.name) for p in known)) - set().union(*(guard.landmarks(p.name) for p in where[:1]))
    numbers = set(re.findall(r"[0-9০-৯]+", said)) <= set(re.findall(r"[0-9০-৯]+", " ".join([step["do_bn"], *step["must_say"]])))
    if (said and len(said) <= MAX_STEP and said.count("।") <= 1 and numbers
            and all(_bengali(p).search(said) for p in step["must_say"])
            and not _DO_SPRAY.search(said) and guardrails.is_bengali(said) and not guardrails.names_chemical(said)
            and [name for _, name in named] == [p.name for p in where[:1]]
            and not any(w.startswith(mark) for w in said.split() for mark in others)):  # another plot, by part of its name
        return said if said.endswith("।") else f"{said}।"
    return (f"আগে {where[0].name}: " if where else "") + step["do_bn"]
