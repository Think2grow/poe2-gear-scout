"""Build uniques_data.json from Path of Building (PoE2) unique definitions. Owner only (not shipped).

    py -3 tools/build_uniques.py                     download PoB-PoE2 dev branch src/Data/Uniques and build
    py -3 tools/build_uniques.py --src <folder>      use a local folder of the *.lua files (or a PoB checkout)
    py -3 tools/build_uniques.py --out <file>        write somewhere else (default: uniques_data.json in the repo)

Source: PathOfBuildingCommunity/PathOfBuilding-PoE2 (MIT License, Copyright (c) 2016 David Gowor),
src/Data/Uniques/*.lua. Item data in those files is (c) Grinding Gear Games. See THIRD_PARTY_NOTICES.txt.

For every unique Gear Scout's builds can wear it records name, base, item class, variants, implicit and
explicit mod lines (current variants only), and per build which lines are "special": lines Gear Scout's
own value model does not score at all. That is decided by running each line through the app's parser
(poe2_gear_scout.stats_from_mods) loaded for each build, the same way the app scores a copied item:
a line is plain when it feeds a stat key, when the app already says why it doesn't count (minions,
allies, enemies, a condition that can't apply), when it is a dead stat for the build, or when it is a
weapon's local damage / speed line. Everything else is special. unique_effects.json rates special
effects per build; anything not rated there shows "Special effect not rated - Ask Mordecai".

Lua files are read as text and never executed.
"""
import argparse
import importlib.util
import json
import os
import re
import sys
import time
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/{ref}/src/Data/Uniques/{name}"
API = "https://api.github.com/repos/PathOfBuildingCommunity/PathOfBuilding-PoE2/commits?sha=dev&path=src/Data/Uniques&per_page=1"
BUILDS = ("deadeye", "lich", "arc")
MIN_POB = (0, 25, 0)            # PoB-PoE2 0.25.0 (2026-12-11) is the first release with 1.0 data

# Lua file -> item classes worth reading (classes any supported build wears).
FILES = ("amulet", "belt", "body", "boots", "bow", "flask", "focus", "gloves", "helmet", "quiver", "ring",
         "sceptre", "shield", "staff", "wand")

# "-- Section" header in the lua -> the game's "Item Class:" text.
def item_class(section):
    s = section.strip()
    top = s.split(":", 1)[0].strip()
    simple = {"Amulet": "Amulets", "Belt": "Belts", "Body": "Body Armours", "Boots": "Boots", "Charm": "Charms",
              "Focus": "Foci", "Gloves": "Gloves", "Helmet": "Helmets", "Quiver": "Quivers", "Ring": "Rings",
              "Shield": "Shields"}
    if top in simple:
        return simple[top]
    if top == "Weapon":
        w = s.split(":", 1)[1].strip()
        return {"Bow": "Bows", "Staff": "Staves", "Wand": "Wands", "Sceptre": "Sceptres",
                "Warstaff": "Quarterstaves"}.get(w)
    return None                                       # flasks, jewels ... not gear the builds score


HEADER_RE = re.compile(r"^(Variant|League|Source|Requires|LevelReq|Implicits|Selected Variant|Selected Alt Variant"
                       r"|Has Alt Variant|Version|Sockets|Limited to|Radius|Allow Duplicate Variants|Crafted"
                       r"|Item Level|Quality)\b[^:]*:?")
PREFIX_RE = re.compile(r"^\{([a-zA-Z]+)(?::([^}]*))?\}")


def parse_lua(text):
    """Yield (section, block lines) for each [[ ... ]] unique in one PoB Uniques/*.lua file."""
    section = None
    out = []
    for m in re.finditer(r"--\s*([^\n\[]+)\n|\[\[(.*?)\]\]", text, re.S):
        if m.group(1) is not None:
            if "Item data" not in m.group(1):
                section = m.group(1).strip()
            continue
        out.append((section, [l.strip() for l in m.group(2).split("\n") if l.strip()]))
    return out


def _is_old(name):
    n = name.strip().lower()
    return n.startswith("pre ") or "(pre " in n or bool(re.match(r"^\d+\.\d+", n))


def parse_unique(section, lines):
    """One unique from its lua block: name, base, headers, then mod lines with {variant:..} prefixes."""
    if len(lines) < 2:
        return None
    u = {"name": lines[0], "base": "", "class": item_class(section or ""), "league": "", "variants": [],
         "implicits": [], "mods": [], "grants": []}
    versions, n_impl, bases = [], 0, []          # bases: [(base name, variant numbers or None)]
    i = 1
    while i < len(lines):
        if not (HEADER_RE.match(lines[i]) and not lines[i].startswith("Grants Skill")):
            if bases:
                break                                  # the first mod line
            # The base comes after the name; headers may sit on either side of it, and a unique whose
            # base changed between patches lists one "{variant:N}Base" line per variant.
            while i < len(lines) and not HEADER_RE.match(lines[i]):
                m = re.match(r"^\{variant:([\d,]+)\}(.*)$", lines[i])
                if not m and bases:
                    break
                bases.append((m.group(2).strip(), [int(x) for x in m.group(1).split(",")]) if m
                             else (lines[i], None))
                i += 1
                if not m:
                    break
            continue
        key, _, val = lines[i].partition(":")
        key, val = key.strip(), val.strip()
        if key == "Variant":
            u["variants"].append(val)
        elif key == "Version":
            versions.append(val)
        elif key == "League":
            u["league"] = val
        elif key == "Implicits":
            try:
                n_impl = int(val)
            except ValueError:
                n_impl = 0
        i += 1
    cur_var = [n + 1 for n, v in enumerate(u["variants"]) if not _is_old(v)] or \
        ([len(u["variants"])] if u["variants"] else [])
    cur_ver = len(versions) if versions else None
    if not bases:
        return None
    u["base"] = next((b for b, v in bases if v and set(v) & set(cur_var)), bases[-1][0]) \
        if any(v for _, v in bases) else bases[0][0]
    k = 0
    for raw in lines[i:]:
        rest, tags = raw, {}
        while True:
            m = PREFIX_RE.match(rest)
            if not m:
                break
            tags[m.group(1).lower()] = m.group(2) or ""
            rest = rest[m.end():]
        rest = rest.strip()
        is_impl = k < n_impl
        k += 1
        if not rest:
            continue
        nums = lambda s: [int(x) for x in re.findall(r"\d+", s or "")]
        if "variant" in tags and cur_var and not set(nums(tags["variant"])) & set(cur_var):
            continue                                   # an old variant's line
        if "version" in tags and cur_ver and cur_ver not in nums(tags["version"]):
            continue
        line = {"text": rest}
        if "variant" in tags and len(cur_var) > 1:
            line["variants"] = [u["variants"][v - 1] for v in nums(tags["variant"]) if v in cur_var]
        if rest.startswith("Grants Skill:"):
            u["grants"].append(rest.split(":", 1)[1].strip())
        (u["implicits"] if is_impl else u["mods"]).append(line)
    u["variants"] = [u["variants"][v - 1] for v in cur_var] if len(cur_var) > 1 else []
    return u


def concrete(text):
    """A PoB line with its ranges replaced by the middle value, so the app's patterns can read it."""
    def mid(m):
        a, b = float(m.group(1)), float(m.group(2))
        v = (a + b) / 2
        return str(int(round(v))) if a.is_integer() and b.is_integer() else f"{v:g}"
    return re.sub(r"\((-?[\d.]+)-(-?[\d.]+)\)", mid, text)


def load_build(build):
    os.environ["GEAR_SCOUT_BUILD"] = build
    try:
        sys.path.insert(0, REPO)
        spec = importlib.util.spec_from_file_location(f"gs_uniq_{build}", os.path.join(REPO, "poe2_gear_scout.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
    finally:
        del os.environ["GEAR_SCOUT_BUILD"]
    return m


def special_lines(G, u):
    """The lines of unique u that this build's value model does not score at all."""
    out = []
    for line in u["implicits"] + u["mods"]:
        t = line["text"]
        if t.startswith("Grants Skill:"):
            out.append(t)
            continue
        if G.is_special_line(concrete(t), u["class"]):
            out.append(t)
    return out


def read_sources(src):
    files = {}
    if src:
        folder = src
        for cand in (os.path.join(src, "src", "Data", "Uniques"), os.path.join(src, "Data", "Uniques")):
            if os.path.isdir(cand):
                folder = cand
        root = os.path.dirname(os.path.dirname(os.path.dirname(folder)))
        version = ""
        cl = os.path.join(root, "changelog.txt")
        if os.path.exists(cl):
            with open(cl, encoding="utf-8", errors="replace") as f:
                m = re.match(r"VERSION\[([\d.]+)\]\[([\d/]+)\]", f.readline())
            if m:
                version = f"PoB-PoE2 {m.group(1)} ({m.group(2)})"
                if tuple(int(x) for x in m.group(1).split(".")) < MIN_POB:
                    sys.exit(f"{version} predates PoE2 1.0 data (needs {'.'.join(map(str, MIN_POB))}+). "
                             f"Run without --src to download the dev branch.")
        for name in FILES:
            p = os.path.join(folder, name + ".lua")
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    files[name] = f.read()
        return files, {"source": "local PathOfBuilding-PoE2 checkout", "version": version or "unknown"}
    sha, date = "dev", ""
    try:
        req = urllib.request.Request(API, headers={"User-Agent": "gear-scout-build-uniques"})
        with urllib.request.urlopen(req, timeout=30) as r:
            c = json.load(r)[0]
            sha, date = c["sha"], c["commit"]["committer"]["date"]
    except Exception as e:
        print(f"(couldn't read the latest commit, using the dev branch name: {e})")
    for name in FILES:
        url = RAW.format(ref=sha, name=name + ".lua")
        req = urllib.request.Request(url, headers={"User-Agent": "gear-scout-build-uniques"})
        with urllib.request.urlopen(req, timeout=60) as r:
            files[name] = r.read().decode("utf-8")
    return files, {"source": "github.com/PathOfBuildingCommunity/PathOfBuilding-PoE2 (dev branch)",
                   "version": f"commit {sha[:12]} {date}".strip()}


def build(files, meta):
    mods = {b: load_build(b) for b in BUILDS}
    uniques = []
    for name in FILES:
        for section, block in parse_lua(files.get(name, "")):
            u = parse_unique(section, block)
            if not u or not u["class"]:
                continue
            # special lines only for the builds that wear this item class
            u["special"] = {b: special_lines(G, u) for b, G in mods.items() if u["class"].lower() in G.SLOT_BY_CLASS}
            if not u["grants"]:
                del u["grants"]
            if not u["variants"]:
                del u["variants"]
            if not u["league"]:
                del u["league"]
            uniques.append(u)
    uniques.sort(key=lambda u: (u["name"].lower(), u["base"].lower()))
    return {"about": "Unique items for PoE2 Gear Scout, built by tools/build_uniques.py from Path of Building "
                     "PoE2 (MIT License, Copyright (c) 2016 David Gowor). Item data (c) Grinding Gear Games. "
                     "'special' = lines Gear Scout's value model does not score, per build.",
            "source": meta["source"], "version": meta["version"], "built": time.strftime("%Y-%m-%d"),
            "uniques": uniques}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", help="folder with PoB's Uniques/*.lua (or a PoB checkout); default: download dev")
    ap.add_argument("--out", default=os.path.join(REPO, "uniques_data.json"))
    a = ap.parse_args()
    files, meta = read_sources(a.src)
    data = build(files, meta)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
        f.write("\n")
    n = len(data["uniques"])
    sp = {b: sum(1 for u in data["uniques"] if u["special"].get(b)) for b in BUILDS}
    print(f"{n} uniques from {meta['source']} {meta['version']} -> {a.out}")
    print("with special lines: " + ", ".join(f"{b} {v}" for b, v in sp.items()))


if __name__ == "__main__":
    main()
