# Demo (about 3 minutes)

Each answer is a short voice note and one line to read. **🔊 বিস্তারিত শুনুন** under the line plays the rest. Use synthetic farmers only: the names here are made up.

1. `/forget`, then confirm, to start clean.
2. `/start`, then tap **হ্যাঁ, রাজি**.
3. The bot asks your name. Say or type "সুশীল বিশ্বাস". From now on it calls you that.
4. `/date 2026-09-10`.
5. Say: "আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় ছোট গোল তিলের মতো বাদামি দাগ, মাঝখানটা ধূসর, চারপাশে হলুদ।"
   The voice note says what it is, when to spray, and to wear gloves and a mask. There is one line to read, and a
   **🏪 দোকানে দেখান** card with the packet's name and the amount for 2 bigha, to show to the dealer.
   **Tap 🔊 বিস্তারিত শুনুন**: the second voice note says the product, the dose for 2 bigha, when it may be repeated, the days
   to wait before harvest, and the safety advice. Nothing has to be read. Tap before changing `/date`: a dose is only for its own day.
6. Send a close photo of one leaf, with the caption "নদীর ধারের জমির পাতা". If the bot asks you to confirm the signs, say
   "হ্যাঁ, মিলছে" to get the card and the dose.
7. Say: "আজ নদীর ধারের জমিতে অ্যাজক্সিস্ট্রবিন আর ট্রাইসাইক্লাজোল মেশানো ওষুধ স্প্রে করেছি।" This is the **save**.
8. Wait 1 minute while Geniffy learns it. Then stop the bot with Ctrl-C and start it again: `.venv/bin/python -m src.app.bot`
   (`.venv/bin/python bot.py` does the same).
9. `/date 2026-09-20`. This is the **return**, ten days later.
10. Say: "কবে স্প্রে করেছিলাম আর কী ওষুধ দিয়েছিলাম? দাগ এখন কমেছে।" The bot **retrieves** the spray, names the
    medicine and the date from the diary, and **continues** with the next step. Code adds the name from memory; Gemini
    may not write chemical names.
11. `/memory` says in one voice note what it knows, with one line for the next step. Tap the button to hear more, the medicine
    included. The whole diary in writing is on `/lite`, then `/memory` (send `/lite` again to get the voice back).
12. Say: "আমার নাম আসলে সুশীল কুমার বিশ্বাস।" Then `/profile` shows the new name and the plot.
13. `/forget`, then confirm. It erases the memory and the profile.

## Optional: the storm step (about 40 seconds more)

Do the first part on day one, before step 8, so that Geniffy learns it during the same 1-minute wait.

- After step 7, still on `/date 2026-09-10`, say: "আমার রাস্তার পাশের এক বিঘা জমিতেও স্বর্ণ ধান।" Then say: "গত বছর আইলায়
  নদীর ধারের জমি ডুবে গিয়েছিল". The second plot is there so that you can see which one comes first.
- After step 11, on `/date 2026-09-20`, say: "ঝড়ের খবর শুনেছি". The bot names the **riverside plot first**, because memory
  says it flooded, and the one line to read starts with it too. Tap the button: it quotes your own sentence about Aila and says the steps in
  order: open the drains, cut paddy that is ripe, no spray or fertiliser until 48 hours after the storm, keep seed and fertiliser dry.

## Optional: the spray guard step (about 40 seconds more)

Do this after step 11. It uses the plot by the road.

- On `/date 2026-09-20`, say: "আজ রাস্তার পাশের জমিতে প্রপিকোনাজোল স্প্রে করেছি।" Wait 1 minute.
- `/date 2026-09-23`, then say: "রাস্তার পাশের জমিতে জলের কাছে খোলে সাপের চামড়ার মতো ছোপ। আবার স্প্রে করব?" The bot says
  by voice: "আপনি ২০ সেপ্টেম্বর তারিখে প্রপিকোনাজোল দিয়েছেন, ৩০ সেপ্টেম্বর এর আগে আবার দেবেন না।" There is no dose.
- Say: "নদীর ধারের জমির ধান কাটব ১৫ দিন পরে। স্প্রে করব?" It refuses, because harvest is too close.

## Stretch: the village view for extension workers (about 60 seconds more)

Get ready before recording:

1. `.venv/bin/python scripts/seed_demo.py` makes the village "গোসাবা কৃষক সংঘ" with three made-up farmers. It takes under a minute.
2. Send `/village` to the bot. It answers with your Telegram ID.
3. Put `WORKER_IDS=<your id>:GOSABA` in `.env` and restart the bot.

Then, as the worker:

- `/date 2026-09-20`, then `/village`. Two farmers have an overdue follow-up (⏰), and two have a plot that flooded or lies low (🌊).
  Point out that each block comes from that farmer's own memory space.
- `/alert cyclone কাল বিকেলে ঝড় আসতে পারে`. The made-up farmers have no Telegram, so the bot shows what each would hear and read. Every
  alert starts with a different plot: the riverside one, the one by the road, the one by the canal.
- `/alert mandi`. Prices are **simulated**, and each message says so. Only farmers who grow a crop that moved by more than 5% are in it.

To show a real alert arriving, use a second phone as a farmer: `/start`, agree, then `/join GOSABA`. Run `/village` before tapping
**হ্যাঁ, পারবেন** and that farmer is missing; run it after and they are there. Then send the cyclone alert.
Do this last: for two days on the demo clock after a storm alert, that farmer gets no spray advice.
