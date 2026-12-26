"""Live weather from Open-Meteo (free, no key): rain before a spray, and strong gusts for a storm alert.

Nothing here can break a reply. forecast() returns None when the network, the API or its answer fails, and then the
bot carries on without a weather line. No memory is read or written here, and nothing about the farmer is sent:
only the fixed coordinates of the village.

The thresholds are the app's own choice, not agronomy: agronomy.json only says not to spray before rain or in strong
wind. RAIN_HOURS is how far ahead "before rain" looks. GUST_KMH is the lower edge of IMD's cyclonic storm (62 km/h).
A spray day has under DRY_MM of rain and wind under CALM_KMH. HOT_C is when midday spraying is to be avoided.
"""
import logging
import os
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta

import httpx

from src.server import advisor, state

log = logging.getLogger(__name__)

URL = "https://api.open-meteo.com/v1/forecast"
SECONDS = 5  # a forecast is a nice-to-have: never hold up an answer longer than this
FRESH = timedelta(minutes=30)  # a forecast this old is still used, so most replies need no request at all
RAIN_HOURS = 12  # rain this soon means: no spray today
RAIN_MM = 0.5  # in one hour, enough to wash a spray off
RAIN_CHANCE = 60  # percent; a likely shower counts even when the amount is small
GUST_HOURS = 24  # how far ahead a storm alert looks
DEMO = {"rain", "storm", "hot"}  # WEATHER_DEMO in .env fakes a forecast for a demo; every message then says so
DAYS = 7  # days in the /weather card, from today
DRY_MM = 0.5  # a day's rain below this counts as none
CALM_KMH = 15  # a day's strongest wind below this is calm enough to spray
HOT_C = 35  # from this maximum, no spraying at midday


@dataclass(frozen=True)
class Place:
    key: str
    name_bn: str
    in_bn: str  # "in Gosaba", for the spoken forecast
    lat: float
    lon: float
    gust_kmh: float = 62  # an alert goes out at or above this gust


GOSABA = Place("gosaba", "গোসাবা", "গোসাবায়", 22.16547, 88.8007)  # Gosaba, South 24 Parganas (Open-Meteo geocoding)
PLACES = {GOSABA.key: GOSABA}


@dataclass(frozen=True)
class Day:
    day: date
    hottest: float  # °C
    coolest: float  # °C
    rain_mm: float
    wind_kmh: float  # the day's strongest wind, not its gusts

    def sprayable(self) -> bool:
        return self.rain_mm < DRY_MM and self.wind_kmh < CALM_KMH


@dataclass
class Forecast:
    place: Place
    hours: list[datetime]  # local time in India, from the current hour on
    rain_mm: list[float]
    chance: list[float]  # percent
    gusts: list[float]  # km/h
    demo: bool = False
    fetched: datetime = field(default_factory=lambda: datetime.now(state.INDIA))
    days: list[Day] = field(default_factory=list)  # today first; empty when the daily part was missing
    today: date | None = None  # the day the forecast starts: the real today, or the farmer's own in a demo

    def __post_init__(self) -> None:
        self.today = self.today or self.fetched.date()

    def day(self, offset: int) -> Day | None:
        """The day this many days after the forecast's own today. On the demo clock, offset from the farmer's day."""
        wanted = self.today + timedelta(days=offset)
        return next((d for d in self.days if d.day == wanted), None)

    def on(self, day: date) -> Day | None:
        return next((d for d in self.days if d.day == day), None)

    def _within(self, hours: int) -> range:
        return range(min(hours, len(self.hours)))

    def rain_at(self, hours: int = RAIN_HOURS) -> datetime | None:
        """The first hour with rain in the next hours, or None."""
        return next((self.hours[i] for i in self._within(hours)
                     if self.rain_mm[i] >= RAIN_MM or self.chance[i] >= RAIN_CHANCE), None)

    def strongest_gust(self, hours: int = GUST_HOURS) -> tuple[float, datetime | None]:
        best = max(self._within(hours), key=lambda i: self.gusts[i], default=None)
        return (self.gusts[best], self.hours[best]) if best is not None else (0.0, None)

    def gusty(self) -> bool:
        return self.strongest_gust()[0] >= gust_limit(self.place)


_cache: dict[str, Forecast] = {}


def place_for(user_id: int) -> Place:
    """The farmer's village. Every village is Gosaba until villages carry their own coordinates."""
    return GOSABA


def gust_limit(place: Place) -> float:
    try:
        return float(os.environ.get("WEATHER_GUST_KMH") or place.gust_kmh)
    except ValueError:
        return place.gust_kmh


def demo() -> str:
    mode = (os.environ.get("WEATHER_DEMO") or "").strip().lower()
    return mode if mode in DEMO else ""


def applies(day: date) -> bool:
    """A live forecast is about today. On the demo clock it says nothing about the day being played, except in a demo."""
    return bool(demo()) or day == datetime.now(state.INDIA).date()


async def forecast(place: Place = GOSABA, today: date | None = None, live: bool = False) -> Forecast | None:
    """The next hours and days at this place, or None. Never raises. today anchors a made-up demo forecast only:
    a live forecast is always about the real days. live: always the real forecast, whatever WEATHER_DEMO says."""
    now = datetime.now(state.INDIA)
    if (mode := demo()) and not live:
        return _demo(place, mode, now, today or now.date())
    kept = _cache.get(place.key)
    if kept and now - kept.fetched < FRESH:
        return kept
    try:
        raw = await _get({"latitude": place.lat, "longitude": place.lon, "timezone": "Asia/Kolkata", "forecast_days": DAYS,
                          "hourly": "precipitation,precipitation_probability,wind_gusts_10m",
                          "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max",
                          "wind_speed_unit": "kmh"})
        fresh = _read(place, raw, now)
    except Exception as e:  # noqa: BLE001 - no weather is better than no answer
        log.warning("weather for %s not available: %s", place.key, type(e).__name__)
        return kept if kept and now - kept.fetched < 4 * FRESH else None
    _cache[place.key] = fresh
    return fresh


async def _get(params: dict) -> dict:
    async with httpx.AsyncClient(timeout=SECONDS) as http:
        r = await http.get(URL, params=params)
    r.raise_for_status()
    return r.json()


def _read(place: Place, raw: dict, now: datetime) -> Forecast:
    """Only the hours from the current one on. Missing values count as dry and calm."""
    h = raw["hourly"]
    start = now.replace(minute=0, second=0, microsecond=0)
    rows = [(t, rain, chance, gust) for t, rain, chance, gust in zip(
        (datetime.fromisoformat(t).replace(tzinfo=state.INDIA) for t in h["time"]),
        h["precipitation"], h["precipitation_probability"], h["wind_gusts_10m"]) if t >= start]
    if not rows:
        raise ValueError("no hours ahead")
    return Forecast(place, [r[0] for r in rows], [float(r[1] or 0) for r in rows], [float(r[2] or 0) for r in rows],
                    [float(r[3] or 0) for r in rows], fetched=now, days=_days(raw.get("daily"), now))


def _days(daily, now: datetime) -> list[Day]:
    """The daily part, from today on. A broken one gives no days, and the hourly part still counts."""
    try:
        rows = zip(daily["time"], daily["temperature_2m_max"], daily["temperature_2m_min"], daily["precipitation_sum"],
                   daily["wind_speed_10m_max"], strict=True)
        days = [Day(date.fromisoformat(t), float(hi), float(lo), float(rain or 0), float(wind or 0))
                for t, hi, lo, rain, wind in rows if hi is not None and lo is not None]
    except (KeyError, TypeError, ValueError) as e:
        log.warning("daily weather unreadable: %s", type(e).__name__)
        return []
    return [d for d in days if d.day >= now.date()][:DAYS]


def _demo(place: Place, mode: str, now: datetime, today: date) -> Forecast:
    hours = [now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=i) for i in range(GUST_HOURS)]
    rain = [3.0 if 3 <= i <= 8 else 0.0 for i in range(GUST_HOURS)]
    gusts = [85.0 if mode == "storm" and 6 <= i <= 12 else 20.0 for i in range(GUST_HOURS)]
    if mode == "hot":
        rain = [0.0] * GUST_HOURS
    days = [Day(today + timedelta(days=i), 37.0 if mode == "hot" else 30.0, 26.0 if mode == "hot" else 22.0,
                12.0 if i == 0 and mode != "hot" else 0.0, 40.0 if i == 0 and mode == "storm" else 8.0) for i in range(DAYS)]
    return Forecast(place, hours, rain, [90.0 if r else 10.0 for r in rain], gusts, demo=True, fetched=now, days=days,
                    today=today)


def clear() -> None:
    _cache.clear()


# ---- What the farmer hears ----

DEMO_MARK = "(ডেমো পূর্বাভাস) "
NO_SPRAY_TODAY = "{}বৃষ্টির পূর্বাভাস আছে, আজ স্প্রে করবেন না।"
AFTER_RAIN = "বৃষ্টি থামলে, পাতা শুকোলে স্প্রে করুন"
GUSTS = "{}আবহাওয়ার পূর্বাভাস: {} এলাকায় {} ঝোড়ো হাওয়া ঘণ্টায় {} কিলোমিটার পর্যন্ত উঠতে পারে।"



def _hour_bn(at: datetime, today: date) -> str:
    """Such as "আজ রাত ৯টায়" or "আগামীকাল সকাল ৬টায়"."""
    hour = at.hour
    part = "ভোর" if hour < 6 else "সকাল" if hour < 12 else "দুপুর" if hour < 16 else "বিকেল" if hour < 18 else "সন্ধ্যা" if hour < 20 else "রাত"
    day = {0: "আজ", 1: "আগামীকাল"}.get((at.date() - today).days, advisor.bengali_date(at.date()))
    return f"{day} {part} {advisor.bengali_number(hour % 12 or 12)}টায়"


def hold_spray(answer: advisor.Answer, fc: Forecast | None, today: date) -> advisor.Answer:
    """With rain due within RAIN_HOURS, the dose stays (to buy now), but the warning comes first and the spray waits a day."""
    if not (answer.treatment and fc and fc.rain_at()):
        return answer
    warn = NO_SPRAY_TODAY.format(DEMO_MARK if fc.demo else "")
    return replace(answer, warning=" ".join(x for x in (warn, answer.warning) if x), advice=f"🌧️ {warn}\n\n{answer.advice}",
                   next_step=AFTER_RAIN, when=max(answer.when, today + timedelta(days=1)))


def gust_text(fc: Forecast) -> str:
    """The forecast in one sentence. Its "today" is the real one, also on the demo clock."""
    kmh, at = fc.strongest_gust()
    return GUSTS.format(DEMO_MARK if fc.demo else "", fc.place.name_bn, _hour_bn(at, fc.today) if at else "",
                        advisor.bengali_number(round(kmh))).replace("  ", " ")


HOT_SPOKEN = "{}খুব গরম, ভোরে বা শেষ বিকেলে স্প্রে করুন।"
HOT_MORE = "{}{} সর্বোচ্চ {}°, দুপুরে নয়, ভোরে বা শেষ বিকেলে স্প্রে করুন।"
HOT_MIDDAY = "গরমে দুপুরে স্প্রে নয়।"  # when the details have room for nothing longer


def in_heat(answer: advisor.Answer, fc: Forecast | None, today: date) -> advisor.Answer:
    """On a spray day with a maximum of HOT_C or more: one short line to hear, and the temperature in the details."""
    hot = fc and answer.treatment and fc.day((answer.when - today).days)
    if not (hot and hot.hottest >= HOT_C):
        return answer
    mark = DEMO_MARK if fc.demo else ""
    when = {0: "আজ", 1: "আগামীকাল"}.get((answer.when - today).days, advisor.bengali_date(answer.when))
    longest = HOT_MORE.format(mark, when, advisor.bengali_number(round(hot.hottest)))
    return replace(answer, tip=HOT_SPOKEN.format(mark), tip_more=(longest, HOT_SPOKEN.format(mark), f"{mark}{HOT_MIDDAY}"))


# ---- The /weather card ----

SHORT_MONTHS = "জানু ফেব্রু মার্চ এপ্রিল মে জুন জুলাই আগস্ট সেপ্টে অক্টো নভে ডিসে".split()
LEGEND = "🌧 বৃষ্টি মিমি · 💨 হাওয়া কিমি/ঘণ্টা · 🌡 তাপমাত্রা"
NO_WEATHER = "আবহাওয়ার খবর এখন পাওয়া গেল না। একটু পরে আবার /weather লিখুন।"
NO_SPRAY_DAY = "আগামী {} দিনে নেই। স্প্রে দরকার হলে আগে আমাকে জিজ্ঞেস করুন।"


def short_date(day: date) -> str:
    """Such as "২৭ ডিসে": no year, so a day's line fits on a phone."""
    return f"{advisor.bengali_number(day.day)} {SHORT_MONTHS[day.month - 1]}"


def _amount(n: float) -> str:
    return advisor.bengali_number(round(n) if n >= 1 or n == 0 else round(n, 1))


def ahead(fc: Forecast | None, today: date) -> list[Day]:
    """The forecast's days from the farmer's today on, at most DAYS. None when it has nothing for that day."""
    return [d for d in fc.days if d.day >= today][:DAYS] if fc and fc.on(today) else []


def spoken(fc: Forecast | None, today: date) -> str:
    """Today's weather in one or two sentences, without the name, which the voice note puts first. Empty: nothing to say."""
    days = ahead(fc, today)
    if not days:
        return ""
    d = days[0]
    rain = "বৃষ্টি নেই" if d.rain_mm < DRY_MM else f"{_amount(d.rain_mm)} মিলিমিটার বৃষ্টি হতে পারে"
    wind = "হাওয়া কম" if d.wind_kmh < CALM_KMH else f"হাওয়া ঘণ্টায় {advisor.bengali_number(round(d.wind_kmh))} কিলোমিটার পর্যন্ত"
    temperature = f"{advisor.bengali_number(round(d.coolest))} থেকে {advisor.bengali_number(round(d.hottest))} ডিগ্রি"
    if d.rain_mm >= DRY_MM:
        verdict = "আজ স্প্রে করবেন না।"
    elif d.wind_kmh >= CALM_KMH:
        verdict = "জোর হাওয়ায় আজ স্প্রে করবেন না।"
    elif d.hottest >= HOT_C:
        verdict = "স্প্রে করলে ভোরে বা শেষ বিকেলে করুন।"
    else:
        verdict = "স্প্রে করার ভালো দিন।"
    return f"{DEMO_MARK if fc.demo else ''}আজ {fc.place.in_bn} {rain}, {wind}, {temperature}। {verdict}"


def answer(fc: Forecast | None, today: date, asked: date | None = None) -> advisor.Answer:
    """A weather question in the chat: what /weather says, as one reply with a voice note, details and a dated step.
    today is the real day, as for /weather; asked is the farmer's own day (the demo clock), for when to ask again."""
    days = ahead(fc, today)
    if not days:
        said = "আবহাওয়ার খবর এখন পাওয়া গেল না। একটু পরে আবার জিজ্ঞেস করুন।"
        return advisor.Answer(said, "আবহাওয়ার কথা আবার জিজ্ঞেস করুন", (asked or today) + timedelta(days=1), speak=said,
                              whole=True, intent="weather")
    good = [d for d in days if d.sprayable()]
    spray_days = ", ".join(advisor.bengali_date(d.day) for d in good) or "কোনো দিন নয়"
    step, when = (("স্প্রে দরকার হলে এই দিনে করুন", good[0].day) if good
                  else ("আবহাওয়ার কথা আবার জিজ্ঞেস করুন", today + timedelta(days=1)))
    said = spoken(fc, today)
    return advisor.Answer(card(fc, today).rsplit("\n\n👉", 1)[0], step, when, speak=said, whole=True, intent="weather",
                          more=[(0, said), (0, f"সামনের {advisor.bengali_number(len(days))} দিনে স্প্রে করার মতো দিন: {spray_days}।")])


def card(fc: Forecast | None, today: date) -> str:
    """A legend, one short line per day from today, the days fit for spraying, and one dated next step."""
    days = ahead(fc, today)
    if not days:  # no forecast, or none that covers today
        return f"{NO_WEATHER}\n\n👉 আবার /weather লিখুন — {advisor.bengali_day(today, today)}"
    head = f"{DEMO_MARK}" if fc.demo else ""
    lines = [f"{head}🌦️ {fc.place.name_bn}, আগামী {advisor.bengali_number(len(days))} দিন", LEGEND]
    lines += [f"{short_date(d.day)} · 🌧{_amount(d.rain_mm)} · 💨{advisor.bengali_number(round(d.wind_kmh))} · "
              f"🌡{advisor.bengali_number(round(d.coolest))}–{advisor.bengali_number(round(d.hottest))}°" for d in days]
    good = [d for d in days if d.sprayable()]
    if good and len(good) == len(days):
        listed = f"সব {advisor.bengali_number(len(days))} দিনই"
    else:
        listed = ", ".join(short_date(d.day) for d in good) or NO_SPRAY_DAY.format(advisor.bengali_number(len(days)))
    lines.append(f"💧 স্প্রে করার মতো দিন: {listed}")
    if any(d.hottest >= HOT_C for d in good):
        lines.append("🌡 গরমের দিনে দুপুরে নয়, ভোরে বা শেষ বিকেলে স্প্রে করুন।")
    step = (f"👉 স্প্রে দরকার হলে এই দিনে করুন — {advisor.bengali_day(good[0].day, today)}" if good
            else f"👉 আবার /weather দেখুন — {advisor.bengali_day(today + timedelta(days=1), today)}")
    return "\n".join(lines) + f"\n\n{step}"
