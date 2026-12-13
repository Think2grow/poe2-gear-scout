"""Custom build profiles (build_profiles.py), the picker's custom builds and the scoring models for the
new archetypes. Owner only (not shipped to players).

    py -3 -m unittest tests.test_profiles

Custom builds live in a temporary folder (GEAR_SCOUT_CUSTOM_DIR); nothing touches the real app folder.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import build_picker as bp     # noqa: E402
import build_profiles as BP   # noqa: E402
import craft as C             # noqa: E402
import publish                # noqa: E402
import trade as T             # noqa: E402
import updater                # noqa: E402

CUSTOM = tempfile.mkdtemp(prefix="gs_custom_builds_")


def prof(bid, title, cls, arch, elem, dfn, main, off=(), skill="Skill", **kw):
    d = {"id": bid, "title": title, "class": cls, "ascendancy": None, "archetype": arch, "element": elem,
         "defense": dfn, "weapons": {"main": list(main), "offhand": list(off)}, "main_skill": skill,
         "key_stats": [], "dead": [], "source": {"kind": "manual", "url": None}, "created": "2026-12-12", "schema": 1}
    d.update(kw)
    return d


PROFILES = {
    "melee": prof("custom-boneshatter", "Boneshatter Warbringer", "Warrior", "attack_melee", "physical", "life_armour",
                  ["two hand maces", "one hand maces"], ["shields"], "Boneshatter"),
    "ranged": prof("custom-fire-bolts", "Fire Bolt Mercenary", "Mercenary", "attack_ranged", "fire", "life_evasion",
                   ["crossbows"], [], "Incendiary Shot"),
    "spell": prof("custom-fireball", "Fireball Sorceress", "Sorceress", "spell", "fire", "es", ["wands", "staves"],
                  ["foci"], "Fireball"),
    "dot": prof("custom-ignite", "Ignite Witch", "Witch", "dot", "fire", "es", ["wands"], ["foci"], "Flameblast"),
    "minion": prof("custom-skeletons", "Skeleton Infernalist", "Witch", "minion", "physical", "es_hybrid", ["wands"],
                   ["sceptres", "foci"], "Skeletal Warrior", key_stats=["totem"], dead=["chaos damage"]),
    "aura": prof("custom-aura-bot", "Aura Bot", "Mercenary", "aura", "elemental", "life_hybrid", ["spears"],
                 ["shields"], "Herald of Ice"),
}
os.makedirs(CUSTOM, exist_ok=True)
for _p in PROFILES.values():
    with open(os.path.join(CUSTOM, _p["id"] + ".json"), "w", encoding="utf-8") as _f:
        json.dump(_p, _f)

_MODS = {}


def gs(build):
    """poe2_gear_scout loaded for a build (shipped name or a key of PROFILES)."""
    bid = PROFILES[build]["id"] if build in PROFILES else build
    if bid not in _MODS:
        os.environ["GEAR_SCOUT_BUILD"] = bid
        os.environ["GEAR_SCOUT_CUSTOM_DIR"] = CUSTOM
        try:
            spec = importlib.util.spec_from_file_location(f"gs_prof_{bid}", os.path.join(REPO, "poe2_gear_scout.py"))
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
        finally:
            del os.environ["GEAR_SCOUT_BUILD"]
            del os.environ["GEAR_SCOUT_CUSTOM_DIR"]
        _MODS[bid] = m
    G = _MODS[bid]
    G.set_char({})
    return G


def item(cls, lines, name="Test Item", base="Test Base", rarity="Rare", props=(), ilvl=80):
    out = [f"Item Class: {cls}", f"Rarity: {rarity}", name, base, "--------"]
    if props:
        out += list(props) + ["--------"]
    out += [f"Item Level: {ilvl}", "--------"] + list(lines)
    return "\n".join(out) + "\n"


def state(G, equipped=None):
    st = {"equipped": dict(equipped or {}), "act": 7, "panel": None, "history": []}
    G.set_panel(st, {"Fire": 75, "Cold": 75, "Lightning": 75, "Chaos": 20}, 7)
    return st


def points(G, lines, slot="Amulet", cls="Amulets", st=None, props=()):
    st = st or state(G)
    cur = G.worn_set(st)
    it = G.parse_item(item(cls, lines, props=props))
    t = dict(cur); t[slot] = it
    return G.compare_sets(cur, t, G.gear_base_res(st), G.res_target(st))[0]


# ================================================================ schema

class SchemaTests(unittest.TestCase):
    def good(self, **kw):
        d = prof("custom-x", "Test Build", "Warrior", "attack_melee", "physical", "life_armour", ["Quarterstaffs"])
        d.update(kw)
        return d

    def test_valid_and_normalized(self):
        p, errs = BP.validate(self.good(weapons={"main": ["Quarterstaffs", "two hand mace"], "offhand": ["Buckler"]}))
        self.assertEqual(errs, [])
        self.assertEqual(p["weapons"], {"main": ["quarterstaves", "two hand maces"], "offhand": ["bucklers"]})

    def test_every_field_is_checked(self):
        bad = [dict(id="deadeye"), dict(id="custom-Bad Id"), dict(title="x"), dict(**{"class": ""}),
               dict(archetype="tank"), dict(element="holy"), dict(defense="ward"),
               dict(weapons={"main": []}), dict(weapons={"main": ["lightsabers"]}),
               dict(weapons={"main": ["bows"], "offhand": ["bows"]}),
               dict(weapons={"main": ["sceptres"], "offhand": ["sceptres"]}),
               dict(main_skill=""), dict(key_stats="totem"), dict(dead=["x" * 50]),
               dict(source={"kind": "magic"}), dict(source={"kind": "guide", "url": "ftp://x"}),
               dict(created="12/12/2026"), dict(schema=2), dict(surprise=1), dict(ascendancy=5)]
        for b in bad:
            p, errs = BP.validate(self.good(**b))
            self.assertIsNone(p, b)
            self.assertTrue(errs, b)
        self.assertEqual(BP.validate([1])[0], None)

    def test_fill_for_proposals(self):
        d = self.good()
        for k in ("id", "created", "schema", "source"):
            del d[k]
        self.assertTrue(BP.validate(d)[1])
        p, errs = BP.validate(d, fill=True, today="2026-12-12")
        self.assertEqual(errs, [])
        self.assertEqual((p["id"], p["created"], p["source"]["kind"]), ("custom-test-build", "2026-12-12", "mordecai"))

    def test_builtins_valid_shape(self):
        for k, p in BP.BUILTINS.items():
            q = {f: p[f] for f in BP.FIELDS}
            q["id"], q["source"] = "custom-" + k, {"kind": "manual", "url": None}
            self.assertEqual(BP.validate(q)[1], [], k)

    def test_builtin_knobs_match_the_old_constants(self):
        d, l, a = (BP.knobs(BP.BUILTINS[b]) for b in ("deadeye", "lich", "arc"))
        self.assertEqual((d["w_evasion"], l["w_evasion"], a["w_evasion"]), (0.03, 0.02, 0.02))
        self.assertEqual((d["w_spirit"], l["w_spirit"]), (0.1, 0.2))
        self.assertEqual((l["w_mana"], a["w_mana"], d["w_mana"]), (0.1, 0.05, 0.05))
        self.assertEqual(d["char_defaults"], {"Life": 1500.0, "EnergyShield": 0.0, "Mana": 300.0})
        self.assertEqual(l["char_defaults"]["Mana"], 1000.0)
        self.assertEqual(a["char_defaults"]["Mana"], 1500.0)
        self.assertEqual(d["gear_weapons"], {"bows": "Bow", "quivers": "Quiver"})
        self.assertEqual(set(d["cond_zero"]), {"infusion", "full energy shield", "spell"})
        self.assertEqual(set(l["cond_zero"]), {"companion", "marked"})
        self.assertFalse(d["extended"] or l["extended"] or a["extended"])


class FileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="gs_prof_files_")
        os.makedirs(os.path.join(self.dir, "readme"))
        for b in ("deadeye", "custom"):
            with open(os.path.join(self.dir, "readme", f"README_{b}.txt"), "w") as f:
                f.write(f"readme for {b}\n")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_save_list_delete(self):
        p = BP.save_custom(self.dir, PROFILES["melee"])
        self.assertTrue(os.path.exists(os.path.join(self.dir, "custom_builds", "custom-boneshatter.json")))
        self.assertEqual([x["id"] for x in BP.list_custom(self.dir)], ["custom-boneshatter"])
        self.assertEqual(BP.get(self.dir, "custom-boneshatter"), p)
        self.assertEqual(BP.unique_id(self.dir, "custom-boneshatter"), "custom-boneshatter-2")
        with open(os.path.join(self.dir, "custom_builds", "custom-broken.json"), "w") as f:
            f.write("{not json")
        self.assertEqual(len(BP.list_custom(self.dir)), 1)              # a damaged file is skipped
        self.assertTrue(BP.delete_custom(self.dir, "custom-boneshatter"))
        self.assertIsNone(BP.get(self.dir, "custom-boneshatter"))
        with self.assertRaises(ValueError):
            BP.save_custom(self.dir, dict(PROFILES["melee"], archetype="tank"))

    def test_picker_resolves_and_switches_custom_builds(self):
        BP.save_custom(self.dir, PROFILES["spell"])
        bid = PROFILES["spell"]["id"]
        with open(os.path.join(self.dir, "profile.json"), "w") as f:
            json.dump({"build": bid}, f)
        self.assertEqual(bp.resolve_build(self.dir, env={}), (bid, False))
        self.assertEqual(bp.title(self.dir, bid), "Fireball Sorceress")
        with open(os.path.join(self.dir, "gear_scout_save.json"), "w") as f:
            json.dump({"equipped": {"Weapon": "wand"}}, f)
        bp.switch_build(self.dir, bid, "deadeye", set_aside=True)
        self.assertTrue(os.path.exists(os.path.join(self.dir, f"gear_scout_save.{bid}.json")))
        bp.switch_build(self.dir, "deadeye", bid, set_aside=True)
        with open(os.path.join(self.dir, "gear_scout_save.json")) as f:
            self.assertEqual(json.load(f)["equipped"], {"Weapon": "wand"})
        with open(os.path.join(self.dir, "README.txt")) as f:
            self.assertEqual(f.read(), "readme for custom\n")
        # a deleted custom build falls back to the default, like any unknown build
        BP.delete_custom(self.dir, bid)
        self.assertEqual(bp.resolve_build(self.dir, env={}), ("deadeye", False))

    def test_delete_rules_and_create(self):
        prof_, errs = bp.create_build(self.dir, {"title": "Spear Huntress", "class": "Huntress", "archetype": "attack_melee",
                                                 "element": "physical", "defense": "life_evasion",
                                                 "weapons": {"main": ["spears"], "offhand": ["bucklers"]},
                                                 "main_skill": "Whirling Slash"})
        self.assertEqual(errs, [])
        self.assertEqual(prof_["id"], "custom-spear-huntress")
        self.assertEqual(prof_["source"]["kind"], "manual")
        again, _ = bp.create_build(self.dir, {"title": "Spear Huntress", "class": "Huntress", "archetype": "spell",
                                              "element": "fire", "defense": "es", "weapons": {"main": ["wands"]},
                                              "main_skill": "x"})
        self.assertEqual(again["id"], "custom-spear-huntress-2")      # never overwrites another build
        self.assertTrue(bp.create_build(self.dir, {"title": "x"})[1])
        with self.assertRaises(ValueError):
            bp.delete_build(self.dir, "deadeye")
        with self.assertRaises(ValueError):
            bp.delete_build(self.dir, prof_["id"], current=prof_["id"])
        self.assertTrue(bp.delete_build(self.dir, prof_["id"], current="deadeye"))
        self.assertEqual([o[0] for o in bp.custom_options(self.dir)], ["custom-spear-huntress-2"])

    def test_user_folder_never_shipped(self):
        self.assertTrue(updater.is_protected("custom_builds/custom-x.json"))
        self.assertTrue(updater.is_protected("custom_builds"))
        self.assertEqual(publish.user_file_hits(["custom_builds/custom-x.json", "build_profiles.py"]),
                         ["custom_builds/custom-x.json"])
        with open(os.path.join(REPO, ".gitignore")) as f:
            self.assertIn("custom_builds/", f.read().split())
        with open(os.path.join(REPO, "manifest.json")) as f:
            files = json.load(f)["files"]
        self.assertIn("build_profiles.py", files)
        self.assertIn("readme/README_custom.txt", files)
        self.assertFalse(any(f.startswith("custom_builds") for f in files))


# ================================================================ scoring the new archetypes

class MeleeTests(unittest.TestCase):
    def setUp(self):
        self.G = gs("melee")

    def test_slots_and_weapon(self):
        G = self.G
        self.assertEqual(G.parse_item(item("Two Hand Maces", []))["slot"], "Weapon")
        self.assertEqual(G.parse_item(item("Shields", []))["slot"], "Off hand")
        self.assertEqual(G.parse_item(item("Bows", []))["slot"], G.NOT_GEAR)
        self.assertIn("two hand mace", G.not_gear_reason("Bows"))
        weak = item("Two Hand Maces", [], props=["Physical Damage: 20-40", "Attacks per Second: 1.1"])
        strong = item("Two Hand Maces", ["60% increased Physical Damage"],
                      props=["Physical Damage: 60-110", "Attacks per Second: 1.2"])
        st = state(G, {"Weapon": weak})
        ev = G.evaluate(G.parse_item(strong), st)
        self.assertTrue(ev[0].startswith("UPGRADE"), ev[0])
        self.assertTrue(any("two-handed weapon replaces both" in l for l in ev))
        self.assertGreater(G.weapon_score(G.parse_item(strong)), G.weapon_score(G.parse_item(weak)))

    def test_mods(self):
        G = self.G
        st = state(G, {"Weapon": item("One Hand Maces", [], props=["Physical Damage: 20-40", "Attacks per Second: 1.4"])})
        melee = points(G, ["+2 to Level of all Melee Skills"], st=st)
        self.assertGreater(melee, 30)
        self.assertGreater(points(G, ["30% increased Physical Damage"], st=st), 12)
        self.assertGreater(points(G, ["30% increased Melee Damage"], st=st), 12)
        self.assertGreater(points(G, ["Adds 5 to 10 Physical Damage to Attacks"], st=st), 12)
        self.assertGreater(points(G, ["30% increased Critical Hit Chance"], st=st), 3)
        self.assertAlmostEqual(points(G, ["+2 to Level of all Spell Skills"], st=st), 0, places=3)
        self.assertGreater(points(G, ["20% increased Damage while holding a Shield"], st=st), 5)  # its own setup
        self.assertGreater(points(G, ["+100 to Armour"], cls="Rings", slot="Ring 1", st=st), 2.5)


class RangedFireTests(unittest.TestCase):
    def test_mods(self):
        G = gs("ranged")
        st = state(G, {"Weapon": item("Crossbows", [], props=["Physical Damage: 20-50", "Attacks per Second: 1.5"])})
        self.assertGreater(points(G, ["30% increased Fire Damage"], st=st), 12)
        self.assertGreater(points(G, ["Gain 20% of Physical Damage as Extra Fire Damage"], st=st), 12)
        self.assertAlmostEqual(points(G, ["30% increased Cold Damage"], st=st), 0, places=3)
        self.assertGreater(points(G, ["+2 to Level of all Projectile Skills"], st=st), 30)
        self.assertEqual(G.parse_item(item("Quivers", []))["slot"], G.NOT_GEAR)


class SpellFireTests(unittest.TestCase):
    def test_mods(self):
        G = gs("spell")
        fire = points(G, ["+2 to Level of all Fire Spell Skills"])
        self.assertGreater(fire, 40)
        self.assertAlmostEqual(points(G, ["+2 to Level of all Lightning Spell Skills"]), 0, places=3)
        self.assertGreater(points(G, ["Damage Penetrates 15% Fire Resistance"]), 12)
        self.assertGreater(points(G, ["Adds 10 to 20 Fire damage to Spells"]), 12)
        self.assertGreater(points(G, ["40% increased Critical Hit Chance for Spells"]), 5)
        self.assertAlmostEqual(points(G, ["20% increased Attack Speed"]), 0, places=3)
        self.assertGreater(points(G, ["+60 to maximum Energy Shield"]), 50)


class DotFireTests(unittest.TestCase):
    def test_mods(self):
        G = gs("dot")
        self.assertGreater(points(G, ["+25% to Damage over Time Multiplier"]), 12)
        self.assertGreater(points(G, ["40% increased Ignite Magnitude"]), 12)
        self.assertGreater(points(G, ["50% increased chance to Ignite"]), 12)
        self.assertGreater(points(G, ["+2 to Level of all Fire Spell Skills"]), 30)
        self.assertAlmostEqual(points(G, ["40% increased Critical Hit Chance for Spells"]), 0, places=3)
        self.assertAlmostEqual(points(G, ["30% increased Withered Magnitude"]), 0, places=3)   # chaos only


class MinionTests(unittest.TestCase):
    def test_minion_lines_score(self):
        G, D = gs("minion"), gs("deadeye")
        line = "Minions deal 30% increased Damage"
        self.assertGreater(points(G, [line]), 12)
        self.assertAlmostEqual(points(D, [line]), 0, places=3)              # still nothing for the Deadeye
        self.assertGreater(points(G, ["+2 to Level of all Minion Skills"]), 30)
        self.assertGreater(points(G, ["Minions have 20% increased Attack and Cast Speed"]), 12)
        self.assertGreater(points(G, ["Minions have 30% increased maximum Life"]), 8)
        self.assertAlmostEqual(points(G, ["30% increased Spell Damage"]), 0, places=3)
        st = G.stats_from_mods([line])
        self.assertNotIn(G.UNUM_RE.sub("#", line), st["why"])

    def test_spirit_and_sceptre(self):
        G = gs("minion")
        sc = G.parse_item(item("Sceptres", ["+20 to Spirit"], props=["Spirit: 100"]))
        self.assertEqual(sc["slot"], "Off hand")
        self.assertEqual(sc["stats"]["spirit"], 100.0)                       # not the casters' "wrong item"
        self.assertFalse(G.is_wrong_offhand(sc))
        self.assertGreater(points(G, ["+30 to Spirit"]), 12)

    def test_key_stats_and_dead(self):
        G = gs("minion")
        self.assertAlmostEqual(points(G, ["20% increased Totem Damage"]), 6.0, places=3)
        st = G.stats_from_mods(["30% increased Chaos Damage"])
        self.assertEqual(st["dead"], ["30% increased Chaos Damage"])


class AuraTests(unittest.TestCase):
    def test_mods(self):
        G = gs("aura")
        self.assertGreater(points(G, ["+30 to Spirit"]), 20)
        self.assertGreater(points(G, ["20% increased Reservation Efficiency of Skills"]), 12)
        self.assertGreater(points(G, ["30% increased Presence Area of Effect"]), 5)
        self.assertGreater(points(G, ["+2 to Level of all Aura Skills"]), 20)
        self.assertGreater(points(G, ["Allies in your Presence deal 30% increased Damage"]), 12)
        self.assertAlmostEqual(points(G, ["+60 to maximum Life"]), 90, places=3)   # defense x1.5
        self.assertAlmostEqual(points(G, ["30% increased Spell Damage"]), 0, places=3)


class CustomUniquesCraftTrade(unittest.TestCase):
    def test_uniques_ask_mordecai(self):
        G = gs("melee")
        G.load_unique_tables()
        raw = item("Boots", ["30% increased Movement Speed", "Dodge Roll avoids all Hits"], name="Ab Aeterno",
                   base="Grand Cuisses", rarity="Unique") + "--------\nflavor\n"
        lines = G.evaluate(G.parse_item(raw), state(G))
        self.assertTrue(any("not rated" in l and "Ask Mordecai" in l for l in lines), lines)

    def test_craft_and_trade(self):
        G = gs("melee")
        C.init(G)
        C.LIVE = False
        self.assertEqual(C.preferred_def(G.BUILD), "ar")
        self.assertEqual(C.preferred_def("deadeye"), "ev")
        st = state(G)
        tmpl = G.parse_item(item("Rings", [], base="Sapphire Ring", name="Sapphire Ring"))
        sc = C.Scorer(st, tmpl, "Sapphire Ring")
        self.assertGreater(sc.lines_score(["30% increased Melee Damage"]), sc.lines_score([]))
        self.assertEqual(T.slot_class(G, "Weapon"), ("Two Hand Maces", "Two Hand Mace"))
        self.assertEqual(T.slot_class(G, "Off hand"), ("Shields", "Shield"))
        base = T._default_base(C, "Boots", 60, G.BUILD)
        self.assertEqual(set(C.data()["bases"][base]["p"]) & {"ar", "ev", "es"}, {"ar"})
        with open(os.path.join(REPO, "tests", "fixtures", "trade2_stats_subset.json"), encoding="utf-8") as f:
            stats = T.StatIndex(json.load(f))
        plan = T.build_upgrade_plan(G, C, st, "Weapon", stats, "Standard")
        self.assertNotIn("error", plan)
        self.assertEqual(plan["category"], "weapon.twomace")
        self.assertIn("dps", [m.get("equip") for m in plan["musts"]] + [t.get("id") for t in plan["terms"]])

    def test_every_archetype_scores_a_full_set(self):
        for k in PROFILES:
            G = gs(k)
            st = state(G)
            G.best_set_lines(dict(st, history=[item("Amulets", ["+60 to maximum Life"])]))   # no crash
            self.assertTrue(G.status_lines(st))


if __name__ == "__main__":
    unittest.main()
