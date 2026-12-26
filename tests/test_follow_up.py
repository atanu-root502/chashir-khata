"""Offline, on the real SQLite memory: the ten-day follow-up, a disease the farmer names that the signs don't fit, and
leaf photos that are never stored."""
import asyncio
import subprocess
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app import bot
from src.memory import memory
from src.server import advisor, photo, speech, state
from test_bot import fresh_locks, press  # noqa: F401

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy

USER, DAY0 = 1, date(2026, 9, 10)
DAY10 = DAY0 + timedelta(days=10)
T = advisor.TREATMENTS
SIGNS = "আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় ছোট গোল তিলের মতো বাদামি দাগ, মাঝখানটা ধূসর, চারপাশে হলুদ।"
SPRAYED = "আজ নদীর ধারের জমিতে অ্যাজক্সিস্ট্রবিন আর ট্রাইসাইক্লাজোল মেশানো ওষুধ স্প্রে করেছি।"
BASE = {"intent": "crop_problem", "last_spray_date": "", "harvest_date": "", "plot_acre": 0, "plot_bigha": 0, "plot_katha": 0,
        "changed": "none", "old_fact": "", "spray_fact": "", "plots_heard": []}
SPOT = BASE | {"advice": "আজই ব্যবস্থা নিন।", "speak": "বাদামি দাগ রোগ মনে হচ্ছে। আজ স্প্রে করুন।", "plot_bigha": 2,
               "next_step": "নদীর ধারের জমিতে স্প্রে করুন", "when": "2026-09-10", "diagnosis_id": "brown_spot", "confidence": "high"}
NOTED = BASE | {"advice": "ঠিক আছে, খাতায় লিখে রাখলাম।", "speak": "খাতায় লিখলাম। দশ দিন পরে দাগ দেখে বলুন।",
                "next_step": "দাগ কমল কিনা দেখে বলুন", "when": "2026-09-20", "diagnosis_id": "unknown", "confidence": "low"}
BETTER = BASE | {"advice": "দাগ কমছে, ওষুধে কাজ হয়েছে।", "speak": "দাগ কমছে, ভালো খবর। তিন দিন পরে আবার দেখুন।",
                 "next_step": "নদীর ধারের জমির পাতা আবার দেখুন", "when": "2026-09-23", "diagnosis_id": "unknown", "confidence": "low"}
LOOK = {"crop": "paddy", "symptoms": "Small round brown spots.", "likely_issue_id": "brown_spot", "confidence": "high",
        "need_better_photo": False}


@pytest.fixture
def farm(monkeypatch):
    w = SimpleNamespace(raw=SPOT, look=LOOK, asked=[], offline_photo=False)

    async def gemini(model, thinking, seconds, system, user, schema):
        w.asked.append(SimpleNamespace(system=system, user=user, photo=schema is photo.SCHEMA))
        if schema is photo.SCHEMA:
            if w.offline_photo:
                raise advisor.GeminiOffline("ConnectError")
            return w.look
        return w.raw
    monkeypatch.setattr(advisor, "_gemini", gemini)
    monkeypatch.setattr(advisor, "read_name", AsyncMock(return_value=advisor.NameHeard("", more=True)))
    monkeypatch.setattr(speech, "speak", AsyncMock(return_value=b"OggS"))
    monkeypatch.delenv("LLM_FALLBACK_API_KEY", raising=False)
    press("consent:yes")
    state.set_name(USER, "সুশীল")
    state.set_today(USER, DAY0)
    return w


def message(text=None, caption=None, image=None):
    m = SimpleNamespace(text=text, voice=None, caption=caption, photo=None, document=None, reply_text=AsyncMock(),
                        reply_voice=AsyncMock(), date=datetime.now(timezone.utc), chat=SimpleNamespace(send_action=AsyncMock()))
    if image is not None:
        file = SimpleNamespace(file_size=len(image), get_file=AsyncMock(return_value=SimpleNamespace(
            download_as_bytearray=AsyncMock(return_value=bytearray(image)))))
        m.photo = [file]
    return m


def say(text):
    m = message(text)
    asyncio.run(bot.heard(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m


def show(caption=""):
    image = subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=800x600", "-frames:v", "1",
                            "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"], capture_output=True, check=True).stdout
    m = message(caption=caption, image=image)
    asyncio.run(bot.seen(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER)), None))
    return m, image


def spoken():
    return speech.speak.await_args.args[0]


def written(m):
    return [c.args[0] for c in m.reply_text.await_args_list if c.args[0] != bot.PLEASE_WAIT]


def details(m):
    [[button]] = m.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
    query = SimpleNamespace(data=button.callback_data, message=message(""), answer=AsyncMock())
    asyncio.run(bot.tell_more(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER)), None))
    return spoken()


# ---- The ten-day follow-up ----

def test_ten_days_later_code_names_the_spray_from_the_farmers_record_and_gives_the_next_step(farm):
    m = say(SIGNS)
    assert written(m)[0].startswith("🏪") and "৬৫ লিটার" not in written(m)[0]  # the card, for 2 bigha
    farm.raw = NOTED
    say(SPRAYED)
    state.set_today(USER, DAY10)
    farm.raw = BETTER
    m = say("দাগ এখন কমেছে।")
    note = farm.asked[-1].system
    assert "Last spray done on 2026-09-10, 10 days before today: Azoxystrobin 16.7% + Tricyclazole 33.3% SC" in note
    voice = spoken()
    assert f"খাতায় আছে, ১০ সেপ্টেম্বর: {T['brown_spot']['product_bn']}।" in voice and len(voice) <= 150
    assert written(m) == ["👉 নদীর ধারের জমির পাতা আবার দেখুন — ২৩ সেপ্টেম্বর"]
    assert SPRAYED in details(m)  # the farmer's own sentence, quoted
    state.set_lite(USER, True)
    full = written(say("দাগ এখন কমেছে।"))[-1]
    assert f"📒 আপনার খাতায়, ১০ সেপ্টেম্বর: {T['brown_spot']['product_bn']}।" in full and full.rstrip().endswith("২৩ সেপ্টেম্বর, নদীর ধারের জমির পাতা আবার দেখুন।")


def test_the_same_spray_is_not_simply_repeated_when_it_did_not_work(farm):
    say(SIGNS)
    farm.raw = NOTED
    say(SPRAYED)
    state.set_today(USER, DAY10)
    farm.raw = SPOT | {"when": "2026-09-20"}  # Gemini wants to spray again
    m = say("দাগ কমেনি, আরও ছড়িয়েছে। আবার স্প্রে করব?")
    assert not any(t.startswith("🏪") for t in written(m))  # brown spot has no repeat interval in agronomy.json
    assert "১০ সেপ্টেম্বর" in spoken() and "জিজ্ঞেস" in spoken()


def test_a_spray_only_two_days_ago_brings_no_follow_up(farm):
    farm.raw = NOTED
    say(SPRAYED)
    state.set_today(USER, DAY0 + timedelta(days=2))
    farm.raw = BETTER | {"when": "2026-09-13"}
    say("কেমন আছে বলুন তো।")
    assert "Last spray done" not in farm.asked[-1].system and "খাতায় আছে" not in spoken()


def test_the_note_about_the_spray_is_never_stored(farm):
    farm.raw = NOTED
    say(SPRAYED)
    state.set_today(USER, DAY10)
    farm.raw = BETTER
    say("দাগ এখন কমেছে।")
    stored = " ".join(s.words + s.fact for s in memory.everything_said(USER))
    assert "Last spray done" not in stored and "খাতায় আছে" not in stored and "ওষুধে কাজ হয়েছে" not in stored


# ---- A disease the farmer names that the signs do not fit ----

def test_a_named_disease_that_differs_is_questioned_with_the_one_sign_before_any_dose(farm):
    m = say("মনে হয় ঝলসা হয়েছে। পাতায় ছোট গোল তিলের মতো দাগ।")
    voice = spoken()
    assert voice.startswith("সুশীল, ") and "ঝলসা নয়, বাদামি দাগ মনে হচ্ছে" in voice and advisor.key_sign("brown_spot") in voice
    assert "ছবি" in voice and len(voice) <= 150
    assert not any("🏪" in t for t in written(m)) and bot.to_confirm == {USER: "brown_spot"}
    more = details(m)
    assert advisor.key_sign("brown_spot") in more and advisor.key_sign("blast") in more and "লিটার" not in more
    m = say("হ্যাঁ, তিলের মতো গোল দাগই।")  # confirmed: now the dose
    assert "last photo looked like brown_spot" in farm.asked[-1].system and written(m)[0].startswith("🏪")


def test_the_same_disease_named_gives_the_dose_at_once(farm):
    farm.raw = SPOT | {"diagnosis_id": "blast", "speak": "ঝলসা রোগ মনে হচ্ছে। আজ স্প্রে করুন।"}
    m = say("আমার নদীর ধারের দুই বিঘা জমিতে ঝলসা লেগেছে, চোখের মতো দাগ।")
    assert written(m)[0].startswith("🏪") and USER not in bot.to_confirm


def test_a_disease_from_a_past_season_is_not_a_disagreement(farm):
    m = say("গত বছর ঝলসা হয়েছিল। এবার আমার নদীর ধারের দুই বিঘা জমির পাতায় ছোট গোল তিলের মতো দাগ।")
    assert written(m)[0].startswith("🏪")


def test_a_photo_caption_naming_another_disease_is_questioned_too(farm):
    m, _ = show("নদীর ধারের জমিতে ঝলসা লেগেছে")
    assert "ঝলসা নয়" in spoken() and not any("🏪" in t for t in written(m)) and bot.to_confirm == {USER: "brown_spot"}


# ---- Photos ----

def test_a_photo_is_never_stored_and_its_diagnosis_is_no_farmer_fact(farm, notebook):
    m, image = show("নদীর ধারের জমির পাতা")
    assert written(m)[0].startswith("🏪")  # two sure looks: the dose
    writes = [c for c in notebook.calls if c[0] in ("remember", "correct", "correct_name")]  # all that reached memory
    stored = " ".join(str(part) for c in writes for part in c[2:])
    assert writes and all(isinstance(part, (str, date)) for c in writes for part in c[2:])  # words only, never image bytes
    assert image[200:260].decode("latin-1") not in stored and "brown_spot" not in stored and "বাদামি দাগ রোগ" not in stored
    assert all(c[0] == "remember" and c[2].startswith("farmer sent a photo") for c in writes)  # no diagnosis as a fact
    assert all(s.words.startswith("farmer sent a photo") for s in memory.everything_said(USER))


def test_when_vision_fails_the_farmer_is_asked_in_bengali_to_describe_the_leaf_or_try_again(farm):
    farm.offline_photo = True
    m, _ = show("পাতায় দাগ")
    assert "মুখে বলুন" in spoken() and "আবার ছবি পাঠান" in spoken()
    assert written(m) == [photo.cannot_look(DAY0).line(DAY0)] and not bot.to_confirm


@pytest.mark.parametrize("confidence, card, asks", [("high", True, False), ("medium", False, True), ("low", False, False)])
def test_photo_confidence_paths(farm, confidence, card, asks):
    farm.look = LOOK | {"confidence": confidence}
    m, _ = show()
    assert any(t.startswith("🏪") for t in written(m)) == card and (USER in bot.to_confirm) == asks
    if confidence == "low":
        assert "আবার ছবি পাঠান" in spoken()
