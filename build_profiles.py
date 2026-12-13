"""Build profiles: what Gear Scout scores for. Only Python's standard library is used.

Three builds ship with the app (BUILTINS below). Players can add their own, made by Mordecai or with
the "New build..." form in the build picker; those live in custom_builds/<id>.json next to the app.
custom_builds/ is the player's own folder: never shipped, never replaced by an update, never committed.

Profile file (schema 1), every field checked by validate():

    {"id": "custom-<slug>",             lowercase letters, digits and dashes after "custom-"
     "title": "Boneshatter Warbringer", 3-60 characters, shown in the app
     "class": "Warrior",                the PoE2 class (1-30 letters/spaces)
     "ascendancy": "Warbringer" | null,
     "archetype": "attack_ranged" | "attack_melee" | "spell" | "dot" | "minion" | "aura",
     "element": "physical" | "fire" | "cold" | "lightning" | "chaos" | "elemental",
     "defense": "life_evasion" | "life_armour" | "life_hybrid" | "es" | "es_hybrid",
     "weapons": {"main": [item classes, 1-6], "offhand": [item classes, 0-6]},
     "main_skill": "Boneshatter",       1-60 characters
     "key_stats": ["totem"],            optional: extra words worth a little when a line has them
     "dead": ["minion"],                optional: words of stats that do nothing for the build
     "source": {"kind": "mordecai" | "guide" | "manual", "url": "https://..." | null},
     "created": "YYYY-MM-DD",
     "schema": 1}

Item classes are the game's "Item Class:" names in lower case (see MAIN_CLASSES / OFFHAND_CLASSES);
singular forms and "quarterstaffs" are accepted and normalized.

knobs(profile) turns a profile into the numbers and switches the scoring engine reads (weights,
which damage model, which stat keys feed it). The built-in profiles produce exactly the values the
engine used before profiles existed (tests/test_golden.py).
"""
import json
import os
import re
import time

SCHEMA_VERSION = 1
CUSTOM_DIR = "custom_builds"
CUSTOM_PREFIX = "custom-"

ARCHETYPES = ("attack_ranged", "attack_melee", "spell", "dot", "minion", "aura")
ELEMENTS = ("physical", "fire", "cold", "lightning", "chaos", "elemental")
DEFENSES = ("life_evasion", "life_armour", "life_hybrid", "es", "es_hybrid")
SOURCE_KINDS = ("mordecai", "guide", "manual")
ARCHETYPE_LABEL = {"attack_ranged": "Ranged attack", "attack_melee": "Melee attack", "spell": "Spell (hits)",
                   "dot": "Damage over time", "minion": "Minions", "aura": "Auras / support"}
ELEMENT_LABEL = {e: e.capitalize() for e in ELEMENTS}
DEFENSE_LABEL = {"life_evasion": "Life + evasion", "life_armour": "Life + armour", "life_hybrid": "Life + armour/evasion",
                 "es": "Energy shield", "es_hybrid": "Energy shield + life"}

MAIN_CLASSES = ("bows", "crossbows", "wands", "staves", "sceptres", "quarterstaves", "one hand maces",
                "two hand maces", "spears", "talismans", "daggers", "claws", "flails", "one hand swords",
                "two hand swords", "one hand axes", "two hand axes")
OFFHAND_CLASSES = ("quivers", "foci", "shields", "bucklers", "sceptres")
TWO_HANDED = ("staves", "bows", "crossbows", "quarterstaves", "two hand maces", "talismans", "two hand swords",
              "two hand axes")
SINGULAR = {"bows": "bow", "crossbows": "crossbow", "wands": "wand", "staves": "staff", "sceptres": "sceptre",
            "quarterstaves": "quarterstaff", "one hand maces": "one hand mace", "two hand maces": "two hand mace",
            "spears": "spear", "talismans": "talisman", "daggers": "dagger", "claws": "claw", "flails": "flail",
            "one hand swords": "one hand sword", "two hand swords": "two hand sword", "one hand axes": "one hand axe",
            "two hand axes": "two hand axe", "quivers": "quiver", "foci": "focus", "shields": "shield",
            "bucklers": "buckler"}
ALIASES = dict({v: k for k, v in SINGULAR.items()}, quarterstaffs="quarterstaves", focuses="foci",
               staffs="staves", **{"one-hand maces": "one hand maces", "two-hand maces": "two hand maces",
                                   "1h maces": "one hand maces", "2h maces": "two hand maces"})

TITLE_RE = re.compile(r"^[^\x00-\x1f<>]{3,60}$")
CLASS_RE = re.compile(r"^[A-Za-z][A-Za-z ']{0,29}$")
ID_RE = re.compile(r"^custom-[a-z0-9]+(?:-[a-z0-9]+)*$")
WORD_RE = re.compile(r"^[a-z0-9][a-z0-9 %+'-]{1,39}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FIELDS = ("id", "title", "class", "ascendancy", "archetype", "element", "defense", "weapons", "main_skill",
          "key_stats", "dead", "source", "created", "schema")


# ----------------------------------------------------------------- the three shipped builds

BUILTINS = {
    "deadeye": {
        "id": "deadeye", "title": "Lightning Arrow Deadeye", "class": "Ranger", "ascendancy": "Deadeye",
        "archetype": "attack_ranged", "element": "lightning", "defense": "life_evasion",
        "weapons": {"main": ["bows"], "offhand": ["quivers"]}, "main_skill": "Lightning Arrow",
        "key_stats": [], "dead": ["critical", "leech", "spell", "minion"],
        "source": {"kind": "builtin", "url": None}, "created": "2026-12-01", "schema": SCHEMA_VERSION,
        # engine details that only the shipped builds have (they predate profiles)
        "builtin": {"slots": ["Bow", "Quiver"], "uses": "a bow and a quiver",
                    "not_gear_notes": {"crossbows": "Lightning Arrow needs a bow."}},
    },
    "lich": {
        "id": "lich", "title": "ED Contagion Lich", "class": "Witch", "ascendancy": "Lich",
        "archetype": "dot", "element": "chaos", "defense": "es",
        "weapons": {"main": ["wands", "staves"], "offhand": ["foci", "sceptres", "shields"]},
        "main_skill": "Essence Drain + Contagion", "key_stats": [],
        "dead": ["to attacks", "attack speed", "accuracy", "projectile", "critical", "leech", "physical damage"],
        "source": {"kind": "builtin", "url": None}, "created": "2026-12-01", "schema": SCHEMA_VERSION,
        "builtin": {"uses": "a wand (or staff) and a focus", "wrong_offhand": ["sceptres"]},
    },
    "arc": {
        "id": "arc", "title": "Arc Sorceress", "class": "Sorceress", "ascendancy": "Stormweaver",
        "archetype": "spell", "element": "lightning", "defense": "es",
        "weapons": {"main": ["wands", "staves"], "offhand": ["foci", "sceptres", "shields"]},
        "main_skill": "Arc", "key_stats": [],
        "dead": ["to attacks", "attack speed", "accuracy", "projectile", "leech", "physical damage", "chaos spell",
                 "chaos damage", "minion"],
        "source": {"kind": "builtin", "url": None}, "created": "2026-12-01", "schema": SCHEMA_VERSION,
        "builtin": {"uses": "a wand (or staff) and a focus", "wrong_offhand": ["sceptres"], "archmage": True},
    },
}
DEFAULT_BUILD = "deadeye"


# ----------------------------------------------------------------- validation

def slugify(title):
    s = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    return (s[:40].strip("-") or "build")


def norm_class(name):
    s = re.sub(r"\s+", " ", str(name or "").strip().lower())
    return ALIASES.get(s, s)


def _str_list(v, name, errors, max_n, pattern=WORD_RE):
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        errors.append(f"{name} must be a list of short words")
        return []
    out = []
    for x in v:
        w = re.sub(r"\s+", " ", x.strip().lower())
        if not pattern.match(w):
            errors.append(f"{name}: {x!r} isn't a short stat word (2-40 letters/digits)")
        elif w not in out:
            out.append(w)
    if len(out) > max_n:
        errors.append(f"{name}: at most {max_n} words")
    return out[:max_n]


def validate(doc, fill=False, today=None):
    """Check a profile strictly. Returns (clean profile or None, [error strings]).
    fill=True supplies what a proposal may leave out: id (from the title), created, schema, source."""
    errors = []
    if not isinstance(doc, dict):
        return None, ["the profile must be a JSON object"]
    extra = [k for k in doc if k not in FIELDS]
    if extra:
        errors.append("unknown fields: " + ", ".join(sorted(map(str, extra))))
    p = {}
    title = doc.get("title")
    if not isinstance(title, str) or not TITLE_RE.match(title.strip()):
        errors.append("title must be 3-60 characters")
        title = ""
    p["title"] = title.strip()
    bid = doc.get("id")
    if bid is None and fill:
        bid = CUSTOM_PREFIX + slugify(p["title"])
    if not isinstance(bid, str) or not ID_RE.match(bid) or len(bid) > 48:
        errors.append("id must look like custom-<lowercase-words>")
    p["id"] = bid if isinstance(bid, str) else ""
    cls = doc.get("class")
    if not isinstance(cls, str) or not CLASS_RE.match(cls.strip()):
        errors.append("class must be the PoE2 class name, e.g. Warrior")
    p["class"] = cls.strip() if isinstance(cls, str) else ""
    asc = doc.get("ascendancy")
    if asc is not None and (not isinstance(asc, str) or (asc.strip() and not CLASS_RE.match(asc.strip()))):
        errors.append("ascendancy must be a name or null")
    p["ascendancy"] = asc.strip() or None if isinstance(asc, str) else None
    for key, allowed in (("archetype", ARCHETYPES), ("element", ELEMENTS), ("defense", DEFENSES)):
        v = doc.get(key)
        if v not in allowed:
            errors.append(f"{key} must be one of: {', '.join(allowed)}")
        p[key] = v if v in allowed else None
    w = doc.get("weapons")
    main, off = [], []
    if not isinstance(w, dict) or set(w) - {"main", "offhand"}:
        errors.append('weapons must be {"main": [...], "offhand": [...]}')
    else:
        for side, allowed, lst in (("main", MAIN_CLASSES, main), ("offhand", OFFHAND_CLASSES, off)):
            v = w.get(side, [])
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                errors.append(f"weapons.{side} must be a list of item classes")
                continue
            for x in v:
                c = norm_class(x)
                if c not in allowed:
                    errors.append(f"weapons.{side}: {x!r} isn't one of: {', '.join(allowed)}")
                elif c not in lst:
                    lst.append(c)
            if len(lst) > 6:
                errors.append(f"weapons.{side}: at most 6 item classes")
        if not main:
            errors.append("weapons.main needs at least one item class")
        both = set(main) & set(off)
        if both:
            errors.append("an item class can't be both main hand and off hand: " + ", ".join(sorted(both)))
    p["weapons"] = {"main": main, "offhand": off}
    skill = doc.get("main_skill")
    if not isinstance(skill, str) or not (1 <= len(skill.strip()) <= 60):
        errors.append("main_skill must be 1-60 characters")
    p["main_skill"] = skill.strip() if isinstance(skill, str) else ""
    p["key_stats"] = _str_list(doc.get("key_stats"), "key_stats", errors, 8)
    p["dead"] = _str_list(doc.get("dead"), "dead", errors, 12)
    src = doc.get("source")
    if src is None and fill:
        src = {"kind": "mordecai", "url": None}
    if not isinstance(src, dict) or set(src) - {"kind", "url"} or src.get("kind") not in SOURCE_KINDS:
        errors.append(f'source must be {{"kind": one of {", ".join(SOURCE_KINDS)}, "url": link or null}}')
        src = {"kind": "manual", "url": None}
    url = src.get("url")
    if url is not None and (not isinstance(url, str) or not re.match(r"^https?://\S{3,500}$", url)):
        errors.append("source.url must be an http(s) link or null")
        url = None
    p["source"] = {"kind": src.get("kind"), "url": url}
    created = doc.get("created")
    if created is None and fill:
        created = today or time.strftime("%Y-%m-%d")
    if not isinstance(created, str) or not DATE_RE.match(created):
        errors.append("created must be YYYY-MM-DD")
    p["created"] = created if isinstance(created, str) else ""
    schema = doc.get("schema", SCHEMA_VERSION if fill else None)
    if schema != SCHEMA_VERSION or isinstance(schema, bool):
        errors.append(f"schema must be {SCHEMA_VERSION}")
    p["schema"] = SCHEMA_VERSION
    return (None, errors) if errors else (p, [])


# ----------------------------------------------------------------- files

def custom_dir(app_dir):
    """custom_builds/ next to the app (tests point GEAR_SCOUT_CUSTOM_DIR elsewhere)."""
    return os.environ.get("GEAR_SCOUT_CUSTOM_DIR") or os.path.join(app_dir, CUSTOM_DIR)


def is_custom_id(bid):
    return isinstance(bid, str) and bool(ID_RE.match(bid))


def _path(app_dir, bid):
    if not is_custom_id(bid):
        raise ValueError(f"not a custom build id: {bid!r}")
    return os.path.join(custom_dir(app_dir), bid + ".json")


def load_custom(app_dir, bid):
    """The validated custom profile, or None (missing or invalid file)."""
    try:
        with open(_path(app_dir, bid), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    prof, errs = validate(doc)
    if errs or prof["id"] != bid:
        return None
    return prof


def list_custom(app_dir):
    """Every valid custom profile, oldest first, then by title."""
    d = custom_dir(app_dir)
    out = []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    for n in names:
        if n.endswith(".json") and is_custom_id(n[:-5]):
            p = load_custom(app_dir, n[:-5])
            if p:
                out.append(p)
    out.sort(key=lambda p: (p["created"], p["title"].lower()))
    return out


def unique_id(app_dir, bid):
    """bid, or bid-2, bid-3 ... when a different custom build already has that id."""
    if not os.path.exists(_path(app_dir, bid)):
        return bid
    n = 2
    while os.path.exists(_path(app_dir, f"{bid}-{n}")):
        n += 1
    return f"{bid}-{n}"


def save_custom(app_dir, profile):
    """Validate and write custom_builds/<id>.json (atomic). Returns the saved profile."""
    prof, errs = validate(profile)
    if errs:
        raise ValueError("; ".join(errs))
    d = custom_dir(app_dir)
    os.makedirs(d, exist_ok=True)
    path = _path(app_dir, prof["id"])
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(prof, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return prof


def delete_custom(app_dir, bid):
    try:
        os.remove(_path(app_dir, bid))
        return True
    except FileNotFoundError:
        return False


def get(app_dir, bid):
    """The profile for a build id: a built-in, a valid custom build, or None."""
    if bid in BUILTINS:
        return BUILTINS[bid]
    if is_custom_id(bid):
        return load_custom(app_dir, bid)
    return None


def title_of(app_dir, bid):
    p = get(app_dir, bid)
    return p["title"] if p else bid


def describe(p):
    """One line for the picker and for Mordecai."""
    w = p["weapons"]
    hands = " / ".join(SINGULAR.get(c, c) for c in w["main"])
    if w["offhand"]:
        hands += " + " + " / ".join(SINGULAR.get(c, c) for c in w["offhand"])
    return (f"{ARCHETYPE_LABEL[p['archetype']]}, {p['element']}, {DEFENSE_LABEL[p['defense']].lower()}. "
            f"{p['main_skill']} with {hands}.")


def summary(p):
    """What Mordecai's get_character shows about the build Gear Scout scores for."""
    return {"id": p["id"], "title": p["title"], "class": p["class"], "ascendancy": p["ascendancy"],
            "archetype": p["archetype"], "element": p["element"], "defense": p["defense"],
            "weapons": p["weapons"], "main_skill": p["main_skill"], "key_stats": p.get("key_stats", []),
            "dead_stats": p.get("dead", []), "made_by": p["source"]["kind"],
            "guide_url": p["source"].get("url")}


# ----------------------------------------------------------------- the engine's knobs

# Stat words that do nothing for a custom build of each archetype (added to the profile's own "dead").
DEFAULT_DEAD = {
    "attack_ranged": ["spell", "minion", "leech"],
    "attack_melee": ["spell", "minion", "projectile", "leech"],
    "spell": ["to attacks", "attack speed", "accuracy", "minion", "leech"],
    "dot": ["to attacks", "attack speed", "accuracy", "critical", "minion", "leech"],
    "minion": ["to attacks", "accuracy", "projectile", "leech", "spell damage"],
    "aura": ["to attacks", "accuracy", "projectile", "critical", "leech"],
}
CHAR_MANA = {"attack_ranged": 300.0, "attack_melee": 300.0, "dot": 1000.0, "spell": 1500.0, "minion": 600.0,
             "aura": 600.0}
SPIRIT_W = {"attack_ranged": 0.1, "attack_melee": 0.1, "spell": 0.2, "dot": 0.2,
            "minion": 0.6,           # first-pass guess: Spirit = more minions
            "aura": 0.8}             # first-pass guess: Spirit = more auras, the build's whole point
# Words in a condition that zero a line for every build ("... while holding a shield").
COND_ZERO_ALL = ("melee weapon", "cost life", "costs life", "holding a shield", "with a shield", "raised shield",
                 "dual wielding", "unarmed", "blocked", "blocking", "rage", "readied", "ready stance",
                 "buried blades", "grenade", "crossbow", "totem", "broken armour", "armour break")
ELEM_LEVEL_KEY = {"lightning": "lightning_levels", "chaos": "chaos_levels", "fire": "fire_levels",
                  "cold": "cold_levels", "physical": "phys_levels"}
ELEM_DMG_KEY = {"lightning": "lightning_dmg", "chaos": "chaos_dmg", "fire": "fire_dmg", "cold": "cold_dmg",
                "physical": "phys_dmg"}
ELEM_PEN_KEY = {"lightning": "light_pen", "fire": "fire_pen", "cold": "cold_pen", "chaos": "chaos_pen"}
ELEM_AILMENT = {"fire": "ignite", "physical": "bleeding", "chaos": "poison", "cold": "chill", "lightning": "shock"}
WEAPON_DMG_KEY = {"bows": "bow_dmg", "crossbows": "wdmg_crossbows", "one hand maces": "wdmg_maces",
                  "two hand maces": "wdmg_maces", "spears": "wdmg_spears", "quarterstaves": "wdmg_quarterstaves",
                  "daggers": "wdmg_daggers", "claws": "wdmg_claws", "flails": "wdmg_flails",
                  "one hand swords": "wdmg_swords", "two hand swords": "wdmg_swords", "one hand axes": "wdmg_axes",
                  "two hand axes": "wdmg_axes", "talismans": "wdmg_talismans"}


def _elem_parts(element):
    """[(element, weight)]: 'elemental' spreads its value over fire, cold and lightning."""
    if element == "elemental":
        return [("fire", 1 / 3), ("cold", 1 / 3), ("lightning", 1 / 3)]
    return [(element, 1.0)]


def _element_inc(element, with_attacks):
    out = []
    if element in ("fire", "cold", "lightning", "elemental"):
        if with_attacks:
            out.append(("ele_attack", 1.0))
        out.append(("ele_dmg", 1.0))
    for e, w in _elem_parts(element):
        out.append((ELEM_DMG_KEY[e], w))
    return out


def _element_pen(element):
    out = [("ele_pen", 1.0)] if element in ("fire", "cold", "lightning", "elemental") else []
    for e, w in _elem_parts(element):
        if e in ELEM_PEN_KEY:
            out.append((ELEM_PEN_KEY[e], w))
    return out


def knobs(p, stage=None):
    """Everything the scoring engine reads from a profile (and the build stage Mordecai set). See the module doc."""
    arch, elem, dfn = p["archetype"], p["element"], p["defense"]
    bi = p.get("builtin") or {}
    custom = "builtin" not in p
    attack = arch in ("attack_ranged", "attack_melee")
    caster = arch in ("spell", "dot")
    weapon_slot, off_slot = bi.get("slots") or ["Weapon", "Off hand"]
    main, off = p["weapons"]["main"], p["weapons"]["offhand"]
    k = {"id": p["id"], "title": p["title"], "archetype": arch, "element": elem, "defense": dfn,
         "custom": custom, "extended": custom, "attack": attack, "caster": caster,
         "ranged": arch == "attack_ranged", "melee": arch == "attack_melee",
         "weapon_slot": weapon_slot, "offhand_slot": off_slot,
         "main_classes": list(main), "offhand_classes": list(off),
         "gear_weapons": dict([(c, weapon_slot) for c in main] + [(c, off_slot) for c in off]),
         "wrong_offhand": list(bi.get("wrong_offhand", [])), "archmage": bool(bi.get("archmage")),
         "not_gear_notes": dict(bi.get("not_gear_notes", {})),
         "key_stats": list(p.get("key_stats", []))}
    if "uses" in bi:
        k["uses"] = bi["uses"]
    else:
        hands = " or ".join(SINGULAR.get(c, c) for c in main)
        k["uses"] = ("a " if hands[0] not in "aeiou" else "an ") + hands
        if off:
            k["uses"] += " and a " + " or ".join(SINGULAR.get(c, c) for c in off)
    k["dead"] = list(p["dead"]) if not custom else \
        list(dict.fromkeys(DEFAULT_DEAD[arch] + list(p.get("dead", []))))
    # gain-as-extra lines: which damage they convert from, and whether spells or attacks get them
    k["hit_scope"] = "attacks" if attack else "spells" if caster else None
    if not custom:
        k["extra_from"] = ("", "elemental", "lightning")
    else:
        src = {"", elem} | ({"elemental", "fire", "cold", "lightning"} if elem == "elemental" else set())
        if elem in ("fire", "cold", "lightning"):
            src.add("elemental")
        if attack:
            src.add("physical")
        k["extra_from"] = tuple(sorted(src))
    # conditions
    zero = []
    if attack:
        zero += ["infusion", "spell"]
    elif arch == "minion":
        zero += ["marked"]
    else:
        zero += ["companion", "marked"]
    if dfn not in ("es", "es_hybrid"):
        zero.append("full energy shield")
    k["cond_zero"] = tuple(zero)
    k["cond_full"] = ("while you have energy shield",) if dfn == "es" else ()
    skip = set()
    if custom:
        if arch == "attack_melee":
            skip |= {"melee weapon", "rage", "broken armour", "armour break"}
        if {"shields", "bucklers"} & set(off):
            skip |= {"holding a shield", "with a shield", "raised shield", "blocked", "blocking"}
        if "crossbows" in main:
            skip |= {"crossbow", "grenade", "readied", "ready stance"}
        if arch == "minion":
            skip |= {"totem"} if "totem" in k["key_stats"] else set()
    k["cond_zero_all"] = tuple(w for w in COND_ZERO_ALL if w not in skip)
    # the character a value model assumes before a Path of Building import
    k["char_defaults"] = {"Life": 1500.0, "EnergyShield": {"es": 2000.0, "es_hybrid": 1000.0}.get(dfn, 0.0),
                          "Mana": CHAR_MANA[arch]}
    k["es_weight"] = {"es": 1.0, "es_hybrid": 0.75}.get(dfn, 0.0)
    k["w_evasion"] = {"life_evasion": 0.03, "life_hybrid": 0.025}.get(dfn, 0.02)
    k["w_armour"] = {"life_armour": 0.03, "life_hybrid": 0.025}.get(dfn, 0.02)
    k["w_spirit"] = SPIRIT_W[arch]
    k["w_mana"] = 0.1 if arch == "dot" else 0.05
    k["def_scale"] = 1.5 if arch == "aura" else 1.0          # aura bots live on defense (first-pass guess)
    k["keep_move_speed"] = attack                           # trade: boots keep the worn movement speed
    # small direct credits: stat -> (points per 1, which weight it follows); order matters for the sums
    k["misc_w"] = {
        "life_regen": (0.5, "life"), "life_regen_pct": (0.1, "life"), "recoup_life": (1.0, "life"),
        "recoup_es": (0.5, "es"), "es_recharge": (0.5, "es"),
        "mana_regen": (0.2 if caster else 0.05, None), "aoe": (0.3, None),
        "aoe_spell": (0.3 if caster else 0.0, None), "aoe_attack": (0.3 if attack else 0.0, None),
        "pierce": (0.1 if arch == "attack_ranged" else 0.0, None),
        "chain": (0.15 if arch == "attack_ranged" else 0.0, None),
        "deflect_pct": (0.3 if dfn in ("life_evasion", "life_hybrid") else 0.0, None),
    }
    if custom:
        k["misc_w"]["key_stat"] = (0.3, None)              # per 1 of a key_stats line (first-pass guess)
        if arch == "minion":
            k["misc_w"]["minion_life"] = (0.4, None)       # per 1% increased minion life (first-pass guess)
            k["misc_w"]["minion_res"] = (0.3, None)        # per 1% minion resistance (first-pass guess)
        if arch == "aura":
            k["misc_w"]["ally_res"] = (0.3, None)          # per 1% resistance for allies in your presence
    k["model"] = model_config(arch, elem, main, custom, bool(bi.get("archmage")))
    apply_stage(k, p, stage)
    return k


# ----------------------------------------------------------------- build stage
# Some stats only pay off once the build has invested in them (crit needs crit notables, the ascendancy and a
# weapon worth critting with). Mordecai decides when that is, from the player's level, tree and gear, and flips
# the switch here; Gear Scout scores with it from then on. build_stage.json is a user file (updates keep it):
#   {"<build id>": {"crit": {"on": true, "reason": "...", "date": "2026-12-13", "tree_crit_inc": 80}}}
STAGE_FILE = "build_stage.json"
STAGE_SWITCHES = {
    "crit": {"label": "Critical hits", "words": ("critical",),
             "about": "critical hit chance and critical damage bonus count in gear scores and the damage model"},
}
CRIT_KEYS = {"crit_chance", "attack_crit", "crit_bonus", "crit_bonus_inc"}


def stage_defaults(p):
    """{switch: on by default} for the switches this build has. Spell builds always score crit (their model is
    built on it) and DoT builds never hit, so only attack builds have the crit switch. The shipped Deadeye starts
    without crit; custom attack builds start with it (as before stages existed)."""
    if p["archetype"] in ("attack_ranged", "attack_melee"):
        return {"crit": "builtin" not in p}
    return {}


def load_stage(app_dir, bid):
    """This build's saved stage: {switch: {"on", "reason", "date", ...}} (empty when Mordecai hasn't set one)."""
    try:
        with open(os.path.join(app_dir, STAGE_FILE), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    got = doc.get(bid) if isinstance(doc, dict) else None
    return {k: v for k, v in got.items() if k in STAGE_SWITCHES and isinstance(v, dict)} \
        if isinstance(got, dict) else {}


def save_stage(app_dir, bid, switch, on, reason, tree_crit_inc=None, today=None):
    """Write one switch for one build (atomic). Returns the build's whole stage."""
    path = os.path.join(app_dir, STAGE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict):
            doc = {}
    except (OSError, ValueError):
        doc = {}
    entry = {"on": bool(on), "reason": str(reason or "").strip()[:300],
             "date": today or time.strftime("%Y-%m-%d")}
    if switch == "crit" and on and tree_crit_inc is not None:
        entry["tree_crit_inc"] = max(0.0, min(500.0, float(tree_crit_inc)))
    doc.setdefault(bid, {})[switch] = entry
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return load_stage(app_dir, bid)


def stage_state(p, stage):
    """{switch: {"on", "default", "set_by_mordecai", "reason", "date"}} for this build's switches."""
    out = {}
    for sw, default in stage_defaults(p).items():
        e = (stage or {}).get(sw) or {}
        row = {"label": STAGE_SWITCHES[sw]["label"], "on": bool(e.get("on", default)), "default": default,
               "set_by_mordecai": bool(e)}
        for f in ("reason", "date", "tree_crit_inc"):
            if f in e:
                row[f] = e[f]
        out[sw] = row
    return out


def apply_stage(k, p, stage):
    """Set the engine's knobs for the build stage, in place (the app holds references to k["dead"] and the
    model's key set, so a change made while it runs takes effect at once)."""
    st = stage_state(p, stage)
    m = k["model"]
    if "crit" in st:
        on = st["crit"]["on"]
        m["crit"] = on
        words = STAGE_SWITCHES["crit"]["words"]
        if on:
            m["keys"] |= CRIT_KEYS
            k["dead"][:] = [w for w in k["dead"] if w not in words]
        else:
            m["keys"] -= CRIT_KEYS
            k["dead"].extend(w for w in words if w not in k["dead"])
        k["crit_inc_base"] = st["crit"].get("tree_crit_inc") if on else None
    k["stage"] = st
    k["stage_off_words"] = tuple(w for sw, row in st.items() if not row["on"] for w in STAGE_SWITCHES[sw]["words"])


def model_config(arch, elem, main, custom, archmage=False):
    """Which stat keys feed the damage model, with weights. The built-ins keep their exact lists."""
    m = {"kind": {"attack_ranged": "attack", "attack_melee": "attack"}.get(arch, arch)}
    extra = [("extra_lightning", 1.0), ("extra_other", 1.0), ("extra_chaos", 1.0)]
    if m["kind"] == "attack":
        inc = _element_inc(elem, True)
        if arch == "attack_ranged":
            inc.append(("proj_dmg", 1.0))
        inc.append(("attack_dmg", 1.0))
        for c in main:
            wk = WEAPON_DMG_KEY.get(c)
            if wk and (wk, 1.0) not in inc:
                inc.append((wk, 1.0))
        if arch == "attack_melee":
            inc.append(("melee_dmg", 1.0))
        inc.append(("dmg_all", 1.0))
        levels = (["proj_levels", "attack_levels", "all_levels"] if arch == "attack_ranged"
                  else ["melee_levels", "attack_levels", "all_levels"])
        pen = _element_pen(elem)
        if elem == "lightning":
            pen.append(("wpn_light_pen", 1.0))
        m.update(inc=inc, levels=levels, extra=extra, pen=pen, mark=arch == "attack_ranged",
                 extra_proj=arch == "attack_ranged", crit=custom)
        keys = {"flat_attack", "attack_speed", "skill_speed", "accuracy", "acc_pct"}
        if m["mark"]:
            keys |= {"mark_effect", "mark_levels", "mark_taken"}
        if m["extra_proj"]:
            keys.add("extra_proj")
        if custom:
            keys |= {"crit_chance", "attack_crit", "crit_bonus", "crit_bonus_inc"}
    elif m["kind"] == "spell":
        levels = [ELEM_LEVEL_KEY[e] for e, _ in _elem_parts(elem)] + ["spell_levels", "all_levels"]
        inc = [("spell_dmg", 1.0)] + [(ELEM_DMG_KEY[e], w) for e, w in _elem_parts(elem)]
        if elem in ("fire", "cold", "lightning", "elemental"):
            inc.append(("ele_dmg", 1.0))
        inc.append(("dmg_all", 1.0))
        flat = [("spell_flat_" + e, w) for e, w in _elem_parts(elem)]
        m.update(levels=levels, level_w=[1.0 / len(_elem_parts(elem))] * (len(levels) - 2) + [1.0, 1.0],
                 inc=inc, extra=extra, pen=_element_pen(elem), flat=flat, shock=elem in ("lightning", "elemental"),
                 archmage=archmage)
        keys = {"cast_speed", "skill_speed", "spell_more", "spell_base_crit", "spell_crit", "crit_chance",
                "crit_bonus", "crit_bonus_inc", "exposure"}
        if m["shock"]:
            keys |= {"shock_chance", "shock_mag"}
    elif m["kind"] == "dot":
        parts = _elem_parts(elem)
        levels = [ELEM_LEVEL_KEY[e] for e, _ in parts] + ["spell_levels", "all_levels"]
        if elem == "physical":
            levels.append("attack_levels")
        inc = [("spell_dmg", 1.0)] + [(ELEM_DMG_KEY[e], w) for e, w in parts]
        if custom and elem in ("fire", "cold", "lightning", "elemental"):
            inc.append(("ele_dmg", 1.0))
        inc.append(("dot_dmg", 1.0))
        ail = [] if not custom else [("ail_mag_" + ELEM_AILMENT[e], w) for e, w in parts]
        inc += ail
        inc.append(("dmg_all", 1.0))
        chaos = elem == "chaos"
        m.update(levels=levels, level_w=[1.0 / len(parts)] * len(parts) + [1.0] * (len(levels) - len(parts)),
                 inc=inc, chaos_extras=chaos,
                 ail_chance=[] if not custom else [("ail_chance_" + ELEM_AILMENT[e], w) for e, w in parts])
        keys = {"cast_speed", "skill_speed", "spell_more", "dot_multi", "duration", "curse_effect"}
        if chaos:
            keys |= {"wither", "curse_chaos_res", "hinder_chaos"}
        keys |= {k for k, _ in m["ail_chance"]}
    elif m["kind"] == "minion":
        m.update(levels=["minion_levels"], inc=[("minion_dmg", 1.0), ("ally_dmg", 0.5)])
        keys = {"minion_speed", "minion_crit", "minion_crit_bonus"}
    else:                                                       # aura
        m.update(levels=["aura_levels"], inc=[("ally_dmg", 1.0)])
        keys = {"aura_effect", "reservation", "presence", "ally_speed"}
    keys |= {k for k, _ in m.get("inc", [])} | set(m.get("levels", [])) | {k for k, _ in m.get("extra", [])} \
        | {k for k, _ in m.get("pen", [])} | {k for k, _ in m.get("flat", [])}
    m["keys"] = keys
    return m
