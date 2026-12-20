"""Chashir Khata (চাষির খাতা): a Telegram farm diary that listens, remembers and answers in Bengali."""
import asyncio
import logging
import os
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
from geniffy import GeniffyError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import advisor
import guard
import guardrails
import memory
import photo
import speech
import state
import storm

log = logging.getLogger("bot")
KEYS = ("GENIFFY_API_KEY", "TELEGRAM_BOT_TOKEN", "SARVAM_API_KEY", "GEMINI_API_KEY")
turn = defaultdict(asyncio.Lock)  # one thing at a time per farmer, so /forget can't race a save
to_confirm: dict[int, str] = {}  # farmer -> agronomy.json id a photo hinted at, until their next message

SLOW = 8  # seconds a step may take before the farmer is asked to wait
RETRY_WAIT = 2  # seconds before the second try of a Telegram or Sarvam call
ACTION_EVERY = 4  # seconds; Telegram clears a status after 5
LATE = timedelta(minutes=2)  # a reply later than this starts with an apology

WELCOME = ("নমস্কার! আমি চাষির খাতা 🌾\n"
           "আপনার জমি, ফসল, স্প্রে আর ক্ষতির কথা মনে রেখে পরামর্শ দিই।\n\n"
           "রাজি হলে আপনার কথা লেখা করে খাতায় (Geniffy) জমা থাকবে। নাম আর জমির হিসেব বটের নিজের কাছেও থাকবে। কথা বোঝা ও উত্তর দেওয়ার জন্য তা "
           "Sarvam আর Google Gemini-তেও যাবে। ছবি পাঠালে তা শুধু Gemini দেখবে, খাতায় জমা থাকবে না। যখন খুশি /forget লিখে সব মুছতে পারবেন।\n"
           "এটি পরীক্ষামূলক: আসল নাম বা ফোন নম্বর বলবেন না।\n\nআপনি কি রাজি?")
ASK_NAME = ("ধন্যবাদ! আপনার নাম কী?\n\n🎤 বলুন বা লিখুন। যে নামে ডাকলে ভালো লাগে, যেমন সুশীল বিশ্বাস বা বর্ষা বিশ্বাস। "
            "এটি পরীক্ষামূলক, তাই মনগড়া নাম দিন।")
NAME_HEARD = "ধন্যবাদ, {}! এবার মাইক চেপে বলুন: কোন জমিতে কী ফসল, আর কী সমস্যা।"
NAME_CHANGED = "ঠিক আছে, {}। নামটা ঠিক করে নিলাম।"
TELL_ME = "মাইক চেপে বলুন: কোন জমিতে কী ফসল, আর কী সমস্যা।"
DECLINED = "ঠিক আছে, কিছুই জমা রাখব না। মত বদলালে /start লিখুন।"
ASK_CONSENT = "আগে আপনার অনুমতি দরকার। /start লিখুন।"
TOO_LONG = "একটু ছোট করে বলুন, ৩০ সেকেন্ডের মধ্যে। 🎤"
NOT_HEARD = "কথাটা বুঝতে পারলাম না। আবার বলুন, বা লিখে পাঠান।"
NOT_SAVED = "⚠️ এই কথাটা খাতায় লেখা গেল না। একটু পরে আবার বলুন।"
PHOTO_TOO_BIG = "ছবিটা খুব বড়। ১০ এমবি-র কম মাপের ছবি পাঠান।"
PHOTO_UNREADABLE = "ছবিটা খুলতে পারলাম না। ফাইল না দিয়ে সাধারণ ছবি হিসেবে আবার পাঠান।"
NETWORK_PROBLEM = "নেটওয়ার্ক সমস্যা, একটু পরে আবার পাঠান"
PLEASE_WAIT = "একটু অপেক্ষা করুন…"
SORRY_LATE = "দেরির জন্য দুঃখিত"
TRY_LATER = "খাতা এখন খোলা যাচ্ছে না। একটু পরে আবার চেষ্টা করুন।"
FORGET_ASK = "আপনার সব কথা চিরকালের মতো মুছে যাবে। মুছে দেব?"
FORGOTTEN = "সব মুছে দিয়েছি। আবার শুরু করতে /start লিখুন।"
KEPT = "ঠিক আছে, কিছু মুছিনি।"
LITE_ON = "📄 সাশ্রয়ী মোড চালু হলো। এখন থেকে শুধু লেখা পাঠাব, ভয়েস নয়। ভয়েস ফেরাতে আবার /lite লিখুন।"
LITE_OFF = "🔊 সাশ্রয়ী মোড বন্ধ হলো। এখন থেকে ভয়েস আর লেখা দুটোই পাঠাব।"
NO_BENGALI_NOTES = "খাতা খুলেছি, কিন্তু এখন বাংলায় লিখে দিতে পারছি না। একটু পরে আবার /memory লিখুন।"


def _buttons(yes: str, no: str, action: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(yes, callback_data=f"{action}:yes"),
                                  InlineKeyboardButton(no, callback_data=f"{action}:no")]])


class Offline(Exception):
    """A Telegram or Sarvam call failed twice because of the network."""


class Exchange:
    """Answering one message on a bad network: show it is being worked on, ask for patience once, try calls twice.

    Used with "async with", it also keeps the "recording" status showing until done().
    """

    def __init__(self, message, action: ChatAction = ChatAction.RECORD_VOICE, can_be_late: bool = True,
                 lite: bool = False) -> None:
        self.message, self.can_be_late, self.lite = message, can_be_late, lite  # lite: text only, no voice note
        self.action = ChatAction.TYPING if lite else action
        self.told = False
        self.tasks: list[asyncio.Task] = []  # background messages, stopped once the answer is out

    async def __aenter__(self) -> "Exchange":
        advisor.on_wait.set(self.please_wait)
        self.tasks.append(asyncio.create_task(self._show_action()))
        return self

    async def __aexit__(self, *_) -> None:
        self.done()

    def done(self) -> None:
        for task in self.tasks:
            task.cancel()

    async def _show_action(self) -> None:
        while True:
            try:
                await self.message.chat.send_action(self.action)
            except TelegramError as e:  # only a status; the answer matters more
                log.warning("could not show the status: %s", type(e).__name__)
            await asyncio.sleep(ACTION_EVERY)

    async def please_wait(self) -> None:
        """Ask the farmer to wait, once per message however many slow steps and retries there are."""
        if self.told:
            return
        self.told = True
        try:
            await self.message.reply_text(guardrails.outgoing(PLEASE_WAIT))
        except TelegramError as e:  # never lose the answer over this
            log.warning("could not send the wait message: %s", type(e).__name__)

    async def step(self, work: Awaitable):
        """Wait for one step. If it is slow, ask for patience and let it carry on: it has its own time limit."""
        timer = asyncio.get_running_loop().call_later(
            SLOW, lambda: self.tasks.append(asyncio.create_task(self.please_wait())))
        try:
            return await work
        finally:
            timer.cancel()

    async def twice(self, call: Callable[[], Awaitable]):
        """Make a Telegram or Sarvam call, and once more if the network fails. Raises Offline if both fail."""
        for last_try in (False, True):
            try:
                return await self.step(call())
            except (NetworkError, speech.SpeechOffline) as e:  # Telegram's TimedOut is a NetworkError
                why = str(e) if isinstance(e, speech.SpeechOffline) else f"telegram: {type(e).__name__}"
                log.warning("%s%s", why, "" if last_try else ", retrying once")
                if last_try:
                    raise Offline(why) from None
            await self.please_wait()
            await asyncio.sleep(RETRY_WAIT)

    def apology(self) -> str:
        return SORRY_LATE if self.can_be_late and datetime.now(timezone.utc) - self.message.date > LATE else ""

    def with_apology(self, text: str) -> str:
        return f"{SORRY_LATE}। {text}" if self.apology() else text

    async def say(self, text: str, diary: bool = False, **extra) -> None:
        try:
            await self.twice(lambda: self.message.reply_text(guardrails.outgoing(self.with_apology(text), diary), **extra))
        except Offline:
            await self.network_problem()

    async def network_problem(self) -> None:
        try:
            await self.twice(lambda: self.message.reply_text(guardrails.outgoing(self.with_apology(NETWORK_PROBLEM))))
        except Offline:
            log.error("the farmer could not be told about the network problem")


async def start(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    profile = state.profile(update.effective_user.id) or {}
    welcome = WELCOME.replace("নমস্কার!", f"নমস্কার {profile['name']}!", 1) if profile.get("name") else WELCOME
    await Exchange(update.message).say(welcome, reply_markup=_buttons("✅ হ্যাঁ, রাজি", "❌ না", "consent"))


async def ask_forget(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    await Exchange(update.message).say(FORGET_ASK, reply_markup=_buttons("🗑 হ্যাঁ, মুছুন", "না, থাক", "forget"))


async def pressed(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    query, user = update.callback_query, update.effective_user.id
    chat = Exchange(query.message, can_be_late=False)  # Telegram doesn't say when a button was pressed
    try:
        await query.answer()
    except TelegramError as e:  # this only stops the button's spinner, so the press still counts
        log.warning("could not answer the button press: %s", type(e).__name__)
    action, choice = query.data.split(":")
    async with turn[user]:
        if action == "consent":
            state.set_consent(user, choice == "yes")
            name = state.profile(user)["name"]
            if choice == "yes" and not name:
                state.set_name(user, None)  # their next message is read as the answer
            reply = DECLINED if choice == "no" else NAME_HEARD.format(name) if name else ASK_NAME
        elif choice == "no":
            reply = KEPT
        else:
            try:
                await chat.step(asyncio.to_thread(memory.forget, user))
                state.clear(user)
                to_confirm.pop(user, None)
                reply = FORGOTTEN
            except GeniffyError:
                reply = TRY_LATER

    async def show() -> None:
        try:
            await query.edit_message_text(guardrails.outgoing(reply))
        except BadRequest as e:
            if "not modified" not in str(e).lower():  # that means an earlier try did arrive
                raise
    try:
        await chat.twice(show)
    except Offline:
        await chat.network_problem()


async def show_memory(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user.id
    async with Exchange(update.message, ChatAction.TYPING) as chat:
        if not guardrails.may_process(user):
            await chat.say(ASK_CONSENT)
            return
        try:
            notes = await chat.step(asyncio.to_thread(memory.context, user))
        except GeniffyError:
            await chat.say(TRY_LATER)
            return
        shown = await chat.step(advisor.in_bengali(notes))
        await chat.say(_named(user, f"আপনার খাতায় যা আছে:\n\n{shown}", "📒 ") if shown else NO_BENGALI_NOTES, diary=True)


async def show_profile(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    chat, user = Exchange(update.message), update.effective_user.id
    profile = state.profile(user)
    if not profile or not profile["consent"]:
        await chat.say(ASK_CONSENT)
        return
    state.touch(user)
    await chat.say(_profile_text(profile))


def _profile_text(profile: dict) -> str:
    lines = ["👤 আপনার পরিচয়", "", f"নাম: {profile['name'] or 'এখনও জানি না'}"]
    for plot in profile["plots"]:
        size = f"{advisor.bengali_number(plot['size'])} {advisor.UNITS_BN[plot['unit']]}" if plot["size"] else ""
        lines.append(f"🌾 {plot['name']}: " + (", ".join(x for x in (size, plot["crop"]) if x) or "আর কিছু জানি না"))
    if not profile["plots"]:
        lines.append("জমি: এখনও জানি না। কোন জমি কত বিঘা, কী ফসল, বলুন।")
    if profile["lite"]:
        lines.append("📄 সাশ্রয়ী মোড চালু: শুধু লেখা, ভয়েস নয়।")
    return "\n".join([*lines, "", "সব কথা দেখতে /memory, সব মুছতে /forget।"])


async def toggle_lite(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """Text only, for weak or costly connections. Writing /lite again brings the voice back."""
    chat, user = Exchange(update.message), update.effective_user.id
    if not guardrails.may_process(user):
        await chat.say(ASK_CONSENT)
        return
    on = not state.is_lite(user)
    state.set_lite(user, on)
    await chat.say(LITE_ON if on else LITE_OFF)


async def set_date(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Demo clock: /date YYYY-MM-DD, /date off to return to the real date, /date to see it."""
    chat, user = Exchange(update.message), update.effective_user.id
    if ctx.args:
        try:
            state.set_today(user, None if ctx.args[0] == "off" else date.fromisoformat(ctx.args[0]))
        except ValueError:
            await chat.say("এভাবে লিখুন: /date 2026-09-10")
            return
    await chat.say(f"📅 খাতার তারিখ: {state.today(user).isoformat()}")


async def heard(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """One turn: listen, recall, advise, speak, then save the farmer's own words."""
    user = update.effective_user.id
    async with turn[user], Exchange(update.message, lite=state.is_lite(user)) as chat:
        if not guardrails.may_process(user):
            await chat.say(ASK_CONSENT)
            return
        state.touch(user)
        words = await _words(chat)
        if not words:
            return
        today, name = state.today(user), state.profile(user)["name"]
        if guardrails.is_abuse(words):
            await _finish(chat, user, words, advisor.off_topic(today), today)
            return
        if (name is None or _about_name(words)) and await _hear_name(chat, user, words, name, today):
            return
        notes, memory_ok = await _recall(chat, user, _cue(words))
        hinted = to_confirm.pop(user, None)
        try:
            answer = await _storm_plan(chat, user, words, notes, memory_ok, today)
            answer = answer or await chat.step(advisor.advise(notes, words, today, memory_ok,
                                                              photo.confirm_note(hinted) if hinted else "",
                                                              plot_names=_plot_names(user)))
        except advisor.GeminiOffline:
            answer = None
            if hinted:
                to_confirm[user] = hinted  # they will send the same reply again
        await _finish(chat, user, words, answer, today, notes)


async def seen(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """One photo turn: look, then advise, ask to confirm, or ask for a better photo. The photo is never kept."""
    message, user = update.message, update.effective_user.id
    async with turn[user], Exchange(message, lite=state.is_lite(user)) as chat:
        if not guardrails.may_process(user):
            await chat.say(ASK_CONSENT)
            return
        state.touch(user)
        caption, today = guardrails.clean(message.caption or ""), state.today(user)
        if len(caption) > guardrails.MAX_TEXT:
            await chat.say(guardrails.TEXT_TOO_LONG)
            return
        jpeg = await _photo(chat)
        if not jpeg:
            return
        notes, memory_ok = await _recall(chat, user, _cue(caption) or "crop disease on the plot, last spray, plot size")
        to_confirm.pop(user, None)
        try:
            answer = await _storm_plan(chat, user, caption, notes, memory_ok, today)
            answer = answer or await _judge_photo(chat, user, jpeg, caption, notes, memory_ok, today)
        except advisor.GeminiOffline:
            answer = None
        if answer and not caption:
            answer.changed, answer.plots_heard = "none", []  # a photo alone never changes what the farmer said
        await _finish(chat, user, photo.record(caption), answer, today, notes)


def _cue(words: str) -> str:
    """What to look up in memory. A storm needs past damage and every plot, whatever the farmer's exact words."""
    return f"{storm.CUE}\n{words}" if storm.mentioned(words) else words


async def _storm_plan(chat: Exchange, user: int, words: str, notes: str, memory_ok: bool,
                      today: date) -> advisor.Answer | None:
    """The plan for a storm the farmer says is coming. It never includes a spray. None for everything else."""
    if not storm.mentioned(words):
        return None
    return await chat.step(storm.prepare(notes, words, today, memory_ok, _plot_names(user)))


async def _judge_photo(chat: Exchange, user: int, jpeg: bytes, caption: str, notes: str, memory_ok: bool,
                       today: date) -> advisor.Answer:
    sighting = await chat.step(photo.look(jpeg, caption, notes, today))
    if sighting is None:
        return advisor.fallback(today)
    if sighting.issue is None:
        return photo.ask_again(today)
    if not sighting.sure:
        to_confirm[user] = sighting.issue
        return photo.ask_to_confirm(sighting.issue, today)
    answer = await chat.step(advisor.advise(notes, caption or "(ছবি পাঠিয়েছি)", today, memory_ok,
                                            photo.sure_note(sighting), only=sighting.issue,
                                            plot_names=_plot_names(user)))
    if answer.treatment:
        answer.advice += " " + photo.check_signs_first(sighting.issue)
        answer.from_photo = True
    return answer


def _named(user: int, text: str, start: str = "") -> str:
    """Address the farmer the way they asked to be called."""
    name = (state.profile(user) or {}).get("name")
    return f"{start}{name}, {text}" if name else start + text


def _about_name(words: str) -> bool:
    return "নাম" in words and any(me in words for me in ("আমার", "আমি", "আমাকে", "আমায়"))


async def _hear_name(chat: Exchange, user: int, words: str, known: str | None, today: date) -> bool:
    """Learn or change the farmer's name. True when these words held nothing else, so the turn is over."""
    try:
        heard = await chat.step(advisor.read_name(words))
    except advisor.GeminiOffline:
        await _finish(chat, user, words, None, today)
        return True
    if heard is None:
        return False  # still waiting for the name; the usual turn gives the safe answer
    if not heard.name:
        if known is None:
            state.set_name(user, "")  # they talked about something else: don't keep asking
        return False
    if heard.name != known:
        try:
            if known:
                fixed = await chat.step(asyncio.to_thread(memory.correct_name, user, known, heard.name, today))
                log.info("name changed, old fact %s", "corrected" if fixed else "not found")
            await chat.step(asyncio.to_thread(memory.remember, user, memory.name_fact(heard.name), today))
        except GeniffyError:
            await chat.say(NOT_SAVED)
            return not heard.more
        state.set_name(user, heard.name)  # after Geniffy, so the cache never knows more than the memory
    if heard.more:
        return False
    changed = known and known != heard.name
    written = NAME_CHANGED.format(heard.name) if changed else f"ধন্যবাদ, {heard.name}!"
    step = f"{guardrails.NEXT} {advisor.bengali_day(today, today)}, {TELL_ME}"
    await _speak_and_write(chat, (NAME_CHANGED if changed else NAME_HEARD).format(heard.name), f"{written}\n\n{step}", today)
    return True


def _plot_names(user: int) -> list[str]:
    return [plot["name"] for plot in state.profile(user)["plots"]]


async def _recall(chat: Exchange, user: int, cue: str) -> tuple[str, bool]:
    try:
        return await chat.step(asyncio.to_thread(memory.recall, user, cue)), True
    except GeniffyError:
        return "Memory is unavailable.", False


async def _finish(chat: Exchange, user: int, words: str, answer: advisor.Answer | None, today: date,
                  notes: str = "") -> None:
    """Send the answer, or say the network failed if there is none. Either way, keep the farmer's words."""
    try:
        if answer:
            answer = await _guarded(chat, user, words, notes, answer, today)
            for record in (answer.sprayed, answer.flooded):
                await _add_farmer_words(chat, user, record)
            await _speak_and_write(chat, answer.voice(today), _named(user, answer.text(today)), today,
                                   (state.profile(user) or {}).get("name") or "")
        else:
            await chat.network_problem()
    finally:
        chat.done()
        await _save(chat, user, words, answer, today)


async def _guarded(chat: Exchange, user: int, words: str, notes: str, answer: advisor.Answer,
                   today: date) -> advisor.Answer:
    """Every answer passes here. A spray goes out only after the farmer's own records show that the time is right."""
    spray = answer.treatment or answer.held
    if answer.plan or not (spray or guard.asks_to_spray(words)):
        return answer
    try:
        said = await chat.step(asyncio.to_thread(memory.said_about, user, guard.TOPICS, guard.RELEVANT))
    except GeniffyError:
        return guard.no_dose(answer, today) if spray else answer
    names = [*_plot_names(user), *(plot["name"] for plot in answer.plots_heard)]
    return guard.check(answer, words, notes, said, names, today)


async def _add_farmer_words(chat: Exchange, user: int, record: advisor.Record | None) -> None:
    """When an answer rests on a past spray or flood, show what they said then, in their own words."""
    if record and not record.words:
        try:
            record.words = await chat.step(asyncio.to_thread(memory.farmer_words, user, record.fact)) or ""
        except GeniffyError:
            pass  # the answer stands without the quote


async def _photo(chat: Exchange) -> bytes | None:
    message = chat.message
    file = message.photo[-1] if message.photo else message.document  # the last size is the largest
    if (file.file_size or 0) > photo.MAX_BYTES:
        await chat.say(PHOTO_TOO_BIG)
        return None
    image = await _download(chat, file)
    if image is None:
        return None
    try:
        small = await chat.step(photo.shrink(image))
        log.info("photo resized: %s to %s", guardrails.size(image), guardrails.size(small))
        return small
    except photo.PhotoError as e:
        log.error("photo unreadable: %s", e)
        await chat.say(PHOTO_UNREADABLE)
        return None


async def _download(chat: Exchange, file) -> bytes | None:
    """Fetch a voice note or photo. If the network fails twice, ask the farmer to send it again."""
    async def fetch() -> bytes:
        return bytes(await (await file.get_file()).download_as_bytearray())
    try:
        return await chat.twice(fetch)
    except Offline:
        await chat.network_problem()
        return None


async def _words(chat: Exchange) -> str | None:
    message = chat.message
    if message.text:
        words = guardrails.clean(message.text)
        if not words or len(words) > guardrails.MAX_TEXT:
            await chat.say(guardrails.TEXT_TOO_LONG if words else NOT_HEARD)
            return None
        return words
    if message.voice.duration > guardrails.MAX_VOICE:
        await chat.say(TOO_LONG)
        return None
    ogg = await _download(chat, message.voice)
    if ogg is None:
        return None
    try:
        words = guardrails.clean(await chat.twice(lambda: speech.transcribe(ogg)))
    except Offline:
        await chat.network_problem()
        return None
    except speech.SpeechError as e:
        log.error("speech to text failed: %s", e)
        words = ""
    if not words:
        await chat.say(NOT_HEARD)
    return words


async def _speak_and_write(chat: Exchange, spoken: str, written: str, today: date, name: str = "") -> None:
    """Send a reply to the farmer: a voice note unless they chose /lite, then the text."""
    written, ogg = guardrails.ends_with_step(written, advisor.default_step(today)), b""
    if not chat.lite:
        try:
            ogg = await chat.twice(lambda: speech.speak(guardrails.voice(spoken, name, chat.apology())))
            await chat.twice(lambda: chat.message.reply_voice(ogg))
        except (speech.SpeechError, Offline) as e:
            log.error("voice reply failed: %s", e)
    log.info("reply size: voice %s, text %s", guardrails.size(ogg), guardrails.size(written))
    await chat.say(written)  # it holds the dose, so it goes out even when the voice note could not


async def _save(chat: Exchange, user: int, words: str, answer: advisor.Answer | None, today: date) -> None:
    if answer and answer.off_topic:
        return  # it says nothing about the farm, so the diary is better without it
    try:
        if answer and answer.changed != "none" and answer.old_fact:
            fixed = await asyncio.to_thread(memory.correct, user, answer.old_fact, words, today)
            log.info("%s changed, old fact %s", answer.changed, "corrected" if fixed else "not found")
        await asyncio.to_thread(memory.remember, user, words, today)
        if answer:
            state.add_plots(user, answer.plots_heard)
    except GeniffyError:
        await chat.say(NOT_SAVED)


async def failed(_: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("update failed: %s", type(ctx.error).__name__, exc_info=ctx.error)


class HideKeys(logging.Formatter):
    """Last line of defence: no key reaches the log, not even inside a URL or a traceback."""

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for name in KEYS:
            if os.environ.get(name):
                text = text.replace(os.environ[name], f"<{name}>")
        return text


COMMANDS = (  # the handlers and Telegram's command menu both come from here, so they always match
    ("start", start, "শুরু করুন ও অনুমতি দিন"),
    ("memory", show_memory, "খাতায় কী মনে রেখেছি"),
    ("profile", show_profile, "আপনার প্রোফাইল দেখুন"),
    ("lite", toggle_lite, "শুধু লেখা, ভয়েস ছাড়া (কম নেট)"),
    ("forget", ask_forget, "সব তথ্য মুছে ফেলুন"),
    ("date", set_date, "ডেমো তারিখ বদলান"),
)


async def _set_menu(app: Application) -> None:
    try:
        await app.bot.set_my_commands([(name, description) for name, _, description in COMMANDS])
    except TelegramError as e:  # the commands work without the menu, so start anyway
        log.warning("could not set the command menu: %s", type(e).__name__)


def main() -> None:
    load_dotenv()
    missing = [k for k in KEYS if not os.environ.get(k)]
    if missing:
        raise SystemExit(f"Missing in .env: {', '.join(missing)}")
    handler = logging.StreamHandler()
    handler.setFormatter(HideKeys("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines hold the bot token in URLs

    app = (Application.builder().token(os.environ["TELEGRAM_BOT_TOKEN"]).concurrent_updates(True)
           # Generous limits for slow networks. media_write_timeout is the write limit for sending voice notes.
           .connect_timeout(20).read_timeout(30).write_timeout(30).media_write_timeout(30).pool_timeout(10)
           .get_updates_connect_timeout(20).get_updates_read_timeout(30).get_updates_write_timeout(30)
           .get_updates_pool_timeout(10).post_init(_set_menu).build())
    private = filters.ChatType.PRIVATE  # never in groups: one farmer, one space
    for name, handler, _ in COMMANDS:
        app.add_handler(CommandHandler(name, handler, private))
    app.add_handler(CallbackQueryHandler(pressed, pattern=r"^(consent|forget):(yes|no)$"))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE
                                   & (filters.VOICE | filters.TEXT & ~filters.COMMAND), heard))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE
                                   & (filters.PHOTO | filters.Document.IMAGE), seen))
    app.add_error_handler(failed)
    log.info("Chashir Khata is listening")
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
