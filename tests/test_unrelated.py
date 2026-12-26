"""Offline: a greeting or an unrelated message never gets a diagnosis, a card or a dose, however much memory says.

The judges' bug: memory held brown spot, a random message came in, and Gemini answered with brown spot. Here Gemini is
faked to do just that every time. Memory is only background: a diagnosis needs a sign in the farmer's message now.
"""
import pytest

from src.app import bot
from src.memory import memory
from src.server import advisor, guardrails
from test_advice import DAY, RAW, ROW_3, USER, farm, say, spoken, written  # noqa: F401

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy

FROM_MEMORY = RAW | {"diagnosis_id": "brown_spot", "speak": "বাদামি দাগ রোগ মনে হচ্ছে। আজ স্প্রে করুন।"}
GREETINGS = ["hello", "what's your name"]
UNRELATED = ["আজ বাজারে যাব", "I watched a cricket match with my cousin yesterday", "asdkj qwpeo zzxv mnbq"]


@pytest.fixture
def remembered(farm, notebook):
    """Brown spot on the riverside plot is in memory, and Gemini keeps diagnosing it whatever the farmer says."""
    farm.raw = FROM_MEMORY
    assert written(say(ROW_3))[0].startswith("🏪")  # the real report gets its card
    assert "বাদামি দাগ" in memory.recall(USER, "")
    return farm


def nothing_advised(m, words, notebook):
    said, texts = spoken(), written(m)
    assert not any(t.startswith("🏪") for t in texts), texts  # no card
    for shown in (said, *texts):
        assert "বাদামি দাগ" not in shown and "স্প্রে" not in shown and "মিলিলিটার" not in shown, shown
    assert texts[-1].startswith(f"👉 {advisor.ASK_PLOT_STEP} — "), texts
    assert "reply_markup" not in m.reply_text.await_args.kwargs  # no details to hear, so no dose there either
    assert not any(c[0] in ("remember", "correct") and words in c for c in notebook.calls)  # nothing saved
    assert USER not in bot.to_confirm


@pytest.mark.parametrize("words", GREETINGS)
def test_a_greeting_is_answered_by_code_without_memory_or_gemini(remembered, notebook, words):
    asked, reads = len(remembered.asked), len(notebook.calls)
    m = say(words)
    nothing_advised(m, words, notebook)
    assert len(remembered.asked) == asked and len(notebook.calls) == reads  # memory was not even read
    assert spoken().startswith("সুশীল, ") and "কোন জমিতে কী সমস্যা" in spoken()


@pytest.mark.parametrize("words", UNRELATED)
def test_an_unrelated_message_gets_no_diagnosis_even_when_gemini_takes_one_from_memory(remembered, notebook, words):
    asked = len(remembered.asked)
    m = say(words)
    nothing_advised(m, words, notebook)
    assert len(remembered.asked) == asked + 1  # refused at once, not argued with
    assert "never diagnose from it" in remembered.asked[-1].system  # and told memory is only background


def test_an_unrelated_message_gets_no_spray_order_without_a_diagnosis_either(remembered, notebook):
    remembered.raw = FROM_MEMORY | {"diagnosis_id": "unknown", "confidence": "low"}
    m = say(UNRELATED[1])
    nothing_advised(m, UNRELATED[1], notebook)


def test_a_farm_question_without_a_sign_gets_no_dose_but_is_kept(remembered, notebook):
    m = say("ধান কেমন আছে?")
    assert not any(t.startswith("🏪") for t in written(m)) and "স্প্রে" not in spoken()
    assert "কোন জমিতে কী সমস্যা" in spoken()
    assert any(c[0] == "remember" and "ধান কেমন আছে?" in c for c in notebook.calls)  # about the farm, so kept


def test_a_sign_in_the_message_still_brings_the_dose(remembered):
    m = say("নদীর ধারের দুই বিঘা জমির পাতায় আবার তিলের মতো বাদামি দাগ।")
    assert written(m)[0] == f"🏪 দোকানে দেখান: {advisor.TREATMENTS['brown_spot']['product']} — ১৩০ মিলিলিটার"


@pytest.mark.parametrize("words, kind", [
    ("hello", "chat"), ("what's your name", "chat"), ("আজ বাজারে যাব", "chat"), ("asdkj qwpeo zzxv mnbq", "chat"),
    ("The quick brown fox jumps over the lazy dog", "chat"), ("বাজার থেকে হলুদ আনব", "chat"), ("we had a blast", "chat"),
    ("ধান কেমন আছে?", "question"), ("আজ নদীর ধারের জমিতে ওষুধ স্প্রে করেছি।", "question"),
    ("পাতায় হলুদ দাগ", "problem"), (ROW_3, "problem"), ("my rice leaves are turning yellow", "problem"),
    ("মনে হয় ঝলসা হয়েছে", "problem")])
def test_messages_are_classified_before_any_advice(words, kind):
    assert guardrails.kind(words) == kind


@pytest.mark.parametrize("words, greeting", [
    ("hello", True), ("Hi there!", True), ("what's your name", True), ("তোমার নাম কী?", True), ("নমস্কার, কেমন আছেন?", True),
    ("hello, ধানের পাতায় দাগ", False), ("আজ বাজারে যাব", False), ("আমার নাম সুশীল", False)])
def test_only_a_bare_greeting_is_answered_by_code(words, greeting):
    assert guardrails.is_greeting(words) == greeting


def test_check_refuses_a_diagnosis_or_a_spray_when_nothing_was_reported():
    with pytest.raises(advisor.NoSymptom):
        advisor.check(FROM_MEMORY, DAY, reported=False)
    with pytest.raises(advisor.NoSymptom):
        advisor.check(FROM_MEMORY | {"diagnosis_id": "unknown", "confidence": "low"}, DAY, reported=False)
    calm = FROM_MEMORY | {"diagnosis_id": "unknown", "confidence": "low", "speak": "ক্ষেত ভালো আছে।", "next_step": "ক্ষেত দেখুন"}
    assert advisor.check(calm, DAY, reported=False).treatment is None
