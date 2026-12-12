"""
Path of Building (PoE2) import for Gear Scout.

Takes a PoB share link (pobb.in, poe.ninja, Maxroll, pob.codes, poe2db, pastebin, rentry) or a raw
PoB export code, and turns it into Gear Scout's saved gear and resistance numbers:
- every equipped item (active item set) is rebuilt as in-game copy text, so Gear Scout reads it
  exactly like an item you copied with Ctrl+C
- resistances (uncapped, from PoB's sidebar) and the act (from PoB's "Elemental Resistance penalty")
"""
import base64
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
import zlib

# (link pattern, raw download URL) - same list Path of Building itself uses
SITES = [
    (r"pobb\.in/(?:pob/)?([\w-]+)", "https://pobb.in/pob/{}"),
    (r"poe2?\.ninja/(?:poe2/)?pob/(?:raw/)?([\w-]+)", "https://poe.ninja/poe2/pob/raw/{}"),
    (r"maxroll\.gg/poe2/pob/([\w-]+)", "https://maxroll.gg/poe2/api/pob/{}"),
    (r"pob\.codes/b/([\w-]+)", "https://api.pob.codes/{}/raw"),
    (r"poe2db\.tw/pob/([\w-]+)", "https://poe2db.tw/pob/{}/raw"),
    (r"pastebin\.com/(?:raw/)?(\w+)", "https://pastebin.com/raw/{}"),
    (r"pastebinp\.com/(?:raw/)?(\w+)", "https://pastebinp.com/raw/{}"),
    (r"rentry\.co/(\w+)", "https://rentry.co/paste/{}/raw"),
]

# PoB slot -> Gear Scout slot (weapon slots depend on the build profile)
ARMOUR_SLOTS = {"Helmet": "Helmet", "Body Armour": "Body Armour", "Gloves": "Gloves", "Boots": "Boots",
                "Belt": "Belt", "Amulet": "Amulet", "Ring 1": "Ring 1", "Ring 2": "Ring 2",
                "Charm 1": "Charm 1", "Charm 2": "Charm 2", "Charm 3": "Charm 3"}

CATALYST_WORD = {"Flesh": "Life", "Neural": "Mana", "Carapace": "Defence", "Uul-Netol's": "Physical",
                 "Xoph's": "Fire", "Tul's": "Cold", "Esh's": "Lightning", "Chayula's": "Chaos",
                 "Reaver": "Attack", "Sibilant": "Caster", "Skittering": "Speed", "Adaptive": "Attribute",
                 "Necrotic": "Minion"}
CATALYST_TAGS = {"Life": {"life"}, "Mana": {"mana"}, "Defence": {"defences", "armour", "evasion", "energy_shield"},
                 "Physical": {"physical"}, "Fire": {"fire"}, "Cold": {"cold"}, "Lightning": {"lightning"},
                 "Chaos": {"chaos"}, "Attack": {"attack"}, "Caster": {"caster"}, "Speed": {"speed"},
                 "Attribute": {"attribute"}, "Minion": {"minion"}}

ELEMENTS = ["Fire", "Cold", "Lightning", "Chaos"]


class ImportError_(Exception):
    pass


# ---------------------------------------------------------------- getting the build XML

def _download(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Path of Building/2.0 (Gear Scout)",
                                               "Accept": "text/plain, */*"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.read().decode("utf-8", "replace").strip()
    except Exception as e:
        raise ImportError_(f"Couldn't download the build ({e}). Check the link, or paste the code "
                           f"from PoB's Import/Export tab instead.")


def decode_code(code):
    """PoB export code (URL-safe base64 of zlib-compressed XML) -> XML text."""
    code = re.sub(r"\s+", "", code)
    code = code.replace("-", "+").replace("_", "/")
    code += "=" * (-len(code) % 4)
    try:
        raw = base64.b64decode(code)
    except Exception:
        raise ImportError_("That doesn't look like a Path of Building code or link.")
    for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS, zlib.MAX_WBITS | 32):
        try:
            return zlib.decompress(raw, wbits).decode("utf-8", "replace")
        except Exception:
            continue
    raise ImportError_("That doesn't look like a Path of Building code or link.")


def get_xml(text):
    """Link, code or XML -> (XML text, where it came from)."""
    text = (text or "").strip()
    if not text:
        raise ImportError_("Paste a Path of Building link or code first.")
    if text.startswith("<"):
        return text, "pasted XML"
    for pat, url in SITES:
        m = re.search(pat, text)
        if m and ("http" in text or "." in text.split("/")[0]):
            body = _download(url.format(m.group(1)))
            if body.startswith("<"):
                return body, url.format(m.group(1))
            return decode_code(body), url.format(m.group(1))
    if re.match(r"^https?://", text):
        raise ImportError_("I don't know that site. Use pobb.in, poe.ninja, Maxroll, pob.codes, poe2db or "
                           "pastebin, or paste the code from PoB's Import/Export tab.")
    return decode_code(text), "pasted code"


# ---------------------------------------------------------------- items

RANGE = re.compile(r"([+-]?)\((-?\d+(?:\.\d+)?)-(-?\d+(?:\.\d+)?)\)")
TAG = re.compile(r"^\{([a-zA-Z]+)(?::([^}]*))?\}")


def _num(v, decimals):
    if decimals:
        s = f"{v:.{decimals}f}".rstrip("0").rstrip(".")
        return s
    return str(int(v + 0.5)) if v >= 0 else str(-int(-v + 0.5))


def apply_range(line, rng):
    """'Adds (1-5) to (50-70) Lightning Damage' at roll 0.5 -> 'Adds 3 to 60 Lightning Damage'."""
    vals = [float(x) for x in rng.split(",")] if isinstance(rng, str) and "," in rng else None
    idx = [0]

    def sub(m):
        sign, lo, hi = m.group(1), float(m.group(2)), float(m.group(3))
        r = vals[idx[0]] if vals and idx[0] < len(vals) else (float(rng) if not vals else 0.5)
        idx[0] += 1
        v = lo + r * (hi - lo)
        dec = max(len(x.split(".")[1]) if "." in x else 0 for x in (m.group(2), m.group(3)))
        if sign == "-":
            v = -v
        out = _num(v, dec)
        return ("+" + out) if sign == "+" and v > 0 else out
    return RANGE.sub(sub, line)


def _strip_tags(line):
    tags = {}
    while True:
        m = TAG.match(line)
        if not m:
            break
        tags[m.group(1).lower()] = m.group(2) if m.group(2) is not None else True
        line = line[m.end():]
    return line, tags


def _base_of(lines, bases):
    """The base type: the longest known base name contained in the name lines."""
    best = None
    for l in lines:
        if l in bases:
            return l
        for b in bases:
            if b in l and (best is None or len(b) > len(best)):
                best = b
    return best


NOT_MOD_LINES = ("Corrupted", "Twice Corrupted", "Mirrored", "Sanctified")


def convert_item(raw, bases, ranges=None):
    """A PoB item (its saved text) -> in-game Ctrl+C text Gear Scout can read. Returns (text, base) or (None, why).
    ranges: {mod line number (1 = first mod line): roll 0-1} from PoB's <ModRange id=.. range=..> children
    (PoB 1.0 stores rolls there); an inline {range:x} tag wins, and a roll PoB didn't store is the midpoint."""
    lines = [l.rstrip() for l in raw.replace("\r", "").split("\n")]
    lines = [l.strip() for l in lines if l.strip()]
    if not lines or not lines[0].lower().startswith("rarity:"):
        return None, "not an item"
    rarity = lines[0].split(":", 1)[1].strip().capitalize()
    i = 1
    names = []
    while i < len(lines) and ":" not in lines[i] and not lines[i].startswith("{"):
        names.append(lines[i])
        i += 1
        if rarity in ("Rare", "Unique") and len(names) == 2:
            break
        if rarity in ("Normal", "Magic") and len(names) == 1:
            break
    base = _base_of(names, bases)
    if not base:
        return None, f"unknown base type ({' / '.join(names)})"
    info = bases[base]
    props, implicit_n = {}, 0
    variant, mod_lines = None, []
    quality = 0
    catalyst, cat_q = None, 0
    for l in lines[i:]:
        if l.startswith("{") or not re.match(r"^[A-Za-z][A-Za-z ]*:", l):
            mod_lines.append(l)
            continue
        key, val = l.split(":", 1)
        key, val = key.strip(), val.strip()
        if key == "Implicits":
            implicit_n = int(val or 0)
        elif key == "Selected Variant":
            variant = val
        elif key == "Quality":
            quality = float(val or 0)
        elif key == "Catalyst":
            catalyst = CATALYST_WORD.get(val, val)
        elif key == "CatalystQuality":
            cat_q = float(val or 0)
        elif key in ("Armour", "Evasion", "Energy Shield", "Spirit", "Charm Slots", "Item Level", "LevelReq",
                     "Runic Ward"):
            props[key] = val
        elif key in ("Prefix", "Suffix", "Unique ID", "League", "Base Type Id", "Sockets", "Rune", "Radius",
                     "Limited to", "Variant", "Selected Base Variant", "Base Variant", "Version",
                     "Selected Version", "Crafted", "Unreleased", "Talisman Tier", "Has Alt Variant",
                     "Selected Alt Variant", "Allow Duplicate Variants", "Selected Variant Group"):
            continue
        else:
            mod_lines.append(l)      # a mod that happens to contain a colon
    # mods: first `implicit_n` are runes/enchants/implicits, the rest explicit
    impl, expl, corrupted = [], [], False
    mod_no = 0                                   # PoB numbers mod lines 1, 2, ... in this order
    for n, l in enumerate(mod_lines):
        if l in ("Corrupted", "Twice Corrupted"):
            corrupted = True
            continue
        if l in NOT_MOD_LINES:
            continue
        mod_no += 1
        text, tags = _strip_tags(l)
        if "variant" in tags and variant and variant not in str(tags["variant"]).split(","):
            continue
        if tags.get("disabled"):
            continue
        rng = tags.get("range")
        if rng is None or rng is True:
            rng = str((ranges or {}).get(mod_no, 0.5))
        text = apply_range(text, rng)
        mtags = set(str(tags.get("tags", "")).split(",")) if tags.get("tags") else set()
        if catalyst and cat_q and mtags & CATALYST_TAGS.get(catalyst, set()):
            text = re.sub(r"\d+(?:\.\d+)?", lambda m: _num(float(m.group(0)) * (1 + cat_q / 100),
                                                              1 if "." in m.group(0) else 0), text)
        entry = {"text": text, "tags": tags}
        if n < implicit_n:
            impl.append(entry)
        else:
            expl.append(entry)
    all_mods = [e["text"] for e in impl + expl]

    out = [f"Item Class: {info['c']}", f"Rarity: {rarity}"]
    out += names if rarity in ("Rare", "Unique") else [names[0]]
    if rarity == "Magic" and names[0] != base:
        pass
    if rarity in ("Rare", "Unique") and len(names) == 1:
        out.append(base)
    out.append("--------")
    prop_lines = []
    if quality:
        prop_lines.append(f"Quality: +{_num(quality, 0)}% (augmented)")
    if catalyst and cat_q:
        prop_lines.append(f"Quality ({catalyst} Modifiers): +{_num(cat_q, 0)}% (augmented)")
    if "pd" in info:
        prop_lines += weapon_props(info, all_mods, quality)
    for k, label in (("Armour", "Armour"), ("Evasion", "Evasion Rating"), ("Energy Shield", "Energy Shield"),
                     ("Spirit", "Spirit")):
        if props.get(k):
            prop_lines.append(f"{label}: {props[k]}")
    if info["c"] == "Charms":
        prop_lines += charm_props(info, all_mods)
    if prop_lines:
        out += prop_lines + ["--------"]
    if props.get("LevelReq"):
        out += [f"Requires: Level {props['LevelReq']}", "--------"]
    if props.get("Item Level"):
        out += [f"Item Level: {props['Item Level']}", "--------"]
    runes = [e for e in impl if e["tags"].get("rune")]
    enchants = [e for e in impl if e["tags"].get("enchant")]
    implicits = [e for e in impl if not e["tags"].get("rune") and not e["tags"].get("enchant")]
    if props.get("Charm Slots") and not any("charm slot" in e["text"].lower() for e in implicits):
        n = props["Charm Slots"]
        implicits.insert(0, {"text": f"Has {n} Charm Slot{'s' if str(n) != '1' else ''}", "tags": {}})
    if enchants:
        out += [e["text"] + " (enchant)" for e in enchants] + ["--------"]
    if runes:
        out += [e["text"] + " (rune)" for e in runes] + ["--------"]
    if implicits:
        out += [e["text"] + " (implicit)" for e in implicits] + ["--------"]
    if expl:
        known = all(e["tags"].get("prefix") or e["tags"].get("suffix") for e in expl)
        for e in expl:
            suffix = (" (fractured)" if e["tags"].get("fractured") else "") + \
                     (" (desecrated)" if e["tags"].get("desecrated") else "") + \
                     (" (crafted)" if e["tags"].get("crafted") else "")
            if known and rarity in ("Magic", "Rare"):
                kind = "Prefix" if e["tags"].get("prefix") else "Suffix"
                extra = (", Fractured" if e["tags"].get("fractured") else "") + \
                        (", Desecrated" if e["tags"].get("desecrated") else "")
                out.append(f'{{ {kind} Modifier ""{extra} }}')
                out += [t + suffix for t in e["text"].split("\n")]
            else:
                out += [t + suffix for t in e["text"].split("\n")]
        out.append("--------")
    if corrupted:
        out += ["Corrupted", "--------"]
    if out[-1] == "--------":
        out.pop()
    return "\n".join(out) + "\n", base


def weapon_props(info, mods, quality):
    """Physical / elemental damage and attack speed, as the game shows them."""
    lo, hi = info["pd"]
    inc = quality
    flat = {}
    speed = 0.0
    for l in mods:
        low = l.lower().strip()
        m = re.match(r"(\d+(?:\.\d+)?)% increased physical damage$", low)
        if m:
            inc += float(m.group(1))
        m = re.match(r"(\d+(?:\.\d+)?)% increased attack speed$", low)
        if m:
            speed += float(m.group(1))
        m = re.match(r"adds (\d+(?:\.\d+)?) to (\d+(?:\.\d+)?) (physical|fire|cold|lightning|chaos) damage$", low)
        if m:
            k = m.group(3).capitalize()
            a, b = flat.get(k, (0.0, 0.0))
            flat[k] = (a + float(m.group(1)), b + float(m.group(2)))
    pa, pb = flat.pop("Physical", (0.0, 0.0))
    out = [f"Physical Damage: {round((lo + pa) * (1 + inc / 100))}-{round((hi + pb) * (1 + inc / 100))}"]
    for k in ("Fire", "Cold", "Lightning", "Chaos"):
        if k in flat:
            out.append(f"{k} Damage: {round(flat[k][0])}-{round(flat[k][1])}")
    if info.get("aps"):
        out.append(f"Attacks per Second: {info['aps'] * (1 + speed / 100):.2f}")
    return out


def charm_props(info, mods):
    dur, use, mx = info.get("dur", 0), info.get("use", 0), info.get("max", 0)
    for l in mods:
        low = l.lower()
        m = re.match(r"(\d+)% increased duration$", low)
        if m:
            dur *= 1 + float(m.group(1)) / 100
        m = re.match(r"(\d+)% increased maximum charges$", low)
        if m:
            mx = round(mx * (1 + float(m.group(1)) / 100))
        m = re.match(r"(\d+)% reduced charges per use$", low)
        if m:
            use = round(use * (1 - float(m.group(1)) / 100))
    return [f"Lasts {dur:.2f}".rstrip("0").rstrip(".") + " Seconds", f"Consumes {use} of {mx} Charges on use"]


# ---------------------------------------------------------------- whole build

# PoB slots Gear Scout doesn't track. Flasks are left out quietly; anything else that holds an item is
# reported as skipped so nothing disappears without a word.
QUIET_SLOTS = re.compile(r"^Flask \d+$")


def player_stats(xml_text):
    """Life / EnergyShield / Mana from PoB's sidebar numbers (PlayerStat), as floats."""
    try:
        build = ET.fromstring(xml_text).find("Build")
    except ET.ParseError:
        return {}
    out = {}
    for ps in (build.findall("PlayerStat") if build is not None else []):
        if ps.get("stat") in ("Life", "EnergyShield", "Mana"):
            try:
                out[ps.get("stat")] = float(ps.get("value"))
            except (TypeError, ValueError):
                pass
    return out


def passive_tree(root):
    """The active passive tree spec: {'version': '1_0', 'nodes': [ids], 'title': ...} or None."""
    tree = root.find("Tree")
    if tree is None:
        return None
    specs = tree.findall("Spec")
    if not specs:
        return None
    try:
        spec = specs[int(tree.get("activeSpec", "1")) - 1]
    except (ValueError, IndexError):
        spec = specs[0]
    nodes = [int(x) for x in re.findall(r"\d+", spec.get("nodes", ""))]
    if not nodes:
        return None
    out = {"version": spec.get("treeVersion", ""), "nodes": nodes}
    if spec.get("title"):
        out["title"] = spec.get("title")[:60]
    return out


def skill_groups(root, limit=16):
    """Socketed skills from the active skill set: [{'gems': [names], 'slot': ..., 'main': bool}]."""
    skills = root.find("Skills")
    if skills is None:
        return []
    sets = skills.findall("SkillSet")
    holder = skills
    if sets:
        active = skills.get("activeSkillSet", "1")
        holder = next((s for s in sets if s.get("id") == active), sets[0])
    out = []
    for sk in holder.findall("Skill"):
        if sk.get("enabled", "true") == "false":
            continue
        gems = []
        for g in sk.findall("Gem"):
            if g.get("enabled", "true") == "false":
                continue
            name = g.get("nameSpec") or g.get("skillId") or ""
            if name:
                lvl = g.get("level")
                gems.append(f"{name} ({lvl})" if lvl else name)
        if gems:
            e = {"gems": gems[:8]}
            if sk.get("slot"):
                e["slot"] = sk.get("slot")
            if sk.get("label"):
                e["label"] = sk.get("label")[:40]
            out.append(e)
        if len(out) >= limit:
            break
    return out


def parse_build(xml_text, bases, weapon_slot, offhand_slot):
    """XML -> {'items': {gear scout slot: text}, 'res': {...}, 'act': n, 'info': {...}, 'skipped': [...]}"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise ImportError_(f"The build data is damaged ({e}).")
    build = root.find("Build")
    if build is None:
        raise ImportError_("No build found in that code.")
    asc = build.get("ascendClassName", "") or ""
    info = {"class": build.get("className", ""), "ascendancy": "" if asc.lower() == "none" else asc,
            "level": build.get("level", "")}
    stats = {}
    for ps in build.findall("PlayerStat"):
        try:
            stats[ps.get("stat")] = float(ps.get("value"))
        except (TypeError, ValueError):
            pass
    res = None
    if any(f"{e}Resist" in stats for e in ELEMENTS):
        res = {e: stats.get(f"{e}Resist", 0.0) + stats.get(f"{e}ResistOverCap", 0.0) for e in ELEMENTS}
    # act from the resistance penalty setting (PoB's default is Endgame, -60%)
    penalty = -60.0
    for cfg in root.iter("Config"):
        for inp in cfg.iter("Input"):
            if inp.get("name") == "resistancePenalty":
                try:
                    penalty = float(inp.get("number"))
                except (TypeError, ValueError):
                    pass
    act = 7 if penalty <= -60 else int(round(-penalty / 10)) + 1
    for k in ("Life", "EnergyShield", "Mana", "Spirit", "Evasion", "Armour"):
        if k in stats:
            info[k] = stats[k]
    tree = passive_tree(root)
    if tree:
        info["tree"] = tree
    skills = skill_groups(root)
    if skills:
        info["skills"] = skills

    items_el = root.find("Items")
    if items_el is None:
        raise ImportError_("That build has no items.")
    raw_by_id, ranges_by_id = {}, {}
    for it in items_el.findall("Item"):
        raw_by_id[it.get("id")] = (it.text or "").strip()
        rng = {}
        for mr in it.findall("ModRange"):
            try:
                rng[int(mr.get("id"))] = min(1.0, max(0.0, float(mr.get("range"))))
            except (TypeError, ValueError):
                pass
        ranges_by_id[it.get("id")] = rng
    active = items_el.get("activeItemSet", "1")
    sets = items_el.findall("ItemSet")
    iset = next((s for s in sets if s.get("id") == active), sets[0] if sets else items_el)
    swap = (iset.get("weaponSet") or items_el.get("weaponSet")) == "2" or iset.get("useSecondWeaponSet") == "true"
    slot_map = dict(ARMOUR_SLOTS)
    w1, w2 = ("Weapon 1 Swap", "Weapon 2 Swap") if swap else ("Weapon 1", "Weapon 2")
    slot_map[w1] = weapon_slot
    slot_map[w2] = offhand_slot
    out, skipped = {}, []
    for sl in iset.findall("Slot"):
        name, iid = sl.get("name", ""), sl.get("itemId", "0")
        if iid in ("0", None) or iid not in raw_by_id:
            continue
        if name not in slot_map:
            if not QUIET_SLOTS.match(name):
                why = ("weapon set that isn't active in PoB" if re.match(r"^Weapon \d (Swap|Set \d)$", name)
                       else "Gear Scout has no slot for it")
                skipped.append(f"{name}: not imported ({why})")
            continue
        text, base = convert_item(raw_by_id[iid], bases, ranges_by_id.get(iid))
        if text is None:
            skipped.append(f"{name}: {base}")
            continue
        out[slot_map[name]] = text
    return {"items": out, "res": res, "act": act, "penalty": penalty, "info": info, "skipped": skipped}


_BASES = None


def load_bases(app_dir):
    global _BASES
    if _BASES is None:
        with open(os.path.join(app_dir, "base_info.json"), encoding="utf-8") as f:
            _BASES = json.load(f)
    return _BASES


def import_build(text, app_dir, weapon_slot, offhand_slot):
    xml_text, source = get_xml(text)
    b = parse_build(xml_text, load_bases(app_dir), weapon_slot, offhand_slot)
    b["source"] = source
    return b
