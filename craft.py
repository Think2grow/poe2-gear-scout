"""
Gear Scout crafting advisor.

Reads a copied item (Ctrl+Alt+C gives tiers and prefix/suffix; plain Ctrl+C also works),
works out its open prefix/suffix slots and the mods that can still roll, then simulates
each crafting orb to show the chance it helps, the chance it hurts and the average change
in points (the same points the Gear tab uses).

Mod pool: Path of Exile 2 1.0 game data (repoe-fork).
Mod weights: Krakenbul / Prohibited Library weight sheet (patch 0.4). Weights are estimates;
mods that are new since 0.4 get a guessed weight and are marked "~".
"""
import json
import math
import os
import random
import time
import re
import shutil
import threading

import prices_live

G = None            # the main Gear Scout module (set by init)
_DATA = None
_POOL_CACHE = {}

DEFAULT_WEIGHT = 500          # guess for mods the weight sheet doesn't cover
GOOD_PTS = 8.0                # a mod worth this many points is "good"
DIFF = 5.0                    # changes smaller than this count as "about the same"
MAX_AFFIX = {"Magic": 1, "Rare": 3}

# (name, needs rarity, kind, minimum modifier level). Greater/Perfect minimums are the
# documented 0.5.5 values; the 1.0 notes list no change to them.
CURRENCIES = [
    ("Orb of Transmutation", "Normal", "trans", 0),
    ("Greater Orb of Transmutation", "Normal", "trans", 44),
    ("Perfect Orb of Transmutation", "Normal", "trans", 70),
    ("Orb of Alchemy", "Normal", "alch", 0),
    ("Orb of Augmentation", "Magic", "aug", 0),
    ("Greater Orb of Augmentation", "Magic", "aug", 44),
    ("Perfect Orb of Augmentation", "Magic", "aug", 70),
    ("Regal Orb", "Magic", "regal", 0),
    ("Greater Regal Orb", "Magic", "regal", 35),
    ("Perfect Regal Orb", "Magic", "regal", 50),
    ("Exalted Orb", "Rare", "exalt", 0),
    ("Greater Exalted Orb", "Rare", "exalt", 35),
    ("Perfect Exalted Orb", "Rare", "exalt", 50),
    ("Chaos Orb", "Rare", "chaos", 0),
    ("Greater Chaos Orb", "Rare", "chaos", 35),
    ("Perfect Chaos Orb", "Rare", "chaos", 50),
    ("Orb of Annulment", "Any", "annul", 0),
    ("Fracturing Orb", "Rare", "fracture", 0),
]

# Omens that change an item craft: name -> (crafts it changes, effect, value).
# Omens with different effects stack (e.g. Dextral + Greater Exaltation); same effect = pick one.
OMENS = {
    "Omen of Sinistral Exaltation": (("exalt",), "side", "p"),
    "Omen of Dextral Exaltation": (("exalt",), "side", "s"),
    "Omen of Greater Exaltation": (("exalt",), "two", True),
    "Omen of Homogenising Exaltation": (("exalt",), "same_type", True),
    "Omen of Catalysing Exaltation": (("exalt",), "catalyse", True),
    "Omen of Sinistral Coronation": (("regal",), "side", "p"),
    "Omen of Dextral Coronation": (("regal",), "side", "s"),
    "Omen of Homogenising Coronation": (("regal",), "same_type", True),
    "Omen of Whittling": (("chaos",), "lowest", True),
    "Omen of Sinistral Erasure": (("chaos",), "side", "p"),
    "Omen of Dextral Erasure": (("chaos",), "side", "s"),
    "Omen of Greater Annulment": (("annul",), "two", True),
    "Omen of Sinistral Annulment": (("annul",), "side", "p"),
    "Omen of Dextral Annulment": (("annul",), "side", "s"),
    "Omen of Light": (("annul",), "des_only", True),
    "Omen of Sinistral Alchemy": (("alch",), "maxside", "p"),
    "Omen of Dextral Alchemy": (("alch",), "maxside", "s"),
    "Omen of Sinistral Crystallisation": (("essence_rare", "alloy"), "side", "p"),
    "Omen of Dextral Crystallisation": (("essence_rare", "alloy"), "side", "s"),
    "Omen of Sinistral Necromancy": (("desecrate",), "side", "p"),
    "Omen of Dextral Necromancy": (("desecrate",), "side", "s"),
    "Omen of the Sovereign": (("desecrate",), "lich", "ulaman_mod"),
    "Omen of the Liege": (("desecrate",), "lich", "amanamu_mod"),
    "Omen of the Blackblooded": (("desecrate",), "lich", "kurgal_mod"),
    "Omen of Abyssal Echoes": (("desecrate",), "echoes", True),
}

FLUXES = {"Blazing Flux": "Fire", "Chilling Flux": "Cold", "Crackling Flux": "Lightning", "Void Flux": "Chaos"}

# Abyssal bones: (name, item types, max item level, min modifier level)
BONES = [
    ("Gnawed Jawbone", "weapon", 64, 0), ("Preserved Jawbone", "weapon", 0, 0), ("Ancient Jawbone", "weapon", 0, 40),
    ("Gnawed Rib", "armour", 64, 0), ("Preserved Rib", "armour", 0, 0), ("Ancient Rib", "armour", 0, 40),
    ("Gnawed Collarbone", "jewellery", 64, 0), ("Preserved Collarbone", "jewellery", 0, 0),
    ("Ancient Collarbone", "jewellery", 0, 40),
]

# Catalyst quality type (as the item shows it) -> (catalyst, mod tag it favours)
CATALYSTS = {
    "life": ("Flesh Catalyst", "life"), "mana": ("Neural Catalyst", "mana"),
    "defence": ("Carapace Catalyst", "defences"), "physical": ("Uul-Netol's Catalyst", "physical"),
    "fire": ("Xoph's Catalyst", "fire"), "cold": ("Tul's Catalyst", "cold"),
    "lightning": ("Esh's Catalyst", "lightning"), "chaos": ("Chayula's Catalyst", "chaos"),
    "attack": ("Reaver Catalyst", "attack"), "caster": ("Sibilant Catalyst", "caster"),
    "speed": ("Skittering Catalyst", "speed"), "attribute": ("Adaptive Catalyst", "attribute"),
    "minion": ("Necrotic Catalyst", "minion"),
}
CATALYST_FULL = 20.0           # quality a ring/amulet can take from catalysts
CATALYST_MULT_PER_Q = 0.2      # 20% quality = 5x weight for that mod type (poe2wiki)

# ---------------------------------------------------------------- prices

PRICES_FILE = "prices.json"
LIVE = True                 # fetch live prices from poe.ninja (tests switch this off)
LIVE_FIRST_WAIT = 10.0      # seconds the very first analysis waits for live prices (worker thread)

# Settings kept at the top of prices.json. Prices the player sets go in its "overrides" object.
SETTINGS = {"league": prices_live.LEAGUE_DEFAULT, "exalt_worth_points": 3.0, "White base": 0.2,
            "catalysts_for_20_quality": 5}

# Offline fallback prices in Exalted Orbs: poe.ninja, Conquerors of Wraeclast, 2026-12-12
# (1 Divine Orb = 62.5 Exalted Orbs). Live prices replace these whenever poe.ninja can be reached.
# Marked "guess": not traded on poe.ninja that day. The essence tiers and "Catalyst" are the
# median of that tier / of all catalysts, used for any name without its own price.
DEFAULT_PRICES = {
    "Orb of Transmutation": 0.031, "Greater Orb of Transmutation": 0.35, "Perfect Orb of Transmutation": 4.2,
    "Orb of Augmentation": 0.024, "Greater Orb of Augmentation": 0.25, "Perfect Orb of Augmentation": 4.7,
    "Orb of Alchemy": 0.54, "Regal Orb": 0.22, "Greater Regal Orb": 1.3, "Perfect Regal Orb": 6.0,
    "Exalted Orb": 1.0, "Greater Exalted Orb": 8.6, "Perfect Exalted Orb": 34.0,
    "Chaos Orb": 3.7, "Greater Chaos Orb": 9.6, "Perfect Chaos Orb": 30.0,
    "Orb of Annulment": 6.7, "Fracturing Orb": 186.0,
    "Lesser Essence": 0.95, "Essence": 1.7, "Greater Essence": 0.96, "Perfect Essence": 1.4,
    "Essence of Hysteria": 62.0, "Essence of Delirium": 6.5, "Essence of Horror": 11.8,
    "Essence of Insanity": 5.3, "Essence of the Breach": 14.9,
    "Omen of Sinistral Exaltation": 4.4, "Omen of Dextral Exaltation": 11.6,
    "Omen of Greater Exaltation": 7.9, "Omen of Homogenising Exaltation": 5.0,               # guess
    "Omen of Sinistral Coronation": 1.0, "Omen of Dextral Coronation": 1.0,                  # guess
    "Omen of Homogenising Coronation": 2.0,                                                  # guess
    "Omen of Whittling": 203.0, "Omen of Sinistral Erasure": 188.0, "Omen of Dextral Erasure": 143.0,
    "Omen of Greater Annulment": 100.0,                                                      # guess
    "Omen of Sinistral Annulment": 174.0, "Omen of Dextral Annulment": 188.0,
    "Omen of Sinistral Alchemy": 2.0, "Omen of Dextral Alchemy": 2.0,                         # guess
    "Omen of Sinistral Crystallisation": 36.0, "Omen of Dextral Crystallisation": 102.0,
    "Omen of Catalysing Exaltation": 13.4, "Omen of Light": 155.0,
    "Omen of Sinistral Necromancy": 28.0, "Omen of Dextral Necromancy": 12.8,
    "Omen of the Sovereign": 1.9, "Omen of the Liege": 8.5, "Omen of the Blackblooded": 2.2,
    "Omen of Abyssal Echoes": 76.0,
    "Blazing Flux": 6.0, "Chilling Flux": 6.9, "Crackling Flux": 5.6, "Void Flux": 6.1,
    "Runic Alloy": 0.47, "Adaptive Alloy": 1.0, "Protective Alloy": 1.0, "Expansive Alloy": 1.5,
    "Swift Alloy": 1.4, "Cyclonic Alloy": 1.1, "Prismatic Alloy": 3.2, "Mystic Alloy": 2.5,
    "Sovereign Alloy": 9.3, "Celestial Alloy": 11.6, "Transcendent Alloy": 12.7,
    "The Runebinder's Alloy": 6.6, "The Runefather's Alloy": 10.0,
    "Gnawed Jawbone": 4.4, "Preserved Jawbone": 6.4, "Ancient Jawbone": 65.0,
    "Gnawed Rib": 1.7, "Preserved Rib": 13.5, "Ancient Rib": 40.0,
    "Gnawed Collarbone": 2.4, "Preserved Collarbone": 13.4, "Ancient Collarbone": 33.0,
    "Catalyst": 3.2,
}

# The defaults shipped before live prices. Only used to move an old prices.json to the new
# layout: a value that differs from these was set by the player and is kept as an override.
OLD_DEFAULT_PRICES = {
    "_how_to": ("Prices are in Exalted Orbs. Change any number to match the market. "
                "exalt_worth_points = how many Gear Scout points one Exalted Orb is worth to you: "
                "low in the campaign (currency is scarce), higher in maps."),
    "exalt_worth_points": 3.0,
    "Orb of Transmutation": 0.05, "Greater Orb of Transmutation": 0.5, "Perfect Orb of Transmutation": 3,
    "Orb of Augmentation": 0.05, "Greater Orb of Augmentation": 0.5, "Perfect Orb of Augmentation": 3,
    "Orb of Alchemy": 1, "Regal Orb": 0.5, "Greater Regal Orb": 3, "Perfect Regal Orb": 15,
    "Exalted Orb": 1, "Greater Exalted Orb": 30, "Perfect Exalted Orb": 1200,
    "Chaos Orb": 50, "Greater Chaos Orb": 150, "Perfect Chaos Orb": 2800,
    "Orb of Annulment": 30, "Fracturing Orb": 4000,
    "Lesser Essence": 0.2, "Essence": 1, "Greater Essence": 8, "Perfect Essence": 150,
    "Essence of Hysteria": 400, "Essence of Delirium": 400, "Essence of Horror": 400,
    "Essence of Insanity": 400, "Essence of the Breach": 400,
    "Omen of Sinistral Exaltation": 150, "Omen of Dextral Exaltation": 150,
    "Omen of Greater Exaltation": 400, "Omen of Homogenising Exaltation": 100,
    "Omen of Sinistral Coronation": 5, "Omen of Dextral Coronation": 5, "Omen of Homogenising Coronation": 10,
    "Omen of Whittling": 300, "Omen of Sinistral Erasure": 50, "Omen of Dextral Erasure": 50,
    "Omen of Greater Annulment": 100, "Omen of Sinistral Annulment": 150, "Omen of Dextral Annulment": 150,
    "Omen of Sinistral Alchemy": 20, "Omen of Dextral Alchemy": 20,
    "Omen of Sinistral Crystallisation": 300, "Omen of Dextral Crystallisation": 300,
    "Omen of Catalysing Exaltation": 60, "Omen of Light": 50,
    "Omen of Sinistral Necromancy": 100, "Omen of Dextral Necromancy": 100,
    "Omen of the Sovereign": 200, "Omen of the Liege": 200, "Omen of the Blackblooded": 200,
    "Omen of Abyssal Echoes": 100,
    "Blazing Flux": 5, "Chilling Flux": 5, "Crackling Flux": 5, "Void Flux": 20,
    "Runic Alloy": 10, "Adaptive Alloy": 20, "Protective Alloy": 10, "Expansive Alloy": 10, "Swift Alloy": 50,
    "Cyclonic Alloy": 20, "Prismatic Alloy": 50, "Mystic Alloy": 50, "Sovereign Alloy": 80,
    "Celestial Alloy": 100, "Transcendent Alloy": 150, "The Runebinder's Alloy": 150,
    "The Runefather's Alloy": 150,
    "Gnawed Jawbone": 1, "Preserved Jawbone": 15, "Ancient Jawbone": 120,
    "Gnawed Rib": 1, "Preserved Rib": 10, "Ancient Rib": 80,
    "Gnawed Collarbone": 1, "Preserved Collarbone": 15, "Ancient Collarbone": 120,
    "Catalyst": 3, "catalysts_for_20_quality": 5, "White base": 0.2,
}
_PRICES = None


def _num(v):
    """A price or setting as a float; ValueError for anything that isn't a plain number."""
    if isinstance(v, bool) or v is None:
        raise ValueError
    f = float(v)
    if f != f or f in (float("inf"), float("-inf")) or f < 0:
        raise ValueError
    return f


def _write_json(path, doc):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def new_prices_doc(settings=None, overrides=None):
    doc = dict(SETTINGS)
    doc.update(settings or {})
    doc["overrides"] = dict(overrides or {})
    return doc


def load_prices_file(path):
    """Read prices.json. Returns {"settings", "overrides", "warnings", "notes", "user_league"}.
    Never overwrites a file it can't read; old-layout files are moved to the new layout
    (the old file is kept as prices.json.bak)."""
    warnings = []
    settings, overrides = dict(SETTINGS), {}
    notes = []
    out = {"settings": settings, "overrides": overrides, "warnings": warnings, "notes": notes,
           "user_league": False}
    if not os.path.exists(path):
        try:
            _write_json(path, new_prices_doc())
        except Exception:
            pass
        return out
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except Exception:
        warnings.append(f"Couldn't read {PRICES_FILE}: kept your file, using defaults.")
        return out
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        warnings.append(f"{PRICES_FILE} has an error on line {e.lineno}: kept your file, using defaults.")
        return out
    if not isinstance(doc, dict):
        warnings.append(f"{PRICES_FILE} has an error on line 1 (it should start with {{): "
                        f"kept your file, using defaults.")
        return out

    old_layout = "overrides" not in doc
    raw_over = {}
    if old_layout:
        for k, v in doc.items():
            if k.startswith("_") or k in SETTINGS:
                continue
            old = OLD_DEFAULT_PRICES.get(k)
            try:
                if old is not None and abs(_num(v) - float(old)) < 1e-9:
                    continue                       # untouched old default: let live prices win
            except (TypeError, ValueError):
                pass
            raw_over[k] = v
    else:
        ov = doc.get("overrides")
        if isinstance(ov, dict):
            raw_over.update(ov)
        elif ov not in (None, ""):
            warnings.append(f'{PRICES_FILE}: "overrides" should be a list of names and prices in {{ }}; ignored it.')
        for k, v in doc.items():          # a price typed at the top level counts as an override too
            if k != "overrides" and k not in SETTINGS and not k.startswith("_"):
                raw_over[k] = v

    for k, default in SETTINGS.items():
        if k not in doc:
            continue
        v = doc[k]
        if k == "league":
            if isinstance(v, str) and v.strip():
                settings[k] = v.strip()
            else:
                warnings.append(f'{PRICES_FILE}: "league" should be a league name in quotes; using {default}.')
            continue
        try:
            settings[k] = _num(v)
        except (TypeError, ValueError):
            warnings.append(f'{PRICES_FILE}: "{k}" isn\'t a number; using {default:g}.')
    for k, v in raw_over.items():
        try:
            overrides[k] = _num(v)
        except (TypeError, ValueError):
            warnings.append(f'{PRICES_FILE}: the price for "{k}" isn\'t a number; ignored it.')
    out["user_league"] = settings["league"] != SETTINGS["league"]

    if old_layout:
        try:
            shutil.copyfile(path, path + ".bak")
            keep = {k: doc[k] for k in SETTINGS if k in doc}
            keep.update({k: settings[k] for k in SETTINGS if k in doc and k != "league"})
            _write_json(path, new_prices_doc(keep, {k: overrides[k] for k in overrides}))
            notes.append(f"Moved {PRICES_FILE} to the new layout: {len(overrides)} price(s) you had changed "
                            f"are kept under \"overrides\" (old file saved as {PRICES_FILE}.bak).")
        except Exception:
            pass
    elif any(k not in doc for k in SETTINGS):
        try:
            full = dict(doc)
            for k, v in SETTINGS.items():
                full.setdefault(k, v)
            new = {k: full[k] for k in SETTINGS}
            new.update({k: v for k, v in full.items() if k not in SETTINGS})
            _write_json(path, new)
        except Exception:
            pass
    return out


def prices():
    """Price state: settings and overrides from prices.json, live prices from poe.ninja."""
    global _PRICES
    if _PRICES is None:
        st = load_prices_file(os.path.join(G.APP_DIR, PRICES_FILE))
        league = st["settings"]["league"]
        live, live_age = {}, None
        if LIVE:
            prices_live.refresh(G.APP_DIR, league, st["user_league"])
            live, live_age = prices_live.current(G.APP_DIR, league)
            if not live and prices_live.busy() and threading.current_thread() is not threading.main_thread():
                prices_live.wait(LIVE_FIRST_WAIT)        # first run: give the fetch a moment
                live, live_age = prices_live.current(G.APP_DIR, league)
        st["live"], st["live_age"] = live, live_age
        _PRICES = st
    return _PRICES


def reload_prices():
    global _PRICES
    _PRICES = None


def setting(name):
    return prices()["settings"].get(name, SETTINGS.get(name))


def _generic_key(name):
    """The fallback key for a name: an essence tier, or "Catalyst"."""
    if name.endswith("Catalyst") and name != "Catalyst":
        return "Catalyst"
    return prices_live._essence_tier(name)


def price(name):
    """Price of one currency, essence or omen in Exalted Orbs.
    Order: what you set in prices.json, then live poe.ninja prices, then the built-in defaults."""
    p = prices()
    over, live = p["overrides"], p["live"]
    gen = _generic_key(name)
    if name in over:
        return over[name]
    if gen and gen in over:
        return over[gen]
    if name in live:
        return live[name]
    if name in DEFAULT_PRICES:
        return float(DEFAULT_PRICES[name])
    if gen:
        if gen in live:
            return live[gen]
        return float(DEFAULT_PRICES.get(gen, 0.0))
    return 0.0


def worth():
    return float(setting("exalt_worth_points"))


def _ago(sec):
    m = int(sec // 60)
    if m < 1:
        return "just now"
    if m < 60:
        return f"{m} min ago"
    h = m // 60
    return f"{h} h ago" if h < 48 else f"{h // 24} days ago"


def price_source_lines():
    """[(text, tag)]: where the prices come from and any prices.json problems."""
    p = prices()
    n = len(p["overrides"])
    yours = f"; {n} set by you in {PRICES_FILE}" if n else ""
    if p["live"] and p["live_age"] is not None:
        stale = " (couldn't refresh)" if p["live_age"] >= prices_live.MAX_AGE and not prices_live.busy() else ""
        text = f"Prices: poe.ninja ({p['settings']['league']}), {_ago(p['live_age'])}{stale}{yours}"
    elif LIVE and prices_live.busy():
        text = f"Prices: defaults (still fetching live prices){yours}"
    else:
        text = f"Prices: defaults (offline){yours}"
    return [(text, "dim")] + [(w, "bad") for w in p["warnings"]] + [(w, "dim") for w in p.get("notes", [])]


def _sgn(v):
    v = 0.0 if abs(v) < 0.05 else v
    return ("+" if v > 0 else "") + G.fmt(v)


def fmt_cost(ex):
    if ex >= 100:
        return f"{ex:,.0f} ex"
    if ex >= 1:
        return f"{ex:.1f} ex".replace(".0 ex", " ex")
    return f"{ex:.2f} ex"


def init(gear_module):
    global G
    G = gear_module


def data():
    global _DATA
    if _DATA is None:
        with open(os.path.join(G.APP_DIR, "craft_data.json"), encoding="utf-8") as f:
            _DATA = json.load(f)
        _DATA["by_id"] = {m["id"]: m for m in _DATA["mods"]}
        try:
            with open(os.path.join(G.APP_DIR, "essence_data.json"), encoding="utf-8") as f:
                ess = json.load(f)
        except Exception:
            ess = {"essences": [], "mods": {}}
        _DATA["essences"] = ess["essences"]
        _DATA["alloys"] = ess.get("alloys", [])
        _DATA["desecrated"] = ess.get("desecrated", [])
        _DATA["charm_mods"] = ess.get("charm_mods", [])
        _DATA["by_id"].update(ess["mods"])
        for m in _DATA["desecrated"]:
            _DATA["by_id"].setdefault(m["id"], m)
    return _DATA


# ---------------------------------------------------------------- text helpers

RANGE = re.compile(r"\((-?\d+(?:\.\d+)?)\s*[-—–]\s*(-?\d+(?:\.\d+)?)\)")


def norm(text):
    t = text.replace("\n", ", ")
    t = RANGE.sub("#", t)
    t = re.sub(r"-?\d+(?:\.\d+)?", "#", t)
    t = t.replace("+#", "#")
    t = re.sub(r"\s+", " ", t).strip().lower()
    return ", ".join(sorted(p.strip() for p in t.split(",")))


def render(text):
    """Mod text with every (a-b) range replaced by its average, as separate lines."""
    def avg(m):
        a, b = float(m.group(1)), float(m.group(2))
        v = (a + b) / 2
        return str(int(round(v))) if a == int(a) and b == int(b) else f"{v:.1f}"
    return RANGE.sub(avg, text).split("\n")


def ranges(text):
    return [(float(a), float(b)) for a, b in RANGE.findall(text)]


def nums(line):
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", line)]


# ---------------------------------------------------------------- base and pool

def find_base(item):
    bases = data()["bases"]
    for cand in (item.get("base", ""), item.get("name", "")):
        if cand in bases:
            return cand
    text = item.get("base", "") + " " + item.get("name", "")
    best = max((b for b in bases if b in text), key=len, default=None)
    return best


def _weight(m, base):
    g = base.get("kb")
    if g and g in m["kb"]:
        return m["kb"][g], False
    if "avg" in m:
        return m["avg"], True
    return DEFAULT_WEIGHT, True


def pool(base_name):
    """Every explicit mod tier that can roll on this base: [(mod, weight, is_estimate)]."""
    if base_name in _POOL_CACHE:
        return _POOL_CACHE[base_name]
    base = data()["bases"][base_name]
    tags = base["t"]
    out = []
    for m in data()["mods"]:
        w = 0
        for tag, tw in m["sw"]:
            if tag in tags:
                w = tw
                break
        if w:
            wt, est = _weight(m, base)
            out.append((m, wt, est))
    _POOL_CACHE[base_name] = out
    return out


# ---------------------------------------------------------------- reading the item

HEADER = re.compile(r"^\{\s*(.*?)\s*\}\s*$")
SKIP_TAG = re.compile(r"\((implicit|rune|enchant|granted|crafted)\)\s*$", re.I)


def item_level(item):
    m = re.search(r"Item Level:\s*(\d+)", item["raw"])
    return int(m.group(1)) if m else 1


def _raw_explicit_lines(item):
    """[(line, affix 'p'/'s'/None, tier or None, fractured, desecrated)] from the raw item text."""
    lines = [l.rstrip() for l in item["raw"].replace("\r", "").split("\n")]
    out = []
    cur = None                    # current advanced-copy header info, or "skip"
    saw_header = any(HEADER.match(l.strip()) for l in lines)
    sec = 0
    for raw in lines:
        l = raw.strip()
        if l.startswith("--------"):
            sec += 1
            cur = None
            continue
        if sec == 0 or not l:
            continue
        h = HEADER.match(l)
        if h:
            t = h.group(1).lower()
            if "prefix" in t or "suffix" in t:
                tier = re.search(r"tier:\s*(\d+)", t)
                cur = {"a": "p" if "prefix" in t else "s", "tier": int(tier.group(1)) if tier else None,
                       "des": "desecrated" in t, "frac": "fractured" in t}
            else:
                cur = "skip"      # implicit, rune, enchant, unique ...
            continue
        if saw_header:
            if not isinstance(cur, dict):
                continue
        else:
            if ":" in l or SKIP_TAG.search(l) or l in ("Corrupted", "Unidentified") or \
                    l.startswith(("Requires", "Item Level", "Note:", "Place into", "Right click", "Can be")):
                continue
        frac = bool(re.search(r"\(fractured\)\s*$", l, re.I)) or (isinstance(cur, dict) and cur["frac"])
        des = bool(re.search(r"\(desecrated\)\s*$", l, re.I)) or (isinstance(cur, dict) and cur["des"])
        out.append((G.clean_line(l), cur["a"] if isinstance(cur, dict) else None,
                    cur["tier"] if isinstance(cur, dict) else None, frac, des, id(cur) if isinstance(cur, dict) else None))
    return out


def _closest(cands, text):
    vals = nums(text)
    best, best_err = None, None
    for m in cands:
        rs = ranges(m["x"])
        err = 0.0
        for v, (lo, hi) in zip(vals, rs):
            if lo <= v <= hi:
                continue
            err += min(abs(v - lo), abs(v - hi))
        if best is None or err < best_err or (err == best_err and m["l"] > best["l"]):
            best, best_err = m, err
    return best


def _by_norm():
    d = data()
    if "by_norm" not in d:
        idx = {}
        for m in d["by_id"].values():
            idx.setdefault(m["n"], []).append(m)
        d["by_norm"] = idx
    return d["by_norm"]


def _match(text, affix, base_name, ilvl):
    """Find the mod tier this line (or hybrid pair of lines) came from.
    Tries this base's roll pool first, then any known mod (essence-only, desecrated, other bases),
    with and without the prefix/suffix from the advanced copy."""
    n = norm(text)
    pl = [m for m, w, e in pool(base_name) if m["n"] == n]
    anyk = _by_norm().get(n, [])
    for cands in ([m for m in pl if affix is None or m["a"] == affix], pl,
                  [m for m in anyk if affix is None or m["a"] == affix], anyk):
        if cands:
            return _closest(cands, text)
    return None


def read_mods(item, base_name, ilvl):
    """Explicit mods on the item: [{'text': lines, 'mod': data mod or None, 'a', 'frac', 'des'}]."""
    raw = _raw_explicit_lines(item)
    mods = []
    i = 0
    while i < len(raw):
        text, a, tier, frac, des, hid = raw[i]
        # lines under one advanced-copy header belong together (hybrid mods)
        group = [raw[i]]
        j = i + 1
        while hid is not None and j < len(raw) and raw[j][5] == hid:
            group.append(raw[j]); j += 1
        if hid is None and j < len(raw):
            pair = text + "\n" + raw[j][0]
            m2 = _match(pair, a, base_name, ilvl)
            if m2 and _match(text, a, base_name, ilvl) is None:
                group.append(raw[j]); j += 1
        lines = [g[0] for g in group]
        m = _match("\n".join(lines), a, base_name, ilvl)
        mods.append({"lines": lines, "mod": m, "a": a or (m["a"] if m else None),
                     "frac": any(g[3] for g in group), "des": any(g[4] for g in group), "tier": tier})
        i = j
    return mods


# ---------------------------------------------------------------- building and scoring items

LOCAL_DEF = re.compile(r"(\d+)% increased (armour, evasion and energy shield|armour and evasion|armour and energy shield|"
                       r"evasion and energy shield|armour|evasion rating|energy shield)", re.I)


def _fixed_lines(item):
    """Every mod line the Gear tab reads that crafting can't change: implicits, runes, enchants,
    and anything else outside the explicit mods. Works for plain (Ctrl+C) and advanced (Ctrl+Alt+C)
    copies alike: it's the Gear tab's own mod list minus the explicit lines."""
    key = "_fixed_lines"
    if key not in item:
        explicit = {}
        for t in (r[0] for r in _raw_explicit_lines(item)):
            explicit[t] = explicit.get(t, 0) + 1
        mods = item.get("mods")
        if mods is None:
            mods = (G.parse_item(item["raw"]) or {}).get("mods", [])
        out = []
        for l in mods:
            if explicit.get(l):
                explicit[l] -= 1
                continue
            out.append(l)
        item[key] = out
    return item[key]


QUALITY_RE = re.compile(r"^Quality:\s*\+?(\d+(?:\.\d+)?)%", re.M)


def base_quality(item):
    """Plain item quality (weapons: physical damage, armour: defences). Not catalyst quality."""
    m = QUALITY_RE.search(item.get("raw", "").replace("\r", ""))
    return float(m.group(1)) if m else 0.0


SPIRIT_INC = re.compile(r"(\d+)% increased spirit", re.I)
SPIRIT_FLAT = re.compile(r"\+(\d+) to spirit", re.I)


def _spirit_base(item):
    """Base spirit (sceptres): the item's Spirit line with its local spirit mods taken back out."""
    sp = (item.get("props") or {}).get("Spirit")
    if not sp:
        return None
    total = G.avg_range(sp)
    lines = item.get("mods") or []
    inc = sum(float(m.group(1)) for l in lines for m in SPIRIT_INC.finditer(l))
    flat = sum(float(m.group(1)) for l in lines for m in SPIRIT_FLAT.finditer(l))
    base = total / (1 + inc / 100) - flat
    return base if base > 0 else total


def _rnd(x):
    """Round half up, like the game's item numbers."""
    return int(math.floor(x + 0.5))


CALIB_PROPS = (("Armour", "armour"), ("Evasion Rating", "evasion"), ("Energy Shield", "es"))


def _calibration(item, base_name):
    """Factors that make the rebuilt item match the real one's displayed numbers exactly (armour,
    evasion, energy shield, physical damage, attack speed). They stay 1.0 when the base data and
    the formulas agree with the game; they only matter if the base table is out of date."""
    key = ("_calib", base_name)
    if key not in item:
        f = {}
        cur = [r[0] for r in _raw_explicit_lines(item)]
        it = _synth_raw(item, base_name, cur)
        props = item.get("props") or {}
        for prop, k in CALIB_PROPS:
            if prop in props:
                a, b = G.avg_range(props[prop]), it["stats"].get(k, 0.0)
                if a > 0 and b > 0:
                    f[k] = a / b
        for prop in ("Physical Damage", "Attacks per Second"):
            if prop in props and prop in it["props"]:
                a, b = G.avg_range(props[prop]), G.avg_range(it["props"][prop])
                if a > 0 and b > 0:
                    f[prop] = a / b
        item[key] = {k: v for k, v in f.items() if abs(v - 1.0) > 1e-9}
    return item[key]


def synth(item, base_name, mod_lines):
    """A parsed-item dict for this base with the given explicit lines. Implicits, runes, enchants,
    quality and base spirit are kept, so the current mods score exactly as on the Gear tab."""
    it = _synth_raw(item, base_name, mod_lines)
    for k, v in _calibration(item, base_name).items():
        if k in it["stats"]:
            it["stats"][k] *= v
        elif k in it["props"]:
            lo_hi = [float(x) * v for x in re.findall(r"\d+(?:\.\d+)?", it["props"][k])]
            it["props"][k] = "-".join(f"{x:.2f}" for x in lo_hi)
    return it


def _synth_raw(item, base_name, mod_lines):
    base = data()["bases"][base_name]
    fixed = _fixed_lines(item)
    lines = list(fixed) + list(mod_lines)
    st = G.stats_from_mods(lines)
    it = {"raw": "synth:" + "|".join(lines), "class": item["class"], "rarity": "Rare", "name": item["name"],
          "base": base_name, "props": {}, "mods": lines, "slot": item["slot"], "stats": st, "corrupted": False}
    p = base.get("p", {})
    q = base_quality(item)
    # Sovereign Alloy: bigger resistance mods on this item
    mag = sum(float(m.group(1)) for l in mod_lines
              for m in [re.match(r"(\d+)% increased explicit resistance modifier magnitudes", l.strip(), re.I)] if m)
    if mag:
        for e in G.ELEMENTS:
            st["res"][e] *= 1 + mag / 100
    # local defences on armour pieces (quality adds to local increased defences)
    if any(k in p for k in ("ar", "ev", "es")):
        inc = {"ar": q, "ev": q, "es": q}
        for l in lines:
            for mm in LOCAL_DEF.finditer(l):
                v, what = float(mm.group(1)), mm.group(2).lower()
                if "armour" in what:
                    inc["ar"] += v
                if "evasion" in what:
                    inc["ev"] += v
                if "energy shield" in what:
                    inc["es"] += v
        st["armour"] = float(_rnd((p.get("ar", 0) + st.get("armour", 0)) * (1 + inc["ar"] / 100)))
        st["evasion"] = float(_rnd((p.get("ev", 0) + st.get("evasion", 0)) * (1 + inc["ev"] / 100)))
        st["es"] = float(_rnd((p.get("es", 0) + st.get("es", 0)) * (1 + inc["es"] / 100)))
    # base spirit (sceptres); local spirit mods scale it
    sp = _spirit_base(item)
    if sp is not None:
        inc = sum(float(m.group(1)) for l in lines for m in SPIRIT_INC.finditer(l))
        flat = sum(float(m.group(1)) for l in lines for m in SPIRIT_FLAT.finditer(l))
        st["spirit"] = float(_rnd((sp + flat) * (1 + inc / 100)))
        it["props"]["Spirit"] = f"{st['spirit']:.0f}"
    # local weapon damage (bows etc.); quality adds to local increased physical damage
    if "pd" in p:
        lo, hi = p["pd"]
        inc_phys = q + sum(float(m.group(1)) for l in lines
                           for m in re.finditer(r"(\d+)% increased physical damage", l, re.I))
        speed = sum(float(m.group(1)) for l in lines
                    for m in [re.match(r"(\d+)% increased attack speed$", l.strip(), re.I)] if m)
        adds = {}
        for l in lines:
            m = re.match(r"adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) (physical|fire|cold|lightning|chaos) damage$",
                         l.strip(), re.I)
            if m:
                k = m.group(3).capitalize()
                a, b = adds.get(k, (0.0, 0.0))
                adds[k] = (a + float(m.group(1)), b + float(m.group(2)))
        pa, pb = adds.pop("Physical", (0.0, 0.0))
        it["props"]["Physical Damage"] = (f"{_rnd((lo + pa) * (1 + inc_phys / 100))}-"
                                          f"{_rnd((hi + pb) * (1 + inc_phys / 100))}")
        for k, (a, b) in adds.items():
            it["props"][f"{k} Damage"] = f"{a:.0f}-{b:.0f}"
        it["props"]["Attacks per Second"] = f"{p.get('aps', 1.2) * (1 + speed / 100):.2f}"
        # local mods must not also count as global
        st["flat_attack"] = 0.0
        st["attack_speed"] = 0.0
    return it


class Scorer:
    """Points of an item compared with what is worn (same model as the Gear tab).
    The worn set and its totals are worked out once; each outcome only scores the swapped-in item."""

    def __init__(self, state, item, base_name):
        self.state, self.item, self.base = state, item, base_name
        self.cache = {}
        self.cur = G.worn_set(state)
        self.base_res, self.target = _base_res(state, self.cur), G.res_target(state)
        self.pa = G.set_profile(self.cur, self.base_res)
        self.pts_a = G.profile_points(self.pa, self.target)
        self.slots = ["Ring 1", "Ring 2"] if item["slot"] == "Ring" else [item["slot"]]

    def _trials(self, it):
        for s in self.slots:
            t = dict(self.cur)
            t[s] = it
            if s == G.PROF["weapon"] and G.blocks_offhand(it):
                t[G.PROF["offhand"]] = None
            if s == G.PROF["offhand"] and G.blocks_offhand(self.cur.get(G.PROF["weapon"])):
                t[G.PROF["weapon"]] = None
            yield t

    def item_score(self, it):
        best = None
        a = self.pa
        for t in self._trials(it):
            b = G.set_profile(t, self.base_res)
            pb = G.profile_points(b, self.target)
            v = sum(pb[k] - self.pts_a[k] for k in pb)
            if a["dmg"] > 0 and b["dmg"] > 0:
                v += G.DMG_PTS * 100 * math.log(b["dmg"] / a["dmg"])
            best = v if best is None else max(best, v)
        return best

    def lines_score(self, mod_lines):
        key = tuple(sorted(mod_lines))
        v = self.cache.get(key)
        if v is None:
            v = self.cache[key] = self.item_score(synth(self.item, self.base, mod_lines))
        return v


def _base_res(state, cur=None):
    """Resistance not from gear. Same result as Gear Scout's gear_base_res: the gear totals cancel out,
    so it's the panel snapshot minus the gear at snapshot time, minus act penalties since."""
    if not state.get("panel"):
        return None
    snap = state["panel"]
    acts_since = state["act"] - snap["act"]
    return {e: snap["res"][e] - snap["gear"].get(e, 0.0) - (0 if e == "Chaos" else G.PENALTY_PER_ACT * acts_since)
            for e in G.ELEMENTS}


# ---------------------------------------------------------------- simulation

def _counts(mods):
    p = sum(1 for m in mods if m["a"] == "p")
    s = sum(1 for m in mods if m["a"] == "s")
    return p, s


def _groups(mods):
    g = set()
    for m in mods:
        if m["mod"]:
            g.update(m["mod"]["g"])
    return g


GENERIC_TAGS = {"damage", "attack", "elemental", "caster", "resource", "defences"}


def _types(mods):
    """Mod types on the item (for Homogenising omens). Broad tags like 'damage' alone don't count."""
    t = set()
    for m in mods:
        if m["mod"]:
            t.update(set(m["mod"].get("tags", [])) - GENERIC_TAGS or set(m["mod"].get("tags", [])))
    return t


def add_choices(mods, rarity, base_name, ilvl, min_lvl=0, side=None, types=None, boost=None):
    """Weighted list of mods an orb could add: [(mod, prob, is_estimate)].
    side: only 'p' or 's' mods (Sinistral/Dextral omens); types: only mods sharing a tag (Homogenising);
    boost: (tag, multiplier) from catalyst quality (Catalysing Exaltation)."""
    mx = MAX_AFFIX.get(rarity, 3)
    p, s = _counts(mods)
    taken = _groups(mods)
    cands = []
    for m, w, est in pool(base_name):
        if m["l"] > ilvl or m["l"] < min_lvl:
            continue
        if side and m["a"] != side:
            continue
        if (m["a"] == "p" and p >= mx) or (m["a"] == "s" and s >= mx):
            continue
        if taken & set(m["g"]):
            continue
        tags = m.get("tags", [])
        if types is not None and not (types & set(tags)):
            continue
        if boost and boost[0] in tags:
            w = w * boost[1]
        cands.append((m, w, est))
    tot = sum(w for _, w, _ in cands)
    return [(m, w / tot, est) for m, w, est in cands] if tot else []


def _as_entry(m, lines=None, des=False):
    return {"lines": lines or render(m["x"]), "mod": m, "a": m["a"], "frac": False, "des": des, "tier": None}


def _lines(mods):
    return [l for m in mods for l in m["lines"]]


def _pick(choices, rng):
    x, acc = rng.random(), 0.0
    for m, pr, est in choices:
        acc += pr
        if x <= acc:
            return m
    return choices[-1][0] if choices else None


def _removable(mods, side=None):
    return [i for i, m in enumerate(mods) if not m["frac"] and (side is None or m["a"] == side)]


NUM = re.compile(r"\d+(?:\.\d+)?")


def _scale_lines(lines, f):
    def sc(mm):
        v = float(mm.group(0)) * f
        return str(int(round(v))) if "." not in mm.group(0) else f"{v:.1f}"
    return [NUM.sub(sc, l) for l in lines]


def _consume_quality(mods, tag, q):
    """Catalysing Exaltation eats the catalyst quality, so the boosted mods lose that boost."""
    if not tag or not q:
        return mods
    out = []
    for m in mods:
        if m["mod"] and tag in m["mod"].get("tags", []):
            m = dict(m, lines=_scale_lines(m["lines"], 1 / (1 + q / 100)))
        out.append(m)
    return out


SAMPLES = 200      # Monte Carlo samples for outcomes with more than one random roll


def outcomes(opt, mods, base_name, ilvl, ctx):
    """[(prob, new mod list, added mod or None)] for one use of an option."""
    kind, mn, fx = opt["kind"], opt.get("min", 0), opt.get("fx", {})
    side = fx.get("side")
    out = []
    if kind in ("trans", "aug", "exalt", "regal"):
        r2 = {"trans": "Magic", "aug": "Magic", "exalt": "Rare", "regal": "Rare"}[kind]
        types = _types(mods) if fx.get("same_type") else None
        boost = None
        base_mods = mods
        if fx.get("catalyse"):
            tag, q = opt["catalyst"]
            boost = (tag, 1 + q * CATALYST_MULT_PER_Q)
            if not opt.get("adds_quality"):
                base_mods = _consume_quality(mods, tag, q)
        ch = add_choices(mods, r2, base_name, ilvl, mn, side, types, boost)
        if not ch:
            return []
        if fx.get("two"):
            rng = random.Random(11)
            for _ in range(SAMPLES):
                a = _pick(ch, rng)
                cur = base_mods + [_as_entry(a)]
                ch2 = add_choices(cur, r2, base_name, ilvl, mn, side, types, boost)
                if not ch2:
                    return []          # no room for the second mod: the omen can't be used here
                b = _pick(ch2, rng)
                out.append((1 / SAMPLES, cur + [_as_entry(b)], None))
            return out
        for m, pr, est in ch:
            out.append((pr, base_mods + [_as_entry(m)], m))
    elif kind == "chaos":
        rem = _removable(mods, side)
        if fx.get("lowest") and rem:
            low = min(mods[i]["mod"]["l"] if mods[i]["mod"] else 0 for i in rem)
            rem = [i for i in rem if (mods[i]["mod"]["l"] if mods[i]["mod"] else 0) == low]
        for i in rem:
            rest = mods[:i] + mods[i + 1:]
            ch = add_choices(rest, "Rare", base_name, ilvl, mn)
            if not ch:
                out.append((1 / len(rem), rest, None))     # nothing high enough can roll: only the removal
            for m, pr, est in ch:
                out.append((pr / len(rem), rest + [_as_entry(m)], m))
    elif kind == "annul":
        rem = _removable(mods, side)
        if fx.get("des_only"):
            rem = [i for i in rem if mods[i]["des"]]
        if fx.get("two"):
            pairs = [(a, b) for k, a in enumerate(rem) for b in rem[k + 1:]]
            for a, b in pairs:
                out.append((1 / len(pairs), [m for i, m in enumerate(mods) if i not in (a, b)], None))
        else:
            for i in rem:
                out.append((1 / len(rem), mods[:i] + mods[i + 1:], None))
    elif kind == "alch":
        rng = random.Random(7)
        ms = fx.get("maxside")
        plan = ([ms] * 3 + [{"p": "s", "s": "p"}[ms]]) if ms else [None] * 4
        for _ in range(SAMPLES):
            cur = []
            for sd in plan:
                ch = add_choices(cur, "Rare", base_name, ilvl, 0, sd)
                if not ch:
                    break
                cur.append(_as_entry(_pick(ch, rng)))
            out.append((1 / SAMPLES, cur, None))
    elif kind == "essence":
        m = opt["essence_mod"]
        if _groups(mods) & set(m["g"]):
            return []
        for pr, e in _essence_variants(m):
            out.append((pr, mods + [e], m))
    elif kind in ("essence_rare", "alloy"):
        # remove a random mod (Crystallisation: only prefixes / suffixes), then add the guaranteed one
        m = opt["essence_mod"]
        rem = _removable(mods, side)
        p, s = _counts(mods)
        if (m["a"] == "p" and p >= 3) or (m["a"] == "s" and s >= 3):
            rem = [i for i in rem if mods[i]["a"] == m["a"]]   # no room: it has to free a slot on that side
        good = [mods[:i] + mods[i + 1:] for i in rem]
        good = [r for r in good if not (_groups(r) & set(m["g"]))]
        for rest in good:
            for pr, e in _essence_variants(m):
                out.append((pr / len(good), rest + [e], m))
    elif kind == "flux":
        out = _flux_outcomes(opt["element"], mods)
    elif kind == "desecrate":
        out = _desecrate_outcomes(opt, mods, base_name, ilvl, ctx)
    return out


ATTR_SPLIT = re.compile(r"Strength, Dexterity or Intelligence", re.I)


def _essence_variants(m):
    """Essence of the Infinite gives one of three attributes; everything else is one outcome."""
    if ATTR_SPLIT.search(m["x"]):
        return [(1 / 3, _as_entry(m, [ATTR_SPLIT.sub(a, l) for l in render(m["x"])]))
                for a in ("Strength", "Dexterity", "Intelligence")]
    return [(1.0, _as_entry(m))]


# ---------------------------------------------------------------- fluxes

RES_LINE = re.compile(r"^\+?(\d+)% to (fire|cold|lightning|chaos) resistance$", re.I)


def _flux_outcomes(target, mods):
    """A Flux turns one random single-element resistance mod of another element into the target element."""
    cands = []
    for i, m in enumerate(mods):
        if len(m["lines"]) != 1 or m["frac"]:
            continue
        mm = RES_LINE.match(m["lines"][0].strip())
        if not mm:
            continue
        el = mm.group(2).capitalize()
        if el == target or el == "Chaos":
            continue
        cands.append((i, float(mm.group(1)), el))
    if not cands:
        return []
    out = []
    by_norm = _by_norm()
    for i, v, el in cands:
        src = mods[i]["mod"]
        tgt = None
        opts = by_norm.get(f"#% to {target.lower()} resistance", [])
        if opts:
            lvl = src["l"] if src else 0
            tgt = min(opts, key=lambda x: (abs(x["l"] - lvl), -x["l"]))
        if target == "Chaos" and tgt:
            # chaos resistance mods are smaller: keep the same place in the tier's range
            r_src = ranges(src["x"])[0] if src else (v, v)
            r_tgt = ranges(tgt["x"])[0]
            frac = 0.5 if r_src[1] == r_src[0] else (v - r_src[0]) / (r_src[1] - r_src[0])
            v = round(r_tgt[0] + frac * (r_tgt[1] - r_tgt[0]))
        line = f"+{int(v)}% to {target} Resistance"
        entry = {"lines": [line], "mod": tgt or src, "a": mods[i]["a"], "frac": False,
                 "des": mods[i]["des"], "tier": mods[i]["tier"]}
        out.append((1 / len(cands), mods[:i] + [entry] + mods[i + 1:], None))
    return out


# ---------------------------------------------------------------- desecration (abyssal bones)

def _bone_kind(base_name):
    c = data()["bases"][base_name]["c"]
    if c in ("Ring", "Amulet", "Belt"):
        return "jewellery"
    if c in ("Helmet", "Body Armour", "Gloves", "Boots", "Shield", "Focus"):
        return "armour"
    return "weapon"


def _des_spawn(m, tags):
    for t, w in m["sw"]:
        if t in tags:
            return w
    return 0


def _lich_pool(base_name, ilvl, side, taken, lich=None):
    tags = set(data()["bases"][base_name]["t"])
    out = []
    for m in data().get("desecrated", []):
        if not m.get("lich") or (lich and m["lich"] != lich):
            continue
        if m["a"] != side or m["l"] > ilvl or (taken & set(m["g"])):
            continue
        if _des_spawn(m, tags) > 0:
            out.append(m)
    return out


def _desecrate_outcomes(opt, mods, base_name, ilvl, ctx):
    """A bone adds a hidden desecrated mod; at the Well of Souls you pick the best of 3 options.
    Options come from the base's normal pool (at or above the bone's minimum level), and from ilvl 65
    (not Gnawed) at least one is an exclusive Lich mod. Lich omens make all three that Lich's mods.
    Abyssal Echoes: one reroll, used when the first three are worse than a typical draw."""
    fx = opt.get("fx", {})
    p, s = _counts(mods)
    sides = [sd for sd, n in (("p", p), ("s", s)) if n < 3]
    if fx.get("side"):
        sides = [sd for sd in sides if sd == fx["side"]]
    if not sides:
        return []
    lich_ok = ilvl >= 65 and not opt["name"].startswith("Gnawed")
    lich = fx.get("lich")
    if lich and not lich_ok:
        return []
    taken = _groups(mods)
    scorer = ctx["scorer"]
    rng = random.Random(23)
    out = []
    plans = {}
    for sd in sides:
        reg = [] if lich else add_choices(mods, "Rare", base_name, ilvl, opt.get("min", 0), sd)
        lp = _lich_pool(base_name, ilvl, sd, taken, lich) if lich_ok else []
        if (lich and not lp) or (not reg and not lp):
            continue
        val = {}
        for m in [m for m, _, _ in reg] + lp:
            e = _as_entry(m, des=True)
            val[m["id"]] = (scorer.lines_score(_lines(mods + [e])), e, m)
        plans[sd] = (reg, lp, val)
    if not plans:
        return []

    def draw(sd):
        reg, lp, val = plans[sd]
        picks = []
        if lich:
            pool_ = list(lp)
            rng.shuffle(pool_)
            picks = pool_[:3]
        else:
            if lp:
                picks.append(rng.choice(lp))
            tries = 0
            while len(picks) < 3 and reg and tries < 30:
                tries += 1
                m = _pick(reg, rng)
                if m not in picks:
                    picks.append(m)
        return max((val[m["id"]] for m in picks), key=lambda x: x[0]) if picks else None

    sds = list(plans)
    thresh = {}
    if fx.get("echoes"):
        for sd in sds:
            vals = [draw(sd) for _ in range(60)]
            vals = [v[0] for v in vals if v]
            thresh[sd] = sum(vals) / len(vals) if vals else None
    for _ in range(SAMPLES):
        sd = rng.choice(sds)
        best = draw(sd)
        if best and fx.get("echoes") and thresh.get(sd) is not None and best[0] < thresh[sd]:
            best = draw(sd) or best
        if best:
            out.append((1 / SAMPLES, mods + [best[1]], best[2]))
    return out


def evaluate(opt, mods, base_name, ilvl, scorer, now, ctx):
    outs = outcomes(opt, mods, base_name, ilvl, ctx)
    if not outs:
        return None
    tot = sum(pr for pr, _, _ in outs)
    better = worse = ev = upg = 0.0
    hi = None
    hits = {}
    for pr, new, added in outs:
        pr /= tot
        sc = scorer.lines_score(_lines(new))
        d = sc - now
        hi = d if hi is None else max(hi, d)
        ev += pr * d
        if d >= GOOD_PTS:
            better += pr
        elif d <= -DIFF:
            worse += pr
        if sc >= G.UP_PTS:
            upg += pr
        if added is not None and d >= GOOD_PTS and opt["kind"] not in ("essence", "essence_rare", "alloy"):
            key = re.sub(r"\(\s*-?\d+(?:\.\d+)?\s*[-—–]\s*-?\d+(?:\.\d+)?\s*\)", "#", added["x"]).replace("\n", ", ")
            hits[key] = hits.get(key, 0) + pr
    cost = opt["cost"]
    return {"better": better, "worse": worse, "ev": ev, "upgrade": upg, "hits": hits, "max": hi,
            "cost": cost, "net": ev - cost * worth()}


# ---------------------------------------------------------------- options

SHIELD_KEY = {"str_shield": "TowerShield", "str_dex_shield": "Targe", "str_int_shield": "CrestShield",
              "dex_shield": "Buckler", "dex_int_shield": "Buckler"}


def essence_class(base_name):
    base = data()["bases"][base_name]
    if base["c"] == "Shield":
        return next((v for k, v in SHIELD_KEY.items() if k in base["t"]), "TowerShield")
    return base["c"]


def essences_for(base_name):
    """[(essence, mod)] for every essence that does something on this base."""
    cls = essence_class(base_name)
    by_id = data()["by_id"]
    out = []
    for e in data()["essences"]:
        mid = e["mods"].get(cls)
        if mid and mid in by_id:
            out.append((e, by_id[mid]))
    return out


def alloys_for(base_name):
    cls = essence_class(base_name)
    by_id = data()["by_id"]
    return [(a, by_id[a["mods"][cls]]) for a in data().get("alloys", []) if cls in a["mods"] and a["mods"][cls] in by_id]


def _omen_combos(kind, ctx):
    """Every allowed set of omens for this craft: [(names, effects)]. One omen per effect."""
    by_key = {}
    for name, (kinds, key, val) in OMENS.items():
        if kind in kinds:
            if key == "catalyse" and not ctx.get("catalyst"):
                continue
            if key == "des_only" and not ctx.get("has_des"):
                continue
            by_key.setdefault(key, []).append((name, val))
    combos = [((), {})]
    for key, choices in by_key.items():
        combos = combos + [(names + (n,), dict(fx, **{key: v})) for names, fx in combos for n, v in choices]
    return combos


def item_quality(item):
    """(mod tag, quality) from catalyst quality on a ring or amulet, else None."""
    m = re.search(r"Quality \(([A-Za-z ]+?) Modifiers\):\s*\+?(\d+)%", item.get("raw", ""))
    if not m:
        return None
    word = m.group(1).lower()
    for k, (cat, tag) in CATALYSTS.items():
        if k in word:
            return (tag, float(m.group(2)))
    return None


def options(rarity, mods, base_name, ilvl, item, ctx):
    """Every craft that can be done next on this item, with its cost in Exalted Orbs."""
    opts = []
    for name, need, kind, mn in CURRENCIES:
        if kind == "fracture" or (need != "Any" and need != rarity) or (mn and ilvl < mn):
            continue
        if kind == "annul" and (rarity == "Normal" or not mods):
            continue
        for names, fx in _omen_combos(kind, ctx):
            label = name + "".join(f" + {n}" for n in names)
            o = {"name": label, "kind": kind, "min": mn, "fx": fx, "omens": names,
                 "cost": price(name) + sum(price(n) for n in names), "root": name}
            if fx.get("catalyse"):
                o["catalyst"] = ctx["catalyst"]
            opts.append(o)
        # rings and amulets without catalyst quality: catalysts first, then a catalysing exalt
        if kind == "exalt" and not ctx.get("catalyst") and data()["bases"][base_name]["c"] in ("Ring", "Amulet"):
            n_cat = float(setting("catalysts_for_20_quality"))
            for word, (cat, tag) in CATALYSTS.items():
                opts.append({"name": f"{cat} x{n_cat:g} (to 20% quality) + Omen of Catalysing Exaltation + {name}",
                             "kind": kind, "min": mn, "fx": {"catalyse": True}, "catalyst": (tag, CATALYST_FULL),
                             "adds_quality": True, "root": name, "omens": ("Omen of Catalysing Exaltation",),
                             "cost": price(name) + price("Omen of Catalysing Exaltation") + n_cat * price(cat)})
    for e, m in essences_for(base_name):
        if e["tier"] in ("perfect", "corrupted"):
            if rarity != "Rare":
                continue
            for names, fx in _omen_combos("essence_rare", ctx):
                opts.append({"name": e["name"] + "".join(f" + {n}" for n in names), "kind": "essence_rare",
                             "essence_mod": m, "fx": fx, "omens": names, "root": e["name"],
                             "cost": price(e["name"]) + sum(price(n) for n in names)})
        elif rarity == "Magic":
            opts.append({"name": e["name"], "kind": "essence", "essence_mod": m, "cost": price(e["name"]),
                         "root": e["name"]})
    if rarity == "Rare":
        for a, m in alloys_for(base_name):
            for names, fx in _omen_combos("alloy", ctx):
                opts.append({"name": a["name"] + "".join(f" + {n}" for n in names), "kind": "alloy",
                             "essence_mod": m, "fx": fx, "omens": names, "root": a["name"],
                             "cost": price(a["name"]) + sum(price(n) for n in names)})
        if not ctx.get("has_des"):
            bk = _bone_kind(base_name)
            for bname, kind_, max_il, min_l in BONES:
                if kind_ != bk or (max_il and ilvl > max_il):
                    continue
                for names, fx in _omen_combos("desecrate", ctx):
                    opts.append({"name": bname + "".join(f" + {n}" for n in names), "kind": "desecrate",
                                 "min": min_l, "fx": fx, "omens": names, "root": bname,
                                 "cost": price(bname) + sum(price(n) for n in names)})
    if rarity in ("Magic", "Rare"):
        for fname, el in FLUXES.items():
            opts.append({"name": fname, "kind": "flux", "element": el, "cost": price(fname), "root": fname})
    return opts


def _upper_bound(opt, base_results):
    """Best possible change for an omen version, from the plain version's best outcome."""
    r = base_results.get(opt.get("root"))
    if r is None or not opt.get("omens"):
        return None
    hi = max(r["max"], 0.0)
    if opt["fx"].get("two") or opt["fx"].get("catalyse"):
        hi *= 2.0          # two mods, or a much likelier good mod: allow for it
    return hi


# ---------------------------------------------------------------- advice

SHOW_OPTIONS = 10


def analyse(item, state):
    """Everything the Crafting tab shows, as [(text, tag)] lines."""
    out = []
    if not item:
        return [("Copy an item (Ctrl+Alt+C is best) to analyze it.", "dim")]
    if (item.get("class") or "").lower() == "charms":
        return charm_view(item)
    if item["slot"] in ("Unusable", "Crossbow") or item["slot"] not in G.SET_SLOTS + ["Ring"]:
        return [(f"{item['name']}", "head"), (f"{G.PROF['title']} doesn't use {item['class'] or 'this'}.", "bad")]
    if item.get("rarity") == "Unique":
        return [(item["name"], "head"), ("Uniques can't be crafted with these orbs.", "dim")]
    base_name = find_base(item)
    if not base_name:
        return [(item["name"], "head"), ("I don't recognize this base type.", "bad")]
    reload_prices()
    ilvl = item_level(item)
    rarity = item.get("rarity", "Normal")
    mods = read_mods(item, base_name, ilvl)
    scorer = Scorer(state, item, base_name)
    now = scorer.lines_score(_lines(mods))

    mx = MAX_AFFIX.get(rarity, 0)
    p, s = _counts(mods)
    unknown = [m for m in mods if m["mod"] is None]
    out.append((f"{item['name']}", "head"))
    out.append((f"{base_name}  ·  item level {ilvl}  ·  {rarity}", "dim"))
    if mx:
        out.append((f"Prefixes {p}/{mx}   Suffixes {s}/{mx}", "gold"))
    if item.get("corrupted"):
        out.append(("Corrupted: can't be crafted further.", "bad"))
        return out
    cat = item_quality(item)
    if cat:
        out.append((f"Catalyst quality: {cat[1]:g}% {cat[0]} (Omen of Catalysing Exaltation uses it)", "dim"))

    # value of each mod
    if mods:
        out.append(("", None))
        out.append(("MODS  (points each mod is worth to you)", "gold"))
        full = _lines(mods)
        for i, m in enumerate(mods):
            without = _lines(mods[:i] + mods[i + 1:])
            v = scorer.lines_score(full) - scorer.lines_score(without)
            m["value"] = v
            tag = "good" if v >= GOOD_PTS else "bad" if v < 2 else "mid"
            aff = {"p": "P", "s": "S"}.get(m["a"], "?")
            tier = f"T{m['tier']}" if m["tier"] else ""
            flags = (" fractured" if m["frac"] else "") + (" desecrated" if m["des"] else "")
            out.append((f"{aff} {tier:>3}  {' / '.join(m['lines'])}   {_sgn(v)}{flags}", tag))
        if unknown:
            out.append(("  ? = couldn't identify; use Ctrl+Alt+C for exact prefix/suffix and tiers", "dim"))
    out.append((f"Item now: {_sgn(now)} points vs what you wear", "good" if now >= G.UP_PTS else None))

    # simulate every orb, omen combination, essence, alloy, bone and flux that can be used
    ctx = {"scorer": scorer, "catalyst": cat, "has_des": any(m["des"] for m in mods)}
    opts = options(rarity, mods, base_name, ilvl, item, ctx)
    plain = [o for o in opts if not o.get("omens")]
    omened = [o for o in opts if o.get("omens")]
    results, base_results, skipped = [], {}, 0
    w = worth()
    for opt in plain:
        r = evaluate(opt, mods, base_name, ilvl, scorer, now, ctx)
        if r:
            results.append((opt, r))
            base_results[opt["name"]] = r
    for opt in omened:
        ub = _upper_bound(opt, base_results)
        if ub is not None and ub - opt["cost"] * w <= 0:
            skipped += 1           # can't pay for itself even if the best outcome is guaranteed
            continue
        r = evaluate(opt, mods, base_name, ilvl, scorer, now, ctx)
        if r:
            results.append((opt, r))
    results.sort(key=lambda x: (-x[1]["net"], x[1]["cost"]))

    pot, code = potential(item, mods, rarity, base_name, ilvl, scorer, now, results, ctx)
    out += pot

    out.append(("", None))
    out.append((f"IF YOU CRAFT IT: next step, best value first  (1 Exalted Orb = {G.fmt(w)} points; "
                f"change in prices.json)", "gold"))
    out += price_source_lines()
    for opt, r in results[:SHOW_OPTIONS]:
        tag = "good" if r["net"] > 1 and r["better"] >= 0.2 else "bad" if r["net"] < -1 else "mid"
        upg = f"  upgrade {r['upgrade']:.0%}" if now < G.UP_PTS else ""
        out.append((f"{opt['name']}", tag))
        if opt["kind"] == "essence_rare":
            side = {"p": "prefix", "s": "suffix"}.get((opt.get("fx") or {}).get("side"))
            out.append((f"    works on Rare items: removes one random {side or 'mod'}, then adds its own "
                        "(Lesser, normal and Greater essences only work on Magic items)", "dim"))
        out.append((f"    helps {r['better']:.0%}  hurts {r['worse']:.0%}{upg}  avg {_sgn(r['ev'])}"
                    f"  ·  costs {fmt_cost(r['cost'])}  ·  worth it {_sgn(r['net'])}", tag))
    rest = results[SHOW_OPTIONS:]
    if rest or skipped:
        pos = sum(1 for _, r in rest if r["net"] > 0)
        n = len(rest) + skipped
        out.append((f"  {n} more options ranked lower"
                    + (f" ({pos} still worth their cost)" if pos else ", none worth their cost"), "dim"))
    frac = _fracture_line(rarity, mods)
    if frac:
        out.append(frac)

    out.append(("", None))
    if code in ("NO", "ALREADY GOOD"):
        out.append(("STOP: not worth crafting on (see WORTH CRAFTING? above). The list is there if you "
                    "want to try anyway.", "mid" if code == "NO" else "good"))
    else:
        out += verdict(item, rarity, mods, now, results, mx)
    best = results[0] if results else None
    if best and best[1]["hits"] and best[1]["net"] > 0:
        out.append(("", None))
        out.append((f"Most likely good rolls from {best[0]['name']}:", "gold"))
        for n, pr in sorted(best[1]["hits"].items(), key=lambda kv: -kv[1])[:6]:
            out.append((f"  {pr:5.1%}  {n}", "good"))
    if rarity == "Normal":
        out += essence_preview(item, base_name, scorer)
    out.append(("", None))
    out.append(("Odds use Krakenbul's patch 0.4 weight sheet; mods new since then use a guessed weight. "
                "Desecration options assume every eligible mod is equally likely to be offered. "
                "Prices come from poe.ninja when it can be reached (set your own under \"overrides\" in prices.json). "
                "Treat it all as estimates.", "dim"))
    return out


def charm_view(item):
    """Charms: Gear Scout's points don't cover charm mods, so show what can roll and how likely."""
    out = [(item["name"], "head")]
    ilvl = item_level(item)
    rarity = item.get("rarity", "Normal")
    out.append((f"Charm  ·  item level {ilvl}  ·  {rarity}", "dim"))
    mods = data().get("charm_mods", [])
    have = set()
    for l in item.get("mods", []):
        n = norm(l)
        for m in mods:
            if m["n"] == n:
                have.add(m["a"])
    out.append(("", None))
    out.append(("Charms only go Magic (one prefix, one suffix). Gear Scout can't score charm mods,", "dim"))
    out.append(("so here are the odds of each mod from a Transmute / Augment:", "dim"))
    for side, label in (("p", "PREFIXES"), ("s", "SUFFIXES")):
        if side in have:
            out.append((f"{label}: already has one", "dim"))
            continue
        best = {}
        for m in mods:
            if m["a"] != side or m["l"] > ilvl:
                continue
            key = re.sub(r"\(\s*-?\d+(?:\.\d+)?\s*[-—–]\s*-?\d+(?:\.\d+)?\s*\)", "#", m["x"]).replace("\n", ", ")
            key = re.sub(r"\d+(?:\.\d+)?", "#", key)
            tot, top = best.get(key, (0, None))
            best[key] = (tot + m["w"], m if (not top or m["l"] > top["l"]) else top)
        tot = sum(v[0] for v in best.values())
        if not tot:
            continue
        out.append((label, "gold"))
        for key, (wt, top) in sorted(best.items(), key=lambda kv: -kv[1][0]):
            out.append((f"  {wt / tot:5.1%}  {' / '.join(render(top['x']))}  (best tier at this item level)", None))
    return out


def _fracture_line(rarity, mods):
    if rarity != "Rare":
        return None
    fr = [m for m in mods if not m["frac"] and not m["des"]]
    if len(fr) < 4 or any(m["frac"] for m in mods):
        return None
    good = [m for m in fr if m.get("value", 0) >= GOOD_PTS]
    return (f"Fracturing Orb ({fmt_cost(price('Fracturing Orb'))}): {len(good) / len(fr):.0%} locks a good mod, "
            f"{1 - len(good) / len(fr):.0%} locks a weak one", "dim")


def essence_preview(item, base_name, scorer):
    """For white bases: which essences add the most for you, and what they cost."""
    empty = scorer.lines_score([])
    rows = []
    seen = set()
    for e, m in essences_for(base_name):
        if e["tier"] in ("perfect", "corrupted"):
            continue
        v = sum(pr * (scorer.lines_score(ent["lines"]) - empty) for pr, ent in _essence_variants(m))
        key = (e["type"], e["tier"])
        if key in seen:
            continue
        seen.add(key)
        rows.append((v - price(e["name"]) * worth(), v, e, m))
    rows = [r for r in rows if r[1] >= GOOD_PTS]
    if not rows:
        return []
    rows.sort(key=lambda r: -r[0])
    out = [("", None), ("ESSENCES for this base  (guaranteed mod, points it's worth, cost)", "gold")]
    for net, v, e, m in rows[:5]:
        out.append((f"  {e['name']}: {' / '.join(render(m['x']))}   +{G.fmt(v)}  ·  {fmt_cost(price(e['name']))}",
                    "good" if net > 0 else "mid"))
    out.append(("  Essences turn a Magic item Rare and add their mod. Transmute (and Augment) first.", "dim"))
    return out


def verdict(item, rarity, mods, now, results, mx):
    lines = []
    good = [m for m in mods if m.get("value", 0) >= GOOD_PTS]
    p, s = _counts(mods)
    full = rarity == "Rare" and p >= mx and s >= mx
    best = results[0] if results else None
    bopt, br = best if best else (None, None)

    if rarity == "Normal":
        if bopt and bopt["kind"] == "alch":
            lines.append((f"START: {bopt['name']}", "good"))
        else:
            lines.append(("START: Transmute, then Augment, then a Regal or an Essence", "good"))
        tr = next((r for o, r in results if o["name"] == "Orb of Transmutation"), None)
        if tr:
            lines.append((f"A Transmute gives something useful {tr['better']:.0%} of the time.", None))
        al = next((r for o, r in results if o["name"] == "Orb of Alchemy"), None)
        if al:
            lines.append((f"An Alchemy lands an upgrade {al['upgrade']:.0%} of the time "
                          f"(average {_sgn(al['ev'])} points, {fmt_cost(al['cost'])}).", None))
        lines.append(("For a guaranteed mod instead: Transmute, then one of the essences below.", "dim"))
        return lines

    if now >= G.UP_PTS and (not best or br["net"] <= 0 or br["worse"] >= 0.35):
        lines.append(("DONE: use it. It's already an upgrade.", "good"))
        if best and br["net"] <= 0:
            lines.append((f"The best next step ({bopt['name']}) isn't worth what it costs.", "dim"))
        elif best:
            lines.append((f"The best next step ({bopt['name']}) is {br['worse']:.0%} likely to make it worse.", "dim"))
        return lines

    if rarity == "Rare" and len(mods) >= 4 and len(good) <= 1 and (not best or br["net"] <= 0):
        lines.append((f"BRICKED: {len(mods) - len(good)} of {len(mods)} mods are useless to you.", "bad"))
        lines.append(("Nothing fixes it for less than it costs. Start over on a fresh base.", "dim"))
        return lines

    if best and br["net"] > 0:
        lines.append((f"KEEP CRAFTING: use {bopt['name']}", "good"))
        tail = (f"; {br['upgrade']:.0%} chance it ends up an upgrade over what you wear"
                if now < G.UP_PTS else "")
        lines.append((f"{br['better']:.0%} chance to help, {br['worse']:.0%} to hurt{tail}. "
                      f"Costs {fmt_cost(br['cost'])} for about {_sgn(br['ev'])} points.", None))
        if br["worse"] < 0.05 and now >= G.UP_PTS:
            lines.append(("It's already an upgrade and this can't remove anything, so there's little risk.", "dim"))
        if bopt["kind"] == "desecrate":
            lines.append(("Then take it to the Well of Souls and pick the best of the three options.", "dim"))
        return lines

    if full and now < 0:
        lines.append(("BRICKED: full, worse than what you wear, and nothing fixes it for its cost. Vendor it.", "bad"))
    elif len(good) == 0 and rarity == "Rare":
        lines.append(("BRICKED: no useful mods and nothing fixes it for its cost. Vendor it.", "bad"))
    else:
        lines.append(("STOP: every next step costs more than it's likely to gain.", "mid"))
    return lines


# ---------------------------------------------------------------- is this item worth crafting on?

NEXT_RARITY = {"trans": "Magic", "regal": "Rare", "alch": "Rare", "essence": "Rare"}
ROLLOUT_STEPS = 8          # most crafts this plans in a row
ROLLOUT_TIME = 2.5         # seconds spent simulating (this item + a fresh base)
PREFERRED_DEF = {"deadeye": "ev", "lich": "es", "arc": "es"}
DEF_NAME = {"ar": "armour", "ev": "evasion", "es": "energy shield"}
DEF_OF_PROFILE = {"life_evasion": "ev", "life_armour": "ar", "es": "es"}    # hybrids: any defense base


def preferred_def(build=None):
    """The defense a build wants on armor bases ("ar" / "ev" / "es"), or None for hybrid builds.
    Shipped builds by name; a custom build from its profile's defense."""
    if build in PREFERRED_DEF:
        return PREFERRED_DEF[build]
    prof = getattr(G, "PROFILE", None) if G is not None else None
    if prof and (build is None or build == prof.get("id")):
        return DEF_OF_PROFILE.get(prof.get("defense"))
    return None


def _sample(outs, rng):
    x, acc = rng.random() * sum(p for p, _, _ in outs), 0.0
    for p, new, _ in outs:
        acc += p
        if x <= acc:
            return new
    return outs[-1][1]


def _rollout(mods, rarity, base_name, ilvl, scorer, ctx, allowed, rng, cache):
    """Craft the item the way the advisor would: best 'worth it' option each step, a random outcome,
    until nothing left is worth its cost. Returns (final points, total cost, steps)."""
    cost, steps = 0.0, 0
    w = worth()
    while steps < ROLLOUT_STEPS:
        now = scorer.lines_score(_lines(mods))
        key = (rarity, tuple(sorted(_lines(mods))), tuple(m["frac"] for m in mods))
        best = cache.get(key)
        if best is None:
            best = (None, 0.0)
            c2 = dict(ctx, has_des=any(m["des"] for m in mods), catalyst=None)
            for o in options(rarity, mods, base_name, ilvl, None, c2):
                if o["name"] not in allowed and o["kind"] not in ("trans", "aug", "regal", "exalt", "essence", "alch"):
                    continue
                if o.get("omens") and o["name"] not in allowed:
                    continue
                r = evaluate(o, mods, base_name, ilvl, scorer, now, c2)
                if r and r["net"] > best[1]:
                    best = (o, r["net"])
            cache[key] = best
        opt = best[0]
        if opt is None:
            break
        outs = outcomes(opt, mods, base_name, ilvl, dict(ctx, has_des=any(m["des"] for m in mods), catalyst=None))
        if not outs:
            break
        mods = _sample(outs, rng)
        rarity = NEXT_RARITY.get(opt["kind"], rarity)
        cost += opt["cost"]
        steps += 1
        if cost * w > 400 + 50 * steps:      # runaway safety
            break
    return scorer.lines_score(_lines(mods)), cost, steps


def _simulate(mods, rarity, base_name, ilvl, scorer, ctx, allowed, seconds, seed):
    rng = random.Random(seed)
    cache, runs = {}, []
    t0 = time.time()
    while len(runs) < 60 and (len(runs) < 8 or time.time() - t0 < seconds):
        runs.append(_rollout(list(mods), rarity, base_name, ilvl, scorer, ctx, allowed, rng, cache))
    finals = sorted(r[0] for r in runs)
    costs = sorted(r[1] for r in runs)
    n = len(runs)
    return {"n": n, "final": sum(finals) / n, "cost": sum(costs) / n,
            "cost90": costs[min(n - 1, int(n * 0.9))], "low": finals[n // 5], "high": finals[(4 * n) // 5],
            "upgrade": sum(1 for f in finals if f >= G.UP_PTS) / n, "steps": sum(r[2] for r in runs) / n}


def _ceiling(mods, base_name, ilvl, scorer, keep):
    """Best item reachable by filling the open slots with the best mods for you (greedy).
    keep=False: only fractured mods stay (as if you rebuilt the item)."""
    cur = [m for m in mods if keep or m["frac"]]
    while True:
        p, s = _counts(cur)
        if p >= 3 and s >= 3:
            break
        best, best_v = None, scorer.lines_score(_lines(cur))
        for m, w, e in pool(base_name):
            if m["l"] > ilvl or (_groups(cur) & set(m["g"])) or (m["a"] == "p" and p >= 3) or (m["a"] == "s" and s >= 3):
                continue
            v = scorer.lines_score(_lines(cur + [_as_entry(m)]))
            if v > best_v:
                best, best_v = m, v
        if best is None:
            break
        cur = cur + [_as_entry(best)]
    return scorer.lines_score(_lines(cur)), cur


def _ilvl_limits(mods, base_name, ilvl, scorer, now):
    """Mods that would be worth a lot more at a higher item level."""
    best_ok, best_any = {}, {}
    for m, w, e in pool(base_name):
        if _groups(mods) & set(m["g"]):
            continue
        v = scorer.lines_score(_lines(mods + [_as_entry(m)])) - now
        g = m["g"][0] if m["g"] else m["id"]
        tgt = best_ok if m["l"] <= ilvl else best_any
        if g not in tgt or v > tgt[g][0]:
            tgt[g] = (v, m)
    out = []
    for g, (v_hi, m_hi) in best_any.items():
        v_ok = best_ok.get(g, (0.0, None))[0]
        if v_hi - v_ok >= GOOD_PTS and v_hi >= GOOD_PTS:
            name = re.sub(r"\(\s*-?\d+(?:\.\d+)?\s*[-—–]\s*-?\d+(?:\.\d+)?\s*\)", "#", m_hi["x"]).split("\n")[0]
            out.append((v_hi - v_ok, name, m_hi["l"]))
    out.sort(key=lambda x: -x[0])
    return out[:2]


def _req(name, x):
    lvl = x.get("lvl", 0)
    return f" (needs level {lvl})" if lvl else ""


def _base_note(base_name, ilvl):
    """Is there a clearly better base of the same kind at this item level?"""
    bases = data()["bases"]
    b = bases[base_name]
    p = b.get("p", {})
    same = [(n, x) for n, x in bases.items() if x["c"] == b["c"] and x.get("lvl", 0) <= max(ilvl, b.get("lvl", 0))
            and not n.startswith(("Runeforged", "Runemastered"))]
    if "pd" in p:
        dps = lambda x: (sum(x["p"]["pd"]) / 2) * x["p"].get("aps", 1.2) if "pd" in x.get("p", {}) else 0
        best = max(same, key=lambda nx: dps(nx[1]), default=None)
        if best and best[0] != base_name and dps(best[1]) > dps(b) * 1.15:
            return (f"Base: {best[0]}{_req(*best)} hits {dps(best[1]) / max(dps(b), 0.1) - 1:.0%} harder "
                    f"before mods and can drop at this item level.", "mid")
        return ("Base: as strong as any base of this type you can get at this level.", "dim")
    if b["c"] == "Sceptre" and G.PROF.get("offhand_type") == "focus":
        return (f"Base: a sceptre; {G.PROF['title']} uses a focus in the off hand (energy shield + "
                f"spell mods), so craft on a focus instead.", "bad")
    want = preferred_def(G.BUILD)
    if want and any(k in p for k in ("ar", "ev", "es")):
        if want not in p:
            has = " and ".join(DEF_NAME[k] for k in ("ar", "ev", "es") if k in p)
            return (f"Base: gives {has}; {G.PROF['title']} gets more from {DEF_NAME[want]} bases.", "mid")
        best = max((nx for nx in same if want in nx[1].get("p", {}) and len(nx[1]["p"]) == len(p)),
                   key=lambda nx: nx[1]["p"][want], default=None)
        if best and best[0] != base_name and best[1]["p"][want] > p[want] * 1.25:
            return (f"Base: {best[0]}{_req(*best)} has {best[1]['p'][want] / p[want] - 1:.0%} more "
                    f"{DEF_NAME[want]} and can drop at this item level.", "mid")
    return None


def potential(item, mods, rarity, base_name, ilvl, scorer, now, results, ctx):
    """'Is this worth crafting on?' as [(text, tag)] lines."""
    w = worth()
    out = [("", None), ("WORTH CRAFTING?", "gold")]
    ceil_keep, _ = _ceiling(mods, base_name, ilvl, scorer, keep=True)
    allowed = {o["name"] for o, r in results[:8] if r["net"] > 0}
    budget = ROLLOUT_TIME * (0.6 if rarity != "Normal" else 1.0)
    sim = _simulate(mods, rarity, base_name, ilvl, scorer, ctx, allowed, budget, 31)
    fresh = None
    base_cost = float(setting("White base"))
    if rarity != "Normal":
        fresh = _simulate([m for m in mods if False], "Normal", base_name, ilvl, scorer, ctx, set(),
                          ROLLOUT_TIME - budget, 47)
        fresh["cost"] += base_cost
    u_this = sim["final"] - sim["cost"] * w
    u_fresh = fresh["final"] - fresh["cost"] * w if fresh else None
    gain = sim["final"] - now

    # the decision
    if now >= G.UP_PTS and gain - sim["cost"] * w < GOOD_PTS:
        verdict = ("ALREADY GOOD: use it as it is. Crafting more isn't worth the currency.", "good")
    elif ceil_keep < G.UP_PTS and (u_fresh is None or fresh["upgrade"] < 0.15):
        verdict = (f"NO: even perfect rolls on the open slots only reach {_sgn(ceil_keep)} points, "
                   f"so it can't beat what you wear. Look for a better base or a different slot.", "bad")
    elif u_fresh is not None and u_fresh > u_this + GOOD_PTS and fresh["upgrade"] >= sim["upgrade"]:
        verdict = (f"NO, START FRESH: a white {base_name} crafted the same way does better "
                   f"(about {_sgn(fresh['final'])} points vs {_sgn(sim['final'])}).", "bad")
    elif ceil_keep < G.UP_PTS:
        verdict = (f"NO: even perfect rolls on the open slots only reach {_sgn(ceil_keep)} points.", "bad")
    elif gain - sim["cost"] * w > 0 and sim["upgrade"] >= 0.25:
        verdict = (f"YES: worth crafting. About {sim['upgrade']:.0%} of the time it ends as an upgrade "
                   f"over what you wear.", "good")
    elif gain - sim["cost"] * w > 0:
        verdict = (f"MAYBE: it usually gets better, but only ends as an upgrade {sim['upgrade']:.0%} of the time.",
                   "mid")
    else:
        verdict = ("NO: the crafts it needs cost more than they're likely to add.", "bad")
    out.append(verdict)
    code = verdict[0].split(":")[0].split(",")[0]

    out.append((f"  Ceiling (best rolls on the open slots): {_sgn(ceil_keep)} points   now: {_sgn(now)}", None))
    if sim["steps"] < 0.05:
        out.append(("  At your prices nothing is worth doing to it.", None))
    else:
        out.append((f"  Crafting it {sim['n']} times the advisor's way: ends around {_sgn(sim['final'])} "
                    f"(most land {_sgn(sim['low'])} to {_sgn(sim['high'])}), upgrade {sim['upgrade']:.0%} of the time,",
                    None))
        out.append((f"  about {sim['steps']:.1f} crafts costing {fmt_cost(sim['cost'])} on average "
                    f"({fmt_cost(sim['cost90'])} or less 9 times in 10).", None))
    if fresh:
        out.append((f"  A fresh white {base_name} instead: around {_sgn(fresh['final'])}, upgrade "
                    f"{fresh['upgrade']:.0%} of the time, about {fmt_cost(fresh['cost'])}.", "dim"))
    note = _base_note(base_name, ilvl)
    if note:
        out.append(("  " + note[0], note[1]))
    for loss, name, lvl in _ilvl_limits(mods, base_name, ilvl, scorer, now):
        out.append((f"  Item level {ilvl} holds back {name}: the best tier needs item level {lvl} "
                    f"(worth about {G.fmt(loss)} more points).", "mid"))
    out.append(("  Simulated with the prices below; luck varies, these are averages.", "dim"))
    return out, code
