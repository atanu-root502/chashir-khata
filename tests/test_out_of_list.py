"""Offline: problems outside agronomy.json get a helpful Bengali reply with safe steps and never a dose; a size given
right after a dose for one acre brings the dose for that plot.

Gemini is faked. The app never lets it name a product or an amount: a dose only ever comes from agronomy.json.
"""
import re

import pytest

from src.app import bot
from src.server import advisor, state
from test_advice import DAY, RAW, ROW_3, USER, details, farm, say, spoken, written  # noqa: F401
from test_unrelated import UNRELATED

pytestmark = pytest.mark.usefixtures("notebook")  # memory.py faked in the process, never Geniffy

T = advisor.TREATMENTS
AMOUNT = re.compile(r"মিলি|গ্রাম|লিটার|🏪")
APHIDS = ("সরষে গাছের ডগায় আর পাতায় ছোট ছোট সবুজ পোকা থিকথিক করছে।",
          RAW | {"diagnosis_id": "unknown", "confidence": "medium", "problem_en": "Aphids on mustard!", "problem_bn": "জাব পোকা",
                 "advice": "সরষের জাব পোকা মনে হচ্ছে। পোকা ধরা ডগাগুলো ভেঙে নষ্ট করুন, বাড়তি ইউরিয়া দেবেন না।",
                 "speak": "জাব পোকা মনে হচ্ছে। আজই পোকা ধরা ডগা ভেঙে ফেলুন।", "next_step": "পোকা ধরা ডগাগুলো ভেঙে মাটিতে পুঁতে দিন"},
          "aphids on mustard", "জাব পোকা", "মোটামুটি নিশ্চিত")
BLIGHT = ("ধানের পাতার কিনারা থেকে হলুদ হয়ে শুকিয়ে যাচ্ছে, ঢেউ খেলানো দাগ।",
          RAW | {"diagnosis_id": "unknown", "confidence": "low", "problem_en": "bacterial leaf blight of rice",
                 "problem_bn": "পাতা ঝলসানো রোগ", "advice": "জমির জমা জল বের করে দিন, বাড়তি ইউরিয়া দেবেন না।",
                 "speak": "জমির জমা জল আজই বের করে দিন।", "next_step": "জমির জমা জল নালা কেটে বের করে দিন"},
          "bacterial leaf blight of rice", "পাতা ঝলসানো রোগ", "তবে আমি নিশ্চিত নই")


@pytest.mark.parametrize("words, raw, en, bn, sure", [APHIDS, BLIGHT])
def test_a_problem_outside_the_list_gets_safe_steps_the_office_and_a_dated_step_but_no_dose(farm, unknown_log, words, raw,
                                                                                           en, bn, sure):
    farm.raw = raw
    m = say(words)
    heard, [line] = spoken(), written(m)
    assert bn in heard and advisor.OFFICE_SPOKEN in heard and len(heard) <= 150 and not AMOUNT.search(heard)
    assert line == f"👉 {raw['next_step']} — আজ, ১০ সেপ্টেম্বর"  # no card, and the step has its date
    more = details(m)
    assert f"সম্ভবত {bn}, {sure}।" in more and advisor.OFFICE_SPOKEN in more and not AMOUNT.search(more)
    state.set_lite(USER, True)
    [text] = written(say(words))
    assert text.startswith(f"সুশীল, 🔎 সম্ভবত {bn}, {sure}।") and f"🏢 {advisor.OFFICE}" in text and "🌾" not in text
    assert "১০ সেপ্টেম্বর" in text and not AMOUNT.search(text)
    assert unknown_log.read_text("utf-8") == f"2\t{en}\n"  # its name and count, nothing about the farmer


def test_the_log_counts_each_problem_by_name_most_often_first(unknown_log):
    for name in ("aphids on mustard", "false smut of rice", "false smut of rice"):
        advisor.log_unknown(name)
    assert unknown_log.read_text("utf-8") == "2\tfalse smut of rice\n1\taphids on mustard\n"


@pytest.mark.parametrize("sneaked", [{"problem_bn": "ইমিডাক্লোপ্রিড লাগবে"}, {"problem_en": "imidacloprid needed"},
                                     {"problem_bn": "aphids"}, {"problem_bn": "জাব পোকা " * 10}])
def test_a_medicine_or_an_odd_name_is_never_shown_or_logged(farm, unknown_log, sneaked):
    farm.raw = APHIDS[1] | sneaked
    m = say(APHIDS[0])
    assert "সম্ভবত" not in spoken() and not unknown_log.exists() and not AMOUNT.search(" ".join(written(m)))


@pytest.mark.parametrize("words", ["hello", *UNRELATED])
def test_greetings_and_unrelated_messages_ask_which_plot_even_if_gemini_names_a_problem(farm, unknown_log, words):
    farm.raw = APHIDS[1]
    m = say(words)
    assert written(m)[-1].startswith(f"👉 {advisor.ASK_PLOT_STEP} — ") and "জাব" not in spoken() and not unknown_log.exists()


def test_a_known_disease_still_gets_its_dose_and_nothing_is_logged(farm, unknown_log):
    farm.raw = RAW | {"diagnosis_id": "brown_spot", "speak": "বাদামি দাগ রোগ মনে হচ্ছে। আজ স্প্রে করুন।"}
    assert written(say(ROW_3))[0] == f"🏪 দোকানে দেখান: {T['brown_spot']['product']} — ১৩০ মিলিলিটার"
    assert not unknown_log.exists()


def test_a_new_sourced_entry_gives_its_label_dose(farm):
    """Pymetrozine 50% WG, 300 g/ha in 500 L: 0.6 g a litre. 2 bigha is 130 L after rounding, so 78 g."""
    farm.raw = RAW | {"diagnosis_id": "brown_planthopper", "speak": "বাদামি শোষক পোকা মনে হচ্ছে। আজ স্প্রে করুন।"}
    m = say("নদীর ধারের দুই বিঘা জমিতে ধানের গোড়ায় অনেক বাদামি পোকা, গোল হয়ে গাছ শুকিয়ে যাচ্ছে।")
    assert written(m)[0] == "🏪 দোকানে দেখান: Pymetrozine 50% WG — ৭৮ গ্রাম"
    for t in T.values():
        assert t.get("needs_agronomist_review") is (t["id"] in ("stem_borer", "leaf_folder", "brown_planthopper") or None)


# ---- A size alone, right after a dose for one acre ----

NO_SIZE = "আমার জমিতে স্বর্ণ ধান। পাতায় চোখের মতো লম্বাটে দাগ, দুই মাথা সরু, মাঝখানটা ধূসর।"


def test_a_size_right_after_a_dose_per_acre_brings_the_dose_for_that_plot(farm):
    farm.raw = RAW | {"plot_bigha": 0}
    assert written(say(NO_SIZE))[0].endswith("প্রতি একরে ৮০ গ্রাম") and bot.to_size == {USER: "blast"}
    farm.raw = RAW  # Gemini reads 2 bigha from the words
    m = say("২ বিঘা")
    assert written(m)[0] == f"🏪 দোকানে দেখান: {T['blast']['product']} — ৫২ গ্রাম"  # 2 bigha: 130 L of water, 52 g
    assert "asked how big the plot is" in farm.asked[-1].system and USER not in bot.to_size


@pytest.mark.parametrize("before", [None, "ধান কেমন আছে?"])
def test_a_size_alone_without_a_dose_just_before_brings_none(farm, before):
    farm.raw = RAW | {"plot_bigha": 0}
    if before:
        say(NO_SIZE)
        farm.raw = RAW | {"diagnosis_id": "unknown", "confidence": "low", "next_step": "ক্ষেত দেখুন"}
        say(before)  # the size did not come next
    farm.raw = RAW
    m = say("২ বিঘা")
    assert not any(t.startswith("🏪") for t in written(m)) and "asked how big" not in farm.asked[-1].system


def test_a_dose_for_a_known_size_waits_for_no_size(farm):
    farm.raw = RAW
    say("আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় চোখের মতো লম্বাটে দাগ, দুই মাথা সরু, মাঝখানটা ধূসর।")
    assert USER not in bot.to_size
