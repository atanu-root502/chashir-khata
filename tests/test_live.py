"""Live: the real Gemini, Sarvam and fallback model, with synthetic words only. Each test skips without its key."""
import asyncio
import os
from datetime import date, datetime

import pytest
from conftest import needs

from src.memory import memory
from src.server import advisor, guardrails, speech, state

pytestmark = pytest.mark.live
DAY = date(2026, 9, 10)
SIGNS = ("আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় ছোট গোল তিলের মতো বাদামি দাগ, মাঝখানটা ধূসর, চারপাশে হলুদ। "
         "অনেক পাতায় ছড়িয়েছে, এখনও স্প্রে করিনি।")


@needs("GEMINI_API_KEY")
def test_gemini_names_brown_spot_and_code_gives_the_dose_for_2_bigha(farmer):
    memory.remember(farmer, SIGNS, DAY)  # a synthetic Geniffy space, erased afterwards
    answer = asyncio.run(advisor.advise(memory.recall(farmer, SIGNS), SIGNS, DAY))
    print(f"\n{answer.diagnosis} {answer.confidence}\n{answer.voice(DAY)}\n{answer.text(DAY)}")
    assert answer.advice != advisor.FALLBACK_ADVICE, "Gemini gave no usable answer"
    assert answer.diagnosis == "brown_spot" and answer.confidence in ("medium", "high")
    if answer.treatment:
        assert answer.plot == {"bigha": 2} and "১৩০ লিটার" in answer.text(DAY)
    assert guardrails.is_bengali(answer.voice(DAY)) and len(answer.voice(DAY)) <= guardrails.MAX_SPOKEN


@needs("LLM_FALLBACK_API_KEY")
def test_the_fallback_model_alone_gives_a_checked_answer(monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "no-such-model")
    monkeypatch.setattr(advisor, "_post", lambda *_: (_ for _ in ()).throw(advisor.GeminiOffline("off")))
    answer = asyncio.run(advisor.advise(memory.NOTHING_KNOWN, SIGNS, DAY))
    print(f"\n{answer.text(DAY)}")
    assert answer.advice != advisor.FALLBACK_ADVICE and guardrails.is_bengali(answer.advice)


@needs("SARVAM_API_KEY")
def test_sarvam_speaks_bengali_and_hears_it_back():
    ogg = asyncio.run(speech.speak("আমার জমিতে ধান আছে।"))
    assert ogg[:4] == b"OggS"
    heard = asyncio.run(speech.transcribe(ogg))
    print(f"\nheard: {heard}")
    assert "ধান" in heard or "জমি" in heard


@pytest.mark.live
def test_open_meteo_gives_gosaba_the_hours_ahead():
    """Open-Meteo needs no key; this only needs the internet."""
    from src.server import weather
    forecast = asyncio.run(weather.forecast())
    if forecast is None:
        pytest.skip("Open-Meteo not reachable")
    assert len(forecast.hours) >= weather.GUST_HOURS and forecast.hours[0] <= datetime.now(state.INDIA)
    assert all(g >= 0 for g in forecast.gusts) and not forecast.demo
    assert len(forecast.days) == weather.DAYS and all(d.coolest <= d.hottest for d in forecast.days)
