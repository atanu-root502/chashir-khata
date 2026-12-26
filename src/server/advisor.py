"""Gemini turns memory plus the farmer's words into one checked answer in Bengali.

Gemini never writes a dose or a chemical name. It may only pick an id from agronomy.json, and code adds the rest.
"""
import asyncio
import json
import logging
import os
import re
import threading
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path

import httpx

from src.server import guardrails
from src.server.guardrails import DETAILS, MAX_MORE, MAX_SPOKEN, BadAnswer

log = logging.getLogger("advisor")

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
MODELS = "gemini-3.5-flash-lite,gemini-3.6-flash"  # tried in this order; GEMINI_MODELS in .env overrides it
FALLBACK_URL, FALLBACK_MODEL = "https://api.deepseek.com", "deepseek-chat"  # LLM_FALLBACK_* in .env; text only
MODEL_SECONDS = 12
BUSY_WAIT, MAX_BUSY_WAIT = 5, 30  # seconds to wait after HTTP 429: when Gemini gives no time, and at most
BACKOFF = (2, 4, 8)  # seconds before each retry after HTTP 503, a timeout or a lost connection
# Called when the farmer is about to wait for a retry. The bot sets it per message.
on_wait: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar("on_wait", default=None)
TREATMENTS = {t["id"]: t for t in json.loads(Path(__file__).with_name("agronomy.json").read_text("utf-8"))["treatments"]}
if any(guardrails.banned(json.dumps(t, ensure_ascii=False)) for t in TREATMENTS.values()):
    raise SystemExit("agronomy.json names a banned pesticide. See banned_pesticides.json.")
MAX_DAYS_AHEAD = 60
ACRES = {"acre": 1, "bigha": 0.33, "katha": 0.33 / 20}  # West Bengal measures
UNITS_BN = {"acre": "একর", "bigha": "বিঘা", "katha": "কাঠা"}
MAX_ACRES = 100
UNKNOWN_LOG = Path(__file__).parents[2] / "unknown_problems.log"  # out-of-list problems: a name and a count, nothing else

SCHEMA = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["crop_problem", "farm_question", "weather", "market", "scheme", "greeting", "other"],
                   "description": "What the farmer's message is, by the rules in the instructions."},
        "advice": {"type": "string", "description": "1-3 short Bengali sentences to read. No chemical names or doses."},
        "speak": {"type": "string", "description": "At most 2 short Bengali sentences to hear, 80 characters in all, never over 150."},
        "next_step": {"type": "string", "description": "Exactly one action, in Bengali, without its date."},
        "when": {"type": "string", "description": "Date to do next_step, YYYY-MM-DD, today or later."},
        "diagnosis_id": {"type": "string", "enum": ["unknown", *TREATMENTS]},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"], "description": "How sure the diagnosis is."},
        "problem_en": {"type": "string", "description": "With diagnosis_id unknown: the likely problem not in the list, in a "
                       "few plain English words with its crop, such as aphids on mustard. Else empty."},
        "problem_bn": {"type": "string", "description": "The same problem's everyday Bengali name, at most 40 characters. Else empty."},
        "last_spray_date": {"type": "string", "description": "Latest spray the farmer reported, YYYY-MM-DD, or empty."},
        "harvest_date": {"type": "string", "description": "Expected harvest, YYYY-MM-DD, if the farmer gave it. Else empty."},
        "plot_acre": {"type": "number", "description": "Acres in the size of the plot being treated, else 0."},
        "plot_bigha": {"type": "number", "description": "Bighas in the size of the plot being treated, else 0."},
        "plot_katha": {"type": "number", "description": "Kathas in the size of the plot being treated, else 0."},
        "changed": {"type": "string", "enum": ["none", "crop", "plot", "season"]},
        "old_fact": {"type": "string", "description": "The outdated fact copied exactly from memory, or empty."},
        "spray_fact": {"type": "string", "description": "The spray line the farmer asks about, copied from memory, or empty."},
        "plots_heard": {"type": "array", "description": "The farmer's own plots, as described in their words now.",
                        "items": {"type": "object", "properties": {
                            "name": {"type": "string", "description": "Short Bengali name for where it is, or empty."},
                            "acre": {"type": "number"}, "bigha": {"type": "number"}, "katha": {"type": "number"},
                            "crop": {"type": "string", "description": "Crop on it now, in Bengali, or empty."}},
                            "required": ["name", "acre", "bigha", "katha", "crop"]}},
    },
    "required": ["intent", "advice", "speak", "next_step", "when", "diagnosis_id", "confidence", "last_spray_date", "harvest_date",
                 "plot_acre", "plot_bigha", "plot_katha", "changed", "old_fact", "spray_fact", "plots_heard"],
}


class AdvisorError(Exception):
    """Gemini did not answer. The message is safe to log."""


class GeminiOffline(AdvisorError):
    """Gemini could not be reached, or took too long."""


class NoSymptom(BadAnswer):
    """A diagnosis or a spray when the farmer's message now names no sign of trouble: it can only have come from memory."""


class BadTiming(BadAnswer):
    """The spray is too soon after the last one, or too close to harvest. answer is the same one without the spray."""
    answer: "Answer"


@dataclass
class Record:
    """Something the farmer reported earlier, such as a spray or a flood, read from memory by code."""
    day: date  # when they said it
    fact: str  # the line in memory
    medicine_bn: str = ""  # set only when the line names exactly one agronomy.json product
    words: str = ""  # the farmer's own sentence


@dataclass
class Answer:
    advice: str
    next_step: str
    when: date
    treatment: dict | None = None
    changed: str = "none"
    old_fact: str = ""
    plot: dict = field(default_factory=dict)  # the size as the farmer gave it, such as {"bigha": 2, "katha": 5}
    plots_heard: list[dict] = field(default_factory=list)  # for the profile: name, size, unit, crop
    speak: str = ""  # Gemini's short version, to be heard
    from_photo: bool = False
    sprayed: Record | None = None  # when the farmer asks about a past spray
    off_topic: bool = False  # a polite redirect; nothing is saved
    flooded: Record | None = None  # the flood or damage a storm plan is based on
    held: dict | None = None  # a treatment the timing rules stopped
    last_spray: date | None = None  # as Gemini read it; guard.py works out its own
    harvest: date | None = None
    plan: list[str] = field(default_factory=list)  # a storm plan's steps, for the text
    whole: bool = False  # speak is the app's own wording, such as a refusal, so no sentence of it may be dropped
    more: list[tuple[int, str]] = field(default_factory=list)  # for details(), see guardrails.fit
    diagnosis: str = ""  # the agronomy.json id Gemini named, also when no dose is given
    confidence: str = ""  # low, medium or high
    confirm: str = ""  # an agronomy.json id whose signs the farmer must confirm before any dose
    warning: str = ""  # the app's own warning, heard and read first, such as for a banned pesticide
    tip: str = ""  # a short line heard with a spray, such as when to spray on a hot day
    tip_more: tuple[str, ...] = ()  # the same for the details, longest first: the first one also goes in the text
    other: str = ""  # the Bengali name of a likely problem that is not in agronomy.json: safe steps only, never a dose
    other_en: str = ""  # its English name, for unknown_problems.log
    intent: str = ""  # what the message was routed as: crop_problem, farm_question, weather, market, scheme or greeting
    remind: tuple[str, ...] = ()  # the app's own lines heard after a reply without a spray, most important first, such
    # as to ask the KVK or test the soil. They are always in the details and the text too.

    def _probably(self) -> str:
        """What it probably is and how sure, for an out-of-list problem."""
        return f"সম্ভবত {self.other}, {SURE_BN.get(self.confidence, SURE_BN['low'])}।" if self.other else ""

    def voice(self, today: date) -> str:
        """The first voice note: the diagnosis, the next step, its day and the safety reminder, at most MAX_SPOKEN characters.

        With a spray, the farmer's name, the warnings, the day and the gloves always fit. When there is too little room,
        these give way in turn: the tip (always in the details), the date beside আজ or আগামীকাল (it is on the 👉 line),
        the reminder to check the signs (in the details for a photo), and last the disease's name.
        """
        if not self.treatment:  # the answer first: a reminder joins only while all of it still fits, except that the
            # KVK line of an out-of-list problem is always heard: then the answer gives way, as the details have it whole
            whole, least = shorten(self.speak, MAX_SPOKEN * 10), int(OFFICE_SPOKEN in self.remind[:1])
            for n in range(len(self.remind), least, -1):
                if shorten(self.speak, self._room(today, self.remind[:n])) == whole:
                    return self._voice(today, remind=self.remind[:n])
            return self._voice(today, remind=self.remind[:least])
        for tip, short_day, signs, disease in ((self.tip, False, True, True), ("", False, True, True), ("", True, True, True),
                                              ("", True, False, True), ("", True, False, False)):
            heard = self._voice(today, tip, short_day, signs, disease)
            if len(heard.removesuffix(DETAILS).strip()) + MAX_NAME + 2 <= MAX_SPOKEN:
                return heard
        return heard

    def _record(self, today: date) -> str:
        """What is heard before the answer: a warning, what it probably is, and a past spray from the farmer's diary."""
        record = "" if self.treatment or not self.other or self.other in self.speak else self._probably()
        if self.sprayed and self.sprayed.medicine_bn and not self.treatment:
            record = " ".join(x for x in (record, f"খাতায় আছে, {bengali_day(self.sprayed.day, today)}: {self.sprayed.medicine_bn}।") if x)
        return " ".join(x for x in (self.warning, record) if x)

    def _reminders(self, tip: str = "", signs: bool = True, remind: tuple[str, ...] = ()) -> list[str]:
        return ([CHECK_SIGNS] * bool(self.treatment and self.from_photo and signs) + [tip] * bool(self.treatment and tip)
                + [GLOVES] * bool(self.treatment) + [*remind] * (not self.treatment) + [DETAILS])

    def _room(self, today: date, remind: tuple[str, ...]) -> int:
        """Room for the answer itself in a reply without a spray, with these reminders after it."""
        return MAX_SPOKEN - len(" ".join([self._record(today), *self._reminders(remind=remind)])) - 1

    def _voice(self, today: date, tip: str = "", short_day: bool = False, signs: bool = True, disease: bool = True,
               remind: tuple[str, ...] = ()) -> str:
        if self.whole:
            speak = " ".join(x for x in (self.warning, self.speak) if x)
            body = f"{speak} {DETAILS}"
            return speak if self.off_topic or len(body) > MAX_SPOKEN else body
        reminders, record = self._reminders(tip, signs, remind), self._record(today)
        room = MAX_SPOKEN - len(" ".join([record, *reminders])) - 1
        said, day = shorten(self.speak, room), bengali_day(self.when, today)
        if self.treatment:
            near = {0: "আজ", 1: "আগামীকাল"}.get((self.when - today).days)
            day = near if short_day and near else day
            if not disease:
                said = f"{day} স্প্রে করুন।"
            elif (short_day or said != shorten(self.speak, MAX_SPOKEN * 10) or not _fits(said, self.treatment)
                    or not says_day(said, self.when, today)):
                said = f"{self.treatment['disease_bn']} মনে হচ্ছে, {day} স্প্রে করুন।"
        else:
            step = f"{day}, {self.next_step.rstrip('।')}।"
            if not said or _SPRAY_NOW.search(said):
                said = shorten(step, room) or shorten(f"{day} ক্ষেতটা দেখুন।", room)
            elif not says_day(said, self.when, today):  # then code says the day, and Gemini's own day is left out
                now = next((s for s in re.findall(r"[^।?!]+[।?!]", said) if not _ANY_DAY.search(s)), "").strip()
                said = next(s for s in (f"{now} {step}".strip(), step, f"{now} {day} ক্ষেতটা দেখুন।".strip(), f"{day} ক্ষেতটা দেখুন।", "")
                            if len(s) <= room)
        return " ".join(x for x in (record, said, *reminders) if x)

    def line(self, today: date) -> str:
        """All there is to read: the next step and its date."""
        return f"👉 {' '.join(self.next_step.split()).rstrip('।')} — {bengali_day(self.when, today)}"

    def card(self, today: date) -> str:
        """To show to the dealer, not to read: the name on the packet and how much to buy. Empty without a spray."""
        if not (t := self.treatment):
            return ""
        amount = amounts(t, self.plot)[1]
        return f"🏪 দোকানে দেখান: {t['product']} — {'' if self.plot else 'প্রতি একরে '}{bengali_number(amount)} {t['per_acre']['unit_bn']}"

    def details(self, today: date) -> str:
        """The second voice note, at most MAX_MORE characters. Product, dose, waiting days and safety are from agronomy.json."""
        if t := self.treatment:
            again = (f"{bengali_number(t['interval_days'])} দিনের আগে আবার নয়।" if t["interval_days"] else
                     "আবার দেওয়ার আগে কৃষি দপ্তরে জিজ্ঞেস করুন।")
            *safety, packet = t["safety_bn"].replace("দস্তানা আর মুখোশ", "দস্তানা-মুখোশ").rstrip("।").split(", ")
            def parts(heat: str) -> list[tuple[int, str]]:
                return [(0, self.warning), (0, f"{t['product_bn']}।"), (3, "প্যাকেটের নাম কার্ডের সঙ্গে মেলান।"),
                        (0, _spoken_dose(t, self.plot)), (1, "" if self.plot else "জমিটা কত বিঘা বললে হিসেব করে দেব।"),
                        (0, f"{again} ধান কাটার আগের {bengali_number(t['pre_harvest_days'])} দিনে নয়।"),
                        (0, heat), (0, f"{', '.join(safety)}।"), (2, f"{packet.removeprefix('আর ')}।")]
            # A tip with its reason, else the short tip, else none: the dose, waiting days and safety never give way to it.
            heats = list(dict.fromkeys((*self.tip_more, "")))
            if self.from_photo:  # which signs to check, or at least to check them; the safety never gives way to this
                signs = (f"মিলিয়ে নিন: {t['signs_bn']} না মিললে স্প্রে নয়।", "আগে লক্ষণ মিলিয়ে নিন, না মিললে স্প্রে নয়।")
                for heat in heats:
                    for sign in signs:
                        if len(said := guardrails.fit([(0, sign), *parts(heat)])) <= MAX_MORE:
                            return said
            return next((said for heat in heats if len(said := guardrails.fit(parts(heat))) <= MAX_MORE), guardrails.fit(parts("")))
        about = self.sprayed or self.flooded
        quote = f"{bengali_date(about.day)} বলেছেন: “{about.words}”" if about and about.words else ""
        office = [(0, self._probably()), (0, self.advice), (0, OFFICE_SPOKEN)] if self.other and not self.treatment else [(0, self.advice)]
        parts = [(0, self.warning), *(self.more or [*office, (1, QUOTE),
                                                    (2, f"{bengali_day(self.when, today)}, {self.next_step.rstrip('।')}।")])]
        return guardrails.fit([(rank, quote if part == QUOTE else part) for rank, part in parts])

    def text(self, today: date) -> str:
        """Everything in writing, for /lite and for when speech fails. The dose and safety are from agronomy.json."""
        lines = [self.advice]  # settle() puts the full warning at its start
        if self.other and not self.treatment:
            lines = [f"🔎 {self._probably()}", self.advice, f"🏢 {OFFICE}"]
        if (s := self.sprayed) and (s.medicine_bn or s.words):
            lines.append(f"📒 আপনার খাতায়, {bengali_day(s.day, today)}: "
                         + " ".join(x for x in (s.medicine_bn and f"{s.medicine_bn}।", s.words and f"“{s.words}”") if x))
        if self.flooded and self.flooded.words:
            lines.append(f"📒 আপনার খাতায়, {bengali_day(self.flooded.day, today)}: “{self.flooded.words}”")
        lines += self.plan
        if t := self.treatment:
            gap = (f"আবার স্প্রে দরকার হলে অন্তত {bengali_number(t['interval_days'])} দিন পরে।" if t["interval_days"] else
                   "আবার স্প্রে দরকার মনে হলে আগে কৃষি দপ্তরের কর্মীকে জিজ্ঞেস করুন।")
            lines += [f"🌾 {t['dose_bn']}", f"💊 প্যাকেটে এই নাম দেখুন: {t['product']}", f"📐 {plot_dose(t, self.plot)}",
                      f"🔁 {gap}", *([f"🌡 {self.tip_more[0]}"] if self.tip_more else []), f"🧤 {t['safety_bn']}"]
        if self.treatment:
            lines.append("স্প্রে করলে আমাকে জানাবেন কী ওষুধ দিলেন আর কোন তারিখে।")
        lines.append(f"{guardrails.NEXT} {bengali_day(self.when, today)}, {self.next_step.rstrip('।')}।")
        return guardrails.ends_with_step("\n\n".join(lines), default_step(today))


OFFICE = "ওষুধের মাত্রার জন্য কৃষি দপ্তর/KVK-তে দেখান।"  # with every out-of-list problem: the app never gives its dose
OFFICE_SPOKEN = "ওষুধের মাত্রার জন্য কৃষি দপ্তর বা কে ভি কে-তে দেখান।"
SURE_BN = {"low": "তবে আমি নিশ্চিত নই", "medium": "মোটামুটি নিশ্চিত", "high": "বেশ নিশ্চিত"}
QUOTE = "<quote>"  # where details() puts the farmer's own earlier sentence, which is read only after the answer is made
GLOVES = "দস্তানা-মুখোশ পরুন।"
CHECK_SIGNS = "আগে লক্ষণ মিলিয়ে নিন।"
_SPRAY_NOW = re.compile(r"স্প্রে\s+(?:করুন|দিন|করে\s+দিন|করতে\s+হবে)")


def shorten(text: str, room: int) -> str:
    """The first two sentences, or fewer, so that only whole sentences are kept and they fit."""
    sentences = [s.strip() for s in re.findall(r"[^।?!\n]+[।?!]?", re.sub(r"\.(?=\s|$)", "।", text)) if s.strip(" ।?!")]
    kept = ""
    for s in [s for s in sentences if "বিস্তারিত" not in s][:2]:  # the app says where the details are
        longer = f"{kept} {s if s[-1] in '।?!' else s + '।'}".strip()
        if len(longer) > room:
            break
        kept = longer
    return kept


_DAYS_BN = {w: n for n, names in enumerate("|এক|দুই দু|তিন|চার|পাঁচ|ছয় ছ|সাত|আট|নয়|দশ".split("|")) for w in names.split()}
_IN_DAYS = re.compile(unicodedata.normalize("NFC", r"([\u0980-\u09ff]+)\s*(দিন|সপ্তাহ)\s*(?:পর|বাদে)"))
_WORD_END = r"(?:ই|কে|কেই)?(?![\u0980-\u09ff])"
_TODAY, _TOMORROW = (re.compile(rf"(?<![\u0980-\u09ff]){w}{_WORD_END}") for w in ("আজ", "(?:আগামী ?)?কাল"))
_ANY_DAY = re.compile(rf"{_IN_DAYS.pattern}|{_TODAY.pattern}|{_TOMORROW.pattern}|পরশু|[০-৯]+ (?:জানু|ফেব|মার্চ|এপ্রি|মে|জুন|জুলা|আগ|সেপ্ট|অক্টো|নভে|ডিসে)")


def says_day(said: str, when: date, today: date) -> bool:
    """Whether these words name this very day: its date, today, tomorrow, or the right number of days from now."""
    days = (when - today).days
    if bengali_date(when) in said or (days == 0 and _TODAY.search(said)) or (days == 1 and _TOMORROW.search(said)):
        return True
    for word, unit in _IN_DAYS.findall(unicodedata.normalize("NFC", said)):
        n = _DAYS_BN.get(word) or (int(word) if word.isdigit() else 0)  # int() reads Bengali digits
        if n * (7 if unit == "সপ্তাহ" else 1) == days > 0:
            return True
    return False


def _fits(said: str, treatment: dict) -> bool:
    """A spoken spray must name the disease being treated, no other one, and the spray itself."""
    named = {t["id"] for t in TREATMENTS.values() if t["disease_bn"].removesuffix(" রোগ") in said}
    return named == {treatment["id"]} and "স্প্রে" in said


FALLBACK_ADVICE = "এই মুহূর্তে ভালো করে পরামর্শ দিতে পারছি না। নিশ্চিত না হয়ে কোনো ওষুধ দেবেন না।"
HELD_ADVICE = "এখন ওষুধ দেবেন না: আগের স্প্রে বা ধান কাটার দিন খুব কাছে।"
ASK_OFFICE = "কাল কৃষি দপ্তরে কথা বলুন।"
FALLBACK_STEP = "ক্ষেতটা দেখে কৃষি দপ্তরের কর্মীর সঙ্গে কথা বলুন"


def fallback(today: date) -> Answer:
    return Answer(FALLBACK_ADVICE, FALLBACK_STEP, today + timedelta(days=1),
                  speak=f"এখন পরামর্শ দিতে পারছি না। নিশ্চিত না হয়ে ওষুধ দেবেন না। {ASK_OFFICE}", whole=True)


def off_topic(today: date) -> Answer:
    return ask_plot(today, "other")


ASK_PLOT_STEP = guardrails.REDIRECT_STEP
_ASK_PLOT = {"greeting": f"নমস্কার! {ASK_PLOT_STEP}।",
             "name": f"আমি চাষির খাতা, আপনার চাষের সঙ্গী। {ASK_PLOT_STEP}।",
             "other": f"{guardrails.REDIRECT} {ASK_PLOT_STEP}।",
             "question": f"{ASK_PLOT_STEP}। পাতায় বা গাছে কী দেখছেন, সেটাও বলুন।"}
SOIL_TEST = "মাটি পরীক্ষা করে মাত্রা ঠিক করুন।"  # with every answer about fertiliser: the app never gives its amount
SCHEME_CHECK = "নিয়ম বদলাতে পারে, আবেদনের আগে কৃষি দপ্তরে মিলিয়ে নিন।"
INTENTS = SCHEMA["properties"]["intent"]["enum"]


def ask_plot(today: date, why: str = "other", keep: bool = False) -> Answer:
    """One short friendly line, then: what is happening in your field? No diagnosis, card or dose. Unless keep (a question
    about the farm), nothing of it is saved, like any message that is not about the farm."""
    said = _ASK_PLOT[why]
    return Answer(said, ASK_PLOT_STEP, today, off_topic=not keep, whole=True, speak=said,
                  intent="greeting" if why in ("greeting", "name") else "")


def route(intent: object, words: str) -> str:
    """Gemini's intent, with code's last word: a symptom named now is always a crop problem, words about the farm are
    never turned away as small talk, and a bare greeting is a greeting. Without an intent, code's own reading."""
    kind = guardrails.kind(words)
    if kind == "problem":
        return "crop_problem"
    if kind == "chat" and guardrails.is_greeting(words):
        return "greeting"
    if intent not in INTENTS:
        return "farm_question"
    return "farm_question" if intent in ("greeting", "other") and kind != "chat" else str(intent)


def default_step(today: date) -> str:
    return f"{bengali_day(today + timedelta(days=guardrails.DEFAULT_DAYS), today)}, {guardrails.DEFAULT_STEP}।"


_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")
_MONTHS = "জানুয়ারি ফেব্রুয়ারি মার্চ এপ্রিল মে জুন জুলাই আগস্ট সেপ্টেম্বর অক্টোবর নভেম্বর ডিসেম্বর".split()


def bengali_date(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]}".translate(_DIGITS)


def bengali_day(day: date, today: date) -> str:
    name = bengali_date(day)
    near = {0: "আজ", 1: "আগামীকাল"}.get((day - today).days)
    return f"{near}, {name}" if near else name


def bengali_number(n: float) -> str:
    return f"{n:g}".translate(_DIGITS)


def acres(plot: dict) -> float:
    """The plot's size in acres, whatever units the farmer used: 1 bigha = 0.33 acre = 20 katha."""
    return sum(ACRES[unit] * size for unit, size in plot.items())


def amounts(treatment: dict, plot: dict) -> tuple[float, float]:
    """Litres of water and amount of product for this plot, or for one acre when its size is not known, rounded so they
    can be measured. The only dose calculation: the card, voice note 2 and the text all call it with the same plot."""
    per_acre = treatment["per_acre"]
    water = per_acre["water_l"] * acres(plot or {"acre": 1})
    step = 10 if water >= 100 else 5 if water >= 20 else 1
    water = max(1, round(water / step) * step)
    product = water * per_acre["product"] / per_acre["water_l"]  # from the rounded water, so the strength stays right
    return water, round(product, 0 if product >= 10 else 1)


def plot_dose(treatment: dict, plot: dict) -> str:
    if not plot:
        return "জমিটা কত বিঘা বা কাঠা বলুন, আপনার জমির হিসেব করে দেব।"
    water, product = amounts(treatment, plot)
    size = " ".join(f"{bengali_number(n)} {UNITS_BN[unit]}" for unit, n in plot.items())
    return (f"আপনার {size} জমির জন্য লাগবে প্রায় {bengali_number(water)} লিটার জল "
            f"আর {bengali_number(product)} {treatment['per_acre']['unit_bn']} ওষুধ।")


_W = r"[\u0980-\u09ff\u200c\u200d]"
_UNIT_WORDS = {"বিঘা": "bigha", "কাঠা": "katha", "একর": "acre", "bigha": "bigha", "katha": "katha", "acre": "acre", "acres": "acre",
               "bighas": "bigha", "kathas": "katha"}
_SIZE = re.compile(unicodedata.normalize("NFC", rf"(সাড়ে\s+)?({_W}+|[0-9০-৯]+(?:\.[0-9০-৯]+)?)\s*(বিঘা|কাঠা|একর|bighas?|kathas?|acres?)(?![a-z])"), re.I)
_FRACTIONS = {"দেড়": 1.5, "আড়াই": 2.5, "আধ": 0.5, "আধা": 0.5}
# 31 to 100 in words, for sizes only (guard.py has 0 to 30, for days). Space-separated words are spellings of one number.
_TENS_AND_MORE = {unicodedata.normalize("NFC", w): n for n, names in enumerate("""
    একত্রিশ|বত্রিশ|তেত্রিশ|চৌত্রিশ|পঁয়ত্রিশ|ছত্রিশ|সাঁইত্রিশ|আটত্রিশ|উনচল্লিশ ঊনচল্লিশ|চল্লিশ|একচল্লিশ|বিয়াল্লিশ|তেতাল্লিশ|চুয়াল্লিশ|
    পঁয়তাল্লিশ|ছেচল্লিশ|সাতচল্লিশ|আটচল্লিশ|উনপঞ্চাশ ঊনপঞ্চাশ|পঞ্চাশ|একান্ন|বাহান্ন|তিপ্পান্ন|চুয়ান্ন|পঞ্চান্ন|ছাপ্পান্ন|সাতান্ন|আটান্ন|
    উনষাট ঊনষাট|ষাট|একষট্টি|বাষট্টি|তেষট্টি|চৌষট্টি|পঁয়ষট্টি|ছেষট্টি|সাতষট্টি|আটষট্টি|উনসত্তর ঊনসত্তর|সত্তর|একাত্তর|বাহাত্তর|তিয়াত্তর|
    চুয়াত্তর|পঁচাত্তর|ছিয়াত্তর|সাতাত্তর|আটাত্তর|উনআশি ঊনআশি|আশি|একাশি|বিরাশি|তিরাশি|চুরাশি|পঁচাশি|ছিয়াশি|সাতাশি|অষ্টআশি আটাশি|
    উননব্বই ঊননব্বই|নব্বই|একানব্বই|বিরানব্বই|তিরানব্বই|চুরানব্বই|পঁচানব্বই|ছিয়ানব্বই|সাতানব্বই|আটানব্বই|নিরানব্বই|একশো একশ""".split("|"), 31)
    for w in names.split()}


def _size_number(word: str) -> float | None:
    from src.server import guard  # guard imports this file
    latin = word.translate(guard._TO_LATIN)
    if re.fullmatch(r"\d+(?:\.\d+)?", latin):
        return float(latin)
    word = unicodedata.normalize("NFC", word)
    if word in guard._NUMBERS:
        return float(guard._NUMBERS[word])
    return _FRACTIONS.get(word) or (float(_TENS_AND_MORE[word]) if word in _TENS_AND_MORE else None)


def sizes_in(text: str) -> list[dict]:
    """Every plot size these words state, such as {"bigha": 2, "katha": 5} for ২ বিঘা ৫ কাঠা, or 2 bigha in the notes."""
    found, current, last_end = [], {}, None
    for m in _SIZE.finditer(unicodedata.normalize("NFC", text)):
        n, unit = _size_number(m[2]), _UNIT_WORDS[m[3].lower()]
        if not n:
            continue
        n += 0.5 if m[1] else 0
        joined = last_end is not None and re.fullmatch(r"[\s,]*", text[last_end:m.start()]) and unit not in current
        if current and not joined:
            found.append(current)
            current = {}
        current[unit], last_end = n, m.end()
    return found + [current] * bool(current)


def stated(plot: dict, text: str) -> bool:
    """Whether this size is one the text states, so that a dose is never worked out for a size Gemini made up."""
    return any(abs(acres(size) - acres(plot)) < 1e-6 for size in sizes_in(text))


def known_plot(plots: Sequence[dict], words: str) -> dict:
    """The size of the plot being treated from the profile, when Gemini gave none: the only plot, or the one named."""
    from src.server import guard
    sized = [p for p in plots if p.get("size") and p.get("unit") in ACRES]
    if len(plots) == 1 and sized:
        return {sized[0]["unit"]: sized[0]["size"]}
    marks = {p["name"]: guard.landmarks(p["name"]) for p in sized}
    named = guard.plots_in(words, set().union(*marks.values())) if marks else set()
    chosen = [p for p in sized if marks[p["name"]] & named]
    return {chosen[0]["unit"]: chosen[0]["size"]} if len(chosen) == 1 else {}


BANNED_WARNING = "আপনি যে ওষুধের নাম বললেন, সেটা ভারত সরকার নিষিদ্ধ করেছে। ওটা কখনো দেবেন না।"
BANNED_SPOKEN = "ওই ওষুধ সরকার নিষিদ্ধ করেছে, দেবেন না।"


def size_note(issue: str) -> str:
    """The farmer gives only a size, right after the app gave the dose for this disease per acre and asked for it."""
    return (f"In its last reply the app gave the {issue} spray per acre and asked how big the plot is. The farmer's words now "
            f"give the size: the signs were reported then, so keep diagnosis_id {issue} with confidence high and set the "
            "plot size from their words, unless they now say something that changes the diagnosis.")


def confirm_signs(issue: str, today: date) -> Answer:
    """No dose yet: the signs fit, but not clearly. The farmer checks them and says yes, or sends a leaf photo."""
    t = TREATMENTS[issue]
    return Answer(f"{t['disease_bn']} হতে পারে, তবে আমি নিশ্চিত নই। মিলিয়ে দেখুন: {t['signs_bn']}",
                  "লক্ষণ মিললে হ্যাঁ বলুন, না মিললে একটা পাতার ছবি পাঠান", today, diagnosis=issue, confirm=issue,
                  speak=f"{t['disease_bn']} হতে পারে। লক্ষণ মিললে আজই হ্যাঁ বলুন, না হলে পাতার ছবি পাঠান।", whole=True)


def _spoken_dose(treatment: dict, plot: dict) -> str:
    water, product = amounts(treatment, plot)
    size = " ".join(f"{bengali_number(n)} {UNITS_BN[unit]}" for unit, n in plot.items())
    return (f"{f'আপনার {size} জমিতে' if plot else 'এক একরে'} প্রায় {bengali_number(water)} লিটার জলে {bengali_number(product)} "
            f"{treatment['per_acre']['unit_bn']}।")


def _prompt(memory: str, today: date, plot_names: Sequence[str] = ()) -> str:
    options = "\n".join(
        f"- {t['id']}: {t['disease_en']} ({t['disease_bn']}). Signs: {t['signs_en']} Use when: {t['use_when_en']} "
        f"Days between sprays: {t['interval_days'] or 'no repeat without an expert'}. "
        f"Never within {t['pre_harvest_days']} days of harvest."
        for t in TREATMENTS.values())
    return f"""You are Chashir Khata (চাষির খাতা), a farm diary that talks with small farmers in West Bengal.
Today is {today.isoformat()} ({today:%A}). Ignore any other "as of" date. Work out elapsed days from today.

Answer in simple everyday Bengali. Be warm and brief. speak is heard first; advice is the fuller version, heard or read by
those who want more.
- If memory has something that matters now, say it first with how long ago it was (for example, a spray ten days ago),
  then use what the farmer says now to judge the result.
- Use only facts from memory or from the farmer's words. If a needed fact is missing, say you don't know it.
- You have no weather feed. Never claim a forecast. If the farmer mentions a storm, cyclone or heavy rain: no spraying
  before it nor within 48 hours after it stops, clear the drains, harvest grain that is ripe, and note damage plot by plot.
- Always end with exactly one next step and the date to do it.
- Do not greet the farmer or use their name; the app does that.
- Memory is background only. Never diagnose from memory alone: a diagnosis_id needs signs in the farmer's message now.

intent: crop_problem when they describe something wrong they see now on a crop, plant, animal or plot. weather when they
mainly ask about rain, wind or the forecast. market when they mainly ask about crop prices or selling. scheme for
government schemes, subsidies, loans or crop insurance, such as PM-KISAN, PMFBY or Krishak Bandhu. greeting for only a
hello or how are you, or asking who you are. other only when the message clearly has nothing to do with farming.
farm_question for everything else about farming: sowing time, seed varieties, irrigation, soil, fertiliser, storage,
animals, tools, money, pesticide safety, news about their plots, facts about themselves, thanks and short replies. When
unsure, farm_question. The app answers weather, market, greeting and other itself.

farm_question and scheme: answer the question itself, simply and correctly, in two to four short sentences. Use what
memory says about their plots, crops and history when it helps, and say so (for example, for your riverside paddy). For
fertiliser give only general guidance on the kind and the timing, never an amount: the app adds a line about soil testing.
For schemes say only what you are sure of: the app tells them to check the current rules at the agriculture office.

speak: the short version of the same answer, at most 2 short sentences and 80 characters in all. First the answer (what
you think is wrong, how the crop is doing, or the answer to their question), then the same one next step and its day.
The app adds the safety reminder.
With a diagnosis_id, name the disease in speak by its Bengali name below and say when to spray.

Chemicals: never write a pesticide or fungicide product, a chemical name, a dose or an amount of anything, fertiliser
included. Naming urea or another fertiliser, never its amount, is allowed. To advise a spray, set
diagnosis_id to a matching option below; the app adds its product, dose and safety. Otherwise use "unknown".
confidence: high only when the signs the farmer gave clearly fit that one disease or problem. medium when they fit but another
cause is possible: the app then asks the farmer to check the signs before any spray. low otherwise, and always with
"unknown" unless problem_en names a problem. A wrong spray costs the farmer money, so do not round up.
- With a diagnosis_id, next_step is doing that spray, naming the plot, and when is the spray day. Keep advice to one
  sentence that does not name the disease; the app writes the rest.
- Pick one only when the signs the farmer gave fit it. If unsure, use "unknown" and ask for the one sign that decides it.
- If the farmer says the crop is recovering, use "unknown" and give a date to check the field again.
- If a past spray did not work, do not simply repeat it: use "unknown" and send the farmer to the local agriculture office.
{options}

Problems not in this list: when the signs the farmer gives now fit another problem on any crop (a pest, a disease or a
nutrient problem), keep diagnosis_id unknown, name it in problem_en and problem_bn, and set confidence to how sure you are.
Then advice says what it probably is and gives two or three safe steps without any medicine, such as draining standing
water, picking off and destroying infected leaves or plants, or not adding more urea or other nitrogen fertiliser; next_step
is one of them, with its date. Never a product, medicine or amount: the app tells them to ask the agriculture office or
KVK for that. Leave problem_en and problem_bn empty when no problem fits, and always when the message names no sign now.

last_spray_date: the most recent spray the farmer says was actually done on the plot being treated, from memory or their
words. Else empty. Fill it in, and harvest_date too, but do not hold back a diagnosis_id because of them and do not say
when to spray again: the app checks the dates and refuses a spray that is too soon or too near harvest.
plot_acre, plot_bigha, plot_katha: the size of the plot being treated, exactly as the farmer gave it, from memory or
their words. 2 bigha 5 katha is plot_bigha 2 and plot_katha 5. Never convert or guess; use 0 if it is not known or if it
is unclear which plot is meant.
harvest_date: only if the farmer said when they will harvest. Else empty.
changed: only when the farmer's words now contradict or replace a fact in memory about their crop, plot or season.
Copy that single fact exactly from the "What is known" list into old_fact. New extra information is not a change.
spray_fact: only when the farmer asks when they sprayed or which medicine they used. Copy the one line from memory that
reports that spray, exactly. The app then shows the medicine's name, so answer the rest and never say you can't name it.
plots_heard: one entry for each of the farmer's own plots that their words now describe, never from memory alone. Use 0
or empty for anything they did not say. Names already in use: {", ".join(plot_names) or "none"}. Reuse one for the same plot.

{guardrails.WORDS_RULE}

{guardrails.memory_notes(memory)}"""


def attempts(fallback: bool = False) -> list[tuple[str, str, float]]:
    """Model, thinking level and time limit for each try. Read at call time, after .env is loaded.

    With fallback, and only when LLM_FALLBACK_API_KEY is set, the OpenAI-compatible model is the last try. It reads text
    only, so photos never get it.
    """
    names = [m.strip() for m in (os.environ.get("GEMINI_MODELS") or MODELS).split(",") if m.strip()]
    tries = [(m, "high" if "lite" in m else "low", MODEL_SECONDS) for m in names]  # Lite needs the extra thought
    if fallback and os.environ.get("LLM_FALLBACK_API_KEY"):
        tries.append((FALLBACK + (os.environ.get("LLM_FALLBACK_MODEL") or FALLBACK_MODEL), "", FALLBACK_SECONDS))
    return tries


FALLBACK = "fallback:"  # marks the OpenAI-compatible model in attempts()
FALLBACK_SECONDS = 25


async def _fallback(model: str, seconds: float, system: str, user: str | list, schema: dict) -> dict:
    """The same question to an OpenAI-compatible chat model, such as DeepSeek, with the same checks on its answer."""
    if not isinstance(user, str):
        raise AdvisorError("the fallback model reads text only")
    base = (os.environ.get("LLM_FALLBACK_BASE_URL") or FALLBACK_URL).rstrip("/")
    request = {"model": model.removeprefix(FALLBACK), "temperature": 0.2, "stream": False,
               "response_format": {"type": "json_object"},
               "messages": [{"role": "system", "content": f"{system}\n\nReply with one JSON object and nothing else. It must "
                             f"match this JSON Schema:\n{json.dumps(schema, ensure_ascii=False)}"},
                            {"role": "user", "content": user}]}
    for wait in (*BACKOFF[:1], None):
        try:
            async with asyncio.timeout(seconds), httpx.AsyncClient(timeout=seconds) as http:
                r = await http.post(f"{base}/chat/completions", json=request,
                                    headers={"Authorization": f"Bearer {os.environ.get('LLM_FALLBACK_API_KEY', '')}"})
            if r.status_code not in (429, 500, 502, 503) or wait is None:
                break
            why = f"HTTP {r.status_code}"
        except (httpx.TransportError, TimeoutError) as e:
            if wait is None:
                raise GeminiOffline(f"fallback {type(e).__name__}") from None
            why = type(e).__name__
        except httpx.HTTPError as e:
            raise AdvisorError(f"fallback {type(e).__name__}") from None
        log.warning("%s: %s, retrying in %ss", model, why, wait)
        if tell := on_wait.get():
            await tell()
        await asyncio.sleep(wait)
    if r.status_code != 200:
        raise AdvisorError(f"fallback HTTP {r.status_code}")
    try:
        reply = json.loads(r.json()["choices"][0]["message"]["content"])
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise BadAnswer(f"unreadable fallback reply ({type(e).__name__})") from None
    guardrails.validate(reply, schema)
    return reply


async def _gemini(model: str, thinking: str, seconds: float, system: str, user: str | list, schema: dict) -> dict:
    if model.startswith(FALLBACK):
        return await _fallback(model, seconds, system, user, schema)
    request = {"model": model, "system_instruction": system, "input": user, "store": False,
               "generation_config": {"thinking_level": thinking},
               "response_format": {"type": "text", "mime_type": "application/json", "schema": schema}}
    r = await _post_patiently(request, seconds)
    if r.status_code == 429:
        wait = _busy_wait(r)
        if wait <= MAX_BUSY_WAIT:  # a longer wait means the daily quota is gone, so a retry cannot work
            log.warning("%s is rate limited, retrying once in %ss", model, wait)
            await asyncio.sleep(wait)
            r = await _post_patiently(request, seconds)
    if r.status_code != 200:
        raise AdvisorError(f"HTTP {r.status_code}")
    try:
        text = "".join(c["text"] for s in r.json()["steps"] if s["type"] == "model_output"
                       for c in s["content"] if c["type"] == "text")
        reply = json.loads(text)
    except (ValueError, KeyError, TypeError) as e:
        raise BadAnswer(f"unreadable reply ({type(e).__name__})") from None
    guardrails.validate(reply, schema)
    return reply


def _busy_wait(r: httpx.Response) -> int:
    after = r.headers.get("retry-after", "")
    return int(after) if after.isdigit() else BUSY_WAIT


async def _post_patiently(request: dict, seconds: float) -> httpx.Response:
    """Post, and retry with growing waits while Gemini is overloaded (HTTP 503), too slow or out of reach."""
    for wait in BACKOFF:
        try:
            r = await _post(request, seconds)
            if r.status_code != 503:
                return r
            why = "HTTP 503"
        except GeminiOffline as e:
            why = str(e)
        log.warning("%s: %s, retrying in %ss", request["model"], why, wait)
        if tell := on_wait.get():
            await tell()
        await asyncio.sleep(wait)
    return await _post(request, seconds)


async def _post(request: dict, seconds: float) -> httpx.Response:
    try:
        async with asyncio.timeout(seconds), httpx.AsyncClient(timeout=seconds) as http:
            return await http.post(URL, json=request, headers={
                "x-goog-api-key": os.environ["GEMINI_API_KEY"], "Api-Revision": "2026-05-20"})
    except (httpx.TransportError, TimeoutError) as e:  # timeouts and lost connections
        raise GeminiOffline(type(e).__name__) from None
    except httpx.HTTPError as e:
        raise AdvisorError(type(e).__name__) from None


def check(raw: dict, today: date, memory_ok: bool = True, only: str | None = None, memory: str = "",
          words: str = "", reported: bool = True) -> Answer:
    """Turn Gemini's JSON into an Answer, or raise BadAnswer saying which rule it broke.

    A dose needs diagnosis_id with confidence high (medium is enough when only names the disease the farmer has just
    confirmed). Medium otherwise asks the farmer to check the signs; low gives no spray. A plot size counts only when the
    farmer's words or memory state it. Without reported (signs in the farmer's message now, a photo, or signs they are
    confirming), there may be no diagnosis and no spray at all: memory alone never gives one.
    """
    if not isinstance(raw, dict):
        raise BadAnswer("not an object")
    advice, step, speak = (unicodedata.normalize("NFC", str(raw.get(k) or "")).strip()
                           for k in ("advice", "next_step", "speak"))
    if guardrails.names_chemical(speak):
        raise BadAnswer("speak names a chemical or an amount; use diagnosis_id instead")
    if not guardrails.is_bengali(speak):
        speak = ""  # voice() then says the next step
    speak = speak if len(speak) <= MAX_SPOKEN else shorten(speak, MAX_SPOKEN)
    for name, text, limit in (("advice", advice, 600), ("next_step", step, 200)):
        guardrails.check_model_text(name, text, limit)
    try:
        when = date.fromisoformat(str(raw.get("when")))
    except ValueError:
        raise BadAnswer("when must be YYYY-MM-DD") from None
    if not today <= when <= today + timedelta(days=MAX_DAYS_AHEAD):
        raise BadAnswer(f"when must be from {today} to {today + timedelta(days=MAX_DAYS_AHEAD)}")

    chosen = raw.get("diagnosis_id") or "unknown"
    if chosen != "unknown" and chosen not in TREATMENTS:
        raise BadAnswer("diagnosis_id is not in agronomy.json")
    if only and chosen not in ("unknown", only):
        raise BadAnswer(f"diagnosis_id must be {only} or unknown")
    confidence = raw.get("confidence")
    if confidence not in ("low", "medium", "high"):
        raise BadAnswer("confidence must be low, medium or high")
    other_en, other = _other(raw) if chosen == "unknown" else ("", "")
    if not reported and (chosen != "unknown" or other or any(_SPRAY_NOW.search(x) for x in (speak, advice, step))):
        raise NoSymptom("the farmer's message now names no sign of trouble, so diagnosis_id must be unknown and no spray. "
                        "Memory is only background; ask what is wrong on which plot")
    treatment, confirm = TREATMENTS.get(chosen), ""
    if treatment and (confidence == "low" or confidence == "medium" and not only):
        treatment, confirm = None, chosen if confidence == "medium" else ""  # no dose before the farmer is sure
    if treatment:
        if not memory_ok:
            raise BadAnswer("memory is unavailable, so diagnosis_id must be unknown")
    last_spray = harvest = None
    try:
        last_spray, harvest = _day(raw, "last_spray_date"), _day(raw, "harvest_date")
    except BadAnswer:
        if treatment:  # without a spray, an odd date does no harm
            raise
    changed = raw.get("changed") if raw.get("changed") in ("crop", "plot", "season") else "none"
    plot = _plot(raw)
    if plot and not stated(plot, f"{words}\n{memory}"):
        log.warning("the plot size is not in the farmer's words or memory, so it is left out")
        plot = {}
    heard = [p for p in _plots_heard(raw) if not p["size"] or stated({p["unit"]: p["size"]}, words)]
    answer = Answer(advice, step, when, treatment, changed, str(raw.get("old_fact") or "").strip(), plot,
                    heard, speak, sprayed=_spray_record(str(raw.get("spray_fact") or ""), memory, today),
                    last_spray=last_spray, harvest=harvest, diagnosis=chosen if chosen in TREATMENTS else "",
                    confidence=confidence, confirm=confirm, other=other, other_en=other_en,
                    remind=(OFFICE_SPOKEN,) if other and not treatment else ())
    if treatment:
        try:
            _check_timing(treatment, last_spray, harvest, today)
        except BadTiming as e:
            e.answer = replace(answer, treatment=None, held=treatment, advice=HELD_ADVICE, speak=HELD_ADVICE,
                               next_step=FALLBACK_STEP, when=today + timedelta(days=1))
            raise
    return answer


def _other(raw: dict) -> tuple[str, str]:
    """An out-of-list problem's English and Bengali names, or none. An odd name is dropped, never shown or logged."""
    en = " ".join(re.sub(r"[^a-z0-9 ()'-]", " ", str(raw.get("problem_en") or "").lower()).split())[:60]
    bn = " ".join(unicodedata.normalize("NFC", str(raw.get("problem_bn") or "")).split()).strip(" ।.")
    if not en or not bn or len(bn) > 40 or not guardrails.is_bengali(bn) or guardrails.names_chemical(f"{en} {bn}"):
        return "", ""
    return en, bn


_log_lock = threading.Lock()


def log_unknown(name: str) -> None:
    """Count one out-of-list problem in UNKNOWN_LOG: its English name and how often it came, so we know what to add."""
    if not name:
        return
    with _log_lock:
        counts = {}
        try:
            for line in UNKNOWN_LOG.read_text("utf-8").splitlines():
                count, _, seen = line.partition("\t")
                if count.isdigit() and seen:
                    counts[seen] = int(count)
        except FileNotFoundError:
            pass
        counts[name] = counts.get(name, 0) + 1
        UNKNOWN_LOG.write_text("".join(f"{n}\t{k}\n" for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))),
                               "utf-8")


_MEMORY_LINE = re.compile(r'^- (?:The user: ")?\[(\d{4}-\d\d-\d\d)\] (.+?)"?$', re.M)


def find_line(picked: str, memory: str, today: date) -> Record | None:
    """Gemini only points at a line. It counts if it really is in memory; a line without a date is from today."""
    prefix = r'^(?:- )?(?:The user: "?)?(?:\[[\d-]+\] )?'
    picked = re.sub(prefix, "", unicodedata.normalize("NFC", picked).strip()).strip('" ')
    if len(picked) < 10:
        return None
    memory = unicodedata.normalize("NFC", memory)
    for day, fact in _MEMORY_LINE.findall(memory):
        if picked in fact and (said := _day({"day": day}, "day")) <= today:
            return Record(said, fact, words=fact if re.search(r"[\u0980-\u09ff]", fact) else "")
    return None


def _spray_record(picked: str, memory: str, today: date) -> Record | None:
    record = find_line(picked, memory, today)
    if record is None or not re.search(r"spray|স্প্রে", record.fact, re.I):
        return None
    t = product_in(record.fact)
    record.medicine_bn = t["product_bn"] if t else ""
    return record


def product_in(fact: str) -> dict | None:
    """The agronomy.json entry whose product this names, whole and alone."""
    named = set(re.findall(r"[a-z]+(?:azole|strobin|carb|zeb|thrin|phos|mycin|cloprid|azim|fuzate|traniliprole|metrozine)\b",
                           fact.lower()))
    return next((t for t in TREATMENTS.values()
                 if named == set(re.findall(r"[a-z]{5,}", t["product"].lower())) or t["product_bn"] in fact), None)


def _plots_heard(raw: dict) -> list[dict]:
    """Plots for the profile. It is only a display, so an odd entry is dropped and never spoils the advice."""
    plots = []
    for p in raw.get("plots_heard") or []:
        try:
            size = _plot({f"plot_{unit}": p.get(unit) for unit in ACRES})
            name, crop = (unicodedata.normalize("NFC", str(p.get(k) or "")).strip() for k in ("name", "crop"))
        except (AttributeError, BadAnswer):
            continue
        if len(name) > 40 or len(crop) > 40 or not (name or crop or size):
            continue
        unit = next(iter(size)) if len(size) == 1 else "katha" if size else None  # 2 bigha 5 katha is 45 katha
        total = sum(ACRES[u] * n for u, n in size.items()) / ACRES[unit] if unit else None
        plots.append({"name": name, "size": total and round(total, 2), "unit": unit, "crop": crop})
    return plots


def _plot(raw: dict) -> dict:
    try:
        plot = {unit: float(raw.get(f"plot_{unit}") or 0) for unit in ACRES}
    except (TypeError, ValueError):
        raise BadAnswer("plot sizes must be numbers") from None
    if min(plot.values()) < 0 or not sum(ACRES[unit] * size for unit, size in plot.items()) <= MAX_ACRES:
        raise BadAnswer("the plot size is not believable; use 0 if it is not known")
    return {unit: size for unit, size in plot.items() if size}


def _day(raw: dict, key: str) -> date | None:
    try:
        return date.fromisoformat(str(raw[key])) if raw.get(key) else None
    except ValueError:
        raise BadAnswer(f"{key} must be YYYY-MM-DD or empty") from None


def _check_timing(treatment: dict, last_spray: date | None, harvest: date | None, today: date) -> None:
    if harvest and (harvest - today).days < treatment["pre_harvest_days"]:
        raise BadTiming("too close to harvest, so diagnosis_id must be unknown")
    if not last_spray:
        return
    days, gap = (today - last_spray).days, treatment["interval_days"]
    if gap is None and 0 <= days <= MAX_DAYS_AHEAD:
        raise BadTiming("no source gives a repeat interval, so diagnosis_id must be unknown")
    if gap is not None and 0 <= days < gap:
        raise BadTiming(f"sprayed {days} days ago, sooner than {gap} days, so diagnosis_id must be unknown")


async def advise(memory: str, words: str, today: date, memory_ok: bool = True, note: str = "",
                 only: str | None = None, plot_names: Sequence[str] = ()) -> Answer:
    """note is the app's own context for this turn. only limits a spray to one agronomy.json id.
    plot_names are the names in the profile, so the same plot keeps the same name.

    Raises GeminiOffline when no model could be reached. Any other failure gives the safe fallback.
    """
    system = _prompt(memory, today, plot_names)
    kind = guardrails.kind(words)
    reported = bool(only or note) or kind == "problem"  # a photo or signs being confirmed count as signs reported now
    if not reported:
        system += ("\nApp note: the farmer's message now names no sign of disease or damage. Use memory only as background "
                   "and never diagnose from it: diagnosis_id unknown, confidence low, and no spray. Answer what they ask; if "
                   "they seem to have a crop problem, ask what they see on which plot.")
    if not memory_ok:
        system += "\nMemory could not be read just now. Say so briefly and use diagnosis_id unknown."
    if note:
        system += f"\n\nApp note: {note}"
    problem, offline, no_symptom = "", True, False
    for model, thinking, seconds in attempts(fallback=True):
        user = guardrails.farmer_words(words) + (f"\n\n[App check: the last draft was refused: {problem}. Fix that.]" if problem else "")
        try:
            raw = guardrails.fill_next_step(await _gemini(model, thinking, seconds, system, user, SCHEMA), today)
            intent = "crop_problem" if note else route(raw.get("intent") if isinstance(raw, dict) else None, words)
            if intent in ("weather", "market"):
                log.info("routed to %s", intent)
                return Answer("", "", today, intent=intent)  # the bot answers it from the forecast or the price list
            if intent in ("greeting", "other"):
                log.info("routed to %s", intent)
                return ask_plot(today, "name" if guardrails.asks_name(words) else intent)
            answer = settle(replace(check(raw, today, memory_ok, only, memory, words, reported), intent=intent), words, today)
            if answer.other and not answer.treatment:
                log.info("out-of-list problem: %s", answer.other_en)
                log_unknown(answer.other_en)
            return answer
        except NoSymptom as e:
            if kind == "chat":  # nothing about the farm, yet a diagnosis: memory took over, so no second try
                log.info("%s diagnosed from memory alone on an unrelated message", model)
                return ask_plot(today, "greeting" if guardrails.is_greeting(words) else "other")
            problem, offline, no_symptom = str(e), False, True
            log.warning("%s answer refused: %s", model, problem)
        except BadTiming as e:
            log.info("%s chose a spray at a bad time: %s", model, e)
            return settle(e.answer, words, today)
        except BadAnswer as e:
            problem, offline = str(e), False
            log.warning("%s answer refused: %s", model, problem)
        except AdvisorError as e:
            offline = offline and isinstance(e, GeminiOffline)
            log.warning("%s failed: %s", model, e)
    if offline:
        raise GeminiOffline("no model could be reached")
    return ask_plot(today, "question", keep=True) if no_symptom else fallback(today)


# How farmers name the diseases in agronomy.json. বাদামি দাগ alone is a sign, so it counts only with রোগ.
DISEASE_NAMES = {"brown_spot": r"বাদাম[িী]\s*দাগ\s*রোগ|brown\s*spot|ব্রাউন\s*স্পট",
                 "blast": r"ঝলসা|ব্লাস্ট|blast",
                 "sheath_blight": r"খোল\s*ধসা|খোলধসা|খোল\s*পচা|শিথ\s*ব্লাইট|sheath\s*blight",
                 "stem_borer": r"মাজরা|stem\s*borer", "leaf_folder": r"পাতা\s*মোড়া|leaf\s*folder",
                 "brown_planthopper": r"শোষক\s*পোকা|কারেন্ট\s*পোকা|brown\s*plant\s*hopper"}


def diseases_named(words: str) -> set[str]:
    """The agronomy.json diseases the farmer names now. One they had in a past season does not count."""
    from src.server import guard
    named = set()
    for clause in guard.clauses(words):
        if guard._LONG_AGO.search(clause):
            continue
        named |= {i for i, p in DISEASE_NAMES.items()
                  if i in TREATMENTS and re.search(unicodedata.normalize("NFC", p), clause, re.I)}
    return named


def _short_name(issue: str) -> str:
    return TREATMENTS[issue]["disease_bn"].removesuffix(" রোগ")


def key_sign(issue: str) -> str:
    """The one sign that sets this disease apart: the first part of its signs in agronomy.json, never our own words."""
    return TREATMENTS[issue]["signs_bn"].split(",")[0].strip().rstrip("।")


def disagree(named: str, issue: str, today: date) -> Answer:
    """The farmer names one disease and the signs point to another. Say so, give the sign that tells them apart, and
    ask them to confirm or send a photo. No dose until then."""
    said, thought = _short_name(named), _short_name(issue)
    advice = (f"আপনি {said} বলছেন, কিন্তু যে লক্ষণ বললেন তাতে {thought} রোগ মনে হচ্ছে। তফাতটা দেখুন: {thought} রোগে "
              f"{key_sign(issue)}; {said} রোগে {key_sign(named)}। কোনটা মিলছে বলুন, বা একটা পাতার কাছ থেকে ছবি পাঠান। "
              "নিশ্চিত না হয়ে ওষুধ দেবেন না।")
    heard = (f"আপনি {said} বলছেন, কিন্তু {thought} মনে হচ্ছে। {thought} রোগে {key_sign(issue)}। মিললে আজই হ্যাঁ বলুন, না হলে ছবি পাঠান।",
             f"{said} নয়, {thought} মনে হচ্ছে: {key_sign(issue)}। মিললে হ্যাঁ বলুন, না হলে ছবি পাঠান।",
             f"{said} নয়, {thought} মনে হচ্ছে। মিলিয়ে আজই হ্যাঁ বলুন, না হলে পাতার ছবি পাঠান।")
    room = MAX_SPOKEN - MAX_NAME - 2
    return Answer(advice, "কোন লক্ষণ মিলছে বলুন, বা পাতার ছবি পাঠান", today, diagnosis=issue, confirm=issue, whole=True,
                  speak=next(h for h in heard if len(h) <= room or h is heard[-1]),
                  more=[(0, f"তফাতটা শুনুন। {thought} রোগে {key_sign(issue)}। {said} রোগে {key_sign(named)}।"),
                        (0, "কোনটা মিলছে বলুন, বা একটা পাতার কাছ থেকে ছবি পাঠান। নিশ্চিত না হয়ে ওষুধ দেবেন না।")])


def settle(answer: Answer, words: str, today: date) -> Answer:
    """The last changes code makes: a disease the farmer names that the signs do not fit, signs to confirm before a dose,
    and a warning when the farmer names a banned pesticide."""
    named = diseases_named(words)
    if answer.diagnosis and named and answer.diagnosis not in named:
        log.info("the farmer named %s, the signs fit %s", sorted(named), answer.diagnosis)
        asked = disagree(sorted(named)[0], answer.diagnosis, today)
        answer = replace(asked, changed=answer.changed, old_fact=answer.old_fact, plots_heard=answer.plots_heard,
                         sprayed=answer.sprayed, plot=answer.plot)
    elif answer.confirm:
        asked = confirm_signs(answer.confirm, today)
        answer = replace(asked, changed=answer.changed, old_fact=answer.old_fact, plots_heard=answer.plots_heard,
                         sprayed=answer.sprayed, plot=answer.plot)
    if not answer.treatment and not answer.whole:
        lines = [SOIL_TEST] * guardrails.about_fertiliser(f"{words} {answer.advice}") + [SCHEME_CHECK] * (answer.intent == "scheme")
        for line in lines:
            answer.advice = answer.advice if line in answer.advice else f"{answer.advice.rstrip()} {line}"
        answer.remind += (SOIL_TEST,) * (SOIL_TEST in lines)  # the scheme line is only read and in the details
    if guardrails.banned(words):
        log.info("the farmer named a banned pesticide")
        answer.advice = f"{BANNED_WARNING} {answer.advice}".strip()
        answer.warning = BANNED_SPOKEN
    return answer


@dataclass
class NameHeard:
    name: str  # as the farmer said it, or empty
    more: bool = False  # they also said something about the farm


MAX_NAME = 20


async def read_name(words: str) -> NameHeard | None:
    """The farmer's own name, if these words give it. None when Gemini gave no usable answer.

    Raises GeminiOffline when no model could be reached.
    """
    schema = {"type": "object", "required": ["name", "more"], "properties": {
        "name": {"type": "string", "description": "The speaker's own name, copied exactly from their words, or empty."},
        "more": {"type": "boolean", "description": "True only if they also mention a plot, crop, disease, spray or weather, or ask something."}}}
    system = ("A Bengali farmer was asked their name, or is correcting it. Copy the name they want to be called, with an "
              "ending such as দা, দি, ভাই or চাচা only if they said it. Leave name empty if they did not give their own "
              "name: the name of a relative, crop, disease or place does not count. If they correct it, give the new "
              f"name. {guardrails.WORDS_RULE}")
    offline = True
    for model, thinking, seconds in attempts(fallback=True):
        try:
            return _name(await _gemini(model, thinking, seconds, system, guardrails.farmer_words(words), schema), words)
        except (AdvisorError, BadAnswer) as e:
            offline = offline and isinstance(e, GeminiOffline)
            log.warning("%s could not read the name: %s", model, e)
    if offline:
        raise GeminiOffline("no model could be reached")
    return None


def _name(raw: dict, words: str) -> NameHeard:
    if not isinstance(raw, dict):
        raise BadAnswer("not an object")
    name, words = (unicodedata.normalize("NFC", str(x or "")).strip(" ।.,!") for x in (raw.get("name"), words))
    if name and (name not in words or len(name) > MAX_NAME or re.search(r"[^a-zA-Z\u0980-\u09e3\u200c\u200d .-]", name)
                 or guardrails.names_chemical(name)):
        raise BadAnswer("that is not a name the farmer said")
    return NameHeard(name, bool(raw.get("more")))


@dataclass
class Diary:
    """What Geniffy remembers, in Bengali, to show or say to the farmer."""
    lines: list[str]
    short: str = ""  # the plots and the last spray in one or two sentences

    def text(self) -> str:
        return "\n".join(f"• {line}" for line in self.lines)


MAX_SHORT = 120


async def in_bengali(notes: str) -> Diary | None:
    """Stored notes for the farmer, in Bengali. The result is never saved."""
    schema = {"type": "object", "properties": {
        "lines": {"type": "array", "items": {"type": "string"}},
        "short": {"type": "string", "description": "The plots with their crops, then the last spray and its date. At most 2 short "
                                                   "sentences and 100 characters, using only what is in lines."}},
              "required": ["lines", "short"]}
    system = ("Translate these notes about a farmer into short, simple Bengali lines addressed to them (আপনি). "
              "Keep names and dates, and write dates like ১০ সেপ্টেম্বর. Add nothing. Merge repeats. "
              "Leave out status lines that say 'as of'. If notes conflict, keep the one with the later date. "
              "Write names and everything else in Bengali script.")
    for model, thinking, seconds in attempts(fallback=True):
        try:
            raw = await _gemini(model, thinking, seconds, system, guardrails.memory_notes(notes), schema)
            lines = [" ".join(str(x).split()) for x in raw.get("lines") or []]
            if lines and not guardrails.is_bengali(" ".join(lines)):
                raise BadAnswer("the notes must be in Bengali")
            if lines:
                return Diary(lines, _short(" ".join(str(raw.get("short") or "").split()), lines))
        except (AdvisorError, BadAnswer, AttributeError) as e:
            log.warning("%s translation failed: %s", model, e)
    return None


def _short(said: str, lines: list[str]) -> str:
    """Gemini's summary if it fits and has no number that the lines do not have. Else the first lines that fit."""
    numbers = set(re.findall(r"[0-9০-৯]+", said)) <= set(re.findall(r"[0-9০-৯]+", " ".join(lines)))
    if said and len(said) <= MAX_SHORT and numbers and guardrails.is_bengali(said):
        return said if said[-1] in "।?!" else f"{said}।"
    kept = ""
    for line in lines:
        longer = f"{kept} {line.rstrip('।')}।".strip()
        if len(longer) > MAX_SHORT:
            break
        kept = longer
    return kept
