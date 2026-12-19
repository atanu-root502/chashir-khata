"""Offline: the rules every answer must pass, whatever Gemini writes."""
import asyncio
from datetime import date

import pytest

import advisor

TODAY = date(2026, 12, 11)
GOOD = {"advice": "আপনার গ্রামের ক্ষেতে দাগ কমছে, মিলিয়ে দেখুন।", "next_step": "ক্ষেত আবার দেখুন",
        "when": "2026-12-14", "treatment_id": "none", "last_spray_date": "", "harvest_date": "",
        "changed": "none", "old_fact": ""}
ANY = next(iter(advisor.TREATMENTS))


def test_good_answer_ends_with_one_dated_step():
    answer = advisor.check(GOOD, TODAY)
    assert answer.spoken(TODAY).endswith("পরের কাজ: ১৪ ডিসেম্বর, ক্ষেত আবার দেখুন।")
    assert answer.line(TODAY) == "👉 ক্ষেত আবার দেখুন — ১৪ ডিসেম্বর"


@pytest.mark.parametrize("change", [
    {"advice": "লিটারে ২ মিলি ওষুধ দিন।"}, {"advice": "দুই গ্রাম গুলে দিন।"}, {"next_step": "৫ কেজি ইউরিয়া দিন"},
    {"advice": "প্রপিকোনাজল দিন।"}, {"advice": "ক্ষেতে Tricyclazole দিন।"}, {"advice": "Spray now."},
    {"advice": ""}, {"next_step": ""}, {"when": "soon"}, {"when": "2026-12-10"}, {"when": "2027-12-10"},
    {"treatment_id": "made_up"},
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


def test_dose_comes_word_for_word_from_agronomy_json():
    answer = advisor.check(GOOD | {"treatment_id": ANY}, TODAY)
    spoken = answer.spoken(TODAY)
    assert advisor.TREATMENTS[ANY]["spoken_bn"] in spoken and advisor.TREATMENTS[ANY]["safety_bn"] in spoken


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
    spoken = advisor.check(GOOD | {"treatment_id": "blast", "plot_bigha": 2, "plot_katha": 0}, TODAY).spoken(TODAY)
    assert "একরে আশি গ্রাম" in spoken
    assert "আপনার ২ বিঘা জমির জন্য লাগবে প্রায় ১৩০ লিটার জল আর ৫২ গ্রাম ওষুধ।" in spoken


def test_reply_asks_for_the_plot_size_when_unknown():
    spoken = advisor.check(GOOD | {"treatment_id": "blast"}, TODAY).spoken(TODAY)
    assert "একরে আশি গ্রাম" in spoken and "জমিটা কত বিঘা" in spoken and "জমির জন্য লাগবে" not in spoken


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
