# Chashir Khata (চাষির খাতা)

A farm diary that farmers in Bengal can talk to. Send a Bengali voice note to
[@chashir_khata_bot](https://t.me/chashir_khata_bot). It remembers your plots, crops, sprays and damage, and answers by
voice with one next step and the date to do it.

Studio1 Buildathon 2026, PS-04 Climate-Resilient Farm Advisory, Path 1. Memory by [Geniffy](https://docs.geniffy.com).

**Who it helps:** small farmers, and the extension workers who advise them.
**What was broken:** advice ignored the farmer's own field, and nobody remembered what was sprayed or which plot was hit.
**What memory changes:** ten days after a spray, the farmer only says "no new spots". The bot already knows the plot,
the crop and the spray, judges the result, and gives the next step.

## What it does

- Listens to Bengali voice notes (up to 30 seconds) or typed Bengali, and answers by voice with one line of text.
- Looks at a leaf photo, with or without a caption, for brown spot, blast and sheath blight in paddy.
- Remembers plots, crops, sprays and damage, and picks up where the farmer left off.
- Gives the spray dose per acre and for the farmer's own plot, in bigha, katha or acres.
- Ends every answer with one next step and its date.
- Asks the farmer's name once, calls them by it, and changes it when they say it was wrong.
- Shows the farmer's profile, with their plots, sizes and crops, on `/profile`.

## How one turn works

```
voice note (OGG/Opus) -> ffmpeg -> Sarvam speech to text (or typed Bengali)
  -> Geniffy briefing(cue=farmer's words)
  -> Gemini JSON, checked by code -> Sarvam text to speech -> 24 kbps voice note + one line of text
  -> Geniffy saves the farmer's words (never the bot's reply)
```

A photo is shrunk to a small JPEG without its location data and shown to Gemini twice ([photo.py](photo.py)):

| What the two looks say | What the bot does |
|---|---|
| Both name the same disease with high confidence | gives the dose, and the signs to check before spraying |
| Same disease, but not both sure | says what it might be and asks the farmer to confirm first |
| Unsure, different diseases, or not paddy | no spray advice; asks for a closer daylight photo or a description |

The photo is never stored. Geniffy gets only "farmer sent a photo of (plot)" and the farmer's caption, not the diagnosis.

## Where Geniffy is used

All Geniffy code is in [memory.py](memory.py). Each farmer has their own space, `user_<telegram_user_id>`.

| Function | Geniffy call | Used when |
|---|---|---|
| `space_for` | `client.space()` | every call, so farmers never mix |
| `recall` | `briefing(cue=...)` | before every answer, in [bot.py](bot.py) `heard` |
| `remember` | `memories.add(messages=..., said_at=...)` | after every answer, the farmer's words only |
| `correct` | `search()` then `memories.correct()` | the farmer's crop, plot or season changed; the new words are also saved with their date |
| `correct_name` | `search()`, `memories.get()`, then `memories.correct()` | the farmer says their name is different |
| `context` | `context()` | `/memory` |
| `forget` | `forget_space()` | `/forget`, after a confirmation |

The briefing goes into the prompt inside `<memory>` tags, as notes and not instructions: [advisor.py](advisor.py) `_prompt`.
Geniffy errors are logged with their X-Request-ID.

[state.py](state.py) keeps one small row per farmer in a local SQLite file: name, consent, demo date, when they were last
here, and their plots. It is only a cache for `/profile`; Geniffy is the memory, and advice never uses a size or crop from the
cache. `/forget` erases both.

## Run it

Needs Python 3.11+ and ffmpeg.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then fill in the four keys
.venv/bin/python bot.py
```

It uses long polling, so it needs no public URL. Run only one copy at a time.

## Demo (about 3 minutes)

1. `/start`, then tap **হ্যাঁ, রাজি**. The bot asks your name: say or type a made-up one, such as "রহিমদা".
2. `/date 2026-09-10`. Say: "আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় ছোট গোল তিলের মতো বাদামি দাগ, মাঝখানটা ধূসর, চারপাশে হলুদ।"
   The bot advises a spray.
3. Say which product you sprayed today. **Save** is done; give Geniffy up to a minute to learn it.
4. Stop and restart the bot. `/date 2026-09-20`. This is the **return**, ten days later.
5. Say: "নতুন পাতায় আর দাগ নেই। এবার কী করব?" The bot **retrieves** the spray and **continues** with the next step.
6. Send a close photo of one leaf, with a caption such as "নদীর ধারের জমির পাতা". If the bot asks you to confirm the
   signs, say "হ্যাঁ, মিলছে" to get the dose for your 2 bigha. Do this before step 3 or after `/forget`: the bot will
   not advise a second spray soon after the first.
7. `/memory` shows what it knows. `/forget` erases it.

## Commands

`/start` consent · `/memory` what it remembers · `/profile` name and plots · `/forget` erase everything · `/date YYYY-MM-DD` demo clock (`/date off` for the real date)

## Safety

- Nothing is processed or stored before the farmer agrees. Use synthetic farmers only.
- Gemini cannot write a dose. It picks an entry in [agronomy.json](agronomy.json) and code adds the product, dose and
  safety. Answers that name a chemical or an amount are refused, and so is a spray too soon after the last one or too close to harvest.
- Each entry links its source. **An agronomist has not reviewed them yet, so this is a demo and not field advice.**
- **A photo diagnosis is a hint, not a lab-confirmed result.** Brown spot and blast look alike, and Gemini mixed them up
  in our tests. That is why it looks twice and the farmer is always asked to check the signs.
- Plot sizes use 1 bigha = 0.33 acre and 1 bigha = 20 katha (West Bengal). Code does the arithmetic, not Gemini.
- Gemini's free tier has small per-minute and daily limits. A photo uses two or three requests. Past the limit, the bot
  gives a safe answer without spray advice.
- There is no weather feed. The bot reacts to a cyclone warning the farmer mentions and never claims a forecast.
- If speech fails, the answer is sent as text. If memory fails, no spray is advised.
- On a bad network the bot asks the farmer to wait, once per message, and tries again. If there is still no answer, it
  asks them to send the message again later. A reply more than 2 minutes late starts with an apology.

## Tests

```bash
.venv/bin/pytest -m "not live"   # offline
.venv/bin/pytest -s              # also the real APIs, with synthetic farmers that are erased afterwards
```

[tests/test_memory.py](tests/test_memory.py) is the brief's test: write, wait, find it in the briefing, erase.
[tests/test_journey.py](tests/test_journey.py) runs the ten-day story.
