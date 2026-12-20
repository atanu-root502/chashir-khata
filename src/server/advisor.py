"""Gemini turns memory plus the farmer's words into one checked answer in Bengali.

Gemini never writes a dose or a chemical name. It may only pick an id from agronomy.json, and code adds the rest.
"""
import asyncio
import json
import logging
import os
import re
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

SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {"type": "string", "enum": ["farming", "other", "abusive"], "description": "What the message is about."},
        "advice": {"type": "string", "description": "1-3 short Bengali sentences to read. No chemical names or doses."},
        "speak": {"type": "string", "description": "At most 2 short Bengali sentences to hear, 80 characters in all."},
        "next_step": {"type": "string", "description": "Exactly one action, in Bengali, without its date."},
        "when": {"type": "string", "description": "Date to do next_step, YYYY-MM-DD, today or later."},
        "treatment_id": {"type": "string", "enum": ["none", *TREATMENTS]},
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
    "required": ["topic", "advice", "speak", "next_step", "when", "treatment_id", "last_spray_date", "harvest_date",
                 "plot_acre", "plot_bigha", "plot_katha", "changed", "old_fact", "spray_fact", "plots_heard"],
}


class AdvisorError(Exception):
    """Gemini did not answer. The message is safe to log."""


class GeminiOffline(AdvisorError):
    """Gemini could not be reached, or took too long."""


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

    def voice(self, today: date) -> str:
        """The first voice note: the diagnosis, the next step, its day and the safety reminder, at most MAX_SPOKEN characters."""
        if self.whole:
            body = f"{self.speak} {DETAILS}"
            return self.speak if self.off_topic or len(body) > MAX_SPOKEN else body
        reminders = [CHECK_SIGNS] * bool(self.treatment and self.from_photo) + [GLOVES] * bool(self.treatment) + [DETAILS]
        record = ""
        if self.sprayed and self.sprayed.medicine_bn and not self.treatment:  # with a new spray, it is only in the text
            record = f"খাতায় আছে, {bengali_day(self.sprayed.day, today)}: {self.sprayed.medicine_bn}।"
        room = MAX_SPOKEN - len(" ".join([record, *reminders])) - 1
        said, day = shorten(self.speak, room), bengali_day(self.when, today)
        if self.treatment:
            if (said != shorten(self.speak, MAX_SPOKEN * 10) or not _fits(said, self.treatment)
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
        amount = amounts(t, self.plot or {"acre": 1})[1]
        return f"🏪 দোকানে দেখান: {t['product']} — {'' if self.plot else 'প্রতি একরে '}{bengali_number(amount)} {t['per_acre']['unit_bn']}"

    def details(self, today: date) -> str:
        """The second voice note, at most MAX_MORE characters. Product, dose, waiting days and safety are from agronomy.json."""
        if t := self.treatment:
            again = (f"{bengali_number(t['interval_days'])} দিনের আগে আবার নয়।" if t["interval_days"] else
                     "আবার দেওয়ার আগে কৃষি দপ্তরে জিজ্ঞেস করুন।")
            *safety, packet = t["safety_bn"].replace("দস্তানা আর মুখোশ", "দস্তানা-মুখোশ").rstrip("।").split(", ")
            parts = [(0, f"{t['product_bn']}।"), (3, "প্যাকেটের নাম কার্ডের সঙ্গে মেলান।"), (0, _spoken_dose(t, self.plot)),
                     (1, "" if self.plot else "জমিটা কত বিঘা বললে হিসেব করে দেব।"),
                     (0, f"{again} ধান কাটার আগের {bengali_number(t['pre_harvest_days'])} দিনে নয়।"),
                     (0, f"{', '.join(safety)}।"), (2, f"{packet.removeprefix('আর ')}।")]
            if self.from_photo:  # which signs to check, or at least to check them; the safety never gives way to this
                signs = (f"মিলিয়ে নিন: {t['signs_bn']} না মিললে স্প্রে নয়।", "আগে লক্ষণ মিলিয়ে নিন, না মিললে স্প্রে নয়।")
                return next((said for s in signs if len(said := guardrails.fit([(0, s), *parts])) <= MAX_MORE), guardrails.fit(parts))
            return guardrails.fit(parts)
        about = self.sprayed or self.flooded
        quote = f"{bengali_date(about.day)} বলেছেন: “{about.words}”" if about and about.words else ""
        parts = self.more or [(0, self.advice), (1, QUOTE), (2, f"{bengali_day(self.when, today)}, {self.next_step.rstrip('।')}।")]
        return guardrails.fit([(rank, quote if part == QUOTE else part) for rank, part in parts])

    def text(self, today: date) -> str:
        """Everything in writing, for /lite and for when speech fails. The dose and safety are from agronomy.json."""
        lines = [self.advice]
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
                      f"🔁 {gap}", f"🧤 {t['safety_bn']}"]
        if self.treatment:
            lines.append("স্প্রে করলে আমাকে জানাবেন কী ওষুধ দিলেন আর কোন তারিখে।")
        lines.append(f"{guardrails.NEXT} {bengali_day(self.when, today)}, {self.next_step.rstrip('।')}।")
        return guardrails.ends_with_step("\n\n".join(lines), default_step(today))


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
    return Answer(guardrails.REDIRECT, guardrails.REDIRECT_STEP, today, off_topic=True, whole=True,
                  speak=f"{guardrails.REDIRECT} {guardrails.REDIRECT_STEP}।")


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


def amounts(treatment: dict, plot: dict) -> tuple[float, float]:
    """Litres of water and amount of product for this plot, rounded so they can be measured."""
    per_acre = treatment["per_acre"]
    water = per_acre["water_l"] * sum(ACRES[unit] * size for unit, size in plot.items())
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


def _spoken_dose(treatment: dict, plot: dict) -> str:
    water, product = amounts(treatment, plot or {"acre": 1})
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

topic: farming for anything about their plots, crops, animals, weather, money, tools or pesticide safety, and for greetings,
thanks, short replies and facts about themselves. other only when the message clearly has nothing to do with any of these.
abusive only when it is nothing but abuse. When unsure, farming.

speak: the short version of the same answer, at most 2 short sentences and 80 characters in all. First what you think is
wrong or how the crop is doing, then the same one next step and its day. The app adds the safety reminder.
With a treatment_id, name the disease in speak by its Bengali name below and say when to spray.

Chemicals: never write a chemical name, dose or amount of anything, fertiliser included. To advise a spray, set
treatment_id to a matching option below; the app adds its product, dose and safety. Otherwise use "none".
- With a treatment_id, next_step is doing that spray, naming the plot, and when is the spray day. Keep advice to one
  sentence that does not name the disease; the app writes the rest.
- Pick one only when the signs the farmer gave fit it. If unsure, use "none" and ask for the one sign that decides it.
- If the farmer says the crop is recovering, use "none" and give a date to check the field again.
- If a past spray did not work, do not simply repeat it: use "none" and send the farmer to the local agriculture office.
{options}

last_spray_date: the most recent spray the farmer says was actually done on the plot being treated, from memory or their
words. Else empty. Fill it in, and harvest_date too, but do not hold back a treatment_id because of them and do not say
when to spray again: the app checks the dates and refuses a spray that is too soon or too near harvest.
plot_acre, plot_bigha, plot_katha: the size of the plot being treated, exactly as the farmer gave it, from memory or
their words. 2 bigha 5 katha is plot_bigha 2 and plot_katha 5. Never convert or guess; use 0 if it is not known or if it
is unclear which plot is meant. If they are only now giving the size for disease signs they already reported and have
not sprayed for, choose the treatment_id for those signs again.
harvest_date: only if the farmer said when they will harvest. Else empty.
changed: only when the farmer's words now contradict or replace a fact in memory about their crop, plot or season.
Copy that single fact exactly from the "What is known" list into old_fact. New extra information is not a change.
spray_fact: only when the farmer asks when they sprayed or which medicine they used. Copy the one line from memory that
reports that spray, exactly. The app then shows the medicine's name, so answer the rest and never say you can't name it.
plots_heard: one entry for each of the farmer's own plots that their words now describe, never from memory alone. Use 0
or empty for anything they did not say. Names already in use: {", ".join(plot_names) or "none"}. Reuse one for the same plot.

{guardrails.WORDS_RULE}

{guardrails.memory_notes(memory)}"""


def attempts() -> list[tuple[str, str, float]]:
    """Model, thinking level and time limit for each try. Read at call time, after .env is loaded."""
    names = [m.strip() for m in (os.environ.get("GEMINI_MODELS") or MODELS).split(",") if m.strip()]
    return [(m, "high" if "lite" in m else "low", MODEL_SECONDS) for m in names]  # Lite needs the extra thought


async def _gemini(model: str, thinking: str, seconds: float, system: str, user: str | list, schema: dict) -> dict:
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


def check(raw: dict, today: date, memory_ok: bool = True, only: str | None = None, memory: str = "") -> Answer:
    """Turn Gemini's JSON into an Answer, or raise BadAnswer saying which rule it broke."""
    if not isinstance(raw, dict):
        raise BadAnswer("not an object")
    advice, step, speak = (unicodedata.normalize("NFC", str(raw.get(k) or "")).strip()
                           for k in ("advice", "next_step", "speak"))
    if guardrails.names_chemical(speak):
        raise BadAnswer("speak names a chemical or an amount; use treatment_id instead")
    if not guardrails.is_bengali(speak):
        speak = ""  # voice() then says the next step
    for name, text, limit in (("advice", advice, 600), ("next_step", step, 200)):
        guardrails.check_model_text(name, text, limit)
    try:
        when = date.fromisoformat(str(raw.get("when")))
    except ValueError:
        raise BadAnswer("when must be YYYY-MM-DD") from None
    if not today <= when <= today + timedelta(days=MAX_DAYS_AHEAD):
        raise BadAnswer(f"when must be from {today} to {today + timedelta(days=MAX_DAYS_AHEAD)}")

    chosen = raw.get("treatment_id") or "none"
    if chosen != "none" and chosen not in TREATMENTS:
        raise BadAnswer("unknown treatment_id")
    if only and chosen not in ("none", only):
        raise BadAnswer(f"treatment_id must be {only} or none")
    treatment = TREATMENTS.get(chosen)
    if treatment:
        if not memory_ok:
            raise BadAnswer("memory is unavailable, so treatment_id must be none")
    last_spray = harvest = None
    try:
        last_spray, harvest = _day(raw, "last_spray_date"), _day(raw, "harvest_date")
    except BadAnswer:
        if treatment:  # without a spray, an odd date does no harm
            raise
    changed = raw.get("changed") if raw.get("changed") in ("crop", "plot", "season") else "none"
    answer = Answer(advice, step, when, treatment, changed, str(raw.get("old_fact") or "").strip(), _plot(raw),
                    _plots_heard(raw), speak, sprayed=_spray_record(str(raw.get("spray_fact") or ""), memory, today),
                    last_spray=last_spray, harvest=harvest)
    if treatment:
        try:
            _check_timing(treatment, last_spray, harvest, today)
        except BadTiming as e:
            e.answer = replace(answer, treatment=None, held=treatment, advice=HELD_ADVICE, speak=HELD_ADVICE,
                               next_step=FALLBACK_STEP, when=today + timedelta(days=1))
            raise
    return answer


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
    named = set(re.findall(r"[a-z]+(?:azole|strobin|carb|zeb|thrin|phos|mycin|cloprid|azim|fuzate)\b", fact.lower()))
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
        raise BadTiming("too close to harvest, so treatment_id must be none")
    if not last_spray:
        return
    days, gap = (today - last_spray).days, treatment["interval_days"]
    if gap is None and 0 <= days <= MAX_DAYS_AHEAD:
        raise BadTiming("no source gives a repeat interval, so treatment_id must be none")
    if gap is not None and 0 <= days < gap:
        raise BadTiming(f"sprayed {days} days ago, sooner than {gap} days, so treatment_id must be none")


async def advise(memory: str, words: str, today: date, memory_ok: bool = True, note: str = "",
                 only: str | None = None, plot_names: Sequence[str] = ()) -> Answer:
    """note is the app's own context for this turn. only limits a spray to one agronomy.json id.
    plot_names are the names in the profile, so the same plot keeps the same name.

    Raises GeminiOffline when no model could be reached. Any other failure gives the safe fallback.
    """
    system = _prompt(memory, today, plot_names)
    if not memory_ok:
        system += "\nMemory could not be read just now. Say so briefly and use treatment_id none."
    if note:
        system += f"\n\nApp note: {note}"
    problem, offline = "", True
    for model, thinking, seconds in attempts():
        user = guardrails.farmer_words(words) + (f"\n\n[App check: the last draft was refused: {problem}. Fix that.]" if problem else "")
        try:
            raw = guardrails.fill_next_step(await _gemini(model, thinking, seconds, system, user, SCHEMA), today)
            if not note and isinstance(raw, dict) and guardrails.is_off_topic(raw.get("topic"), words):
                log.info("off-topic message, polite redirect")
                return off_topic(today)
            return check(raw, today, memory_ok, only, memory)
        except BadTiming as e:
            log.info("%s chose a spray at a bad time: %s", model, e)
            return e.answer
        except BadAnswer as e:
            problem, offline = str(e), False
            log.warning("%s answer refused: %s", model, problem)
        except AdvisorError as e:
            offline = offline and isinstance(e, GeminiOffline)
            log.warning("%s failed: %s", model, e)
    if offline:
        raise GeminiOffline("no model could be reached")
    return fallback(today)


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
    for model, thinking, seconds in attempts():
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
    for model, thinking, seconds in attempts():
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
