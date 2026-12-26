"""Chashir Khata (চাষির খাতা): a Telegram farm diary that listens, remembers and answers in Bengali."""
import asyncio
import logging
import os
import uuid
from collections import OrderedDict, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from src.memory import memory
from src.memory.memory import GeniffyError, Said
from src.server import advisor, guard, guardrails, mandi, photo, speech, state, storm, village, weather

log = logging.getLogger("bot")
KEYS = ("GENIFFY_API_KEY", "TELEGRAM_BOT_TOKEN", "SARVAM_API_KEY", "GEMINI_API_KEY")
SECRETS = (*KEYS, "LLM_FALLBACK_API_KEY")  # never in the log
turn = defaultdict(asyncio.Lock)  # one thing at a time per farmer, so /forget can't race a save
to_confirm: dict[int, str] = {}  # farmer -> agronomy.json id a photo hinted at, until their next message
to_size: dict[int, str] = {}  # farmer -> agronomy.json id of a dose just given per acre, as the bot asked their plot size

FOLLOW_UP_DAYS = range(5, 31)  # a spray this many days ago is worth checking on: the demo's is ten
FOLLOW_UP_AFTER = 10  # days after a spray the bot asks first how it worked
WRITE_FIRST = range(7, 20)  # hours in India when the bot may write first on the real clock; the demo clock has none
TICK = 60  # seconds between looks for a due follow-up
WEATHER_EVERY = timedelta(minutes=30)  # between looks at the forecast for a storm alert
MAX_KEPT = 500  # replies whose details can still be heard; the oldest goes first

SLOW = 8  # seconds a step may take before the farmer is asked to wait
RETRY_WAIT = 2  # seconds before the second try of a Telegram or Sarvam call
ACTION_EVERY = 4  # seconds; Telegram clears a status after 5
LATE = timedelta(minutes=2)  # a reply later than this starts with an apology

WELCOME = ("নমস্কার! আমি চাষির খাতা 🌾\n"
           "আপনার জমি, ফসল, স্প্রে আর ক্ষতির কথা মনে রেখে পরামর্শ দিই।\n\n"
           "রাজি হলে আপনার কথা লেখা করে খাতায় (Geniffy) জমা থাকবে। নাম, জমির হিসেব আর পরের কাজের তারিখ বটের নিজের কাছেও থাকবে। কথা বোঝা ও উত্তর দেওয়ার জন্য তা "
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
LITE_OFF = "🔊 সাশ্রয়ী মোড বন্ধ হলো। এখন থেকে ভয়েসে বলব, লেখা থাকবে শুধু এক লাইন।"
JOIN_HOW = "গ্রামের কোড দিয়ে এভাবে লিখুন: /join কোড"
NO_VILLAGE = "এই কোডের কোনো গ্রাম পেলাম না। কোডটা আবার মিলিয়ে নিন।"
ASK_SHARE = ("🏡 আপনি {} এর সঙ্গে যুক্ত।\n\nএটা আলাদা অনুমতি: গ্রামের কৃষিকর্মী কি আপনার নাম, জমি, ফসল, শেষ স্প্রে, ক্ষতির কথা আর পরের কাজের "
             "তারিখ দেখতে পারবেন, আর আপনাকে ঝড় ও বাজারদরের খবর পাঠাতে পারবেন?\n\nনা বললেও খাতা আগের মতোই চলবে। যখন খুশি /join লিখে মত বদলাতে পারবেন। "
             "এখন ভাগ করা আছে: {}।")
SHARED = "ঠিক আছে, {} এর কর্মী এখন আপনার খাতার ওই অংশটুকু দেখতে পারবেন। বন্ধ করতে /join লিখুন।"
NOT_SHARED = "ঠিক আছে, গ্রামের কর্মী আপনার খাতার কিছুই দেখতে পাবেন না।"
OLD_QUESTION = "এই প্রশ্নটা পুরনো। আবার /join লিখুন।"
WORKERS_ONLY = "এই কমান্ড শুধু গ্রামের কৃষিকর্মীদের জন্য। আপনার টেলিগ্রাম আইডি: {}"
NOBODY_SHARES = "🏡 {}: এখনও কোনো চাষি আপনাকে দেখার অনুমতি দেননি।"
ALERT_HOW = "চাষিদের ঝড়ের খবর বা বাজারদরের খবর পাঠাতে এভাবে লিখুন:\n/alert cyclone কাল বিকেলে ঝড় আসতে পারে\n/alert mandi"
NO_BIG_MOVE = "কোনো দাম ৫ শতাংশের বেশি বদলায়নি, তাই কাউকে খবর পাঠাইনি। দাম দেখতে /mandi লিখুন।"
STORM_HOLD = "ঝড়ের সতর্কতা আছে। ঝড় থামার ৪৮ ঘণ্টা পর পর্যন্ত স্প্রে করবেন না।"
LISTEN = "🔊 বিস্তারিত শুনুন"
OLD_DETAILS = "এই উত্তরটা পুরনো হয়ে গেছে। কী জানতে চান, আবার বলুন।"
MORE_IN_LITE = "বাকিটা পড়তে সাশ্রয়ী মোড চালু করুন।"
DUE = {"look": "ক্ষেতটা দেখে আমাকে জানান", "spray": "স্প্রের আগে আমাকে একবার জিজ্ঞেস করুন", "storm": "নিচু জমির নালা খুলে ঝড়ের প্রস্তুতি নিন"}
DATE_HOW = "এভাবে লিখুন: /date 2026-09-10, আসল তারিখে ফিরতে /date off"
DATE_PAST = "ডেমোর তারিখ আজকের আগের হতে হবে। এভাবে লিখুন: /date 2026-09-10"
HOW_IS_IT = "দাগগুলো এখন কেমন? কমেছে, না বেড়েছে? মাইক চেপে বলুন।"
HOW_IS_IT_SHORT = "দাগগুলো এখন কেমন? কমেছে, না বেড়েছে?"
FOLLOW_UP_STEP = "ক্ষেত দেখে বলুন দাগ কমেছে কি না"
NO_BENGALI_NOTES = "খাতা খুলেছি, কিন্তু এখন বাংলায় লিখে দিতে পারছি না। একটু পরে আবার /memory লিখুন।"


def _buttons(yes: str, no: str, action: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(yes, callback_data=f"{action}:yes"),
                                  InlineKeyboardButton(no, callback_data=f"{action}:no")]])


@dataclass
class Reply:
    """One reply in all its forms. /lite gets full. Everyone else hears spoken, reads only line, and may tap for more."""
    spoken: str
    line: str
    full: str
    more: str = ""  # the second voice note, made only when the button is tapped
    card: str = ""  # to show to the dealer
    label: str = ""  # the product name on the card
    diary: bool = False  # the farmer's own record, which may name any medicine


def _reply(answer: advisor.Answer, name: str, today: date) -> Reply:
    reply = _replied(answer, name, today)
    if not answer.treatment and any(guardrails.has_dose(x) for x in (reply.spoken, reply.full, reply.more)):
        log.error("a reply without an agronomy.json spray had an amount in it, so the safe reply went instead")
        return _replied(advisor.fallback(today), name, today)
    return reply


def _replied(answer: advisor.Answer, name: str, today: date) -> Reply:
    return Reply(answer.voice(today), answer.line(today), f"{name}, {answer.text(today)}" if name else answer.text(today),
                 "" if answer.off_topic else answer.details(today), answer.card(today),
                 answer.treatment["product"] if answer.treatment else "")


@dataclass
class Kept:
    """What a button reads out. Only in this process and never on disk: replies are not stored."""
    user: int
    reply: Reply
    day: date
    voice: bytes | str = b""  # the audio, then Telegram's id for it once it has been sent
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


kept: OrderedDict[str, Kept] = OrderedDict()


def _forget_details(user: int) -> None:
    for token in [t for t, k in kept.items() if k.user == user]:
        del kept[token]


class Direct:
    """Stands in for a message when the bot writes first, as with an alert."""

    def __init__(self, bot, user: int) -> None:
        self.reply_text = lambda text, **extra: bot.send_message(user, text, **extra)
        self.reply_voice = lambda voice, **extra: bot.send_voice(user, voice, **extra)


class Offline(Exception):
    """A Telegram or Sarvam call failed twice because of the network."""


class Exchange:
    """Answering one message on a bad network: show it is being worked on, ask for patience once, try calls twice.

    The request for patience is deleted once the reply is out. Used with "async with", which is for handlers that may send
    several messages, that happens at the end, and the "recording" status shows until done(). Without it, say() is the reply.
    """

    def __init__(self, message, action: ChatAction = ChatAction.RECORD_VOICE, can_be_late: bool = True,
                 lite: bool = False, asked: bool = True) -> None:
        self.asked = asked  # False for an alert: they are not waiting, so network trouble is not their concern
        self.message, self.can_be_late, self.lite = message, can_be_late, lite  # lite: text only, no voice note
        self.action = ChatAction.TYPING if lite else action
        self.told = self.entered = False
        self.notice: asyncio.Task | None = None  # sends the wait message and returns it, so it can be deleted
        self.tasks: list[asyncio.Task] = []  # background messages, stopped once the answer is out

    async def __aenter__(self) -> "Exchange":
        self.entered = True
        advisor.on_wait.set(self.please_wait)
        self.tasks.append(asyncio.create_task(self._show_action()))
        return self

    async def __aexit__(self, *_) -> None:
        await self.clear_wait()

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
        if self.told or not self.asked:
            return
        self.told = True
        self.notice = asyncio.create_task(self._send_wait())
        await asyncio.shield(self.notice)  # done() may stop this call, but the message's id is still needed

    async def _send_wait(self):
        try:
            return await self.message.reply_text(guardrails.outgoing(PLEASE_WAIT))
        except TelegramError as e:  # never lose the answer over this
            log.warning("could not send the wait message: %s", type(e).__name__)

    async def clear_wait(self) -> None:
        """Delete the wait message, if there is one. Call it once the reply is out. It never fails."""
        self.done()
        notice, self.notice = self.notice, None
        sent = await notice if notice else None
        if sent:
            try:
                await sent.delete()  # bot.delete_message with this message's chat and id
            except TelegramError as e:  # too old, already gone or no network: it can stay
                log.warning("could not delete the wait message: %s", type(e).__name__)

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

    async def say(self, text: str, diary: bool = False, label: str = "", sorry: bool = True, **extra) -> bool:
        """True once it has gone out. If not, the farmer is told about the network."""
        text = self.with_apology(text) if sorry else text
        try:
            await self.twice(lambda: self.message.reply_text(guardrails.outgoing(text, diary, label), **extra))
            return True
        except Offline:
            await self.network_problem()
            return False
        finally:
            if not self.entered:
                await self.clear_wait()

    async def speak(self, text: str, **limits) -> bytes | None:
        """Text to speech, or None when it did not work."""
        try:
            return await self.twice(lambda: speech.speak(guardrails.voice(text, **limits)))
        except (speech.SpeechError, Offline) as e:
            log.error("speech failed: %s", e)
            return None

    async def play(self, voice: bytes | str) -> bytes | str | None:
        """Send a voice note. Returns what to send next time, Telegram's id for it if known, or None if it did not go out."""
        try:
            sent = await self.twice(lambda: self.message.reply_voice(voice))
            return sent.voice.file_id if sent and sent.voice else voice
        except (Offline, TelegramError) as e:  # some people do not accept voice notes
            log.error("voice note not sent: %s", type(e).__name__)
            return None

    async def network_problem(self) -> None:
        if not self.asked:
            return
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
    action, choice, *rest = query.data.split(":")
    async with turn[user]:
        if action == "consent":
            state.set_consent(user, choice == "yes")
            name = state.profile(user)["name"]
            if choice == "yes" and not name:
                state.set_name(user, None)  # their next message is read as the answer
            reply = DECLINED if choice == "no" else NAME_HEARD.format(name) if name else ASK_NAME
        elif action == "share":  # the button holds the village it asked about, so an old one can't open another
            counted, home = state.set_share(user, int(rest[0]), choice == "yes"), state.tenant_of_farmer(user)
            reply = OLD_QUESTION if not counted else SHARED.format(home["name"]) if choice == "yes" else NOT_SHARED
        elif choice == "no":
            reply = KEPT
        else:
            try:
                await chat.step(asyncio.to_thread(memory.forget, user))
                state.clear(user)
                _forget_details(user)
                to_confirm.pop(user, None)
                to_size.pop(user, None)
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
    finally:
        await chat.clear_wait()


async def tell_more(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """The button under a reply. The second voice note is made on the first tap and sent again on the next ones."""
    query, user = update.callback_query, update.effective_user.id
    try:
        await query.answer()
    except TelegramError as e:
        log.warning("could not answer the button press: %s", type(e).__name__)
    async with Exchange(query.message, can_be_late=False) as chat:
        found = kept.get(query.data.partition(":")[2])
        if not guardrails.may_process(user):
            await chat.say(ASK_CONSENT)
        elif not found or found.user != user or (found.reply.label and _dose_expired(user, found.day)):
            await chat.say(OLD_DETAILS)
        else:
            async with found.lock:  # two quick taps make the audio once
                reply, made = found.reply, not found.voice
                if made and not state.is_lite(user):
                    found.voice = await chat.speak(reply.more, limit=guardrails.MAX_MORE, diary=reply.diary) or b""
                    log.info("details size: voice %s", guardrails.size(found.voice))
                sent = await chat.play(found.voice) if found.voice and not state.is_lite(user) else None
                if sent:
                    found.voice = sent
                else:
                    await chat.say(reply.full, diary=reply.diary)


def _dose_expired(user: int, day: date) -> bool:
    """A dose is only for the day it was given, and not once a storm is coming: the timing must be checked again."""
    today = state.today(user)
    return today != day or _storm_hold(user, today)


def _storm_hold(user: int, today: date) -> bool:
    warned = (state.profile(user) or {}).get("storm_alert")
    return bool(warned) and 0 <= (today - date.fromisoformat(warned)).days <= village.STORM_HOLD_DAYS


async def show_memory(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user.id
    async with Exchange(update.message, lite=state.is_lite(user)) as chat:
        if not guardrails.may_process(user):
            await chat.say(ASK_CONSENT)
            return
        try:
            notes = await chat.step(asyncio.to_thread(memory.context, user))
        except GeniffyError:
            await chat.say(TRY_LATER)
            return
        shown = await chat.step(advisor.in_bengali(notes))
        if not shown:
            await chat.say(NO_BENGALI_NOTES)
            return
        today, name = state.today(user), state.profile(user)["name"] or ""
        line, full = _due_line(user, today), _named(user, f"আপনার খাতায় যা আছে:\n\n{shown.text()}", "📒 ")
        await _send(chat, user, Reply(f"খাতায় আছে: {shown.short} {guardrails.DETAILS}", line, f"{full}\n\n{line}", _read_out(shown.lines),
                                      diary=True), today, name)


def _read_out(lines: list[str]) -> str:
    """The diary for the second voice note: as many whole lines as fit, and a hint when there are more."""
    said = [f"{line.rstrip('।')}।" for line in lines]
    if len(" ".join(said)) <= guardrails.MAX_MORE:
        return " ".join(said)
    while said and len(" ".join([*said, MORE_IN_LITE])) > guardrails.MAX_MORE:
        said.pop()
    return " ".join([*said, MORE_IN_LITE])


def _due_line(user: int, today: date) -> str:
    """The farmer's next step and its date. Only the kind is stored, so the wording is the app's own."""
    row = state.profile(user)
    if row["next_due"] and row["next_kind"] in DUE:
        return f"👉 {DUE[row['next_kind']]} — {advisor.bengali_day(max(today, date.fromisoformat(row['next_due'])), today)}"
    return f"👉 {guardrails.DEFAULT_STEP} — {advisor.bengali_day(today + timedelta(days=guardrails.DEFAULT_DAYS), today)}"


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
    if home := state.tenant_of_farmer(profile["telegram_id"]):
        lines.append(f"🏡 গ্রাম: {home['name']}, কর্মীর সঙ্গে ভাগ করা: {'হ্যাঁ' if profile['share_with_worker'] else 'না'}")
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


async def join_village(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/join CODE links a farmer to a village; /join alone asks about sharing again. Sharing is off until they say yes."""
    chat, user = Exchange(update.message), update.effective_user.id
    if not guardrails.may_process(user):
        await chat.say(ASK_CONSENT)
        return
    if ctx.args:
        found = state.tenant_by_code(ctx.args[0])
        if not found:
            await chat.say(NO_VILLAGE)
            return
        state.join(user, found["id"])
    home = state.tenant_of_farmer(user)
    if not home:
        await chat.say(JOIN_HOW)
        return
    shares = "হ্যাঁ" if state.profile(user)["share_with_worker"] else "না"
    buttons = InlineKeyboardMarkup([[InlineKeyboardButton("✅ হ্যাঁ, পারবেন", callback_data=f"share:yes:{home['id']}"),
                                     InlineKeyboardButton("❌ না", callback_data=f"share:no:{home['id']}")]])
    await chat.say(ASK_SHARE.format(home["name"], shares), reply_markup=buttons)


async def show_mandi(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    chat, user = Exchange(update.message), update.effective_user.id
    allowed = guardrails.may_process(user) or state.tenant_of_worker(user)
    await chat.say(mandi.table() if allowed else ASK_CONSENT)


async def show_weather(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """Today's weather as a voice note, by name, then the card for the next days. /lite: the card alone.

    Nothing is stored, so no consent is needed. Always the real day and the real forecast: the demo clock (/date) is
    for the diary and follow-ups only, and WEATHER_DEMO only for spray advice and storm alerts.
    """
    user = update.effective_user.id
    lite, today = state.is_lite(user), datetime.now(state.INDIA).date()
    name = ((state.profile(user) or {}).get("name") or "") if guardrails.may_process(user) else ""
    async with Exchange(update.message, lite=lite) as chat:
        fc = await chat.step(weather.forecast(weather.place_for(user), live=True))
        if not lite and (said := weather.spoken(fc, today)):
            if ogg := await chat.speak(said, name=name):  # None when speech failed: the card still goes out
                await chat.play(ogg)
        await chat.say(weather.card(fc, today))


async def _views(chat: Exchange, worker: int, today: date):
    """Each farmer who shares with this worker, one at a time, each from their own space and nobody else's."""
    for farmer in state.shared_farmers(worker):
        person = farmer["telegram_id"]
        if not state.may_see(worker, person):
            continue  # they said no while the others were being read
        yield await chat.step(_look(farmer, today))


async def _look(farmer: dict, today: date) -> village.View:
    """One farmer's view, from their own memory space alone. Callers decide who may be looked at."""
    person = farmer["telegram_id"]
    try:
        said = await asyncio.to_thread(memory.everything_said, person)
        notes = await asyncio.to_thread(memory.recall, person, storm.CUE)
        return village.look(farmer, said, notes, today)
    except GeniffyError:
        return village.unread(farmer)


async def show_village(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """For workers: every farmer in their village who agreed to share."""
    user = update.effective_user.id
    async with Exchange(update.message, ChatAction.TYPING) as chat:
        home = state.tenant_of_worker(user)
        if not home:
            await chat.say(WORKERS_ONLY.format(user))
            return
        today = state.today(user)
        views = [v async for v in _views(chat, user, today)]
        views = [v for v in views if state.may_see(user, v.id)]
        if not views:
            await chat.say(NOBODY_SHARES.format(home["name"]))
            return
        page = ""
        for block in village.describe(home["name"], views, today):
            if page and len(page) + len(block) > guardrails.MAX_REPLY - 200:
                await chat.say(page, diary=True)
                page = ""
            page = f"{page}\n\n{block}".strip()
        await chat.say(page, diary=True)


async def send_alert(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """For workers: /alert cyclone TEXT, or /alert mandi. Each farmer gets their own message."""
    user = update.effective_user.id
    async with Exchange(update.message, ChatAction.TYPING) as chat:
        home = state.tenant_of_worker(user)
        if not home:
            await chat.say(WORKERS_ONLY.format(user))
            return
        kind, text = (ctx.args[0].lower() if ctx.args else ""), " ".join(ctx.args[1:] if ctx.args else [])
        if kind not in ("cyclone", "mandi") or (kind == "cyclone" and not text):
            await chat.say(ALERT_HOW)
            return
        if kind == "cyclone" and not (text := guardrails.worker_text(text)):
            await chat.say(guardrails.ALERT_REFUSED)
            return
        if kind == "mandi" and not mandi.big_moves():
            await chat.say(NO_BIG_MOVE)
            return
        today, sent, failed_for, samples = state.today(user), [], [], []
        async for view in _views(chat, user, today):
            answer = (village.storm_alert(view, home["name"], text, today) if kind == "cyclone"
                      else village.mandi_alert(view, home["name"], today))
            if not answer:
                continue
            async with turn[view.id]:
                if not state.may_see(user, view.id):
                    continue
                if state.is_synthetic(view.id):  # nobody is there, so the worker sees what would have been sent
                    samples.append((view.name, answer))
                elif await _push(ctx.bot, view, answer, today):
                    sent.append(view.name)
                else:
                    failed_for.append(view.name)
                    continue
                if kind == "cyclone":
                    state.set_storm_alert(view.id, today)
                    state.set_next(view.id, today, "storm")
        await chat.say(_alert_report(sent, failed_for, samples))
        for name, answer in samples:
            spoken = guardrails.voice(answer.voice(today), name)
            await chat.say(f"🧪 {name} পেতেন:\n\n🔊 {spoken}\n\n{answer.line(today)}\n\n{LISTEN}:\n{answer.details(today)}")


def _alert_report(sent: list[str], failed_for: list[str], samples: list) -> str:
    lines = [f"✅ পাঠানো হয়েছে: {', '.join(sent)}"] if sent else []
    lines += [f"⚠️ পাঠানো গেল না: {', '.join(failed_for)}"] if failed_for else []
    lines += [f"🧪 বানানো চাষি, তাই পাঠানো হয়নি: {', '.join(name for name, _ in samples)}। তাঁদের বার্তা নিচে দেখুন।"] if samples else []
    return "\n".join(lines) or "কাউকে পাঠানোর মতো কিছু ছিল না।"


async def _push(bot, view: village.View, answer: advisor.Answer, today: date) -> bool:
    """Send one farmer an alert they did not ask for just now. True once the text has gone out."""
    chat = Exchange(Direct(bot, view.id), can_be_late=False, lite=state.is_lite(view.id), asked=False)
    try:
        return await _send(chat, view.id, _reply(answer, view.name, today), today, view.name)
    except TelegramError as e:  # such as a farmer who blocked the bot
        log.error("alert failed: %s", type(e).__name__)
        return False


async def set_date(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Demo clock: /date YYYY-MM-DD, /date off to return to the real date, /date to see it."""
    chat, user = Exchange(update.message), update.effective_user.id
    if ctx.args:
        try:
            day = None if ctx.args[0] == "off" else date.fromisoformat(ctx.args[0])
        except ValueError:
            await chat.say(DATE_HOW)
            return
        if day and day > datetime.now(state.INDIA).date():
            await chat.say(DATE_PAST)  # the demo clock only goes back: a diary can't hold what was said tomorrow
            return
        state.set_today(user, day)
    await chat.say(f"📅 খাতার তারিখ: {state.today(user).isoformat()}")
    if ctx.args and (farmer := state.profile(user)) and farmer["follow_up_on"]:
        await follow_up(ctx.bot, user)  # the demo clock reached the day: no need to wait for the next tick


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
        sized = to_size.pop(user, None)  # only the very next message can be the size the bot asked for
        if guardrails.is_abuse(words):
            await _finish(chat, user, words, advisor.off_topic(today), today)
            return
        if (name is None or _about_name(words)) and await _hear_name(chat, user, words, name, today):
            return
        notes, memory_ok = await _recall(chat, user, _cue(words))
        hinted = to_confirm.pop(user, None)
        # A size alone, right after a dose for one acre: the same spray for their plot. The bot's own last reply is the
        # reason, never memory, and the timing checks still apply.
        sized = sized if not hinted and advisor.sizes_in(words) and guardrails.kind(words) != "problem" else None
        note = photo.confirm_note(hinted) if hinted else advisor.size_note(sized) if sized else ""
        last = await _last_spray(chat, user, notes, today) if memory_ok else None
        try:
            answer = await _storm_plan(chat, user, words, notes, memory_ok, today)
            answer = answer or await chat.step(advisor.advise(_with_spray(notes, last, today), words, today, memory_ok,
                                                              note, only=hinted or sized, plot_names=_plot_names(user)))
        except advisor.GeminiOffline:  # every model, the fallback one too: the safe Bengali reply
            answer = (advisor.ask_plot(today, "name" if guardrails.asks_name(words) else "greeting")
                      if guardrails.is_greeting(words) else advisor.fallback(today))
            if hinted:
                to_confirm[user] = hinted  # they will send the same reply again
            if sized:
                to_size[user] = sized
        if answer.intent == "weather":  # the same forecast as /weather, for the real day
            fc = await chat.step(weather.forecast(weather.place_for(user), live=True))
            answer = weather.answer(fc, datetime.now(state.INDIA).date(), today)
        elif answer.intent == "market":
            answer = mandi.answer(words, today)
        if answer.confirm:
            to_confirm[user] = answer.confirm  # no dose until they say the signs match, or send a photo
        if last and not (answer.treatment or answer.plan or answer.sprayed or answer.whole):
            answer.sprayed = _spray_record(last)  # code names the medicine and the day, from the farmer's own words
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
            answer = photo.cannot_look(today)  # ask for words or another photo, never a guess
        if answer.confirm:
            to_confirm[user] = answer.confirm  # such as a caption naming a disease the photo does not show
        if answer and not caption:
            answer.changed, answer.plots_heard = "none", []  # a photo alone never changes what the farmer said
        await _finish(chat, user, photo.record(caption), answer, today, notes)


async def _last_spray(chat: Exchange, user: int, notes: str, today: date) -> guard.Spray | None:
    """The farmer's latest spray, read by code from their own sentences, when it is time to check how it worked."""
    try:
        said = await chat.step(asyncio.to_thread(memory.said_about, user, guard.TOPICS, guard.RELEVANT))
    except GeniffyError:
        return None
    names = _plot_names(user)
    known = set().union(*(guard.landmarks(n) for n in names)) if names else set()
    sprays = [s for s in guard.sprays_told(guard.with_notes(said, notes), known, notes)
              if (today - s.day).days in FOLLOW_UP_DAYS]
    return max(sprays, key=lambda s: (s.day, bool(s.product), bool(s.words)), default=None)


def _with_spray(notes: str, last: guard.Spray | None, today: date) -> str:
    """The notes, and what code read about the last spray. Only for Gemini: it is never stored."""
    if not last:
        return notes
    medicine = last.product["product"] if last.product else "a medicine the farmer named in their own words"
    return (f"{notes}\n\nThe app read this from the farmer's own words:\n- [{last.said.isoformat()}] Last spray done on "
            f"{last.day.isoformat()}, {(today - last.day).days} days before today: {medicine}.")


def _spray_record(last: guard.Spray) -> advisor.Record:
    return advisor.Record(last.said, "", last.product["product_bn"] if last.product else "", last.words)


def _cue(words: str) -> str:
    """What to look up in memory. A storm needs past damage and every plot, whatever the farmer's exact words."""
    return f"{storm.CUE}\n{words}" if storm.mentioned(words) else words


async def _storm_plan(chat: Exchange, user: int, words: str, notes: str, memory_ok: bool,
                      today: date) -> advisor.Answer | None:
    """The plan for a storm the farmer says is coming. It never includes a spray. None for everything else."""
    if not storm.mentioned(words):
        return None
    said = []
    if memory_ok:
        try:
            said = await chat.step(asyncio.to_thread(memory.said_about, user, storm.TOPICS, storm.RELEVANT))
        except GeniffyError:
            pass  # what was recalled still shows most floods
    return await chat.step(storm.prepare(notes, words, today, memory_ok, _plot_names(user), said))


async def _judge_photo(chat: Exchange, user: int, jpeg: bytes, caption: str, notes: str, memory_ok: bool,
                       today: date) -> advisor.Answer:
    sighting = await chat.step(photo.look(jpeg, caption, notes, today))
    if sighting is None:
        return photo.cannot_look(today)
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
    day = advisor.bengali_day(today, today)
    await _send(chat, user, Reply((NAME_CHANGED if changed else NAME_HEARD).format(heard.name), f"👉 {TELL_ME.rstrip('।')} — {day}",
                                  f"{written}\n\n{guardrails.NEXT} {day}, {TELL_ME}"), today)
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
            if answer.treatment and not answer.plot:  # the dose is for one acre, and the details ask for the size
                to_size[user] = answer.treatment["id"]
            for record in (answer.sprayed, answer.flooded):
                await _add_farmer_words(chat, user, record)
            name = (state.profile(user) or {}).get("name") or ""
            await _send(chat, user, _reply(answer, name, today), today, name)
        else:
            await chat.network_problem()
    finally:
        await asyncio.gather(chat.clear_wait(), _save(chat, user, words, answer, today))  # a slow delete can't hold up saving


async def _guarded(chat: Exchange, user: int, words: str, notes: str, answer: advisor.Answer,
                   today: date) -> advisor.Answer:
    """Every answer passes here. A spray goes out only after the farmer's own records show that the time is right,
    and with a warning first when rain is forecast."""
    return await _with_weather(chat, user, await _timed(chat, user, words, notes, answer, today), today)


async def _with_weather(chat: Exchange, user: int, answer: advisor.Answer, today: date) -> advisor.Answer:
    """Rain within weather.RAIN_HOURS: the dose stays, the warning comes first, the spray waits. Then a hot spray day:
    early morning or late afternoon. No forecast: no change."""
    if not answer.treatment or not weather.applies(today):
        return answer
    fc = await chat.step(weather.forecast(weather.place_for(user), today))
    return weather.in_heat(weather.hold_spray(answer, fc, today), fc, today)


async def _timed(chat: Exchange, user: int, words: str, notes: str, answer: advisor.Answer,
                 today: date) -> advisor.Answer:
    if answer.treatment and not answer.plot:  # the farmer's own plot size, from what they said before
        answer.plot = advisor.known_plot(state.profile(user)["plots"], words)
    spray = answer.treatment or answer.held
    if spray and _storm_hold(user, today):
        return guard.no_dose(answer, today, STORM_HOLD)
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


async def _send(chat: Exchange, user: int, reply: Reply, today: date, name: str = "") -> bool:
    """A short voice note, the dealer's card if there is a spray, and one line with the button for more.

    Everything goes in writing instead for /lite, and when the voice note fails: one line alone would lose the advice.
    """
    default, voice = advisor.default_step(today), None
    if not chat.lite and (ogg := await chat.speak(reply.spoken, name=name, apology=chat.apology(), diary=reply.diary)):
        voice = ogg if await chat.play(ogg) else None
    if not voice:
        written, extra = reply.full, {}
    else:
        written, extra = reply.line, {}
        if reply.more:
            token = uuid.uuid4().hex[:12]
            kept[token] = Kept(user, reply, today)
            while len(kept) > MAX_KEPT:
                kept.popitem(last=False)
            extra["reply_markup"] = InlineKeyboardMarkup([[InlineKeyboardButton(LISTEN, callback_data=f"more:{token}")]])
        if reply.card and not await chat.say(reply.card, label=reply.label, sorry=False):
            return False
    written = guardrails.ends_with_step(written, default)
    log.info("reply size: voice %s, text %s", guardrails.size(voice or b""), guardrails.size(written))
    return await chat.say(written, diary=reply.diary, **extra)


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
            state.set_next(user, answer.when, "spray" if answer.treatment else "storm" if answer.plan else "look")
        _plan_follow_up(user, words, today)
    except GeniffyError:
        await chat.say(NOT_SAVED)


def _plan_follow_up(user: int, words: str, today: date) -> None:
    """A spray the farmer just reported, read by code from their words: ask first how it worked, FOLLOW_UP_AFTER days on."""
    names = _plot_names(user)
    known = set().union(*(guard.landmarks(n) for n in names)) if names else set()
    sprays = [s for s in guard.sprays_told([Said(today, words)], known, "") if s.day <= today]
    if sprays and (due := max(s.day for s in sprays) + timedelta(days=FOLLOW_UP_AFTER)) > today:
        state.set_follow_up(user, due, due - timedelta(days=FOLLOW_UP_AFTER))
        log.info("follow-up planned in %s days", (due - today).days)


# ---- The bot writes first ----

async def follow_up(bot, user: int) -> bool:
    """Ask a farmer how their spray worked, by name, once its day has come on their clock. True when it went out.

    The medicine and the day are read again from the farmer's own words in memory, so /forget leaves nothing to send.
    """
    async with turn[user]:
        farmer = state.profile(user)
        if not (farmer and farmer["consent"] and farmer["follow_up_on"]):
            return False  # sent meanwhile, cancelled, or the farmer said no
        today = state.today(user)
        if today < date.fromisoformat(farmer["follow_up_on"]):
            return False
        if not farmer["demo_date"] and datetime.now(state.INDIA).hour not in WRITE_FIRST:
            return False  # not at night: it waits for the morning
        try:
            said = await asyncio.to_thread(memory.said_about, user, guard.TOPICS, guard.RELEVANT)
        except GeniffyError:
            return False  # the next tick tries again
        names = _plot_names(user)
        known = set().union(*(guard.landmarks(n) for n in names)) if names else set()
        day = farmer["follow_up_spray"] and date.fromisoformat(farmer["follow_up_spray"])
        sprays = [s for s in guard.sprays_told(said, known, "") if s.day == day]
        spray = max(sprays, key=lambda s: (bool(s.product), bool(s.words)), default=None)
        if not spray or (today - spray.day).days not in FOLLOW_UP_DAYS:
            state.set_follow_up(user, None)  # nothing left to ask about, or too late for it to help
            return False
        name = farmer["name"] or ""
        answer = _follow_up_answer(spray, name, today)
        chat = Exchange(Direct(bot, user), can_be_late=False, lite=bool(farmer["lite"]), asked=False)
        try:
            sent = await _send(chat, user, _reply(answer, name, today), today, name)
        except TelegramError as e:  # such as a farmer who blocked the bot: never try again
            log.error("follow-up failed: %s", type(e).__name__)
            state.set_follow_up(user, None)
            return False
        if sent:
            state.set_follow_up(user, None)
            state.set_next(user, today, "look")
            log.info("follow-up sent")
        return sent


def _follow_up_answer(spray: guard.Spray, name: str, today: date) -> advisor.Answer:
    """Code's own words: the day and the medicine from the farmer's record, then the question. The name always fits."""
    n, medicine = advisor.bengali_number((today - spray.day).days), spray.product["product_bn"] if spray.product else "ওষুধ"
    on = advisor.bengali_date(spray.day)
    room = advisor.MAX_SPOKEN - (len(name) + 2 if name else 0)
    sprayed = f"{n} দিন আগে, {on}, {medicine} স্প্রে করেছিলেন।"
    tries = (f"{sprayed} {HOW_IS_IT}", f"{sprayed} {HOW_IS_IT_SHORT}", f"{on} {medicine} দিয়েছিলেন। {HOW_IS_IT_SHORT}",
             f"{n} দিন আগে, {on}, স্প্রে করেছিলেন। {HOW_IS_IT_SHORT}", HOW_IS_IT)
    speak = next(t for t in tries if len(t) <= room)
    return advisor.Answer(speak, FOLLOW_UP_STEP, today, speak=speak, whole=True,
                          sprayed=advisor.Record(spray.said, "", spray.product["product_bn"] if spray.product else "", spray.words))


async def weather_alerts(bot) -> list[int]:
    """Strong gusts forecast for a farmer's village: the storm playbook, their flood-prone plot first, once per storm.

    The alert starts the 48-hour no-spray hold, as a worker's /alert does. Returns who got it.
    """
    sent, forecasts = [], {}
    for farmer in state.consenting():
        user = farmer["telegram_id"]
        place = weather.place_for(user)
        today = state.today(user)
        if not weather.applies(today) or _storm_hold(user, today):
            continue  # on the demo clock without a demo forecast, or already warned for this storm
        if place.key not in forecasts:
            forecasts[place.key] = await weather.forecast(place, today)
        fc = forecasts[place.key]
        if not (fc and fc.gusty()):
            continue
        async with turn[user]:
            farmer = state.profile(user)
            if not (farmer and farmer["consent"]):
                continue
            view = await _look(farmer, today)  # their own space, for their own message
            if await _push(bot, view, village.forecast_alert(view, weather.gust_text(fc), today), today):
                state.set_storm_alert(user, today)
                state.set_next(user, today, "storm")
                sent.append(user)
    return sent


async def _tick(bot) -> None:
    """Runs while the bot does: due follow-ups every TICK seconds, the forecast every WEATHER_EVERY."""
    looked = None
    while True:
        try:
            for farmer in state.waiting_follow_ups():
                await follow_up(bot, farmer["telegram_id"])
            if looked is None or datetime.now(timezone.utc) - looked >= WEATHER_EVERY:
                looked = datetime.now(timezone.utc)
                if who := await weather_alerts(bot):
                    log.info("storm alert from the forecast sent to %s farmers", len(who))
        except Exception as e:  # noqa: BLE001 - one bad round must not stop the next
            log.error("tick failed: %s", type(e).__name__)
        await asyncio.sleep(TICK)


async def failed(_: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("update failed: %s", type(ctx.error).__name__, exc_info=ctx.error)


class HideKeys(logging.Formatter):
    """Last line of defence: no key reaches the log, not even inside a URL or a traceback."""

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for name in SECRETS:
            if os.environ.get(name):
                text = text.replace(os.environ[name], f"<{name}>")
        return text


COMMANDS = (  # the handlers and Telegram's command menu both come from here, so they always match
    ("start", start, "শুরু করুন ও অনুমতি দিন"),
    ("memory", show_memory, "খাতায় কী মনে রেখেছি"),
    ("profile", show_profile, "আপনার প্রোফাইল দেখুন"),
    ("mandi", show_mandi, "বাজারদর (নমুনা দাম)"),
    ("weather", show_weather, "আবহাওয়া ও স্প্রে করার দিন"),
    ("join", join_village, "গ্রামের সঙ্গে যুক্ত হোন"),
    ("lite", toggle_lite, "শুধু লেখা, ভয়েস ছাড়া (কম নেট)"),
    ("forget", ask_forget, "সব তথ্য মুছে ফেলুন"),
    ("date", set_date, "ডেমো তারিখ বদলান"),
    ("village", show_village, "কৃষিকর্মীদের জন্য: গ্রামের খবর"),
    ("alert", send_alert, "কৃষিকর্মীদের জন্য: সতর্কবার্তা পাঠান"),
)


async def _prepare(app: Application) -> None:
    """Runs once when the bot starts."""
    for entry in state.sync_workers(os.environ.get("WORKER_IDS", "")):
        log.warning("WORKER_IDS: could not use %r. Write telegram_id:join_code, with a code that exists.", entry)
    await _set_menu(app)
    if weather.demo():
        log.warning("WEATHER_DEMO=%s: the forecast is made up, and every message says so", weather.demo())
    app.bot_data["tick"] = asyncio.create_task(_tick(app.bot))


async def _stop(app: Application) -> None:
    if tick := app.bot_data.get("tick"):
        tick.cancel()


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
           .get_updates_pool_timeout(10).post_init(_prepare).post_shutdown(_stop).build())
    private = filters.ChatType.PRIVATE  # never in groups: one farmer, one space
    for name, handler, _ in COMMANDS:
        app.add_handler(CommandHandler(name, handler, private))
    app.add_handler(CallbackQueryHandler(pressed, pattern=r"^(?:(?:consent|forget):(?:yes|no)|share:(?:yes|no):\d+)$"))
    app.add_handler(CallbackQueryHandler(tell_more, pattern=r"^more:[0-9a-f]{12}$"))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE
                                   & (filters.VOICE | filters.TEXT & ~filters.COMMAND), heard))
    app.add_handler(MessageHandler(private & filters.UpdateType.MESSAGE
                                   & (filters.PHOTO | filters.Document.IMAGE), seen))
    app.add_error_handler(failed)
    log.info("Chashir Khata is listening")
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
