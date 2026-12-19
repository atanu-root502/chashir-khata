"""Chashir Khata (চাষির খাতা): a Telegram farm diary that listens, remembers and answers in Bengali."""
import asyncio
import logging
import os
from collections import defaultdict
from datetime import date

from dotenv import load_dotenv
from geniffy import GeniffyError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import NetworkError, TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import advisor
import memory
import photo
import speech
import state

log = logging.getLogger("bot")
KEYS = ("GENIFFY_API_KEY", "TELEGRAM_BOT_TOKEN", "SARVAM_API_KEY", "GEMINI_API_KEY")
turn = defaultdict(asyncio.Lock)  # one thing at a time per farmer, so /forget can't race a save
to_confirm: dict[int, str] = {}  # farmer -> agronomy.json id a photo hinted at, until their next message

WELCOME = ("নমস্কার! আমি চাষির খাতা 🌾\n"
           "আপনার জমি, ফসল, স্প্রে আর ক্ষতির কথা মনে রেখে পরামর্শ দিই।\n\n"
           "রাজি হলে আপনার কথা লেখা করে খাতায় (Geniffy) জমা থাকবে। কথা বোঝা ও উত্তর দেওয়ার জন্য তা "
           "Sarvam আর Google Gemini-তেও যাবে। ছবি পাঠালে তা শুধু Gemini দেখবে, খাতায় জমা থাকবে না। যখন খুশি /forget লিখে সব মুছতে পারবেন।\n"
           "এটি পরীক্ষামূলক: আসল নাম বা ফোন নম্বর বলবেন না।\n\nআপনি কি রাজি?")
AGREED = "ধন্যবাদ! 🎤 মাইক চেপে বলুন: কোন জমিতে কী ফসল, আর কী সমস্যা।"
DECLINED = "ঠিক আছে, কিছুই জমা রাখব না। মত বদলালে /start লিখুন।"
ASK_CONSENT = "আগে আপনার অনুমতি দরকার। /start লিখুন।"
TOO_LONG = "একটু ছোট করে বলুন, ৩০ সেকেন্ডের মধ্যে। 🎤"
NOT_HEARD = "কথাটা বুঝতে পারলাম না। আবার বলুন, বা লিখে পাঠান।"
NOT_SAVED = "⚠️ এই কথাটা খাতায় লেখা গেল না। একটু পরে আবার বলুন।"
PHOTO_TOO_BIG = "ছবিটা খুব বড়। ১০ এমবি-র কম মাপের ছবি পাঠান।"
PHOTO_UNREADABLE = "ছবিটা খুলতে পারলাম না। ফাইল না দিয়ে সাধারণ ছবি হিসেবে আবার পাঠান।"
NETWORK_PROBLEM = "নেটওয়ার্ক সমস্যা, আবার পাঠান"
PLEASE_WAIT = "একটু অপেক্ষা করুন…"
TRY_LATER = "খাতা এখন খোলা যাচ্ছে না। একটু পরে আবার চেষ্টা করুন।"
FORGET_ASK = "আপনার সব কথা চিরকালের মতো মুছে যাবে। মুছে দেব?"
FORGOTTEN = "সব মুছে দিয়েছি। আবার শুরু করতে /start লিখুন।"
KEPT = "ঠিক আছে, কিছু মুছিনি।"


def _buttons(yes: str, no: str, action: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(yes, callback_data=f"{action}:yes"),
                                  InlineKeyboardButton(no, callback_data=f"{action}:no")]])


async def start(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(WELCOME, reply_markup=_buttons("✅ হ্যাঁ, রাজি", "❌ না", "consent"))


async def ask_forget(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(FORGET_ASK, reply_markup=_buttons("🗑 হ্যাঁ, মুছুন", "না, থাক", "forget"))


async def pressed(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    query, user = update.callback_query, update.effective_user.id
    await query.answer()
    action, choice = query.data.split(":")
    async with turn[user]:
        if action == "consent":
            state.set_consent(user, choice == "yes")
            reply = AGREED if choice == "yes" else DECLINED
        elif choice == "no":
            reply = KEPT
        else:
            try:
                await asyncio.to_thread(memory.forget, user)
                state.clear(user)
                to_confirm.pop(user, None)
                reply = FORGOTTEN
            except GeniffyError:
                reply = TRY_LATER
    await query.edit_message_text(reply)


async def show_memory(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user.id
    if not state.has_consent(user):
        await update.message.reply_text(ASK_CONSENT)
        return
    advisor.on_wait.set(_please_wait(update.message))
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        notes = await asyncio.to_thread(memory.context, user)
    except GeniffyError:
        await update.message.reply_text(TRY_LATER)
        return
    shown = await advisor.in_bengali(notes) or notes
    await update.message.reply_text(f"📒 আপনার খাতায় যা আছে:\n\n{shown}"[:4000])


async def set_date(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Demo clock: /date YYYY-MM-DD, /date off to return to the real date, /date to see it."""
    user = update.effective_user.id
    if ctx.args:
        try:
            state.set_today(user, None if ctx.args[0] == "off" else date.fromisoformat(ctx.args[0]))
        except ValueError:
            await update.message.reply_text("এভাবে লিখুন: /date 2026-09-10")
            return
    await update.message.reply_text(f"📅 খাতার তারিখ: {state.today(user).isoformat()}")


async def heard(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """One turn: listen, recall, advise, speak, then save the farmer's own words."""
    message, user = update.message, update.effective_user.id
    async with turn[user]:
        if not state.has_consent(user):
            await message.reply_text(ASK_CONSENT)
            return
        advisor.on_wait.set(_please_wait(message))
        words = await _words(message)
        if not words:
            return
        await message.chat.send_action(ChatAction.RECORD_VOICE)
        today = state.today(user)
        notes, memory_ok = await _recall(user, words)
        hinted = to_confirm.pop(user, None)
        answer = await advisor.advise(notes, words, today, memory_ok, photo.confirm_note(hinted) if hinted else "")
        await _finish(message, user, words, answer, today)


async def seen(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    """One photo turn: look, then advise, ask to confirm, or ask for a better photo. The photo is never kept."""
    message, user = update.message, update.effective_user.id
    async with turn[user]:
        if not state.has_consent(user):
            await message.reply_text(ASK_CONSENT)
            return
        advisor.on_wait.set(_please_wait(message))
        await message.chat.send_action(ChatAction.TYPING)
        jpeg = await _photo(message)
        if not jpeg:
            return
        caption, today = (message.caption or "").strip(), state.today(user)
        notes, memory_ok = await _recall(user, caption or "crop disease on the plot, last spray, plot size")
        to_confirm.pop(user, None)
        sighting = await photo.look(jpeg, caption, notes, today)
        if sighting is None:
            answer = advisor.fallback(today)
        elif sighting.issue is None:
            answer = photo.ask_again(today)
        elif not sighting.sure:
            to_confirm[user] = sighting.issue
            answer = photo.ask_to_confirm(sighting.issue, today)
        else:
            answer = await advisor.advise(notes, caption or "(ছবি পাঠিয়েছি)", today, memory_ok,
                                          photo.sure_note(sighting), only=sighting.issue)
            if answer.treatment:
                answer.advice += " " + photo.check_signs_first(sighting.issue)
        if not caption:
            answer.changed = "none"  # a photo alone never corrects what the farmer said
        await _finish(message, user, photo.record(caption), answer, today)


def _please_wait(message):
    """Ask the farmer to wait, once per message however many retries there are."""
    told = False

    async def tell() -> None:
        nonlocal told
        if told:
            return
        told = True
        try:
            await message.reply_text(PLEASE_WAIT)
        except TelegramError as e:  # never lose the answer over this
            log.warning("could not send the wait message: %s", type(e).__name__)
    return tell


async def _recall(user: int, cue: str) -> tuple[str, bool]:
    try:
        return await asyncio.to_thread(memory.recall, user, cue), True
    except GeniffyError:
        return "Memory is unavailable.", False


async def _finish(message, user: int, words: str, answer: advisor.Answer, today: date) -> None:
    try:
        await _reply(message, answer, today)
    finally:  # the farmer's words are kept even if Telegram drops the reply
        await _save(message, user, words, answer, today)


async def _photo(message) -> bytes | None:
    file = message.photo[-1] if message.photo else message.document  # the last size is the largest
    if (file.file_size or 0) > photo.MAX_BYTES:
        await message.reply_text(PHOTO_TOO_BIG)
        return None
    image = await _download(message, file)
    if image is None:
        return None
    try:
        return await photo.shrink(image)
    except photo.PhotoError as e:
        log.error("photo unreadable: %s", e)
        await message.reply_text(PHOTO_UNREADABLE)
        return None


async def _download(message, file) -> bytes | None:
    """Fetch a voice note or photo, trying twice. If the network fails both times, ask the farmer to send it again."""
    for last_try in (False, True):
        try:
            return bytes(await (await file.get_file()).download_as_bytearray())
        except NetworkError as e:  # TimedOut is one of these
            log.warning("telegram download failed: %s%s", type(e).__name__, "" if last_try else ", retrying once")
    await message.reply_text(NETWORK_PROBLEM)
    return None


async def _words(message) -> str | None:
    if message.text:
        return message.text.strip()
    if message.voice.duration > speech.MAX_SECONDS:
        await message.reply_text(TOO_LONG)
        return None
    ogg = await _download(message, message.voice)
    if ogg is None:
        return None
    try:
        words = await speech.transcribe(ogg)
    except speech.SpeechError as e:
        log.error("speech to text failed: %s", e)
        words = ""
    if not words:
        await message.reply_text(NOT_HEARD)
    return words


async def _reply(message, answer: advisor.Answer, today: date) -> None:
    spoken = answer.spoken(today)
    try:
        ogg = await speech.speak(spoken)
    except speech.SpeechError as e:
        log.error("text to speech failed: %s", e)
        await message.reply_text(spoken)  # better to read it than to get nothing
        return
    await message.reply_voice(ogg)
    await message.reply_text(answer.line(today))


async def _save(message, user: int, words: str, answer: advisor.Answer, today: date) -> None:
    try:
        if answer.changed != "none" and answer.old_fact:
            fixed = await asyncio.to_thread(memory.correct, user, answer.old_fact, words, today)
            log.info("%s changed, old fact %s", answer.changed, "corrected" if fixed else "not found")
        await asyncio.to_thread(memory.remember, user, words, today)
    except GeniffyError:
        await message.reply_text(NOT_SAVED)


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
           .get_updates_pool_timeout(10).build())
    private = filters.ChatType.PRIVATE  # never in groups: one farmer, one space
    app.add_handler(CommandHandler("start", start, private))
    app.add_handler(CommandHandler("memory", show_memory, private))
    app.add_handler(CommandHandler("forget", ask_forget, private))
    app.add_handler(CommandHandler("date", set_date, private))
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
