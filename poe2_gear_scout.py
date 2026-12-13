"""PoE2 Gear Scout - plain-text upgrade checker for a Lightning Arrow Deadeye.

How it works
- In game, hover an item and press Ctrl+C. The game copies the item text.
- This window reads the clipboard and says UPGRADE / SIDEGRADE / NOT AN UPGRADE, and why,
  compared with the gear you saved.
- To save an item as equipped: Ctrl+C it, then press Ctrl+X in the game (or click "Save as equipped").
- Set your act and the four resistance numbers from your character panel once (Settings row).

Read-only: it never sends keys or clicks to the game and never reads game memory.
Only Python's standard library is used.
"""
import json
import time
import math
import os
import re
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SAVE_FILE = os.path.join(APP_DIR, "gear_scout_save.json")

# Which build this copy scores for: profile.json next to the script, {"build": "deadeye" | "lich" | "arc"}
# (build_picker.py). A brand-new install (no profile.json, no save) is asked here, before anything
# below that depends on the build is set up; an older install without profile.json stays Deadeye.
def _load_profile():
    import build_picker
    build, needs_picker = build_picker.resolve_build(APP_DIR)
    if needs_picker and __name__ == "__main__":
        build = build_picker.first_run(APP_DIR)
        if not build:                               # picker closed: quit; the next launch asks again
            sys.exit(0)
    return build

BUILD = _load_profile()
APP_VERSION = 10

# What this build scores for comes from its profile (build_profiles.py): the three shipped builds,
# or a custom build from custom_builds/<id>.json. K holds the engine's knobs for it.
import build_profiles
PROFILE = build_profiles.get(APP_DIR, BUILD) or build_profiles.BUILTINS[build_profiles.DEFAULT_BUILD]
BUILD = PROFILE["id"]
STAGE = build_profiles.load_stage(APP_DIR, BUILD)     # what Mordecai has switched on for this stage of the build
K = build_profiles.knobs(PROFILE, STAGE)
PROF = {"title": K["title"], "weapon": K["weapon_slot"], "offhand": K["offhand_slot"], "es_weight": K["es_weight"],
        "dead": K["dead"], "uses": K["uses"]}
if K["element"] and not K["attack"]:
    PROF["elem"] = K["element"]
if "sceptres" in K["wrong_offhand"]:
    PROF["offhand_type"] = "focus"
CASTER = K["caster"]          # spell and DoT builds (spell-scoped mods, mana, spell area)
ATTACKER = K["attack"]        # bow / melee attack builds (weapon damage is the item's own numbers)
ELEM = PROF.get("elem", "")

ELEMENTS = ["Fire", "Cold", "Lightning", "Chaos"]
CAMPAIGN_TARGET = 30      # minimum elemental resistance to keep during the campaign
MAPS_TARGET = 75          # resistance cap in maps
PENALTY_PER_ACT = 10      # 1.0: -10% elemental per finished act, -60% after Act 6
MAX_ACT = 7               # 1-6 = campaign acts, 7 = maps (endgame)
UPGRADE_PCT = 10          # bow must be this % better to count as an upgrade

DEAD_STAT_WORDS = PROF["dead"]

# Item classes each build wears, and the slot they go in. Anything else (jewels, flasks, gems,
# currency, other weapon types) is "not gear this build uses": it is never scored, never added to
# Recent checks and never saved as equipped.
GEAR_COMMON = {"helmets": "Helmet", "body armours": "Body Armour", "gloves": "Gloves", "boots": "Boots",
               "belts": "Belt", "rings": "Ring", "amulets": "Amulet", "charms": "Charm"}
GEAR_WEAPONS = K["gear_weapons"]     # weapon / off-hand item classes from the profile -> slot
SLOT_BY_CLASS = dict(GEAR_COMMON, **GEAR_WEAPONS)
NOT_GEAR = "Not used"     # slot given to everything this build doesn't wear
ARMOUR_CLASSES = ("helmets", "body armours", "gloves", "boots", "shields", "foci", "bucklers")   # % defence mods are local


def not_gear_reason(cls):
    """Why an item class isn't scored for this build (one short sentence)."""
    c = (cls or "").lower()
    if c in K["not_gear_notes"]:
        return K["not_gear_notes"][c]
    if c in ("bows", "crossbows", "quivers", "wands", "staves", "quarterstaves", "spears", "sceptres", "foci",
             "shields", "bucklers", "talismans", "traps") or "mace" in c or "sword" in c or "axe" in c \
            or "claw" in c or "dagger" in c or "flail" in c:
        return f"{PROF['title']} uses {PROF['uses']}."
    if "jewel" in c:
        return "Jewels go in the passive tree, not a gear slot; Gear Scout only scores worn gear."
    if "flask" in c:
        return "Flasks aren't scored."
    if "gem" in c:
        return "Gems aren't gear."
    return "Gear Scout only scores the gear you wear."


def is_build_gear(item):
    return bool(item) and item.get("slot") != NOT_GEAR


# Lich and Arc guides hold a focus in the off hand (energy shield + spell mods). A sceptre's
# Spirit only feeds the early minion/aura setup (DEADRABB1T drops the sceptre for a focus in
# early Act 2), so for these builds a sceptre is the wrong item type and its Spirit isn't scored.
WRONG_OFFHAND_NOTE = (f"Wrong item type: {PROF['title']} uses a focus in the off hand (energy shield + spell "
                      f"mods). A sceptre's Spirit isn't scored; it's only a stopgap until your first focus.")


def is_wrong_offhand(item):
    """True for a sceptre when this build wants a focus in the off hand."""
    return bool(item and item.get("class", "").lower() in K["wrong_offhand"])


RANGE_RE = re.compile(r"\((-?[\d.]+)-(-?[\d.]+)\)")
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


# ----------------------------------------------------------------- parsing

def clean_line(line):
    line = RANGE_RE.sub("", line)                       # 49(40-49)% -> 49%
    line = re.sub(r"\s*\((implicit|rune|enchant|crafted|fractured|desecrated|augmented|cold|fire|lightning|chaos)\)\s*$", "", line, flags=re.I)
    return line.strip()


SKIP_LINE_START = ("Note:", "Unidentified", "Place into", "Right click", "Can be", "Can only be equipped",
                   "Mirrored", "Twice Corrupted", "Sanctified")


def _mod_sections(sections):
    """Indexes of the sections that hold mod lines (no 'Key: value' lines, not the corrupted marker)."""
    out = []
    for n, sec in enumerate(sections[1:], 1):
        ls = [l.strip() for l in sec if l.strip() and not l.strip().startswith("{")]
        if not ls or any(":" in l for l in ls) or all(l == "Corrupted" or l.startswith(SKIP_LINE_START) for l in ls):
            continue
        out.append(n)
    return out


def parse_item(text):
    """Return a dict for a copied PoE2 item, or None if it isn't one."""
    if not text or not isinstance(text, str) or not text.lstrip().startswith("Item Class:"):
        return None
    lines = [l.rstrip() for l in text.replace("\r", "").split("\n")]
    sections, cur = [], []
    for l in lines:
        if l.strip().startswith("--------"):
            sections.append(cur); cur = []
        else:
            cur.append(l)
    sections.append(cur)

    item = {"raw": text, "class": "", "rarity": "", "name": "", "base": "",
            "props": {}, "mods": [], "corrupted": False}
    head = [l for l in sections[0] if l.strip()]
    for l in head:
        if l.startswith("Item Class:"):
            item["class"] = l.split(":", 1)[1].strip()
        elif l.startswith("Rarity:"):
            item["rarity"] = l.split(":", 1)[1].strip()
    names = [l for l in head if ":" not in l]
    if names:
        item["name"] = names[0].strip()
        item["base"] = names[-1].strip()

    # Uniques end with a flavor-text section and gems with a description: neither is a mod.
    skip_secs = set()
    mod_secs = _mod_sections(sections)
    if item["rarity"].lower() == "unique" and len(mod_secs) >= 2:
        skip_secs.add(mod_secs[-1])
    if "gem" in item["class"].lower() or item["rarity"].lower() in ("gem", "currency"):
        skip_secs.update(mod_secs)

    skip_words = ("Requires", "Item Level", "Sockets", "Quality", "Stack Size", "Level:")
    for n, sec in enumerate(sections[1:], 1):
        for raw in sec:
            l = raw.strip()
            if not l or l.startswith("{"):
                continue
            if l in ("Corrupted",):
                item["corrupted"] = True
                continue
            if l.startswith(SKIP_LINE_START):
                continue
            if l.startswith("Item Level:"):
                item["ilvl"] = l.split(":", 1)[1].strip()
            if ":" in l:
                key, val = l.split(":", 1)
                if not key.startswith(skip_words):
                    item["props"][key.strip()] = clean_line(val.strip())
                continue
            if n in skip_secs:
                continue
            item["mods"].append(clean_line(l))
    item["slot"] = SLOT_BY_CLASS.get(item["class"].lower(), NOT_GEAR)
    item["stats"] = stats_from_mods(item["mods"])
    item["id"] = item_identity(item)
    if "Spirit" in item["props"]:
        item["stats"]["spirit"] = avg_range(item["props"]["Spirit"])
        if is_wrong_offhand(item):
            item["stats"]["spirit"] = 0.0            # see WRONG_OFFHAND_NOTE
    if "Energy Shield" in item["props"]:
        item["stats"]["es"] = avg_range(item["props"]["Energy Shield"])
    if "Armour" in item["props"]:                     # local mods are already in the total
        item["stats"]["armour"] = avg_range(item["props"]["Armour"])
    if "Evasion Rating" in item["props"]:
        item["stats"]["evasion"] = avg_range(item["props"]["Evasion Rating"])
    return item


def item_identity(item):
    """Same physical item = same identity, whether it was copied with Ctrl+C or Ctrl+Alt+C: name, base,
    item level and the mod lines with roll ranges and tier headers already stripped by the parser."""
    return "\n".join([item.get("name", ""), item.get("base", ""), str(item.get("ilvl", "")), item.get("class", "")]
                     + sorted(m for m in item.get("mods", [])))


def raw_identity(raw):
    it = parse_item(raw)
    return it["id"] if it else raw


PAIR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)")
UNUM_RE = re.compile(r"\d+(?:\.\d+)?")


def avg_range(s):
    m = PAIR_RE.search(s or "")
    if m:
        return (float(m.group(1)) + float(m.group(2))) / 2
    nums = UNUM_RE.findall(s or "")
    return float(nums[0]) if nums else 0.0


# Lines that start with these describe someone else (minions, allies, companions, totems, enemies),
# not you: they never add to your own life, resistances or damage. A few enemy debuffs are scored
# on purpose (ENEMY_DEBUFFS below) before this check.
ALLY_PREFIX = ("allies in your presence", "allies ", "your minions", "minions ", "your companions", "companions ",
               "your companion ", "companion ", "shades ", "your totems", "totems ", "enemies ", "your enemies")
ENEMY_PREFIX = ("enemies ", "your enemies")

# Conditional lines ("... while on Full Mana", "... during any Flask Effect") are only up part of
# the time: they get COND_CREDIT of their value, or nothing when the condition can't apply to the build.
COND_CREDIT = 0.3
COND_RE = re.compile(r"\s+(?:when|while|during|if|recently|against|with spells that|with skills that|"
                     r"per \d+|for each)\b.*$")
# Condition words that zero a line for this build (the profile drops the ones its own setup meets,
# e.g. "while holding a shield" for a shield build) and conditions that are always met (ES builds).
COND_ZERO = K["cond_zero_all"] + K["cond_zero"]
COND_FULL = K["cond_full"]


def _condition_factor(cond):
    """Share of a conditional line's value that counts for this build."""
    c = cond.lower()
    if any(w in c for w in COND_FULL):
        return 1.0
    if any(w in c for w in COND_ZERO):
        return 0.0
    return COND_CREDIT


# Every scored line: (anchored pattern, stat key or function(match) -> [(key, value)]).
# Patterns run on the line in lower case, after a condition ("while ...") has been cut off.
def _all_res(v):
    return [("res_" + e, v) for e in ("Fire", "Cold", "Lightning")]


def _res_line(m):
    v, what = float(m.group(1)), m.group(2)
    if "all elemental" in what:
        return _all_res(v)
    return [("res_" + e, v) for e in ELEMENTS if e.lower() in what]


def _max_res_line(m):
    v, what = float(m.group(1)), m.group(2)
    if "elemental" in what:
        return [("maxres_" + e, v) for e in ("Fire", "Cold", "Lightning")]
    named = [e for e in ELEMENTS if e.lower() in what]
    return [("maxres_" + e, v) for e in (named or ELEMENTS)]      # "all maximum resistances": all four


def _extra_line(m):
    """'Gain X% of [Elemental] Damage as Extra <type> Damage [with Spells/Attacks]', 'Spells Gain ...'.
    Only counts when the build's damage is that kind (Lightning Arrow and Arc are lightning hits)."""
    who, v, source, kind, scope = m.group(1) or "", float(m.group(2)), (m.group(3) or "").strip(), m.group(4), m.group(5) or ""
    scope = scope or ("spells" if who.startswith("spell") else "attacks" if who.startswith("attack") else "")
    if scope and scope != K["hit_scope"]:
        return []
    if source not in K["extra_from"]:
        return []
    key = "extra_lightning" if kind in ("lightning", "elemental") else "extra_chaos" if kind == "chaos" else "extra_other"
    return [(key, v)]


def _def_pct(prefix):
    def f(m):
        v, what = float(m.group(1)), m.group(2)
        if what in ("defences",):
            what = "armour, evasion and energy shield"
        out = []
        if "armour" in what:
            out.append(("ar_" + prefix, v))
        if "evasion" in what:
            out.append(("ev_" + prefix, v))
        if "energy shield" in what:
            out.append(("es_" + prefix, v))
        return out
    return f


def _attrs(m):
    v = float(m.group(1))
    return [(g[:3], v) for g in (m.group(2), m.group(3)) if g]


def _avg2(key):
    return lambda m: [(key, (float(m.group(1)) + float(m.group(2))) / 2)]


DEF_WHAT = r"(armour|evasion rating|energy shield|armour and evasion|armour and energy shield|evasion and energy shield|" \
           r"armour, evasion and energy shield|defences)"
STAT_PATTERNS = [
    # life, energy shield, mana, defences
    (r"^([+-]?\d+(?:\.\d+)?) to maximum life$", "life"),
    (r"^(\d+(?:\.\d+)?)% increased maximum life$", "life_pct"),
    (r"^\+?(\d+(?:\.\d+)?) to maximum energy shield$", "es"),
    (r"^(\d+(?:\.\d+)?)% increased maximum energy shield$", "es_pct"),
    (r"^\+?(\d+(?:\.\d+)?) to maximum mana$", "mana"),
    (r"^(\d+(?:\.\d+)?)% increased maximum mana$", "mana_pct"),
    (r"^\+?(\d+(?:\.\d+)?) to spirit$", "spirit"),
    (r"^\+?(\d+(?:\.\d+)?) to armour$", "armour"),
    (r"^\+?(\d+(?:\.\d+)?) to evasion rating$", "evasion"),
    (r"^(\d+(?:\.\d+)?)% increased global " + DEF_WHAT + "$", _def_pct("pct_g")),
    (r"^(\d+(?:\.\d+)?)% increased " + DEF_WHAT + " from equipped body armour$", _def_pct("body")),
    (r"^(\d+(?:\.\d+)?)% increased " + DEF_WHAT + "$", _def_pct("pct_x")),      # local on armour, global elsewhere
    (r"^(\d+(?:\.\d+)?)% increased deflection rating$", "deflect_pct"),
    (r"^gain deflection rating equal to (\d+(?:\.\d+)?)% of evasion rating$", "deflect_of_eva"),
    (r"^(\d+(?:\.\d+)?) life regeneration per second$", "life_regen"),
    (r"^(\d+(?:\.\d+)?)% increased life regeneration rate$", "life_regen_pct"),
    (r"^(\d+(?:\.\d+)?)% of damage taken recouped as life$", "recoup_life"),
    (r"^(\d+(?:\.\d+)?)% of (?:elemental )?damage taken recouped as energy shield$", "recoup_es"),
    (r"^(\d+(?:\.\d+)?)% increased energy shield recharge rate$", "es_recharge"),
    (r"^(\d+(?:\.\d+)?)% increased mana regeneration rate$", "mana_regen"),
    (r"^(\d+(?:\.\d+)?)% increased movement speed$", "move"),
    # resistances (maximum resistance first: it raises the cap, it isn't resistance)
    (r"^\+?(\d+(?:\.\d+)?)% to ((?:all )?maximum (?:\w+ )*?resistances?)$", _max_res_line),
    (r"^([+-]?\d+(?:\.\d+)?)% to (.+?) resistances?$", _res_line),
    # attributes
    (r"^\+(\d+) to all attributes$", lambda m: [("str", float(m.group(1))), ("dex", float(m.group(1))), ("int", float(m.group(1)))]),
    (r"^\+(\d+) to (strength|dexterity|intelligence)(?: and (strength|dexterity|intelligence))?$", _attrs),
    # skill levels
    (r"^\+?(\d+) to level of all skills$", "all_levels"),
    (r"^\+?(\d+) to level of all projectile skills$", "proj_levels"),
    (r"^\+?(\d+) to level of all (?:attack|bow) skills$", "attack_levels"),
    (r"^\+?(\d+) to level of all mark skills$", "mark_levels"),
    (r"^\+?(\d+) to level of all spell skills$", "spell_levels"),
    (r"^\+?(\d+) to level of all chaos spell skills$", "chaos_levels"),
    (r"^\+?(\d+) to level of all lightning spell skills$", "lightning_levels"),
    # speed
    (r"^(\d+(?:\.\d+)?)% increased attack speed$", "attack_speed"),
    (r"^(\d+(?:\.\d+)?)% increased cast speed$", "cast_speed"),
    (r"^(\d+(?:\.\d+)?)% increased skill speed$", "skill_speed"),
    # damage
    (r"^adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) \w+ damage to attacks$", _avg2("flat_attack")),
    (r"^adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) lightning damage to spells$", _avg2("spell_flat_lightning")),
    (r"^(\d+(?:\.\d+)?)% increased damage$", "dmg_all"),
    (r"^(\d+(?:\.\d+)?)% increased spell damage$", "spell_dmg"),
    (r"^(\d+(?:\.\d+)?)% more spell damage$", "spell_more"),
    (r"^(\d+(?:\.\d+)?)% increased chaos damage$", "chaos_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased lightning damage$", "lightning_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased elemental damage with attacks$", "ele_attack"),
    (r"^(\d+(?:\.\d+)?)% increased elemental damage$", "ele_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased attack damage$", "attack_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased projectile damage$", "proj_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased damage with bows?(?: skills)?$", "bow_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased (?:chaos )?damage over time$", "dot_dmg"),
    (r"^\+?(\d+(?:\.\d+)?)% to (?:chaos )?damage over time multiplier$", "dot_multi"),
    (r"^(\d+(?:\.\d+)?)% increased skill effect duration$", "duration"),
    (r"^(\d+(?:\.\d+)?)% increased (?:curse magnitudes|effect of your curses)$", "curse_effect"),
    (r"^(\d+(?:\.\d+)?)% increased withered magnitude$", "wither"),
    (r"^(spells |attacks )?gain (\d+(?:\.\d+)?)% of (elemental |lightning |physical |fire |cold |chaos )?damage as "
     r"extra (\w+) damage(?: with (spells|attacks))?$", _extra_line),
    (r"^damage penetrates (\d+(?:\.\d+)?)% elemental resistances?$", "ele_pen"),
    (r"^damage penetrates (\d+(?:\.\d+)?)% lightning resistance$", "light_pen"),
    (r"^hits with this weapon penetrate (\d+(?:\.\d+)?)% lightning resistance$", "wpn_light_pen"),
    (r"^\+?(\d+(?:\.\d+)?) to accuracy rating$", "accuracy"),
    (r"^(\d+(?:\.\d+)?)% increased accuracy rating$", "acc_pct"),
    (r"^(?:bow attacks have )?\+?(\d+(?:\.\d+)?)% surpassing chance to fire an additional projectile$", "extra_proj"),
    (r"^\+?(\d+(?:\.\d+)?)% surpassing chance to pierce(?: a target)?$", "pierce"),
    (r"^projectile attacks have (\d+(?:\.\d+)?)% chance to chain$", "chain"),
    (r"^projectiles have (\d+(?:\.\d+)?)% chance to chain an additional time from terrain$", "chain"),
    (r"^attacks chain an additional time$", lambda m: [("chain", 100.0)]),
    (r"^(\d+(?:\.\d+)?)% increased effect of your mark skills$", "mark_effect"),
    # crit
    (r"^(\d+(?:\.\d+)?)% increased critical hit chance for spells$", "spell_crit"),
    (r"^(\d+(?:\.\d+)?)% increased critical hit chance$", "crit_chance"),
    (r"^\+(\d+(?:\.\d+)?)% to (?:lightning )?spell critical hit chance$", "spell_base_crit"),
    (r"^\+?(\d+(?:\.\d+)?)% to critical damage bonus$", "crit_bonus"),
    (r"^(\d+(?:\.\d+)?)% increased critical (?:spell )?damage bonus$", "crit_bonus_inc"),
    # ailments, exposure, area
    (r"^(\d+(?:\.\d+)?)% increased chance to shock$", "shock_chance"),
    (r"^(\d+(?:\.\d+)?)% increased (?:magnitude of shock you inflict|shock magnitude)$", "shock_mag"),
    (r"^(\d+(?:\.\d+)?)% increased exposure effect$", "exposure"),
    (r"^(\d+(?:\.\d+)?)% increased area of effect$", "aoe"),
    (r"^spell skills have (\d+(?:\.\d+)?)% increased area of effect$", "aoe_spell"),
    (r"^(\d+(?:\.\d+)?)% increased area of effect (?:for attacks|of attacks)$", "aoe_attack"),
]

# Custom builds also read these (the shipped builds keep exactly the list above, so they score as
# they always did). They cover other elements, melee, ailments, minions and auras.
_E = {"physical": "phys", "fire": "fire", "cold": "cold", "chaos": "chaos", "lightning": "light"}
_AIL = {"ignite": "ignite", "ignites": "ignite", "bleeding": "bleeding", "bleed": "bleeding", "poison": "poison",
        "chill": "chill", "freeze": "chill", "shock": "shock"}
EXTENDED_PATTERNS = [
    (r"^(\d+(?:\.\d+)?)% increased (fire|cold|physical) damage$",
     lambda m: [(build_profiles.ELEM_DMG_KEY[m.group(2)], float(m.group(1)))]),
    (r"^\+?(\d+) to level of all (fire|cold|physical) spell skills$",
     lambda m: [(build_profiles.ELEM_LEVEL_KEY[m.group(2)], float(m.group(1)))]),
    (r"^\+?(\d+) to level of all melee skills$", "melee_levels"),
    (r"^\+?(\d+) to level of all minion skills$", "minion_levels"),
    (r"^\+?(\d+) to level of all (?:aura|herald|persistent) skills$", "aura_levels"),
    (r"^adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) (fire|cold|physical|chaos) damage to spells$",
     lambda m: [("spell_flat_" + m.group(3), (float(m.group(1)) + float(m.group(2))) / 2)]),
    (r"^damage penetrates (\d+(?:\.\d+)?)% (fire|cold|chaos) resistance$",
     lambda m: [(m.group(2) + "_pen", float(m.group(1)))]),
    (r"^(\d+(?:\.\d+)?)% increased melee damage$", "melee_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased damage with (crossbows|maces|spears|quarterstaves|daggers|claws|flails|swords|"
     r"axes|talismans)$", lambda m: [("wdmg_" + m.group(2), float(m.group(1)))]),
    (r"^(\d+(?:\.\d+)?)% increased critical hit chance for attacks$", "attack_crit"),
    (r"^(\d+(?:\.\d+)?)% increased (?:magnitude of )?(ignite|bleeding|poison|chill|freeze)s?(?: you inflict)?"
     r"(?: magnitude)?$", lambda m: [("ail_mag_" + _AIL[m.group(2)], float(m.group(1)))]),
    (r"^(\d+(?:\.\d+)?)% increased (burning|bleeding|poison) damage$",
     lambda m: [("ail_mag_" + {"burning": "ignite"}.get(m.group(2), m.group(2)), float(m.group(1)))]),
    (r"^(\d+(?:\.\d+)?)% (?:increased )?chance to (ignite|poison|inflict bleeding|freeze|chill)(?: on hit)?$",
     lambda m: [("ail_chance_" + _AIL[m.group(2).split()[-1]], float(m.group(1)))]),
    (r"^(\d+(?:\.\d+)?)% increased minion damage$", "minion_dmg"),
    (r"^(\d+(?:\.\d+)?)% increased (?:effect of (?:your )?(?:non-curse )?auras?(?: from your skills)?|"
     r"aura magnitudes|magnitude of (?:your )?auras?|aura effect)$", "aura_effect"),
    (r"^(\d+(?:\.\d+)?)% increased reservation efficiency(?: of (?:skills|herald skills|aura skills|"
     r"persistent skills|minion skills))?$", "reservation"),
    (r"^(\d+(?:\.\d+)?)% increased presence (?:area of effect|radius)$", "presence"),
]
# Lines about your minions or allies: scored only for minion and aura builds.
ALLY_PATTERNS = [
    (r"^(?:your )?minions deal (\d+(?:\.\d+)?)% increased damage$", "minion_dmg"),
    (r"^(?:your )?minions have (\d+(?:\.\d+)?)% increased (?:attack and cast|attack|cast) speed$", "minion_speed"),
    (r"^(?:your )?minions have (\d+(?:\.\d+)?)% increased maximum life$", "minion_life"),
    (r"^(?:your )?minions have \+?(\d+(?:\.\d+)?)% to all (?:elemental )?resistances$", "minion_res"),
    (r"^(?:your )?minions have (\d+(?:\.\d+)?)% increased critical hit chance$", "minion_crit"),
    (r"^(?:your )?minions have \+?(\d+(?:\.\d+)?)% to critical damage bonus$", "minion_crit_bonus"),
    (r"^allies in your presence deal (\d+(?:\.\d+)?)% increased damage$", "ally_dmg"),
    (r"^allies in your presence have (\d+(?:\.\d+)?)% increased (?:attack|cast|attack and cast) speed$",
     "ally_speed"),
    (r"^allies in your presence have \+?(\d+(?:\.\d+)?)% to all (?:elemental )?resistances$", "ally_res"),
]
if K["extended"]:
    STAT_PATTERNS += EXTENDED_PATTERNS
STAT_PATTERNS = [(re.compile(p), k) for p, k in STAT_PATTERNS]
ALLY_PATTERNS = [(re.compile(p), k) for p, k in ALLY_PATTERNS] if K["archetype"] in ("minion", "aura") else []
KEY_STAT_WORDS = tuple(K["key_stats"])

# Enemy debuffs you apply that raise your own damage; matched before the "enemies ..." prefix skip.
ENEMY_DEBUFFS = [
    (re.compile(r"^enemies you mark take (\d+(?:\.\d+)?)% increased damage$"), "mark_taken"),
    (re.compile(r"^enemies hindered by you take (\d+(?:\.\d+)?)% increased chaos damage$"), "hinder_chaos"),
    (re.compile(r"^enemies you curse have -(\d+(?:\.\d+)?)% to chaos resistance$"), "curse_chaos_res"),
]

# Projectile mods that depend on distance: far = most Lightning Arrow hits, close range = some
PROJ_RANGE_RE = re.compile(r"^projectiles deal (\d+)% increased damage with hits against enemies (further|within)")


def stats_from_mods(mods):
    """Turn mod lines into numbers. Every line is kept under a generic key too.
    st["line_keys"][generic key] = the stat keys that line fed (used to show what is scored);
    st["why"][generic key] = why a line isn't scored (another target, condition, wrong skill type)."""
    st = {"life": 0.0, "res": {e: 0.0 for e in ELEMENTS}, "max_res": {e: 0.0 for e in ELEMENTS}, "move": 0.0,
          "flat_attack": 0.0, "attack_speed": 0.0, "proj_levels": 0.0,
          "spell_levels": 0.0, "chaos_levels": 0.0, "spell_dmg": 0.0, "chaos_dmg": 0.0,
          "cast_speed": 0.0, "extra_chaos": 0.0, "es": 0.0, "spirit": 0.0,
          "dead": [], "generic": {}, "line_keys": {}, "why": {}}
    for m in mods:
        low = m.lower().strip()
        key = UNUM_RE.sub("#", m).lstrip("+").replace(" +#", " #")
        nums = [float(x) for x in UNUM_RE.findall(m)]
        if nums:
            val = (nums[0] + nums[1]) / 2 if key.lower().startswith("adds # to #") and len(nums) >= 2 else nums[0]
            st["generic"][key] = st["generic"].get(key, 0.0) + val
        touched = st["line_keys"].setdefault(key, set())

        def add(k, v):
            if k.startswith("res_"):
                st["res"][k[4:]] += v
            elif k.startswith("maxres_"):
                st["max_res"][k[7:]] += v
            else:
                st[k] = st.get(k, 0.0) + v
            touched.add(k)

        hit = False
        for rx, k in ENEMY_DEBUFFS:
            mm = rx.match(low)
            if mm:
                add(k, float(mm.group(1))); hit = True
                if k not in DMG_KEYS:
                    st["why"][key] = "applies to enemies, not your own stats"
        if hit:
            continue
        for rx, k in ALLY_PATTERNS:                     # minion and aura builds only
            mm = rx.match(low)
            if mm:
                add(k, float(mm.group(1))); hit = True
                break
        if hit:
            continue
        if low.startswith(ALLY_PREFIX):
            st["why"][key] = ("applies to enemies, not your own stats" if low.startswith(ENEMY_PREFIX)
                              else "buffs allies or minions, not you")
            continue
        mm = PROJ_RANGE_RE.match(low)
        if mm:
            add("proj_dmg", float(mm.group(1)) * (0.7 if mm.group(2) == "further" else 0.3))
            continue
        factor, core = 1.0, low
        cm = COND_RE.search(low)
        if cm:
            factor = _condition_factor(cm.group(0))
            core = low[:cm.start()].strip()
            if factor == 0:
                st["why"][key] = "its condition doesn't apply to this build"
                continue
        for rx, k in STAT_PATTERNS:
            mm = rx.match(core)
            if not mm:
                continue
            pairs = k(mm) if callable(k) else [(k, float(mm.group(1)))]
            for kk, v in pairs:
                add(kk, v * factor)
            break
        if KEY_STAT_WORDS and not touched and nums and any(w in low for w in KEY_STAT_WORDS):
            add("key_stat", nums[0] * factor)          # a custom build's own key stat words
        if cm and touched:
            st["why"][key] = f"conditional: counted at {int(factor * 100)}%"
        if any(w in low for w in DEAD_STAT_WORDS):
            st["dead"].append(m)
    return st


def bow_score(item):
    p = item["props"]
    total = avg_range(p.get("Physical Damage", ""))
    for k, v in p.items():
        if k.endswith("Damage") and k != "Physical Damage":
            total += avg_range(v)
    aps = avg_range(p.get("Attacks per Second", "")) or 0.0
    return total * aps


def _sum_stats(stats_list):
    tot = {}
    for st in stats_list:
        for k, v in st.items():
            if isinstance(v, (int, float)):
                tot[k] = tot.get(k, 0) + v
    return tot


def weapon_score(item):
    return bow_score(item) if ATTACKER else caster_mult(item) * 100


def is_two_handed(item):
    return item and item["class"].lower() in build_profiles.TWO_HANDED


def blocks_offhand(item):
    """A two-handed weapon empties the off hand (a bow still takes a quiver)."""
    return bool(is_two_handed(item)) and not (item["class"].lower() == "bows" and "quivers" in K["offhand_classes"])


def two_hand_name(item):
    return "staff" if item["class"].lower() == "staves" else "two-handed weapon"


# ----------------------------------------------------------------- state

LOAD_WARNINGS = []        # problems found by the last load_state, shown when the window opens


def default_state():
    return {"equipped": {}, "act": 1, "panel": None, "history": []}


def clamp_act(act, default=1):
    """Act 1-6 = campaign, 7 = maps. Anything unreadable falls back to `default`."""
    try:
        a = int(float(act))
    except (TypeError, ValueError):
        return default
    return max(1, min(MAX_ACT, a))


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _backup_bad(path, why):
    """Copy a save file we couldn't fully read to <file>.bad-<timestamp> before anything overwrites it."""
    bak = f"{path}.bad-{time.strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while os.path.exists(bak):
        bak = f"{path}.bad-{time.strftime('%Y%m%d-%H%M%S')}-{n}"; n += 1
    try:
        import shutil
        shutil.copy2(path, bak)
        LOAD_WARNINGS.append(f"{why} A copy of the old file was kept as {os.path.basename(bak)}.")
    except Exception as e:
        LOAD_WARNINGS.append(f"{why} (couldn't keep a copy: {e})")
    return bak


def load_state(path=SAVE_FILE):
    """Read the save file. A damaged file is backed up and replaced by an empty state; damaged parts
    of a readable file (one bad item, a bad act number) are dropped one by one, never the whole file."""
    del LOAD_WARNINGS[:]
    base = default_state()
    if not os.path.exists(path):
        return base
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
        if not isinstance(s, dict):
            raise ValueError("not a Gear Scout save")
    except Exception as e:
        _backup_bad(path, f"Your save file couldn't be read ({type(e).__name__}), so Gear Scout started empty.")
        return base
    dropped = []
    valid_slots = set(SET_SLOTS) | set(CHARM_SLOTS)
    eq = s.get("equipped")
    if isinstance(eq, dict):
        for slot, raw in eq.items():
            it = parse_item(raw) if isinstance(raw, str) else None
            if slot in valid_slots and it and is_build_gear(it):
                base["equipped"][slot] = raw
            else:
                dropped.append(f"saved {slot}")
    elif eq is not None:
        dropped.append("saved gear")
    hist = s.get("history")
    if isinstance(hist, list):
        for raw in hist:
            it = parse_item(raw) if isinstance(raw, str) else None
            if it and is_build_gear(it):
                base["history"].append(raw)
            elif isinstance(raw, str) and it:
                pass                                    # not gear for this build: drop quietly
            else:
                dropped.append("a recent check")
    elif hist is not None:
        dropped.append("recent checks")
    if "act" in s:
        base["act"] = clamp_act(s["act"], default=1)
        if base["act"] != s["act"]:
            dropped.append(f"act {s['act']!r} (now {base['act']})")
    panel = s.get("panel")
    if panel is not None:
        try:
            res = {e: _num(panel["res"][e]) for e in ELEMENTS}
            if any(v is None for v in res.values()):
                raise ValueError
            gear = panel.get("gear") if isinstance(panel.get("gear"), dict) else {}
            base["panel"] = {"res": res, "gear": {e: _num(gear.get(e)) or 0.0 for e in ELEMENTS},
                             "act": clamp_act(panel.get("act"), default=base["act"])}
        except Exception:
            dropped.append("resistance numbers")
    if isinstance(s.get("pob"), dict):
        base["pob"] = s["pob"]
    if isinstance(s.get("geometry"), str):
        base["geometry"] = s["geometry"]
    if isinstance(s.get("ui_version"), int):
        base["ui_version"] = s["ui_version"]
    for k, v in s.items():                            # keep anything newer versions add
        if k not in base and k not in ("equipped", "history", "act", "panel", "pob", "geometry", "ui_version"):
            base[k] = v
    eq = base["equipped"]
    w = parse_item(eq["Weapon"]) if eq.get("Weapon") and PROF["weapon"] == "Weapon" else None
    if w and w["class"].lower() == "sceptres" and SLOT_BY_CLASS.get("sceptres") == PROF["offhand"]:
        if not eq.get("Off hand"):
            eq["Off hand"] = eq["Weapon"]
        del eq["Weapon"]          # older version put sceptres in the weapon slot
    if dropped:
        _backup_bad(path, "Some saved data couldn't be read and was left out: " + ", ".join(dropped) + ".")
    set_char(base)
    return base


def save_state(state, path=SAVE_FILE):
    """Write atomically: a crash mid-write leaves the old file, never half a file."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def gear_res_sum(state):
    """Resistance from the gear you wear: the set slots and charms only."""
    tot = {e: 0.0 for e in ELEMENTS}
    for slot in list(SET_SLOTS) + list(CHARM_SLOTS):
        raw = state["equipped"].get(slot)
        it = parse_item(raw) if raw else None
        if it and is_build_gear(it):
            for e in ELEMENTS:
                tot[e] += it["stats"]["res"][e]
    return tot


def set_panel(state, res, act):
    """Store character-panel resistances; remember gear sum and act at that moment."""
    act = clamp_act(act)
    state["panel"] = {"res": {e: float(res[e]) for e in ELEMENTS},
                      "gear": gear_res_sum(state), "act": act}
    state["act"] = act


# ----------------------------------------------------------------- character (life / ES / mana)
# The value of "% increased maximum Life" and the life-vs-energy-shield weighting depend on the
# character. Path of Building's PlayerStat numbers are used when a build was imported; otherwise
# these defaults (a typical character for the build).
CHAR_DEFAULTS = K["char_defaults"]      # from the profile's archetype and defense
CHAR = dict(CHAR_DEFAULTS, from_pob=False)
ES_SHARE_FOR_ES = 0.25   # PoB says ES is at least this share of life + ES: ES counts like life
LOW_LIFE_SHARE = 0.85    # ES this share or more: low life build, life on gear counts a quarter


def _pob_stats(state):
    """Life / EnergyShield / Mana from the imported PoB build (decoded from a saved code if needed)."""
    pob = state.get("pob") if isinstance(state.get("pob"), dict) else None
    if not pob:
        return None
    st = pob.get("stats")
    if not isinstance(st, dict):
        link = pob.get("link") or ""
        if not link or re.search(r"https?://|\.\w+/", link):
            return None                                  # a share link: stats arrive on the next import
        try:
            import pob_import
            xml = pob_import.decode_code(link)
            st = pob_import.player_stats(xml)
            pob["stats"] = st
        except Exception:
            return None
    out = {k: _num(st.get(k)) for k in ("Life", "EnergyShield", "Mana")}
    return out if out.get("Life") else None


def set_char(state):
    """Point the value model at this character (PoB numbers when imported, else defaults)."""
    d = CHAR_DEFAULTS
    st = _pob_stats(state) or {}
    CHAR.update({k: (st.get(k) if st.get(k) is not None else d[k]) for k in d})
    CHAR["from_pob"] = bool(st)
    global W_LIFE, W_ES
    life, es = max(CHAR["Life"], 0.0), max(CHAR["EnergyShield"], 0.0)
    share = es / (life + es) if life + es > 0 else 0.0
    W_LIFE = 0.0 if life <= 1 else 0.25 if share >= LOW_LIFE_SHARE else 1.0    # CI: life is always 1
    W_ES = PROF["es_weight"]
    if CHAR["from_pob"] and share >= ES_SHARE_FOR_ES:
        W_ES = max(W_ES, 1.0)
    return CHAR


def apply_pob_import(state, build, link):
    """Replace saved gear and resistance numbers with an imported Path of Building build.
    Returns (saved slot names, skipped notes)."""
    saved, skipped = [], list(build.get("skipped", []))
    new_eq = {}
    for slot, text in build["items"].items():
        it = parse_item(text)
        if not it:
            skipped.append(f"{slot}: couldn't read the item"); continue
        want = "Ring" if slot.startswith("Ring") else "Charm" if slot.startswith("Charm") else slot
        if it["slot"] != want:
            skipped.append(f"{slot}: {it['name']} ({it['class']}) isn't used by {PROF['title']}"); continue
        new_eq[slot] = text
        saved.append(slot)
    state["equipped"] = new_eq
    if build.get("res"):
        set_panel(state, build["res"], build["act"])
    else:
        state["act"] = clamp_act(build["act"])
    info = build.get("info", {})
    asc = info.get("ascendancy") or ""
    if asc.lower() == "none":
        asc = ""
    state["pob"] = {"link": link, "imported": time.strftime("%Y-%m-%d %H:%M"),
                    "ascendancy": asc or info.get("class", ""), "level": info.get("level", ""),
                    "class": info.get("class", ""),
                    "stats": {k: info[k] for k in ("Life", "EnergyShield", "Mana") if k in info}}
    if info.get("tree"):                      # allocated passives, for Mordecai
        state["pob"]["tree"] = info["tree"]
    if info.get("skills"):
        state["pob"]["skills"] = info["skills"]
    set_char(state)
    return saved, skipped


def current_res(state):
    """Resistances now: panel snapshot + gear changes since + act penalty changes since."""
    if not state.get("panel"):
        return None
    snap = state["panel"]
    gear_now = gear_res_sum(state)
    acts_since = state["act"] - snap["act"]
    out = {}
    for e in ELEMENTS:
        v = snap["res"][e] + gear_now[e] - snap["gear"].get(e, 0.0)
        if e != "Chaos":
            v -= PENALTY_PER_ACT * acts_since
        out[e] = v
    return out


def res_target(state):
    return MAPS_TARGET if state["act"] > 6 else CAMPAIGN_TARGET


def equip_slot_for(item, state, which=None):
    if item["slot"] == "Ring":
        if which in ("Ring 1", "Ring 2"):
            return which
        return ring_choice(item, state)["slot"]        # the same ring the verdict tells you to replace
    return item["slot"]


# ----------------------------------------------------------------- charms

MAX_CHARMS = 3
CHARM_SLOTS = [f"Charm {i}" for i in range(1, MAX_CHARMS + 1)]


def charm_slots_of(belt):
    """How many charm slots a belt gives ('Has 2 Charm Slots', '+1 Charm Slot')."""
    if not belt:
        return 0
    n, found = 0, False
    for m in belt["mods"]:
        mm = re.search(r"(?:has|\+)\s*(\d+) charm slot", m.lower())
        if mm:
            n += int(mm.group(1)); found = True
    return min(MAX_CHARMS, n if found else 1)


def belt_charm_slots(state):
    raw = state["equipped"].get("Belt")
    return charm_slots_of(parse_item(raw)) if raw else None


def charm_info(it):
    info = {"duration": 0.0, "use": 0.0, "max": 0.0, "trigger": "", "effects": []}
    for m in it["mods"]:
        low = m.lower()
        mm = re.search(r"lasts ([\d.]+) second", low)
        if mm:
            info["duration"] = float(mm.group(1)); continue
        mm = re.search(r"consumes (\d+) of (\d+) charges", low)
        if mm:
            info["use"], info["max"] = float(mm.group(1)), float(mm.group(2)); continue
        if low.startswith("currently has"):
            continue
        if low.startswith("used when"):
            info["trigger"] = m; continue
        info["effects"].append(m)
    if not info["trigger"]:
        info["trigger"] = it["base"]
    return info


def charm_score(it):
    c = charm_info(it)
    uses = (c["max"] / c["use"]) if c["use"] else 1
    return c["duration"] * max(uses, 1) + 3 * len(c["effects"])


def equipped_charms(state):
    out = {}
    for s in CHARM_SLOTS:
        if state["equipped"].get(s):
            out[s] = parse_item(state["equipped"][s])
    return out


def charm_slot_for(item, state, which=None):
    if which in CHARM_SLOTS:
        return which
    n = belt_charm_slots(state) or MAX_CHARMS
    eq = equipped_charms(state)
    trig = charm_info(item)["trigger"]
    for s, it in eq.items():
        if charm_info(it)["trigger"] == trig:
            return s                       # replace the same kind of charm
    for s in CHARM_SLOTS[:n]:
        if s not in eq:
            return s
    usable = [s for s in CHARM_SLOTS[:n] if s in eq] or CHARM_SLOTS[:1]
    return min(usable, key=lambda s: charm_score(eq[s]) if s in eq else 0)


def evaluate_charm(item, state):
    c = charm_info(item)
    n = belt_charm_slots(state)
    eq = {s: it for s, it in equipped_charms(state).items() if n is None or CHARM_SLOTS.index(s) < n}
    out = []
    same = [(s, it) for s, it in eq.items() if charm_info(it)["trigger"] == c["trigger"]]
    if same:
        s, old = same[0]
        o = charm_info(old)
        a, b = charm_score(old), charm_score(item)
        if b > a * 1.1:
            out.append(f"UPGRADE (Charm)  better than your {old['name']} in {s}")
        elif b >= a * 0.95:
            out.append(f"SIDEGRADE (Charm)  about the same as your {old['name']}")
        else:
            out.append(f"NOT AN UPGRADE (Charm)  your {old['name']} is better")
        if c["duration"] != o["duration"]:
            out.append(f"{'+' if c['duration'] > o['duration'] else '-'} lasts {fmt(c['duration'])}s (now {fmt(o['duration'])}s)")
        if c["use"] and o["use"] and (c["max"] / c["use"]) != (o["max"] / o["use"]):
            better = (c["max"] / c["use"]) > (o["max"] / o["use"])
            out.append(f"{'+' if better else '-'} {fmt(c['max'] / c['use'])} uses per full charge (now {fmt(o['max'] / o['use'])})")
    elif n == 0 or n is None and not eq:
        out.append("CHARM  " + (c["trigger"] or item["base"]))
        out.append("Save your belt first (Ctrl+C it, then Ctrl+X) so I know how many charm slots you have.")
    elif len(eq) < (n or MAX_CHARMS):
        out.append(f"UPGRADE (Charm)  fills an empty charm slot ({len(eq)} of {n} used)")
    else:
        out.append(f"SIDEGRADE (Charm)  charm slots are full ({n} of {n}); only swap if you need this one more")
        for s, it in eq.items():
            out.append(f"  {s}: {it['name']}  ({charm_info(it)['trigger']})")
    out.append(f"  {c['trigger']}")
    for e in c["effects"]:
        out.append("  " + e)
    return out


# ----------------------------------------------------------------- scoring

def fmt(n):
    return f"{n:.0f}" if abs(n - round(n)) < 0.05 else f"{n:.1f}"


# ----------------------------------------------------------------- unique items
# Layer 1: a unique's plain stat lines are scored by the value model like any other item.
# Layer 2: its special effects (lines the value model doesn't score) are rated per build in
#          unique_effects.json and added to the item's points as their own "unique effect" part.
# Layer 3: special lines the table doesn't rate say "Special effect not rated - Ask Mordecai".
# uniques_data.json (tools/build_uniques.py, from Path of Building) lists every unique the builds wear.
UNIQUES_FILE = os.path.join(APP_DIR, "uniques_data.json")
UNIQUE_EFFECTS_FILE = os.path.join(APP_DIR, "unique_effects.json")
ENABLING_PTS = 150.0      # a build-enabling unique: keep it unless a swap is worth this much
CONFLICT_PTS = -60.0      # an effect that works against the build, when the table gives no number
MORDECAI_HOOK = None      # the Mordecai tab sets this to fn(item_text, question); see ask_mordecai
_UNIQ = {}                # loaded tables and the per-item cache

WEAPON_CLASSES = ("bows", "wands", "staves", "quarterstaves", "sceptres", "crossbows")
WEAPON_LOCAL_RE = re.compile(r"physical damage|^adds # to #|attack speed|^#% to critical hit chance|"
                             r"critical hit chance$|weapon range|accuracy", re.I)
# Plain stats the value model leaves out on purpose (shown under "Not scored", never a special effect).
PLAIN_UNSCORED_RE = re.compile(
    r"rarity of items|quantity of items|block chance|stun threshold|light radius|attribute requirements|"
    r"\bflask|\bcharm|per enemy killed|on kill\b|ailment threshold|^#% to all elemental resistances$|"
    r"thorns damage|reduced (?:slowing|duration of)|stun buildup|knockback", re.I)


def is_special_line(line, cls=""):
    """True if the value model doesn't score this mod line at all for this build, and it isn't a plain
    stat (dead for the build, a weapon's local line, a stat left out on purpose). Shared with
    tools/build_uniques.py so uniques_data.json and the app agree."""
    l = clean_line(line or "")
    if not l:
        return False
    if l.startswith("Grants Skill:"):
        return not re.search(r":\s*(?:level \d+ )?(?:raise shield|parry)$", l, re.I)   # every shield / buckler has it
    st = stats_from_mods([l])
    if any(st["line_keys"].values()) or st["why"]:
        return False
    low = l.lower()
    if any(w in low for w in DEAD_STAT_WORDS):
        return False
    generic = UNUM_RE.sub("#", l).lstrip("+").replace(" +#", " #").replace("+#", "#")
    if (cls or "").lower() in WEAPON_CLASSES and WEAPON_LOCAL_RE.search(generic):
        return False
    if PLAIN_UNSCORED_RE.search(generic) or "charm slot" in low:
        return False
    return True


def norm_line(s):
    """Mod text without numbers, ranges, '+' or tags: the same line from PoB data and from the game match."""
    s = re.sub(r"(\d)\((-?[\d.]+)-(-?[\d.]+)\)", r"\1", s or "")      # 49(40-49) -> 49
    s = re.sub(r"\((-?[\d.]+)-(-?[\d.]+)\)", "#", s)                   # PoB (40-49) -> #
    s = re.sub(r"\s*\((implicit|rune|enchant|crafted|fractured|desecrated|augmented)\)\s*$", "", s, flags=re.I)
    s = UNUM_RE.sub("#", s).replace("+", "").lower()
    return re.sub(r"\s+", " ", s).strip()


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def load_unique_tables(data=None, effects=None):
    """(Re)load uniques_data.json and unique_effects.json; tests pass dicts instead. Clears the cache."""
    _UNIQ.clear()
    data = data if data is not None else _load_json(UNIQUES_FILE)
    effects = effects if effects is not None else _load_json(UNIQUE_EFFECTS_FILE)
    by_name, by_base = {}, {}
    for u in data.get("uniques", []) if isinstance(data.get("uniques"), list) else []:
        if isinstance(u, dict) and u.get("name"):
            by_name.setdefault(u["name"].lower(), []).append(u)
            by_base.setdefault((u.get("base") or "").lower(), []).append(u)
    table = {}
    builds = effects.get("builds") if isinstance(effects.get("builds"), dict) else {}
    for name, rules in (builds.get(BUILD) or {}).items():
        rules = rules if isinstance(rules, list) else [rules]
        table[name.lower()] = [r for r in rules if isinstance(r, dict)]
    _UNIQ.update(by_name=by_name, by_base=by_base, table=table, cache={},
                 enabling=_num(effects.get("enabling_points")) or ENABLING_PTS,
                 conflict=-abs(_num(effects.get("conflict_points")) or CONFLICT_PTS))
    return _UNIQ


def _tables():
    return _UNIQ if _UNIQ else load_unique_tables()


def unique_entry(item):
    """The uniques_data.json entry for a copied unique (by name, then base; best line match among variants)."""
    t = _tables()
    cands = t["by_name"].get((item.get("name") or "").lower(), [])
    if len(cands) > 1:
        same_base = [u for u in cands if (u.get("base") or "").lower() == (item.get("base") or "").lower()]
        cands = same_base or cands
    if len(cands) > 1:
        have = {norm_line(m) for m in item.get("mods", [])}
        cands = sorted(cands, key=lambda u: -sum(norm_line(l["text"]) in have
                                                for l in u.get("implicits", []) + u.get("mods", [])))
    return cands[0] if cands else None


def _rule_points(rule):
    v = (rule.get("verdict") or "").lower()
    if v == "enabling":
        return _num(rule.get("rating")) or _tables()["enabling"]
    if v == "useless":
        return 0.0
    if v == "conflict":
        r = _num(rule.get("rating"))
        return -abs(r) if r else _tables()["conflict"]
    return _num(rule.get("rating")) or 0.0


def unique_info(item):
    """Special effects of a unique this build wears: {"name", "known", "pts", "rated": [...], "unrated": [...],
    "special": [...]}; None for anything that isn't a unique gear item. Each rated entry: line, short,
    verdict (rated / enabling / useless / conflict), pts, reason, source, confidence."""
    if not item or (item.get("rarity") or "").lower() != "unique" or not is_build_gear(item) \
            or item.get("slot") == "Charm":
        return None
    t = _tables()
    key = item.get("id") or item.get("raw") or item.get("name")
    if key in t["cache"]:
        return t["cache"][key]
    entry = unique_entry(item)
    special = [m for m in item.get("mods", []) if is_special_line(m, item.get("class", ""))]
    grants = item.get("props", {}).get("Grants Skill")
    if grants and is_special_line(f"Grants Skill: {grants}"):
        special.insert(0, f"Grants Skill: {grants}")
    rules = t["table"].get((item.get("name") or "").lower(), [])
    rated, covered, pts = [], set(), 0.0
    for rule in rules:
        want = norm_line(rule.get("line", ""))
        hits = [s for s in special if want and want in norm_line(s)] if want else list(special)
        if want and not hits:
            continue                                   # this rule's line isn't on this copy (another variant)
        p = _rule_points(rule)
        pts += p
        covered.update(hits)
        rated.append({"line": hits[0] if hits else "", "short": rule.get("short") or (hits[0] if hits else item["name"]),
                      "verdict": (rule.get("verdict") or "rated").lower(), "pts": p,
                      "reason": rule.get("reason", ""), "source": rule.get("source", ""),
                      "confidence": rule.get("confidence", "")})
    info = {"name": item.get("name", ""), "known": entry is not None, "pts": pts, "rated": rated,
            "unrated": [s for s in special if s not in covered], "special": special}
    t["cache"][key] = info
    return info


# ---------------------------------------------------------------- learned ratings (Mordecai's research, kept)
# A mod line the value model doesn't score ("Grants 4 Life per Enemy Hit") can be rated once by Mordecai, who
# looks it up and writes the rating here; from then on the checker scores it itself, without asking again.
# stat_knowledge.json is a user file (updates keep it):
#   {"ratings": {"<build id>": {"<line, numbers as #>": {"line", "verdict", "per", "pts", "reason", "source",
#                                                         "date"}}},
#    "notes": {"<build id>": [{"topic", "note", "source", "date"}]}}
# verdict: rated (per x the line's number, or pts for a line without one), useless (0), conflict (negative).
# Points: 1 point ~ 1 life; 12 points = the upgrade threshold.
KNOWLEDGE_FILE = os.path.join(APP_DIR, "stat_knowledge.json")
_LEARNED = {}


def load_learned(table=None):
    """(Re)load this build's learned ratings; tests pass a dict ({norm line: rule}). Clears the cache."""
    if table is None:
        doc = _load_json(KNOWLEDGE_FILE)
        ratings = doc.get("ratings") if isinstance(doc.get("ratings"), dict) else {}
        table = ratings.get(BUILD) if isinstance(ratings.get(BUILD), dict) else {}
    _LEARNED.clear()
    _LEARNED.update(table={norm_line(k): v for k, v in table.items() if isinstance(v, dict)}, cache={})
    return _LEARNED


def _learned():
    return _LEARNED if _LEARNED else load_learned()


def line_number(line):
    """The number a per-unit rating scales with: the line's only number, or the average of a range
    ('Adds 1 to 15 ...' -> 8)."""
    nums = [float(x) for x in UNUM_RE.findall(line or "")]
    return sum(nums) / len(nums) if nums else 0.0


def learned_rule(line):
    """The saved rating for a mod line, or None."""
    return _learned()["table"].get(norm_line(line))


def rule_value(rule, line):
    v = (rule.get("verdict") or "rated").lower()
    if v == "useless":
        return 0.0
    if rule.get("per") is not None:
        pts = (_num(rule.get("per")) or 0.0) * line_number(line)
    else:
        pts = _num(rule.get("pts")) or 0.0
    return -abs(pts) if v == "conflict" else pts


def model_scores_line(line, item=None):
    """True when the value model already counts this line (a learned rating must not count it twice), or
    when it waits on a build-stage switch (Mordecai flips the switch instead)."""
    if any(w in line.lower() for w in K.get("stage_off_words", ())):
        return True
    st = stats_from_mods([line])
    key = UNUM_RE.sub("#", line).lstrip("+").replace(" +#", " #")      # stats_from_mods's generic key
    kind, _ = _line_kind(key, [st], (item or {}).get("slot"))
    return kind != "unscored" or bool(st["why"].get(key))


def learned_lines(item):
    """[(line, rule, points)] for an item's lines that only a learned rating scores."""
    t = _learned()
    if not item or not t["table"]:
        return []
    key = item.get("id") or item.get("raw") or item.get("name")
    if key in t["cache"]:
        return t["cache"][key]
    info = unique_info(item)
    covered = {norm_line(r["line"]) for r in (info or {}).get("rated", []) if r.get("line")}
    out = []
    for m in item.get("mods", []):
        rule = t["table"].get(norm_line(m))
        if rule and norm_line(m) not in covered and not model_scores_line(m, item):
            out.append((m, rule, rule_value(rule, m)))
    t["cache"][key] = out
    return out


def learned_points(item):
    return sum(p for _, _, p in learned_lines(item))


def rate_question(item, line):
    return (f"Rate this line for my {PROF['title']}: \"{line}\" (on {item.get('name', 'an item')}, "
            f"{item.get('base', '')}). Is it worth anything, and how much?")


def unique_points(item):
    info = unique_info(item)
    return info["pts"] if info else 0.0


def unique_unrated(item):
    """Hook for Mordecai: the special lines of a unique that unique_effects.json doesn't rate."""
    info = unique_info(item)
    return list(info["unrated"]) if info else []


def mordecai_question(item, line):
    return (f"My {PROF['title']} found {item.get('name', 'a unique')} ({item.get('base', '')}). "
            f"What does its special effect \"{line}\" do for my build?")


def ask_mordecai(item_text, question):
    """Pass a question about an item to the Mordecai tab. Returns False when Mordecai isn't installed.
    The Mordecai tab registers itself with: <gear scout module>.MORDECAI_HOOK = fn(item_text, question)."""
    hook = MORDECAI_HOOK
    if callable(hook):
        hook(item_text, question)
        return True
    return False


def _short(s, n=70):
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def _effect_text(r):
    sign = lambda v: f"{'+' if v > 0 else ''}{fmt(v)}"
    why = r["reason"]
    if r["verdict"] == "useless":
        return f"does nothing for {PROF['title']}" + (f" ({why})" if why else "")
    if r["verdict"] == "conflict":
        return f"works against your build: {why or 'see the item'} ({sign(r['pts'])})"
    if r["verdict"] == "enabling":
        return f"build-enabling, rated {sign(r['pts'])} for your build" + (f" ({why})" if why else "")
    return f"rated {sign(r['pts'])} for your build" + (f" ({why})" if why else "")


def unique_item_lines(item):
    """Verdict lines for a copied unique's special effects (layer 2 ratings, layer 3 'Ask Mordecai')."""
    info = unique_info(item)
    if not info:
        return []
    out = [f"Special effect: {_short(r['short'])} — {_effect_text(r)}" for r in info["rated"]]
    for s in info["unrated"]:
        rule = learned_rule(s)
        if rule:
            out.append(f"Special effect: {_short(s)} — {_learned_note(rule, s).strip()[1:-1]}")
        else:
            out.append(f"Special effect not rated — Ask Mordecai: {_short(s)}")
    return out


def unique_loss_lines(old, item=None):
    """What you give up when a worn unique with a rated special effect is replaced."""
    info = unique_info(old)
    if not info or (item is not None and old.get("id") == item.get("id")):
        return []
    out = []
    for r in info["rated"]:
        if r["verdict"] == "useless" or abs(r["pts"]) < 0.5:
            continue
        if r["pts"] > 0:
            tail = " Keep it unless you are moving off this setup." if r["verdict"] == "enabling" else ""
            out.append(f"You lose {old['name']}'s special effect: {_short(r['short'])} (-{fmt(r['pts'])}).{tail}")
        else:
            out.append(f"You drop {old['name']}'s {_short(r['short'])}, which works against your build "
                       f"(+{fmt(-r['pts'])}).")
    return out


def unidentified_unique_note(item):
    """An unidentified unique shows only its base: name the uniques it could be."""
    if not item or (item.get("rarity") or "").lower() != "unique" or item.get("name") != item.get("base"):
        return []
    cands = sorted({u["name"] for u in _tables()["by_base"].get((item.get("base") or "").lower(), [])})
    if not cands:
        return []
    return ["Unidentified unique: could be " + ", ".join(cands) + ". Identify it, then copy it again."]


# ----------------------------------------------------------------- value model
# Every stat is turned into "points" on one scale so damage, life and resistances can be
# weighed against each other.  1 point ~ 1 maximum life.  All weights are rough, on purpose:
# the aim is the right call (upgrade or not) for the build, not an exact DPS number.
DMG_PTS = 3.0            # per 1% more total damage  (10% more damage ~ 29 points ~ 29 life)
W_LIFE = 1.0             # per life; set_char: 0 for CI (life is 1), a quarter for low life
W_ES = PROF["es_weight"] # per energy shield; set_char raises it to 1 when PoB shows an ES character
W_ARMOUR = K["w_armour"]     # 100 armour ~ 2 life (3 for armour builds)
W_EVASION = K["w_evasion"]   # 100 evasion ~ 2 life (3 for evasion builds)
W_DEFLECT = 0.02         # per deflection rating ("Gain Deflection Rating equal to X% of Evasion Rating")
W_MOVE = 3.0             # per 1% movement speed (boots)
W_SPIRIT = K["w_spirit"]     # casters 0.2, attacks 0.1; minion / aura builds much more
W_MANA = K["w_mana"]         # DoT casters (the Lich) are mana-hungry
DEF_SCALE = K["def_scale"]   # aura builds weigh life, ES, defenses and resistances x1.5
W_ATTR = 0.3             # attributes mostly matter for gem/gear requirements
W_CHARM_SLOT = 15.0
RES_UNDER = 5.0          # per 1% resistance up to the target (being under target hurts)
RES_OVER = 0.5           # per 1% above the target, up to the cap (it gets eaten by later acts)
RES_CHAOS = 1.0
RES_CAP = 75.0           # "+X% to Maximum <element> Resistance" raises this
UP_PTS = 12.0            # +12 points or more = UPGRADE, -12 or less = NOT AN UPGRADE

# Small direct credits: stat -> (points per 1 of the stat, which weight it follows).
# life_regen 0.5 per life/s, recoup 1.0 per 1%, es_recharge 0.5 per 1%, aoe 0.3 per 1% (clear speed),
# pierce 0.1 / chain 0.15 per 1% for projectile attacks ... see build_profiles.knobs.
MISC_W = K["misc_w"]

# Deadeye (Lightning Arrow) damage model
BASE_INC = 100.0         # % increased damage you already have from the tree (dilutes gear "increased")
PROJ_LEVEL_MORE = 0.15   # each + projectile / attack / all skill level ~15% more damage
ENEMY_RES = 30.0         # typical enemy elemental resistance used for penetration
BASE_ACC = 1500.0        # accuracy from level, Dexterity and the tree
ENEMY_EVA = 700.0        # evasion term of a typical map monster: hit chance = 1.25 x acc / (acc + this)
EXTRA_PROJ_MORE = 0.20   # one more arrow ~20% more damage (more hits, more chains)
MARK_BASE_MORE = 0.15    # your Mark ~15% more damage on marked enemies
MARK_LEVEL_EFFECT = 0.05 # + 1 Mark level ~ 5% more Mark effect
MARK_UPTIME = 0.7        # share of damage dealt to marked enemies

# Caster models
LEVEL_MORE = 0.18        # each + spell / element spell / all skill level ~18% more damage
SPELL_BASE_CRIT = 12.0   # Arc base critical hit chance (%)
CRIT_INC_BASE = 100.0    # % increased critical hit chance from the tree
CRIT_BONUS_BASE = 200.0  # critical damage bonus (%): 100 base + 100 from the tree and supports (Arc scales crit)
CRIT_BONUS_INC_BASE = 50.0
SHOCK_MORE = 0.20        # shocked enemies take ~20% more damage
SHOCK_UPTIME = 0.5       # share of the time enemies are shocked before "chance to Shock" mods
EXPOSURE_MORE = 0.05     # exposure ~5% more damage; "increased Exposure Effect" scales it
ARC_MANA_DMG = 0.0005    # per mana (Archmage-style lightning damage from maximum mana)
DOT_MULTI_BASE = 30.0    # % damage over time multiplier already on the tree
CAST_EFF_DOT = 0.5       # cast speed counts half for a DoT build (faster spread, not a stronger DoT)
DURATION_EFF = 0.25      # skill effect duration: longer Contagion / Essence Drain, a quarter as damage
CURSE_BASE_MORE = 0.20   # Despair ~20% more chaos damage; "increased Curse Magnitudes" scales it
WITHER_BASE_MORE = 0.10  # Withered ~10% more chaos damage taken
HINDER_UPTIME = 0.5      # share of enemies Hindered (for "Enemies Hindered by you take X% increased ...")


def _tot(items):
    return _sum_stats([i["stats"] for i in items if i])


def hit_chance(acc):
    return min(1.0, 1.25 * acc / (acc + ENEMY_EVA)) if acc > 0 else 0.0


def _wsum(g, pairs):
    """Sum of stats with weights: [(key, weight)]."""
    return sum(g(k) * w for k, w in pairs)


def attack_damage(items):
    """Attack builds (the Deadeye's Lightning Arrow; custom bow / crossbow / melee builds): average hit
    x attacks per second, from the whole set of gear. The weapon's own damage and speed are its numbers."""
    m = K["model"]
    items = [i for i in items if i]
    bow = next((i for i in items if i["slot"] == PROF["weapon"]), None)
    if bow:
        p = bow["props"]
        hit = avg_range(p.get("Physical Damage", ""))
        for k, v in p.items():
            if k.endswith("Damage") and k != "Physical Damage":
                for part in v.split(","):
                    hit += avg_range(part)
        aps = avg_range(p.get("Attacks per Second", "")) or 1.2
    else:
        hit, aps = 8.0, 1.2
    t = _tot(items)
    g = lambda k: t.get(k, 0.0)
    flat = sum(i["stats"]["flat_attack"] for i in items if i is not bow)    # the bow's own adds/speed
    speed = sum(i["stats"]["attack_speed"] for i in items if i is not bow) + g("skill_speed")  # are local
    inc = _wsum(g, m["inc"])
    if bow and K["extended"]:
        inc -= bow["stats"].get("phys_dmg", 0.0)        # a weapon's "increased Physical Damage" is local
    levels = sum(g(k) for k in m["levels"])
    extra = _wsum(g, m["extra"])
    pen = _wsum(g, m["pen"])
    acc = BASE_ACC * (1 + g("acc_pct") / 100) + g("accuracy")
    mark = 1 + MARK_UPTIME * (MARK_BASE_MORE * (1 + g("mark_effect") / 100 + MARK_LEVEL_EFFECT * g("mark_levels"))
                              + g("mark_taken") / 100) if m["mark"] else 1.0
    dmg = ((hit + flat) * aps * (1 + speed / 100) * (1 + inc / (100 + BASE_INC))
           * (1 + PROJ_LEVEL_MORE) ** levels * (1 + extra / 100) * (100 - ENEMY_RES + pen) / (100 - ENEMY_RES)
           * hit_chance(acc) * (1 + EXTRA_PROJ_MORE * g("extra_proj") / 100) * mark)
    if m["crit"]:
        base = avg_range((bow or {}).get("props", {}).get("Critical Hit Chance", "")) or ATTACK_BASE_CRIT
        inc_base = K.get("crit_inc_base")
        dmg *= crit_mult(g, base=base, inc_keys=("crit_chance", "attack_crit"),
                         inc_base=ATTACK_CRIT_INC_BASE if inc_base is None else inc_base)
    return dmg


def crit_mult(g, base=None, inc_keys=("spell_crit", "crit_chance"), inc_base=None):
    """Average damage multiplier from critical hits (Arc's spells; custom spell and attack builds)."""
    base = SPELL_BASE_CRIT + g("spell_base_crit") if base is None else base
    inc = CRIT_INC_BASE if inc_base is None else inc_base
    for k in inc_keys:
        inc += g(k)
    chance = min(100.0, base * (1 + inc / 100)) / 100
    bonus = (CRIT_BONUS_BASE + g("crit_bonus")) / 100 * (1 + (CRIT_BONUS_INC_BASE + g("crit_bonus_inc")) / 100)
    return 1 + chance * bonus


def caster_mult(*stats_list):
    """Damage multiplier from the given gear stats (1.0 = nothing) for builds that don't attack.
    spell (Arc): hits (levels, increased, speed, gain as extra, penetration, crit, shock).
    dot (Lich): damage over time (levels, increased, DoT multiplier, duration, curse, wither);
    gain-as-extra and penetration only work on hits, so they don't count.
    minion / aura: see minion_mult and aura_mult."""
    t = _sum_stats([x["stats"] if "stats" in x else x for x in stats_list if x])
    g = lambda k: t.get(k, 0.0)
    m = K["model"]
    if m["kind"] == "minion":
        return minion_mult(g)
    if m["kind"] == "aura":
        return aura_mult(g)
    speed = g("cast_speed") + g("skill_speed")
    more = 1 + g("spell_more") / 100
    levels = sum(g(k) * w for k, w in zip(m["levels"], m["level_w"]))
    inc = _wsum(g, m["inc"])
    if m["kind"] == "spell":
        extra = _wsum(g, m["extra"])
        pen = _wsum(g, m["pen"])
        shock = 1 + SHOCK_MORE * min(1.0, SHOCK_UPTIME * (1 + g("shock_chance") / 100)) * (1 + g("shock_mag") / 100) \
            if m["shock"] else 1.0
        mana = g("mana") + g("mana_pct") * CHAR["Mana"] / 100 if m["archmage"] else 0.0
        return ((1 + LEVEL_MORE) ** levels * (1 + inc / (100 + BASE_INC)) * (1 + speed / 100) * more
                * (1 + extra / 100) * (100 - ENEMY_RES + pen) / (100 - ENEMY_RES)
                * (1 + _wsum(g, m["flat"]) / 150) * crit_mult(g) * shock
                * (1 + EXPOSURE_MORE * g("exposure") / 100) * (1 + mana * ARC_MANA_DMG))
    dmg = ((1 + LEVEL_MORE) ** levels * (1 + inc / (100 + BASE_INC)) * (1 + speed * CAST_EFF_DOT / 100) * more
           * (100 + DOT_MULTI_BASE + g("dot_multi")) / (100 + DOT_MULTI_BASE)
           * (1 + DURATION_EFF * g("duration") / 100)
           * (1 + CURSE_BASE_MORE * (1 + g("curse_effect") / 100)))
    if m["chaos_extras"]:
        dmg = (dmg * (1 + WITHER_BASE_MORE * (1 + g("wither") / 100))
               * (1 + g("curse_chaos_res") / 100) * (1 + HINDER_UPTIME * g("hinder_chaos") / 100))
    for k, w in m["ail_chance"]:                         # custom DoT builds: more ignites / poisons / bleeds
        dmg *= 1 + AIL_CHANCE_EFF * w * min(100.0, g(k)) / 100
    return dmg


# Minion model (custom builds; first-pass guesses, same point scale: 3 points per 1% more damage)
MINION_LEVEL_MORE = 0.15   # each + minion skill level ~15% more minion damage
MINION_BASE_INC = 150.0    # % increased minion damage already on the tree (dilutes gear)
MINION_CRIT_W = 0.25       # minion crit chance / bonus count a quarter, as "more" damage
def minion_mult(g):
    return ((1 + MINION_LEVEL_MORE) ** g("minion_levels") * (1 + _wsum(g, K["model"]["inc"]) / (100 + MINION_BASE_INC))
            * (1 + g("minion_speed") / 100)
            * (1 + MINION_CRIT_W * (g("minion_crit") / 100 * 0.1 + g("minion_crit_bonus") / 100 * 0.1)))


# Aura model (custom "aura bot" builds; first-pass guesses): the party's damage from your auras
AURA_LEVEL_MORE = 0.08     # each + aura / herald / persistent skill level ~8% stronger auras
AURA_EFFECT_EFF = 0.6      # 10% increased aura effect ~6% more party damage
RESERVE_EFF = 0.3          # reservation efficiency: room for more auras, a third as damage
PRESENCE_EFF = 0.1         # presence area: more allies covered, a tenth as damage
ALLY_SPEED_EFF = 0.5       # allies' attack / cast speed counts half
def aura_mult(g):
    return ((1 + AURA_LEVEL_MORE) ** g("aura_levels") * (1 + AURA_EFFECT_EFF * g("aura_effect") / 100)
            * (1 + RESERVE_EFF * g("reservation") / 100) * (1 + PRESENCE_EFF * g("presence") / 100)
            * (1 + _wsum(g, K["model"]["inc"]) / (100 + BASE_INC)) * (1 + ALLY_SPEED_EFF * g("ally_speed") / 100))


ATTACK_BASE_CRIT = 5.0       # custom attack builds: crit chance of a weapon without a Critical Hit Chance line
ATTACK_CRIT_INC_BASE = 50.0  # % increased critical hit chance for attacks from the tree (first-pass guess)
AIL_CHANCE_EFF = 0.3         # custom DoT builds: +100% chance to ignite/poison/bleed ~ 30% more (first-pass guess)

# Stat keys the damage model reads (a mod line feeding one of these is a "damage change").
DMG_KEYS = K["model"]["keys"]
# Stat keys shown in the Now / New table (life, ES, defences, resistances ...).
TABLE_KEYS = {"life", "life_pct", "es", "es_pct", "es_pct_g", "es_pct_x", "es_body", "ev_pct_g", "ev_pct_x",
              "ev_body", "ar_pct_g", "ar_pct_x", "ar_body", "armour", "evasion", "deflect_of_eva", "move", "spirit",
              "mana", "mana_pct", "str", "dex", "int"}


def set_stage(stage):
    """Mordecai changed the build stage: score with it from now on (no restart)."""
    global STAGE
    STAGE = stage or {}
    build_profiles.apply_stage(K, PROFILE, STAGE)
    if _LEARNED:
        _LEARNED["cache"] = {}


def build_damage(items):
    return attack_damage(items) if ATTACKER else caster_mult(*items)


def res_points(res, target, max_res=None):
    """Resistance points. In maps the target is the cap, so +maximum resistance is only worth
    something when you are already above the old cap."""
    mx = max_res or {}
    v = 0.0
    for e in ("Fire", "Cold", "Lightning"):
        cap = RES_CAP + mx.get(e, 0.0)
        tgt = cap if target >= RES_CAP else target
        r = res[e]
        v += RES_UNDER * min(r, tgt) + RES_OVER * max(0.0, min(r, cap) - tgt)
    v += RES_CHAOS * min(res["Chaos"], RES_CAP + mx.get("Chaos", 0.0))
    return v


def item_life(st):
    """Life from one item's stats, with "% increased maximum Life" turned into life for this character."""
    return st.get("life", 0.0) + st.get("life_pct", 0.0) * CHAR["Life"] / 100


def set_profile(sel, base_res):
    """All the numbers for a full set (slot -> parsed item or None)."""
    items = [i for i in sel.values() if i]
    g = lambda k: sum(i["stats"].get(k, 0) for i in items)
    # "% increased Evasion Rating" etc. are local on armour pieces (already in the item's numbers)
    gx = lambda k: sum(i["stats"].get(k, 0) for i in items if i.get("class", "").lower() not in ARMOUR_CLASSES)
    res = {e: (base_res[e] if base_res else 0.0) + sum(i["stats"]["res"][e] for i in items) for e in ELEMENTS}
    max_res = {e: sum(i["stats"].get("max_res", {}).get(e, 0.0) for i in items) for e in ELEMENTS}
    boots = sel.get("Boots")
    belt = sel.get("Belt")
    body = (sel.get("Body Armour") or {}).get("stats", {})
    es = g("es") * (1 + (g("es_pct") + g("es_pct_g") + gx("es_pct_x")) / 100) + body.get("es", 0) * g("es_body") / 100
    ev = g("evasion") * (1 + (g("ev_pct_g") + gx("ev_pct_x")) / 100) + body.get("evasion", 0) * g("ev_body") / 100
    ar = g("armour") * (1 + (g("ar_pct_g") + gx("ar_pct_x")) / 100) + body.get("armour", 0) * g("ar_body") / 100
    return {"dmg": build_damage(items), "life": g("life") + g("life_pct") * CHAR["Life"] / 100, "es": es,
            "armour": ar, "evasion": ev, "deflect": ev * g("deflect_of_eva") / 100,
            "move": boots["stats"]["move"] if boots else 0.0,
            "spirit": g("spirit"), "mana": g("mana") + g("mana_pct") * CHAR["Mana"] / 100,
            "str": g("str"), "dex": g("dex"), "int": g("int"),
            "charm": charm_slots_of(belt) if belt else 0, "res": res, "max_res": max_res,
            "misc": {k: g(k) for k in MISC_W}, "unique": sum(unique_points(i) for i in items),
            "learned": sum(learned_points(i) for i in items)}


def profile_points(pr, target):
    """Points for everything except damage (damage is compared as a ratio)."""
    wt = {"life": W_LIFE, "es": W_ES, None: 1.0}
    other = sum(pr["misc"].get(k, 0.0) * w * wt[which] for k, (w, which) in MISC_W.items())
    d = DEF_SCALE
    return {"life": pr["life"] * W_LIFE * d, "es": pr["es"] * W_ES * d, "armour": pr["armour"] * W_ARMOUR * d,
            "evasion": (pr["evasion"] * W_EVASION + pr["deflect"] * W_DEFLECT) * d, "move": pr["move"] * W_MOVE,
            "spirit": pr["spirit"] * W_SPIRIT, "mana": pr["mana"] * W_MANA,
            "attr": (pr["str"] + pr["dex"] + pr["int"]) * W_ATTR,
            "charm": pr["charm"] * W_CHARM_SLOT, "res": res_points(pr["res"], target, pr["max_res"]) * d,
            "other": other, "unique": pr.get("unique", 0.0), "learned": pr.get("learned", 0.0)}


def compare_sets(cur, new, base_res, target):
    """Return (total point change, damage % change, cur profile, new profile, per-part points)."""
    a, b = set_profile(cur, base_res), set_profile(new, base_res)
    pa, pb = profile_points(a, target), profile_points(b, target)
    parts = {k: pb[k] - pa[k] for k in pa}
    dmg_pct = (b["dmg"] / a["dmg"] - 1) * 100 if a["dmg"] > 0 else 0.0
    parts["dmg"] = DMG_PTS * 100 * math.log(b["dmg"] / a["dmg"]) if a["dmg"] > 0 and b["dmg"] > 0 else 0.0
    return sum(parts.values()), dmg_pct, a, b, parts


def set_points(sel, base_res, target):
    """Absolute points for a set (used to pick the best set)."""
    pr = set_profile(sel, base_res)
    pts = sum(profile_points(pr, target).values())
    return pts + (DMG_PTS * 100 * math.log(pr["dmg"]) if pr["dmg"] > 0 else -1e6)


def worn_set(state):
    return {s: (parse_item(state["equipped"][s]) if state["equipped"].get(s) else None) for s in SET_SLOTS}


def trial_sets(item, state):
    """Every way this item could be worn: [(slot label, replaced item, new set)]."""
    cur = worn_set(state)
    out = []
    if item["slot"] == "Ring":
        for s in ("Ring 1", "Ring 2"):
            t = dict(cur); t[s] = item
            out.append((s, cur[s], t))
        return cur, out
    s = item["slot"]
    t = dict(cur); t[s] = item
    replaced = cur.get(s)
    if s == PROF["weapon"] and blocks_offhand(item):
        t[PROF["offhand"]] = None                       # a staff uses both hands
    if s == PROF["offhand"] and blocks_offhand(cur.get(PROF["weapon"])):
        t[PROF["weapon"]] = None                        # can't hold this with a staff
    out.append((s, replaced, t))
    return cur, out


def verdict_word(pts):
    return "UPGRADE" if pts >= UP_PTS else "NOT AN UPGRADE" if pts <= -UP_PTS else "SIDEGRADE"


ROW = "ROW\t"


def _row(label, now, new, change, tag):
    return f"{ROW}{label}\t{now}\t{new}\t{change}\t{tag or ''}"


def comparison_rows(a, b, parts, dmg_pct, res_known):
    rows = [_row("", "Now", "New", "Change", "head")]
    sign = lambda d: ("+" if d > 0 else "") + fmt(d)
    tag = lambda d: "good" if d > 0.01 else "bad" if d < -0.01 else "dim"
    rows.append(_row("Damage", "100%", f"{fmt(100 + dmg_pct)}%", sign(dmg_pct) + "%", tag(dmg_pct)))
    for key, label, unit in (("life", "Life", ""), ("es", "Energy shield", ""), ("armour", "Armour", ""),
                             ("evasion", "Evasion", ""), ("deflect", "Deflection", ""), ("move", "Move speed", "%"),
                             ("spirit", "Spirit", ""), ("mana", "Mana", ""), ("str", "Strength", ""),
                             ("dex", "Dexterity", ""), ("int", "Intelligence", ""), ("charm", "Charm slots", "")):
        d = b[key] - a[key]
        if abs(d) > 0.01:
            rows.append(_row(label, fmt(a[key]) + unit, fmt(b[key]) + unit, sign(d) + unit, tag(d)))
    for e in ELEMENTS:
        d = b["res"][e] - a["res"][e]
        if abs(d) > 0.01:
            lab = f"{e} res" + ("" if res_known else " (gear)")
            rows.append(_row(lab, fmt(a["res"][e]) + "%", fmt(b["res"][e]) + "%", sign(d) + "%", tag(d)))
    for e in ELEMENTS:
        d = b["max_res"][e] - a["max_res"][e]
        if abs(d) > 0.01:
            rows.append(_row(f"Max {e.lower()} res", f"{fmt(RES_CAP + a['max_res'][e])}%",
                             f"{fmt(RES_CAP + b['max_res'][e])}%", sign(d) + "%", tag(d)))
    return rows


def points_breakdown(parts):
    names = {"dmg": "damage", "life": "life", "es": "ES", "armour": "armour", "evasion": "evasion",
             "move": "move speed", "spirit": "spirit", "mana": "mana", "attr": "attributes",
             "charm": "charm slots", "res": "resistances", "other": "other", "unique": "unique effect",
             "learned": "rated by Mordecai"}
    bits = [f"{names.get(k, k)} {'+' if v > 0 else ''}{fmt(v)}" for k, v in
            sorted(parts.items(), key=lambda kv: -abs(kv[1])) if abs(v) >= 0.5]
    return "Points: " + (", ".join(bits) if bits else "no change")


def _swap_warnings(item, slot, old, pa, pb, res_now, target):
    """Hard warnings that change the advice for one swap."""
    warn = []
    if res_now is not None:
        for e in ("Fire", "Cold", "Lightning"):
            before, after = pa["res"][e], pb["res"][e]
            if after < before and after < target:
                warn.append(f"{e} resistance drops to {fmt(after)}% (target {target}%)")
    if slot == "Boots" and old and item["stats"]["move"] < old["stats"]["move"]:
        warn.append(f"Less movement speed ({fmt(item['stats']['move'])}% vs {fmt(old['stats']['move'])}%)")
    if slot == "Belt" and old and charm_slots_of(item) < charm_slots_of(old):
        warn.append(f"Fewer charm slots ({charm_slots_of(item)} vs {charm_slots_of(old)})")
    if is_wrong_offhand(item):
        warn.append(WRONG_OFFHAND_NOTE)
    return warn


def _swap_word(pts, warn):
    word = verdict_word(pts)
    return "SIDEGRADE" if word == "UPGRADE" and warn else word


LOCAL_WEAPON_RE = re.compile(r"physical damage|^adds # to #|attack speed", re.I)


def _line_kind(key, stats_list, slot):
    """How the value model treats one mod line: ("dmg" | "table" | "other" | "unscored", reason)."""
    keys, why = set(), ""
    for st in stats_list:
        keys |= st.get("line_keys", {}).get(key, set())
        why = why or st.get("why", {}).get(key, "")
    note = f"  ({why})" if why and keys else ""
    if keys & DMG_KEYS or (ATTACKER and slot == PROF["weapon"] and LOCAL_WEAPON_RE.search(key)):
        return "dmg", note                     # a bow's local damage and speed are in its own numbers
    if keys & TABLE_KEYS or any(k.startswith(("res_", "maxres_")) for k in keys):
        return "table", note
    if any(MISC_W.get(k, (0, None))[0] for k in keys):
        return "other", note
    if why:
        return "unscored", f"  ({why})"
    if any(w in key.lower() for w in K.get("stage_off_words", ())):
        return "unscored", "  (not counted yet: Mordecai switches it on when your build is ready for it)"
    if any(w in key.lower() for w in DEAD_STAT_WORDS):
        return "unscored", "  (useless for this build)"
    return "unscored", "  (not scored)"


def _learned_note(rule, line):
    p = rule_value(rule, line)
    why = f", {rule['reason']}" if rule.get("reason") else ""
    return f"  (rated by Mordecai: {'+' if p > 0 else ''}{fmt(p)}{why})"


def _mod_changes(item, old, slot):
    """The individual mod changes behind the numbers (new item vs the one it replaces), grouped the
    way the value model sees them: damage, other scored stats, and lines that aren't scored (with why).
    Life, ES, defences and resistances are in the table above, so they aren't repeated here."""
    out = []
    old_g = old["stats"]["generic"] if old else {}
    new_g = item["stats"]["generic"]
    sts = [item["stats"]] + ([old["stats"]] if old else [])
    detail, other, unscored = [], [], []
    special = {norm_line(l) for it in (item, old) for l in ((unique_info(it) or {}).get("special") or [])}

    def unscored_note(k, note):
        if norm_line(k) in special:
            return "  (unique special effect, see above)"
        if note == "  (not scored)":
            return "  (not scored) Ask Mordecai"
        return note

    def learned(k):
        """A learned rating for this line on either item (the generic key has # for numbers)."""
        for it in (item, old):
            for m, rule, _ in learned_lines(it) if it else []:
                if norm_line(m) == norm_line(k):
                    return rule, m
        return None
    for k in sorted(set(old_g) | set(new_g)):
        a_, b_ = old_g.get(k, 0.0), new_g.get(k, 0.0)
        if abs(b_ - a_) < 0.01:
            continue
        sign = "+" if b_ > a_ else "-"
        text = k.replace("# to #", f"avg {fmt(abs(b_ - a_))}") if "# to #" in k else k.replace("#", fmt(abs(b_ - a_)), 1)
        kind, note = _line_kind(k, sts, slot)
        hit = learned(k) if kind == "unscored" else None
        if hit:
            kind, note = "other", _learned_note(*hit)
        if kind == "dmg":
            detail.append(f"{sign} {text}{note}")
        elif kind == "other":
            other.append(f"{sign} {text}{note}")
        elif kind == "unscored":
            unscored.append(f"{sign} {text}{unscored_note(k, note)}")
        elif note:
            other.append(f"{sign} {text}{note}")
    # lines without numbers ("Attacks Chain an additional time") aren't in the generic table
    plain_new = {m for m in item["mods"] if not UNUM_RE.search(m)}
    plain_old = {m for m in (old["mods"] if old else []) if not UNUM_RE.search(m)}
    for m in sorted(plain_new ^ plain_old):
        sign = "+" if m in plain_new else "-"
        kind, note = _line_kind(m, sts, slot)
        hit = learned(m) if kind == "unscored" else None
        if hit:
            kind, note = "other", _learned_note(*hit)
        elif kind == "unscored":
            note = unscored_note(m, note)
        (detail if kind == "dmg" else other if kind in ("other", "table") else unscored).append(f"{sign} {m}{note}")
    if detail:
        out.append("Damage changes:")
        out += detail
    if other:
        out.append("Other scored changes:")
        out += other
    if unscored:
        out.append("Not scored:")
        out += unscored
    return out


VERDICT_RANK = {"UPGRADE": 2, "SIDEGRADE": 1, "NOT AN UPGRADE": 0}


def wearing_slot(item, worn):
    """The slot of `worn` (slot -> parsed item) that holds this same physical item, or None."""
    return next((s for s, it in worn.items() if it and it.get("id") == item.get("id")), None)


def ring_context(state):
    """What ring_choice needs from the state, worked out once: (worn set, base res, target, res now)."""
    return worn_set(state), gear_base_res(state), res_target(state), current_res(state)


def ring_choice(item, state, ctx=None):
    """Score a ring against each worn ring separately, each as a full-set swap (so resistance
    caps count for the ring actually removed). Returns {"slot": ring to put it in, "trials": [...]}.
    Each trial: slot, old (replaced ring or None), pts, dmg_pct, pa, pb, parts, warn, word.
    An empty ring slot is always the pick (Ring 1 first); otherwise the best verdict, then most points."""
    cur, base, target, res_now = ctx or ring_context(state)
    trials = []
    wearing = wearing_slot(item, cur)
    for label in ([wearing] if wearing else ("Ring 1", "Ring 2")):   # a worn ring is only compared with itself
        old = cur[label]
        t = dict(cur); t[label] = item
        pts, dmg_pct, pa, pb, parts = compare_sets(cur, t, base, target)
        warn = _swap_warnings(item, "Ring", old, pa, pb, res_now, target)
        trials.append({"slot": label, "old": old, "pts": pts, "dmg_pct": dmg_pct, "pa": pa, "pb": pb,
                       "parts": parts, "warn": warn, "word": _swap_word(pts, warn)})
    empty = [tr for tr in trials if tr["old"] is None]
    pick = empty[0] if empty else max(trials, key=lambda tr: (VERDICT_RANK[tr["word"]], tr["pts"]))
    return {"slot": pick["slot"], "pick": pick, "trials": trials}


def evaluate_ring(item, state):
    """Ring verdict: one section per worn ring, each with its own swap, table and mod changes."""
    target, res_now = res_target(state), current_res(state)
    ch = ring_choice(item, state)
    pick, trials = ch["pick"], ch["trials"]
    sign = lambda v: f"{'+' if v > 0 else ''}{fmt(v)}"
    name = lambda tr: tr["old"]["name"] if tr["old"] else "empty"
    empties = [tr["slot"] for tr in trials if tr["old"] is None]
    out = []
    if len(trials) == 1 and pick["old"] is not None:
        out.append(f"SIDEGRADE (Ring: you're wearing this in {pick['slot']})  {sign(pick['pts'])} points")
        out.append("  Same ring as the one saved there (another copy of it).")
    elif pick["old"] is None:
        out.append(f"{pick['word']} (Ring: goes in empty {pick['slot']})  {sign(pick['pts'])} points")
        out.append(f"  {pick['slot']} is empty in the app. Ctrl+X saves it there.")
        if len(empties) == 2:
            out.append("  Wearing rings already? Ctrl+C each one, then Ctrl+X (Ring 1 / Ring 2 buttons).")
            trials = [pick]                              # both slots empty: one comparison is enough
    else:
        other = next(tr for tr in trials if tr is not pick)
        if pick["word"] == "UPGRADE":
            out.append(f"UPGRADE (Ring: replace {pick['slot']})  {sign(pick['pts'])} points")
            out.append(f"  Replace {pick['slot']} ({name(pick)}), keep {other['slot']} ({name(other)}).")
        elif pick["word"] == "SIDEGRADE":
            out.append(f"SIDEGRADE (Ring: best swap is {pick['slot']})  {sign(pick['pts'])} points")
            if pick["warn"]:
                out.append(f"  Replacing {pick['slot']} ({name(pick)}) scores best, but see the warning under it.")
            else:
                out.append(f"  About even. Replacing {pick['slot']} ({name(pick)}) is the closest call.")
            out.append(f"  Ctrl+X would replace {pick['slot']}.")
        else:
            out.append(f"NOT AN UPGRADE (Ring: keep both)  {sign(pick['pts'])} points")
            out.append(f"  Worse than both rings. Ctrl+X would replace {pick['slot']}.")
    out += unidentified_unique_note(item) + unique_item_lines(item)
    for tr in trials:
        out.append("")
        out.append(f"vs {tr['slot']} ({name(tr)}): {tr['word']}  {sign(tr['pts'])} points")
        if tr["word"] == "SIDEGRADE" and tr["warn"] and tr["pts"] >= UP_PTS:
            out.append("  (would be an upgrade if you fix the problem below elsewhere)")
        out += ["- " + w for w in tr["warn"]]
        if tr["old"]:
            out += unique_loss_lines(tr["old"], item)
        out += comparison_rows(tr["pa"], tr["pb"], tr["parts"], tr["dmg_pct"], res_now is not None)
        out.append(points_breakdown(tr["parts"]))
        out += _mod_changes(item, tr["old"], "Ring")
    if res_now is None:
        out.append("")
        out.append("(set your resistances in the bottom row for exact resistance scoring)")
    return out


def evaluate(item, state):
    """Return plain-text verdict lines for a copied item."""
    out = []
    slot = item["slot"]
    if slot == "Charm":
        return evaluate_charm(item, state)
    if slot == "Ring":
        return evaluate_ring(item, state)
    if slot == NOT_GEAR:
        return [f"Not gear this build uses ({item['class'] or 'unknown item'})",
                f"- {not_gear_reason(item['class'])}",
                "  Not scored and not added to Recent checks. Ctrl+X won't save it."]

    target = res_target(state)
    res_now = current_res(state)
    base = gear_base_res(state)
    cur, trials = trial_sets(item, state)
    results = []
    for label, replaced, t in trials:
        pts, dmg_pct, pa, pb, parts = compare_sets(cur, t, base, target)
        results.append((pts, label, replaced, t, dmg_pct, pa, pb, parts))
    pts, eq_slot, old, t, dmg_pct, pa, pb, parts = max(results, key=lambda r: r[0])

    # hard warnings that change the advice
    warn = _swap_warnings(item, slot, old, pa, pb, res_now, target)
    word = _swap_word(pts, warn)
    out.append(f"{word} ({slot})  {'+' if pts > 0 else ''}{fmt(pts)} points")
    if word == "SIDEGRADE" and warn and pts >= UP_PTS and warn != [WRONG_OFFHAND_NOTE]:
        out.append("  (would be an upgrade if you fix the problem below elsewhere)")
    if not old:
        out.append(f"  {eq_slot} is empty in the app: Ctrl+C what you wear there, then Ctrl+X")
    elif old.get("id") == item.get("id"):
        out.append(f"  You're wearing this ({eq_slot}).")
    if blocks_offhand(item):
        out.append(f"  (a {two_hand_name(item)} replaces both your weapon and off hand)")
    if is_wrong_offhand(old) and not is_wrong_offhand(item):
        out.append("  (replaces your sceptre: this build wants a focus in the off hand)")
    if slot == PROF["offhand"] and blocks_offhand(cur.get(PROF["weapon"])):
        out.append(f"  (you're using a {two_hand_name(cur[PROF['weapon']])}; this needs a one-hand weapon with it)")
    out += ["- " + w for w in warn]
    out += unidentified_unique_note(item) + unique_item_lines(item)
    if old:
        out += unique_loss_lines(old, item)
    out += comparison_rows(pa, pb, parts, dmg_pct, res_now is not None)
    out.append(points_breakdown(parts))
    if res_now is None:
        out.append("(set your resistances in the bottom row for exact resistance scoring)")
    out += _mod_changes(item, old, slot)
    return out


def status_lines(state):
    lines = []
    res = current_res(state)
    act = state["act"]
    target = res_target(state)
    where = "maps" if act > 6 else f"Act {act}"
    if res is None:
        lines.append(f"{where}. Type your act + resistances in the bottom row, click Set.")
    else:
        short = {"Fire": "Fire", "Cold": "Cold", "Lightning": "Light", "Chaos": "Chaos"}
        parts = [f"{short[e]} {fmt(res[e])}%" for e in ELEMENTS]
        low = [e for e in ("Fire", "Cold", "Lightning") if res[e] < target]
        lines.append(f"{where} | target {target}% | " + "  ".join(parts))
        if low:
            lines.append("LOW: " + ", ".join(low) + f" below {target}%")
        if act <= 6:
            nxt = {e: res[e] - PENALTY_PER_ACT for e in ("Fire", "Cold", "Lightning")}
            lines.append("After this act (-10%): " + "  ".join(f"{short[e]} {fmt(v)}%" for e, v in nxt.items()))
    saved = sorted(state["equipped"].keys())
    lines.append("Saved: " + (", ".join(saved) if saved else "nothing yet"))
    return lines


# ----------------------------------------------------------------- item pictures

ICON_DIR = os.path.join(APP_DIR, "icons")
ART_URL = "https://raw.githubusercontent.com/repoe-fork/poe2/master/data/{}"
_ART = None


def art_db():
    global _ART
    if _ART is None:
        try:
            with open(os.path.join(APP_DIR, "item_art.json"), encoding="utf-8") as f:
                _ART = json.load(f)
        except Exception:
            _ART = {"b": {}, "u": {}}
    return _ART


def art_for(item):
    """Return (png path inside the art repo, grid w, grid h) for an item, or None."""
    db = art_db()
    if item.get("rarity", "").lower() == "unique" and item["name"] in db["u"]:
        e = db["u"][item["name"]]
    else:
        e = db["b"].get(item.get("base", ""))
        if not e:
            name = item.get("name", "")
            best = max((b for b in db["b"] if b in name), key=len, default=None)
            e = db["b"].get(best) if best else None
    if not e or not e.get("art"):
        return None
    return e["art"].rsplit(".", 1)[0] + ".png", e.get("w") or 1, e.get("h") or 1


def icon_file(art_png):
    return os.path.join(ICON_DIR, art_png.replace("/", "_"))


def download_icon(art_png):
    """Fetch one picture into the local cache. Returns the file path or None."""
    import urllib.request
    path = icon_file(art_png)
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return path
    os.makedirs(ICON_DIR, exist_ok=True)
    url = ART_URL.format("data/" + art_png).replace("data/data/", "data/")
    req = urllib.request.Request(url, headers={"User-Agent": "PoE2-Gear-Scout/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = r.read()
        with open(path, "wb") as f:
            f.write(data)
        return path
    except Exception:
        return None


RARITY_COLOR = {"normal": "#c8c8c8", "magic": "#8888ff", "rare": "#ffff77", "unique": "#af6025"}

# paper-doll layout in inventory cells: x, y, w, h (like the in-game character screen)
DOLL = {PROF["weapon"]: (0, 1, 2, 4), "Helmet": (4, 0, 2, 2), "Amulet": (6.35, 1.0, 1, 1),
        PROF["offhand"]: (8, 1, 2, 4), "Body Armour": (4, 2.25, 2, 3), "Ring 1": (2.55, 3.0, 1, 1),
        "Ring 2": (6.45, 3.0, 1, 1), "Gloves": (1.3, 5.5, 2, 2), "Belt": (4, 5.5, 2, 1),
        "Boots": (6.7, 5.5, 2, 2)}
CELL = 36


# ----------------------------------------------------------------- history + best set

HISTORY_MAX = 80
SET_SLOTS = [PROF["weapon"], PROF["offhand"], "Helmet", "Body Armour", "Gloves", "Boots",
             "Belt", "Amulet", "Ring 1", "Ring 2"]


def history_add(state, raw):
    """Remember a copied item (newest first, no duplicates: a Ctrl+C and a Ctrl+Alt+C copy of the
    same item are one item). Items this build doesn't wear are never added."""
    it = parse_item(raw)
    if not is_build_gear(it):
        return False
    h = [r for r in state.setdefault("history", []) if raw_identity(r) != it["id"]]
    h.insert(0, raw)
    state["history"] = h[:HISTORY_MAX]
    return True


def history_remove(state, raw):
    """Forget one item from the history (does not touch equipped gear)."""
    before = len(state.get("history", []))
    ident = raw_identity(raw)
    state["history"] = [r for r in state.get("history", []) if raw_identity(r) != ident]
    return len(state["history"]) < before


def gear_base_res(state):
    """Resistance that does not come from gear (quests, passives, act penalty)."""
    now = current_res(state)
    if now is None:
        return None
    gear = gear_res_sum(state)
    return {e: now[e] - gear[e] for e in ELEMENTS}


def _slots_of(item):
    return ["Ring 1", "Ring 2"] if item["slot"] == "Ring" else [item["slot"]]


def set_totals(sel_items, base):
    """Life and resistances for a full set. sel_items: slot -> parsed item or None."""
    life = 0.0
    res = dict(base) if base else {e: 0.0 for e in ELEMENTS}
    for it in sel_items.values():
        if it:
            life += item_life(it["stats"])
            for e in ELEMENTS:
                res[e] += it["stats"]["res"][e]
    return life, res


def best_set(state):
    """Pick the best item per slot from equipped + history, judging the set as a whole."""
    target = res_target(state)
    base = gear_base_res(state)
    equipped = {s: parse_item(r) for s, r in state["equipped"].items()}
    cands = {s: [] for s in SET_SLOTS}
    for s in SET_SLOTS:
        if equipped.get(s):
            cands[s].append(equipped[s])
    for raw in state.get("history", []):
        it = parse_item(raw)
        if not is_build_gear(it):
            continue
        for s in _slots_of(it):
            if s in cands and all(c["id"] != it["id"] for c in cands[s]):
                cands[s].append(it)

    sel = {s: equipped.get(s) for s in SET_SLOTS}
    W, O = PROF["weapon"], PROF["offhand"]

    def legal(t):
        return not (blocks_offhand(t.get(W)) and t.get(O))

    # Rings are picked as a pair (see best_ring_pair), never one slot at a time, so the same
    # ring can't fill both slots and a ring you already wear stays in its own slot.
    ring_pool = [it for it in (equipped.get("Ring 1"), equipped.get("Ring 2")) if it]
    for raw in state.get("history", []):         # one entry per physical ring (by identity)
        it = parse_item(raw)
        if it and it["slot"] == "Ring" and all(c["id"] != it["id"] for c in ring_pool):
            ring_pool.append(it)

    min_move = equipped["Boots"]["stats"]["move"] if equipped.get("Boots") else 0.0
    for _ in range(8):                                   # improve one slot at a time until stable
        changed = False
        for s in SET_SLOTS:
            if not cands[s] or s in ("Ring 1", "Ring 2"):
                continue
            best_it, best_v = sel[s], set_points(sel, base, target)
            for it in cands[s]:
                if s == "Boots" and it["stats"]["move"] < min_move:
                    continue
                trial = dict(sel); trial[s] = it
                if s == W and blocks_offhand(it):
                    trial[O] = None
                if not legal(trial):
                    continue
                v = set_points(trial, base, target)
                if v > best_v + 0.01:
                    best_it, best_v = it, v
            if best_it is not sel[s]:
                sel[s] = best_it; changed = True
                if s == W and blocks_offhand(best_it):
                    sel[O] = None
        r1, r2 = best_ring_pair(sel, ring_pool, equipped, base, target)
        if r1 is not sel["Ring 1"] or r2 is not sel["Ring 2"]:
            sel["Ring 1"], sel["Ring 2"] = r1, r2; changed = True
        if not changed:
            break
    return sel, equipped, base, target


RING_SHORTLIST = 8
RING_EXHAUSTIVE = 30      # up to this many rings, every pair is tried


def best_ring_pair(sel, pool, equipped, base, target):
    """Best two different rings from pool for the rest of set sel, the pair judged on the full set
    (resistance caps make rings depend on each other). Tries every pair; with a long history, every
    pair of the strongest few rings, then improves one ring at a time over the whole pool.
    Returns (Ring 1, Ring 2); a worn ring that is kept stays in the slot it is worn in."""
    if not pool:
        return sel.get("Ring 1"), sel.get("Ring 2")
    rest = dict(sel); rest["Ring 1"] = rest["Ring 2"] = None

    def value(a, b):
        t = dict(rest); t["Ring 1"], t["Ring 2"] = a, b
        return set_points(t, base, target)

    if len(pool) == 1:
        starts = [(pool[0], None)]
    else:
        short = pool if len(pool) <= RING_EXHAUSTIVE else \
            sorted(pool, key=lambda it: -value(it, None))[:RING_SHORTLIST]
        starts = [(a, b) for n, a in enumerate(short) for b in short[n + 1:]]
    cur = (sel.get("Ring 1"), sel.get("Ring 2"))
    best, best_v = cur, value(*cur)
    for a, b in starts:
        v = value(a, b)
        if v > best_v + 0.01:
            best, best_v = (a, b), v
    if len(pool) > 1:
        a, b = best
        for _ in range(10):                              # one ring at a time, until stable
            moved = False
            for side in (0, 1):
                keep = b if side == 0 else a
                for c in pool:
                    if c is keep or c is (a if side == 0 else b):
                        continue
                    v = value(c, keep)
                    if v > best_v + 0.01:
                        best_v, moved = v, True
                        if side == 0:
                            a = c
                        else:
                            b = c
                        keep = b if side == 0 else a
            if not moved:
                break
        best = (a, b)
    a, b = best
    if (a is not None and a is equipped.get("Ring 2")) or (b is not None and b is equipped.get("Ring 1")):
        a, b = b, a                                     # keep worn rings where they are worn
    return a, b


def best_set_lines(state):
    """[(text, tag)] describing the best set compared with what is worn."""
    sel, equipped, base, target = best_set(state)
    out = []
    if not state.get("history"):
        return [("No items checked yet. Ctrl+C items at vendors.", "dim")]
    out.append(("BEST SET from your recent checks", "head"))
    if base is None:
        out.append(("(set your resistances in the bottom row for exact totals)", "dim"))
    for s in SET_SLOTS:
        new, old = sel.get(s), equipped.get(s)
        if not new:
            continue
        if old and new["id"] == old["id"]:
            out.append((f"{s}: keep current", "dim"))
            if is_wrong_offhand(old):
                out.append(("    a sceptre: swap it for a focus as soon as you find one", "mid"))
            continue
        bits = []
        if s == PROF["weapon"]:
            ob = weapon_score(old) if old else 0
            nb = weapon_score(new)
            bits.append(f"{'bow' if PROF['weapon'] == 'Bow' else 'weapon'} score {fmt(ob)} -> {fmt(nb)}")
        else:
            os_ = old["stats"] if old else stats_from_mods([])
            d = item_life(new["stats"]) - item_life(os_)
            if d:
                bits.append(f"{'+' if d > 0 else ''}{fmt(d)} life")
            d = new["stats"].get("es", 0) - os_.get("es", 0)
            if W_ES and d:
                bits.append(f"{'+' if d > 0 else ''}{fmt(d)} ES")
            for e in ELEMENTS:
                d = new["stats"]["res"][e] - os_["res"][e]
                if d:
                    bits.append(f"{'+' if d > 0 else ''}{fmt(d)}% {e.lower()}")
        d = unique_points(new) - (unique_points(old) if old else 0.0)
        if abs(d) >= 0.5:
            bits.append(f"{'+' if d > 0 else ''}{fmt(d)} unique effect")
        out.append((f"{s}: {new['name']}", "good"))
        if bits:
            out.append(("    " + ", ".join(bits), "good"))
        if is_wrong_offhand(new):
            out.append(("    a sceptre: swap it for a focus as soon as you find one", "mid"))
    l0, r0 = set_totals(equipped, base)
    l1, r1 = set_totals({s: sel.get(s) for s in SET_SLOTS}, base)
    out.append(("", None))
    cur_full = {s_: equipped.get(s_) for s_ in SET_SLOTS}
    new_full = {s_: sel.get(s_) for s_ in SET_SLOTS}
    pts, dmg_pct, *_ = compare_sets(cur_full, new_full, base, target)
    out.append((f"Whole set: {'+' if pts > 0 else ''}{fmt(pts)} points", "good" if pts > 0.5 else None))
    out.append((f"Damage: {'+' if dmg_pct > 0 else ''}{fmt(dmg_pct)}%", "good" if dmg_pct > 0.05 else "bad" if dmg_pct < -0.05 else None))
    out.append((f"Life from gear: {fmt(l0)} -> {fmt(l1)}", "good" if l1 > l0 else "bad" if l1 < l0 else None))
    if W_ES:
        e0 = sum(it["stats"].get("es", 0) for it in equipped.values() if it)
        e1 = sum(it["stats"].get("es", 0) for it in sel.values() if it)
        out.append((f"Energy shield from gear: {fmt(e0)} -> {fmt(e1)}", "good" if e1 > e0 else "bad" if e1 < e0 else None))
    if base is not None:
        for e in ELEMENTS:
            tag = "bad" if (e != "Chaos" and r1[e] < target) else "good" if r1[e] > r0[e] else None
            out.append((f"{e}: {fmt(r0[e])}% -> {fmt(r1[e])}%" + ("  (below target)" if tag == "bad" else ""), tag))
    return out


def history_lines(state):
    """[(text, tag, raw)] recent items grouped by slot, best pick per slot marked."""
    sel, equipped, base, target = best_set(state)
    chosen = {it["id"] for it in sel.values() if it}
    worn = {raw_identity(r) for r in state["equipped"].values()}
    ring_ctx = ring_context(state)
    groups = {}
    for raw in state.get("history", []):
        it = parse_item(raw)
        if is_build_gear(it):
            groups.setdefault(it["slot"], []).append(it)
    out = []
    order = [PROF["weapon"], PROF["offhand"], "Helmet", "Body Armour", "Gloves", "Boots", "Belt", "Amulet", "Ring"]
    for slot in order + sorted(k for k in groups if k not in order):
        items = groups.get(slot)
        if not items:
            continue
        out.append((f"{slot} ({len(items)})", "head", None))
        for it in items:
            mark = "WEARING " if it["id"] in worn else ("BEST    " if it["id"] in chosen else "        ")
            extra = (f"  score {fmt(weapon_score(it))}" if slot == PROF["weapon"]
                     else f"  {charm_info(it)['trigger'][:28]}" if slot == "Charm"
                     else ring_note(it, state, ring_ctx) if slot == "Ring" and it["id"] not in worn
                     else f"  life {fmt(item_life(it['stats']))}")
            ue = unique_points(it)
            if abs(ue) >= 0.5:
                extra += f"  effect {'+' if ue > 0 else ''}{fmt(ue)}"
            tag = "dim" if it["id"] in worn else "good" if it["id"] in chosen else "dim"
            out.append((f" {mark}{it['name'][:30]}{extra}", tag, it["raw"]))
    return out


def ring_note(item, state, ctx=None):
    """Short note for a ring in Recent checks: which worn ring it beats, and by how much."""
    pick = ring_choice(item, state, ctx)["pick"]
    if pick["old"] is None:
        return f"  fills empty {pick['slot']}"
    if pick["pts"] >= 0.5:
        return f"  beats {pick['slot']} by +{pick['pts']:.0f}"
    return f"  beats neither ({pick['pts']:+.0f})"


def verdict_tag(line):
    if line.startswith("Not gear"):
        return "bad"
    if line.startswith(("Special effect", "You lose", "You drop", "Unidentified unique")):
        if "not rated" in line or line.startswith("Unidentified"):
            return "mid"
        if "works against" in line or line.startswith("You lose"):
            return "bad"
        if "does nothing" in line:
            return "dim"
        return "good"
    if line.startswith("vs Ring"):
        word = line.split("): ", 1)[-1]
        return "bad" if word.startswith("NOT AN UPGRADE") else "good" if word.startswith("UPGRADE") else "mid"
    if line.startswith("UPGRADE"):
        return "good"
    if line.startswith("SIDEGRADE"):
        return "mid"
    if line.startswith("NOT AN UPGRADE"):
        return "bad"
    if line.startswith("+"):
        return "good"
    if line.startswith("-"):
        return "bad"
    return None


# ----------------------------------------------------------------- game focus

def is_game_exe(path):
    """PathOfExile.exe, PathOfExileSteam.exe, PathOfExile_x64*.exe (Epic, older builds) ..."""
    n = os.path.basename((path or "").replace("\\", "/")).lower()
    return n.startswith("pathofexile") and n.endswith(".exe")


def foreground_is_game():
    """True when the window in front belongs to the game itself (by its process image name, or
    the game's window class if the process can't be read). A browser tab, Discord or the wiki
    with "Path of Exile" in its title doesn't count."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.GetForegroundWindow.restype = wintypes.HWND
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                             ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = u.GetForegroundWindow()
    if not h:
        return False
    pid = wintypes.DWORD(0)
    u.GetWindowThreadProcessId(h, ctypes.byref(pid))
    name = ""
    hp = k.OpenProcess(0x1000, False, pid.value) if pid.value else None   # PROCESS_QUERY_LIMITED_INFORMATION
    if hp:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(size)):
                name = buf.value
        finally:
            k.CloseHandle(hp)
    if name:
        return is_game_exe(name)
    cls = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(h, cls, 256)
    return cls.value == "POEWindowClass"


# ----------------------------------------------------------------- window

UI_VERSION = 5
TEXT_SIZE_DEFAULT, TEXT_SIZE_MIN, TEXT_SIZE_MAX = 2, -1, 8   # points added to every font

# Palette borrowed from the game's panels
C_BG = "#0b0907"; C_PANEL = "#15110c"; C_INSET = "#0e0c09"; C_EDGE = "#4b3d27"; C_EDGE_HI = "#8a7148"
C_GOLD = "#c8aa6e"; C_TEXT = "#c9c3b5"; C_DIM = "#7d7666"; C_GOOD = "#6fcf5f"; C_MID = "#e0b54a"; C_BAD = "#e0574f"
C_HEAD = "#d9bf8c"
C_TEXT_DEFAULT = C_TEXT


def _hex_ok(c):
    return isinstance(c, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", c) is not None


def _blend(a, b, t):
    """Mix two #rrggbb colors: t=0 gives a, t=1 gives b."""
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]; pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))


def apply_text_color(color):
    """Sets the main text color, and the dimmer hint color from it, for the window about to be built."""
    global C_TEXT, C_DIM
    if _hex_ok(color):
        C_TEXT = color.lower()
        C_DIM = _blend(C_TEXT, C_BG, 0.42)


RES_COLOR = {"Fire": "#d9573a", "Cold": "#4f8fd8", "Lightning": "#e6c642", "Chaos": "#b05fd0"}


def run_gui():
    import tkinter as tk
    import tkinter.font as tkfont
    import queue, threading

    state = load_state()
    apply_text_color(state.get("text_color"))
    try:                                  # own taskbar icon instead of pythonw's
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PoE2GearScout")
    except Exception:
        pass
    root = tk.Tk()
    ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

    def _img(name):
        try:
            return tk.PhotoImage(file=os.path.join(ASSETS, name))
        except Exception:
            return None
    try:
        root.iconbitmap(default=os.path.join(ASSETS, "app.ico"))
    except Exception:
        pass
    _icons = [i for i in (_img("app_icon_16.png"), _img("app_icon_32.png"), _img("app_icon_48.png"),
                          _img("app_icon.png")) if i]
    if _icons:
        root.iconphoto(True, *_icons)
    G = {k: _img(f"glyphs/{k}.png") for k in ("upgrade", "sidegrade", "downgrade", "gear", "craft", "update",
                                              "mordecai")}
    root._art = {"icons": _icons, "glyphs": G}       # keep references alive
    try:
        import updater
    except Exception:
        updater = None
    root.title(f"PoE2 Gear Scout v{updater.local_version() if updater else APP_VERSION}  ·  {PROF['title']}")
    root.attributes("-topmost", bool(state.get("on_top", False)))
    root.configure(bg=C_BG)
    root.minsize(420, 420)
    geo = state.get("geometry") if state.get("ui_version") == UI_VERSION else None
    root.geometry(geo or "1240x940+40+40")

    fams = set(tkfont.families())
    serif = next((f for f in ("Fontin SmallCaps", "Fontin", "Palatino Linotype", "Book Antiqua", "Georgia", "DejaVu Serif") if f in fams), "TkDefaultFont")
    mono = next((f for f in ("Consolas", "DejaVu Sans Mono") if f in fams), "TkFixedFont")
    try:
        TS = max(TEXT_SIZE_MIN, min(TEXT_SIZE_MAX, int(state.get("text_size", TEXT_SIZE_DEFAULT))))
    except (TypeError, ValueError):
        TS = TEXT_SIZE_DEFAULT
    F_TITLE = (serif, 13 + TS, "bold"); F_HEAD = (serif, 11 + TS, "bold"); F_BODY = (serif, 10 + TS); F_SMALL = (serif, 9 + TS)
    F_NUM = (mono, 10 + TS, "bold")
    TS_DOLL = min(TS, 1)              # slot names sit inside fixed-size boxes in the gear picture

    # ---------- helpers
    def panel(parent, title=None):
        outer = tk.Frame(parent, bg=C_EDGE, padx=1, pady=1)
        inner = tk.Frame(outer, bg=C_PANEL)
        inner.pack(fill="both", expand=True)
        if title:
            bar = tk.Frame(inner, bg=C_PANEL)
            bar.pack(fill="x", padx=8, pady=(6, 0))
            tk.Label(bar, text=title.upper(), bg=C_PANEL, fg=C_GOLD, font=(serif, 9 + TS, "bold")).pack(side="left")
            tk.Frame(inner, bg=C_EDGE, height=1).pack(fill="x", padx=8, pady=(4, 0))
        return outer, inner

    def button(parent, text, cmd, side="left", padx=3, img=None):
        b = tk.Label(parent, text=text, image=img or "", compound="left" if img else "none", bg="#1d1710", fg=C_GOLD, font=F_SMALL, padx=10, pady=4,
                     highlightthickness=1, highlightbackground=C_EDGE, cursor="hand2")
        b.bind("<Button-1>", lambda e: cmd())
        b.bind("<Enter>", lambda e: b.config(highlightbackground=C_EDGE_HI, fg=C_HEAD))
        b.bind("<Leave>", lambda e: b.config(highlightbackground=C_EDGE, fg=C_GOLD))
        b.pack(side=side, padx=padx)
        b.invoke = cmd
        return b

    def text_widget(parent, **kw):
        opts = dict(bg=C_INSET, fg=C_TEXT, font=F_BODY, relief="flat", wrap="word", padx=10, pady=8,
                    insertbackground=C_TEXT, highlightthickness=0, spacing1=1, spacing3=1)
        opts.update(kw)
        t = tk.Text(parent, **opts)
        for name, fg in (("good", C_GOOD), ("mid", C_MID), ("bad", C_BAD), ("dim", C_DIM), ("gold", C_GOLD)):
            t.tag_config(name, foreground=fg)
        t.tag_config("head", foreground=C_HEAD, font=F_HEAD)
        t.tag_config("big", font=F_TITLE)
        t.tag_config("sect", font=F_HEAD)
        t.tag_config("center", justify="center")
        t.tag_config("table", tabs=(150, "right", 215, "right", 285, "right"), wrap="none",
                     lmargin1=6, spacing1=0, spacing3=0)
        t.tag_config("thead", foreground=C_GOLD, underline=True)
        for r, c in RARITY_COLOR.items():
            t.tag_config("r_" + r, foreground=c, font=F_TITLE)
        return t

    # ---------- top bar: resistances
    top = tk.Frame(root, bg=C_BG); top.pack(fill="x", padx=10, pady=(10, 6))
    logo_img = _img("logo@2x.png" if root.winfo_fpixels("1i") > 140 else "logo.png")
    root._art["logo"] = logo_img
    if logo_img:
        tk.Label(top, image=logo_img, bg=C_BG).pack(side="left", padx=(0, 14))
    where_lbl = None
    badges = {}
    for e in ELEMENTS:
        f = tk.Frame(top, bg=C_EDGE, padx=1, pady=1); f.pack(side="left", padx=(0, 8))
        l = tk.Label(f, bg=C_PANEL, fg=RES_COLOR[e], font=F_NUM, padx=6, pady=2, width=10)
        l.pack(); badges[e] = (f, l)
    info = tk.Frame(root, bg=C_BG); info.pack(fill="x", padx=10, pady=(0, 6))
    where_lbl = tk.Label(info, bg=C_BG, fg=C_GOLD, font=F_HEAD); where_lbl.pack(side="left")
    next_lbl = tk.Label(info, bg=C_BG, fg=C_DIM, font=F_SMALL, anchor="w"); next_lbl.pack(side="left", padx=10)

    # ---------- tabs
    tabbar = tk.Frame(root, bg=C_BG); tabbar.pack(fill="x", padx=10, pady=(0, 6))
    tab = {"now": "gear"}

    # ---------- main area
    bottom = tk.Frame(root, bg=C_BG); bottom.pack(side="bottom", fill="x", padx=10, pady=(4, 10))
    main = tk.Frame(root, bg=C_BG); main.pack(fill="both", expand=True, padx=10)

    # ---------- crafting tab
    craft_frame = tk.Frame(root, bg=C_BG)
    cf_outer, cf = panel(craft_frame, "Crafting advisor")
    cf_outer.pack(fill="both", expand=True)
    craft_body = text_widget(cf, height=10, width=40)
    craft_body.pack(fill="both", expand=True, padx=8, pady=8)
    tk.Label(craft_frame, text="Hover an item in game and press Ctrl+Alt+C (advanced copy shows tiers and "
             "prefix/suffix). Craft, copy again, and the odds update.", bg=C_BG, fg=C_DIM, font=F_SMALL,
             justify="left", wraplength=900).pack(anchor="w", pady=(6, 10))
    craft_trade = tk.Frame(craft_frame, bg=C_BG)
    craft_trade.pack(fill="x", pady=(0, 6))
    craft_trade_lbl = tk.Label(craft_trade, bg=C_BG, fg=C_DIM, font=F_SMALL, justify="left", anchor="w",
                               wraplength=700)
    craft_state = {"busy": False, "pending": None, "item": None, "hint": None}
    ui_q = queue.Queue()            # worker threads put callables here; only the Tk thread runs them

    def poll_ui():
        while True:
            try:
                fn = ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        root.after(50, poll_ui)

    def craft_show(lines):
        craft_body.config(state="normal"); craft_body.delete("1.0", "end")
        for text, tag in lines:
            tags = (tag,) if tag else ()
            if tag == "head":
                tags = ("big", "gold")
            craft_body.insert("end", text + "\n", tags)
        craft_body.config(state="disabled")

    def craft_run(it):
        if craft_state["busy"]:
            craft_state["pending"] = it; return
        craft_state["busy"] = True
        craft_state["item"] = it
        craft_show([(it["name"], "head"), ("Working out the odds...", "dim")])

        def work():
            try:
                import craft
                craft.init(sys.modules[__name__])
                res = craft.analyse(it, state)
            except Exception as ex:                      # keep the app alive on odd items
                res = [(it["name"], "head"), (f"Couldn't analyze this item: {ex}", "bad")]
            ui_q.put(lambda: craft_done(res))
        threading.Thread(target=work, daemon=True).start()

    def craft_done(res):
        craft_show(res)
        craft_state["busy"] = False
        craft_base_offer(res)
        if craft_state["pending"]:
            nxt, craft_state["pending"] = craft_state["pending"], None
            craft_run(nxt)

    # ---------- Mordecai tab (mordecai_ui.py: the chat; mordecai.py: the API and its tools)
    try:
        import mordecai_ui
        mordecai_tab = mordecai_ui.build(root, {
            "tk": tk, "root": root, "gear": sys.modules[__name__], "state": state, "ui_q": ui_q,
            "app_dir": APP_DIR, "panel": panel, "button": button, "text_widget": text_widget,
            "get_last_item": lambda: last.get("item"),
            "switch_build": lambda new_build, set_aside: switch_to_build(new_build, set_aside),
            "fonts": {"title": F_TITLE, "head": F_HEAD, "body": F_BODY, "small": F_SMALL, "num": F_NUM},
            "colors": {"bg": C_BG, "panel": C_PANEL, "inset": C_INSET, "edge": C_EDGE, "edge_hi": C_EDGE_HI,
                       "gold": C_GOLD, "text": C_TEXT, "dim": C_DIM, "good": C_GOOD, "mid": C_MID, "bad": C_BAD,
                       "head": C_HEAD}})
    except Exception as ex:                   # the rest of the app keeps working without it
        mordecai_tab = None
        print(f"Mordecai tab unavailable: {ex}", file=sys.stderr)

    craft_show([("Crafting advisor", "head"),
                ("Copy an item with Ctrl+Alt+C to see what to craft next, the odds of it helping "
                 "or hurting, and when to stop.", None)])

    def switch(to):
        tab["now"] = to
        for name, b in tab_btns.items():
            on = name == to
            b.config(bg="#2a2116" if on else "#1d1710", fg=C_HEAD if on else C_GOLD,
                     highlightbackground=C_EDGE_HI if on else C_EDGE)
        if mordecai_tab:
            mordecai_tab.frame.pack_forget()
        if to == "craft":
            main.pack_forget(); bottom.pack_forget()
            craft_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))
            if last.get("item"):
                craft_run(last["item"])
        elif to == "mordecai" and mordecai_tab:
            main.pack_forget(); bottom.pack_forget(); craft_frame.pack_forget()
            mordecai_tab.frame.pack(fill="both", expand=True, padx=10, pady=(0, 0))
            mordecai_tab.show()
        else:
            craft_frame.pack_forget()
            bottom.pack(side="bottom", fill="x", padx=10, pady=(4, 10))
            main.pack(fill="both", expand=True, padx=10)

    tab_btns = {"gear": button(tabbar, " Gear", lambda: switch("gear"), img=G["gear"]),
                "craft": button(tabbar, " Crafting", lambda: switch("craft"), img=G["craft"])}
    if mordecai_tab:
        tab_btns["mordecai"] = button(tabbar, " Mordecai", lambda: switch("mordecai"), img=G["mordecai"])

        def _mordecai_hook(item_text, question=None):   # other parts of the app hand Mordecai a question
            switch("mordecai")
            mordecai_tab.ask_about(item_text, question)
            return True
        this = sys.modules[__name__]
        if hasattr(this, "MORDECAI_HOOK"):
            this.MORDECAI_HOOK = _mordecai_hook
    for b in tab_btns.values():
        b.unbind("<Leave>")
    switch("gear")

    dp_outer, dp = panel(main, "Equipped")
    DW, DH = int(10 * CELL + 24), int(8.6 * CELL + 20)
    doll = tk.Canvas(dp, width=DW, height=DH, bg=C_PANEL, highlightthickness=0)
    doll.pack(padx=8, pady=8)
    legend = tk.Label(dp, text="Green frame = a better item is in your recent checks.\nHover to inspect, click to compare, right-click to unequip.",
                      bg=C_PANEL, fg=C_DIM, font=F_SMALL, justify="left")
    legend.pack(anchor="w", padx=10, pady=(0, 6))
    saved_lbl = tk.Label(dp, bg=C_PANEL, fg=C_DIM, font=F_SMALL, justify="left", wraplength=DW)
    saved_lbl.pack(anchor="w", padx=10, pady=(0, 8))

    vp_outer, vp = panel(main, "Item check")
    body = text_widget(vp, height=8, width=30); body.pack(fill="both", expand=True, padx=8, pady=8)

    hp_outer, hp = panel(main, "Best set & recent checks")

    layout = {"mode": None}

    def relayout(_=None):
        w = root.winfo_width()
        mode = "wide" if w >= 1150 else ("half" if w >= 720 else "narrow")
        if mode == layout["mode"]:
            return
        layout["mode"] = mode
        for f in (dp_outer, vp_outer, hp_outer):
            f.grid_forget()
        for i in range(3):
            main.columnconfigure(i, weight=0, minsize=0); main.rowconfigure(i, weight=0, minsize=0)
        if mode == "wide":
            dp_outer.grid(row=0, column=0, sticky="ns", padx=(0, 8))
            vp_outer.grid(row=0, column=1, sticky="nsew", padx=(0, 8))
            hp_outer.grid(row=0, column=2, sticky="nsew")
            main.columnconfigure(1, weight=3); main.columnconfigure(2, weight=2); main.rowconfigure(0, weight=1)
        elif mode == "half":
            dp_outer.grid(row=0, column=0, columnspan=2, sticky="nsew", pady=(0, 8))
            vp_outer.grid(row=1, column=0, sticky="nsew", padx=(0, 8))
            hp_outer.grid(row=1, column=1, sticky="nsew")
            main.columnconfigure(0, weight=1); main.columnconfigure(1, weight=1)
            # when the window is short, the gear picture gives up its spare room before the item check does
            main.rowconfigure(0, weight=1, minsize=DH + 40); main.rowconfigure(1, weight=3, minsize=12 * (10 + TS) + 120)
        else:
            dp_outer.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
            vp_outer.grid(row=1, column=0, sticky="nsew", pady=(0, 8))
            hp_outer.grid(row=2, column=0, sticky="nsew")
            main.columnconfigure(0, weight=1); main.rowconfigure(0, weight=1, minsize=DH + 40)
            main.rowconfigure(1, weight=3, minsize=12 * (10 + TS) + 120); main.rowconfigure(2, weight=1)
    side = text_widget(hp, cursor="arrow", wrap="none", height=8, width=30)
    side.config(font=F_SMALL)
    side.pack(fill="both", expand=True, padx=8, pady=8)

    # ---------- bottom bar
    row_pob = tk.Frame(bottom, bg=C_BG); row_pob.pack(fill="x", pady=(0, 6))
    row_res = tk.Frame(bottom, bg=C_BG); row_res.pack(fill="x")
    row_btn = tk.Frame(bottom, bg=C_BG); row_btn.pack(fill="x", pady=(6, 0))
    row_btn2 = tk.Frame(bottom, bg=C_BG); row_btn2.pack(fill="x", pady=(6, 0))
    row_status = tk.Frame(bottom, bg=C_BG); row_status.pack(fill="x", pady=(6, 0))
    status_lbl = tk.Label(row_status, bg=C_BG, fg=C_GOOD, font=F_SMALL, anchor="w")
    status_lbl.pack(side="left")
    undo = {"before": None}
    undo_btn = tk.Label(row_status, text="Undo", bg=C_BG, fg=C_GOLD, font=(serif, 9 + TS, "underline"), cursor="hand2")
    undo_btn.bind("<Button-1>", lambda e: undo_equip())

    def set_status(text, can_undo=False):
        status_lbl.config(text=text)
        if can_undo:
            undo_btn.pack(side="left", padx=(10, 0))
        else:
            undo_btn.pack_forget()
    tk.Label(row_res, text="Act", bg=C_BG, fg=C_GOLD, font=F_SMALL).pack(side="left")
    act_var = tk.StringVar(value=str(state["act"]))
    def entry(var, w):
        e = tk.Entry(row_res, textvariable=var, width=w, bg=C_INSET, fg=C_TEXT, insertbackground=C_TEXT,
                     relief="flat", highlightthickness=1, highlightbackground=C_EDGE, highlightcolor=C_EDGE_HI,
                     font=F_NUM, justify="center")
        e.pack(side="left", padx=(4, 0)); return e
    entry(act_var, 3)
    res_vars = {}
    for e in ELEMENTS:
        tk.Label(row_res, text=e[:5] if e == "Lightning" else e, bg=C_BG, fg=RES_COLOR[e], font=F_SMALL).pack(side="left", padx=(10, 0))
        v = tk.StringVar(value=fmt(current_res(state)[e]) if state.get("panel") else "")
        entry(v, 4); res_vars[e] = v

    last = {"item": None, "clip": None}
    side_raw = {}

    # ---------- rendering
    body.tag_config("mlink", foreground=C_GOLD, underline=True)
    body.tag_bind("mlink", "<Enter>", lambda e: body.config(cursor="hand2"))
    body.tag_bind("mlink", "<Leave>", lambda e: body.config(cursor="xterm"))

    def ask_mordecai_click(item_text, question):
        try:
            if ask_mordecai(item_text, question):
                return
        except Exception as ex:                          # a broken hook must not take the Gear tab down
            set_status(f"Mordecai couldn't take the question: {ex}")
            return
        set_status("Mordecai is coming in the next update.")

    def show(lines, item=None, note=None):
        body.config(state="normal"); body.delete("1.0", "end")
        if item:
            body.insert("end", item["name"] + "\n", ("r_" + item["rarity"].lower(), "center"))
            sub = item["base"] if item["base"] and item["base"] != item["name"] else ""
            sub = (sub + "  ·  " if sub else "") + item["slot"]
            body.insert("end", sub + "\n", ("dim", "center"))
            if note:
                body.insert("end", note + "\n", ("gold", "center"))
            body.insert("end", "◆\n", ("gold", "center"))
        for i, l in enumerate(lines):
            if l.startswith(ROW):
                _, label, now, new, chg, rtag = l.split("\t")
                if rtag == "head":
                    body.insert("end", f"Stat\t{now}\t{new}\t{chg}\n", ("table", "thead"))
                else:
                    body.insert("end", label + "\t", ("table",))
                    body.insert("end", f"{now}\t{new}\t", ("table", "dim"))
                    body.insert("end", chg + "\n", ("table", rtag) if rtag else ("table",))
                continue
            if l.endswith(":") and not l.startswith(("+", "-", " ")):
                body.insert("end", l + "\n", ("gold",))
                continue
            if l.startswith(("Points:", "(")):
                body.insert("end", l + "\n", ("dim",))
                continue
            tag = verdict_tag(l)
            if l.startswith("vs Ring"):                   # one section per worn ring
                body.insert("end", l + "\n", (tag, "sect"))
                continue
            if "Ask Mordecai" in l and item:                # layer 3: a clickable link to the Mordecai tab
                pre, _, rest = l.partition("Ask Mordecai")
                link = f"mlink{i}"
                if l.startswith(("+ ", "- ")):            # a "Not scored" line: ask Mordecai to rate it
                    q = rate_question(item, l[2:].split("  (")[0])
                else:
                    q = mordecai_question(item, rest.lstrip(": ").strip())
                body.insert("end", pre, (tag,) if tag else ())
                body.insert("end", "Ask Mordecai", ("mlink", link))
                body.insert("end", rest + "\n", (tag,) if tag else ())
                body.tag_bind(link, "<Button-1>", lambda e, raw=item["raw"], q=q: ask_mordecai_click(raw, q))
                continue
            if i == 0 and tag in ("good", "mid", "bad"):
                head, _, detail = l.partition("  ")
                glyph = G.get({"good": "upgrade", "mid": "sidegrade", "bad": "downgrade"}[tag])
                if glyph:
                    body.image_create("end", image=glyph, padx=4)
                body.insert("end", head + "\n", (tag, "big"))
                if detail.strip():
                    body.insert("end", detail.strip() + "\n", (tag,))
                continue
            body.insert("end", l + "\n", (tag,) if tag else ())
        body.config(state="disabled")

    def refresh_status():
        act = state["act"]; target = res_target(state)
        where_lbl.config(text=("Maps" if act > 6 else f"Act {act}") + f"   ·   target {target}%")
        res = current_res(state)
        for e in ELEMENTS:
            f, l = badges[e]
            if res is None:
                l.config(text=f"{e[:5]} –"); f.config(bg=C_EDGE); continue
            low = e != "Chaos" and res[e] < target
            l.config(text=f"{e[:5]} {fmt(res[e])}%")
            f.config(bg=C_BAD if low else C_EDGE)
        if res is None:
            next_lbl.config(text="Enter your resistances below and press Set")
        elif act <= 6:
            nxt = ", ".join(f"{e[:5]} {fmt(res[e] - PENALTY_PER_ACT)}%" for e in ("Fire", "Cold", "Lightning"))
            next_lbl.config(text=f"after this act: {nxt}")
        else:
            next_lbl.config(text="")
        saved = sorted(state["equipped"])
        saved_lbl.config(text="Saved: " + (", ".join(saved) if saved else "nothing yet — Ctrl+C an item you wear, then Ctrl+X"))

    def refresh_side():
        side.config(state="normal"); side.delete("1.0", "end"); side_raw.clear()
        for text, tag in best_set_lines(state):
            side.insert("end", text + "\n", (tag,) if tag else ())
        side.insert("end", "\nRecent checks", ("head",))
        side.insert("end", "   click: view · right-click: remove\n", ("dim",))
        for text, tag, raw in history_lines(state):
            start = side.index("end-1c")
            side.insert("end", text + "\n", (tag,) if tag else ())
            if raw:
                side_raw[int(float(start))] = raw
        side.config(state="disabled")

    # ---------- paper doll
    icon_imgs = {}
    wanted, done_q, asked = queue.Queue(), queue.Queue(), set()

    def icon_worker():
        while True:
            a = wanted.get()
            done_q.put((a, download_icon(a)))
    threading.Thread(target=icon_worker, daemon=True).start()

    def get_icon(art_png, box_w, box_h):
        key = (art_png, box_w, box_h)
        if key in icon_imgs:
            return icon_imgs[key]
        path = icon_file(art_png)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            try:
                img = tk.PhotoImage(file=path)
                f = max(1, -(-img.width() // box_w), -(-img.height() // box_h))
                img = img.subsample(f) if f > 1 else img
            except Exception:
                img = None
            icon_imgs[key] = img
            return img
        if art_png not in asked:
            asked.add(art_png); wanted.put(art_png)
        return None

    doll_items = {}
    OX, OY = 12, 10

    def draw_doll():
        doll.delete("all"); doll_items.clear()
        sel, equipped, base, target = best_set(state)
        ncharm = belt_charm_slots(state)
        layout = dict(DOLL)
        if ncharm:
            cx = 5 - (ncharm * 1.05 - 0.05) / 2            # centered under the belt
            for i in range(ncharm):
                layout[f"Charm {i + 1}"] = (cx + i * 1.05, 6.65, 1, 1)
                equipped[f"Charm {i + 1}"] = parse_item(state["equipped"][f"Charm {i + 1}"]) \
                    if state["equipped"].get(f"Charm {i + 1}") else None
        for slot, (x, y, w, h) in layout.items():
            x0, y0 = OX + x * CELL, OY + y * CELL
            x1, y1 = x0 + w * CELL, y0 + h * CELL
            it = equipped.get(slot)
            better = sel.get(slot) is not None and (it is None or sel[slot]["id"] != it["id"])
            if better:                                    # soft green glow
                doll.create_rectangle(x0 - 3, y0 - 3, x1 + 3, y1 + 3, outline="#2f5a27", width=3)
            doll.create_rectangle(x0, y0, x1, y1, fill=C_INSET,
                                  outline=C_GOOD if better else (C_EDGE_HI if it else C_EDGE), width=2 if better else 1)
            doll.create_rectangle(x0 + 2, y0 + 2, x1 - 2, y1 - 2, outline="#1c1712")
            doll_items[slot] = (x0, y0, x1, y1, it, sel.get(slot) if better else None)
            if not it:
                short = {"Amulet": "Amu", "Ring 1": "Ring", "Ring 2": "Ring",
                         "Charm 1": "Charm", "Charm 2": "Charm", "Charm 3": "Charm"}.get(slot, slot.replace(" ", "\n")) if w == 1 else slot.replace(" ", "\n")
                doll.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=short, fill="#4a4234",
                                 font=(serif, (7 if slot.startswith("Charm") else 8) + TS_DOLL), justify="center")
                continue
            a = art_for(it)
            img = get_icon(a[0], int(w * CELL) - 8, int(h * CELL) - 8) if a else None
            if img:
                doll.create_image((x0 + x1) / 2, (y0 + y1) / 2, image=img)
            else:
                doll.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=it["name"],
                                 fill=RARITY_COLOR.get(it["rarity"].lower(), C_TEXT),
                                 font=(serif, 8 + TS_DOLL), width=w * CELL - 6, justify="center")

    def poll_icons():
        changed = False
        while not done_q.empty():
            done_q.get(); changed = True
        if changed:
            draw_doll()
        root.after(300, poll_icons)

    tip = {"win": None, "slot": None}

    def hide_tip(_=None):
        if tip["win"]:
            tip["win"].destroy()
        tip["win"], tip["slot"] = None, None

    def slot_at(x, y):
        for slot, (x0, y0, x1, y1, it, better) in doll_items.items():
            if x0 <= x <= x1 and y0 <= y <= y1:
                return slot
        return None

    def on_doll_move(e):
        slot = slot_at(e.x, e.y)
        if slot == tip["slot"]:
            return
        hide_tip()
        if not slot:
            return
        x0, y0, x1, y1, it, better = doll_items[slot]
        if not it:
            return
        w = tk.Toplevel(root); w.overrideredirect(True); w.attributes("-topmost", True)
        w.configure(bg=RARITY_COLOR.get(it["rarity"].lower(), C_EDGE))
        inner = tk.Frame(w, bg=C_INSET); inner.pack(padx=1, pady=1)
        col = RARITY_COLOR.get(it["rarity"].lower(), C_TEXT)
        tk.Label(inner, text=it["name"], bg="#1a140d", fg=col, font=F_HEAD, padx=14, pady=4).pack(fill="x")
        if it["base"] and it["base"] != it["name"]:
            tk.Label(inner, text=it["base"], bg="#1a140d", fg=col, font=F_SMALL).pack(fill="x")
        lines = []
        if slot == PROF["weapon"]:
            lines.append((f"{'Bow' if PROF['weapon'] == 'Bow' else 'Weapon'} score {fmt(weapon_score(it))}", C_DIM))
        lines += [(m, "#8888ff") for m in it["mods"]]
        for txt, fg in lines:
            tk.Label(inner, text=txt, bg=C_INSET, fg=fg, font=F_BODY, padx=14).pack(fill="x")
        if better:
            tk.Frame(inner, bg=C_EDGE, height=1).pack(fill="x", padx=10, pady=4)
            tk.Label(inner, text=f"Better: {better['name']}  (click to compare)", bg=C_INSET, fg=C_GOOD,
                     font=F_SMALL, padx=14).pack(fill="x", pady=(0, 6))
        else:
            tk.Label(inner, text="", bg=C_INSET, font=(serif, 3)).pack()
        w.geometry(f"+{doll.winfo_rootx() + int(x1) + 10}+{doll.winfo_rooty() + int(y0)}")
        tip["win"], tip["slot"] = w, slot

    def on_doll_click(e):
        slot = slot_at(e.x, e.y)
        if not slot:
            return
        x0, y0, x1, y1, it, better = doll_items[slot]
        if better:
            last["item"] = better
            show(evaluate(better, state), better, "best pick from your recent checks")
        elif it:
            last["item"] = it
            show(["Currently equipped."] + ["  " + m for m in it["mods"]] + unique_item_lines(it), it)
        else:
            show([f"{slot} is empty.", "Ctrl+C the item you wear there, then Ctrl+X."])

    doll.bind("<Motion>", on_doll_move)
    doll.bind("<Leave>", hide_tip)
    doll.bind("<Button-1>", on_doll_click)

    def on_doll_right_click(e):
        slot = slot_at(e.x, e.y)
        if not slot:
            return
        hide_tip()
        menu = tk.Menu(root, tearoff=0, bg=C_PANEL, fg=C_TEXT, activebackground="#2a2116",
                       activeforeground=C_HEAD, font=F_SMALL)
        if state["equipped"].get(slot):
            menu.add_command(label="Unequip", command=lambda: unequip(slot))
        if menu.index("end") is not None:
            menu.tk_popup(e.x_root, e.y_root)

    def unequip(slot):
        if not state["equipped"].get(slot):
            return
        it = parse_item(state["equipped"].pop(slot))
        last["item"] = it
        save_state(state); hide_tip(); refresh_all()
        show([f"- Removed {it['name']} from {slot}.", "Press Ctrl+X to put it back."], it)

    doll.bind("<Button-3>", on_doll_right_click)

    def refresh_all():
        refresh_status(); refresh_side(); draw_doll()

    # ---------- trade site search (trade.py; network on a worker thread, results via ui_q)
    trade_state = {"busy": False}

    def trade_msg(text, tag="dim"):
        fg = {"good": C_GOOD, "mid": C_MID, "bad": C_BAD}.get(tag, C_DIM)
        for lbl in (craft_trade_lbl,):
            lbl.config(text=text, fg=fg)
            if not lbl.winfo_ismapped():
                lbl.pack(side="left", fill="x", expand=True, padx=(8, 0))

    def trade_find(kind, arg, ilvl=None):
        import trade
        if trade_state["busy"]:
            trade_msg("Already searching the trade site...", "mid"); return
        wait = trade.wait_needed()
        if wait > 0:
            trade_msg(str(trade.RateLimited(wait)), "mid"); return
        trade_state["busy"] = True
        trade_msg("Working out what to search for...")
        snap = json.loads(json.dumps(state))          # the worker reads a copy, never the live state

        def work():
            try:
                import craft
                craft.init(sys.modules[__name__])
                if kind == "base":
                    res = trade.find_base(sys.modules[__name__], craft, arg, ilvl, APP_DIR)
                else:
                    res = trade.find_upgrade(sys.modules[__name__], craft, snap, arg, APP_DIR)
            except Exception as ex:                   # keep the app alive whatever happens
                res = {"error": f"Trade search failed: {ex}"}
            ui_q.put(lambda: trade_done(res))
        threading.Thread(target=work, daemon=True).start()

    def trade_done(res):
        import webbrowser
        trade_state["busy"] = False
        if res.get("error"):
            trade_msg(((res["preview"] + "\n") if res.get("preview") else "") + res["error"],
                      "mid" if res.get("limited") else "bad")
            return
        r = res["result"]
        found = f"{r['total']} listing{'s' if r['total'] != 1 else ''} found" if r["total"] else "Nothing listed right now"
        extra = ("\n" + res["note"]) if res.get("note") else ""
        trade_msg(f"{res['preview']}\n{found}; opening the trade site in your browser.{extra}",
                  "good" if r["total"] else "mid")
        try:
            webbrowser.open(r["url"])
        except Exception:
            trade_msg(f"{res['preview']}\nOpen this link: {r['url']}", "mid")

    def craft_base_offer(res):
        import trade
        import craft
        hint = trade.base_hint(res, craft_state.get("item") or {}, craft, BUILD)
        craft_state["hint"] = hint
        if hint:
            craft_trade_btn.config(text=f"Find a base on trade: {hint[0]}, item level {hint[1]}+")
            if craft_trade_lbl.winfo_ismapped():
                craft_trade_btn.pack(side="left", before=craft_trade_lbl)
            else:
                craft_trade_btn.pack(side="left")
        else:
            craft_trade_btn.pack_forget()

    craft_trade_btn = button(craft_trade, "Find a base on trade",
                             lambda: craft_state["hint"] and trade_find("base", craft_state["hint"][0], craft_state["hint"][1]),
                             padx=0)
    craft_trade_btn.pack_forget()

    # ---------- actions
    def on_side_click(event):
        raw = side_raw.get(int(float(side.index(f"@{event.x},{event.y}"))))
        if raw:
            it = parse_item(raw); last["item"] = it
            show(evaluate(it, state), it)
    side.bind("<Button-1>", on_side_click)

    def remove_raw(raw):
        it = parse_item(raw)
        if history_remove(state, raw):
            save_state(state); refresh_side(); draw_doll()
            show([f"- Removed from history: {it['name'] if it else 'item'}"])
        else:
            show(["That item isn't in your recent checks."])

    def on_side_right_click(event):
        raw = side_raw.get(int(float(side.index(f"@{event.x},{event.y}"))))
        if raw:
            remove_raw(raw)
    side.bind("<Button-3>", on_side_right_click)

    def remove_current():
        if last["item"]:
            remove_raw(last["item"]["raw"])
        else:
            show(["Click an item in Recent checks first."])

    def apply_settings():
        try:
            new_act = int(act_var.get())
            res = {e: float(res_vars[e].get() or 0) for e in ELEMENTS}
        except ValueError:
            show(["- Act and resistances must be numbers."]); return
        new_act = clamp_act(new_act)
        act_var.set(str(new_act))
        set_panel(state, res, new_act)
        save_state(state); refresh_all()
        show(["+ Saved. Totals now update as you save new gear."])

    def act_done():
        if state["act"] >= MAX_ACT:
            show(["Already in maps: the full -60% resistance penalty is applied."]); return
        state["act"] = clamp_act(state["act"] + 1)
        act_var.set(str(state["act"]))
        save_state(state); refresh_all()
        show([f"Act finished: now {'maps' if state['act'] > 6 else 'Act ' + str(state['act'])}.",
              "- Elemental resistances -10% applied."])

    def equip(which=None):
        it = last["item"]
        if not it:
            show(["Copy an item first (hover it in game, Ctrl+C)."]); return
        if not is_build_gear(it):
            show([f"- Not saving that: {not_gear_reason(it['class'])}"], it); return
        slot = charm_slot_for(it, state, which) if it["slot"] == "Charm" else equip_slot_for(it, state, which)
        before = {k: state["equipped"].get(k) for k in (slot, PROF["offhand"])}
        state["equipped"][slot] = it["raw"]
        if blocks_offhand(it):
            state["equipped"].pop(PROF["offhand"], None)
        undo["before"] = before
        save_state(state); refresh_all()
        show([f"+ Saved as equipped: {slot}"], it)
        set_status(f"Equipped {it['name']} in {slot}", can_undo=True)

    def undo_equip():
        before = undo.get("before")
        if not before:
            return
        for k, raw in before.items():
            if raw:
                state["equipped"][k] = raw
            else:
                state["equipped"].pop(k, None)
        undo["before"] = None
        save_state(state); refresh_all()
        set_status("Undone: your previous gear is back.", can_undo=False)
        show(["Undone: your previous gear is back."])

    def clear_all():
        from tkinter import messagebox
        if not messagebox.askyesno("Clear all", "Remove ALL saved gear, recent checks and resistance numbers?\n"
                                   "This can't be undone.", parent=root):
            return
        state["equipped"] = {}; state["history"] = []; state["panel"] = None
        for e in ELEMENTS:
            res_vars[e].set("")
        last["item"] = None
        save_state(state); refresh_all()
        show(["Everything cleared.",
              "Save what you're wearing again (Ctrl+C each piece, then Ctrl+X),",
              "then enter your resistances at the bottom and press Set."])

    def clear_history():
        state["history"] = []
        save_state(state); refresh_side(); draw_doll()
        show(["History cleared."])

    # ---------- Path of Building import
    tk.Label(row_pob, text="PoB link or code", bg=C_BG, fg=C_GOLD, font=F_SMALL).pack(side="left")
    pob_var = tk.StringVar(value=(state.get("pob") or {}).get("link", ""))
    pob_entry = tk.Entry(row_pob, textvariable=pob_var, bg=C_INSET, fg=C_TEXT, insertbackground=C_TEXT,
                         relief="flat", highlightthickness=1, highlightbackground=C_EDGE, highlightcolor=C_EDGE_HI,
                         font=F_SMALL)
    pob_busy = {"on": False}

    def pob_import(link=None):
        import pob_import as pobi
        from tkinter import messagebox
        link = (link or pob_var.get()).strip()
        if pob_busy["on"]:
            return
        if not link:
            show(["Paste your Path of Building link (pobb.in, poe.ninja, Maxroll...) or export code first."]); return
        pob_busy["on"] = True
        show(["Importing from Path of Building..."])

        def work():
            try:
                res = ("ok", pobi.import_build(link, APP_DIR, PROF["weapon"], PROF["offhand"]))
            except pobi.ImportError_ as e:
                res = ("err", str(e))
            except Exception as e:
                res = ("err", f"Import failed: {e}")
            ui_q.put(lambda: done(res))

        def done(res):
            pob_busy["on"] = False
            kind, b = res
            if kind == "err":
                show([f"- {b}"]); return
            info = b["info"]
            who = " ".join(x for x in (info.get("ascendancy") or info.get("class"), f"level {info['level']}" if info.get("level") else "") if x)
            n = len(b["items"])
            res_txt = ("  ".join(f"{e} {fmt(b['res'][e])}%" for e in ELEMENTS) if b.get("res") else "no resistance numbers")
            act_txt = "maps (Endgame)" if b["act"] > 6 else f"Act {b['act']}"
            if not messagebox.askyesno(
                    "Import from Path of Building",
                    f"{who}\n\n{n} equipped items\nResistances: {res_txt}\nResistance penalty: {act_txt}\n\n"
                    "This replaces your saved gear and resistance numbers. Continue?", parent=root):
                show(["Import cancelled. Nothing changed."]); return
            saved, skipped = apply_pob_import(state, b, link)
            save_state(state)
            act_var.set(str(state["act"]))
            cur = current_res(state)
            if cur:
                for e in ELEMENTS:
                    res_vars[e].set(fmt(cur[e]))
            refresh_all()
            lines = [f"+ Imported {who} from Path of Building.",
                     f"+ Saved {len(saved)} items: {', '.join(saved)}"]
            if b.get("res"):
                lines.append(f"+ Resistances: {res_txt}")
            lines.append(f"+ Act set to {act_txt} from PoB's 'Elemental Resistance penalty' setting.")
            if b["act"] > 6:
                lines.append("  Still in the campaign? Set the penalty for your act in PoB's Configuration tab"
                             " and import again, or type your act and resistances below and press Set.")
            for sk in skipped:
                lines.append(f"- Skipped {sk}")
            if re.search(r"https?://|\.(in|gg|ninja|tw|com|co|codes)/", link):
                lines.append("Change your build in PoB, then press Re-import to refresh from the same link.")
            else:
                lines.append("Tip: paste a share link (pobb.in, poe.ninja...) instead of a code to use Re-import.")
            show(lines)

        import threading
        threading.Thread(target=work, daemon=True).start()

    def pob_reimport():
        link = (state.get("pob") or {}).get("link")
        if not link:
            show(["Nothing imported yet: paste a PoB link and press Import."]); return
        pob_var.set(link)
        pob_import(link)

    pob_entry.bind("<Return>", lambda e: pob_import())
    button(row_pob, "Re-import", pob_reimport, side="right", padx=(3, 0))
    button(row_pob, "Import", pob_import, side="right", padx=(3, 0))
    pob_entry.pack(side="left", fill="x", expand=True, padx=(6, 3))

    button(row_res, "Set", apply_settings, padx=(10, 3))
    button(row_res, "Act done", act_done)
    button(row_btn, "Save as equipped (Ctrl+X)", equip, padx=(0, 3))
    button(row_btn, "Ring 1", lambda: equip("Ring 1"))
    button(row_btn, "Ring 2", lambda: equip("Ring 2"))
    button(row_btn2, "Remove from history", remove_current, padx=(0, 3))
    button(row_btn2, "Clear history", clear_history)
    button(row_btn2, "Clear all", clear_all, side="right", padx=0)

    # ---------- background loops
    def poll_clipboard():
        try:
            clip = root.clipboard_get()
        except Exception:
            clip = None
        if clip and clip != last["clip"]:
            last["clip"] = clip
            it = parse_item(clip)
            if it and tab["now"] == "craft":
                last["item"] = it
                craft_run(it)
            elif it and tab["now"] == "mordecai":
                last["item"] = it                          # Mordecai asks about it when told to
                if is_build_gear(it):                      # still listed in Recent checks
                    history_add(state, it["raw"]); save_state(state)
                    refresh_side(); draw_doll()
                if mordecai_tab:
                    mordecai_tab.item_copied(it)
            elif it and not is_build_gear(it):
                last["item"] = it
                show(evaluate(it, state), it)              # "Not gear this build uses": not saved
            elif it:
                last["item"] = it
                history_add(state, it["raw"]); save_state(state)
                show(evaluate(it, state), it)
                refresh_side(); draw_doll()
        root.after(300, poll_clipboard)

    def game_focused():
        return foreground_is_game()

    hot = {"down": False}

    def poll_hotkey():
        if sys.platform == "win32":
            import ctypes
            gks = ctypes.windll.user32.GetAsyncKeyState
            pressed = bool((gks(0x11) & 0x8000) and not (gks(0x10) & 0x8000) and (gks(0x58) & 0x8000))  # Ctrl+X
            if pressed and not hot["down"] and game_focused():
                equip()
            hot["down"] = pressed
        root.after(50, poll_hotkey)

    def on_close():
        state["geometry"] = root.geometry(); state["ui_version"] = UI_VERSION
        save_state(state); root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    if updater:   # Update button + silent startup check (updater.py)
        try:
            updater.attach_gui(root, tabbar, button, on_close, {"bg": C_BG, "good": C_GOOD, "gold": C_GOLD,
                               "head": C_HEAD, "dim": C_DIM, "edge": C_EDGE, "edge_hi": C_EDGE_HI})
        except Exception:
            pass

    def change_build():               # "Change build...": pick, set the save aside if asked, restart
        import build_picker
        from tkinter import messagebox
        res = build_picker.pick(APP_DIR, current=BUILD, parent=root, text_size=TS - TEXT_SIZE_DEFAULT,
                                text_color=state.get("text_color"))
        if not res or res["build"] == BUILD:
            return
        switch_to_build(res["build"], res["set_aside"])

    def switch_to_build(new_build, set_aside):
        """Point Gear Scout at another build (the picker, or Mordecai's "Use it" card) and restart."""
        import build_picker
        from tkinter import messagebox
        state["geometry"] = root.geometry(); state["ui_version"] = UI_VERSION
        save_state(state)
        try:
            build_picker.switch_build(APP_DIR, BUILD, new_build, set_aside=set_aside)
        except Exception as e:
            messagebox.showerror("Gear Scout", f"Couldn't switch builds ({e}). Nothing was changed.", parent=root)
            return
        try:
            build_picker.restart(APP_DIR)
        except Exception:
            messagebox.showinfo("Gear Scout", "Build changed. Start Gear Scout again to use it.", parent=root)
        root.destroy()                # not on_close: that would save this build's gear over the new save

    def link(text, cmd, tip=None):    # small dim text link in the tab bar, right side
        l = tk.Label(tabbar, text=text, bg=C_BG, fg=C_DIM, font=F_SMALL, cursor="hand2")
        l.pack(side="right", padx=(0, 8))
        l.bind("<Button-1>", lambda e: cmd())
        l.bind("<Enter>", lambda e: (l.config(fg=C_HEAD), set_status(tip) if tip else None))
        l.bind("<Leave>", lambda e: l.config(fg=C_DIM))
        return l

    def toggle_on_top():
        state["on_top"] = not state.get("on_top", False)
        root.attributes("-topmost", state["on_top"])
        on_top_lbl.config(text=on_top_text())
        save_state(state)
        set_status("Gear Scout stays above other windows." if state["on_top"]
                   else "Gear Scout now behaves like a normal window; other windows can cover it.")

    def on_top_text():
        return ("\u25a3 Stay on top" if state.get("on_top", False) else "\u25a1 Stay on top")

    def text_size(step):              # fonts are set at start, so a size change restarts the window
        new = max(TEXT_SIZE_MIN, min(TEXT_SIZE_MAX, TS + step))
        if new == TS:
            set_status("That's the " + ("largest" if step > 0 else "smallest") + " text size.")
            return
        state["text_size"] = new
        restart_window()

    def restart_window():
        state["geometry"] = root.geometry(); state["ui_version"] = UI_VERSION
        save_state(state)
        try:
            import updater as _u
            _u.restart_app(APP_DIR)
        except Exception:
            from tkinter import messagebox
            messagebox.showinfo("Gear Scout", "Saved. Start Gear Scout again to see it.", parent=root)
        root.destroy()

    def pick_text_color():            # colors are set at start, so a change reopens the window
        from tkinter import colorchooser
        _, chosen = colorchooser.askcolor(color=C_TEXT, title="Gear Scout text color", parent=root)
        if not chosen or chosen.lower() == C_TEXT:
            return
        state["text_color"] = chosen.lower()
        restart_window()

    def reset_text_color():
        if not state.get("text_color"):
            set_status("Text is already the default color.")
            return
        state.pop("text_color", None)
        restart_window()

    color_lbl = link("Text color", pick_text_color, "Pick the text color (right-click resets it). Gear Scout reopens with it.")
    color_lbl.bind("<Button-3>", lambda e: reset_text_color())
    link("A+", lambda: text_size(+1), "Bigger text (Gear Scout reopens at the new size).")
    link("A\u2212", lambda: text_size(-1), "Smaller text (Gear Scout reopens at the new size).")
    on_top_lbl = link(on_top_text(), toggle_on_top, "Keep Gear Scout above other windows, or let them cover it.")
    chg = tk.Label(tabbar, text="Change build\u2026", bg=C_BG, fg=C_DIM, font=F_SMALL, cursor="hand2")
    chg.pack(side="right", padx=(0, 8))
    chg.bind("<Button-1>", lambda e: change_build())
    chg.bind("<Enter>", lambda e: chg.config(fg=C_HEAD, font=F_SMALL + ("underline",)))
    chg.bind("<Leave>", lambda e: chg.config(fg=C_DIM, font=F_SMALL))
    root.bind("<Configure>", relayout)
    root.update_idletasks(); relayout()
    refresh_all()
    show(["Hover an item in game and press Ctrl+C.",
          "First, save what you're wearing: Ctrl+C each piece, then Ctrl+X.",
          "Then enter your act and resistances at the bottom and press Set."])
    if LOAD_WARNINGS:
        show(["- " + w for w in LOAD_WARNINGS] + ["", "Hover an item in game and press Ctrl+C."])
    poll_clipboard(); poll_hotkey(); poll_icons(); poll_ui()
    root.mainloop()


if __name__ == "__main__":
    run_gui()
