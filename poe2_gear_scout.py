"""PoE2 Gear Scout - plain-text upgrade checker for a Lightning Arrow Deadeye.

How it works
- In game, hover an item and press Ctrl+C. The game copies the item text.
- This window reads the clipboard and says UPGRADE / SIDEGRADE / NOT AN UPGRADE, and why,
  compared with the gear you saved.
- To save an item as equipped: Ctrl+C it, then press Ctrl+V in the game (or click "Save as equipped").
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

# Which build this copy scores for. profile.json next to the script: {"build": "deadeye"} or {"build": "lich"}
def _load_profile():
    try:
        with open(os.path.join(APP_DIR, "profile.json"), encoding="utf-8") as f:
            return json.load(f).get("build", "deadeye")
    except Exception:
        return "deadeye"

BUILD = _load_profile()
APP_VERSION = 10
PROFILES = {
    "deadeye": {"title": "Lightning Arrow Deadeye", "weapon": "Bow", "offhand": "Quiver",
                "es_weight": 0.0, "dead": ["critical", "leech"]},
    "lich": {"title": "ED Contagion Lich", "weapon": "Weapon", "offhand": "Off hand", "elem": "chaos",
             "offhand_type": "focus", "es_weight": 0.7, "dead": ["to attacks", "attack speed", "accuracy", "projectile",
                                        "critical", "leech", "physical damage"]},
    "arc": {"title": "Arc Sorceress", "weapon": "Weapon", "offhand": "Off hand", "elem": "lightning",
            "offhand_type": "focus", "es_weight": 0.7, "dead": ["to attacks", "attack speed", "accuracy", "projectile",
                                       "leech", "physical damage", "chaos spell", "chaos damage",
                                       "minion"]},
}

PROF = PROFILES.get(BUILD, PROFILES["deadeye"])
CASTER = BUILD in ("lich", "arc")
ELEM = PROF.get("elem", "")

ELEMENTS = ["Fire", "Cold", "Lightning", "Chaos"]
CAMPAIGN_TARGET = 30      # minimum elemental resistance to keep during the campaign
MAPS_TARGET = 75          # resistance cap in maps
PENALTY_PER_ACT = 10      # 1.0: -10% elemental per finished act, -60% after Act 6
UPGRADE_PCT = 10          # bow must be this % better to count as an upgrade

DEAD_STAT_WORDS = PROF["dead"]

SLOT_BY_CLASS = {
    "bows": "Bow", "crossbows": "Crossbow", "quivers": "Quiver",
    "helmets": "Helmet", "body armours": "Body Armour", "gloves": "Gloves",
    "boots": "Boots", "belts": "Belt", "rings": "Ring", "amulets": "Amulet",
    "shields": "Off hand", "foci": "Off hand", "charms": "Charm",
}
if CASTER:
    SLOT_BY_CLASS.update({"wands": "Weapon", "staves": "Weapon", "sceptres": "Off hand",
                          "bows": "Unusable", "crossbows": "Unusable", "quivers": "Unusable",
                          "quarterstaves": "Unusable", "spears": "Unusable", "maces": "Unusable",
                          "one hand maces": "Unusable", "two hand maces": "Unusable"})

# Lich and Arc guides hold a focus in the off hand (energy shield + spell mods). A sceptre's
# Spirit only feeds the early minion/aura setup (DEADRABB1T drops the sceptre for a focus in
# early Act 2), so for these builds a sceptre is the wrong item type and its Spirit isn't scored.
WRONG_OFFHAND_NOTE = (f"Wrong item type: {PROF['title']} uses a focus in the off hand (energy shield + spell "
                      f"mods). A sceptre's Spirit isn't scored; it's only a stopgap until your first focus.")


def is_wrong_offhand(item):
    """True for a sceptre when this build wants a focus in the off hand."""
    return bool(item and PROF.get("offhand_type") == "focus" and item.get("class", "").lower() == "sceptres")


RANGE_RE = re.compile(r"\((-?[\d.]+)-(-?[\d.]+)\)")
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


# ----------------------------------------------------------------- parsing

def clean_line(line):
    line = RANGE_RE.sub("", line)                       # 49(40-49)% -> 49%
    line = re.sub(r"\s*\((implicit|rune|enchant|crafted|fractured|desecrated|augmented|cold|fire|lightning|chaos)\)\s*$", "", line, flags=re.I)
    return line.strip()


def parse_item(text):
    """Return a dict for a copied PoE2 item, or None if it isn't one."""
    if not text or not text.lstrip().startswith("Item Class:"):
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

    skip_words = ("Requires", "Item Level", "Sockets", "Quality", "Stack Size", "Level:")
    for sec in sections[1:]:
        for raw in sec:
            l = raw.strip()
            if not l or l.startswith("{"):
                continue
            if l in ("Corrupted",):
                item["corrupted"] = True
                continue
            if l.startswith(("Note:", "Unidentified", "Place into", "Right click", "Can be")):
                continue
            if ":" in l:
                key, val = l.split(":", 1)
                if not key.startswith(skip_words):
                    item["props"][key.strip()] = clean_line(val.strip())
                continue
            item["mods"].append(clean_line(l))
    item["slot"] = SLOT_BY_CLASS.get(item["class"].lower(), item["class"] or "Unknown")
    item["stats"] = stats_from_mods(item["mods"])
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


PAIR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)")
UNUM_RE = re.compile(r"\d+(?:\.\d+)?")


def avg_range(s):
    m = PAIR_RE.search(s or "")
    if m:
        return (float(m.group(1)) + float(m.group(2))) / 2
    nums = UNUM_RE.findall(s or "")
    return float(nums[0]) if nums else 0.0


ALLY_PREFIX = ("allies in your presence", "minions ")   # mods that don't apply to you


def stats_from_mods(mods):
    """Turn mod lines into numbers. Every line is kept under a generic key too."""
    st = {"life": 0.0, "res": {e: 0.0 for e in ELEMENTS}, "move": 0.0,
          "flat_attack": 0.0, "attack_speed": 0.0, "proj_levels": 0.0,
          "spell_levels": 0.0, "chaos_levels": 0.0, "spell_dmg": 0.0, "chaos_dmg": 0.0,
          "cast_speed": 0.0, "extra_chaos": 0.0, "es": 0.0, "spirit": 0.0,
          "dead": [], "generic": {}}
    for m in mods:
        low = m.lower()
        key = UNUM_RE.sub("#", m).lstrip("+").replace(" +#", " #")
        nums = [float(x) for x in UNUM_RE.findall(m)]
        if nums:
            val = (nums[0] + nums[1]) / 2 if key.lower().startswith("adds # to #") and len(nums) >= 2 else nums[0]
            st["generic"][key] = st["generic"].get(key, 0.0) + val
        if low.startswith(ALLY_PREFIX):   # sceptre mods that buff allies/minions, not you
            if any(w in low for w in DEAD_STAT_WORDS):
                st["dead"].append(m)
            continue
        mm = re.search(r"([+-]?\d+) to maximum life", low)
        if mm:
            st["life"] += float(mm.group(1))
        mm = re.search(r"([+-]?\d+)% to (.*?) resistances?", low)
        if mm:
            v = float(mm.group(1)); what = mm.group(2)
            if "all elemental" in what:
                for e in ("Fire", "Cold", "Lightning"):
                    st["res"][e] += v
            else:
                for e in ELEMENTS:
                    if e.lower() in what:
                        st["res"][e] += v
        mm = re.search(r"(\d+)% increased movement speed", low)
        if mm:
            st["move"] += float(mm.group(1))
        if low.startswith("adds") and "to attacks" in low and len(nums) >= 2:
            st["flat_attack"] += (nums[0] + nums[1]) / 2
        mm = re.search(r"^(\d+)% increased attack speed$", low)
        if mm:
            st["attack_speed"] += float(mm.group(1))
        mm = re.search(r"\+?(\d+) to level of all projectile skills", low)
        if mm:
            st["proj_levels"] += float(mm.group(1))
        mm = re.search(r"\+?(\d+) to level of all attack skills", low)
        if mm:
            st["attack_levels"] = st.get("attack_levels", 0) + float(mm.group(1))
        mm = re.search(r"(\d+)% increased maximum life", low)
        if mm:
            st["life"] += float(mm.group(1)) * LIFE_PCT_PTS
        mm = re.search(r"\+?(\d+) to level of all (chaos )?spell skills", low)
        if mm:
            if mm.group(2):
                st["chaos_levels"] += float(mm.group(1))
            else:
                st["spell_levels"] += float(mm.group(1))
        mm = re.search(r"(\d+)% more spell damage", low)
        if mm:
            st["spell_more"] = st.get("spell_more", 0) + float(mm.group(1))
        mm = re.search(r"(\d+)% increased spell damage", low)
        if mm:
            st["spell_dmg"] += float(mm.group(1))
        mm = re.search(r"(\d+)% increased chaos damage", low)
        if mm:
            st["chaos_dmg"] += float(mm.group(1))
        mm = re.search(r"\+?(\d+) to level of all lightning spell skills", low)
        if mm:
            st["lightning_levels"] = st.get("lightning_levels", 0) + float(mm.group(1))
        mm = re.search(r"(\d+)% increased lightning damage", low)
        if mm:
            st["lightning_dmg"] = st.get("lightning_dmg", 0) + float(mm.group(1))
        mm = re.search(r"gain (\d+)% of damage as extra (lightning|elemental) damage", low)
        if mm:
            st["extra_lightning"] = st.get("extra_lightning", 0) + float(mm.group(1))
        mm = re.search(r"gain (\d+)% of damage as extra (fire|cold|physical) damage", low)
        if mm:
            st["extra_other"] = st.get("extra_other", 0) + float(mm.group(1))
        mm = re.search(r"adds (\d+) to (\d+) lightning damage to spells", low)
        if mm:
            st["spell_flat_lightning"] = st.get("spell_flat_lightning", 0) + (float(mm.group(1)) + float(mm.group(2))) / 2
        mm = re.search(r"(\d+)% increased critical (?:hit|strike) chance for spells", low)
        if mm:
            st["spell_crit"] = st.get("spell_crit", 0) + float(mm.group(1))
        mm = re.search(r"\+(\d+) to maximum mana", low)
        if mm:
            st["mana"] = st.get("mana", 0) + float(mm.group(1))
        mm = re.search(r"(\d+)% increased cast speed", low)
        if mm:
            st["cast_speed"] += float(mm.group(1))
        mm = re.search(r"gain (\d+)% of damage as extra chaos damage", low)
        if mm:
            st["extra_chaos"] += float(mm.group(1))
        mm = re.search(r"\+(\d+) to spirit", low)
        if mm:
            st["spirit"] += float(mm.group(1))
        mm = re.search(r"\+(\d+) to maximum energy shield", low)
        if mm:
            st["es"] += float(mm.group(1))
        # attack damage (Deadeye)
        mm = re.search(r"(\d+)% increased elemental damage with attacks", low)
        if mm:
            st["ele_attack"] = st.get("ele_attack", 0) + float(mm.group(1))
        else:
            mm = re.search(r"(\d+)% increased elemental damage", low)
            if mm:
                st["ele_dmg"] = st.get("ele_dmg", 0) + float(mm.group(1))
        mm = re.search(r"(\d+)% increased projectile damage", low)
        if mm:
            st["proj_dmg"] = st.get("proj_dmg", 0) + float(mm.group(1))
        # Lich (desecrated) projectile mods: far = most Lightning Arrow hits, close range = some
        mm = re.search(r"projectiles deal (\d+)% increased damage with hits against enemies (further|within)", low)
        if mm:
            st["proj_dmg"] = st.get("proj_dmg", 0) + float(mm.group(1)) * (0.7 if mm.group(2) == "further" else 0.3)
        mm = re.search(r"penetrates (\d+)% elemental resistances", low)
        if mm:
            st["ele_pen"] = st.get("ele_pen", 0) + float(mm.group(1))
        mm = re.search(r"(\d+)% increased attack damage", low)
        if mm:
            st["attack_dmg"] = st.get("attack_dmg", 0) + float(mm.group(1))
        # defences and utility
        mm = re.search(r"^\+?(\d+) to armour$", low)
        if mm:
            st["armour"] = st.get("armour", 0) + float(mm.group(1))
        mm = re.search(r"^\+?(\d+) to evasion rating$", low)
        if mm:
            st["evasion"] = st.get("evasion", 0) + float(mm.group(1))
        mm = re.search(r"\+(\d+) to all attributes", low)
        if mm:
            for a in ("str", "dex", "int"):
                st[a] = st.get(a, 0) + float(mm.group(1))
        else:
            mm = re.search(r"\+(\d+) to (strength|dexterity|intelligence)(?: and (strength|dexterity|intelligence))?", low)
            if mm:
                for g_ in (mm.group(2), mm.group(3)):
                    if g_:
                        st[g_[:3]] = st.get(g_[:3], 0) + float(mm.group(1))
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


# Caster damage model (approximate, 1.0):
#  - each + gem level  ~ 18% MORE damage (multiplies everything else)
#  - % increased damage adds to what you already have from the tree, so it's diluted.
#    We assume ~100% increased from passives already.
#  - cast speed and "gain % as extra" are close to multipliers.
LEVEL_MORE = 0.18
BASE_INC = 100.0


def _sum_stats(stats_list):
    tot = {}
    for st in stats_list:
        for k, v in st.items():
            if isinstance(v, (int, float)):
                tot[k] = tot.get(k, 0) + v
    return tot


def caster_mult(*stats_list):
    """Damage multiplier from the given gear stats (1.0 = nothing)."""
    st = _sum_stats([x["stats"] if "stats" in x else x for x in stats_list if x])
    g = st.get
    if ELEM == "lightning":
        levels = g("lightning_levels", 0) + g("spell_levels", 0)
        inc = g("spell_dmg", 0) + g("lightning_dmg", 0)
        extra = g("extra_lightning", 0) + g("extra_other", 0)
        flat = g("spell_flat_lightning", 0)
        misc = 1 + g("spell_crit", 0) * 0.002 + g("mana", 0) * 0.0005
    else:
        levels = g("chaos_levels", 0) + g("spell_levels", 0)
        inc = g("spell_dmg", 0) + g("chaos_dmg", 0)
        extra = g("extra_chaos", 0) + g("extra_other", 0)
        flat, misc = 0, 1
    pen = g("ele_pen", 0) if ELEM == "lightning" else 0
    return ((1 + LEVEL_MORE) ** levels * (1 + inc / (100 + BASE_INC)) * (1 + g("cast_speed", 0) / 100)
            * ((100 - ENEMY_RES + pen) / (100 - ENEMY_RES))
            * (1 + g("spell_more", 0) / 100)
            * (1 + extra / 100) * (1 + flat / 150) * misc)


def caster_score(item_or_stats):
    """% more damage this gear gives on its own (for non-weapon slots and history)."""
    return (caster_mult(item_or_stats) - 1) * 100


def _old_caster_score(item_or_stats):
    st = item_or_stats["stats"] if "stats" in item_or_stats else item_or_stats
    if ELEM == "lightning":
        return ((st.get("lightning_levels", 0) + st["spell_levels"]) * 25 + st["spell_dmg"]
                + st.get("lightning_dmg", 0) + st["cast_speed"] * 1.5 + st.get("extra_lightning", 0) * 2
                + st.get("spell_flat_lightning", 0) * 1.0 + st.get("spell_crit", 0) * 0.3
                + st.get("mana", 0) * 0.1)
    return ((st["chaos_levels"] + st["spell_levels"]) * 25 + st["spell_dmg"] + st["chaos_dmg"]
            + st["cast_speed"] * 1.5 + st["extra_chaos"] * 2)


def weapon_score(item):
    return bow_score(item) if BUILD == "deadeye" else caster_mult(item) * 100


def dmg_bonus(st):
    """Damage stats that matter on non-weapon slots for this build."""
    if CASTER:
        return caster_score(st) * 1.5 + st.get("spirit", 0) * 0.2
    return st["flat_attack"] + st["attack_speed"] + st["proj_levels"] * 10


def is_two_handed(item):
    return item and item["class"].lower() in ("staves", "bows", "crossbows")


# ----------------------------------------------------------------- state

def default_state():
    return {"equipped": {}, "act": 1, "panel": None, "history": []}


def load_state(path=SAVE_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
        base = default_state(); base.update(s)
        eq = base["equipped"]
        if CASTER and eq.get("Weapon") and parse_item(eq["Weapon"])["class"].lower() == "sceptres":
            if not eq.get("Off hand"):
                eq["Off hand"] = eq["Weapon"]
            del eq["Weapon"]          # older version put sceptres in the weapon slot
        return base
    except Exception:
        return default_state()


def save_state(state, path=SAVE_FILE):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def gear_res_sum(state):
    tot = {e: 0.0 for e in ELEMENTS}
    for raw in state["equipped"].values():
        it = parse_item(raw)
        if it:
            for e in ELEMENTS:
                tot[e] += it["stats"]["res"][e]
    return tot


def set_panel(state, res, act):
    """Store character-panel resistances; remember gear sum and act at that moment."""
    state["panel"] = {"res": {e: float(res[e]) for e in ELEMENTS},
                      "gear": gear_res_sum(state), "act": int(act)}
    state["act"] = int(act)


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
        state["act"] = build["act"]
    info = build.get("info", {})
    state["pob"] = {"link": link, "imported": time.strftime("%Y-%m-%d %H:%M"),
                    "ascendancy": info.get("ascendancy") or info.get("class", ""), "level": info.get("level", "")}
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
        out.append("Save your belt first (Ctrl+C it, then Ctrl+V) so I know how many charm slots you have.")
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

def defense_score(st, res_now, target, slot_res_old=None):
    """Life + resistances. Resistance counts fully up to the target, a quarter above it."""
    score = st["life"] + st.get("es", 0.0) * PROF["es_weight"]
    for e in ELEMENTS:
        add = st["res"][e]
        if res_now is None or e == "Chaos":
            score += add if e != "Chaos" else add * 0.5
            continue
        base = res_now[e] - (slot_res_old or {}).get(e, 0.0)   # resistance without this slot
        useful = max(0.0, min(base + add, target) - min(base, target))
        score += useful + (add - useful) * 0.25
    return score


def fmt(n):
    return f"{n:.0f}" if abs(n - round(n)) < 0.05 else f"{n:.1f}"


# ----------------------------------------------------------------- value model
# Every stat is turned into "points" on one scale so damage, life and resistances can be
# weighed against each other.  1 point ~ 1 maximum life.
LIFE_PCT_PTS = 15.0      # 1% increased maximum life ~ 15 life (assumes ~1500 life)
DMG_PTS = 3.0            # per 1% more total damage  (10% more damage ~ 29 points ~ 29 life)
W_ES = PROF["es_weight"]
W_ARMOUR = 0.02          # 100 armour ~ 2 life
W_EVASION = 0.03 if BUILD == "deadeye" else 0.02
W_MOVE = 3.0             # per 1% movement speed (boots)
W_SPIRIT = 0.2 if CASTER else 0.1
W_MANA = 0.05
W_ATTR = 0.3             # attributes mostly matter for gem/gear requirements
W_CHARM_SLOT = 15.0
RES_UNDER = 5.0          # per 1% resistance up to the target (being under target hurts)
RES_OVER = 0.5           # per 1% above the target, up to 75% (it gets eaten by later acts)
RES_CHAOS = 1.0
RES_CAP = 75.0
UP_PTS = 12.0            # +12 points or more = UPGRADE, -12 or less = NOT AN UPGRADE
PROJ_LEVEL_MORE = 0.15   # each + projectile skill level ~15% more damage


def attack_damage(items):
    """Deadeye: average hit x attacks per second, from the whole set of gear."""
    bow = next((i for i in items if i and i["slot"] == "Bow"), None)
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
    flat = inc = speed = levels = extra = 0.0
    for it in items:
        if not it:
            continue
        st = it["stats"]
        levels += st["proj_levels"] + st.get("attack_levels", 0)
        extra += st.get("extra_lightning", 0) + st.get("extra_other", 0) + st["extra_chaos"]
        inc += (st.get("ele_attack", 0) + st.get("ele_dmg", 0) + st.get("lightning_dmg", 0)
                + st.get("proj_dmg", 0) + st.get("attack_dmg", 0))
        if it is not bow:                       # the bow's own adds/speed are already in its numbers
            flat += st["flat_attack"]
            speed += st["attack_speed"]
    return ((hit + flat) * aps * (1 + speed / 100) * (1 + inc / (100 + BASE_INC))
            * (1 + PROJ_LEVEL_MORE) ** levels * (1 + extra / 100) * pen_mult(items))


ENEMY_RES = 30.0         # typical enemy elemental resistance used for penetration


def pen_mult(items):
    pen = sum(i["stats"].get("ele_pen", 0) for i in items if i)
    return (100 - ENEMY_RES + pen) / (100 - ENEMY_RES) if pen else 1.0


def build_damage(items):
    return attack_damage(items) if BUILD == "deadeye" else caster_mult(*items)


def res_points(res, target):
    v = 0.0
    for e in ("Fire", "Cold", "Lightning"):
        r = res[e]
        v += RES_UNDER * min(r, target) + RES_OVER * max(0.0, min(r, RES_CAP) - target)
    v += RES_CHAOS * min(res["Chaos"], RES_CAP)
    return v


def set_profile(sel, base_res):
    """All the numbers for a full set (slot -> parsed item or None)."""
    items = [i for i in sel.values() if i]
    g = lambda k: sum(i["stats"].get(k, 0) for i in items)
    res = {e: (base_res[e] if base_res else 0.0) + sum(i["stats"]["res"][e] for i in items) for e in ELEMENTS}
    boots = sel.get("Boots")
    belt = sel.get("Belt")
    return {"dmg": build_damage(items), "life": g("life"), "es": g("es"), "armour": g("armour"),
            "evasion": g("evasion"), "move": boots["stats"]["move"] if boots else 0.0,
            "spirit": g("spirit"), "mana": g("mana"), "str": g("str"), "dex": g("dex"), "int": g("int"),
            "charm": charm_slots_of(belt) if belt else 0, "res": res}


def profile_points(pr, target):
    """Points for everything except damage (damage is compared as a ratio)."""
    return {"life": pr["life"], "es": pr["es"] * W_ES, "armour": pr["armour"] * W_ARMOUR,
            "evasion": pr["evasion"] * W_EVASION, "move": pr["move"] * W_MOVE,
            "spirit": pr["spirit"] * W_SPIRIT, "mana": pr["mana"] * W_MANA,
            "attr": (pr["str"] + pr["dex"] + pr["int"]) * W_ATTR,
            "charm": pr["charm"] * W_CHARM_SLOT, "res": res_points(pr["res"], target)}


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
    if CASTER and s == PROF["weapon"] and is_two_handed(item):
        t[PROF["offhand"]] = None                       # a staff uses both hands
    if CASTER and s == PROF["offhand"] and is_two_handed(cur.get(PROF["weapon"])):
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
                             ("evasion", "Evasion", ""), ("move", "Move speed", "%"), ("spirit", "Spirit", ""),
                             ("mana", "Mana", ""), ("str", "Strength", ""), ("dex", "Dexterity", ""),
                             ("int", "Intelligence", ""), ("charm", "Charm slots", "")):
        d = b[key] - a[key]
        if abs(d) > 0.01:
            rows.append(_row(label, fmt(a[key]) + unit, fmt(b[key]) + unit, sign(d) + unit, tag(d)))
    for e in ELEMENTS:
        d = b["res"][e] - a["res"][e]
        if abs(d) > 0.01:
            lab = f"{e} res" + ("" if res_known else " (gear)")
            rows.append(_row(lab, fmt(a["res"][e]) + "%", fmt(b["res"][e]) + "%", sign(d) + "%", tag(d)))
    return rows


def points_breakdown(parts):
    names = {"dmg": "damage", "life": "life", "es": "ES", "armour": "armour", "evasion": "evasion",
             "move": "move speed", "spirit": "spirit", "mana": "mana", "attr": "attributes",
             "charm": "charm slots", "res": "resistances"}
    bits = [f"{names[k]} {'+' if v > 0 else ''}{fmt(v)}" for k, v in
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


def _mod_changes(item, old, slot):
    """The individual mod changes behind the numbers (new item vs the one it replaces)."""
    out = []
    old_g = old["stats"]["generic"] if old else {}
    new_g = item["stats"]["generic"]
    shown = re.compile(r"maximum life|resistance|movement speed|maximum energy shield|to spirit|charm slot|"
                       r"^# to armour$|^# to evasion rating$|maximum mana|to strength|to dexterity|"
                       r"to intelligence|all attributes", re.I)
    detail, unscored = [], []
    scored_dmg = re.compile(r"level of all|increased (spell|chaos|lightning|elemental|projectile|attack) damage|"
                            r"cast speed|attack speed|damage to (attacks|spells)|as extra|critical hit chance for spells|"
                            r"^adds # to #", re.I)
    for k in sorted(set(old_g) | set(new_g)):
        if shown.search(k):
            continue
        a_, b_ = old_g.get(k, 0.0), new_g.get(k, 0.0)
        if abs(b_ - a_) < 0.01:
            continue
        sign = "+" if b_ > a_ else "-"
        text = k.replace("# to #", f"avg {fmt(abs(b_ - a_))}") if "# to #" in k else k.replace("#", fmt(abs(b_ - a_)), 1)
        if any(w in k.lower() for w in DEAD_STAT_WORDS):
            unscored.append(f"{sign} {text}  (useless for this build)")
        elif k.lower().startswith(ALLY_PREFIX):
            unscored.append(f"{sign} {text}  (buffs allies or minions, not you)")
        elif scored_dmg.search(k) or (slot == PROF["weapon"] and re.search(r"physical damage|accuracy", k, re.I)):
            detail.append(f"{sign} {text}")
        else:
            unscored.append(f"{sign} {text}  (not scored)")
    if detail:
        out.append("Damage changes:")
        out += detail
    if unscored:
        out.append("Other changes:")
        out += unscored
    return out


VERDICT_RANK = {"UPGRADE": 2, "SIDEGRADE": 1, "NOT AN UPGRADE": 0}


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
    for label in ("Ring 1", "Ring 2"):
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
    if pick["old"] is None:
        out.append(f"{pick['word']} (Ring: goes in empty {pick['slot']})  {sign(pick['pts'])} points")
        out.append(f"  {pick['slot']} is empty in the app. Ctrl+V saves it there.")
        if len(empties) == 2:
            out.append("  Wearing rings already? Ctrl+C each one, then Ctrl+V (Ring 1 / Ring 2 buttons).")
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
            out.append(f"  Ctrl+V would replace {pick['slot']}.")
        else:
            out.append(f"NOT AN UPGRADE (Ring: keep both)  {sign(pick['pts'])} points")
            out.append(f"  Worse than both rings. Ctrl+V would replace {pick['slot']}.")
    for tr in trials:
        out.append("")
        out.append(f"vs {tr['slot']} ({name(tr)}): {tr['word']}  {sign(tr['pts'])} points")
        if tr["word"] == "SIDEGRADE" and tr["warn"] and tr["pts"] >= UP_PTS:
            out.append("  (would be an upgrade if you fix the problem below elsewhere)")
        out += ["- " + w for w in tr["warn"]]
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
    if slot == "Crossbow" and BUILD == "deadeye":
        return ["NOT AN UPGRADE (Crossbow)", "- Lightning Arrow needs a bow."]
    if slot == "Unusable":
        return [f"NOT AN UPGRADE ({item['class']})", f"- {PROF['title']} can't use this weapon type."]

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
        out.append(f"  {eq_slot} is empty in the app: Ctrl+C what you wear there, then Ctrl+V")
    if CASTER and is_two_handed(item):
        out.append("  (a staff replaces both your weapon and off hand)")
    if is_wrong_offhand(old) and not is_wrong_offhand(item):
        out.append("  (replaces your sceptre: this build wants a focus in the off hand)")
    if CASTER and slot == PROF["offhand"] and is_two_handed(cur.get(PROF["weapon"])):
        out.append("  (you're using a staff; this needs a one-hand weapon with it)")
    out += ["- " + w for w in warn]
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
    """Remember a copied item (newest first, no duplicates)."""
    h = [r for r in state.setdefault("history", []) if r != raw]
    h.insert(0, raw)
    state["history"] = h[:HISTORY_MAX]


def history_remove(state, raw):
    """Forget one item from the history (does not touch equipped gear)."""
    before = len(state.get("history", []))
    state["history"] = [r for r in state.get("history", []) if r != raw]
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
            life += it["stats"]["life"]
            for e in ELEMENTS:
                res[e] += it["stats"]["res"][e]
    return life, res


def set_value(sel_items, base, target):
    life, res = set_totals(sel_items, base)
    v = life
    for e in ("Fire", "Cold", "Lightning"):
        v += min(res[e], target) + max(0.0, res[e] - target) * 0.25
        if res[e] < target:
            v -= (target - res[e]) * 5.0          # being under the target is heavily penalised
    v += res["Chaos"] * 0.5
    for slot, it in sel_items.items():
        if it and slot != PROF["weapon"]:
            st = it["stats"]
            v += (st["flat_attack"] + st["attack_speed"] + st["proj_levels"] * 10) * 0.5
    return v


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
        if not it or it["slot"] in ("Crossbow",):
            continue
        for s in _slots_of(it):
            if s in cands and all(c["raw"] != raw for c in cands[s]):
                cands[s].append(it)

    sel = {s: equipped.get(s) for s in SET_SLOTS}
    W, O = PROF["weapon"], PROF["offhand"]

    def legal(t):
        return not (CASTER and is_two_handed(t.get(W)) and t.get(O))

    # Rings are picked as a pair (see best_ring_pair), never one slot at a time, so the same
    # ring can't fill both slots and a ring you already wear stays in its own slot.
    ring_pool = [it for it in (equipped.get("Ring 1"), equipped.get("Ring 2")) if it]
    worn_raw = {it["raw"] for it in ring_pool}
    for raw in state.get("history", []):
        it = parse_item(raw)
        if it and it["slot"] == "Ring" and raw not in worn_raw and all(c["raw"] != raw for c in ring_pool):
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
                if CASTER and s == W and is_two_handed(it):
                    trial[O] = None
                if not legal(trial):
                    continue
                v = set_points(trial, base, target)
                if v > best_v + 0.01:
                    best_it, best_v = it, v
            if best_it is not sel[s]:
                sel[s] = best_it; changed = True
                if CASTER and s == W and is_two_handed(best_it):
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
        if old and new["raw"] == old["raw"]:
            out.append((f"{s}: keep current", "dim"))
            if is_wrong_offhand(old):
                out.append(("    a sceptre: swap it for a focus as soon as you find one", "mid"))
            continue
        bits = []
        if s == PROF["weapon"]:
            ob = weapon_score(old) if old else 0
            nb = weapon_score(new)
            bits.append(f"{'bow' if BUILD == 'deadeye' else 'weapon'} score {fmt(ob)} -> {fmt(nb)}")
        else:
            os_ = old["stats"] if old else stats_from_mods([])
            d = new["stats"]["life"] - os_["life"]
            if d:
                bits.append(f"{'+' if d > 0 else ''}{fmt(d)} life")
            d = new["stats"].get("es", 0) - os_.get("es", 0)
            if PROF["es_weight"] and d:
                bits.append(f"{'+' if d > 0 else ''}{fmt(d)} ES")
            for e in ELEMENTS:
                d = new["stats"]["res"][e] - os_["res"][e]
                if d:
                    bits.append(f"{'+' if d > 0 else ''}{fmt(d)}% {e.lower()}")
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
    if PROF["es_weight"]:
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
    chosen = {it["raw"] for it in sel.values() if it}
    worn = {r for r in state["equipped"].values()}
    ring_ctx = ring_context(state)
    groups = {}
    for raw in state.get("history", []):
        it = parse_item(raw)
        if it:
            groups.setdefault(it["slot"], []).append(it)
    out = []
    order = [PROF["weapon"], PROF["offhand"], "Helmet", "Body Armour", "Gloves", "Boots", "Belt", "Amulet", "Ring"]
    for slot in order + sorted(k for k in groups if k not in order):
        items = groups.get(slot)
        if not items:
            continue
        out.append((f"{slot} ({len(items)})", "head", None))
        for it in items:
            mark = "WEARING " if it["raw"] in worn else ("BEST    " if it["raw"] in chosen else "        ")
            extra = (f"  score {fmt(weapon_score(it))}" if slot == PROF["weapon"]
                     else f"  {charm_info(it)['trigger'][:28]}" if slot == "Charm"
                     else ring_note(it, state, ring_ctx) if slot == "Ring" and it["raw"] not in worn
                     else f"  life {fmt(it['stats']['life'])}")
            tag = "dim" if it["raw"] in worn else "good" if it["raw"] in chosen else "dim"
            if slot == "Crossbow":
                tag = "bad"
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


# ----------------------------------------------------------------- window

UI_VERSION = 4

# Palette borrowed from the game's panels
C_BG = "#0b0907"; C_PANEL = "#15110c"; C_INSET = "#0e0c09"; C_EDGE = "#4b3d27"; C_EDGE_HI = "#8a7148"
C_GOLD = "#c8aa6e"; C_TEXT = "#c9c3b5"; C_DIM = "#7d7666"; C_GOOD = "#6fcf5f"; C_MID = "#e0b54a"; C_BAD = "#e0574f"
C_HEAD = "#d9bf8c"
RES_COLOR = {"Fire": "#d9573a", "Cold": "#4f8fd8", "Lightning": "#e6c642", "Chaos": "#b05fd0"}


def run_gui():
    import tkinter as tk
    import tkinter.font as tkfont
    import queue, threading

    state = load_state()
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
    G = {k: _img(f"glyphs/{k}.png") for k in ("upgrade", "sidegrade", "downgrade", "gear", "craft", "update")}
    root._art = {"icons": _icons, "glyphs": G}       # keep references alive
    try:
        import updater
    except Exception:
        updater = None
    root.title(f"PoE2 Gear Scout v{updater.local_version() if updater else APP_VERSION}  ·  {PROF['title']}")
    root.attributes("-topmost", True)
    root.configure(bg=C_BG)
    root.minsize(420, 420)
    geo = state.get("geometry") if state.get("ui_version") == UI_VERSION else None
    root.geometry(geo or "960x900+40+40")

    fams = set(tkfont.families())
    serif = next((f for f in ("Fontin SmallCaps", "Fontin", "Palatino Linotype", "Book Antiqua", "Georgia", "DejaVu Serif") if f in fams), "TkDefaultFont")
    mono = next((f for f in ("Consolas", "DejaVu Sans Mono") if f in fams), "TkFixedFont")
    F_TITLE = (serif, 13, "bold"); F_HEAD = (serif, 11, "bold"); F_BODY = (serif, 10); F_SMALL = (serif, 9)
    F_NUM = (mono, 10, "bold")

    # ---------- helpers
    def panel(parent, title=None):
        outer = tk.Frame(parent, bg=C_EDGE, padx=1, pady=1)
        inner = tk.Frame(outer, bg=C_PANEL)
        inner.pack(fill="both", expand=True)
        if title:
            bar = tk.Frame(inner, bg=C_PANEL)
            bar.pack(fill="x", padx=8, pady=(6, 0))
            tk.Label(bar, text=title.upper(), bg=C_PANEL, fg=C_GOLD, font=(serif, 9, "bold")).pack(side="left")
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
    craft_state = {"busy": False, "pending": None}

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
        craft_show([(it["name"], "head"), ("Working out the odds...", "dim")])

        def work():
            try:
                import craft
                craft.init(sys.modules[__name__])
                res = craft.analyse(it, state)
            except Exception as ex:                      # keep the app alive on odd items
                res = [(it["name"], "head"), (f"Couldn't analyse this item: {ex}", "bad")]
            root.after(0, lambda: craft_done(res))
        threading.Thread(target=work, daemon=True).start()

    def craft_done(res):
        craft_show(res)
        craft_state["busy"] = False
        if craft_state["pending"]:
            nxt, craft_state["pending"] = craft_state["pending"], None
            craft_run(nxt)

    craft_show([("Crafting advisor", "head"),
                ("Copy an item with Ctrl+Alt+C to see what to craft next, the odds of it helping "
                 "or hurting, and when to stop.", None)])

    def switch(to):
        tab["now"] = to
        for name, b in tab_btns.items():
            on = name == to
            b.config(bg="#2a2116" if on else "#1d1710", fg=C_HEAD if on else C_GOLD,
                     highlightbackground=C_EDGE_HI if on else C_EDGE)
        if to == "craft":
            main.pack_forget(); bottom.pack_forget()
            craft_frame.pack(fill="both", expand=True, padx=10, pady=(0, 10))
            if last.get("item"):
                craft_run(last["item"])
        else:
            craft_frame.pack_forget()
            bottom.pack(side="bottom", fill="x", padx=10, pady=(4, 10))
            main.pack(fill="both", expand=True, padx=10)

    tab_btns = {"gear": button(tabbar, " Gear", lambda: switch("gear"), img=G["gear"]),
                "craft": button(tabbar, " Crafting", lambda: switch("craft"), img=G["craft"])}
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
            main.columnconfigure(0, weight=1); main.columnconfigure(1, weight=1); main.rowconfigure(1, weight=1)
        else:
            dp_outer.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
            vp_outer.grid(row=1, column=0, sticky="nsew", pady=(0, 8))
            hp_outer.grid(row=2, column=0, sticky="nsew")
            main.columnconfigure(0, weight=1); main.rowconfigure(1, weight=1); main.rowconfigure(2, weight=1)
    side = text_widget(hp, cursor="arrow", wrap="none", height=8, width=30)
    side.config(font=F_SMALL)
    side.pack(fill="both", expand=True, padx=8, pady=8)

    # ---------- bottom bar
    row_pob = tk.Frame(bottom, bg=C_BG); row_pob.pack(fill="x", pady=(0, 6))
    row_res = tk.Frame(bottom, bg=C_BG); row_res.pack(fill="x")
    row_btn = tk.Frame(bottom, bg=C_BG); row_btn.pack(fill="x", pady=(6, 0))
    row_btn2 = tk.Frame(bottom, bg=C_BG); row_btn2.pack(fill="x", pady=(6, 0))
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
        saved_lbl.config(text="Saved: " + (", ".join(saved) if saved else "nothing yet — Ctrl+C an item you wear, then Ctrl+V"))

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
            cx = 5 - (ncharm * 1.05 - 0.05) / 2            # centred under the belt
            for i in range(ncharm):
                layout[f"Charm {i + 1}"] = (cx + i * 1.05, 6.65, 1, 1)
                equipped[f"Charm {i + 1}"] = parse_item(state["equipped"][f"Charm {i + 1}"]) \
                    if state["equipped"].get(f"Charm {i + 1}") else None
        for slot, (x, y, w, h) in layout.items():
            x0, y0 = OX + x * CELL, OY + y * CELL
            x1, y1 = x0 + w * CELL, y0 + h * CELL
            it = equipped.get(slot)
            better = sel.get(slot) is not None and (it is None or sel[slot]["raw"] != it["raw"])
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
                                 font=(serif, 7 if slot.startswith("Charm") else 8), justify="center")
                continue
            a = art_for(it)
            img = get_icon(a[0], int(w * CELL) - 8, int(h * CELL) - 8) if a else None
            if img:
                doll.create_image((x0 + x1) / 2, (y0 + y1) / 2, image=img)
            else:
                doll.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=it["name"],
                                 fill=RARITY_COLOR.get(it["rarity"].lower(), C_TEXT),
                                 font=(serif, 8), width=w * CELL - 6, justify="center")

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
            lines.append((f"{'Bow' if BUILD == 'deadeye' else 'Weapon'} score {fmt(weapon_score(it))}", C_DIM))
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
            show(["Currently equipped."] + ["  " + m for m in it["mods"]], it)
        else:
            show([f"{slot} is empty.", "Ctrl+C the item you wear there, then Ctrl+V."])

    doll.bind("<Motion>", on_doll_move)
    doll.bind("<Leave>", hide_tip)
    doll.bind("<Button-1>", on_doll_click)

    def on_doll_right_click(e):
        slot = slot_at(e.x, e.y)
        if not slot or not state["equipped"].get(slot):
            return
        it = parse_item(state["equipped"].pop(slot))
        last["item"] = it
        save_state(state); hide_tip(); refresh_all()
        show([f"- Removed {it['name']} from {slot}.", "Press Ctrl+V to put it back."], it)

    doll.bind("<Button-3>", on_doll_right_click)

    def refresh_all():
        refresh_status(); refresh_side(); draw_doll()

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
        set_panel(state, res, new_act)
        save_state(state); refresh_all()
        show(["+ Saved. Totals now update as you save new gear."])

    def act_done():
        state["act"] = state["act"] + 1
        act_var.set(str(state["act"]))
        save_state(state); refresh_all()
        show([f"Act finished: now {'maps' if state['act'] > 6 else 'Act ' + str(state['act'])}.",
              "- Elemental resistances -10% applied."])

    def equip(which=None):
        it = last["item"]
        if not it:
            show(["Copy an item first (hover it in game, Ctrl+C)."]); return
        if it["slot"] in ("Crossbow", "Unusable"):
            show(["- Not saving that: this build can't use it."]); return
        slot = charm_slot_for(it, state, which) if it["slot"] == "Charm" else equip_slot_for(it, state, which)
        state["equipped"][slot] = it["raw"]
        if CASTER and is_two_handed(it):
            state["equipped"].pop("Off hand", None)
        save_state(state); refresh_all()
        show([f"+ Saved as equipped: {slot}"], it)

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
              "Save what you're wearing again (Ctrl+C each piece, then Ctrl+V),",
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
            root.after(0, lambda: done(res))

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
    button(row_btn, "Save as equipped (Ctrl+V)", equip, padx=(0, 3))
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
            elif it:
                last["item"] = it
                history_add(state, it["raw"]); save_state(state)
                show(evaluate(it, state), it)
                refresh_side(); draw_doll()
        root.after(300, poll_clipboard)

    def game_focused():
        import ctypes
        u = ctypes.windll.user32
        h = u.GetForegroundWindow()
        n = u.GetWindowTextLengthW(h)
        buf = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, buf, n + 1)
        return "path of exile" in buf.value.lower()

    hot = {"down": False}

    def poll_hotkey():
        if sys.platform == "win32":
            import ctypes
            gks = ctypes.windll.user32.GetAsyncKeyState
            pressed = bool((gks(0x11) & 0x8000) and not (gks(0x10) & 0x8000) and (gks(0x56) & 0x8000))  # Ctrl+V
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
    root.bind("<Configure>", relayout)
    root.update_idletasks(); relayout()
    refresh_all()
    show(["Hover an item in game and press Ctrl+C.",
          "First, save what you're wearing: Ctrl+C each piece, then Ctrl+V.",
          "Then enter your act and resistances at the bottom and press Set."])
    poll_clipboard(); poll_hotkey(); poll_icons()
    root.mainloop()


if __name__ == "__main__":
    run_gui()
