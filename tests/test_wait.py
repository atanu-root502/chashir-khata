"""Offline: the wait message is deleted once the reply, or the error message, is out. A failed delete harms nothing."""
import asyncio
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import telegram
from geniffy import GeniffyError
from telegram.error import BadRequest, TimedOut

from src.app import bot
from src.server import advisor, state, storm
from test_bot import DAY, NETWORK, USER, WAIT, fresh_locks, understood, world  # noqa: F401
from test_guard import RAW as SPRAY, REFUSED, told
from test_guard import real as real_advise
from test_storm import NEWS, NOTES, RAW as STORM
from test_village import WORKER, two_villages  # noqa: F401

CHAT = 555


class Phone:
    """Telegram as the farmer sees it. The first reply is lost, so every flow has to ask for patience."""

    def __init__(self, lost=1, delete=None, wait_takes=0.0, lose=lambda text: False, **fields):
        self.log, self.lost, self.wait_takes, self.lose = [], lost, wait_takes, lose
        self.bot = SimpleNamespace(delete_message=AsyncMock(side_effect=delete or self._deleted), send_message=AsyncMock(), send_voice=AsyncMock())
        self.message = SimpleNamespace(**{"text": None, "voice": None, "caption": None, "photo": (), "document": None} | fields,
                                       date=datetime.now(timezone.utc), chat=SimpleNamespace(send_action=AsyncMock()),
                                       reply_text=self._text, reply_voice=self._voice)

    def _deliver(self, what):
        if what != WAIT and (self.lost or self.lose(what)):
            self.lost = max(0, self.lost - 1)
            raise TimedOut()
        self.log.append(what)
        sent = telegram.Message(len(self.log), datetime.now(timezone.utc), telegram.Chat(CHAT, "private"))
        sent.set_bot(self.bot)
        return sent

    async def _text(self, text, **_):
        if text == WAIT:
            await asyncio.sleep(self.wait_takes)
        return self._deliver(text)

    async def _voice(self, _):
        return self._deliver("voice")

    async def _edit(self, text):
        return self._deliver(text)

    async def _deleted(self, chat_id, message_id, **_):
        assert chat_id == CHAT
        self.log.append(("deleted", self.log[message_id - 1]))

    def run(self, handler, user=USER, args=(), data=None):
        query = SimpleNamespace(data=data, message=self.message, answer=AsyncMock(), edit_message_text=self._edit)
        asyncio.run(handler(SimpleNamespace(message=self.message, callback_query=query, effective_user=SimpleNamespace(id=user)),
                            SimpleNamespace(args=list(args), bot=self.bot)))
        return self.log


def tidy(log):
    """One wait message, and it alone is deleted, as the very last thing the farmer sees."""
    assert log.count(WAIT) == 1 and log[-1] == ("deleted", WAIT) and sum(isinstance(x, tuple) for x in log) == 1
    return log[:-1]


def recording():
    file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"data")))
    return SimpleNamespace(duration=5, file_size=1000, get_file=AsyncMock(return_value=file))


@pytest.fixture
def farmer(world, understood, monkeypatch):  # noqa: F811
    state.set_consent(USER, True)
    state.set_name(USER, "")
    monkeypatch.setattr(bot.memory, "context", lambda u: "notes")
    monkeypatch.setattr(bot.advisor, "in_bengali", AsyncMock(return_value=advisor.Diary(["ধান আছে।"], "ধান আছে।")))
    return world


def gemini(monkeypatch, raw):
    async def reply(*_):
        return raw
    monkeypatch.setattr(advisor, "_gemini", reply)


# ---- Every flow ----

@pytest.mark.parametrize("fields", [{"text": "পাতায় দাগ"}, {"voice": recording()}, {"photo": (recording(),)}], ids=["text", "voice", "photo"])
def test_after_an_answer(farmer, fields):
    phone = Phone(**fields)
    assert tidy(phone.run(bot.seen if "photo" in fields else bot.heard))[:2] == [WAIT, "voice"]
    assert phone.log[2].startswith("👉") and farmer.calls[-1][0] == "remember"


def test_after_a_storm_plan(farmer, monkeypatch):
    gemini(monkeypatch, STORM)
    monkeypatch.setattr(bot.memory, "recall", lambda *_: NOTES)
    monkeypatch.setattr(bot.memory, "farmer_words", lambda *_: None)
    assert storm.STEPS["drain"]["do_bn"].rstrip("।") in tidy(Phone(text=NEWS).run(bot.heard))[-1]


def test_after_a_refused_spray(farmer, monkeypatch):
    gemini(monkeypatch, SPRAY)
    monkeypatch.setattr(bot.advisor, "advise", real_advise)
    monkeypatch.setattr(bot.memory, "said_about", lambda *_: [told()])
    state.set_today(USER, told().day)
    state.add_plots(USER, [{"name": "নদীর ধারের জমি", "size": 1, "unit": "bigha", "crop": "ধান"}])
    tidy(Phone(text="নদীর ধারের জমিতে আজ স্প্রে করব?").run(bot.heard))
    assert REFUSED in bot.speech.speak.await_args.args[0]


@pytest.mark.parametrize("handler", [bot.show_memory, bot.start, bot.ask_forget, bot.show_profile, bot.toggle_lite, bot.join_village,
                                     bot.show_mandi, bot.set_date], ids=lambda h: h.__name__)
def test_after_a_command(farmer, handler):
    assert len(tidy(Phone().run(handler))) >= 2


def test_after_the_details_button_and_the_yes_no_buttons(farmer):
    Phone(lost=0, text="পাতায় দাগ").run(bot.heard)
    assert tidy(Phone().run(bot.tell_more, data=f"more:{next(iter(bot.kept))}")) == [WAIT, "voice"]
    for data in ("forget:no", "consent:yes", "forget:yes"):
        assert len(tidy(Phone().run(bot.pressed, data=data))) == 2


@pytest.mark.parametrize("handler, args", [(bot.show_village, ()), (bot.send_alert, ("cyclone", "ঝড়", "আসছে")), (bot.send_alert, ("mandi",))],
                         ids=["village", "cyclone", "mandi"])
def test_after_the_village_view_and_alerts(two_villages, handler, args):  # noqa: F811
    phone = Phone()
    tidy(phone.run(handler, WORKER, args))
    if args:  # the farmers did not ask for anything, so they are never told to wait
        assert phone.bot.send_message.await_count >= 2 and WAIT not in str(phone.bot.send_message.await_args_list)


# ---- Errors and fallbacks ----

def test_after_an_error_message(farmer, monkeypatch):
    lost = recording()
    lost.get_file.side_effect = TimedOut()
    assert tidy(Phone(lost=0, voice=lost).run(bot.heard)) == [WAIT, NETWORK]
    assert tidy(Phone(lose=lambda t: t != NETWORK).run(bot.show_profile)) == [WAIT, NETWORK]  # no "async with" there
    assert tidy(Phone(lose=lambda t: t != NETWORK).run(bot.pressed, data="forget:no")) == [WAIT, NETWORK]
    monkeypatch.setattr(bot.advisor, "advise", AsyncMock(side_effect=advisor.GeminiOffline("ConnectError")))
    assert tidy(Phone(text="পাতায় দাগ").run(bot.heard)) == [WAIT, "voice", advisor.fallback(DAY).line(DAY)]  # the safe reply


def test_after_the_text_that_replaces_a_failed_voice_note(farmer):
    assert tidy(Phone(text="পাতায় দাগ", lose=lambda t: t == "voice").run(bot.heard)) == [WAIT, farmer.answer.text(DAY)]


def test_when_the_wait_message_belongs_to_the_not_saved_warning(farmer, monkeypatch):
    def down(*_):
        raise GeniffyError("down")
    monkeypatch.setattr(bot.memory, "remember", down)
    phone = Phone(lost=0, text="পাতায় দাগ", lose=lambda t: t == bot.NOT_SAVED and WAIT not in phone.log)
    assert tidy(phone.run(bot.heard))[-2:] == [WAIT, bot.NOT_SAVED]


# ---- Timing ----

def test_a_wait_message_still_on_its_way_when_the_answer_is_ready_is_deleted_too(farmer, monkeypatch):
    async def advise(*_, **__):
        await asyncio.sleep(0.05)
        return farmer.answer
    monkeypatch.setattr(bot, "SLOW", 0.01)
    monkeypatch.setattr(bot.advisor, "advise", advise)
    log = Phone(lost=0, text="পাতায় দাগ", wait_takes=0.3).run(bot.heard)
    assert log.index("voice") < log.index(WAIT)  # the case this test is about
    tidy(log)


def test_a_slow_delete_does_not_hold_up_saving(farmer):
    saved_meanwhile = []

    async def slow(**_):
        end = time.monotonic() + 2
        while not (done := farmer.calls[-1][0] == "remember") and time.monotonic() < end:
            await asyncio.sleep(0.01)
        saved_meanwhile.append(done)
    Phone(text="পাতায় দাগ", delete=slow).run(bot.heard)
    assert saved_meanwhile == [True]


def test_a_slow_save_does_not_hold_up_deleting(farmer, monkeypatch):
    phone, gone = Phone(text="পাতায় দাগ"), []

    def slow(*_):  # runs in its own thread
        end = time.monotonic() + 2
        while ("deleted", WAIT) not in phone.log and time.monotonic() < end:
            time.sleep(0.01)
        gone.append(("deleted", WAIT) in phone.log)
    monkeypatch.setattr(bot.memory, "remember", slow)
    tidy(phone.run(bot.heard))
    assert gone == [True]


# ---- When there is nothing to delete, or it fails ----

@pytest.mark.parametrize("error", [TimedOut(), BadRequest("Message can't be deleted for everyone")])
def test_a_failed_delete_is_logged_and_nothing_else_changes(farmer, caplog, error):
    phone = Phone(text="পাতায় দাগ", delete=error)
    assert phone.run(bot.heard) == [WAIT, "voice", farmer.answer.line(DAY)]
    assert farmer.calls[-1][0] == "remember" and phone.bot.delete_message.await_count == 1
    assert [r.levelname for r in caplog.records if "could not delete the wait message" in r.message] == ["WARNING"]
    phone = Phone(delete=error)
    assert len(phone.run(bot.pressed, data="forget:no")) == len(Phone(delete=error).run(bot.show_profile)) == 2


def test_nothing_is_deleted_without_a_wait_message(farmer, monkeypatch):
    phone = Phone(lost=0, text="পাতায় দাগ")
    assert phone.run(bot.heard) == ["voice", farmer.answer.line(DAY)]
    phone.bot.delete_message.assert_not_awaited()
    phone = Phone(text="পাতায় দাগ")
    monkeypatch.setattr(bot.Exchange, "_send_wait", AsyncMock(return_value=None))  # it could not be sent
    assert phone.run(bot.heard) == ["voice", farmer.answer.line(DAY)]
    phone.bot.delete_message.assert_not_awaited()
