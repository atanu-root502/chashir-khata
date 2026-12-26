"""Offline: Open-Meteo's daily part is faked. The /weather card, the days fit to spray, and a hot spray day.

The cases: a normal day, a hot day, a rainy day, and the API down. No weather failure ever breaks a reply.
"""
import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from src.app import bot
from src.server import advisor, guardrails, state, weather
from test_advice import RAW, ROW_3, T, USER, details, farm, message, say, spoken, written  # noqa: F401
from test_bot import fresh_locks  # noqa: F401
from test_weather import hourly, now, sky  # noqa: F401

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy


def daily(hot=(26, 27, 26, 27, 27, 25, 23), cool=(16, 15, 16, 16, 18, 15, 14), rain=(0,) * 7, wind=(8, 9, 7, 6, 13, 13, 11)) -> dict:
    """Open-Meteo's daily part: yesterday, then seven days from today. Shorter tuples are filled with mild days."""
    def full(values, fill):
        return [*values, *[fill] * (7 - len(values))]
    start = now().date() - timedelta(days=1)
    return {"time": [(start + timedelta(days=i)).isoformat() for i in range(8)],
            "temperature_2m_max": [20, *full(hot, 26)], "temperature_2m_min": [10, *full(cool, 16)],
            "precipitation_sum": [50, *full(rain, 0)], "wind_speed_10m_max": [50, *full(wind, 8)]}


def with_days(rain_in=None, **days) -> dict:
    answer = hourly(rain_in=rain_in)
    answer["daily"] = daily(**days)
    return answer


# ---- The request ----

def test_one_request_asks_for_the_hours_and_seven_days(sky):
    sky.answer = with_days()
    forecast = asyncio.run(weather.forecast())
    [params] = sky.asked
    assert params["forecast_days"] == 7 and set(params["daily"].split(",")) == {
        "temperature_2m_max", "temperature_2m_min", "precipitation_sum", "wind_speed_10m_max"}
    assert [d.day for d in forecast.days] == [now().date() + timedelta(days=i) for i in range(7)]  # yesterday is dropped
    assert forecast.hours  # the hourly part still comes in the same answer


# ---- Spray advice on a hot day ----

@pytest.fixture
def today(farm):
    day = now().date()
    state.set_today(USER, None)
    farm.raw = dict(RAW, diagnosis_id="brown_spot", when=day.isoformat(), speak="বাদামি দাগ রোগ মনে হচ্ছে। আজ স্প্রে করুন।")
    return day


def test_hot_day_adds_one_short_line_and_the_voice_stays_within_150(today, sky):
    sky.answer = with_days(hot=(36, 30, 30, 30, 30))
    m = say(ROW_3)
    first = spoken()
    assert first.startswith("সুশীল, ") and "খুব গরম, ভোরে বা শেষ বিকেলে স্প্রে করুন।" in first and advisor.GLOVES in first
    assert len(first) <= guardrails.MAX_SPOKEN and "৩৬" not in first  # the temperature is in the details
    more = details(m)
    assert "আজ সর্বোচ্চ ৩৬°, দুপুরে নয়, ভোরে বা শেষ বিকেলে স্প্রে করুন।" in more
    assert len(more) <= guardrails.MAX_MORE and "১৩০ মিলিলিটার" in more and "দস্তানা" in more  # nothing else gave way
    assert "১৩০ মিলিলিটার" in written(m)[0]


def test_exactly_35_counts_and_34_does_not(today, sky):
    sky.answer = with_days(hot=(35, 30, 30, 30, 30))
    say(ROW_3)
    assert "খুব গরম" in spoken()
    weather.clear()
    sky.answer = with_days(hot=(34.4, 30, 30, 30, 30))
    say(ROW_3)
    assert "গরম" not in spoken()


def test_a_normal_day_adds_nothing(today, sky):
    sky.answer = with_days()
    m = say(ROW_3)
    assert "গরম" not in spoken() and "গরম" not in details(m)


def test_hot_day_in_lite_mode_is_a_line_of_its_own(today, sky):
    state.set_lite(USER, True)
    sky.answer = with_days(hot=(38, 30, 30, 30, 30))
    [text] = written(say(ROW_3))
    assert "🌡 আজ সর্বোচ্চ ৩৮°, দুপুরে নয়" in text and "১৩০ মিলিলিটার" in text


def test_rain_moves_the_spray_and_then_the_heat_of_that_day_counts(today, sky):
    sky.answer = with_days(rain_in=3, hot=(40, 36, 30, 30, 30))  # today rains; tomorrow is the spray day
    m = say(ROW_3)
    first = spoken()
    assert first.startswith("সুশীল, বৃষ্টির পূর্বাভাস আছে") and len(first) <= guardrails.MAX_SPOKEN
    assert advisor.GLOVES in first and "খুব গরম" not in first  # no room with the rain warning: the heat line gives way
    assert "আগামীকাল সর্বোচ্চ ৩৬°, দুপুরে নয়" in details(m)  # the details have it


def test_a_hot_day_without_a_spray_says_nothing(today, sky, farm):
    sky.answer = with_days(hot=(40, 40, 40, 40, 40))
    farm.raw = dict(farm.raw, diagnosis_id="unknown", confidence="low", speak="ক্ষেতটা দেখে জানান।")
    say("পাতায় কিছু একটা হয়েছে।")
    assert "গরম" not in spoken()


@pytest.mark.parametrize("trouble", [httpx.ConnectError("down"), ValueError("bad json"), {}])
def test_api_down_the_spray_reply_is_whole(today, sky, trouble):
    sky.answer = trouble
    m = say(ROW_3)
    card_line, line = written(m)
    assert "১৩০ মিলিলিটার" in card_line and line.startswith("👉 নদীর ধারের জমিতে স্প্রে করুন — আজ") and "গরম" not in spoken()


def test_every_treatment_on_a_hot_day_fits_both_limits(sky):
    fc = weather._read(weather.GOSABA, with_days(hot=(39, 30, 30, 30, 30)), now())
    day = now().date()
    for t in T.values():
        for plot in ({}, {"bigha": 2}, {"bigha": 3, "katha": 15}):
            for photo in (False, True):
                answer = weather.in_heat(advisor.Answer("পরামর্শ।", "স্প্রে করুন", day, treatment=t, plot=plot, from_photo=photo,
                                                        speak=f"{t['disease_bn']} মনে হচ্ছে, আজ স্প্রে করুন।"), fc, day)
                for name in ("সুশীল", "শ্রীমতী অন্নপূর্ণা চট্টোপাধ্যায়"[:advisor.MAX_NAME]):
                    heard = guardrails.voice(answer.voice(day), name=name)
                    assert len(heard) <= guardrails.MAX_SPOKEN and heard.startswith(f"{name}, ") and advisor.GLOVES in heard
                    assert "খুব গরম" in heard or len(f"{name}, {answer._voice(day, answer.tip)}") > guardrails.MAX_SPOKEN
                more = answer.details(day)
                assert len(more) <= guardrails.MAX_MORE and "দস্তানা" in more, (t["id"], plot, photo)
                # the temperature when there is room; with a photo's signs to check, at least the short line
                assert "সর্বোচ্চ ৩৯°" in more if not photo else ("সর্বোচ্চ ৩৯°" in more or weather.HOT_SPOKEN.format("") in more)


@pytest.mark.parametrize("issue", sorted(T))
@pytest.mark.parametrize("banned", [False, True])
@pytest.mark.parametrize("from_photo", [False, True])
@pytest.mark.parametrize("hot", [False, True])
@pytest.mark.parametrize("name", ["সুশীল", "ক" * advisor.MAX_NAME])
def test_rain_heat_photo_and_banned_together_keep_the_name_the_day_and_the_gloves(issue, banned, from_photo, hot, name):
    """The worst case: every warning at once. The name, the warnings, the spray day and the gloves are always heard."""
    answer_days = with_days(rain_in=1, hot=(40, 40, 30, 30, 30) if hot else (30,) * 5)
    fc = weather._read(weather.GOSABA, answer_days, now())
    day = now().date()
    t = T[issue]
    answer = advisor.Answer("পরামর্শ।", "স্প্রে করুন", day, treatment=t, from_photo=from_photo,
                            warning=advisor.BANNED_SPOKEN if banned else "", speak=f"{t['disease_bn']} মনে হচ্ছে, আজ স্প্রে করুন।")
    answer = weather.in_heat(weather.hold_spray(answer, fc, day), fc, day)
    heard = guardrails.voice(answer.voice(day), name=name)
    assert len(heard) <= guardrails.MAX_SPOKEN and heard.startswith(f"{name}, ")
    assert "বৃষ্টির পূর্বাভাস আছে, আজ স্প্রে করবেন না।" in heard and "আগামীকাল" in heard and advisor.GLOVES in heard
    assert not banned or advisor.BANNED_SPOKEN in heard
    more = answer.details(day)
    assert len(more) <= guardrails.MAX_MORE and advisor.bengali_number(advisor.amounts(t, {})[1]) in more and "দস্তানা" in more
    # A shorter form when room is tight. With rain, a banned name and a photo's signs all at once there may be none left:
    # the dose, the waiting days and the safety come first, and the text still has the 🌡 line.
    assert not hot or any(line in more for line in answer.tip_more) or (banned and from_photo)
    assert not hot or f"🌡 {answer.tip_more[0]}" in answer.text(day)
