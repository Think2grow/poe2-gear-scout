# PoE2 Gear Scout

A small Windows desktop overlay for Path of Exile 2 that tells you whether an item is an upgrade for your build, and how to craft one.

It is a fan-made tool. It is not affiliated with or endorsed by Grinding Gear Games.

## What it does

- **Gear check.** Hover an item in game and press Ctrl+C. Gear Scout compares it to what you are wearing and says UPGRADE, SIDEGRADE or NOT AN UPGRADE, with a stat-by-stat breakdown. Rings are compared against each of your two rings separately.
- **Crafting advisor.** Press Ctrl+Alt+C on an item and it ranks every next craft (orbs, omens, essences, alloys, abyssal bones, fluxes, catalysts) by the points it is likely to gain against its cost. It also says whether the item is worth crafting at all, or whether you should start over on a fresh base.
- **Trade upgrades (ask Mordecai).** Ask "find me a 10% upgrade for my bow under 50 exalted" and Mordecai searches the official trade site for that slot, fetches up to 40 listings and scores every one against what you wear with the gear check's own engine. A card in the chat lists the best: damage % (your build's damage with the item swapped in), life/ES % (your life + energy shield pool), points and price, with an "Open on trade site" button. The search asks for the stats worth the most to your build, with minimums set so a match beats what you wear, keeps resistances you would fall short of without the worn item, and (Deadeye boots) your movement speed. On the Crafting tab, when the advice is to start fresh or a better base exists, "Find a base on trade" looks for a white or magic one.
- **Unique items.** A unique's normal stats are scored like any other item, and its special effects are rated for your build from 1.0 build guides (`unique_effects.json`): the check says what the effect does for you ("rated +N for your build", "does nothing for your build", "works against your build"), and the rating counts in the points, so swapping away a build-enabling unique shows the loss. Effects it doesn't rate yet say "Special effect not rated - Ask Mordecai".
- **Path of Building import.** Paste a PoB link or code and it loads your equipped gear, resistances and act.
- **Mordecai, the build guide.** A chat tab that guides your build one step at a time. Tell it what you play, paste a guide from the web, paste an item, or ask what to take next on the passive tree. It checks the PoE2 1.0 passive tree, gems and uniques (a local data pack built from Path of Building), your saved gear and your Path of Building import before it answers, and searches the web (official patch notes first) for anything newer. It runs on Claude (Anthropic) with your own key; see "Mordecai" below.
- **Updates.** Press the Update button in the app to get the latest version. Your own files are never touched.

Supported builds: Lightning Arrow Deadeye, ED Contagion Lich, Arc Sorceress, plus builds of your own: ask Mordecai for one (or paste a guide's link in its chat) and press **Use it**, or make one with **New build...** in Change build. Gear checks, crafting and trade searches then score for that build (ranged or melee attacks, spells, damage over time, minions or auras, any element). A build you add is stored in `custom_builds/<id>.json`; its format is documented at the top of `build_profiles.py`.

## What it does not do

- It never presses keys, clicks or reads game memory. It only reads text you copy to the clipboard, which the game itself puts there.
- It does not send your gear, saves or prices anywhere. The only network requests are: the update check (this repository on GitHub), item pictures, Path of Building links you paste in yourself, currency prices from poe.ninja (plus the trade league list from pathofexile.com) for the Crafting tab, and, only when you ask Mordecai for trade upgrades or press "Find a base on trade", the trade site's stat list (downloaded once a week), one search and at most 4 listing fetches on www.pathofexile.com. Those requests carry nothing about you: no login, no cookies, no account or character name, only the search itself (item type, stats and level). Gear Scout waits between searches and follows the trade site's rate limits; if it is limiting, the app says how many seconds to wait.
- Mordecai is the one exception, and only when you use it: it sends your chat, plus your build, act, resistances, a summary of your saved gear, your Path of Building tree and skills, any item you paste, and trade listings it finds (items and prices, never sellers' names), to Anthropic's API (api.anthropic.com) using your own key. Nothing else. If you never connect a key, nothing is sent.
- It does not collect any personal data.

## Install

1. Install Python 3 for Windows (`winget install Python.Python.3.12`).
2. Download this repository (green **Code** button, **Download ZIP**) and extract it to a folder.
3. Double-click `Start_Gear_Scout.bat` and pick your build (Lightning Arrow Deadeye, ED Contagion Lich or Arc Sorceress) in the window that opens. Your choice is stored in `profile.json`; to switch later, click **Change build...** at the top right of the app.
4. Optional: double-click `Create_Desktop_Shortcut.bat` to put a Gear Scout icon on your desktop.

Full instructions for each build are in the `readme` folder.

## Mordecai

Mordecai needs an Anthropic key. Each player gets their own from the owner (keys start with `sk-ant-`), each with a monthly spending limit. Open the Mordecai tab, paste the key, press **Test**, then **Save**. The key is stored only in `mordecai_key.json` in the Gear Scout folder, is never shown again after saving, and **Disconnect** deletes it.

- Model: **Auto** by default (the Model menu in the tab, or `"model"` in `mordecai_settings.json`). Auto sends item questions and short lookups to Claude Haiku 5.5 and planning (passive tree, new builds, guides, gear and crafting plans) to Claude Sonnet 5.5; if Haiku declines or keeps failing, the question is asked again on Sonnet once. It never picks Opus by itself. Picking Opus, Sonnet or Haiku in the menu keeps that model. If Sonnet or Opus declines a question, Anthropic retries it on another Claude model (server-side fallback).
- Cost: a typical question costs a few cents (more when it searches the web or reads a long guide). The status line shows the running cost of the conversation.
- Game data: `mordecai_data/` (passive tree, gems, uniques for PoE2 1.0), generated from Path of Building PoE2 (MIT License, see `THIRD_PARTY_NOTICES.txt`). The tab shows which version it uses. When PoE2 patches, the owner rebuilds it with one command (`py -3 tools/build_mordecai_data.py`) and players get it through the Update button.

## Your files

These stay on your PC, are never uploaded, and are never replaced by an update: `profile.json`, `gear_scout_save.json` (and `gear_scout_save.<build>.json`, gear set aside when you change builds), `prices.json`, `prices_live_cache.json`, `trade_stats_cache.json`, `mordecai_key.json`, `mordecai_settings.json`, `mordecai_session.json`, the `custom_builds` folder (builds you added) and the `icons` folder.

## Credits and data

- Modifier weights: Krakenbul (Prohibited Library), PoE2 0.4 weight sheet, used under CC BY-NC-SA 3.0 (non-commercial, credit required, share-alike). The derived weights in `craft_data.json` are shared under the same terms.
- Essence data, unique items (`uniques_data.json`), Mordecai's passive tree, gem and unique data, and PoB share-site formats: Path of Building Community (PathOfBuilding-PoE2, MIT License, copyright (c) 2016 David Gowor). See `THIRD_PARTY_NOTICES.txt`.
- Unique special-effect ratings (`unique_effects.json`): Gear Scout's own, from 1.0 build guides (maxroll, mobalytics, poe.ninja, poe2db); each rating lists its source.
- Mod pool and base types: repoe-fork/poe2 (Path of Exile 2 game data).
- Trade search method: Exiled Exchange 2 (Kvan7/Exiled-Exchange-2, MIT License, copyright (c) 2020 Alexander Drozdov). See `THIRD_PARTY_NOTICES.txt`.
- Path of Exile 2 and its item names and art are the property of Grinding Gear Games.

This tool is free and non-commercial.
