# Chashir Khata (চাষির খাতা)

A farm diary that farmers in Bengal can talk to. Send a Bengali voice note to
[@chashir_khata_bot](https://t.me/chashir_khata_bot). It remembers your plots, crops, sprays and damage, and answers with
a short voice note and one line to read: the next step and the date to do it.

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
  15 seconds and one line of text. A button plays the rest.
- Looks at a leaf photo, with or without a caption, for brown spot, blast and sheath blight in paddy.
- Remembers plots, crops, sprays and damage, and picks up where the farmer left off.
- Gives the spray dose per acre and for the farmer's own plot, in bigha, katha or acres.
- Refuses a second spray before its interval is over, and any spray too close to harvest.
- Ends every answer with one next step and its date.
- When the farmer mentions a storm or heavy rain, recalls which plots flooded before and gives a plan that starts there.
- Asks the farmer's name once, calls them by it, and changes it when they say it was wrong.
- Shows the farmer's profile, with their plots, sizes and crops, on `/profile`.
- Gives an extension worker a view of their own village, and personal storm and price alerts, for farmers who agreed to share.
- Shows mandi prices on `/mandi`. **These are simulated sample data**, and every text and voice note says so.

## Minimal reading

The brief asks for "Bengali, by voice or with minimal reading". A farmer who can't read gets everything by ear.

| What the farmer gets | When | What is in it |
|---|---|---|
| Voice note, at most 150 characters | always | their name, the diagnosis, the next step and its day; with a spray also "wear gloves and a mask" |
| One line of text | always | `👉 <next step> — <date>` |
| `🏪 দোকানে দেখান` card | with a spray | the name on the packet and the amount for their plot, to show to the dealer |
| Second voice note, at most 350 characters | on a tap on **🔊 বিস্তারিত শুনুন** | product, dose for their plot, days between sprays and before harvest, spoken safety |

- Storm plans, spray refusals, `/memory` and worker alerts work the same way: short voice note, one line, and the button for more.
- Product, dose, waiting days and safety come from [agronomy.json](src/server/agronomy.json), in the card and the second voice note too.
  When 350 characters are too few, code leaves out whole optional parts, never the dose or the safety.
- Code checks that the first voice note says the right day, and says it itself if Gemini left it out or named another.
- The second voice note is made only on the first tap and then reused. Its text is only in the bot's memory, because replies
  are never stored, so a button from before a restart asks the farmer to ask again.
- A dose can be played only on the day it was given, and not after a storm alert. Later, the farmer has to ask again, so the timing is checked again.
- If speech fails, the full text is sent, so no advice is lost. `/lite` always sends the full text, without voice.

Tests: [tests/test_minimal.py](tests/test_minimal.py).

## Architecture

[![A farmer's voice note goes through Sarvam, the guardrails, a Geniffy briefing, Gemini and agronomy.json, and comes back as a voice note and a shop card. Each farmer has their own Geniffy space. A village worker's view opens only the spaces of farmers in the same village who agreed.](docs/architecture.png)](docs/architecture.png)

Drawn by [docs/architecture.py](docs/architecture.py). The same in text, with the files that do each part (`bot.py` is in `src/app/`, `memory.py` in
`src/memory/`, the rest in `src/server/`):

```
 farmer (Telegram)                                  extension worker (Telegram)
   voice, text, photo, /join, /mandi                  /village, /alert cyclone, /alert mandi
          |                                                     |
          v                                                     v
 +---------------------------------- bot.py ----------------------------------------+
 | guardrails.py: consent, cleaning, length | last check on everything that is sent |
 +-------+----------------------------------------------------------+---------------+
         |                                                          |
         v                                                          v
 advisor.py, storm.py, guard.py, photo.py              state.shared_farmers(worker)
   Gemini picks ids, code adds the doses                 SQLite: same village AND both consents
   from agronomy.json, storm_playbook.json                          |
         |                                                          v  one farmer at a time
         |                                             village.py: look() -> one View per farmer
         |                                               no Gemini; storm_playbook.json, mandi_prices.json
         v                                                          |
 +------------------------------- memory.py (Geniffy) --------------+---------------+
 |  [user_1: own space]      [user_2: own space]      [user_3: own space]      ...  |
 +----------------------------------------------------------------------------------+
         Sarvam: speech to text and text to speech, for farmers and for alerts
```

## Project structure

```
chashir-khata/
├── README.md
├── DEMO.md                     the 3-minute demo script
├── BRIEF.md                    the buildathon brief
├── bot.py                      starts the bot, the same as python -m src.app.bot
├── requirements.txt
├── pytest.ini
├── .env.example                copy to .env and fill in the keys
├── src/
│   ├── memory/
│   │   └── memory.py           the only code that talks to Geniffy
│   ├── app/
│   │   └── bot.py              the Telegram bot: handlers, commands, buttons, sending
│   └── server/
│       ├── advisor.py          Gemini's JSON, checked; the answer in all its forms
│       ├── guard.py            no spray too soon, none near harvest
│       ├── guardrails.py       rules for everything that comes in and goes out
│       ├── photo.py            leaf photos
│       ├── speech.py           Sarvam speech to text and text to speech
│       ├── storm.py            storm plans, the plot that flooded first
│       ├── village.py          what a village worker sees, and the alerts
│       ├── mandi.py            mandi prices
│       ├── state.py            local SQLite: consent, profile, villages
│       ├── agronomy.json       products, doses, waiting days, safety
│       ├── banned_pesticides.json
│       ├── storm_playbook.json
│       └── mandi_prices.json   simulated sample data
├── scripts/
│   └── seed_demo.py            a demo village with three made-up farmers
├── docs/
│   ├── architecture.png
│   └── architecture.py         draws it
└── tests/                      offline tests, and live ones that use the real APIs
```

The bot also makes `state.sqlite3` in the project folder. It and `.env` are never committed.

## How one turn works

```
voice note (OGG/Opus) -> ffmpeg -> Sarvam speech to text (or typed Bengali)
  -> Geniffy briefing(cue=farmer's words)
  -> Gemini JSON, checked by code -> short voice note (Sarvam text to speech, 24 kbps) + one line of text
  -> on a tap: second voice note with the dose and safety
  -> Geniffy saves the farmer's words (never the bot's reply)
```

A photo is shrunk to a small JPEG without its location data and shown to Gemini twice ([photo.py](src/server/photo.py)):

| What the two looks say | What the bot does |
|---|---|
| Both name the same disease with high confidence | gives the dose, and the signs to check before spraying |
| Same disease, but not both sure | says what it might be and asks the farmer to confirm first |
| Unsure, different diseases, or not paddy | no spray advice; asks for a closer daylight photo or a description |

Before a spray goes out, or when the farmer asks whether to spray, [guard.py](src/server/guard.py) has the last word. It reads the
farmer's own sentences about sprays and harvest from Geniffy, works out the dates in code ("yesterday", "three days ago",
"12 September"), and compares them with [agronomy.json](src/server/agronomy.json). Too soon gives "you sprayed (medicine) on (date), do
not spray again before (next date)" in the voice note, without a dose. Gemini's dates can only add a refusal. If
it is unclear which plot was sprayed, the spray counts for every plot; if memory cannot be read, no spray is advised.

The photo is never stored. Geniffy gets only "farmer sent a photo of (plot)" and the farmer's caption, not the diagnosis.

A storm or heavy rain in the farmer's words takes a different path ([storm.py](src/server/storm.py)). The briefing is asked for past
floods and all plots. Gemini points at the memory lines and may reword the steps; code checks both, adds any plot Gemini
left out, puts the plot that the farmer's own sentences say flooded or lies low first, and picks the steps from [storm_playbook.json](src/server/storm_playbook.json). No spray is ever advised in
that answer. The farmer's own storm reports are saved like everything else they say.

## Villages and tenant isolation

A tenant is one village or farmer group (FPO). [state.py](src/server/state.py) keeps `tenants(id, name, join_code)`,
`workers(telegram_id, tenant_id)`, and each farmer's `tenant_id` and `share_with_worker`.

- **Two separate consents.** The first is for the diary. `/join <code>` only links the farmer to the village, then asks in Bengali
  whether the worker may see them. The default is no. `/join` changes it at any time, and moving to another village sets it back to no.
- **One space per farmer, always.** There is no village space in Geniffy. A worker's view is built by reading each sharing
  farmer's own space, one after another. Nothing is merged or written back.
- **One way in.** `state.shared_farmers()` is the only path from a worker to a farmer. It needs the same village and both
  consents, so the space of anyone else is not even opened. It is asked again before each farmer is read, shown or
  messaged, so a "no" counts at once. What a worker already saw stays in their Telegram chat.
- **Workers come from `WORKER_IDS` in `.env`** (`telegram_id:join_code`) and are read when the bot starts. Take someone off the
  list and restart, and their access ends. One worker belongs to one village.
- **What a worker sees:** name, plots, crops, last spray, the sentences about damage, and the next step that is due. Not the
  Telegram ID, the rest of the diary, or the bot's answers.

| Isolation rule | Test in [tests/test_village.py](tests/test_village.py) |
|---|---|
| A worker can't see another village, or a farmer who did not agree | `test_a_worker_sees_only_sharing_farmers_of_their_own_village` |
| Nor send them an alert | `test_an_alert_reaches_only_sharing_farmers_of_the_workers_village` |
| Spaces are read one by one and never mixed | `test_spaces_are_read_one_by_one_and_never_mixed` |
| Joining does not share | `test_joining_never_shares_by_itself` |
| Both consents are needed | `test_both_consents_are_needed_each_on_its_own` |
| A farmer can withdraw, also while the view is being built | `test_a_farmer_can_withdraw_at_any_moment`, `test_a_no_while_the_others_are_being_read_still_counts` |
| Anyone who is not a worker gets nothing | `test_someone_who_is_not_a_worker_gets_nothing` |

**Alerts.** `/alert cyclone <text>` sends each sharing farmer the steps from the storm playbook, starting with their own plot that
flooded or lies low. The worker's text (at most 100 characters, so that it can be heard whole) is quoted behind the button, and refused if it is not Bengali or names a chemical or a dose. For two days
after it, those farmers get no spray advice. `/alert mandi` goes out only when a price moved by more than 5%, and only to farmers who grow that crop.

Limits:

- Crops, sprays and damage are found in the farmer's sentences with patterns, so an unusual wording can be missed.
- A step is marked overdue when its date has passed. The bot can't know that the farmer did it without saying so.
- The bot's operator runs the database and the Geniffy key, so isolation protects farmers from workers, not from the operator.

**Demo data.** `.venv/bin/python scripts/seed_demo.py` makes the village "গোসাবা কৃষক সংঘ" (code `GOSABA`) with three made-up farmers;
`--remove` erases the farmers. Their IDs are negative, which no Telegram user has, so alerts to them are never sent. The worker sees a sample instead.

## Guardrails

Everything a farmer sends and everything they get passes through [guardrails.py](src/server/guardrails.py). The tests are in
[tests/test_guardrails.py](tests/test_guardrails.py) unless another file is named.

| Rule | Where | Test |
|---|---|---|
| **Input** | | |
| Nothing is read, sent on or stored before consent | `may_process` | `test_the_consent_gate_comes_before_everything` |
| Text and captions at most 500 characters | `MAX_TEXT` | `test_long_text_is_refused_and_not_stored` |
| Voice notes at most 30 seconds | `MAX_VOICE` | `test_voice_notes_are_at_most_30_seconds` |
| Control and hidden characters removed; a line break can't fake a memory line | `clean` | `test_control_and_hidden_characters_are_removed_...`, `test_a_line_break_cannot_fake_...` |
| Phone numbers, 12-digit IDs and emails replaced before Gemini and before `remember()` | `redact` | `test_phone_numbers_ids_and_emails_are_redacted`, `test_private_numbers_never_reach_gemini_or_geniffy` |
| "Ignore previous instructions" and the like are noticed and stay plain farmer words | `is_injection`, `farmer_words` | `test_instructions_for_the_model_...`, `test_an_injection_is_answered_as_farm_talk_...` |
| Off-topic or abusive: polite Bengali redirect, nothing stored | `is_off_topic`, `is_abuse` | `test_off_topic_messages_get_a_polite_redirect_...` |
| Memory goes to Gemini only inside `<memory>` tags, as notes | `memory_notes` | `test_memory_always_reaches_gemini_inside_memory_tags_as_notes` |
| **Output** | | |
| Gemini's JSON is checked against its schema | `validate` | `test_json_that_does_not_fit_the_schema_is_refused` |
| No chemical name or amount in Gemini's words; code adds them from `agronomy.json` | `check_model_text` | `test_the_model_may_not_name_...`, [test_advisor.py](tests/test_advisor.py) |
| No banned pesticide, in Gemini's words, in a reply, or in `agronomy.json` | `banned`, [banned_pesticides.json](src/server/banned_pesticides.json) | `test_every_banned_name_is_found_...`, `test_the_bot_does_not_start_with_a_banned_product` |
| No second spray too soon, none near harvest | [guard.py](src/server/guard.py) | [test_guard.py](tests/test_guard.py) |
| Voice note at most 150 characters, name and apology included | `voice` | `test_the_whole_voice_note_is_at_most_150_characters_...` |
| Second voice note at most 350 characters, with the dose and safety always in it | `fit`, `Answer.details` | `test_the_second_voice_note_never_drops_the_dose_or_the_safety` in [test_minimal.py](tests/test_minimal.py) |
| The voice note says the right day | `says_day` | `test_the_first_voice_note_says_the_right_day_...` in [test_minimal.py](tests/test_minimal.py) |
| A dose behind a button expires with its day | `_dose_expired` | `test_a_dose_is_only_for_its_own_day` in [test_minimal.py](tests/test_minimal.py) |
| Replies are in Bengali script | `is_bengali`, `outgoing` | `test_only_bengali_script_counts_as_bengali` |
| Every reply to a message ends with one next step and its date | `ends_with_step`, `fill_next_step` | `test_a_missing_next_step_or_date_gets_the_default`, `test_every_kind_of_answer_ends_with_the_step` |
| Nothing skips the last check | `outgoing` | `test_everything_sent_to_telegram_goes_through_the_last_check` |

What they do not cover:

- Sarvam hears the original voice note. Private numbers are removed from its transcript, before any other service sees it.
- Gemini decides what is off-topic, but a message with a farm word such as "জমি" or "ধান" is never turned away.
- Command answers and short notices ("send it again") have no dated step.
- `/memory` is a translation of the farmer's own diary, so it may name a medicine they said they used.
- The banned list is the government's list of 31.03.2024, read from a trade-press copy because the official file could not
  be downloaded. Check it against the official one before real use.

## Low bandwidth

- `/lite` sends the full answer as text and no voice. The choice is kept in the profile. A long spray answer is about 2 KB of text.
- Without `/lite`, the second voice note costs data only when the farmer taps for it. In a live spray answer the first note was
  26 KB and the second 68 KB.
- Voice notes are mono Opus at 24 kbps. Measured on a real reply: 27 KB for 9.4 seconds, or 2.9 KB a second, so
  **a 15-second reply is about 43 KB**.
- The bot resizes photos to at most 1280 pixels before uploading them to Gemini: test images of 2 to 9 MB became 0.2 to 0.45 MB.
  This saves the bot's upload. On the farmer's side, send a leaf as a photo and not as a file, so that Telegram shrinks it on the phone.
- The log has the size of every reply and resized photo, never their content. Telegram's own overhead is not counted.

## Where Geniffy is used

All Geniffy code is in [src/memory/memory.py](src/memory/memory.py). Each farmer has their own space, `user_<telegram_user_id>`.

| Function | Geniffy call | Used when |
|---|---|---|
| `space_for` | `client.space()` | every call, so farmers never mix |
| `recall` | `briefing(cue=...)` | before every answer, in [bot.py](src/app/bot.py) `heard` |
| `remember` | `memories.add(messages=..., said_at=...)` | after every answer, the farmer's words only |
| `correct` | `search()` then `memories.correct()` | the farmer's crop, plot or season changed; the new words are also saved with their date |
| `correct_name` | `search()`, `memories.get()`, then `memories.correct()` | the farmer says their name is different |
| `said_about` | `search()`, then `memories.get()` for the farmer's own sentence | before any spray advice, in [guard.py](src/server/guard.py) |
| `everything_said` | `memories.iter()`, then `memories.get()` | `/village` and `/alert`, one sharing farmer at a time |
| `context` | `context()` | `/memory` |
| `forget` | `forget_space()` | `/forget`, after a confirmation |

The briefing goes into the prompt inside `<memory>` tags, as notes and not instructions: [advisor.py](src/server/advisor.py) `_prompt`.
Geniffy errors are logged with their X-Request-ID.

[state.py](src/server/state.py) keeps one small row per farmer in a local SQLite file: name, consent, demo date, when they were last
here, whether they chose `/lite`, their plots, their village and whether they share, when their next step is due, and the
last storm alert. Geniffy is the memory: advice never uses a size or crop from this file. `/forget` erases both. The same
file holds the villages and their workers.

## Run it

Needs Python 3.11+ and ffmpeg.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then fill in the four keys
.venv/bin/python -m src.app.bot
```

Run it from the project folder. `.venv/bin/python bot.py` does the same.

It uses long polling, so it needs no public URL. Run only one copy at a time.

## Demo

[DEMO.md](DEMO.md) is the 3-minute script.

## Commands

`/start` consent · `/memory` what it remembers · `/profile` name and plots · `/lite` text only, no voice (send it again to undo) · `/mandi` sample prices · `/join <code>` link to a village and choose whether to share · `/forget` erase everything · `/date YYYY-MM-DD` demo clock (`/date off` for the real date)

For extension workers: `/village` their farmers who share · `/alert cyclone <text>` · `/alert mandi`

## Safety

- Nothing is processed or stored before the farmer agrees. Use synthetic farmers only.
- Gemini cannot write a dose. It picks an entry in [agronomy.json](src/server/agronomy.json) and code adds the product, dose and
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
- The voice note is at most 150 characters in all. Code cuts it at a sentence, and always adds "wear
  gloves and a mask" to a spray. The product, dose, days between sprays, days before harvest and safety are in the second voice note.
- If speech fails, the full answer comes as text. If memory fails, no spray is advised.
- On a bad network the bot asks the farmer to wait, once per message, and tries again. If there is still no answer, it
  asks them to send the message again later. A reply more than 2 minutes late starts with an apology.

## Tests

```bash
.venv/bin/pytest -m "not live"   # offline
.venv/bin/pytest -s              # also the real APIs, with synthetic farmers that are erased afterwards
```

[tests/test_structure.py](tests/test_structure.py) checks that both start commands work, that only `src/memory/` uses Geniffy, and that every link here leads somewhere.
[tests/test_memory.py](tests/test_memory.py) is the brief's test: write, wait, find it in the briefing, erase.
[tests/test_journey.py](tests/test_journey.py) runs the ten-day story.
[tests/test_storm_live.py](tests/test_storm_live.py) checks that the plot that flooded before is named first.
[tests/test_guardrails_live.py](tests/test_guardrails_live.py) checks off-topic talk, an injection and the size of a real reply.
[tests/test_minimal_live.py](tests/test_minimal_live.py) plays a spray answer, its button, a refusal and `/memory`.
[tests/test_village_live.py](tests/test_village_live.py) seeds a village and checks the worker's view and a storm alert.
[tests/test_guard_live.py](tests/test_guard_live.py) checks a spray that is too soon, another plot, and a near harvest.
