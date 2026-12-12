"""
Builds essence_data.json for Gear Scout's crafting advisor: essences, alloys and desecrated mods.

Sources (downloaded next to this script, or pass a folder as the first argument):
  Essence.lua      Path of Building PoE2 (dev branch): src/Data/Essence.lua
                   which mod each essence forces on each item type
  mods.json        repoe-fork/poe2 data/mods.json: text of essence-only mods
  craft_data.json  Gear Scout's existing mod pool (same mod ids)
  base_items.json  repoe-fork/poe2 data/base_items.json: item class, weapon and charm stats
                   (written to base_info.json next to the output, for Path of Building import)

Run:  python build_essence_data.py <folder with the three files> <output json>
"""
import json
import os
import re
import sys

src = sys.argv[1] if len(sys.argv) > 1 else "."
out_path = sys.argv[2] if len(sys.argv) > 2 else "essence_data.json"

lua = open(os.path.join(src, "Essence.lua"), encoding="utf-8").read()
repoe = json.load(open(os.path.join(src, "mods.json"), encoding="utf-8"))
craft = json.load(open(os.path.join(src, "craft_data.json"), encoding="utf-8"))
known = {m["id"]: m for m in craft["mods"]}

ENTRY = re.compile(r'\["(Metadata/Items/Currency/[^"]+)"\]\s*=\s*\{\s*name\s*=\s*"([^"]+)",\s*type\s*=\s*"([^"]*)",'
                   r'\s*tierLevel\s*=\s*(\d+),\s*mods\s*=\s*\{(.*?)\},\s*\},', re.S)
PAIR = re.compile(r'\["([^"]+)"\]\s*=\s*"([^"]+)"')
RANGE = re.compile(r"\((-?\d+(?:\.\d+)?)\s*[-—–]\s*(-?\d+(?:\.\d+)?)\)")


def strip_markup(t):
    # [A|B] -> B, [A] -> A
    t = re.sub(r"\[([^\]|]*)\|([^\]]*)\]", r"\2", t)
    return re.sub(r"\[([^\]]*)\]", r"\1", t)


def norm(text):
    t = text.replace("\n", ", ")
    t = RANGE.sub("#", t)
    t = re.sub(r"-?\d+(?:\.\d+)?", "#", t)
    t = t.replace("+#", "#")
    t = re.sub(r"\s+", " ", t).strip().lower()
    return ", ".join(sorted(p.strip() for p in t.split(",")))


def tier_of(id_, name):
    if "Corrupted" in id_:
        return "corrupted"
    for w in ("Lesser", "Greater", "Perfect"):
        if name.startswith(w):
            return w.lower()
    return "normal"


extra = {}
essences = []
missing = set()
for id_, name, typ, lvl, body in ENTRY.findall(lua):
    tier = tier_of(id_, name)
    mods = {}
    for cls, mid in PAIR.findall(body):
        if mid not in known and mid not in extra:
            r = repoe.get(mid)
            if not r or not r.get("text") or r["generation_type"] not in ("prefix", "suffix", "unique"):
                missing.add(mid)
                continue
            a = r["generation_type"]
            if a == "unique":
                # "display" mods (Enhancement, the Infinite) roll as a normal prefix/suffix
                a = "suffix" if "Attributes" in mid else "prefix"
            x = strip_markup(r["text"])
            extra[mid] = {"id": mid, "a": a[0], "x": x, "n": norm(x), "g": r["groups"] or [mid],
                          "l": r["required_level"], "tags": [], "essence_only": True}
        mods[cls] = mid
    essences.append({"id": id_.rsplit("/", 1)[1], "name": name, "type": typ, "tier": tier,
                     "level": int(lvl), "mods": mods})


# ---------------------------------------------------------------- alloys
# Which mod each alloy adds per item type (1.0; poe2db / crafting guides). Mod ids from repoe mods.json.
MARTIAL = ["One Hand Mace", "Two Hand Mace", "Spear", "Bow", "Crossbow", "Warstaff", "Talisman",
           "One Hand Sword", "Two Hand Sword", "One Hand Axe", "Two Hand Axe", "Dagger", "Flail"]
WEAPONS = MARTIAL + ["Staff", "Wand", "Sceptre"]
SHIELDS = ["TowerShield", "Targe", "CrestShield", "Buckler"]
ARMOUR = ["Helmet", "Body Armour", "Gloves", "Boots"] + SHIELDS
JEWEL = ["Ring", "Amulet", "Belt"]


def spread(classes, mid):
    return {c: mid for c in classes}


ALLOYS = {
    "Runic Alloy": {"Ring": "AlloyMaximumRunicWard1", "Amulet": "AlloyMaximumRunicWardPercent1",
                    "Belt": "AlloyRunicWardRechargeRate1"},
    "Adaptive Alloy": {"Staff": "AlloyDamageAsExtraFireTwoHandWhileMissingRunicWard1",
                       "Wand": "AlloyDamageAsExtraFireWhileMissingRunicWard1",
                       "Sceptre": "AlloyPuppetMasterChance1", "Gloves": "AlloyAttackSpeedIfMissingWardRecently1"},
    "Protective Alloy": {"Belt": "AlloyRecoverRunicWardOnCharmUse1", **spread(WEAPONS, "AlloyMaximumRunicWardWeapon1"),
                         **spread(SHIELDS, "AlloyRunicWardOnBlock1")},
    "Expansive Alloy": {"Gloves": "AlloyRemnantPickupRange1", "Body Armour": "AlloyPresenceAreaOfEffect1",
                        "Helmet": "AlloyManaCostEfficiency1", "Boots": "AlloyTemporaryMinionSkillLimit1"},
    "Swift Alloy": {"Gloves": "AlloyCastSpeedGloves1", "Ring": "AlloyAttackSpeedRing1",
                    "Belt": "AlloyFlaskChargesPerSecond1",
                    **spread(SHIELDS + ["Focus"], "AlloyTotemPlacementSpeed1")},
    "Cyclonic Alloy": {"Body Armour": "AlloyReducedSlowPotency1", "Boots": "AlloySkillEffectDuration1",
                       "Gloves": "AlloyDamagingAilmentDuration1", "Helmet": "AlloyArchonDuration1"},
    "Prismatic Alloy": {"Gloves": "AlloyElementalPenetration1", **spread(MARTIAL, "AlloyAilmentMagnitude1"),
                        **spread(["Focus", "Staff", "Wand"], "AlloyExposureEffect1"),
                        "Sceptre": "AlloyMinionDamagingAilmentMagnitude1"},
    "Mystic Alloy": {"Helmet": "AlloySpellAreaOfEffect1", "Gloves": "AlloyAttackAreaOfEffect1",
                     "Boots": "AlloySpiritOnBoots1", "Quiver": "AlloyChanceToChain1",
                     **spread(["Staff", "Wand"], "AlloyMaximumElementalInfusions1")},
    "Sovereign Alloy": {**spread(WEAPONS, "AlloyEffectOfSocketedAugments1"),
                        **spread(ARMOUR, "AlloyLocalWardIncreasePercent1"),
                        **spread(JEWEL, "AlloyEffectOfResistanceMods1")},
    "Celestial Alloy": {**spread(["Staff", "Wand"], "AlloySpellLevelManaHybrid1"),
                        **spread(MARTIAL, "AlloyAccuracyCritChanceHybrid1")},
    "Transcendent Alloy": {"Staff": "AlloyCastSpeedDamageAsExtraColdHybrid1",
                           **spread(["Focus", "Wand"], "AlloyCastSpeedDamageAsExtraColdHybridOneHand1"),
                           **spread(MARTIAL, "AlloyAttributeIncreasedLocalPhysicalDamageHybrid1")},
    "The Runebinder's Alloy": {"Staff": "AlloyNaturesArchon1", "Wand": "AlloyElementalSkillLimit1",
                               "Sceptre": "AlloyPuppeteerStacks1", "Crossbow": "AlloyBallistaLimit1",
                               "Bow": "AlloyMarkEffect"},
    "The Runefather's Alloy": {"One Hand Mace": "AlloyRetainGlory1", "Two Hand Mace": "AlloyRetainGlory1",
                               "Warstaff": "AlloyBellLimit1", "Spear": "AlloyMeleeStrikeRange1",
                               "Talisman": "AlloyLightningDamageIgnites1"},
}


def as_mod(mid, a=None):
    r = repoe[mid]
    a = a or r["generation_type"][0]
    x = strip_markup(r["text"])
    return {"id": mid, "a": a, "x": x, "n": norm(x), "g": r["groups"] or [mid], "l": r["required_level"],
            "tags": r.get("implicit_tags") or []}


alloys = []
for name, mods in ALLOYS.items():
    ok = {}
    for cls, mid in mods.items():
        if mid in repoe and repoe[mid].get("text"):
            extra.setdefault(mid, as_mod(mid))
            ok[cls] = mid
        else:
            missing.add(mid)
    alloys.append({"name": name, "tier": "alloy", "mods": ok})

# ---------------------------------------------------------------- desecrated mods (abyssal bones)
desecrated = []
for mid, r in repoe.items():
    if r["domain"] != "desecrated" or r["generation_type"] not in ("prefix", "suffix") or not r.get("text"):
        continue
    sw = [(w["tag"], w["weight"]) for w in r["spawn_weights"]]
    tags = [t for t, w in sw if w]
    if not tags or any(t == "map" or "jewel" in t for t in tags):
        continue
    m = as_mod(mid)
    m["sw"] = sw
    lich = next((t for t in ("ulaman_mod", "amanamu_mod", "kurgal_mod") if t in tags), None)
    if lich:
        m["lich"] = lich
    desecrated.append(m)

# ---------------------------------------------------------------- charm mods (Transmute / Augment odds)
charm_mods = []
for mid, r in repoe.items():
    if r["domain"] != "flask" or r["generation_type"] not in ("prefix", "suffix") or not r.get("text"):
        continue
    # charms count as utility flasks; the first spawn tag a charm has decides the weight
    w = next((x["weight"] for x in r["spawn_weights"] if x["tag"] in ("utility_flask", "flask", "default")), 0)
    if w <= 0:
        continue
    m = as_mod(mid)
    m["w"] = w
    charm_mods.append(m)

json.dump({"essences": essences, "charm_mods": charm_mods, "alloys": alloys, "desecrated": desecrated, "mods": extra,
           "source": "PoB PoE2 Essence.lua + repoe-fork poe2 mods.json (1.0) + alloy table (poe2db)"},
          open(out_path, "w", encoding="utf-8"), indent=0)
# ---------------------------------------------------------------- base info (PoB import)
CLASS_NAME = {
    "Bow": "Bows", "Crossbow": "Crossbows", "Quiver": "Quivers", "Ring": "Rings", "Amulet": "Amulets",
    "Belt": "Belts", "Helmet": "Helmets", "Body Armour": "Body Armours", "Gloves": "Gloves", "Boots": "Boots",
    "TowerShield": "Shields", "Buckler": "Shields", "Targe": "Shields", "CrestShield": "Shields",
    "Focus": "Foci", "Wand": "Wands", "Staff": "Staves", "Sceptre": "Sceptres", "Warstaff": "Quarterstaves",
    "Spear": "Spears", "One Hand Mace": "One Hand Maces", "Two Hand Mace": "Two Hand Maces",
    "Talisman": "Talismans", "Dagger": "Daggers", "Claw": "Claws", "One Hand Sword": "One Hand Swords",
    "Two Hand Sword": "Two Hand Swords", "One Hand Axe": "One Hand Axes", "Two Hand Axe": "Two Hand Axes",
    "Flail": "Flails", "TrapTool": "Traps", "UtilityFlask": "Charms",
}
bi_path = os.path.join(src, "base_items.json")
if os.path.exists(bi_path):
    bitems = json.load(open(bi_path, encoding="utf-8"))
    info = {}
    for v in bitems.values():
        cls = CLASS_NAME.get(v.get("item_class"))
        if not cls or v.get("release_state") != "released" or not v.get("name"):
            continue
        p = v.get("properties") or {}
        e = {"c": cls}
        if p.get("physical_damage_max"):
            e["pd"] = [p["physical_damage_min"], p["physical_damage_max"]]
        if p.get("attack_time"):
            e["aps"] = round(1000 / p["attack_time"], 3)
        if cls == "Charms":
            e["dur"] = (p.get("duration") or 0) / 10
            e["use"] = p.get("charges_per_use") or 0
            e["max"] = p.get("charges_max") or 0
        info.setdefault(v["name"], e)
    json.dump(info, open(os.path.join(os.path.dirname(out_path) or ".", "base_info.json"), "w", encoding="utf-8"))
    print(f"base_info.json: {len(info)} bases")

print(f"{len(essences)} essences, {len(alloys)} alloys, {len(desecrated)} desecrated mods, "
      f"{len(charm_mods)} charm mods, {len(extra)} extra mods, skipped: {sorted(missing)}")
