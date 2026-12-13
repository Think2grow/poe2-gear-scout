"""Build Mordecai's game-data pack (mordecai_data/*.json) from Path of Building PoE2. Owner only.

After a Path of Exile 2 patch, once Path of Building (PoE2) has caught up:

    py -3 tools/build_mordecai_data.py                    downloads PoB's dev branch from GitHub
    py -3 tools/build_mordecai_data.py --pob <folder>     uses a local PoB-PoE2 copy (the folder with src/)
    py -3 tools/build_mordecai_data.py --branch master    another branch

Then run publish.py as usual; players get the new data with the next update.

What it writes (all compact JSON, standard library only):
    mordecai_data/tree.json      passive tree: every node's name, stats, kind, ascendancy and neighbors
    mordecai_data/gems.json      skill and support gems: type, tags, requirements, description
    mordecai_data/uniques.json   unique items: base, level, implicits and the current variant's mods
    mordecai_data/version.json   PoB version + date, tree version, build date

Data: Path of Building Community (PathOfBuilding-PoE2), MIT License, Copyright (c) 2016 David Gowor
(see THIRD_PARTY_NOTICES.txt). Game data (c) Grinding Gear Games.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "mordecai_data")
REPO = "PathOfBuildingCommunity/PathOfBuilding-PoE2"
RAW = "https://raw.githubusercontent.com/" + REPO + "/{branch}/{path}"
SKILL_FILES = ("act_str", "act_dex", "act_int", "sup_str", "sup_dex", "sup_int", "other", "minion")


# ---------------------------------------------------------------- reading PoB files

class Source:
    """A local PoB-PoE2 folder (the one holding src/ and manifest.xml) or the GitHub branch."""

    def __init__(self, folder=None, branch="dev"):
        self.folder, self.branch = folder, branch

    def read(self, path):
        if self.folder:
            with open(os.path.join(self.folder, *path.split("/")), encoding="utf-8") as f:
                return f.read()
        url = RAW.format(branch=self.branch, path=path)
        req = urllib.request.Request(url, headers={"User-Agent": "Gear Scout data builder"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode("utf-8")

    def where(self):
        return "a local copy" if self.folder else f"github.com/{REPO} ({self.branch})"


# ---------------------------------------------------------------- a small Lua table reader

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<lcomment>--\[(?P<leq>=*)\[.*?\](?P=leq)\])
  | (?P<comment>--[^\n]*)
  | (?P<lstr>\[(?P<seq>=*)\[.*?\](?P=seq)\])
  | (?P<str>"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*')
  | (?P<num>0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)
  | (?P<name>[A-Za-z_][A-Za-z_0-9]*)
  | (?P<op>[{}\[\]=,;()\-.#])
""", re.S | re.X)

_ESC = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "a": "\a", "b": "\b",
        "f": "\f", "v": "\v", "\n": "\n"}


def _unescape(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c != "\\":
            out.append(c); i += 1; continue
        n = s[i + 1] if i + 1 < len(s) else ""
        if n.isdigit():
            m = re.match(r"\d{1,3}", s[i + 1:])
            out.append(chr(int(m.group()))); i += 1 + len(m.group())
        elif n == "x":
            out.append(chr(int(s[i + 2:i + 4], 16))); i += 4
        else:
            out.append(_ESC.get(n, n)); i += 2
    return "".join(out)


def lua_tokens(text):
    pos, out = 0, []
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise ValueError(f"Lua: can't read at {pos}: {text[pos:pos + 40]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind in ("ws", "comment", "lcomment"):
            continue
        if kind in ("leq", "seq"):            # inner groups: report the outer one
            kind = "lstr" if m.group("lstr") else "lcomment"
            if kind == "lcomment":
                continue
        v = m.group(kind)
        if kind == "lstr":
            body = v[v.index("[", 1) + 1: v.rindex("]", 0, len(v) - 1)]
            out.append(("str", body[1:] if body.startswith("\n") else body))
        elif kind == "str":
            out.append(("str", _unescape(v[1:-1])))
        elif kind == "num":
            out.append(("num", int(v, 16) if v[:2].lower() == "0x" else float(v) if re.search(r"[.eE]", v) else int(v)))
        elif kind == "name":
            out.append(("name", v))
        else:
            out.append(("op", v))
    return out


class LuaReader:
    """Reads Lua data literals: tables, strings, numbers, booleans and nil."""

    def __init__(self, text):
        self.t = lua_tokens(text)
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else (None, None)

    def take(self, kind=None, val=None):
        tk = self.peek()
        if (kind and tk[0] != kind) or (val is not None and tk[1] != val):
            raise ValueError(f"Lua: expected {val or kind}, got {tk!r} at token {self.i}")
        self.i += 1
        return tk

    def value(self):
        kind, v = self.peek()
        if kind == "op" and v == "{":
            return self.table()
        if kind == "op" and v == "-":
            self.i += 1
            return -self.take("num")[1]
        if kind in ("str", "num"):
            self.i += 1
            return v
        if kind == "name" and v in ("true", "false", "nil"):
            self.i += 1
            return {"true": True, "false": False, "nil": None}[v]
        raise ValueError(f"Lua: unexpected {kind} {v!r} at token {self.i}")

    def table(self):
        self.take("op", "{")
        keyed, seq = {}, []
        while True:
            kind, v = self.peek()
            if kind == "op" and v == "}":
                self.i += 1
                break
            if kind == "op" and v == "[":
                self.i += 1
                k = self.value()
                self.take("op", "]"); self.take("op", "=")
                keyed[k] = self.value()
            elif kind == "name" and self.peek(1) == ("op", "="):
                self.i += 2
                keyed[v] = self.value()
            else:
                seq.append(self.value())
            if self.peek() in (("op", ","), ("op", ";")):
                self.i += 1
        if not keyed:
            return seq
        if not seq and all(isinstance(k, int) for k in keyed) and sorted(keyed) == list(range(1, len(keyed) + 1)):
            return [keyed[k] for k in range(1, len(keyed) + 1)]
        for n, x in enumerate(seq, 1):
            keyed.setdefault(n, x)
        return keyed


def lua_return_table(text):
    """The table after the first top-level `return` of a data file."""
    r = LuaReader(text)
    while r.peek() != ("name", "return"):
        if r.peek()[0] is None:
            raise ValueError("Lua: no return statement")
        r.i += 1
    r.i += 1
    return r.value()


# ---------------------------------------------------------------- versions

def pob_version(src):
    xml = src.read("manifest.xml")
    m = re.search(r'<Version number="([^"]+)"', xml)
    ver = m.group(1) if m else "?"
    date = ""
    try:
        cl = src.read("changelog.txt")
        m = re.match(r"VERSION\[([^\]]+)\]\[([^\]]+)\]", cl)
        if m:
            ver, date = m.group(1), m.group(2).replace("/", "-")
    except Exception:
        pass
    return ver, date, xml


def tree_version(src):
    gv = src.read("src/GameVersions.lua")
    m = re.search(r"treeVersionList\s*=\s*\{([^}]*)\}", gv)
    vers = re.findall(r'"([^"]+)"', m.group(1)) if m else []
    if not vers:
        raise SystemExit("Couldn't find the tree version list in GameVersions.lua")
    return vers[-1]


# ---------------------------------------------------------------- passive tree

def build_tree(src, tv):
    t = lua_return_table(src.read(f"src/TreeData/{tv}/tree.lua"))
    raw = t["nodes"]
    classes = t.get("classes") or []
    start_class = {}
    for ci, c in enumerate(classes if isinstance(classes, list) else classes.values()):
        if isinstance(c, dict) and c.get("name"):
            start_class[ci] = c["name"]
    class_asc = {c["name"]: [a.get("name") for a in (c.get("ascendancies") or []) if isinstance(a, dict)]
                 for c in (classes if isinstance(classes, list) else classes.values())
                 if isinstance(c, dict) and c.get("name")}
    asc_names = sorted({a.get("name") for c in (classes if isinstance(classes, list) else classes.values())
                        if isinstance(c, dict) for a in (c.get("ascendancies") or []) if isinstance(a, dict) and a.get("name")})
    nodes, adj, alias = {}, {}, {}
    for nid, n in (raw.items() if isinstance(raw, dict) else enumerate(raw)):
        if not isinstance(n, dict) or not isinstance(nid, int):
            continue
        name = n.get("name") or ""
        if n.get("isOnlyImage") or not name:
            continue
        if n.get("isKeystone"):
            kind = "keystone"
        elif n.get("isJewelSocket"):
            kind = "jewel"
        elif n.get("classesStart") or n.get("classStartIndex") is not None:
            kind = "class_start"
        elif n.get("isAscendancyStart"):
            kind = "ascendancy_start"
        elif n.get("isNotable"):
            kind = "notable"
        elif n.get("isAttribute"):
            kind = "attribute"
        else:
            kind = "small"
        e = {"n": name, "k": kind}
        stats = [s for s in (n.get("stats") or []) if isinstance(s, str)]
        if stats:
            e["s"] = stats
        if n.get("ascendancyName"):
            e["a"] = n["ascendancyName"]
        if kind == "class_start":
            cs = n.get("classesStart")
            if cs:
                e["cls"] = list(cs.values()) if isinstance(cs, dict) else list(cs)
            else:
                e["cls"] = [start_class.get(n["classStartIndex"], n["classStartIndex"])]
        if n.get("isMultipleChoiceOption"):
            e["choice"] = 1
        # 1.0 "switchable" nodes: the same spot is a different notable for some classes (Duelist and Mercenary
        # share a start, so one node is Remorseless for Mercenary and Guts and Glory for Duelist), and Abyssal Lich
        # reuses some Lich nodes under new names. PoB keeps the default as the node and these under options.
        opts = n.get("options")
        if isinstance(opts, dict):
            o = {}
            for key, v in opts.items():
                if not isinstance(v, dict):
                    continue
                ov = {}
                if v.get("name") and v["name"] != name:
                    ov["n"] = v["name"]
                vs = [s for s in (v.get("stats") or []) if isinstance(s, str)]
                if vs and vs != stats:
                    ov["s"] = vs
                if v.get("ascendancyName"):
                    ov["a"] = v["ascendancyName"]
                if isinstance(v.get("id"), int):
                    alias[v["id"]] = nid
                o[str(key)] = ov
            if o:
                e["o"] = o
        nodes[nid] = e
        adj.setdefault(nid, set())
        for c in (n.get("connections") or []):
            cid = c.get("id") if isinstance(c, dict) else c
            if isinstance(cid, int):
                adj[nid].add(cid)
                adj.setdefault(cid, set()).add(nid)
    for nid, e in nodes.items():
        e["c"] = sorted(x for x in adj.get(nid, ()) if x in nodes)
    return {"version": tv, "ascendancies": asc_names, "classes": class_asc,
            "alias": {str(k): v for k, v in sorted(alias.items()) if v in nodes and k not in nodes},
            "nodes": {str(k): nodes[k] for k in sorted(nodes)}}


# ---------------------------------------------------------------- gems

_SKILL_HEAD = re.compile(r'^skills\["([^"]+)"\]\s*=\s*\{', re.M)


def skill_blurbs(src):
    """grantedEffectId -> {desc, types, cast, spirit} from PoB's Skills/*.lua (code files, read by pattern)."""
    out = {}
    for fn in SKILL_FILES:
        try:
            text = src.read(f"src/Data/Skills/{fn}.lua")
        except Exception:
            continue
        heads = list(_SKILL_HEAD.finditer(text))
        for i, h in enumerate(heads):
            block = text[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
            top = block.split("levels = {", 1)[0]
            d = {}
            m = re.search(r'\n\tdescription = "((?:[^"\\]|\\.)*)"', top)
            if m:
                d["desc"] = _unescape(m.group(1))
            st = re.search(r"\n\tskillTypes = \{(.*?)\},?\n", top)
            if st:
                d["types"] = re.findall(r"SkillType\.(\w+)", st.group(1))
            ct = re.search(r"\n\tcastTime = ([\d.]+)", top)
            if ct:
                d["cast"] = float(ct.group(1))
            sp = re.search(r"\[1\] = \{[^\n]*spiritReservationFlat = (\d+)", block)
            if sp:
                d["spirit"] = int(sp.group(1))
            out[h.group(1)] = d
    return out


def build_gems(src):
    gems = lua_return_table(src.read("src/Data/Gems.lua"))
    blurbs = skill_blurbs(src)
    out = []
    seen = set()
    for gid, g in gems.items():
        if not isinstance(g, dict) or not g.get("name"):
            continue
        tags = g.get("tags") or {}
        support = bool(tags.get("support"))
        name = g["name"]
        key = (name, support)
        if key in seen:
            continue
        seen.add(key)
        e = {"n": name, "type": g.get("gemType") or ("Support" if support else ""),
             "support": support, "tags": g.get("tagString") or ""}
        reqs = {k[3:]: g[k] for k in ("reqStr", "reqDex", "reqInt") if g.get(k)}
        if reqs:
            e["req"] = reqs
        if g.get("weaponRequirements"):
            e["weapons"] = g["weaponRequirements"]
        if g.get("Tier") is not None:
            e["tier"] = g["Tier"]
        b = blurbs.get(g.get("grantedEffectId") or "", {})
        for k in ("desc", "cast", "spirit"):
            if k in b:
                e[k] = b[k]
        if b.get("types"):
            e["skill_types"] = [t for t in b["types"] if t not in ("Triggerable", "Trappable", "Totemable",
                                                                  "Mineable", "Multicastable", "Unleashable",
                                                                  "Invokable")][:12]
        out.append(e)
    out.sort(key=lambda e: (e["support"], e["n"]))
    return out


# ---------------------------------------------------------------- uniques

_BRACE = re.compile(r"\{[^{}]*\}")
_META = re.compile(r"^(Variant|Selected Variant|Source|League|LevelReq|Requires Level|Implicits|Has Alt Variant"
                   r"|Has Alt Variant Two|Upgrade|Sockets|Radius|Limited to|Item Level|Quality|Unreleased"
                   r"|Unique ID|Corrupted|Shaper Item|Elder Item|Crafted|Prefix|Suffix|Catalyst|Talisman Tier"
                   r"|Charm Slots|Rune|Requires)\b:?", re.I)


def _variant_ok(line, cur):
    m = re.search(r"\{variant:([\d,]+)\}", line)
    return not m or cur in {int(x) for x in m.group(1).split(",") if x}


def parse_unique(block, slot):
    lines = [l.strip() for l in block.strip().splitlines() if l.strip()]
    if len(lines) < 2:
        return None
    name, base = lines[0], lines[1]
    variants = [l.split(":", 1)[1].strip() for l in lines[2:] if l.startswith("Variant:")]
    cur = len(variants)
    for i, v in enumerate(variants, 1):
        if v.lower() == "current":
            cur = i
    e = {"n": name, "base": base, "slot": slot}
    implicits = 0
    mods = []
    for l in lines[2:]:
        if l.startswith("Source:"):
            e["source"] = re.sub(r"\w+\{([^}]*)\}", r"\1", l.split(":", 1)[1]).strip()
            continue
        m = re.match(r"(?:LevelReq|Requires Level):?\s*(\d+)", l)
        if m:
            e["lvl"] = int(m.group(1)); continue
        m = re.match(r"Implicits:\s*(\d+)", l)
        if m:
            implicits = int(m.group(1)); continue
        if l.startswith("League:"):
            e["league"] = l.split(":", 1)[1].strip(); continue
        if _META.match(l) and not l.startswith("{"):
            continue
        if not _variant_ok(l, cur):
            continue
        txt = _BRACE.sub("", l).strip()
        if txt:
            mods.append(txt)
    if implicits:
        e["imp"], mods = mods[:implicits], mods[implicits:]
    e["mods"] = mods
    return e


def build_uniques(src, manifest_xml):
    files = sorted(set(re.findall(r'name="src/Data/Uniques/(\w+)\.lua"', manifest_xml) +
                       re.findall(r'name="Data/Uniques/(\w+)\.lua"', manifest_xml)))
    if not files:
        raise SystemExit("Couldn't find the unique item files in PoB's manifest.xml")
    out = []
    for fn in files:
        try:
            blocks = lua_return_table(src.read(f"src/Data/Uniques/{fn}.lua"))
        except Exception as ex:
            print(f"  skipped uniques/{fn}.lua ({ex})")
            continue
        for b in (blocks if isinstance(blocks, list) else list(blocks.values())):
            if isinstance(b, str):
                u = parse_unique(b, fn)
                if u:
                    out.append(u)
    out.sort(key=lambda u: u["n"])
    return out


# ---------------------------------------------------------------- main

def write(name, doc):
    path = os.path.join(OUT, name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    os.replace(tmp, path)
    return os.path.getsize(path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build mordecai_data/ from Path of Building (PoE2).")
    ap.add_argument("--pob", help="local PathOfBuilding-PoE2 folder (holding src/ and manifest.xml)")
    ap.add_argument("--branch", default="dev", help="GitHub branch when downloading (default: dev)")
    a = ap.parse_args(argv)
    src = Source(a.pob, a.branch)
    if a.pob and not os.path.isdir(os.path.join(a.pob, "src")):
        sys.exit("--pob must be the PoB-PoE2 folder that holds src/ and manifest.xml")
    print(f"Reading Path of Building PoE2 from {src.where()} ...")
    ver, date, manifest_xml = pob_version(src)
    tv = tree_version(src)
    print(f"  PoB {ver} ({date or 'no date'}), passive tree {tv}")
    os.makedirs(OUT, exist_ok=True)
    tree = build_tree(src, tv)
    gems = build_gems(src)
    uniques = build_uniques(src, manifest_xml)
    sizes = {"tree.json": write("tree.json", tree), "gems.json": write("gems.json", gems),
             "uniques.json": write("uniques.json", uniques)}
    game = tv.replace("_", ".")
    info = {"game_version": game, "tree_version": tv, "pob_version": ver, "pob_date": date,
            "built": time.strftime("%Y-%m-%d"), "source": f"Path of Building PoE2 {ver}, read from {src.where()}",
            "counts": {"passives": len(tree["nodes"]), "gems": len(gems), "uniques": len(uniques)}}
    sizes["version.json"] = write("version.json", info)
    total = sum(sizes.values())
    print(f"  {len(tree['nodes'])} passives, {len(gems)} gems, {len(uniques)} uniques")
    for k, v in sizes.items():
        print(f"  mordecai_data/{k}: {v / 1024:.0f} KB")
    print(f"Done: {total / 1024 / 1024:.2f} MB. Next: py -3 publish.py -m \"Mordecai data for PoE2 {game}\"")


if __name__ == "__main__":
    main()
