PoE2 Gear Scout (Lightning Arrow Deadeye)

INSTALL (first time only)
1. Download the zip: https://github.com/Think2grow/poe2-gear-scout/archive/refs/heads/main.zip
2. Extract it to a folder of your own, e.g. Documents\Gear Scout.
3. Double-click Start_Gear_Scout.bat and pick "Lightning Arrow Deadeye" in the window that opens.
   Your choice is stored in profile.json. To switch later, click "Change build..." at
   the top right, next to the version number.
   Another build? Ask Mordecai for one and press "Use it", or use "New build..." in
   Change build. Builds you add live in the custom_builds folder (never updated over).
4. Optional: double-click Create_Desktop_Shortcut.bat for a Gear Scout icon on your desktop.

UPDATES
The button at the top right says "Update available (x.y.z)" when there is a new version.
Click it, read what's new, press Yes. Gear Scout updates itself and restarts.
Your saved gear, recent checks, prices, build choice, builds you added and item pictures are never touched.
If anything goes wrong, nothing is changed. Old files are kept in .update_backup.

START
Double-click Start_Gear_Scout.bat. A small window stays on top of the game.
(Needs Python. If the .bat says it's missing: run  winget install Python.Python.3.12  then try again.)

FIRST TIME (about 2 minutes)
1. For each item you're wearing: hover it in game, Ctrl+C, then Ctrl+X.
   Rings: use the "Ring 1" / "Ring 2" buttons instead so each ring goes to its own slot.
2. Open your character panel. Type your current act and Fire / Cold / Lightning / Chaos
   resistance into the bottom row, click Set.

THE WINDOW
- Far left: your gear laid out like the in-game character screen, with item pictures.
  Hover a slot to see the item. A green border means your recent checks hold a better item
  for that slot: click it to compare. Pictures download once (from the community PoE 2 data
  on GitHub) and are saved in the "icons" folder.
- Left: verdict for the item you just copied. Green = upgrade/gain, yellow = sidegrade, red = not an upgrade/loss.
- Right, top: BEST SET. From everything you've checked plus what you wear, the best item for each slot,
  judged as a whole set (it won't stack fire if you're missing lightning), with life and resistances before -> after.
- Right, bottom: RECENT CHECKS grouped by slot. BEST = in the best set, WEARING = saved as equipped.
  Click an entry to see its verdict again. Right-click an entry to remove it from history,
  or use "Remove from history" for the item shown on the left. "Clear history" empties the list.

HOTKEY
Ctrl+X saves the last copied item as equipped, but only while the Path of Exile 2 window
is active, so Ctrl+X in other programs is ignored. Note: cutting text in the in-game chat
with Ctrl+X also triggers it. Pasting with Ctrl+V never does. The button does the same thing.

WHILE PLAYING
- Hover any item, Ctrl+C: the window says UPGRADE, SIDEGRADE or NOT AN UPGRADE and why.
- Rings: a copied ring is compared with Ring 1 and Ring 2 separately (each with its own
  table and mod changes). The top line says which ring to replace, or to keep both, and
  Ctrl+X replaces that ring. Recent checks say which ring each one beats and by how much.
- Equip something new: Ctrl+C it, then Ctrl+X. Totals update by themselves.
- Finish an act: click "Act done" (applies the -10% elemental resistance penalty).
- "Clear all" wipes saved gear, recent checks and resistance numbers (asks first).
- The window rearranges itself: wide = three columns, half screen = gear on top with
  item check and best set below, very narrow = everything stacked.
- If totals ever look off: re-type the numbers from your character panel and click Set.

HOW IT JUDGES
Every item is scored by swapping it into your whole saved set and comparing the two sets.
Everything is turned into "points" (1 point ~ 1 maximum life):
- Damage: your total damage from all gear (bow damage x attack speed, flat damage to
  attacks, % increased elemental/lightning/projectile/attack damage, + projectile levels).
  1% more damage = 3 points, so 10% more damage ~ 29 points.
- Life 1 point each, evasion 0.03, armour 0.02, movement speed 3 per 1%,
  attributes 0.3, charm slots 15, spirit 0.1, mana 0.05.
- Resistances: 5 points per 1% up to your target (30% campaign, 75% maps),
  0.5 per 1% above the target up to 75%. Chaos 1 point per 1%.
- +12 points or more = UPGRADE, -12 or less = NOT AN UPGRADE, in between = SIDEGRADE.
- An upgrade becomes a SIDEGRADE (with a warning) if it drops fire, cold or lightning
  below the target, loses movement speed on boots, or loses charm slots.
- Rings are checked against Ring 1 and Ring 2 separately; it tells you which to replace.
  Ctrl+X on a ring replaces the one that gains the most.
- The item check shows a full table (damage, life, defenses, resistances, attributes)
  plus the points breakdown, then every mod that changed.
- Crossbows: always no. Crit and leech are flagged as useless for this build.

UNIQUE ITEMS
- A unique's normal stat lines (life, resistances, damage, levels) are scored like any other item.
- Its special effects (lines the points model can't read) are rated for the Lightning Arrow Deadeye in
  unique_effects.json, from 1.0 build guides. The rating is added to the item's points as
  "unique effect" and the item check says what it does for you:
    Special effect: ... rated +N for your build (why)
    Special effect: ... does nothing for Lightning Arrow Deadeye
    Special effect: ... works against your build: why
  A build-enabling unique counts as +150 points, so swapping it away shows the loss
  ("You lose ...'s special effect").
- A special effect the table doesn't rate says "Special effect not rated - Ask Mordecai".
  Mordecai (the AI guide) is coming in the next update; until then the link just says so.
- An unidentified unique shows only its base, so the check lists the uniques it could be.

TRADE UPGRADES (ASK MORDECAI)
Ask Mordecai, for example "find me a 10% upgrade for my gloves under 20 exalted". It searches the
official trade site, fetches up to 40 listings (cheapest first), scores each one against what you
wear with the same engine as the item check, and shows the best on a card in the chat: name,
damage %, life/ES %, price. "Open on trade site" opens the same search in your browser; click a
row to copy the item's name.
- damage % = your build's damage with the item swapped into your saved gear. life/ES % = your life
  + energy shield pool (weighted for your build; your PoB numbers when you've imported a build).
  Weapons, quivers and foci are judged on damage, other slots on whichever gains more, and a
  listing must also be worth more points overall. These are Gear Scout's estimates, not in-game
  numbers.
- Prices are the seller's asking price, plus roughly how many Exalted Orbs that is (your prices).
- Rings: compared with your weaker ring, unless you name Ring 1 or Ring 2.
- The search asks for the stats worth the most to the Lightning Arrow Deadeye in that slot, scored the same way as the
  gear check (e.g. a quiver: + projectile levels, flat lightning, attack speed).
- Minimums are set so that a listing that matches beats what you wear by the upgrade margin.
  Usually it asks for 3 of up to 6 stats, so different mixes of good mods all show up.
- If you'd fall 5% or more below your resistance target without the worn item, that
  resistance is required.
- Boots: never less movement speed than the boots you wear.
- Only items you can wear at your level (from your Path of Building import), not uniques,
  sellers who are online or offer instant buyout.
- On the Crafting tab, when WORTH CRAFTING? says start fresh or names a better base, the
  "Find a base on trade" button looks for a white or magic one at the item level you need.
It only sends the search itself (item type, stats, level, budget) to www.pathofexile.com: no
login, no cookies, nothing about you, and sellers' names never reach Mordecai. One search per
question, never more than once every 5 seconds, then at most 4 listing fetches spaced out by the
trade site's own limits; if the trade site is limiting, it says how many seconds to wait. The
trade site's stat list is kept in trade_stats_cache.json and refreshed once a week.

PATH OF BUILDING IMPORT
Paste your PoB link (pobb.in, poe.ninja, Maxroll, pob.codes, poe2db, pastebin, rentry) or the export
code from PoB's Import/Export tab into the "PoB link or code" box at the bottom, then press Import.
It shows what it found (character, number of items, resistances) and asks before replacing anything.
- Gear: everything equipped in PoB's active item set (weapon, off hand, armour, jewelry, belt,
  charms) is saved as your equipped gear, with the exact rolls, runes, quality and catalyst quality.
- Resistances: taken from PoB's sidebar, including any amount over the cap.
- Act: from PoB's Configuration tab, "Elemental Resistance penalty" (PoB's default is Endgame -60%).
  Still in the campaign? Set that to your act in PoB before importing, or type your act and
  resistances in the bottom row and press Set afterwards.
- Re-import: pulls the same link again, so after you change your build in PoB, just press Re-import.
- Items your build can't use (e.g. a bow in the Lich copy) are skipped and listed.
Recent checks are kept. Gear Scout needs internet for links; a pasted code works offline.

MORDECAI (BUILD GUIDE CHAT)
Click "Mordecai" at the top. Mordecai is a build mentor you can talk to in plain words: tell it
what you play ("I'm doing an Arc Sorceress"), paste a guide from the web, paste an item, or ask
what to take next on the passive tree. It answers one step at a time.
- Before it answers, it checks the facts: the PoE2 1.0 passive tree, gems and uniques (a data pack
  built from Path of Building, in the mordecai_data folder), your saved gear, act and resistances,
  your Path of Building import (class, level, allocated passives, skills) and Gear Scout's own
  item check. For anything newer it searches the web, official patch notes first.
- Connect it once: the owner gives you a key (it starts with sk-ant-). Paste it into the box on
  the Mordecai tab, press Test, then Save. The key stays in mordecai_key.json in this folder and
  is never shown again. "Disconnect" (top right of the tab) deletes it.
- Ask: type and press Enter (Shift+Enter for a new line). Stop ends an answer early.
- Items: Ctrl+C an item in game, then press "Ask about last copied item", or paste the item
  into your question with Ctrl+X. Mordecai scores it against what you wear.
- Passive tree: import your PoB build in the Gear tab (or press Re-import after you change your
  tree) so Mordecai sees exactly which passives you have and can count the points to the next
  notable. Without it, tell Mordecai your class, level and where you are on the tree.
- Guides: press "Paste guide" and paste the guide's text or its link. Mordecai follows it until
  you clear it. If a site blocks the link, paste the text instead.
- Each player has a monthly budget the owner sets. The status line shows roughly what the
  current conversation has cost. "New conversation" starts fresh (cheaper than a very long one).
  If Mordecai says the monthly budget is used up, ask the owner.
- What it sends: your questions, plus what it looks up about your character (build, act,
  resistances, a summary of your saved gear, your PoB tree and skills, an item you paste, trade
  listings it finds: items and prices, never sellers) go to Anthropic (the maker of Claude) with
  your key. Nothing else.
- Your chat is kept in mordecai_session.json and the model choice in mordecai_settings.json.
  Updates never touch these files or the key.

CRAFTING TAB
Click "Crafting" at the top. Hover an item in game and press Ctrl+Alt+C (advanced copy:
it shows each mod's tier and whether it's a prefix or suffix). Gear Scout shows:
- WORTH CRAFTING? (shown first): should you craft on this item at all?
    YES / MAYBE / NO / NO, START FRESH / ALREADY GOOD, worked out by:
    - Ceiling: the best this item can become if the open slots roll perfectly. If even that
      can't beat what you wear, it's a NO.
    - Simulation: it crafts the item many times the way the advisor would (best value step each
      time, random results, your prices) and reports where it usually ends up, how often that's
      an upgrade, and what it costs.
    - Fresh base: the same simulation on a white base of the same type and item level. If that
      ends better for the money, it says START FRESH.
    - Base check: a stronger base of the same type you could find at this item level
      (with its level requirement), or a base with the wrong defense for your build.
    - Item level check: valuable mods whose best tiers this item level can't roll.
  Takes about 1-3 seconds per item while it simulates.
- every mod on the item and how many points it's worth to you
- open prefix / suffix slots, and any catalyst quality on rings and amulets
- every craft you could do next, best value first:
    orbs: Transmutation, Augmentation, Regal, Alchemy, Exalted, Chaos, Annulment (plus Greater/Perfect)
    omens, alone and stacked (e.g. Dextral + Greater Exaltation + Homogenising): Sinistral/Dextral,
      Greater, Homogenising, Catalysing, Whittling, Erasure, Light, Alchemy, Crystallisation
    essences: Lesser to Perfect, plus Hysteria, Delirium, Horror, Insanity and Breach
    alloys: all 13 (Runic to The Runefather's)
    abyssal bones (Gnawed / Preserved / Ancient) with Necromancy, Lich and Abyssal Echoes omens:
      it assumes you pick the best of the three options at the Well of Souls
    fluxes: Blazing, Chilling, Crackling and Void (turn one resistance into another)
    catalysts: on rings and amulets, "catalysts to 20% then a Catalysing Exalt" is checked too
  For each: the chance it helps, the chance it hurts, the chance the item ends up an upgrade,
  the average change in points, what it costs, and "worth it" = points gained minus its cost.
  Combinations that can't pay for themselves even in the best case are skipped and counted.
- a verdict: START / KEEP CRAFTING (with what to use) / DONE / STOP / BRICKED
- on white bases: the essences that add the most for you, so you know what to aim for
- charms: the odds of each charm mod (Gear Scout's points don't cover charm mods)
Craft in game, Ctrl+Alt+C again, and it updates. Items copied on the Crafting tab
are not added to your recent checks.

PRICES (live from poe.ninja, plus prices.json)
Costs are in Exalted Orbs. Gear Scout reads current prices from poe.ninja (the Conquerors of
Wraeclast trade league) when you use the Crafting tab, keeps them in prices_live_cache.json and
refreshes them once they are an hour old. The Crafting tab says where its prices came from and
how old they are. With no internet it uses built-in prices from 2026-12-12.
To use your own price for something, open prices.json in Notepad and add it under "overrides",
for example:  "overrides": {"Chaos Orb": 4, "Omen of Light": 120}
A price you set there always wins over poe.ninja. "league" picks the trade league to price in.
"White base" is what a fresh base costs you. "exalt_worth_points" is how many points one Exalted
Orb is worth to you. Keep it low (3) in the campaign so it won't burn rare currency on small
gains; raise it in maps when currency is easier.
"catalysts_for_20_quality" is how many catalysts it takes to fill a ring or amulet.
If prices.json has a typo, Gear Scout keeps your file as it is, uses its own prices and tells
you which line to fix. Each Gear Scout copy has its own prices.json.

WHERE THE ODDS COME FROM
- Mod pool: 1.0 game data. Mod weights: Krakenbul's patch 0.4 sheet (Prohibited Library); mods new
  since 0.4 use a guessed weight.
- Essences: Path of Building (PoE2, 1.0 data). Essence of the Infinite is treated as a random one of
  Strength, Dexterity or Intelligence.
- Alloys: 1.0 alloy table (poe2db / crafting guides).
- Desecration: the three options are drawn from the item's normal mod pool (Ancient bones: level 40+),
  and from item level 65 (not Gnawed) one of them is a Lich mod. Every eligible mod is treated as
  equally likely, since GGG doesn't publish those weights.
- Catalysing Exaltation: 20% quality = 5x the weight of that mod type (poe2wiki).
Treat every percentage as an estimate.
Not simulated: Omen of Putrefaction, Altered Collarbone (Breach desecration), Runes of Aldur
weapon conversion runes, and corrupting (Vaal Orb).

It only reads the clipboard. It never presses keys or clicks in the game.
Your saved gear is in gear_scout_save.json next to the script.
