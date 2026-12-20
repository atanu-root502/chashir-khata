"""Offline: the rules every answer must pass, whatever Gemini writes."""
import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest

from src.server import advisor

TODAY = date(2026, 12, 11)
GOOD = {"advice": "আপনার গ্রামের ক্ষেতে দাগ কমছে, মিলিয়ে দেখুন।", "next_step": "ক্ষেত আবার দেখুন",
        "when": "2026-12-14", "treatment_id": "none", "last_spray_date": "", "harvest_date": "",
        "changed": "none", "old_fact": ""}
ANY = next(iter(advisor.TREATMENTS))


def test_good_answer_ends_with_one_dated_step():
    answer = advisor.check(GOOD, TODAY)
    assert answer.text(TODAY).endswith("👉 পরের কাজ: ১৪ ডিসেম্বর, ক্ষেত আবার দেখুন।")


@pytest.mark.parametrize("change", [
    {"advice": "লিটারে ২ মিলি ওষুধ দিন।"}, {"advice": "দুই গ্রাম গুলে দিন।"}, {"next_step": "৫ কেজি ইউরিয়া দিন"},
    {"advice": "প্রপিকোনাজল দিন।"}, {"advice": "ক্ষেতে Tricyclazole দিন।"}, {"advice": "Spray now."},
    {"advice": ""}, {"next_step": ""}, {"when": "soon"}, {"when": "2026-12-10"}, {"when": "2027-12-10"},
    {"treatment_id": "made_up"}, {"speak": "লিটারে ২ মিলি দিন।"}, {"speak": "প্রপিকোনাজল দিন।"},
])
def test_unsafe_or_incomplete_answers_are_refused(change):
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | change, TODAY)


def test_no_spray_when_memory_is_down():
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | {"treatment_id": ANY}, TODAY, memory_ok=False)


@pytest.mark.parametrize("treatment", advisor.TREATMENTS)
@pytest.mark.parametrize("timing", [{"last_spray_date": "2026-12-10"}, {"harvest_date": "2026-12-25"}])
def test_no_spray_too_soon_or_too_near_harvest(treatment, timing):
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | {"treatment_id": treatment} | timing, TODAY)


@pytest.mark.parametrize("timing", [{"last_spray_date": "2026-12-10"}, {"harvest_date": "2026-12-25"}])
def test_a_spray_at_a_bad_time_is_held_back_without_asking_gemini_again(monkeypatch, timing):
    ask = AsyncMock(return_value=GOOD | {"treatment_id": "blast", "advice": "আজই স্প্রে করুন।"} | timing)
    monkeypatch.setattr(advisor, "_gemini", ask)
    answer = asyncio.run(advisor.advise("", "দাগ", TODAY))
    assert answer.treatment is None and answer.held["id"] == "blast" and ask.await_count == 1
    assert answer.advice == advisor.HELD_ADVICE and "💊" not in answer.text(TODAY) and "স্প্রে করুন" not in answer.text(TODAY)


def test_an_odd_date_matters_only_for_a_spray():
    assert advisor.check(GOOD | {"harvest_date": "October"}, TODAY).harvest is None
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | {"harvest_date": "October", "treatment_id": ANY}, TODAY)


@pytest.mark.parametrize("key, gap", [("brown_spot", "আগে কৃষি দপ্তরের কর্মীকে জিজ্ঞেস করুন"),
                                      ("blast", "অন্তত ১০ দিন পরে"), ("sheath_blight", "অন্তত ১০ দিন পরে")])
def test_the_text_has_product_dose_interval_harvest_wait_and_safety_from_agronomy_json(key, gap):
    t = advisor.TREATMENTS[key]
    text = advisor.check(GOOD | {"treatment_id": key}, TODAY).text(TODAY)
    for part in (t["dose_bn"], t["product"], t["safety_bn"], gap):
        assert part in text
    assert "ধান কাটার আগের" in t["dose_bn"]  # the days to wait before harvest


SPRAY = {"treatment_id": "blast", "next_step": "ক্ষেতে স্প্রে করুন", "when": "2026-12-11"}
CODE_LINE = "ঝলসা রোগ মনে হচ্ছে, আজ, ১১ ডিসেম্বর স্প্রে করুন।"


def test_voice_is_the_short_version_and_the_dose_is_not_in_it():
    answer = advisor.check(GOOD | SPRAY | {"speak": "ঝলসা রোগ হয়েছে। আজই স্প্রে করুন।", "plot_bigha": 2}, TODAY)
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
@pytest.mark.parametrize("extra", [{}, *({"treatment_id": t, "when": "2026-12-28"} for t in advisor.TREATMENTS)])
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
    text = advisor.check(GOOD | {"treatment_id": "blast", "plot_bigha": 2, "plot_katha": 0}, TODAY).text(TODAY)
    assert "একরে আশি গ্রাম" in text
    assert "আপনার ২ বিঘা জমির জন্য লাগবে প্রায় ১৩০ লিটার জল আর ৫২ গ্রাম ওষুধ।" in text


def test_reply_asks_for_the_plot_size_when_unknown():
    text = advisor.check(GOOD | {"treatment_id": "blast"}, TODAY).text(TODAY)
    assert "একরে আশি গ্রাম" in text and "জমিটা কত বিঘা" in text and "জমির জন্য লাগবে" not in text


@pytest.mark.parametrize("size", [{"plot_bigha": -1}, {"plot_acre": 5000}, {"plot_katha": "many"},
                                  {"plot_acre": float("nan")}])
def test_unbelievable_plot_sizes_are_refused(size):
    with pytest.raises(advisor.BadAnswer):
        advisor.check(GOOD | size, TODAY)


def test_per_acre_numbers_match_the_label_dose():
    per_ha = {"brown_spot": 500, "blast": 200, "sheath_blight": 500}  # product per hectare on the label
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
