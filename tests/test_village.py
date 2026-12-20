"""Offline: villages. Above all, what a worker must never see, read or message."""
import asyncio
import json
import re
import sqlite3
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from geniffy import GeniffyError
from telegram.error import Forbidden, TimedOut

from src.app import bot
from src.server import advisor, guardrails, mandi, state, storm, village
from src.memory.memory import Said
from test_bot import message, texts, fresh_locks  # noqa: F401

DAY = date(2026, 9, 20)
WORKER, OTHER_WORKER = 900, 901
RIVER, ROAD = "নদীর ধারের জমি", "রাস্তার পাশের জমি"
NAMES = {1: "বর্ষা বিশ্বাস", 2: "গোপাল মণ্ডল", 3: "সুশীল বিশ্বাস", 4: "অঞ্জলি মণ্ডল", 5: "রহিমা মণ্ডল"}


def said(words, day=date(2026, 9, 10), fact="", source=""):
    return Said(day, words, fact, None, source)


SPACES = {
    1: [said("আমার রাস্তার পাশের জমিতে ধান।"), said("নদীর ধারের জমিতে স্বর্ণ ধান।"), said("গত বছর আইলায় নদীর ধারের জমি ডুবে গিয়েছিল")],
    2: [said("আমার রাস্তার পাশের জমিতে আলু।"), said("আজ রাস্তার পাশের জমিতে প্রপিকোনাজোল স্প্রে করেছি।")],
    3: [said("গোপন তিন: নদীর ধারের জমি ডুবে গিয়েছিল")], 4: [said("গোপন চার: নদীর ধারের জমি ডুবে গিয়েছিল")],
    5: [said("গোপন পাঁচ: নদীর ধারের জমি ডুবে গিয়েছিল")],
}


@pytest.fixture
def two_villages(monkeypatch):
    """Village A has farmers 1 and 2 (sharing) and 3 (not sharing). Village B has 4 (sharing). 5 is in no village."""
    w = SimpleNamespace(read=[], a=state.add_tenant("ক গ্রাম", "AAA"), b=state.add_tenant("খ গ্রাম", "BBB"), sent=AsyncMock(), voice=AsyncMock())
    for farmer, (tenant, share) in {1: (w.a, True), 2: (w.a, True), 3: (w.a, False), 4: (w.b, True), 5: (None, False)}.items():
        state.set_consent(farmer, True)
        state.set_name(farmer, NAMES[farmer])
        state.add_plots(farmer, [{"name": n, "size": 1, "unit": "bigha", "crop": ""} for n in (ROAD, RIVER)])
        if tenant:
            state.join(farmer, tenant)
            assert state.set_share(farmer, tenant, share)
    assert state.sync_workers(f"{WORKER}:AAA, {OTHER_WORKER}:bbb") == []
    for worker in (WORKER, OTHER_WORKER):
        state.set_today(worker, DAY)
    monkeypatch.setattr(bot.memory, "everything_said", lambda u: w.read.append(u) or SPACES[u])
    monkeypatch.setattr(bot.memory, "recall", lambda u, cue: w.read.append(u) or "")
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(return_value=b"OggS"))
    monkeypatch.setattr(bot, "RETRY_WAIT", 0)
    w.bot = SimpleNamespace(send_message=w.sent, send_voice=w.voice)
    return w


def run(w, handler, user=WORKER, args=()):
    m = message()
    asyncio.run(handler(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=user)),
                        SimpleNamespace(args=list(args), bot=getattr(w, "bot", None))))
    return "\n\n".join(texts(m))


def told(w):
    return {c.args[0]: c.args[1] for c in w.sent.await_args_list}


def heard(farmer):
    """The last reply to this farmer in all its forms: spoken, line, more (behind the button) and full (for /lite)."""
    return [k.reply for k in bot.kept.values() if k.user == farmer][-1]


def press(data, user):
    query = SimpleNamespace(data=data, message=message(), answer=AsyncMock(), edit_message_text=AsyncMock())
    asyncio.run(bot.pressed(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=user)), None))
    return query.edit_message_text.await_args.args[0]


# ---- Isolation ----

def hidden(text, *farmers):
    return not any(NAMES[f] in text or "গোপন" in text for f in farmers)


def test_a_worker_sees_only_sharing_farmers_of_their_own_village(two_villages):
    text = run(two_villages, bot.show_village)
    assert NAMES[1] in text and NAMES[2] in text and "ক গ্রাম" in text and "খ গ্রাম" not in text and hidden(text, 3, 4, 5)
    assert set(two_villages.read) == {1, 2}  # the others' spaces were not even opened
    two_villages.read.clear()
    text = run(two_villages, bot.show_village, OTHER_WORKER)
    assert NAMES[4] in text and NAMES[1] not in text and set(two_villages.read) == {4}


@pytest.mark.parametrize("args", [("cyclone", "কাল", "ঝড়", "আসছে"), ("mandi",)])
def test_an_alert_reaches_only_sharing_farmers_of_the_workers_village(two_villages, args):
    run(two_villages, bot.send_alert, args=args)
    assert set(told(two_villages)) == {1, 2} and set(two_villages.read) == {1, 2}
    assert {c.args[0] for c in two_villages.voice.await_args_list} == {1, 2}


def test_spaces_are_read_one_by_one_and_never_mixed(two_villages):
    text = run(two_villages, bot.show_village)
    assert two_villages.read == [1, 1, 2, 2]
    blocks = {name: next(b for b in text.split("\n\n") if f"👤 {name}" in b) for name in (NAMES[1], NAMES[2])}
    assert "আইলায়" in blocks[NAMES[1]] and "আইলায়" not in blocks[NAMES[2]]
    assert "প্রপিকোনাজোল" in blocks[NAMES[2]] and "প্রপিকোনাজোল" not in blocks[NAMES[1]]
    run(two_villages, bot.send_alert, args=["cyclone", "ঝড়", "আসছে"])
    assert RIVER in told(two_villages)[1] and RIVER not in told(two_villages)[2]
    assert "আইলায়" in heard(1).more and "আইলায়" not in heard(2).more + heard(2).full


@pytest.mark.parametrize("handler, args", [(bot.show_village, []), (bot.send_alert, ["cyclone", "ঝড়", "আসছে"]), (bot.send_alert, ["mandi"])])
def test_someone_who_is_not_a_worker_gets_nothing(two_villages, handler, args):
    for user in (1, 5, 12345):
        assert run(two_villages, handler, user, args) == bot.WORKERS_ONLY.format(user)
    assert two_villages.read == [] and told(two_villages) == {}


def test_access_ends_when_the_worker_is_taken_off_the_list(two_villages):
    state.sync_workers(f"{OTHER_WORKER}:BBB")
    assert state.shared_farmers(WORKER) == [] and run(two_villages, bot.show_village) == bot.WORKERS_ONLY.format(WORKER)


@pytest.mark.parametrize("change", [lambda a: state.set_share(1, a, False), lambda a: state.set_consent(1, False), lambda a: state.clear(1),
                                    lambda a: state.join(1, a + 1)])
def test_a_farmer_can_withdraw_at_any_moment(two_villages, change):
    change(two_villages.a)
    assert not state.may_see(WORKER, 1) and not state.may_see(OTHER_WORKER, 1)
    assert NAMES[1] not in run(two_villages, bot.show_village) and 1 not in two_villages.read


def test_both_consents_are_needed_each_on_its_own(two_villages):
    with sqlite3.connect(state.PATH) as db:
        db.execute("UPDATE farmers SET consent=0 WHERE telegram_id=1")  # sharing is still yes
    assert state.profile(1)["share_with_worker"] == 1 and not state.may_see(WORKER, 1)
    state.set_consent(2, False)
    state.set_consent(2, True)  # agreeing to the diary again does not bring sharing back
    assert not state.may_see(WORKER, 2)


@pytest.mark.parametrize("handler, args", [(bot.show_village, []), (bot.send_alert, ["cyclone", "ঝড়", "আসছে"])])
def test_a_no_while_the_others_are_being_read_still_counts(two_villages, monkeypatch, handler, args):
    def read(user):
        two_villages.read.append(user)
        state.set_share(1, two_villages.a, False)  # farmer 1 says no while being read
        state.set_share(2, two_villages.a, False)  # farmer 2 says no before being read
        return SPACES[user]
    monkeypatch.setattr(bot.memory, "everything_said", read)
    text = run(two_villages, handler, args=args)
    assert NAMES[1] not in text and NAMES[2] not in text and told(two_villages) == {} and 2 not in two_villages.read


def test_all_access_goes_through_one_query():
    from pathlib import Path
    code = Path(bot.__file__).read_text("utf-8")
    assert code.count("memory.everything_said") == 1 and code.count("state.shared_farmers(") == 1
    assert not any(re.search(r"\bstate\b", line) for line in Path(village.__file__).read_text("utf-8").splitlines() if line.startswith(("import", "from")))


# ---- Joining and the separate consent ----

def test_joining_never_shares_by_itself(two_villages):
    assert "খ গ্রাম" in run(two_villages, bot.join_village, 5, ["bbb"])  # codes work in any case
    assert state.tenant_of_farmer(5)["name"] == "খ গ্রাম" and not state.may_see(OTHER_WORKER, 5)
    assert "দেখতে পারবেন" in press(f"share:yes:{two_villages.b}", 5) and state.may_see(OTHER_WORKER, 5)
    assert "ভাগ করা: হ্যাঁ" in run(two_villages, bot.show_profile, 5)
    assert press(f"share:no:{two_villages.b}", 5) == bot.NOT_SHARED and not state.may_see(OTHER_WORKER, 5)


def test_moving_to_another_village_asks_again_and_an_old_button_does_not_count(two_villages):
    run(two_villages, bot.join_village, 1, ["BBB"])
    assert not state.may_see(OTHER_WORKER, 1) and not state.may_see(WORKER, 1)
    assert press(f"share:yes:{two_villages.a}", 1) == bot.OLD_QUESTION
    assert not state.may_see(OTHER_WORKER, 1) and not state.may_see(WORKER, 1)
    run(two_villages, bot.join_village, 2, ["AAA"])  # the same village again changes nothing
    assert state.may_see(WORKER, 2)


def test_join_needs_the_first_consent_and_a_real_code(two_villages):
    assert run(two_villages, bot.join_village, 77, ["AAA"]) == bot.ASK_CONSENT and state.profile(77) is None
    assert run(two_villages, bot.join_village, 5, ["nope"]) == bot.NO_VILLAGE and state.tenant_of_farmer(5) is None
    assert run(two_villages, bot.join_village, 5) == bot.JOIN_HOW
    assert "ভাগ করা আছে: হ্যাঁ" in run(two_villages, bot.join_village, 1)
    assert not state.set_share(77, two_villages.a, True)


def test_worker_ids_need_a_village_that_exists(two_villages):
    assert state.sync_workers("5:AAA,x:AAA,7:ZZZ,8, -3:AAA") == ["x:AAA", "7:ZZZ", "8", "-3:AAA"]  # two villages, so a bare id is unclear
    assert state.tenant_of_worker(5) and not state.tenant_of_worker(7) and not state.tenant_of_worker(8)


def test_a_bare_worker_id_is_enough_for_a_single_village():
    state.add_tenant("ক গ্রাম", "AAA")
    assert state.sync_workers("8") == [] and state.tenant_of_worker(8)["name"] == "ক গ্রাম" and state.sync_workers("") == []
    assert state.tenant_of_worker(8) is None


def test_older_tables_keep_their_farmers_and_share_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "PATH", tmp_path / "old.sqlite3")
    with sqlite3.connect(state.PATH) as old:
        old.execute("CREATE TABLE farmers (telegram_id INTEGER PRIMARY KEY, name TEXT, created_at TEXT NOT NULL, last_seen TEXT NOT NULL, "
                    "consent INTEGER NOT NULL DEFAULT 0, demo_date TEXT, plots TEXT NOT NULL DEFAULT '[]', lite INTEGER NOT NULL DEFAULT 0)")
        old.execute("INSERT INTO farmers VALUES (5, 'গোপাল মণ্ডল', 'a', 'b', 1, NULL, '[]', 1)")
    row = state.profile(5)
    assert row["name"] == "গোপাল মণ্ডল" and row["lite"] == 1 and row["share_with_worker"] == 0 and row["tenant_id"] is None


# ---- What the worker sees ----

def farmer(**extra):
    return {"telegram_id": 1, "name": "বর্ষা বিশ্বাস", "plots": [{"name": ROAD}, {"name": RIVER}], "next_due": "2026-09-17", "next_kind": "look"} | extra


def test_the_summary_has_every_part(two_villages):
    state.set_next(1, date(2026, 9, 17), "look")
    state.set_next(2, date(2026, 9, 25), "spray")
    text = run(two_villages, bot.show_village)
    assert "২ জন চাষি" in text and "বাকি পড়ে আছে: ১ জনের" in text and "ডুবেছে বা নিচু: ১ জনের" in text
    assert f"👤 {NAMES[1]} ⏰ 🌊" in text and text.index(NAMES[1]) < text.index(NAMES[2])
    assert text.index(f"🌾 {RIVER}: ধান 🌊") < text.index(f"🌾 {ROAD}: ধান")
    assert "⚠️ ১০ সেপ্টেম্বর বলেছেন: “গত বছর আইলায় নদীর ধারের জমি ডুবে গিয়েছিল”" in text
    assert "👉 পরের কাজ: ⏰ বাকি পড়ে আছে, ১৭ সেপ্টেম্বর করার কথা ছিল: ক্ষেত দেখে জানানো" in text
    assert f"🌾 {ROAD}: আলু" in text and "💊 শেষ স্প্রে: ১০ সেপ্টেম্বর, প্রপিকোনাজোল" in text and "👉 পরের কাজ: ২৫ সেপ্টেম্বর: স্প্রে করা" in text
    assert "telegram" not in text.lower() and str(WORKER) not in text


@pytest.mark.parametrize("due, late", [("2026-09-19", True), ("2026-09-20", False), (None, False)])
def test_a_step_is_overdue_only_after_its_day(due, late):
    assert village.look(farmer(next_due=due), [], "", DAY).overdue(DAY) == late


def test_the_damage_finds_its_plot_when_geniffy_cut_the_message_up():
    pieces = [said("আমার রাস্তার পাশের জমিতে ধান"), said("আমার নদীর ধারের এক বিঘা জমি", source="s1"), said("জমি নিচু, ভারী বৃষ্টিতে জল জমে", source="s1")]
    view = village.look(farmer(), pieces, "", DAY)
    assert [p.name for p in view.plots if p.risk] == [RIVER] and view.plots[0].name == RIVER
    both = [said("রাস্তার পাশের জমি আর নদীর ধারের জমি", source="s1"), said("জমি নিচু, জল জমে", source="s1")]
    view = village.look(farmer(), both, "", DAY)  # it could be either, so neither is marked, but the report is shown
    assert not view.flooded and len(view.damage) == 1


def test_only_what_the_space_says_is_shown():
    view = village.look(farmer(), [said("আমার নদীর ধারের জমিতে ধান।"), said("নদীর ধারের জমি ডুবে গেছে", date(2026, 9, 21))], "", DAY)
    assert [p.name for p in view.plots] == [RIVER] and not view.flooded  # the road plot is only in the profile, the flood is in the future
    assert village.look(farmer(), [said("নদীর ধারের জমিতে জল জমেনি, ক্ষতি হয়নি")], "", DAY).damage == []
    notes = '- The user: "[2026-09-19] নদীর ধারের জমিতে জল ঢুকেছে"'
    assert village.look(farmer(), [], notes, DAY).flooded  # not learned yet, but already said


def test_only_the_sentence_about_the_damage_is_shown():
    v = village.look(farmer(), [said("আমার মেয়ের বিয়ে সামনে। নদীর ধারের জমি ডুবে গেছে।")], "", DAY)
    text = "\n".join(village.describe("ক", [v], DAY))
    assert "“নদীর ধারের জমি ডুবে গেছে।”" in text and "বিয়ে" not in text


@pytest.mark.parametrize("words, crops", [("নদীর ধারের জমিতে ধান কেটে আলু লাগিয়েছি", "আলু"), ("এখন ধান নেই, সর্ষে লাগিয়েছি", "সরষে"), ("ধান আর পাট", "ধান, পাট"),
                                          ("পাটকাঠি দিয়ে বেড়া, ধানের জমি", "পাট, ধান"), ("দাগ হয়েছে", "")])
def test_crops_are_read_from_the_farmers_words(words, crops):
    assert village._crops(words) == crops


def test_a_space_that_cannot_be_read_does_not_stop_the_rest(two_villages, monkeypatch):
    def read(user):
        if user == 1:
            raise GeniffyError("down", request_id="req_1")
        return SPACES[user]
    monkeypatch.setattr(bot.memory, "everything_said", read)
    text = run(two_villages, bot.show_village)
    assert "পড়া গেল না" in text and "আইলায়" not in text and f"🌾 {ROAD}: আলু" in text


def test_a_large_village_comes_in_several_messages(two_villages, monkeypatch):
    for i in range(10, 40):
        state.set_consent(i, True)
        state.set_name(i, f"চাষি {advisor.bengali_number(i)}")
        state.join(i, two_villages.a)
        state.set_share(i, two_villages.a, True)
    monkeypatch.setattr(bot.memory, "everything_said", lambda u: [said("ধান " * 60 + "ক্ষেত ডুবে গেছে")])
    m = message()
    asyncio.run(bot.show_village(SimpleNamespace(message=m, effective_user=SimpleNamespace(id=WORKER)), None))
    assert len(texts(m)) > 1 and all(len(t) < guardrails.MAX_REPLY for t in texts(m)) and "\n".join(texts(m)).count("👤") == 32


def test_an_empty_village_says_so(two_villages):
    for f in (1, 2):
        state.set_share(f, two_villages.a, False)
    assert run(two_villages, bot.show_village) == bot.NOBODY_SHARES.format("ক গ্রাম")


# ---- Alerts ----

def test_the_storm_alert_starts_with_the_farmers_own_flooded_plot(two_villages):
    report = run(two_villages, bot.send_alert, args="cyclone কাল বিকেলে ঝড় আসতে পারে".split())
    text, spoken = heard(1).full, bot.speech.speak.await_args_list[0].args[0]
    assert told(two_villages)[1] == f"👉 {RIVER}: {storm.STEPS['drain']['do_bn'].rstrip('।')} — আজ, ২০ সেপ্টেম্বর"
    more = heard(1).more
    assert "গ্রামের কৃষিকর্মী বলছেন: “কাল বিকেলে ঝড় আসতে পারে”" in more and "আইলায়" in more and len(more) <= 350
    assert all(storm.STEPS[step]["do_bn"] in more for step in ("drain", "harvest", "delay"))
    assert "ক গ্রাম থেকে ঝড়ের সতর্কবার্তা: “কাল বিকেলে ঝড় আসতে পারে”" in text
    assert text.index(f"আগে {RIVER}") < text.index(ROAD) and all(s["do_bn"] in text for s in storm.BOOK["steps"])
    assert text.rstrip().split("\n\n")[-1].startswith("👉 পরের কাজ: আজ, ২০ সেপ্টেম্বর") and "আইলায়" in text
    assert spoken.startswith(f"{NAMES[1]}, ঝড়ের সতর্কতা,") and RIVER in spoken and "৪৮ ঘণ্টা" in spoken and len(spoken) <= 150
    assert ROAD in told(two_villages)[2] and report == f"✅ পাঠানো হয়েছে: {NAMES[1]}, {NAMES[2]}"


@pytest.mark.parametrize("plot", [RIVER, "ক" * 40, ""])
def test_the_48_hour_warning_is_always_heard(plot):
    view = village.View(1, "বর্ষা বিশ্বাস", [storm.Plot(plot, None, None)] if plot else [])
    heard = guardrails.voice(village.storm_alert(view, "ক গ্রাম", "ঝড়", DAY).voice(DAY), view.name)
    assert storm.STEPS["delay"]["say_bn"] in heard and "সতর্কতা" in heard and heard.startswith(view.name) and len(heard) <= 150


@pytest.mark.parametrize("text", ["আজ প্রপিকোনাজোল দিন", "এন্ডোসালফান দিন", "“এন্ডোসালফান” দিন", "দুই মিলি দিন", "storm is coming", "ঝড় " * 80, "তোরা হারামজাদা", "\u200b"])
def test_a_worker_cannot_send_chemicals_doses_abuse_or_english(two_villages, text):
    assert run(two_villages, bot.send_alert, args=["cyclone", *text.split()]) in (guardrails.ALERT_REFUSED, bot.ALERT_HOW)
    assert told(two_villages) == {} and two_villages.read == []


def test_private_numbers_in_an_alert_are_removed():
    assert guardrails.worker_text("ঝড় আসছে, ফোন ৯৮৩০০ ১২৩৪৫") == "ঝড় আসছে, ফোন [ফোন নম্বর]"


@pytest.mark.parametrize("args", [[], ["cyclone"], ["flood", "ক"]])
def test_an_unclear_alert_explains_itself(two_villages, args):
    assert run(two_villages, bot.send_alert, args=args) == bot.ALERT_HOW


def test_no_spray_is_advised_for_two_days_after_a_storm_alert(two_villages, monkeypatch):
    run(two_villages, bot.send_alert, args=["cyclone", "ঝড়", "আসছে"])
    monkeypatch.setattr(bot.memory, "said_about", lambda *_: [])
    spray = advisor.Answer("ক", "ক্ষেতে স্প্রে করুন", DAY, advisor.TREATMENTS["blast"])
    for days, allowed in ((0, False), (2, False), (3, True)):
        day = DAY + timedelta(days=days)
        answer = asyncio.run(bot._guarded(bot.Exchange(None), 1, "দাগ", "", spray, day))
        assert bool(answer.treatment) == allowed and (bot.STORM_HOLD in answer.text(day)) != allowed
    assert asyncio.run(bot._guarded(bot.Exchange(None), 3, "দাগ", "", spray, DAY)).treatment  # farmer 3 got no alert


def test_made_up_farmers_are_never_messaged_and_the_worker_sees_a_sample(two_villages):
    state.set_consent(-5, True)
    state.set_name(-5, "মায়া মণ্ডল")
    state.add_plots(-5, [{"name": n, "size": 1, "unit": "bigha", "crop": ""} for n in (ROAD, RIVER)])
    state.join(-5, two_villages.a)
    state.set_share(-5, two_villages.a, True)
    SPACES[-5] = SPACES[1]
    text = run(two_villages, bot.send_alert, args=["cyclone", "ঝড়", "আসছে"])
    del SPACES[-5]
    assert -5 not in told(two_villages) and "🧪 বানানো চাষি, তাই পাঠানো হয়নি: মায়া মণ্ডল" in text and "🧪 মায়া মণ্ডল পেতেন:" in text
    assert "🔊 মায়া মণ্ডল, ঝড়ের সতর্কতা" in text and f"👉 {RIVER}" in text and "আইলায়" in text
    assert bot.speech.speak.await_count == 2  # no speech is made for nobody


def test_alerts_respect_lite_and_survive_a_blocked_bot_or_bad_network(two_villages):
    state.set_lite(1, True)
    two_villages.sent.side_effect = lambda who, text, **_: (_ for _ in ()).throw(Forbidden("blocked")) if who == 2 else None
    report = run(two_villages, bot.send_alert, args=["cyclone", "ঝড়", "আসছে"])
    assert [c.args[0] for c in two_villages.voice.await_args_list] == [2]
    assert f"✅ পাঠানো হয়েছে: {NAMES[1]}" in report and f"⚠️ পাঠানো গেল না: {NAMES[2]}" in report
    assert state.profile(1)["storm_alert"] and not state.profile(2)["storm_alert"]
    two_villages.sent.side_effect = TimedOut()
    assert "✅" not in run(two_villages, bot.send_alert, args=["cyclone", "ঝড়", "আসছে"])
    assert not any(bot.PLEASE_WAIT in str(c) or bot.NETWORK_PROBLEM in str(c) for c in two_villages.sent.await_args_list)


# ---- Mandi prices ----

def test_every_price_text_says_it_is_a_sample(two_villages):
    assert mandi.BOOK["simulated"] is True and "SIMULATED" in mandi.BOOK["note"]
    assert len(mandi.BOOK["mandis"]) == 3 and set(mandi.CROPS) == {"paddy", "mustard", "potato"} and len(mandi.prices()) == 9
    assert mandi.SAMPLE in run(two_villages, bot.show_mandi, 1) and run(two_villages, bot.show_mandi, 77) == bot.ASK_CONSENT
    assert mandi.SAMPLE in run(two_villages, bot.show_mandi, WORKER)
    run(two_villages, bot.send_alert, args=["mandi"])
    assert len(told(two_villages)) == 2 and all("নমুনা দাম, আসল নয়" in text for text in told(two_villages).values())
    assert all(mandi.SPOKEN_SAMPLE in heard(f).more and mandi.SAMPLE in heard(f).full for f in (1, 2))
    assert all("নমুনা দাম, আসল নয়" in c.args[0] and len(c.args[0]) <= 150 for c in bot.speech.speak.await_args_list)


def prices(monkeypatch, previous, now):
    monkeypatch.setitem(mandi.BOOK, "mandis", [{"name_bn": "ক্যানিং", "prices": {"paddy": {"previous": previous, "now": now}}}])


@pytest.mark.parametrize("now, moved", [(1050, 0), (1051, 1), (950, 0), (949, 1), (1000, 0)])
def test_only_moves_of_more_than_5_percent_count(monkeypatch, now, moved):
    prices(monkeypatch, 1000, now)
    assert len(mandi.big_moves()) == moved


def test_a_mandi_alert_is_only_about_the_farmers_own_crop(two_villages, monkeypatch):
    run(two_villages, bot.send_alert, args=["mandi"])
    for farmer, own, other in ((1, "ধান, ক্যানিং", "আলু"), (2, "আলু, বর্ধমান", "ধান")):
        for form in (heard(farmer).more, heard(farmer).full):
            assert own in form and other not in form
    two_villages.sent.reset_mock()
    prices(monkeypatch, 1000, 1010)
    assert run(two_villages, bot.send_alert, args=["mandi"]) == bot.NO_BIG_MOVE and told(two_villages) == {}


# ---- The next step that is due, and the seeded village ----

def test_each_answer_notes_when_the_next_step_is_due_but_not_its_wording(two_villages):
    for answer, kind in ((advisor.Answer("ক", "গোপন কথা", DAY), "look"), (advisor.Answer("ক", "খ", DAY, advisor.TREATMENTS["blast"]), "spray"),
                         (storm.plan([], None, DAY), "storm")):
        bot.memory.remember, keep = lambda *_: None, bot.memory.remember
        try:
            asyncio.run(bot._save(bot.Exchange(None), 5, "ক", answer, DAY))
        finally:
            bot.memory.remember = keep
        row = state.profile(5)
        assert (row["next_due"], row["next_kind"]) == (DAY.isoformat(), kind) and "গোপন" not in json.dumps(row, ensure_ascii=False)


def test_the_seed_writes_each_farmer_to_their_own_space_and_only_touches_made_up_ones(monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("seed_demo", Path(bot.__file__).parents[2] / "scripts" / "seed_demo.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    spaces, erased = {}, []
    monkeypatch.setattr(script.memory, "remember", lambda u, w, d: spaces.setdefault(u, []).append(said(w, d)) or SimpleNamespace(id="s"))
    monkeypatch.setattr(script.memory, "forget", erased.append)
    monkeypatch.setattr(script.memory, "space_for", lambda _: SimpleNamespace(sources=SimpleNamespace(wait=lambda _: None)))
    state.set_consent(5, True)
    script.seed()
    script.seed()  # again, without doubling anything
    state.sync_workers("900:gosaba")
    farmers = state.shared_farmers(900)
    assert len(farmers) == 3 and all(state.is_synthetic(f["telegram_id"]) for f in farmers) and set(erased) == {-1001, -1002, -1003}
    farmers.sort(key=lambda f: -f["telegram_id"])
    views = [village.look(f, spaces[f["telegram_id"]], "", DAY) for f in farmers]
    assert [v.flooded for v in views] == [True, False, True] and [v.overdue(DAY) for v in views] == [False, True, True]
    assert views[1].spray.day == date(2026, 9, 8) and all(len(v.plots) == len(f["plots"]) for v, f in zip(views, farmers))
    assert all(v.crops[p.name] for v in views for p in v.plots)
    script.remove()
    assert state.shared_farmers(900) == [] and state.has_consent(5)
    with pytest.raises(AssertionError):
        script.remove([{"id": 5}])
