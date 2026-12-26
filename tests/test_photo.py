"""Leaf photos. Offline with a mocked Gemini, plus one live check that needs the Gemini key."""
import asyncio
import os
import subprocess
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.app import bot
from src.server import advisor, photo, state
from test_bot import tap

USER, DAY = 1, date(2026, 9, 10)
CAPTION = "আমার নদীর ধারের জমির পাতা"
LOOK = {"crop": "paddy", "symptoms": "Small brown spots.", "likely_issue_id": "brown_spot", "confidence": "high",
        "need_better_photo": False}
ADVICE = {"advice": "আজই ব্যবস্থা নিন।", "next_step": "জমিতে স্প্রে করুন", "when": "2026-09-10",
          "diagnosis_id": "brown_spot", "confidence": "high", "last_spray_date": "", "harvest_date": "", "plot_acre": 0, "plot_bigha": 2,
          "plot_katha": 0, "changed": "none", "old_fact": ""}


def picture(source="testsrc=size=2000x1000", kind="mjpeg") -> bytes:
    return subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", source, "-frames:v", "1",
                           "-c:v", kind, "-f", "image2pipe", "pipe:1"], capture_output=True, check=True).stdout


@pytest.fixture
def world(monkeypatch, tmp_path):
    """Everything outside the bot is fake. world.look and world.advice are what Gemini returns."""
    monkeypatch.setattr(state, "PATH", tmp_path / "state.sqlite3")
    bot.turn.clear()
    bot.to_confirm.clear()
    w = SimpleNamespace(saved=[], asked=[], look=dict(LOOK), second_look={}, advice=dict(ADVICE),
                        offline=False)

    async def gemini(model, thinking, seconds, system, user, schema):
        is_photo = schema is photo.SCHEMA
        second = is_photo and sum(a.photo for a in w.asked) % 2 == 1
        w.asked.append(SimpleNamespace(photo=is_photo, system=system, user=user))
        if w.offline:
            raise advisor.GeminiOffline("ConnectError")
        if w.second_look is None and second:
            raise advisor.AdvisorError("HTTP 503")
        return w.look | (w.second_look if second else {}) if is_photo else w.advice
    monkeypatch.setattr(advisor, "_gemini", gemini)
    monkeypatch.setattr(bot.memory, "recall", lambda u, cue: "MEMORY NOTES\n- [2026-09-05] আমার নদীর ধারের দুই বিঘা জমিতে ধান।")
    monkeypatch.setattr(bot.memory, "said_about", lambda *_: [])
    monkeypatch.setattr(bot.memory, "remember", lambda u, words, day: w.saved.append((words, day)))
    monkeypatch.setattr(bot.speech, "speak", AsyncMock(return_value=b"OggS"))
    state.set_today(USER, DAY)
    state.set_consent(USER, True)
    state.set_name(USER, "")  # asked, and not given
    return w


def send(caption=None, image=None, as_file=False, size=1000, text=None):
    file = SimpleNamespace(file_size=size, get_file=AsyncMock(return_value=SimpleNamespace(
        download_as_bytearray=AsyncMock(return_value=bytearray(image or picture())))))
    m = SimpleNamespace(text=text, voice=None, caption=caption, photo=() if as_file else (None, file),
                        document=file if as_file else None, reply_text=AsyncMock(), reply_voice=AsyncMock(),
                        chat=SimpleNamespace(send_action=AsyncMock()), file=file, date=datetime.now(timezone.utc))
    bot.turn.clear()  # each asyncio.run has its own event loop
    update = SimpleNamespace(message=m, effective_user=SimpleNamespace(id=USER))
    asyncio.run((bot.heard if text else bot.seen)(update, None))
    written.last = m
    return m


def spoken():
    return bot.speech.speak.await_args.args[0]


def written():
    """Everything the farmer could read: the card and the line."""
    return "\n".join(c.args[0] for c in written.last.reply_text.await_args_list)


def more():
    """What the button under the last reply says."""
    return tap(written.last)


@pytest.mark.parametrize("as_file", [False, True])
def test_high_gives_the_agronomy_json_dose_by_voice_and_one_line(world, as_file):
    m = send(CAPTION, as_file=as_file)
    assert written() == ("🏪 দোকানে দেখান: Azoxystrobin 16.7% + Tricyclazole 33.3% SC — ১৩০ মিলিলিটার\n"
                         "👉 জমিতে স্প্রে করুন — আজ, ১০ সেপ্টেম্বর")
    assert advisor.CHECK_SIGNS in spoken() and advisor.GLOVES in spoken() and "লিটার" not in spoken()
    m.reply_voice.assert_awaited_once()
    assert "১৩০ লিটার জলে ১৩০ মিলিলিটার" in (said := more()) and advisor.TREATMENTS["brown_spot"]["signs_bn"] in said
    assert "না মিললে স্প্রে নয়" in said and advisor.GLOVES[:-1] in said
    assert "MEMORY NOTES" in world.asked[0].system and CAPTION in world.asked[0].user[0]["text"]


def test_medium_asks_first_and_gives_the_dose_only_after_a_yes(world):
    world.look["confidence"] = "medium"
    send()
    assert "হতে পারে: পাতায় তিলের মতো" in spoken() and "মিললে আজই হ্যাঁ বলুন" in spoken() and "🏪" not in written() and "লিটার" not in more() and all(a.photo for a in world.asked)
    send(text="হ্যাঁ, মিলছে")
    assert "last photo looked like brown_spot" in world.asked[-1].system and "🏪" in written() and "১৩০ মিলিলিটার" in more()
    send(text="ধন্যবাদ")
    assert "last photo" not in world.asked[-1].system  # the hint lasts for one message


@pytest.mark.parametrize("issue", advisor.TREATMENTS)
def test_the_signs_to_confirm_are_spoken_in_full(issue):
    voice = photo.ask_to_confirm(issue, DAY).voice(DAY)
    assert advisor.TREATMENTS[issue]["signs_bn"] in voice and "মিললে আজই হ্যাঁ বলুন" in voice


@pytest.mark.parametrize("look", [
    {"confidence": "low"}, {"likely_issue_id": "unknown"}, {"crop": "not_a_crop"}, {"crop": "other_crop"},
    {"need_better_photo": True}, {"confidence": "medium", "need_better_photo": True},
])
def test_low_unknown_or_not_a_crop_gives_no_spray_and_asks_for_a_better_photo(world, look):
    world.look |= look
    send(CAPTION)
    assert "🏪" not in written() and "দিনের আলোয় একটা পাতার কাছ থেকে" in spoken() and "লিটার" not in more()
    assert all(a.photo for a in world.asked) and not bot.to_confirm


def test_two_looks_that_name_different_diseases_give_no_spray(world):
    world.second_look = {"likely_issue_id": "blast"}
    send()
    assert "🏪" not in written() and "ছবি পাঠান" in spoken() and "লিটার" not in more() and not bot.to_confirm


def test_one_sure_look_is_not_enough_for_a_dose(world):
    world.second_look = {"confidence": "medium"}
    send()
    assert "🏪" not in written() and "লিটার" not in more() and bot.to_confirm == {USER: "brown_spot"}


def test_when_neither_look_reaches_gemini_the_farmer_is_asked_to_describe_the_leaf_or_try_again(world):
    world.offline = True
    m = send(CAPTION)
    m.reply_voice.assert_awaited_once()
    assert "মুখে বলুন" in bot.speech.speak.await_args.args[0] and "আবার ছবি পাঠান" in bot.speech.speak.await_args.args[0]
    assert [c.args[0] for c in m.reply_text.await_args_list] == [photo.cannot_look(DAY).line(DAY)]
    assert len(world.saved) == 1 and "brown" not in world.saved[0][0]  # only the record that a photo was sent


def test_advice_cannot_switch_to_another_disease(world):
    world.advice |= {"diagnosis_id": "blast", "confidence": "high"}
    send()
    assert "🏪" not in written() and "ওষুধ দেবেন না" in spoken() and more().startswith(advisor.FALLBACK_ADVICE)


def test_a_recent_spray_still_blocks_the_dose(world):
    world.advice["last_spray_date"] = "2026-09-08"
    send()
    assert "🏪" not in written() and "লিটার" not in more()


def test_a_photo_with_a_storm_warning_gets_the_storm_plan_and_no_spray(world):
    world.advice = {"storm": "coming", "plots": [], "steps": {}}
    send("ঝড় আসছে, পাতায় দাগ")
    assert "৪৮ ঘণ্টা" in spoken() and "🏪" not in written() and not any(a.photo for a in world.asked)
    assert "৪৮ ঘণ্টা" in (said := more()) and "লিটার" not in said


def test_only_the_caption_and_the_fact_are_saved(world):
    send(CAPTION)
    send()
    assert world.saved == [(f"farmer sent a photo of নদীর ধারের জমি\n{CAPTION}", DAY),
                           ("farmer sent a photo of their plot", DAY)]


def test_no_consent_means_the_photo_is_not_even_downloaded(world):
    state.set_consent(USER, False)
    m = send(CAPTION)
    m.reply_text.assert_awaited_once_with(bot.ASK_CONSENT)
    m.file.get_file.assert_not_awaited()
    assert world.asked == [] and world.saved == []


def test_big_or_unreadable_files_are_refused(world):
    big = send(size=photo.MAX_BYTES + 1)
    big.reply_text.assert_awaited_once_with(bot.PHOTO_TOO_BIG)
    big.file.get_file.assert_not_awaited()
    for junk in (b"#EXTM3U\nhttp://example.com/x", b"\xff\xd8\xff broken"):
        send(image=junk).reply_text.assert_awaited_once_with(bot.PHOTO_UNREADABLE)
    assert world.asked == [] and world.saved == []


def test_forget_also_drops_a_pending_photo_hint(world, monkeypatch):
    monkeypatch.setattr(bot.memory, "forget", lambda u: None)
    bot.to_confirm[USER] = "blast"
    query = SimpleNamespace(data="forget:yes", message=None, answer=AsyncMock(), edit_message_text=AsyncMock())
    asyncio.run(bot.pressed(SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=USER)), None))
    assert not bot.to_confirm


@pytest.mark.parametrize("source, kind, size", [
    ("testsrc=size=2000x1000", "mjpeg", b"1280x640"), ("testsrc=size=1000x3000", "png", b"427x1280"),
    ("testsrc=size=400x300", "png", b"400x300"),
])
def test_photos_are_shrunk_to_a_small_jpeg(source, kind, size):
    jpeg = asyncio.run(photo.shrink(picture(source, kind)))
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x",
                            "-i", "pipe:0"], input=jpeg, capture_output=True, check=True).stdout
    assert jpeg[:3] == b"\xff\xd8\xff" and probe.strip() == size


@pytest.mark.live
def test_live_a_picture_that_is_not_a_crop_gets_no_diagnosis():
    if not os.environ.get("GEMINI_API_KEY"):
        pytest.skip("GEMINI_API_KEY is not set")
    jpeg = asyncio.run(photo.shrink(picture()))
    seen = asyncio.run(photo.look(jpeg, "ধানের পাতায় দাগ", "Nothing is known about this user yet.", DAY))
    assert seen is not None, "every Gemini attempt failed"
    assert seen.issue is None
