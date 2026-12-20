# Chashir Khata (চাষির খাতা)

A farm diary that farmers in Bengal can talk to. Send a Bengali voice note to
[@chashir_khata_bot](https://t.me/chashir_khata_bot). It remembers your plots, crops, sprays and damage, and answers with
a short voice note and a text, always with one next step and the date to do it.

Studio1 Buildathon 2026, PS-04 Climate-Resilient Farm Advisory, Path 1. Memory by [Geniffy](https://docs.geniffy.com).

**Who it helps:** small farmers, and the extension workers who advise them.
**What was broken:** advice ignored the farmer's own field, and nobody remembered what was sprayed or which plot was hit.
**What memory changes:** ten days after a spray, the farmer only says "no new spots". The bot already knows the plot,
the crop and the spray, judges the result, and gives the next step.

## What makes Chashir Khata different

- **It remembers this farmer's field.** Plots, crops, sprays and damage stay in the farmer's own Geniffy space, so ten days
  later "the spots are fewer now" is enough to continue.
- **It starts storm advice with the plot that flooded last time.** It recalls past floods and gives a plan plot by plot, not
  one message for the whole district.
- **It knows when to say no.** Before any spray it checks what was last sprayed on that plot, and when. Too soon, or too
  close to harvest, and the farmer hears the date and gets no dose.
- **The model never decides a dose, or when it is safe to spray again.** Doses, waiting days and storm steps come from local files, code does the
  arithmetic, and Gemini's own words are refused if they name a chemical or an amount.

## What it does

- Listens to Bengali voice notes (up to 30 seconds) or typed Bengali, and answers with a voice note of about
  15 seconds. The full advice comes as text.
- Looks at a leaf photo, with or without a caption, for brown spot, blast and sheath blight in paddy.
- Remembers plots, crops, sprays and damage, and picks up where the farmer left off.
- Gives the spray dose per acre and for the farmer's own plot, in bigha, katha or acres.
- Refuses a second spray before its interval is over, and any spray too close to harvest.
- Ends every answer with one next step and its date.
- When the farmer mentions a storm or heavy rain, recalls which plots flooded before and gives a plan that starts there.
- Asks the farmer's name once, calls them by it, and changes it when they say it was wrong.
- Shows the farmer's profile, with their plots, sizes and crops, on `/profile`.

## How one turn works

```
voice note (OGG/Opus) -> ffmpeg -> Sarvam speech to text (or typed Bengali)
  -> Geniffy briefing(cue=farmer's words)
  -> Gemini JSON, checked by code -> short voice note (Sarvam text to speech, 24 kbps) + full text
  -> Geniffy saves the farmer's words (never the bot's reply)
```

A photo is shrunk to a small JPEG without its location data and shown to Gemini twice ([photo.py](photo.py)):

| What the two looks say | What the bot does |
|---|---|
| Both name the same disease with high confidence | gives the dose, and the signs to check before spraying |
| Same disease, but not both sure | says what it might be and asks the farmer to confirm first |
| Unsure, different diseases, or not paddy | no spray advice; asks for a closer daylight photo or a description |

Before a spray goes out, or when the farmer asks whether to spray, [guard.py](guard.py) has the last word. It reads the
farmer's own sentences about sprays and harvest from Geniffy, works out the dates in code ("yesterday", "three days ago",
"12 September"), and compares them with [agronomy.json](agronomy.json). Too soon gives "you sprayed (medicine) on (date), do
not spray again before (next date)" in the voice note and the text, without a dose. Gemini's dates can only add a refusal. If
it is unclear which plot was sprayed, the spray counts for every plot; if memory cannot be read, no spray is advised.

The photo is never stored. Geniffy gets only "farmer sent a photo of (plot)" and the farmer's caption, not the diagnosis.

A storm or heavy rain in the farmer's words takes a different path ([storm.py](storm.py)). The briefing is asked for past
floods and all plots. Gemini points at the memory lines and may reword the steps; code checks both, adds any plot Gemini
left out, puts the plots that flooded or lie low first, and picks the steps from [storm_playbook.json](storm_playbook.json). No spray is ever advised in
that answer. The farmer's own storm reports are saved like everything else they say.

## Where Geniffy is used

All Geniffy code is in [memory.py](memory.py). Each farmer has their own space, `user_<telegram_user_id>`.

| Function | Geniffy call | Used when |
|---|---|---|
| `space_for` | `client.space()` | every call, so farmers never mix |
| `recall` | `briefing(cue=...)` | before every answer, in [bot.py](bot.py) `heard` |
| `remember` | `memories.add(messages=..., said_at=...)` | after every answer, the farmer's words only |
| `correct` | `search()` then `memories.correct()` | the farmer's crop, plot or season changed; the new words are also saved with their date |
| `correct_name` | `search()`, `memories.get()`, then `memories.correct()` | the farmer says their name is different |
| `said_about` | `search()`, then `memories.get()` for the farmer's own sentence | before any spray advice, in [guard.py](guard.py) |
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

## Demo

[DEMO.md](DEMO.md) is the 3-minute script.

## Commands

`/start` consent · `/memory` what it remembers · `/profile` name and plots · `/forget` erase everything · `/date YYYY-MM-DD` demo clock (`/date off` for the real date)

## Safety

- Nothing is processed or stored before the farmer agrees. Use synthetic farmers only.
- Gemini cannot write a dose. It picks an entry in [agronomy.json](agronomy.json) and code adds the product, dose and
  safety. Answers that name a chemical or an amount are refused, and so is a spray too soon after the last one or too close to harvest.
- For two medicines the interval is 10 days. For the brown spot medicine **no source gives an interval**, so the bot
  gives no next date and sends the farmer to the agriculture office for 60 days after a spray. That 60 is this project's own rule.
- The guard reads Bengali sentences with patterns, so an unusual wording can be missed. Geniffy's own reading of the sentence
  is the second check, and Gemini's the third.
- When the farmer asks what they sprayed, Gemini only points at the line in memory. Code checks that the line is there and
  shows the medicine and the farmer's own words.
- Each entry links its source. **An agronomist has not reviewed them yet, so this is a demo and not field advice.**
- **A photo diagnosis is a hint, not a lab-confirmed result.** Brown spot and blast look alike, and Gemini mixed them up
  in our tests. That is why it looks twice and the farmer is always asked to check the signs.
- Plot sizes use 1 bigha = 0.33 acre and 1 bigha = 20 katha (West Bengal). Code does the arithmetic, not Gemini.
- Gemini's free tier has small per-minute and daily limits. A photo uses two or three requests. Past the limit, the bot
  gives a safe answer without spray advice.
- The storm steps link their sources too, where one was found. **The 48-hour wait, starting with low plots, the 10-day
  harvest window and the seed and fertiliser storage step are this project's own rules**, also not reviewed by an agronomist.
- There is no weather feed. The bot reacts to a cyclone warning the farmer mentions and never claims a forecast.
- The voice note is at most 150 characters, plus the farmer's name. Code cuts it at a sentence, and always adds "wear
  gloves and a mask" to a spray. The product, dose, days between sprays, days before harvest and full safety are in the text.
- If speech fails, the answer still comes as text. If memory fails, no spray is advised.
- On a bad network the bot asks the farmer to wait, once per message, and tries again. If there is still no answer, it
  asks them to send the message again later. A reply more than 2 minutes late starts with an apology.

## Tests

```bash
.venv/bin/pytest -m "not live"   # offline
.venv/bin/pytest -s              # also the real APIs, with synthetic farmers that are erased afterwards
```

[tests/test_memory.py](tests/test_memory.py) is the brief's test: write, wait, find it in the briefing, erase.
[tests/test_journey.py](tests/test_journey.py) runs the ten-day story.
[tests/test_storm_live.py](tests/test_storm_live.py) checks that the plot that flooded before is named first.
[tests/test_guard_live.py](tests/test_guard_live.py) checks a spray that is too soon, another plot, and a near harvest.
