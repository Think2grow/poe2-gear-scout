"""Scoring-engine tests for poe2_gear_scout.py and pob_import.py. Owner only (not shipped to players).

    py -3 -m unittest discover -s tests

The scoring module reads its build at import time, so each build is loaded as its own module
(GEAR_SCOUT_BUILD picks the build). Nothing here reads or writes the real save file.
"""
import base64
import glob
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
import zlib

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import pob_import  # noqa: E402

_MODS = {}


def gs(build):
    """poe2_gear_scout loaded for one build (deadeye / lich / arc)."""
    if build not in _MODS:
        os.environ["GEAR_SCOUT_BUILD"] = build
        try:
            spec = importlib.util.spec_from_file_location(f"gs_{build}", os.path.join(REPO, "poe2_gear_scout.py"))
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
        finally:
            del os.environ["GEAR_SCOUT_BUILD"]
        _MODS[build] = m
    G = _MODS[build]
    G.set_char({})                         # default character for every test
    return G


def item(cls, lines, name="Test Item", base="Test Base", rarity="Rare", props=(), ilvl=70, implicit=()):
    out = [f"Item Class: {cls}", f"Rarity: {rarity}", name, base, "--------"]
    if props:
        out += list(props) + ["--------"]
    out += [f"Item Level: {ilvl}", "--------"]
    if implicit:
        out += [f"{l} (implicit)" for l in implicit] + ["--------"]
    out += list(lines)
    return "\n".join(out) + "\n"


def state(G, act=7, res=60, equipped=None, history=None):
    st = {"equipped": dict(equipped or {}), "act": act, "panel": None, "history": list(history or [])}
    G.set_panel(st, {"Fire": res, "Cold": res, "Lightning": res, "Chaos": 0}, act)
    return st


def points(G, lines, slot="Amulet", st=None, cls="Amulets"):
    """Points one item with these mod lines adds in `slot` (the sweep harness's model)."""
    st = st or state(G)
    cur = G.worn_set(st)
    it = G.parse_item(item(cls, lines))
    t = dict(cur); t[slot] = it
    return G.compare_sets(cur, t, G.gear_base_res(st), G.res_target(st))[0]


RING = """Item Class: Rings
Rarity: Rare
Storm Loop
Sapphire Ring
--------
Requires: Level 50
--------
Item Level: 70
--------
+25% to Cold Resistance (implicit)
--------
+70 to maximum Life
+35% to Fire Resistance
+30% to Lightning Resistance
"""
RING_ADV = """Item Class: Rings
Rarity: Rare
Storm Loop
Sapphire Ring
--------
Requires: Level 50
--------
Item Level: 70
--------
{ Implicit Modifier — Elemental, Cold, Resistance }
+25(20-30)% to Cold Resistance (implicit)
--------
{ Prefix Modifier "Virile" (Tier: 3) — Life }
+70(65-79) to maximum Life
{ Suffix Modifier "of the Furnace" (Tier: 2) — Elemental, Fire, Resistance }
+35(31-35)% to Fire Resistance
{ Suffix Modifier "of the Thunderhead" (Tier: 3) — Elemental, Lightning, Resistance }
+30(26-30)% to Lightning Resistance
"""


class NotGearTest(unittest.TestCase):          # fix 1
    def test_deadeye_rejects_other_classes(self):
        G = gs("deadeye")
        for cls in ("Shields", "Foci", "Wands", "Staves", "Sceptres", "Jewels", "Life Flasks", "Skill Gems",
                    "Stackable Currency", "Crossbows"):
            it = G.parse_item(item(cls, ["+60 to maximum Life", "+30% to Fire Resistance"]))
            self.assertEqual(it["slot"], G.NOT_GEAR, cls)
            ev = G.evaluate(it, state(G))
            self.assertTrue(ev[0].startswith("Not gear this build uses"), ev[0])
            st = state(G)
            self.assertFalse(G.history_add(st, it["raw"]))
            self.assertEqual(st["history"], [])

    def test_caster_slots(self):
        for b in ("lich", "arc"):
            G = gs(b)
            self.assertEqual(G.parse_item(item("Foci", ["+30 to maximum Energy Shield"]))["slot"], "Off hand")
            self.assertEqual(G.parse_item(item("Wands", ["+1 to Level of all Spell Skills"]))["slot"], "Weapon")
            self.assertEqual(G.parse_item(item("Bows", []))["slot"], G.NOT_GEAR)
            self.assertEqual(G.parse_item(item("Jewels", []))["slot"], G.NOT_GEAR)

    def test_gear_res_sum_ignores_junk_keys(self):
        G = gs("deadeye")
        wand = item("Wands", ["+40% to Fire Resistance"])
        st = {"equipped": {"Wands": wand, "Ring 1": RING}, "act": 1, "panel": None, "history": []}
        self.assertEqual(G.gear_res_sum(st)["Fire"], 35.0)


class AnchoredToPlayerTest(unittest.TestCase):  # fix 3
    def test_other_targets_not_scored(self):
        G = gs("deadeye")
        lines = ["Enemies you Curse have -6% to Chaos Resistance", "Minions have +24% to all Elemental Resistances",
                 "Your Minions have 20% increased maximum Life", "Allies in your Presence have +18% to all Elemental Resistances",
                 "Companions have 15% increased maximum Life", "Shades have 25% increased maximum Life",
                 "Totems have 20% increased maximum Life"]
        st = G.stats_from_mods(lines)
        self.assertEqual(st["life"], 0)
        self.assertEqual(st.get("life_pct", 0), 0)
        self.assertEqual(st["res"], {e: 0.0 for e in G.ELEMENTS})
        self.assertAlmostEqual(points(G, lines), 0.0, places=3)
        it = G.parse_item(item("Amulets", lines))
        text = "\n".join(G._mod_changes(it, None, "Amulet"))
        self.assertIn("applies to enemies", text)
        self.assertIn("buffs allies or minions", text)

    def test_lich_curse_chaos_res_is_damage(self):
        G = gs("lich")
        self.assertGreater(points(G, ["Enemies you Curse have -6% to Chaos Resistance"]), 5)
        self.assertEqual(G.stats_from_mods(["Enemies you Curse have -6% to Chaos Resistance"])["res"]["Chaos"], 0)


class LoadSaveTest(unittest.TestCase):           # fix 6
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "gear_scout_save.json")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, content):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))

    def test_corrupt_file_is_backed_up(self):
        G = gs("deadeye")
        self.write('{"equipped": {')
        st = G.load_state(self.path)
        self.assertEqual(st["equipped"], {})
        self.assertTrue(glob.glob(self.path + ".bad-*"))
        self.assertTrue(G.LOAD_WARNINGS)

    def test_bad_fields_dropped_one_by_one(self):
        for b in ("deadeye", "lich"):
            G = gs(b)
            self.write({"equipped": {"Ring 1": RING, G.PROF["weapon"]: "garbage", "Wands": item("Wands", [])},
                        "history": [None, RING, 5], "act": "abc",
                        "panel": {"res": {"Fire": 1, "Cold": 1, "Lightning": 1}, "act": 3}})
            st = G.load_state(self.path)
            self.assertEqual(list(st["equipped"]), ["Ring 1"])
            self.assertEqual(st["history"], [RING])
            self.assertEqual(st["act"], 1)
            self.assertIsNone(st["panel"])
            G.status_lines(st); G.best_set_lines(st); G.history_lines(st)     # no crash

    def test_act_clamped_and_panel_without_gear(self):
        G = gs("deadeye")
        self.write({"equipped": {}, "act": 99, "history": [],
                    "panel": {"res": {"Fire": 1, "Cold": 1, "Lightning": 1, "Chaos": 0}, "act": 3}})
        st = G.load_state(self.path)
        self.assertEqual(st["act"], 7)
        self.assertEqual(st["panel"]["gear"]["Fire"], 0.0)
        self.assertIsNotNone(G.current_res(st))

    def test_sceptre_migration_guarded(self):
        G = gs("lich")
        sceptre = item("Sceptres", ["+30 to Intelligence"], props=["Spirit: 100"])
        self.write({"equipped": {"Weapon": sceptre}, "history": []})
        st = G.load_state(self.path)
        self.assertEqual(list(st["equipped"]), ["Off hand"])

    def test_atomic_save(self):
        G = gs("deadeye")
        G.save_state({"equipped": {}, "act": 2, "panel": None, "history": []}, self.path)
        self.assertFalse(os.path.exists(self.path + ".tmp"))
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["act"], 2)


class GameFocusTest(unittest.TestCase):          # fix 7
    def test_exe_names(self):
        G = gs("deadeye")
        for n in (r"C:\Games\Path of Exile 2\PathOfExile.exe", r"D:\Steam\PathOfExileSteam.exe", "PathOfExile_x64EGS.exe"):
            self.assertTrue(G.is_game_exe(n), n)
        for n in (r"C:\Program Files\Google\Chrome\chrome.exe", "Discord.exe", "firefox.exe", ""):
            self.assertFalse(G.is_game_exe(n), n)


class ThreadsTest(unittest.TestCase):            # fix 8
    def test_no_tk_calls_from_worker_threads(self):
        for f in ("poe2_gear_scout.py", "updater.py"):
            with open(os.path.join(REPO, f), encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn("root.after(0", src, f)


class IdentityTest(unittest.TestCase):           # fix 9
    def test_copy_and_advanced_copy_are_one_item(self):
        G = gs("deadeye")
        self.assertEqual(G.parse_item(RING)["id"], G.parse_item(RING_ADV)["id"])
        st = state(G)
        G.history_add(st, RING); G.history_add(st, RING_ADV)
        self.assertEqual(len(st["history"]), 1)
        self.assertTrue(G.history_remove(st, RING))
        self.assertEqual(st["history"], [])

    def test_best_set_never_uses_one_ring_twice(self):
        G = gs("deadeye")
        st = state(G, equipped={"Ring 1": RING}, history=[RING_ADV])
        sel = G.best_set(st)[0]
        self.assertIsNone(sel["Ring 2"])
        ev = G.evaluate(G.parse_item(RING_ADV), st)
        self.assertIn("wearing this in Ring 1", ev[0])


class ConditionalTest(unittest.TestCase):        # fix 10
    def test_partial_and_zero_credit(self):
        G = gs("arc")
        self.assertAlmostEqual(G.stats_from_mods(["31% increased Cast Speed while on Full Mana"])["cast_speed"], 31 * G.COND_CREDIT)
        self.assertEqual(points(G, ["22% more Spell Damage while wielding a Melee Weapon"]), 0)
        self.assertEqual(points(G, ["76% more Spell Damage with Spells that cost Life"]), 0)
        self.assertGreater(points(G, ["Gain 10% of Damage as Extra Fire Damage with Spells"]), 10)
        D = gs("deadeye")
        self.assertEqual(points(D, ["Gain 10% of Damage as Extra Fire Damage with Spells"]), 0)
        self.assertAlmostEqual(D.stats_from_mods(["70% increased Attack Damage while Surrounded"])["attack_dmg"], 70 * D.COND_CREDIT)


class MaxResTest(unittest.TestCase):             # fix 11
    def test_max_res_is_not_res(self):
        G = gs("deadeye")
        st = G.stats_from_mods(["+3% to Maximum Fire Resistance", "+2% to all Maximum Elemental Resistances"])
        self.assertEqual(st["res"]["Fire"], 0)
        self.assertEqual(st["max_res"], {"Fire": 5.0, "Cold": 2.0, "Lightning": 2.0, "Chaos": 0.0})

    def test_max_res_counts_when_over_the_cap(self):
        G = gs("deadeye")
        self.assertEqual(points(G, ["+3% to Maximum Fire Resistance"], st=state(G, res=60)), 0)
        self.assertGreater(points(G, ["+3% to Maximum Fire Resistance"], st=state(G, res=90)), 10)
        self.assertLess(points(G, ["+3% to Maximum Fire Resistance"], st=state(G, act=3, res=90)), 2)   # campaign


class ActClampTest(unittest.TestCase):           # fix 12
    def test_clamp(self):
        G = gs("deadeye")
        self.assertEqual(G.clamp_act(9), 7)
        self.assertEqual(G.clamp_act(0), 1)
        self.assertEqual(G.clamp_act("x", default=3), 3)
        st = {"equipped": {}, "act": 1, "panel": None, "history": []}
        G.set_panel(st, {"Fire": 0, "Cold": 0, "Lightning": 0, "Chaos": 0}, 12)
        self.assertEqual(st["act"], 7)


class FlavorTextTest(unittest.TestCase):         # fix 13
    def test_unique_flavor_and_gem_text_are_not_mods(self):
        G = gs("deadeye")
        uniq = ("Item Class: Amulets\nRarity: Unique\nAstramentis\nStellar Amulet\n--------\nItem Level: 80\n--------\n"
                "+12 to all Attributes (implicit)\n--------\n+90 to all Attributes\n--------\n"
                "The stars are tools, forged of 30% increased maximum life\n")
        it = G.parse_item(uniq)
        self.assertEqual(it["mods"], ["+12 to all Attributes", "+90 to all Attributes"])
        gem = ("Item Class: Skill Gems\nRarity: Gem\nLightning Arrow\n--------\nLevel: 15\n--------\n"
               "Fire an arrow. +30% to maximum life\n")
        self.assertEqual(G.parse_item(gem)["mods"], [])


def pob_code(items, slots, stats=""):
    item_xml = "".join(f'<Item id="{k}">{v}</Item>' for k, v in items.items())
    slot_xml = "".join(f'<Slot name="{n}" itemId="{i}"/>' for n, i in slots.items())
    xml = (f'<?xml version="1.0"?><PathOfBuilding2><Build className="Ranger" ascendClassName="None" level="20">'
           f'{stats}</Build><Items activeItemSet="1"><ItemSet id="1">{slot_xml}</ItemSet>{item_xml}</Items>'
           f'</PathOfBuilding2>')
    return base64.urlsafe_b64encode(zlib.compress(xml.encode())).decode()


class PobImportTest(unittest.TestCase):          # fix 14
    def test_modrange_children_unmapped_slots_and_ascendancy(self):
        ring = ("Rarity: RARE\nStorm Loop\nAmethyst Ring\nImplicits: 1\n+(7-13)% to Chaos Resistance\n"
                "+(60-70) to maximum Life\n")
        items = {1: ring + '<ModRange id="1" range="1"/><ModRange id="2" range="0"/>', 2: ring}
        code = pob_code(items, {"Ring 1": 1, "Ring 3": 2},
                        '<PlayerStat stat="Life" value="3000"/><PlayerStat stat="EnergyShield" value="0"/>')
        b = pob_import.import_build(code, REPO, "Bow", "Quiver")
        text = b["items"]["Ring 1"]
        self.assertIn("+13% to Chaos Resistance", text)
        self.assertIn("+60 to maximum Life", text)
        self.assertTrue(any(s.startswith("Ring 3") for s in b["skipped"]), b["skipped"])
        self.assertEqual(b["info"]["ascendancy"], "")
        self.assertEqual(b["info"]["Life"], 3000)


class DisplayMatchesModelTest(unittest.TestCase):   # fix 15
    def test_damage_list_only_has_scored_lines(self):
        G = gs("deadeye")
        it = G.parse_item(item("Amulets", ["+1 to Level of all Spell Skills", "43% increased Damage with Bow Skills",
                                           "24% increased Critical Hit Chance for Spells"]))
        text = G._mod_changes(it, None, "Amulet")
        dmg = text[text.index("Damage changes:") + 1:text.index("Not scored:")]
        self.assertEqual(dmg, ["+ 43% increased Damage with Bow Skills"])
        self.assertTrue(any("Spell Skills" in l for l in text[text.index("Not scored:"):]))


class BuildModelTest(unittest.TestCase):         # per-build scoring gaps
    def test_all_skill_levels_and_skill_speed(self):
        for b in ("deadeye", "lich", "arc"):
            G = gs(b)
            self.assertGreater(points(G, ["+1 to Level of all Skills"]), 30, b)
            self.assertGreater(points(G, ["4% increased Skill Speed"]), 3, b)
            self.assertGreater(points(G, ["23% of Damage taken Recouped as Life"]), 5, b)

    def test_deadeye_stats(self):
        G = gs("deadeye")
        for l in ("Hits with this Weapon Penetrate 20% Lightning Resistance", "43% increased Damage with Bow Skills",
                  "Bow Attacks have +50% Surpassing chance to fire an additional Projectile", "+600 to Accuracy Rating",
                  "32% increased Effect of your Mark Skills", "Enemies you Mark take 6% increased Damage",
                  "Projectile Attacks have 30% chance to Chain", "Gain Deflection Rating equal to 25% of Evasion Rating"):
            st = state(G, equipped={"Body Armour": item("Body Armours", [], props=["Evasion Rating: 500"])})
            self.assertGreater(points(G, [l], st=st), 1, l)
        self.assertGreater(points(G, ["30% increased Evasion Rating"], st=state(
            G, equipped={"Body Armour": item("Body Armours", [], props=["Evasion Rating: 500"])})), 1)

    def test_lich_dot_model(self):
        G = gs("lich")
        for l in ("82% increased Damage over Time", "+18% to Chaos Damage over Time Multiplier",
                  "35% increased Skill Effect Duration", "11% increased Curse Magnitudes",
                  "34% increased Withered Magnitude", "Enemies Hindered by you take 6% increased Chaos Damage",
                  "48% increased maximum Energy Shield", "26% increased Energy Shield Recharge Rate",
                  "8% increased maximum Mana"):
            st = state(G, equipped={"Helmet": item("Helmets", [], props=["Energy Shield: 300"])})
            self.assertGreater(points(G, [l], st=st), 3, l)
        for l in ("Gain 45% of Damage as Extra Chaos Damage", "Damage Penetrates 12% Elemental Resistances",
                  "24% increased Critical Hit Chance for Spells"):
            self.assertEqual(points(G, [l]), 0, l)
        self.assertGreaterEqual(points(G, ["+100 to maximum Energy Shield"]), points(G, ["+100 to maximum Life"]))

    def test_arc_model(self):
        G = gs("arc")
        for l in ("82% increased Elemental Damage", "Damage Penetrates 15% Lightning Resistance",
                  "28% increased Critical Spell Damage Bonus", "31% increased Critical Hit Chance",
                  "+24% to Critical Damage Bonus", "96% increased chance to Shock",
                  "18% increased Magnitude of Shock you inflict", "42% increased Exposure Effect",
                  "Spell Skills have 13% increased Area of Effect"):
            self.assertGreater(points(G, [l]), 2, l)
        self.assertGreater(points(G, ["24% increased Critical Hit Chance for Spells"]), 24 * 0.002 * 300 * 0.9)

    def test_pob_life_sets_percent_life_and_ci(self):
        G = gs("lich")
        G.set_char({"pob": {"stats": {"Life": 3000, "EnergyShield": 1000, "Mana": 800}}})
        self.assertAlmostEqual(points(G, ["10% increased maximum Life"]), 300, places=3)
        G.set_char({"pob": {"stats": {"Life": 1, "EnergyShield": 6000, "Mana": 800}}})
        self.assertEqual(points(G, ["+80 to maximum Life"]), 0)
        self.assertEqual(points(G, ["+80 to maximum Energy Shield"]), 80)
        G.set_char({})
        D = gs("deadeye")
        self.assertAlmostEqual(points(D, ["10% increased maximum Life"]), 150, places=3)


class RingAndFocusStillWorkTest(unittest.TestCase):
    def test_ring_choice_and_wrong_offhand(self):
        G = gs("deadeye")
        weak = RING.replace("+70 to maximum Life", "+10 to maximum Life").replace("Storm Loop", "Weak Loop")
        st = state(G, equipped={"Ring 1": RING, "Ring 2": weak})
        better = RING.replace("Storm Loop", "Best Loop").replace("+70 to maximum Life", "+90 to maximum Life")
        self.assertEqual(G.ring_choice(G.parse_item(better), st)["slot"], "Ring 2")
        L = gs("lich")
        sc = L.parse_item(item("Sceptres", ["+30 to Intelligence"], props=["Spirit: 100"]))
        self.assertTrue(L.is_wrong_offhand(sc))
        self.assertEqual(sc["stats"]["spirit"], 0)


if __name__ == "__main__":
    unittest.main()


class TextColorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.G = gs("deadeye")

    def tearDown(self):
        self.G.C_TEXT, self.G.C_DIM = self._saved

    def setUp(self):
        self._saved = (self.G.C_TEXT, self.G.C_DIM)

    def test_valid_color_sets_text_and_dim(self):
        self.G.apply_text_color("#FFFFFF")
        self.assertEqual(self.G.C_TEXT, "#ffffff")
        self.assertNotEqual(self.G.C_DIM, self.G.C_TEXT)

    def test_bad_color_is_ignored(self):
        before = self.G.C_TEXT
        for bad in (None, "", "red", "#12345", "#gggggg", 12):
            self.G.apply_text_color(bad)
        self.assertEqual(self.G.C_TEXT, before)
