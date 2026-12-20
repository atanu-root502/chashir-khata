# Demo (about 3 minutes)

Each answer is a short voice note, then a text with the details. Use synthetic farmers only: the names here are made up.

1. `/forget`, then confirm, to start clean.
2. `/start`, then tap **হ্যাঁ, রাজি**.
3. The bot asks your name. Say or type "সুশীল বিশ্বাস". From now on it calls you that.
4. `/date 2026-09-10`.
5. Say: "আমার নদীর ধারের দুই বিঘা জমিতে স্বর্ণ ধান। পাতায় ছোট গোল তিলের মতো বাদামি দাগ, মাঝখানটা ধূসর, চারপাশে হলুদ।"
   The voice note says what it is, when to spray, and to wear gloves and a mask. The text has the product, the dose for
   2 bigha, when it may be repeated, the days to wait before harvest, and the full safety advice.
6. Send a close photo of one leaf, with the caption "নদীর ধারের জমির পাতা". If the bot asks you to confirm the signs, say
   "হ্যাঁ, মিলছে" to get the dose.
7. Say: "আজ নদীর ধারের জমিতে অ্যাজক্সিস্ট্রবিন আর ট্রাইসাইক্লাজোল মেশানো ওষুধ স্প্রে করেছি।" This is the **save**.
8. Wait 1 minute while Geniffy learns it. Then stop and restart the bot.
9. `/date 2026-09-20`. This is the **return**, ten days later.
10. Say: "কবে স্প্রে করেছিলাম আর কী ওষুধ দিয়েছিলাম? দাগ এখন কমেছে।" The bot **retrieves** the spray, names the
    medicine and the date from the diary, and **continues** with the next step. Code adds the name from memory; Gemini
    may not write chemical names.
11. `/memory` shows everything it knows, the medicine included.
12. Say: "আমার নাম আসলে সুশীল কুমার বিশ্বাস।" Then `/profile` shows the new name and the plot.
13. `/forget`, then confirm. It erases the memory and the profile.

## Optional: the storm step (about 40 seconds more)

Do the first part on day one, before step 8, so that Geniffy learns it during the same 1-minute wait.

- After step 7, still on `/date 2026-09-10`, say: "আমার রাস্তার পাশের এক বিঘা জমিতেও স্বর্ণ ধান।" Then say: "গত বছর আইলায়
  নদীর ধারের জমি ডুবে গিয়েছিল". The second plot is there so that you can see which one comes first.
- After step 11, on `/date 2026-09-20`, say: "ঝড়ের খবর শুনেছি". The bot names the **riverside plot first**, because memory
  says it flooded, and quotes your own sentence about Aila. The text lists the steps in order: open the drains, cut
  paddy that is ripe, no spray or fertiliser until 48 hours after the storm, keep seed and fertiliser dry.
