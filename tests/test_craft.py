"""Tests for craft.py (crafting advisor) and prices_live.py. Owner only (not shipped to players).

    py -3 -m unittest discover -s tests

No network: live prices are switched off and poe.ninja responses come from tests/fixtures/
(real responses captured 2026-12-12, league Conquerors of Wraeclast).
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tests", "fixtures")
sys.path.insert(0, REPO)
import poe2_gear_scout as G   # noqa: E402
import craft as C             # noqa: E402
import prices_live as PL      # noqa: E402

C.init(G)
C.LIVE = False

NINJA_TYPES = PL.TYPES

# ---------------------------------------------------------------- items (advanced copies)

QUIVER = """Item Class: Quivers
Rarity: Rare
Behemoth Bite
Fire Quiver
--------
Requires: Level 8
--------
Item Level: 19
--------
{ Implicit Modifier — Damage, Elemental, Fire, Attack }
Adds 3 to 5 Fire damage to Attacks
--------
{ Prefix Modifier "Smouldering" (Tier: 7) — Damage, Elemental, Fire, Attack }
Adds 3(3-5) to 9(6-9) Fire damage to Attacks
{ Prefix Modifier "Precise" (Tier: 9) — Attack }
+15(11-32) to Accuracy Rating
{ Prefix Modifier "Chilled" (Tier: 7) — Damage, Elemental, Cold, Attack }
Adds 4(3-4) to 5(5-8) Cold damage to Attacks
{ Suffix Modifier "of Success" (Tier: 6) — Life }
Gain 6(4-6) Life per enemy killed
{ Suffix Modifier "of Menace" (Tier: 6) — Attack, Critical }
14(10-14)% increased Critical Hit Chance for Attacks
--------
Can only be equipped if you are wielding a Bow.
"""

RING = """Item Class: Rings
Rarity: Rare
Brood Hold
Topaz Ring
--------
Requires: Level 40
--------
Item Level: 60
--------
{ Implicit Modifier — Elemental, Lightning, Resistance }
+24(20-30)% to Lightning Resistance
--------
{ Prefix Modifier "Virile" (Tier: 5) — Life }
+60(55-69) to maximum Life
{ Suffix Modifier "of the Kiln" (Tier: 4) — Elemental, Fire, Resistance }
+30(26-30)% to Fire Resistance
"""

BELT = """Item Class: Belts
Rarity: Rare
Entropy Girdle
Long Belt
--------
Requires: Level 20
--------
Item Level: 40
--------
{ Implicit Modifier — Flask }
20(15-20)% increased Charm Effect Duration
{ Implicit Modifier }
Has 2 Charm Slots
--------
{ Prefix Modifier "Virile" (Tier: 6) — Life }
+45(40-49) to maximum Life
{ Suffix Modifier "of the Kiln" (Tier: 5) — Elemental, Fire, Resistance }
+22(21-25)% to Fire Resistance
"""

# Quality and a rune: Gemini Bow 39-72, 80% + 20% quality = 78-144; lightning 1-30 rune + 4-50.
BOW = """Item Class: Bows
Rarity: Rare
Storm Thirst
Gemini Bow
--------
Quality: +20% (augmented)
Physical Damage: 78-144 (augmented)
Lightning Damage: 5-80 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.24 (augmented)
--------
Requires: Level 65, 120 Dex
--------
Sockets: S S
--------
Item Level: 75
--------
Adds 1 to 30 Lightning Damage (rune)
--------
{ Prefix Modifier "Tempered" (Tier: 3) — Damage, Physical, Attack }
80(75-89)% increased Physical Damage
{ Prefix Modifier "Static" (Tier: 4) — Damage, Elemental, Lightning, Attack }
Adds 4(3-5) to 50(45-60) Lightning Damage
{ Suffix Modifier "of Skill" (Tier: 3) — Attack, Speed }
8(8-10)% increased Attack Speed
{ Prefix Modifier "Fletcher's" (Tier: 1) — Projectile, Gem }
+2 to Level of all Projectile Skills
"""

# Quality and a rune on armour: Visored Helm 54 / 46, 17% + 20% quality = 74 / 63.
HELMET = """Item Class: Helmets
Rarity: Rare
Dire Star
Visored Helm
--------
Quality: +20% (augmented)
Armour: 74 (augmented)
Evasion Rating: 63 (augmented)
--------
Requires: Level 16
--------
Sockets: S
--------
Item Level: 20
--------
+12% to Cold Resistance (rune)
--------
{ Prefix Modifier "Studded" (Tier: 7) — Defences, Armour, Evasion }
17(15-26)% increased Armour and Evasion
{ Prefix Modifier "Healthy" (Tier: 8) — Life }
+38(30-39) to maximum Life
{ Suffix Modifier "of the Whelpling" (Tier: 7) — Elemental, Fire, Resistance }
+9(6-10)% to Fire Resistance
"""

EQUIPPED = {
    "Bow": """Item Class: Bows
Rarity: Rare
Golem Horn
Recurve Bow
--------
Physical Damage: 15-31
Lightning Damage: 2-48
Attacks per Second: 1.20
--------
Requires: Level 16
--------
Item Level: 21
--------
Adds 2 to 48 Lightning Damage (fractured)
+12 to Accuracy Rating
9% increased Attack Speed
""",
    "Ring 1": """Item Class: Rings
Rarity: Magic
Precise Sapphire Ring of the Squall
--------
Requires: Level 12
--------
Item Level: 16
--------
+20% to Cold Resistance (implicit)
--------
+23 to Accuracy Rating
+11% to Lightning Resistance
""",
    "Belt": """Item Class: Belts
Rarity: Rare
Entropy Girdle
Long Belt
--------
Requires: Level 20
--------
Item Level: 20
--------
17% increased Charm Effect Duration (implicit)
Has 1 Charm Slot (implicit)
--------
+16 to maximum Life
+9% to Fire Resistance
""",
    "Helmet": """Item Class: Helmets
Rarity: Rare
Dire Star
Visored Helm
--------
Armour: 63
Evasion Rating: 54
--------
Requires: Level 16
--------
Item Level: 20
--------
17% increased Armour and Evasion
+38 to maximum Life
+9% to Fire Resistance
""",
}

HDR = re.compile(r"^\{\s*(.*?)\s*\}\s*$")


def to_plain(text):
    """What Ctrl+C gives for an advanced (Ctrl+Alt+C) copy: no headers or ranges, implicits marked."""
    out, impl = [], False
    for l in text.split("\n"):
        h = HDR.match(l.strip())
        if h:
            impl = "implicit" in h.group(1).lower()
            continue
        if l.startswith("--------"):
            impl = False
        l = re.sub(r"\((-?[\d.]+)-(-?[\d.]+)\)", "", l)
        if impl and l.strip():
            l += " (implicit)"
        out.append(l)
    return "\n".join(out)


def make_state():
    st = G.default_state()
    st["equipped"] = dict(EQUIPPED)
    G.set_panel(st, {"Fire": 40, "Cold": 30, "Lightning": 45, "Chaos": 0}, 3)
    return st


def gear_points(item, state):
    """The points the Gear tab shows for this item."""
    target, base = G.res_target(state), G.gear_base_res(state)
    cur, trials = G.trial_sets(item, state)
    return max(G.compare_sets(cur, t, base, target)[0] for _, _, t in trials)


def craft_now(item, state):
    """The Crafting tab's 'Item now' number."""
    base = C.find_base(item)
    mods = C.read_mods(item, base, C.item_level(item))
    return C.Scorer(state, item, base).lines_score(C._lines(mods))


class SynthParity(unittest.TestCase):
    """The Crafting tab must score the current item exactly like the Gear tab, for both copy kinds."""

    def setUp(self):
        self.state = make_state()

    def check(self, adv):
        for label, text in (("advanced", adv), ("plain", to_plain(adv))):
            it = G.parse_item(text)
            if it["slot"] not in G.SET_SLOTS + ["Ring"] or it["slot"] == "Unusable":
                self.skipTest(f"{it['slot']} isn't used by the {G.BUILD} profile")
            g, c = gear_points(it, self.state), craft_now(it, self.state)
            self.assertAlmostEqual(g, c, places=6, msg=f"{it['name']} ({label} copy): gear {g} vs craft {c}")

    def test_quiver_implicit(self):
        self.check(QUIVER)

    def test_ring_implicit(self):
        self.check(RING)

    def test_belt_charm_slots(self):
        self.check(BELT)

    def test_bow_rune_and_quality(self):
        self.check(BOW)

    def test_helmet_rune_and_quality(self):
        self.check(HELMET)

    def test_equipped_items(self):
        for slot, text in EQUIPPED.items():
            it = G.parse_item(text)
            if it["slot"] not in G.SET_SLOTS + ["Ring"]:
                continue
            self.assertAlmostEqual(craft_now(it, self.state), gear_points(it, self.state), places=6, msg=slot)
            if slot != "Ring 1":          # a ring could also go in the empty Ring 2 slot
                self.assertAlmostEqual(craft_now(it, self.state), 0.0, places=6, msg=slot)

    def test_fixed_lines_from_advanced_copy(self):
        it = G.parse_item(BELT)
        self.assertEqual(C._fixed_lines(it), ["20% increased Charm Effect Duration", "Has 2 Charm Slots"])
        it = G.parse_item(BOW)
        self.assertIn("Adds 1 to 30 Lightning Damage", C._fixed_lines(it))

    def test_quality_formula_matches_game_numbers(self):
        # No correction needed: the rebuilt bow and helmet match the copied numbers on their own.
        for text in (BOW, HELMET, EQUIPPED["Bow"], EQUIPPED["Helmet"]):
            for t in (text, to_plain(text)):
                it = G.parse_item(t)
                self.assertEqual(C._calibration(it, C.find_base(it)), {}, it["name"])
        self.assertEqual(C.base_quality(G.parse_item(BOW)), 20.0)


# ---------------------------------------------------------------- prices.json

class PricesFile(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="gs_prices_")
        self.path = os.path.join(self.dir, "prices.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        C.reload_prices()

    def write(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read()

    def test_missing_file_is_created_small(self):
        st = C.load_prices_file(self.path)
        doc = json.loads(self.read())
        self.assertEqual(set(doc), {"league", "exalt_worth_points", "White base", "catalysts_for_20_quality",
                                    "overrides"})
        self.assertEqual(doc["overrides"], {})
        self.assertEqual(doc["league"], "Conquerors of Wraeclast")
        self.assertEqual(st["warnings"], [])

    def test_syntax_error_keeps_file(self):
        bad = '{\n  "exalt_worth_points": 5,\n  "overrides": {"Chaos Orb": 4,}\n}\n'
        self.write(bad)
        st = C.load_prices_file(self.path)
        self.assertEqual(self.read(), bad, "the player's file must not be overwritten")
        self.assertEqual(st["settings"]["exalt_worth_points"], 3.0)
        self.assertEqual(st["overrides"], {})
        self.assertEqual(len(st["warnings"]), 1)
        self.assertIn("prices.json has an error on line 3: kept your file, using defaults", st["warnings"][0])
        self.assertFalse(os.path.exists(self.path + ".bak"))

    def test_not_an_object_keeps_file(self):
        self.write("[1, 2, 3]")
        st = C.load_prices_file(self.path)
        self.assertEqual(self.read(), "[1, 2, 3]")
        self.assertIn("kept your file", st["warnings"][0])

    def test_non_numbers_are_skipped_one_by_one(self):
        self.write(json.dumps({"league": "Conquerors of Wraeclast", "exalt_worth_points": "lots",
                               "White base": None, "catalysts_for_20_quality": 6,
                               "overrides": {"Chaos Orb": "4 ex", "Regal Orb": 2, "Orb of Annulment": True,
                                             "Exalted Orb": -1, "Omen of Light": "120"}}))
        st = C.load_prices_file(self.path)
        self.assertEqual(st["settings"]["exalt_worth_points"], 3.0)
        self.assertEqual(st["settings"]["White base"], 0.2)
        self.assertEqual(st["settings"]["catalysts_for_20_quality"], 6.0)
        self.assertEqual(st["overrides"], {"Regal Orb": 2.0, "Omen of Light": 120.0})
        self.assertEqual(len(st["warnings"]), 5)
        # and an analysis-time price lookup doesn't crash
        C._PRICES = dict(st, live={}, live_age=None)
        self.assertEqual(C.price("Chaos Orb"), C.DEFAULT_PRICES["Chaos Orb"])
        self.assertEqual(C.price("Regal Orb"), 2.0)
        self.assertEqual(C.worth(), 3.0)

    def test_bom_is_fine(self):
        with open(self.path, "w", encoding="utf-8-sig") as f:
            f.write('{"overrides": {"Chaos Orb": 4}}')
        st = C.load_prices_file(self.path)
        self.assertEqual(st["overrides"], {"Chaos Orb": 4.0})
        self.assertEqual(st["warnings"], [])

    def test_old_layout_is_migrated(self):
        old = {k: v for k, v in C.OLD_DEFAULT_PRICES.items()}
        old["Chaos Orb"] = 7            # changed by the player
        old["exalt_worth_points"] = 8   # setting changed by the player
        old["Some New Omen"] = 3        # not an old default at all
        self.write(json.dumps(old, indent=2))
        before = self.read()
        st = C.load_prices_file(self.path)
        self.assertEqual(st["overrides"], {"Chaos Orb": 7.0, "Some New Omen": 3.0})
        self.assertEqual(st["settings"]["exalt_worth_points"], 8.0)
        doc = json.loads(self.read())
        self.assertEqual(doc["overrides"], {"Chaos Orb": 7.0, "Some New Omen": 3.0})
        self.assertEqual(doc["exalt_worth_points"], 8.0)
        self.assertNotIn("Orb of Alchemy", doc)
        with open(self.path + ".bak", encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(st["warnings"], [])
        self.assertTrue(st["notes"])
        # second load: already new layout, nothing to migrate
        st2 = C.load_prices_file(self.path)
        self.assertEqual(st2["overrides"], st["overrides"])
        self.assertEqual(st2["notes"], [])

    def test_user_league(self):
        self.write(json.dumps({"league": "HC Conquerors of Wraeclast", "overrides": {}}))
        st = C.load_prices_file(self.path)
        self.assertTrue(st["user_league"])
        self.assertEqual(st["settings"]["league"], "HC Conquerors of Wraeclast")


class Precedence(unittest.TestCase):

    def tearDown(self):
        C.reload_prices()

    def use(self, overrides=None, live=None):
        C._PRICES = {"settings": dict(C.SETTINGS), "overrides": overrides or {}, "warnings": [], "notes": [],
                     "user_league": False, "live": live or {}, "live_age": 60.0 if live else None}

    def test_user_beats_live_beats_default(self):
        self.use({"Chaos Orb": 9.0}, {"Chaos Orb": 3.7, "Regal Orb": 0.3})
        self.assertEqual(C.price("Chaos Orb"), 9.0)
        self.assertEqual(C.price("Regal Orb"), 0.3)
        self.assertEqual(C.price("Orb of Annulment"), C.DEFAULT_PRICES["Orb of Annulment"])

    def test_generic_keys(self):
        self.use({"Greater Essence": 5.0}, {"Greater Essence of the Body": 0.9, "Essence of Flames": 1.1,
                                            "Flesh Catalyst": 6.7, "Catalyst": 3.2})
        self.assertEqual(C.price("Greater Essence of the Body"), 5.0)       # your tier price wins
        self.assertEqual(C.price("Essence of Flames"), 1.1)                 # live exact
        self.assertEqual(C.price("Essence of Something New"), C.DEFAULT_PRICES["Essence"])
        self.assertEqual(C.price("Flesh Catalyst"), 6.7)
        self.assertEqual(C.price("Tul's Catalyst"), 3.2)                    # live median
        self.use({"Catalyst": 1.0}, {"Flesh Catalyst": 6.7})
        self.assertEqual(C.price("Flesh Catalyst"), 1.0)

    def test_offline_uses_defaults(self):
        self.use()
        for k, v in C.DEFAULT_PRICES.items():
            self.assertEqual(C.price(k), float(v), k)
        self.assertIn("defaults (offline)", C.price_source_lines()[0][0])

    def test_source_line_shows_age(self):
        self.use({"Chaos Orb": 9.0}, {"Chaos Orb": 3.7})
        C._PRICES["live_age"] = 12 * 60 + 5
        line = C.price_source_lines()[0][0]
        self.assertIn("poe.ninja", line)
        self.assertIn("12 min ago", line)
        self.assertIn("1 set by you", line)


# ---------------------------------------------------------------- poe.ninja

def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


def fake_get(url):
    t = re.search(r"type=(\w+)", url).group(1)
    return fixture(f"poe_ninja_{t}.json")


class PoeNinja(unittest.TestCase):

    def test_currency_parsing(self):
        doc = fixture("poe_ninja_Currency.json")
        p = PL.parse_overview(doc)
        rate = doc["core"]["rates"]["exalted"]
        self.assertEqual(p["Exalted Orb"], 1.0)
        self.assertAlmostEqual(p["Divine Orb"], rate, places=2)
        self.assertEqual(PL.divine_in_ex(doc), rate)
        for name, _, _, _ in C.CURRENCIES:
            self.assertIn(name, p)
            self.assertGreater(p[name], 0)
        # every line converts: value in divines x exalts per divine
        alch = next(l for l in doc["lines"] if l["id"] == "alch")
        self.assertAlmostEqual(p["Orb of Alchemy"], alch["primaryValue"] * rate, places=3)

    def test_bad_documents(self):
        self.assertEqual(PL.parse_overview(None), {})
        self.assertEqual(PL.parse_overview({"lines": [{"id": "x", "primaryValue": 1}]}), {})
        self.assertEqual(PL.parse_overview({"core": {"rates": {"exalted": "x"}}, "lines": [], "items": []}), {})
        doc = {"core": {"primary": "divine", "rates": {"exalted": 50}},
               "items": [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}, {"id": "c", "name": "C"}],
               "lines": [{"id": "a", "primaryValue": 0.1}, {"id": "b", "primaryValue": None},
                         {"id": "c", "primaryValue": -1}, "junk"]}
        self.assertEqual(PL.parse_overview(doc), {"A": 5.0, "Exalted Orb": 1.0})

    def test_fetch_all_types_and_name_coverage(self):
        rec = PL.fetch("Conquerors of Wraeclast", user_set=True, get=fake_get)
        self.assertEqual(rec["errors"], [])
        p = rec["prices"]
        wanted = [n for n, *_ in C.CURRENCIES] + list(C.OMENS) + list(C.FLUXES) + [b[0] for b in C.BONES]
        wanted += [cat for cat, _ in C.CATALYSTS.values()]
        ess = C.data()
        wanted += [e["name"] for e in ess["essences"]] + [a["name"] for a in ess["alloys"]]
        missing = sorted(set(n for n in wanted if n not in p))
        # Not traded on poe.ninja on 2026-12-12; craft.py uses its defaults for these.
        self.assertEqual(missing, sorted([
            "Lesser Essence of Battle", "Omen of Dextral Alchemy", "Omen of Dextral Coronation",
            "Omen of Greater Annulment", "Omen of Homogenising Coronation", "Omen of Homogenising Exaltation",
            "Omen of Sinistral Alchemy", "Omen of Sinistral Coronation"]))
        for k in ("Lesser Essence", "Essence", "Greater Essence", "Perfect Essence", "Catalyst"):
            self.assertIn(k, rec["derived"])

    def test_network_failure_never_raises(self):
        def boom(url):
            raise OSError("no network")
        rec = PL.fetch("Conquerors of Wraeclast", user_set=True, get=boom)
        self.assertEqual(rec["prices"], {})
        self.assertEqual(len(rec["errors"]), len(NINJA_TYPES))

    def test_only_https_to_two_hosts(self):
        self.assertTrue(PL._allowed("https://poe.ninja/poe2/api/economy/exchange/current/overview?type=Currency"))
        self.assertTrue(PL._allowed(PL.LEAGUES_URL))
        self.assertFalse(PL._allowed("http://poe.ninja/x"))
        self.assertFalse(PL._allowed("https://evil.example/x"))
        self.assertFalse(PL._allowed("https://poe.ninja.evil.example/x"))
        with self.assertRaises(ValueError):
            PL._get_json("http://poe.ninja/x")

    def test_league_choice(self):
        leagues = [l["id"] for l in fixture("trade2_leagues.json")["result"]]
        self.assertIn("Conquerors of Wraeclast", leagues)
        self.assertEqual(PL.pick_league("Conquerors of Wraeclast", False, leagues), "Conquerors of Wraeclast")
        self.assertEqual(PL.pick_league("Old League", False, ["HC Next", "Next", "Standard"]), "Next")
        self.assertEqual(PL.pick_league("Old League", True, ["Next"]), "Old League")
        self.assertEqual(PL.pick_league("X", False, []), "X")

    def test_cache_round_trip(self):
        d = tempfile.mkdtemp(prefix="gs_live_")
        try:
            PL.forget()
            rec = PL.fetch("Conquerors of Wraeclast", user_set=True, get=fake_get)
            rec["wanted"] = "Conquerors of Wraeclast"
            PL._save_cache(d, rec)
            PL.forget()
            p, age = PL.current(d, "Conquerors of Wraeclast")
            self.assertEqual(p["Exalted Orb"], 1.0)
            self.assertLess(age, 60)
            self.assertTrue(PL.is_fresh(PL.load_cache(d), "Conquerors of Wraeclast"))
            self.assertEqual(PL.current(d, "Standard"), ({}, None))
            old = time.time() - PL.MAX_AGE - 1
            self.assertFalse(PL.is_fresh(dict(rec, fetched=old), "Conquerors of Wraeclast"))
            self.assertFalse(os.path.exists(os.path.join(d, PL.CACHE_FILE + ".tmp")))
        finally:
            PL.forget()
            shutil.rmtree(d, ignore_errors=True)


class AnalyseOutput(unittest.TestCase):

    def test_price_line_in_output(self):
        d = tempfile.mkdtemp(prefix="gs_an_")
        orig = C.load_prices_file
        try:
            C.load_prices_file = lambda path: orig(os.path.join(d, "prices.json"))
            C.reload_prices()
            res = C.analyse(G.parse_item(RING), make_state())
            texts = [t for t, _ in res]
            self.assertTrue(any(t.startswith("Prices: defaults (offline)") for t in texts), texts)
            self.assertTrue(any(t.startswith("Item now:") for t in texts))
        finally:
            C.load_prices_file = orig
            C.reload_prices()
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
