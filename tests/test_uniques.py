"""Unique-item special effects: PoB lua parsing, lookup, per-build ratings, worn-unique loss and the
Mordecai hook. Owner only (not shipped to players).

    py -3 -m unittest discover -s tests
"""
import importlib.util
import json
import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_scoring import gs, item, state  # noqa: E402


def _tool():
    spec = importlib.util.spec_from_file_location("build_uniques", os.path.join(REPO, "tools", "build_uniques.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def load(name):
    with open(os.path.join(REPO, name), encoding="utf-8") as f:
        return json.load(f)


# Real PoB-PoE2 1.0 blocks (src/Data/Uniques/bow.lua, ring.lua), trimmed to three uniques.
LUA = """-- Item data (c) Grinding Gear Games

return {
-- Weapon: Bow
[[
Death's Harp
Dualstring Bow
Variant: 0.2.0
Variant: 0.3.0
Variant: 0.5.0
Variant: Current
Implicits: 1
Bow Attacks have +50% Surpassing chance to fire an additional Projectile
{variant:1}+(50-70)% to Critical Damage Bonus
{variant:2}+(30-40)% to Critical Damage Bonus
{variant:3,4}+(20-25)% to Critical Damage Bonus
{variant:1,2,3}Bow Attacks fire 3 additional Arrows
Gain (20-30) Life per enemy killed
Gain (12-18) Mana per enemy killed
{variant:4}Bow Attacks have +(250-330)% Surpassing chance to fire an additional Projectile
]],[[
Fairgraves' Curse
Artillery Bow
League: Rise of the Abyssal
Implicits: 2
Grants Skill: Level (1-20) Phantasmal Arrow
Bow Rain Skills fire 50% increased number of Projectiles
Adds (76-98) to (126-193) Fire Damage
(200-300)% increased Flammability Magnitude
(75-100)% increased Ignite Magnitude
30% reduced Life Recovery rate
-30 Physical Damage taken from Hits
Attack Hits inflict Spectral Fire for 8 seconds
]],
-- Ring
[[
Blackflame
Amethyst Ring
Variant: Pre 0.5.0
Variant: Current
Implicits: 1
{tags:chaos}+(7-13)% to Chaos Resistance
{tags:mana}(15-30)% increased Mana Regeneration Rate
{tags:fire}Ignite you inflict deals Chaos Damage instead of Fire Damage
{variant:1}{tags:fire}50% increased Ignite Magnitude
{variant:2}{tags:fire}(80-100)% increased Ignite Magnitude
{variant:1}{tags:fire}50% increased Ignite Duration on Enemies
{variant:2}{tags:fire}(60-75)% reduced Ignite Duration on Enemies
{variant:2}{tags:fire,chaos}Withered you inflict also increases Fire Hit Damage Taken
{variant:2}{tags:fire}Withered does not expire on Enemies Ignited by you
]],
}
"""

BLACKFLAME = """Item Class: Rings
Rarity: Unique
Blackflame
Amethyst Ring
--------
Requires: Level 30
--------
Item Level: 70
--------
+10% to Chaos Resistance (implicit)
--------
20% increased Mana Regeneration Rate
Ignite you inflict deals Chaos Damage instead of Fire Damage
90% increased Ignite Magnitude
65% reduced Ignite Duration on Enemies
Withered you inflict also increases Fire Hit Damage Taken
Withered does not expire on Enemies Ignited by you
--------
A flame that burns black.
"""

HELM = """Item Class: Helmets
Rarity: Unique
Test Crown
Leather Hood
--------
Evasion Rating: 100
--------
Item Level: 70
--------
+40 to maximum Life
Your Marks have a mysterious glow
--------
Flavor text.
"""

DATA = {"uniques": [
    {"name": "Test Crown", "base": "Leather Hood", "class": "Helmets", "implicits": [],
     "mods": [{"text": "+(30-50) to maximum Life"}, {"text": "Your Marks have a mysterious glow"}]},
    {"name": "Blackflame", "base": "Amethyst Ring", "class": "Rings", "implicits": [], "mods": []},
    {"name": "Twin", "base": "Gold Ring", "class": "Rings", "implicits": [], "mods": [{"text": "Odd effect A"}]},
    {"name": "Twin", "base": "Iron Ring", "class": "Rings", "implicits": [], "mods": [{"text": "Odd effect B"}]},
]}


def effects(rules, build="deadeye", **extra):
    return dict({"builds": {build: rules}}, **extra)


class LuaParsing(unittest.TestCase):
    def setUp(self):
        self.T = _tool()
        self.u = {u["name"]: u for u in (self.T.parse_unique(s, b) for s, b in self.T.parse_lua(LUA)) if u}

    def test_current_variant_only(self):
        harp = self.u["Death's Harp"]
        self.assertEqual(harp["class"], "Bows")
        self.assertEqual([l["text"] for l in harp["implicits"]],
                         ["Bow Attacks have +50% Surpassing chance to fire an additional Projectile"])
        texts = [l["text"] for l in harp["mods"]]
        self.assertIn("+(20-25)% to Critical Damage Bonus", texts)
        self.assertNotIn("+(50-70)% to Critical Damage Bonus", texts)
        self.assertFalse(any("3 additional Arrows" in t for t in texts))
        self.assertIn("Bow Attacks have +(250-330)% Surpassing chance to fire an additional Projectile", texts)

    def test_tags_stripped_and_old_variant_dropped(self):
        bf = self.u["Blackflame"]
        self.assertEqual(bf["class"], "Rings")
        self.assertEqual(bf["implicits"], [{"text": "+(7-13)% to Chaos Resistance"}])
        texts = [l["text"] for l in bf["mods"]]
        self.assertIn("(80-100)% increased Ignite Magnitude", texts)
        self.assertNotIn("50% increased Ignite Magnitude", texts)
        self.assertTrue(all("{" not in t for t in texts))

    def test_granted_skill_is_an_implicit(self):
        fg = self.u["Fairgraves' Curse"]
        self.assertEqual(fg["league"], "Rise of the Abyssal")
        self.assertEqual(fg["grants"], ["Level (1-20) Phantasmal Arrow"])
        self.assertEqual(len(fg["implicits"]), 2)

    def test_special_lines_use_the_app_scorer(self):
        G = gs("deadeye")
        harp = self.T.special_lines(G, self.u["Death's Harp"])
        self.assertEqual(harp, [])                    # surpassing projectiles are scored, crit is a dead stat
        fg = self.T.special_lines(G, self.u["Fairgraves' Curse"])
        self.assertIn("Attack Hits inflict Spectral Fire for 8 seconds", fg)
        self.assertNotIn("Adds (76-98) to (126-193) Fire Damage", fg)   # a bow's local damage
        bf = self.T.special_lines(gs("lich"), self.u["Blackflame"])
        self.assertNotIn("(15-30)% increased Mana Regeneration Rate", bf)
        self.assertIn("Withered does not expire on Enemies Ignited by you", bf)

    def test_concrete_uses_middle_of_range(self):
        self.assertEqual(self.T.concrete("+(20-30) to maximum Life"), "+25 to maximum Life")
        self.assertEqual(self.T.concrete("(0.5-1.5)% of Damage"), "1% of Damage")


class ShippedData(unittest.TestCase):
    def test_uniques_data(self):
        d = load("uniques_data.json")
        self.assertIn("PathOfBuilding-PoE2", d["source"])
        names = {u["name"] for u in d["uniques"]}
        self.assertGreater(len(names), 200)
        for n in ("Death's Harp", "Blackflame"):
            self.assertIn(n, names)

    def test_unique_effects_table(self):
        """Every rating names a real unique, a special line it has, a known verdict, a reason and a source."""
        d = load("uniques_data.json")
        by_name = {}
        for u in d["uniques"]:
            by_name.setdefault(u["name"], []).append(u)
        eff = load("unique_effects.json")
        bad_words = re.compile(r"honest|truth|frank|candid", re.I)
        for build, table in eff["builds"].items():
            G = gs(build)
            self.assertGreaterEqual(len(table), 20, build)
            for name, rules in table.items():
                self.assertIn(name, by_name, f"{build}: {name}")
                special = [l for u in by_name[name] for l in u["special"].get(build, [])]
                for r in rules if isinstance(rules, list) else [rules]:
                    where = f"{build}: {name}"
                    self.assertIn(r.get("verdict"), ("rated", "enabling", "useless", "conflict"), where)
                    self.assertTrue(r.get("reason") and r.get("source", "").startswith("http"), where)
                    self.assertIn(r.get("confidence"), ("high", "medium", "low"), where)
                    self.assertFalse(bad_words.search(r.get("reason", "") + r.get("short", "")), where)
                    if r["verdict"] == "rated":
                        self.assertIsInstance(r.get("rating"), (int, float), where)
                    if r["verdict"] == "conflict" and "rating" in r:
                        self.assertLess(r["rating"], 0, where)
                    if r.get("line"):
                        want = G.norm_line(r["line"])
                        self.assertTrue(any(want in G.norm_line(s) for s in special), f"{where}: {r['line']}")


class Lookup(unittest.TestCase):
    def setUp(self):
        self.G = gs("deadeye")
        self.G.load_unique_tables(data=DATA, effects=effects({}))

    def tearDown(self):
        self.G.load_unique_tables()

    def test_by_name(self):
        it = self.G.parse_item(BLACKFLAME)
        self.assertEqual(it["name"], "Blackflame")
        self.assertEqual(it["base"], "Amethyst Ring")
        self.assertEqual(self.G.unique_entry(it)["base"], "Amethyst Ring")

    def test_same_name_picks_base(self):
        txt = item("Rings", ["Odd effect B"], name="Twin", base="Iron Ring", rarity="Unique")
        self.assertEqual(self.G.unique_entry(self.G.parse_item(txt))["base"], "Iron Ring")

    def test_unidentified_names_candidates(self):
        txt = "Item Class: Rings\nRarity: Unique\nGold Ring\n--------\nItem Level: 70\n--------\nUnidentified\n"
        it = self.G.parse_item(txt)
        self.assertEqual(self.G.unidentified_unique_note(it), ["Unidentified unique: could be Twin. "
                                                                "Identify it, then copy it again."])

    def test_norm_line_matches_pob_and_game_text(self):
        n = self.G.norm_line
        self.assertEqual(n("+(20-25)% to Critical Damage Bonus"), n("+23% to Critical Damage Bonus"))
        self.assertEqual(n("+23(20-25)% to Critical Damage Bonus"), n("+23% to Critical Damage Bonus"))

    def test_rares_have_no_unique_info(self):
        it = self.G.parse_item(item("Rings", ["Ignite you inflict deals Chaos Damage instead of Fire Damage"]))
        self.assertIsNone(self.G.unique_info(it))
        self.assertEqual(self.G.unique_points(it), 0.0)


class Ratings(unittest.TestCase):
    def setUp(self):
        self.G = gs("deadeye")

    def tearDown(self):
        self.G.MORDECAI_HOOK = None
        self.G.load_unique_tables()

    def test_rating_in_points_and_breakdown(self):
        G = self.G
        G.load_unique_tables(data=DATA, effects=effects({"Test Crown": {
            "verdict": "rated", "rating": 40, "short": "Marks glow", "reason": "test reason"}}))
        helm = G.parse_item(HELM)
        st = state(G)
        cur, trials = G.trial_sets(helm, st)
        pts, _, _, _, parts = G.compare_sets(cur, trials[0][2], G.gear_base_res(st), G.res_target(st))
        self.assertAlmostEqual(parts["unique"], 40.0)
        self.assertIn("unique effect +40", G.points_breakdown(parts))
        out = G.evaluate(helm, st)
        self.assertIn("Special effect: Marks glow — rated +40 for your build (test reason)", out)
        self.assertFalse(any("Ask Mordecai" in l for l in out))
        self.assertEqual(G.unique_unrated(helm), [])

    def test_verdict_kinds(self):
        G = self.G
        cases = {"enabling": ("build-enabling, rated +150", 150.0), "useless": ("does nothing for Lightning Arrow", 0.0),
                 "conflict": ("works against your build: r (-60)", -60.0)}
        for verdict, (text, pts) in cases.items():
            G.load_unique_tables(data=DATA, effects=effects({"Test Crown": {"verdict": verdict, "reason": "r",
                                                                            "short": "glow"}}))
            helm = G.parse_item(HELM)
            self.assertAlmostEqual(G.unique_points(helm), pts, msg=verdict)
            line = next(l for l in G.unique_item_lines(helm) if l.startswith("Special effect:"))
            self.assertIn(text, line, verdict)

    def test_configurable_enabling_points(self):
        G = self.G
        G.load_unique_tables(data=DATA, effects=effects({"Test Crown": {"verdict": "enabling", "reason": "r"}},
                                                        enabling_points=200))
        self.assertAlmostEqual(G.unique_points(G.parse_item(HELM)), 200.0)

    def test_line_rule_only_covers_its_line(self):
        G = self.G
        G.load_unique_tables(data=DATA, effects=effects({"Blackflame": [
            {"verdict": "useless", "line": "Ignite you inflict deals Chaos Damage", "reason": "no ignite"},
            {"verdict": "conflict", "rating": -20, "line": "reduced Ignite Duration", "reason": "x"},
            {"verdict": "rated", "rating": 99, "line": "a line this copy doesn't have", "reason": "x"}]}))
        bf = G.parse_item(BLACKFLAME)
        self.assertAlmostEqual(G.unique_points(bf), -20.0)
        unrated = G.unique_unrated(bf)
        self.assertIn("Withered does not expire on Enemies Ignited by you", unrated)
        self.assertNotIn("Ignite you inflict deals Chaos Damage instead of Fire Damage", unrated)
        self.assertNotIn("20% increased Mana Regeneration Rate", unrated)          # plain, scored

    def test_unrated_shows_ask_mordecai(self):
        G = self.G
        G.load_unique_tables(data=DATA, effects=effects({}))
        out = G.evaluate(G.parse_item(HELM), state(G))
        self.assertIn("Special effect not rated — Ask Mordecai: Your Marks have a mysterious glow", out)
        self.assertEqual(G.verdict_tag("Special effect not rated — Ask Mordecai: x"), "mid")
        self.assertTrue(any("(unique special effect, see above)" in l for l in out))

    def test_mordecai_hook(self):
        G = self.G
        self.assertFalse(G.ask_mordecai("text", "q"))
        got = []
        G.MORDECAI_HOOK = lambda text, q: got.append((text, q))
        self.assertTrue(G.ask_mordecai("item text", "question?"))
        self.assertEqual(got, [("item text", "question?")])
        q = G.mordecai_question(G.parse_item(HELM), "Your Marks have a mysterious glow")
        self.assertIn("Test Crown", q)
        self.assertIn("Your Marks have a mysterious glow", q)

    def test_unknown_unique_does_not_crash(self):
        G = self.G
        G.load_unique_tables(data={}, effects={})
        txt = item("Gloves", ["+30 to maximum Life", "Something no one has seen before"], name="Brand New",
                   base="Suede Bracers", rarity="Unique")
        it = G.parse_item(txt)
        info = G.unique_info(it)
        self.assertFalse(info["known"])
        self.assertEqual(info["unrated"], ["Something no one has seen before"])
        out = G.evaluate(it, state(G))
        self.assertTrue(out[0].startswith(("UPGRADE", "SIDEGRADE", "NOT AN UPGRADE")))

    def test_missing_files_do_not_crash(self):
        G = self.G
        G.load_unique_tables(data={"uniques": "broken"}, effects={"builds": []})
        self.assertEqual(G.unique_points(G.parse_item(HELM)), 0.0)


class WornUnique(unittest.TestCase):
    def setUp(self):
        self.G = gs("deadeye")
        self.G.load_unique_tables(data=DATA, effects=effects({"Test Crown": {
            "verdict": "enabling", "short": "Marks glow", "reason": "core of the build"}}))

    def tearDown(self):
        self.G.load_unique_tables()

    def test_replacing_an_enabling_helmet_shows_the_loss(self):
        G = self.G
        st = state(G, equipped={"Helmet": HELM})
        rare = G.parse_item(item("Helmets", ["+90 to maximum Life", "+30% to Fire Resistance"], name="Big Hood",
                                 base="Leather Hood", props=("Evasion Rating: 120",)))
        out = G.evaluate(rare, st)
        self.assertTrue(out[0].startswith("NOT AN UPGRADE"), out[0])
        self.assertIn("unique effect -150", next(l for l in out if l.startswith("Points:")))
        self.assertTrue(any(l.startswith("You lose Test Crown's special effect: Marks glow (-150).") for l in out))

    def test_same_unique_is_not_a_loss(self):
        G = self.G
        st = state(G, equipped={"Helmet": HELM})
        out = G.evaluate(G.parse_item(HELM), st)
        self.assertFalse(any(l.startswith("You lose") for l in out))

    def test_ring_pair_and_best_set_keep_the_unique(self):
        G = self.G
        G.load_unique_tables(data=DATA, effects=effects({"Blackflame": {"verdict": "enabling", "reason": "r"}}))
        rare = item("Rings", ["+60 to maximum Life", "+30% to Fire Resistance"], name="Good Ring", base="Ruby Ring")
        other = item("Rings", ["+20 to maximum Life"], name="Meh Ring", base="Iron Ring")
        st = state(G, equipped={"Ring 1": BLACKFLAME, "Ring 2": other}, history=[rare])
        ch = G.ring_choice(G.parse_item(rare), st)
        self.assertEqual(ch["slot"], "Ring 2")               # replace the plain ring, keep Blackflame
        out = G.evaluate_ring(G.parse_item(rare), st)
        self.assertTrue(any(l.startswith("You lose Blackflame's") for l in out))   # in the Ring 1 section
        sel, *_ = G.best_set(st)
        self.assertEqual(sel["Ring 1"]["name"], "Blackflame")
        self.assertEqual(sel["Ring 2"]["name"], "Good Ring")

    def test_history_and_best_set_lines(self):
        G = self.G
        st = state(G, history=[HELM])
        lines = [t for t, *_ in G.history_lines(st)]
        self.assertTrue(any("effect +150" in t for t in lines))
        lines = [t for t, _ in G.best_set_lines(st)]
        self.assertTrue(any("+150 unique effect" in t for t in lines))

    def test_craft_scorer_with_a_worn_unique(self):
        G = self.G
        import craft
        before = getattr(craft, "G", None)
        craft.init(G)
        try:
            st = state(G, equipped={"Helmet": HELM})
            rare = G.parse_item(item("Helmets", ["+90 to maximum Life"], name="Big Hood", base="Leather Hood",
                                     props=("Evasion Rating: 120",)))
            sc = craft.Scorer(st, rare, "Leather Hood")
            self.assertLess(sc.item_score(rare), -50)         # the enabling unique's loss is in "Item now"
            self.assertEqual(craft.analyse(G.parse_item(HELM), st)[1][0],
                             "Uniques can't be crafted with these orbs.")
        finally:
            craft.init(before)


if __name__ == "__main__":
    unittest.main()
