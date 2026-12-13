"""Golden test: the three built-in builds score exactly as they did before build profiles were
data-driven. Owner only (not shipped to players).

    py -3 -m unittest tests.test_golden
    py -3 tests/test_golden.py --write      # regenerate tests/fixtures/golden_scores.json (only on purpose)

Every unique in uniques_data.json (synthesized at its low rolls) and a set of hand-made rares are
checked against a worn set for each build: the verdict text (hash), the points, which lines count
as unique special effects, the weapon score, the best-set text and a few crafting scores.
"""
import hashlib
import importlib.util
import json
import os
import re
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
GOLDEN = os.path.join(REPO, "tests", "fixtures", "golden_scores.json")
BUILDS = ("deadeye", "lich", "arc")
_MODS = {}


def gs(build):
    if build not in _MODS:
        os.environ["GEAR_SCOUT_BUILD"] = build
        try:
            spec = importlib.util.spec_from_file_location(f"gs_golden_{build}", os.path.join(REPO, "poe2_gear_scout.py"))
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
        finally:
            del os.environ["GEAR_SCOUT_BUILD"]
        _MODS[build] = m
    G = _MODS[build]
    G.set_char({})
    G.load_unique_tables()
    return G


def item(cls, lines, name="Test Item", base="Test Base", rarity="Rare", props=(), ilvl=80, implicit=(), flavor=None):
    out = [f"Item Class: {cls}", f"Rarity: {rarity}", name, base, "--------"]
    if props:
        out += list(props) + ["--------"]
    out += [f"Item Level: {ilvl}", "--------"]
    if implicit:
        out += [f"{l} (implicit)" for l in implicit] + ["--------"]
    out += list(lines)
    if flavor:
        out += ["--------", flavor]
    return "\n".join(out) + "\n"


def _low(text):
    return re.sub(r"\((-?[\d.]+)-(-?[\d.]+)\)", r"\1", text)


def unique_items():
    with open(os.path.join(REPO, "uniques_data.json"), encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for u in data["uniques"]:
        mods = [_low(m["text"]) for m in u.get("mods", []) if "\n" not in m["text"]]
        imps = [_low(m["text"]) for m in u.get("implicits", []) if "\n" not in m["text"]]
        if not mods:
            continue
        out.append(item(u.get("class") or "Rings", mods, name=u["name"], base=u.get("base") or "Base",
                        rarity="Unique", implicit=imps, flavor="A tale told in flavor text."))
    return out


RARES = [
    ("Amulets", ["+1 to Level of all Spell Skills", "+2 to Level of all Projectile Skills", "+60 to maximum Life",
                 "20% increased Cast Speed", "+30% to Fire Resistance"]),
    ("Amulets", ["+1 to Level of all Chaos Spell Skills", "+1 to Level of all Lightning Spell Skills",
                 "+25% to Damage over Time Multiplier", "30% increased Chaos Damage", "+40 to maximum Energy Shield"]),
    ("Amulets", ["Gain 10% of Damage as Extra Lightning Damage", "Spells Gain 8% of Damage as Extra Chaos Damage",
                 "Gain 12% of Elemental Damage as Extra Lightning Damage with Attacks", "+15 to all Attributes"]),
    ("Amulets", ["40% increased Critical Hit Chance for Spells", "+30% to Critical Damage Bonus",
                 "+1.5% to Spell Critical Hit Chance", "20% increased Critical Damage Bonus", "25% increased Spirit"]),
    ("Amulets", ["+30 to Spirit", "20% increased maximum Mana", "+80 to maximum Mana", "30% increased Mana Regeneration Rate",
                 "10% increased maximum Life"]),
    ("Rings", ["Adds 5 to 12 Lightning Damage to Attacks", "12% increased Attack Speed", "+150 to Accuracy Rating",
               "+25% to Lightning Resistance", "+20% to Cold Resistance"]),
    ("Rings", ["Adds 4 to 20 Lightning damage to Spells", "+30% to Chaos Resistance", "+3% to maximum Fire Resistance",
               "+12% to all Elemental Resistances"]),
    ("Rings", ["30% increased Elemental Damage with Attacks", "20% increased Damage", "15% increased Lightning Damage",
               "+70 to maximum Life", "Minions deal 20% increased Damage"]),
    ("Rings", ["15% increased Spell Damage while on Full Mana", "20% increased Attack Speed while Dual Wielding",
               "30% increased Damage while you have Energy Shield", "10% increased Cast Speed during any Flask Effect"]),
    ("Rings", ["Minions have 20% increased maximum Life", "Allies in your Presence deal 20% increased Damage",
               "Enemies you Curse have -6% to Chaos Resistance", "Enemies you Mark take 10% increased Damage",
               "Enemies Hindered by you take 15% increased Chaos Damage"]),
    ("Gloves", ["Adds 3 to 7 Physical Damage to Attacks", "10% increased Attack Speed", "+60 to Evasion Rating",
                "40% increased Evasion Rating", "+50 to maximum Life", "+25% to Fire Resistance"],
     ["Evasion Rating: 180"]),
    ("Gloves", ["+40 to maximum Energy Shield", "60% increased Energy Shield", "+1 to Level of all Mark Skills",
                "20% increased Effect of your Mark Skills", "+20% to Chaos Resistance"], ["Energy Shield: 90"]),
    ("Boots", ["30% increased Movement Speed", "+70 to maximum Life", "+30% to Cold Resistance",
               "+35% to Lightning Resistance", "+30 to Dexterity"], ["Evasion Rating: 220"]),
    ("Boots", ["25% increased Movement Speed", "+50 to maximum Energy Shield", "+30% to Fire Resistance",
               "20% increased Energy Shield Recharge Rate"], ["Energy Shield: 120"]),
    ("Body Armours", ["+100 to maximum Life", "80% increased Evasion Rating", "Gain Deflection Rating equal to 10% of Evasion Rating",
                      "+40% to Fire Resistance", "20% increased Deflection Rating"], ["Evasion Rating: 900"]),
    ("Body Armours", ["+120 to maximum Energy Shield", "90% increased Energy Shield", "+40 to Intelligence",
                      "10% of Damage taken Recouped as Life", "+30% to Cold Resistance"], ["Energy Shield: 450"]),
    ("Helmets", ["+60 to maximum Life", "+80 to Armour", "+35% to Fire Resistance", "20 Life Regeneration per second",
                 "20% increased Area of Effect"], ["Armour: 200"]),
    ("Helmets", ["+70 to maximum Energy Shield", "+1 to Level of all Lightning Spell Skills",
                 "30% increased Exposure Effect", "25% increased chance to Shock"], ["Energy Shield: 150"]),
    ("Belts", ["Has 2 Charm Slots", "+80 to maximum Life", "+30% to Lightning Resistance", "+25 to Strength"]),
    ("Belts", ["+1 Charm Slot", "+60 to maximum Mana", "+40% to Cold Resistance", "20% increased Life Regeneration rate"]),
    ("Bows", ["120% increased Physical Damage", "Adds 10 to 80 Lightning Damage", "20% increased Attack Speed",
              "+2 to Level of all Projectile Skills", "Bow Attacks have +30% Surpassing chance to fire an additional Projectile"],
     ["Physical Damage: 50-100", "Lightning Damage: 10-80", "Attacks per Second: 1.32"]),
    ("Bows", ["Adds 6 to 12 Physical Damage", "+3 to Level of all Attack Skills", "Projectile Attacks have 20% chance to Chain"],
     ["Physical Damage: 40-70", "Attacks per Second: 1.1"]),
    ("Quivers", ["+2 to Level of all Projectile Skills", "Adds 3 to 9 Lightning Damage to Attacks",
                 "30% increased Projectile Damage", "+80 to Accuracy Rating", "+40% Surpassing chance to Pierce"]),
    ("Wands", ["+3 to Level of all Lightning Spell Skills", "80% increased Spell Damage", "20% increased Cast Speed",
               "Damage Penetrates 15% Lightning Resistance"]),
    ("Wands", ["+3 to Level of all Chaos Spell Skills", "60% increased Chaos Damage", "15% increased Skill Effect Duration",
               "20% increased Curse Magnitudes"]),
    ("Staves", ["+4 to Level of all Spell Skills", "100% increased Spell Damage", "30% increased Cast Speed",
                "+1 to Level of all Lightning Spell Skills"]),
    ("Foci", ["+60 to maximum Energy Shield", "80% increased Energy Shield", "40% increased Spell Damage",
              "+1 to Level of all Spell Skills"], ["Energy Shield: 110"]),
    ("Sceptres", ["+30 to Intelligence", "20% increased Spirit"], ["Spirit: 100"]),
    ("Shields", ["+80 to maximum Life", "+30% to Fire Resistance"], ["Armour: 300"]),
    ("Crossbows", ["100% increased Physical Damage"], ["Physical Damage: 40-90", "Attacks per Second: 1.6"]),
    ("Two Hand Maces", ["80% increased Physical Damage", "+60 to maximum Life"],
     ["Physical Damage: 60-120", "Attacks per Second: 1.1"]),
    ("Charms", ["Used when you become Ignited", "Lasts 4 seconds", "Consumes 20 of 40 Charges on use", "+20% to Fire Resistance"]),
]


def rare_items():
    out = []
    for n, r in enumerate(RARES):
        cls, lines = r[0], r[1]
        props = r[2] if len(r) > 2 else ()
        out.append(item(cls, lines, name=f"Rare {n}", base=f"{cls} Base {n}", props=props))
    return out


def worn(G):
    """A modest worn set for this build (weapon + off hand from RARES, the rest plain)."""
    st = {"equipped": {}, "act": 7, "panel": None, "history": []}
    plain = {"Helmet": ("Helmets", ["+40 to maximum Life", "+20% to Cold Resistance"]),
             "Body Armour": ("Body Armours", ["+60 to maximum Life", "+20% to Fire Resistance"]),
             "Gloves": ("Gloves", ["+30 to maximum Life"]), "Boots": ("Boots", ["20% increased Movement Speed",
                                                                                "+20% to Lightning Resistance"]),
             "Belt": ("Belts", ["Has 1 Charm Slot", "+40 to maximum Life"]), "Amulet": ("Amulets", ["+20 to maximum Life"]),
             "Ring 1": ("Rings", ["+20% to Fire Resistance"]), "Ring 2": ("Rings", ["+30 to maximum Life"])}
    for slot, (cls, lines) in plain.items():
        st["equipped"][slot] = item(cls, lines, name=f"Worn {slot}", base="Worn Base")
    if G.PROF["weapon"] == "Bow":
        st["equipped"]["Bow"] = item("Bows", ["50% increased Physical Damage"], name="Worn Bow", base="Worn Bow",
                                     props=["Physical Damage: 30-60", "Attacks per Second: 1.2"])
        st["equipped"]["Quiver"] = item("Quivers", ["+1 to Level of all Projectile Skills"], name="Worn Quiver")
    else:
        st["equipped"]["Weapon"] = item("Wands", ["+1 to Level of all Spell Skills"], name="Worn Wand")
        st["equipped"]["Off hand"] = item("Foci", ["+30 to maximum Energy Shield"], name="Worn Focus",
                                          props=["Energy Shield: 60"])
    G.set_panel(st, {"Fire": 55, "Cold": 60, "Lightning": 70, "Chaos": 5}, 7)
    return st


def _points(G, it, st):
    if it["slot"] in (G.NOT_GEAR, "Charm"):
        return None
    cur, trials = G.trial_sets(it, st)
    base, target = G.gear_base_res(st), G.res_target(st)
    return [round(G.compare_sets(cur, t, base, target)[0], 6) for _, _, t in trials]


def snapshot(build):
    G = gs(build)
    st = worn(G)
    out = {"items": {}, "special": {}}
    texts = rare_items() + unique_items()
    for raw in texts:
        it = G.parse_item(raw)
        key = it["name"] + " | " + it["class"]
        lines = G.evaluate(it, st)
        out["items"][key] = {"hash": hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:20],
                             "first": lines[0], "pts": _points(G, it, st),
                             "wscore": round(G.weapon_score(it), 6) if it["slot"] == G.PROF["weapon"] else None}
        if it["rarity"] == "Unique":
            out["special"][key] = [m for m in it["mods"] if G.is_special_line(m, it["class"])]
    hist = dict(st, history=[r for r in texts[:40]])
    out["best_set"] = hashlib.sha256(repr(G.best_set_lines(hist)).encode("utf-8")).hexdigest()[:20]
    out["history"] = hashlib.sha256(repr(G.history_lines(hist)).encode("utf-8")).hexdigest()[:20]
    return out


def craft_snapshot(build):
    import craft as C
    G = gs(build)
    C.init(G)
    C.LIVE = False
    st = worn(G)
    out = {}
    for cls, base_name, slot in (("Rings", "Sapphire Ring", "Ring"), ("Gloves", "Suede Bracers", "Gloves"),
                                 ("Amulets", "Lapis Amulet", "Amulet")):
        tmpl = G.parse_item(item(cls, [], base=base_name, name=base_name))
        sc = C.Scorer(st, tmpl, base_name)
        for lines in (["+60 to maximum Life"], ["20% increased Cast Speed"], ["+30% to Fire Resistance"],
                      ["10% increased Attack Speed"], ["+1 to Level of all Spell Skills"]):
            out[f"{slot}: {lines[0]}"] = round(sc.lines_score(lines), 6)
    return out


def full_snapshot():
    return {b: {"score": snapshot(b), "craft": craft_snapshot(b)} for b in BUILDS}


class GoldenTest(unittest.TestCase):
    maxDiff = None

    def test_builtins_score_as_before(self):
        with open(GOLDEN, encoding="utf-8") as f:
            want = json.load(f)
        got = full_snapshot()
        for b in BUILDS:
            w, g = want[b], got[b]
            self.assertEqual(sorted(w["score"]["items"]), sorted(g["score"]["items"]), b)
            for k, wv in w["score"]["items"].items():
                self.assertEqual(wv, g["score"]["items"][k], f"{b}: {k}")
            for k, wv in w["score"]["special"].items():
                self.assertEqual(wv, g["score"]["special"][k], f"{b} special: {k}")
            self.assertEqual(w["score"]["best_set"], g["score"]["best_set"], b)
            self.assertEqual(w["score"]["history"], g["score"]["history"], b)
            self.assertEqual(w["craft"], g["craft"], b)


if __name__ == "__main__":
    if "--write" in sys.argv:
        snap = full_snapshot()
        with open(GOLDEN, "w", encoding="utf-8") as f:
            json.dump(snap, f, indent=0, sort_keys=True)
        print("wrote", GOLDEN, sum(len(v["score"]["items"]) for v in snap.values()), "item checks")
    else:
        unittest.main()
