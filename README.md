# PoE2 Gear Scout

A small Windows desktop overlay for Path of Exile 2 that tells you whether an item is an upgrade for your build, and how to craft one.

It is a fan-made tool. It is not affiliated with or endorsed by Grinding Gear Games.

## What it does

- **Gear check.** Hover an item in game and press Ctrl+C. Gear Scout compares it to what you are wearing and says UPGRADE, SIDEGRADE or NOT AN UPGRADE, with a stat-by-stat breakdown. Rings are compared against each of your two rings separately.
- **Crafting advisor.** Press Ctrl+Alt+C on an item and it ranks every next craft (orbs, omens, essences, alloys, abyssal bones, fluxes, catalysts) by the points it is likely to gain against its cost. It also says whether the item is worth crafting at all, or whether you should start over on a fresh base.
- **Find upgrade on trade.** Press "Find upgrade on trade" under Item check, or right-click a slot on the gear picture, and Gear Scout searches the official trade site for that slot and opens the results in your browser. It searches for the stats worth the most to your build (scored the same way as the gear check), with minimums set so that a listing that matches beats what you wear, keeps the resistances you would fall short of without the worn item, and (Deadeye boots) keeps your movement speed. Cheapest first, items you can wear at your level. On the Crafting tab, when the advice is to start fresh or a better base exists, "Find a base on trade" looks for a white or magic one.
- **Unique items.** A unique's normal stats are scored like any other item, and its special effects are rated for your build from 1.0 build guides (`unique_effects.json`): the check says what the effect does for you ("rated +N for your build", "does nothing for your build", "works against your build"), and the rating counts in the points, so swapping away a build-enabling unique shows the loss. Effects it doesn't rate yet say "Special effect not rated - Ask Mordecai".
- **Path of Building import.** Paste a PoB link or code and it loads your equipped gear, resistances and act.
- **Updates.** Press the Update button in the app to get the latest version. Your own files are never touched.

Supported builds: Lightning Arrow Deadeye, ED Contagion Lich, Arc Sorceress.

## What it does not do

- It never presses keys, clicks or reads game memory. It only reads text you copy to the clipboard, which the game itself puts there.
- It does not send your gear, saves or prices anywhere. The only network requests are: the update check (this repository on GitHub), item pictures, Path of Building links you paste in yourself, currency prices from poe.ninja (plus the trade league list from pathofexile.com) for the Crafting tab, and, only when you press a trade button, the trade site's stat list (downloaded once a week) and one search on www.pathofexile.com. Those requests carry nothing about you: no login, no cookies, no account or character name, only the search itself (item type, stats and level). Gear Scout waits between searches and follows the trade site's rate limits; if it is limiting, the app says how many seconds to wait.
- It does not collect any personal data.

## Install

1. Install Python 3 for Windows (`winget install Python.Python.3.12`).
2. Download this repository (green **Code** button, **Download ZIP**) and extract it to a folder.
3. Double-click `Start_Gear_Scout.bat` and pick your build (Lightning Arrow Deadeye, ED Contagion Lich or Arc Sorceress) in the window that opens. Your choice is stored in `profile.json`; to switch later, click **Change build...** at the top right of the app.
4. Optional: double-click `Create_Desktop_Shortcut.bat` to put a Gear Scout icon on your desktop.

Full instructions for each build are in the `readme` folder.

## Your files

These stay on your PC, are never uploaded, and are never replaced by an update: `profile.json`, `gear_scout_save.json` (and `gear_scout_save.<build>.json`, gear set aside when you change builds), `prices.json`, `prices_live_cache.json`, `trade_stats_cache.json` and the `icons` folder.

## Credits and data

- Modifier weights: Krakenbul (Prohibited Library), PoE2 0.4 weight sheet, used under CC BY-NC-SA 3.0 (non-commercial, credit required, share-alike). The derived weights in `craft_data.json` are shared under the same terms.
- Essence data, unique items (`uniques_data.json`) and PoB share-site formats: Path of Building Community (PathOfBuilding-PoE2, MIT License, copyright (c) 2016 David Gowor). See `THIRD_PARTY_NOTICES.txt`.
- Unique special-effect ratings (`unique_effects.json`): Gear Scout's own, from 1.0 build guides (maxroll, mobalytics, poe.ninja, poe2db); each rating lists its source.
- Mod pool and base types: repoe-fork/poe2 (Path of Exile 2 game data).
- Trade search method: Exiled Exchange 2 (Kvan7/Exiled-Exchange-2, MIT License, copyright (c) 2020 Alexander Drozdov). See `THIRD_PARTY_NOTICES.txt`.
- Path of Exile 2 and its item names and art are the property of Grinding Gear Games.

This tool is free and non-commercial.
