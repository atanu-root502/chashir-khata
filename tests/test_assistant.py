"""Offline: the bot as an open Bengali farm assistant. Gemini routes every message, and code has the last word.

crop_problem keeps the dose pipeline; farm questions and schemes are answered freely with memory as context; weather and
market come from the forecast and the sample price list; greetings get one short line. Gemini and Open-Meteo are faked.
Whatever Gemini writes, no reply without an agronomy.json spray ever carries a product or a dose.
"""
import re
from datetime import timedelta

import pytest

from src.app import bot
from src.server import advisor, guardrails, mandi, state, weather
from test_advice import DAY, RAW, ROW_3, USER, details, farm, say, spoken, written  # noqa: F401
from test_out_of_list import APHIDS
from test_weather import now, sky  # noqa: F401
from test_weather_days import with_days

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy

T = advisor.TREATMENTS
PLOT = "আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান।"
NOTED = RAW | {"intent": "farm_question", "diagnosis_id": "unknown", "confidence": "low", "advice": "ঠিক আছে, খাতায় লিখলাম।",
               "speak": "খাতায় লিখলাম।", "next_step": "ক্ষেত দেখে জানান"}


def answered(intent, advice, speak, step):
    return RAW | {"intent": intent, "diagnosis_id": "unknown", "confidence": "low", "advice": advice, "speak": speak,
                  "next_step": step, "plot_bigha": 0}


SOWING = ("ধান কবে রোয়া করব?", answered(
    "farm_question", "আপনার নদীর ধারের স্বর্ণ ধান আষাঢ়ের মাঝামাঝি রোয়া করুন, চারার বয়স তিন-চার সপ্তাহ হলে।",
    "আষাঢ়ের মাঝামাঝি রোয়া করুন। আজ বীজতলা দেখুন।", "বীজতলার চারাগুলো দেখুন"))
IRRIGATION = ("সরষেতে কত সেচ লাগে?", answered(
    "farm_question", "সরষেতে সাধারণত দুটো সেচ লাগে: ফুল আসার আগে আর দানা বাঁধার সময়। মাটি ভেজা থাকলে সেচ দেবেন না।",
    "সাধারণত দুটো সেচ: ফুলের আগে আর দানা বাঁধার সময়।", "ফুল আসার আগে প্রথম সেচ দিন"))
SCHEME = ("PM-KISAN কী?", answered(
    "scheme", "পিএম-কিষাণ কেন্দ্রের প্রকল্প: জমির মালিক চাষিরা বছরে তিন কিস্তিতে সরাসরি ব্যাঙ্কে টাকা পান।",
    "জমির মালিক চাষিরা বছরে তিন কিস্তিতে টাকা পান।", "কৃষি দপ্তরে নাম আছে কিনা জেনে নিন"))
FERTILISER = ("ধানে ইউরিয়া কখন দেব?", answered(
    "farm_question", "ইউরিয়া একবারে নয়, ভাগ করে দিন: রোয়ার কয়েক সপ্তাহ পরে আর শিষ আসার আগে।",
    "ইউরিয়া ভাগ করে দিন।", "রোয়ার পরে প্রথম ভাগের দিন ঠিক করুন"))


@pytest.fixture
def known(farm):
    """Memory has the farmer's riverside paddy plot, from their own words."""
    farm.raw = NOTED
    say(PLOT)
    return farm


@pytest.mark.parametrize("words, raw", [SOWING, IRRIGATION, SCHEME, FERTILISER])
def test_farm_questions_and_schemes_are_answered_freely_with_memory_as_context(known, notebook, words, raw):
    known.raw = raw
    m = say(words)
    assert PLOT in known.asked[-1].system  # their own plot reaches Gemini as context
    heard, [line] = spoken(), written(m)
    assert raw["speak"] in heard and len(heard) <= guardrails.MAX_SPOKEN
    assert line == f"👉 {raw['next_step']} — আজ, ১০ সেপ্টেম্বর"  # one dated step, no card
    assert raw["advice"] in details(m)
    assert notebook.calls[-1] == ("remember", USER, words, DAY)  # their own words, as they said them
    assert (advisor.SOIL_TEST in details(m)) == (raw is FERTILISER[1])
    assert (advisor.SCHEME_CHECK in details(m)) == (raw is SCHEME[1])


def test_fertiliser_advice_says_to_test_the_soil_aloud_too(known):
    known.raw = FERTILISER[1]
    say(FERTILISER[0])
    assert advisor.SOIL_TEST in spoken()
    state.set_lite(USER, True)
    [text] = written(say(FERTILISER[0]))
    assert advisor.SOIL_TEST in text and "🏪" not in text


@pytest.mark.parametrize("intent", ["greeting", "farm_question", "crop_problem"])
def test_hello_gets_one_friendly_line_and_a_question_about_the_field(known, notebook, intent):
    known.raw = RAW | {"intent": intent, "diagnosis_id": "brown_spot"}  # whatever Gemini says
    m = say("hello")
    assert spoken() == f"সুশীল, নমস্কার! {advisor.ASK_PLOT_STEP}।"
    assert written(m) == [f"👉 {advisor.ASK_PLOT_STEP} — আজ, ১০ সেপ্টেম্বর"] and "reply_markup" not in m.reply_text.await_args.kwargs
    assert not any(c[0] == "remember" and "hello" in c for c in notebook.calls)


def test_other_talk_gets_the_same_short_line(known):
    known.raw = NOTED | {"intent": "other"}
    say("কাল সিনেমা দেখতে যাব।")
    assert spoken() == f"সুশীল, {guardrails.REDIRECT} {advisor.ASK_PLOT_STEP}।"


def test_aphids_on_mustard_get_safe_steps_and_no_dose(known):
    words, raw, *_ = APHIDS
    known.raw = raw | {"intent": "crop_problem"}
    m = say(words)
    heard = spoken()  # the first voice note, before the details are heard
    assert advisor.OFFICE_SPOKEN in heard and not any("🏪" in t for t in written(m))
    more = details(m)
    assert not re.search(r"মিলি|গ্রাম", heard + more)
    # the advice also says no extra urea: the soil-test line gives way in the voice note, never the pest or the KVK
    assert "জাব পোকা" in heard and advisor.SOIL_TEST not in heard and advisor.SOIL_TEST in more


def test_brown_spot_still_gets_its_dose(farm):
    farm.raw = RAW | {"diagnosis_id": "brown_spot", "speak": "বাদামি দাগ রোগ মনে হচ্ছে। আজ স্প্রে করুন।"}
    assert written(say(ROW_3))[0] == f"🏪 দোকানে দেখান: {T['brown_spot']['product']} — ১৩০ মিলিলিটার"


def test_a_weather_question_gets_the_forecast_as_one_reply(farm, sky):
    state.set_today(USER, None)  # the forecast is for the real day
    sky.answer = with_days()
    farm.raw = NOTED | {"intent": "weather", "when": now().date().isoformat()}
    m = say("কাল কি বৃষ্টি হবে?")
    heard = spoken()
    assert heard.startswith("সুশীল, আজ গোসাবায় বৃষ্টি নেই") and len(heard) <= guardrails.MAX_SPOKEN and sky.asked
    [line] = written(m)
    assert line == f"👉 স্প্রে দরকার হলে এই দিনে করুন — {advisor.bengali_day(now().date(), now().date())}"
    assert "স্প্রে করার মতো দিন" in details(m)
    state.set_lite(USER, True)
    [text] = written(say("কাল কি বৃষ্টি হবে?"))
    assert weather.LEGEND in text and text.count("👉") == 1


def test_a_weather_question_without_a_forecast_says_so_and_when_to_ask_again(farm):
    farm.raw = NOTED | {"intent": "weather"}
    m = say("কাল কি বৃষ্টি হবে?")
    assert "আবহাওয়ার খবর এখন পাওয়া গেল না" in spoken()
    assert written(m) == ["👉 আবহাওয়ার কথা আবার জিজ্ঞেস করুন — আগামীকাল, ১১ সেপ্টেম্বর"]


def test_a_price_question_gets_the_sample_prices_always_marked_as_samples(farm):
    farm.raw = NOTED | {"intent": "market"}
    m = say("আজ আলুর দাম কত?")
    assert spoken().startswith("সুশীল, নমুনা দাম, আসল নয়: আলু") and len(spoken()) <= guardrails.MAX_SPOKEN
    assert written(m) == [f"👉 {mandi.STEP} — আজ, ১০ সেপ্টেম্বর"] and mandi.SPOKEN_SAMPLE in details(m)
    state.set_lite(USER, True)
    [text] = written(say("আজ আলুর দাম কত?"))
    assert mandi.SAMPLE in text and "কৃষ্ণনগর" in text


@pytest.mark.parametrize("intent, words, routed", [
    ("weather", "পাতায় বাদামি দাগ, কাল বৃষ্টি হবে?", "crop_problem"),  # a symptom named now always wins
    ("greeting", "নমস্কার, ধান কবে রোয়া করব?", "farm_question"), ("other", "আমার জমির দাম কত হবে?", "farm_question"),
    ("crop_problem", "hello", "greeting"), ("scheme", "PM-KISAN কী?", "scheme"), ("market", "ধানের দাম কত?", "market"),
    ("weather", "কাল বৃষ্টি হবে?", "weather"), ("other", "কাল সিনেমা দেখব", "other"), (None, "কাল সিনেমা দেখব", "farm_question"),
    ("made_up", "ধান কেমন আছে?", "farm_question")])
def test_code_has_the_last_word_on_the_route(intent, words, routed):
    assert advisor.route(intent, words) == routed


# ---- No product and no dose outside agronomy.json ----

DOSE = re.compile(r"(?:[0-9০-৯]+|এক|দুই|দু|আধ)\s*(?:মিলি(?!মিটার)|এমএল|গ্রাম|কেজি|লিটার|ml|gm?|kg)(?![a-z])")
PRODUCTS = [x for t in T.values() for x in (t["product"], t["product_bn"])]
SNEAKY = [answered("farm_question", "ইমিডাক্লোপ্রিড এক মিলি প্রতি লিটারে দিন।", "আজ স্প্রে করুন।", "স্প্রে করুন"),
          answered("crop_problem", "প্রতি লিটার জলে দুই মিলি ওষুধ গুলে দিন।", "দুই মিলি দিন।", "ওষুধ দিন"),
          APHIDS[1] | {"advice": f"{T['blast']['product_bn']} দিন।"}, APHIDS[1] | {"speak": "১০ গ্রাম ওষুধ দিন।"}]


@pytest.mark.parametrize("words, raw", [SOWING, IRRIGATION, SCHEME, FERTILISER, ("hello", RAW), (APHIDS[0], APHIDS[1]),
                                        ("কাল কি বৃষ্টি হবে?", NOTED | {"intent": "weather"}),
                                        ("আজ আলুর দাম কত?", NOTED | {"intent": "market"}),
                                        *((APHIDS[0], raw) for raw in SNEAKY), *(("ধান কেমন আছে?", raw) for raw in SNEAKY)])
def test_no_reply_outside_agronomy_json_names_a_product_or_a_dose(farm, words, raw):
    farm.raw = raw
    m = say(words)
    state.set_lite(USER, True)
    lite = written(say(words))
    state.set_lite(USER, False)
    sent = [spoken(), *written(m), *lite]
    if m.reply_text.await_args.kwargs.get("reply_markup"):
        sent.append(details(m))
    for text in sent:
        assert not DOSE.search(text) and not any(p in text for p in PRODUCTS) and "🏪" not in text, text


def test_a_dose_that_got_past_every_other_check_is_never_sent():
    slipped = advisor.Answer("প্রতি লিটারে দুই মিলি দিন।", "ক্ষেত দেখুন", DAY, speak="ক্ষেত দেখুন।")
    reply = bot._reply(slipped, "সুশীল", DAY)
    assert advisor.FALLBACK_ADVICE in reply.full and not DOSE.search(reply.full + reply.spoken + reply.more)
    with_spray = advisor.Answer("পরামর্শ।", "স্প্রে করুন", DAY, treatment=T["blast"])
    assert "৮০ গ্রাম" in bot._reply(with_spray, "", DAY).card  # an agronomy.json spray keeps its dose
    assert not guardrails.has_dose("আজ ২০ মিলিমিটার বৃষ্টি, হাওয়া ঘণ্টায় ১৫ কিলোমিটার, আপনি বলেছেন: “২ মিলি দিয়েছি”")
