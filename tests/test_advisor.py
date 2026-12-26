"""Offline: the rules every answer must pass, whatever Gemini writes."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest

from src.server import advisor

TODAY = date(2026, 12, 11)
GOOD = {"advice": "আপনার গ্রামের ক্ষেতে দাগ কমছে, মিলিয়ে দেখুন।", "next_step": "ক্ষেত আবার দেখুন",
        "when": "2026-12-14", "diagnosis_id": "unknown", "confidence": "low", "last_spray_date": "", "harvest_date": "",
        "changed": "none", "old_fact": ""}
ANY = next(iter(advisor.TREATMENTS))


def test_good_answer_ends_with_one_dated_step():
    answer = advisor.check(GOOD, TODAY)
    assert answer.text(TODAY).endswith("👉 পরের কাজ: ১৪ ডিসেম্বর, ক্ষেত আবার দেখুন।")


@pytest.mark.parametrize("change", [
    {"advice": "লিটারে ২ মিলি ওষুধ দিন।"}, {"advice": "দুই গ্রাম গুলে দিন।"}, {"next_step": "৫ কেজি ইউরিয়া দিন"},
    {"advice": "প্রপিকোনাজল দিন।"}, {"advice": "ক্ষেতে Tricyclazole দিন।"}, {"advice": "Spray now."},
    {"advice": ""}, {"next_step": ""}, {"when": "soon"}, {"when": "2026-12-10"}, {"when": "2027-12-10"},
    {"diagnosis_id": "made_up", "confidence": "high"}, {"speak": "লিটারে ২ মিলি দিন।"}, {"speak": "প্রপিকোনাজল দিন।"},
])
def test_unsafe_or_incomplete_answers_are_refused(change):
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | change, TODAY)


def test_no_spray_when_memory_is_down():
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | {"diagnosis_id": ANY, "confidence": "high"}, TODAY, memory_ok=False)


@pytest.mark.parametrize("treatment", advisor.TREATMENTS)
@pytest.mark.parametrize("timing", [{"last_spray_date": "2026-12-10"}, {"harvest_date": "2026-12-25"}])
def test_no_spray_too_soon_or_too_near_harvest(treatment, timing):
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | {"diagnosis_id": treatment, "confidence": "high"} | timing, TODAY)


@pytest.mark.parametrize("timing", [{"last_spray_date": "2026-12-10"}, {"harvest_date": "2026-12-25"}])
def test_a_spray_at_a_bad_time_is_held_back_without_asking_gemini_again(monkeypatch, timing):
    ask = AsyncMock(return_value=GOOD | {"diagnosis_id": "blast", "confidence": "high", "advice": "আজই স্প্রে করুন।"} | timing)
    monkeypatch.setattr(advisor, "_gemini", ask)
    answer = asyncio.run(advisor.advise("", "দাগ", TODAY))
    assert answer.treatment is None and answer.held["id"] == "blast" and ask.await_count == 1
    assert answer.advice == advisor.HELD_ADVICE and "💊" not in answer.text(TODAY) and "স্প্রে করুন" not in answer.text(TODAY)


def test_an_odd_date_matters_only_for_a_spray():
    assert advisor.check(GOOD | {"harvest_date": "October"}, TODAY).harvest is None
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | {"harvest_date": "October", "diagnosis_id": ANY, "confidence": "high"}, TODAY)


@pytest.mark.parametrize("key, gap", [("brown_spot", "আগে কৃষি দপ্তরের কর্মীকে জিজ্ঞেস করুন"),
                                      ("blast", "অন্তত ১০ দিন পরে"), ("sheath_blight", "অন্তত ১০ দিন পরে")])
def test_the_text_has_product_dose_interval_harvest_wait_and_safety_from_agronomy_json(key, gap):
    t = advisor.TREATMENTS[key]
    text = advisor.check(GOOD | {"diagnosis_id": key, "confidence": "high"}, TODAY).text(TODAY)
    for part in (t["dose_bn"], t["product"], t["safety_bn"], gap):
        assert part in text
    assert "ধান কাটার আগের" in t["dose_bn"]  # the days to wait before harvest


SPRAY = {"diagnosis_id": "blast", "confidence": "high", "next_step": "ক্ষেতে স্প্রে করুন", "when": "2026-12-11"}
CODE_LINE = "ঝলসা রোগ মনে হচ্ছে, আজ, ১১ ডিসেম্বর স্প্রে করুন।"


def test_voice_is_the_short_version_and_the_dose_is_not_in_it():
    answer = advisor.check(GOOD | SPRAY | {"speak": "ঝলসা রোগ হয়েছে। আজই স্প্রে করুন।", "plot_bigha": 2}, TODAY, words="আমার দুই বিঘা জমি")
    assert answer.voice(TODAY) == "ঝলসা রোগ হয়েছে। আজই স্প্রে করুন। দস্তানা-মুখোশ পরুন। বিস্তারিত শুনতে বোতাম টিপুন।"
    assert "৫২ গ্রাম" in answer.text(TODAY)
    answer = advisor.check(GOOD | {"speak": "দাগ কমছে. তিন দিন পরে দেখুন. বিস্তারিত লেখায় দিলাম"}, TODAY)
    assert answer.voice(TODAY) == "দাগ কমছে। তিন দিন পরে দেখুন। বিস্তারিত শুনতে বোতাম টিপুন।"  # said once, no gloves


@pytest.mark.parametrize("speak", [
    "", "Spray now.", "ঝলসা রোগ হয়েছে।", "আজই স্প্রে করুন।",  # half of it missing
    "বাদামি দাগ রোগ হয়েছে। আজই স্প্রে করুন।",  # not the disease being treated
    "ঝলসা রোগ হয়েছে। " + "খুব " * 40 + "তাড়াতাড়ি স্প্রে করুন।",  # trimming would lose the next step
])
def test_a_spoken_spray_always_names_its_disease_the_day_and_gloves(speak):
    voice = advisor.check(GOOD | SPRAY | {"speak": speak}, TODAY).voice(TODAY)
    assert voice == f"{CODE_LINE} {advisor.GLOVES} {advisor.DETAILS}"


def test_voice_never_says_spray_when_no_spray_is_advised():
    voice = advisor.check(GOOD | {"speak": "ঝলসা রোগ হয়েছে। আজই স্প্রে করুন।"}, TODAY).voice(TODAY)
    assert voice == "১৪ ডিসেম্বর, ক্ষেত আবার দেখুন। বিস্তারিত শুনতে বোতাম টিপুন।"
    voice = advisor.check(GOOD | {"speak": "ধান সেরে উঠছে। তিন দিন পরে দেখুন, স্প্রে করবেন না।"}, TODAY).voice(TODAY)
    assert "স্প্রে করবেন না" in voice


def test_long_speech_is_cut_at_a_sentence():
    assert advisor.shorten("এক। দুই? তিন!", 100) == "এক। দুই?"
    assert advisor.shorten("ছোট কথা। " + "লম্বা " * 30 + "।", 50) == "ছোট কথা।"
    assert advisor.shorten("লম্বা " * 30, 50) == ""


@pytest.mark.parametrize("speak", ["", "ক" * 149 + "।", "ছোট কথা। " * 40, "লম্বা " * 60])
@pytest.mark.parametrize("extra", [{}, *({"diagnosis_id": t, "confidence": "high", "when": "2026-12-28"} for t in advisor.TREATMENTS)])
@pytest.mark.parametrize("from_photo", [False, True])
def test_voice_is_never_longer_than_the_limit(speak, extra, from_photo):
    answer = advisor.check(GOOD | {"next_step": "ক্ষেত " * 30} | extra | {"speak": speak}, TODAY)
    answer.from_photo = from_photo
    voice = answer.voice(TODAY)
    assert len(voice) <= advisor.MAX_SPOKEN and voice.endswith(advisor.DETAILS)
    assert (advisor.GLOVES in voice) == bool(extra) and (advisor.CHECK_SIGNS in voice) == bool(extra and from_photo)


@pytest.mark.parametrize("treatment, plot, water, product", [
    ("brown_spot", {"acre": 1}, 200, 200),
    ("brown_spot", {"bigha": 2}, 130, 130),
    ("brown_spot", {"bigha": 1}, 65, 65),
    ("brown_spot", {"katha": 20}, 65, 65),  # 20 katha is 1 bigha
    ("brown_spot", {"bigha": 2, "katha": 10}, 160, 160),
    ("sheath_blight", {"katha": 5}, 16, 16),
    ("blast", {"bigha": 2}, 130, 52),
    ("blast", {"katha": 1}, 3, 1.2),
])
def test_dose_for_the_farmers_plot(treatment, plot, water, product):
    assert advisor.amounts(advisor.TREATMENTS[treatment], plot) == (water, product)


def test_reply_gives_the_plot_dose_as_well_as_the_per_acre_dose():
    text = advisor.check(GOOD | {"diagnosis_id": "blast", "confidence": "high", "plot_bigha": 2, "plot_katha": 0}, TODAY,
                         memory="- [2026-12-01] plot নদীর ধারের জমি is ২ বিঘা (2 bigha)").text(TODAY)
    assert "একরে আশি গ্রাম" in text
    assert "আপনার ২ বিঘা জমির জন্য লাগবে প্রায় ১৩০ লিটার জল আর ৫২ গ্রাম ওষুধ।" in text


def test_reply_asks_for_the_plot_size_when_unknown():
    text = advisor.check(GOOD | {"diagnosis_id": "blast", "confidence": "high"}, TODAY).text(TODAY)
    assert "একরে আশি গ্রাম" in text and "জমিটা কত বিঘা" in text and "জমির জন্য লাগবে" not in text


@pytest.mark.parametrize("size", [{"plot_bigha": -1}, {"plot_acre": 5000}, {"plot_katha": "many"},
                                  {"plot_acre": float("nan")}])
def test_unbelievable_plot_sizes_are_refused(size):
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | size, TODAY)


def test_per_acre_numbers_match_the_label_dose():
    per_ha = {"brown_spot": 500, "blast": 200, "sheath_blight": 500,  # product per hectare on the label
              "stem_borer": 150, "leaf_folder": 150, "brown_planthopper": 300}
    for key, t in advisor.TREATMENTS.items():
        assert t["per_acre"]["product"] == pytest.approx(per_ha[key] / 2.471, rel=0.02)


def test_every_treatment_has_a_source():
    for t in advisor.TREATMENTS.values():
        assert t["source_url"].startswith("http") and t["source_quote"] and t["product"] and t["dose"]


def test_only_refused_drafts_give_the_safe_fallback(monkeypatch):
    async def unsafe(*_):
        return GOOD | {"advice": "২ মিলি দিন।"}
    monkeypatch.setattr(advisor, "_gemini", unsafe)
    answer = asyncio.run(advisor.advise("", "দাগ", TODAY))
    assert answer.advice == advisor.FALLBACK_ADVICE and answer.treatment is None


# ---- One plot size, however the farmer says it ----

TWO_BIGHA = 2 * advisor.ACRES["bigha"]  # 0.66 acre


@pytest.mark.parametrize("words, heard", [
    ("দুই বিঘা", {"bigha": 2}), ("দু বিঘা", {"bigha": 2}), ("২ বিঘা", {"bigha": 2}), ("2 bigha", {"bigha": 2}),
    ("চল্লিশ কাঠা", {"katha": 40}), ("৪০ কাঠা", {"katha": 40}), ("40 katha", {"katha": 40}),
])
def test_every_way_of_saying_two_bigha_gives_the_same_size(words, heard):
    [size] = advisor.sizes_in(f"আমার নদীর ধারের {words} জমিতে ধান।")
    assert size == heard  # the farmer's own unit, so the reply can say "আপনার ৪০ কাঠা জমিতে"
    assert advisor.acres(size) == pytest.approx(TWO_BIGHA)
    assert advisor.amounts(advisor.TREATMENTS["brown_spot"], size) == (130, 130)


def test_twenty_katha_is_one_bigha():
    assert advisor.acres({"katha": 20}) == pytest.approx(advisor.acres({"bigha": 1})) == pytest.approx(0.33)
    for words in ("কুড়ি কাঠা", "বিশ কাঠা", "২০ কাঠা", "20 katha"):
        [size] = advisor.sizes_in(words)
        assert advisor.acres(size) == pytest.approx(0.33), words


@pytest.mark.parametrize("words, n", [("একত্রিশ কাঠা", 31), ("পঞ্চাশ কাঠা", 50), ("ষাট কাঠা", 60), ("আশি কাঠা", 80),
                                      ("নিরানব্বই কাঠা", 99), ("একশো কাঠা", 100), ("ঊনচল্লিশ কাঠা", 39)])
def test_number_words_above_thirty_are_read_for_sizes(words, n):
    assert advisor.sizes_in(words) == [{"katha": n}]


def test_every_number_from_31_to_100_has_a_word():
    assert sorted(set(advisor._TENS_AND_MORE.values())) == list(range(31, 101))


def test_a_size_in_words_is_one_gemini_may_use():
    assert advisor.stated({"bigha": 2}, "চল্লিশ কাঠা জমি") and advisor.stated({"katha": 40}, "দুই বিঘা জমি")
    assert not advisor.stated({"bigha": 3}, "চল্লিশ কাঠা জমি")


# ---- The card and the details: one calculation ----

@pytest.mark.parametrize("issue", sorted(advisor.TREATMENTS))
@pytest.mark.parametrize("plot", [{}, {"bigha": 1}, {"bigha": 1.5}, {"bigha": 2}, {"katha": 40}, {"bigha": 3, "katha": 10},
                                  {"acre": 0.5}, {"acre": 1}, {"katha": 7}])
def test_the_card_the_details_and_the_text_give_the_same_amount(issue, plot):
    import re
    t, day = advisor.TREATMENTS[issue], date(2026, 9, 10)
    answer = advisor.Answer("পরামর্শ।", "স্প্রে করুন", day, treatment=t, plot=plot)
    water, product = advisor.amounts(t, plot)
    amount = f"{advisor.bengali_number(product)} {t['per_acre']['unit_bn']}"
    assert answer.card(day).endswith(f"— {'' if plot else 'প্রতি একরে '}{amount}")
    assert f"প্রায় {advisor.bengali_number(water)} লিটার জলে {amount}।" in answer.details(day)
    if plot:
        assert f"প্রায় {advisor.bengali_number(water)} লিটার জল আর {amount} ওষুধ।" in answer.text(day)
    numbers = {re.search(rf"([০-৯.]+) {t['per_acre']['unit_bn']}", s)[1] for s in (answer.card(day), answer.details(day))}
    assert len(numbers) == 1
