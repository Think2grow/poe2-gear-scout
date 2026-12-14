"""Mordecai: the build guide chat in PoE2 Gear Scout (standard library only, no Tk here).

Mordecai talks to Anthropic's Messages API over HTTPS (api.anthropic.com only) with the player's
own key. What a question sends: the chat, plus whatever Mordecai looks up with its tools (your
build profile, act, resistances, a summary of the gear you saved in Gear Scout, your PoB tree and
skills if you imported them, an item you paste). Nothing else leaves the PC.

Grounding: the model's training predates Path of Exile 2 1.0, so facts come from tools:
- a local data pack (mordecai_data/, built from Path of Building PoE2 by tools/build_mordecai_data.py):
  passive tree, gems, uniques
- Gear Scout's own data and scorer: craft_data.json mod pool, the item check, the saved character
- the server-side web search / web fetch tools for anything newer than the data pack

Files (per player, never uploaded, never replaced by updates):
    mordecai_key.json       the player's Anthropic key (Disconnect deletes it)
    mordecai_settings.json  model, effort, budget knobs (written with defaults on first connect)
    mordecai_session.json   the conversation, its cost, the active guide and the stated build goal

Trade: find_trade_upgrades searches the official trade site (trade.py, same network rules as before) and
scores up to 40 real listings with Gear Scout's own scorer; the window shows them on a card with an
"Open on trade site" button. Seller names and whispers never reach the model.

New builds: Mordecai can write a guide (save_guide) and propose a Gear Scout build profile
(propose_build_profile). A proposal only shows the player a card; custom_builds/<id>.json is written
and the app switches builds only when the player clicks "Use it" (adopt_profile + the app's switch).

Model "auto" (the default) sends each question to the cheapest model that can handle it (route()):
Haiku for item questions and short lookups, Sonnet for planning; never Opus by itself.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque

import build_profiles as BP
import trade as TR

APP_DIR = os.path.dirname(os.path.abspath(__file__))
KEY_FILE = "mordecai_key.json"
SETTINGS_FILE = "mordecai_settings.json"
SESSION_FILE = "mordecai_session.json"
KNOWLEDGE_FILE = "stat_knowledge.json"   # ratings the checker uses + notes; a user file (updates keep it)
DATA_DIR = "mordecai_data"

API_URL = "https://api.anthropic.com/v1/messages"
ALLOWED_URLS = [API_URL]                 # tests add a local fake server here; the app never does
API_VERSION = "2026-10-21"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-fable-5-1")

AUTO = "auto"
HAIKU, SONNET = "claude-haiku-5-5", "claude-sonnet-5-5"

DEFAULT_SETTINGS = {
    "model": AUTO,                   # Haiku or Sonnet per question (route); or a fixed model from the tab
    "effort": "medium",              # low | medium | high: how hard the model thinks
    "max_tokens": 32000,             # per reply (thinking included); only what is used is billed
    "history_token_budget": 40000,   # older turns are dropped past this many input tokens
    "web_search": True,
    "web_search_max_uses": 3,        # per request ($10 per 1,000 searches)
    "cache_ttl": "1h",               # "1h" keeps the cache between questions asked minutes apart; "5m" is cheaper per write
    "settings_version": 3,
    "fallbacks": True,               # if the model declines, Anthropic retries on another model
    "max_tool_rounds": 12,           # local tool calls per question
}

# The models offered in the Mordecai tab, cheapest last. (id, label, rough cost per question)
MODEL_CHOICES = [(AUTO, "Auto (recommended)", "Haiku for items and lookups, Sonnet for planning"),
                 ("claude-opus-5-5", "Opus 5.5", "best, about 6-10 cents a question"),
                 ("claude-sonnet-5-5", "Sonnet 5.5", "always Sonnet, about 3-5 cents"),
                 ("claude-haiku-5-5", "Haiku 5.5", "always Haiku: cheapest, under 1 cent, simpler answers")]

# USD per million tokens: input, 5-minute cache write, cache read, output (Anthropic pricing page).
# A 1-hour cache write costs 2x input instead of 1.25x.
PRICES = {
    "claude-opus-5-5": (4.00, 5.00, 0.20, 20.00),
    "claude-sonnet-5-5": (2.00, 2.50, 0.10, 10.00),
    "claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50),
    "claude-opus-5": (5.00, 6.25, 0.50, 25.00),
    "claude-sonnet-5": (2.00, 2.50, 0.20, 10.00),
    "claude-opus-4-8": (5.00, 6.25, 0.50, 25.00),
    "claude-fable-5-2": (8.00, 10.00, 0.20, 40.00),
}
WEB_SEARCH_USD = 0.01                    # per search
MODEL_NAMES = {"claude-opus-5-5": "Claude Opus 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5",
               "claude-haiku-5-5": "Claude Haiku 5.5", "claude-opus-5": "Claude Opus 5",
               "claude-sonnet-5": "Claude Sonnet 5", "claude-fable-5-2": "Claude Fable 5.2"}

MAX_TOOL_RESULT_CHARS = 9000
MAX_GUIDE_CHARS = 60000
MAX_PAUSES = 4


def model_name(model):
    return "Auto" if model == AUTO else MODEL_NAMES.get(model, model)


def short_model_name(model):
    return model_name(model).replace("Claude ", "")


# ---------------------------------------------------------------- auto: which model answers
# Decided before the request, from the question alone (deterministic). Haiku: item questions and short
# factual lookups. Sonnet: planning (tree paths, new builds, guides, gear strategy, crafting plans) and
# anything long or unclear. Opus is never picked automatically.
PLANNING_RE = re.compile(
    r"\b(path|tree|route|next (?:step|passive|node|point)|take next|level(?:l?ing)? (?:up|plan|guide)|leveling|"
    r"build|guide|craft|crafting|plan|strategy|respec|ascendancy|compare|vs\.?|versus|should i|which is better|"
    r"recommend|budget|league start|endgame|map(?:ping)?|boss|gear (?:up|plan)|upgrade path|priorit|"
    r"https?://)", re.I)
LOOKUP_RE = re.compile(r"^\s*(what(?:'s| is| are| does| do)|how (?:does|do|much)|which (?:gem|unique|support|passive)|"
                       r"tell me (?:about|what)|explain|define)\b", re.I)
SHORT_ITEM_QUESTION = 200      # characters of question around a pasted item
SHORT_LOOKUP = 160
# "Find me a bow upgrade under 50 ex": the work is the local find_trade_upgrades tool, so Haiku is enough.
# Anything that also plans (tree, crafting, builds, comparisons, a link) goes to Sonnet as before.
TRADE_RE = re.compile(
    r"\b(?:(?:find|search|show|get|look(?:ing)? for|shop(?:ping)? for)\b.{0,60}\b(?:upgrades?|on (?:the )?trade|"
    r"trade site|to buy)\b|(?:upgrades?|items?|gear)\b.{0,40}\b(?:on (?:the )?trade|trade site|to buy)\b|"
    r"what (?:should|can|do) i buy\b|\bbuy (?:me )?(?:a|an|some|new|better)\b)", re.I)
TRADE_PLANNING_RE = re.compile(
    r"\b(path|tree|passive|craft|crafting|respec|ascendancy|compare|vs\.?|versus|which is better|strategy|"
    r"guide|build (?:for|around)|new build|plan|https?://)", re.I)
SHORT_TRADE = 200


def route(text, kind="chat"):
    """(model, effort, why) for one question when the model setting is "auto".
    kind: "chat" (typed), "item" (Ask about last copied item), "ask_about" (Ask Mordecai links),
    "guide" (Paste guide), "build" (anything that makes or adopts a build)."""
    if kind in ("item", "ask_about"):
        return HAIKU, "low", "item question"
    if kind in ("guide", "build"):
        return SONNET, "medium", "planning"
    text = text or ""
    q, item = find_item_text(text)
    if item:
        if len(q) <= SHORT_ITEM_QUESTION and not PLANNING_RE.search(q):
            return HAIKU, "low", "pasted item"
        return SONNET, "medium", "planning"
    t = text.strip()
    if len(t) <= SHORT_TRADE and TRADE_RE.search(t) and not TRADE_PLANNING_RE.search(t):
        return HAIKU, "low", "trade search"
    if len(t) > 300 or PLANNING_RE.search(t):
        return SONNET, "medium", "planning"
    if len(t) <= SHORT_LOOKUP and LOOKUP_RE.match(t):
        return HAIKU, "low", "lookup"
    return SONNET, "medium", "default"


# ================================================================ files

def _path(app_dir, name):
    return os.path.join(app_dir or APP_DIR, name)


def _write_json(path, doc, private=False):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1, ensure_ascii=False)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)
    if private:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def _read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


# ---------------------------------------------------------------- the key

KEY_RE = re.compile(r"^sk-ant-[A-Za-z0-9_\-]{16,}$")


def clean_key(text):
    """Whatever was pasted, trimmed (quotes and spaces copied with it are dropped)."""
    return (text or "").strip().strip("'\"").strip()


def looks_like_key(text):
    return bool(KEY_RE.match(clean_key(text)))


def mask_key(key):
    """Shown in the app instead of the key: the start and the last four characters."""
    key = clean_key(key)
    if len(key) < 12:
        return "•" * 8
    return key[:7] + "•" * 8 + key[-4:]


def load_key(app_dir=None):
    doc = _read_json(_path(app_dir, KEY_FILE))
    key = doc.get("key") if isinstance(doc, dict) else None
    return clean_key(key) if isinstance(key, str) and key.strip() else None


def save_key(key, app_dir=None):
    key = clean_key(key)
    if not looks_like_key(key):
        raise ValueError("That doesn't look like an Anthropic key (they start with sk-ant-).")
    _write_json(_path(app_dir, KEY_FILE), {"key": key, "saved": time.strftime("%Y-%m-%d %H:%M")},
                private=True)


def delete_key(app_dir=None):
    p = _path(app_dir, KEY_FILE)
    for f in (p, p + ".tmp"):
        try:
            os.remove(f)
        except FileNotFoundError:
            pass
    return not os.path.exists(p)


# ---------------------------------------------------------------- settings

def save_setting(app_dir, key, value):
    """Change one setting (the model picker uses this) and keep the rest of the file."""
    p = _path(app_dir, SETTINGS_FILE)
    s = load_settings(app_dir)
    s[key] = value
    _write_json(p, s)
    return load_settings(app_dir)


def load_settings(app_dir=None, write_defaults=False):
    p = _path(app_dir, SETTINGS_FILE)
    doc = _read_json(p)
    s = dict(DEFAULT_SETTINGS)
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k in DEFAULT_SETTINGS and isinstance(v, type(DEFAULT_SETTINGS[k])):
                s[k] = v
    elif write_defaults and not os.path.exists(p):
        try:
            _write_json(p, s)
        except OSError:
            pass
    if isinstance(doc, dict) and int(doc.get("settings_version", 1) or 1) < 2:
        # settings written before 1.1 hold the old defaults: move them to the cheaper ones once
        if doc.get("model") == "claude-opus-5-5":
            s["model"] = DEFAULT_SETTINGS["model"]
        for k, old in (("history_token_budget", 60000), ("web_search_max_uses", 5)):
            if doc.get(k) == old:
                s[k] = DEFAULT_SETTINGS[k]
        s["settings_version"] = 2
    if isinstance(doc, dict) and int(doc.get("settings_version", 1) or 1) < 3:
        # settings from before Auto: the old default (Sonnet) becomes Auto once; a picked model stays
        if s["model"] == SONNET and doc.get("model") in (None, SONNET, "claude-opus-5-5"):
            s["model"] = AUTO
        s["settings_version"] = 3
        try:
            _write_json(p, s)
        except OSError:
            pass
    if s["model"] not in PRICES and s["model"] != AUTO:
        s["model"] = DEFAULT_SETTINGS["model"]
    if s["cache_ttl"] not in ("5m", "1h"):
        s["cache_ttl"] = DEFAULT_SETTINGS["cache_ttl"]
    if s["effort"] not in ("low", "medium", "high", "xhigh", "max"):
        s["effort"] = DEFAULT_SETTINGS["effort"]
    s["max_tokens"] = max(1024, min(int(s["max_tokens"]), 128000))
    s["history_token_budget"] = max(8000, int(s["history_token_budget"]))
    return s


# ---------------------------------------------------------------- the session

class Session:
    """The conversation and what Mordecai remembers between runs (mordecai_session.json)."""

    def __init__(self, app_dir=None):
        self.path = _path(app_dir, SESSION_FILE)
        self.messages = []
        self.cost = 0.0
        self.tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "searches": 0}
        self.guide = None           # {"text": ..., "url": ..., "saved": ...}
        self.goal = ""
        self.last_input_tokens = 0
        self.transcript = []        # [(role, text)] what the window shows after a restart
        doc = _read_json(self.path)
        if isinstance(doc, dict):
            if isinstance(doc.get("messages"), list):
                self.messages = [m for m in doc["messages"] if isinstance(m, dict) and m.get("role") in ("user", "assistant")]
            self.cost = float(doc.get("cost") or 0.0)
            if isinstance(doc.get("tokens"), dict):
                self.tokens.update({k: int(v) for k, v in doc["tokens"].items() if k in self.tokens and isinstance(v, (int, float))})
            self.guide = doc.get("guide") if isinstance(doc.get("guide"), dict) else None
            self.goal = doc.get("goal") if isinstance(doc.get("goal"), str) else ""
            self.last_input_tokens = int(doc.get("last_input_tokens") or 0)
            if isinstance(doc.get("transcript"), list):
                self.transcript = [tuple(x) for x in doc["transcript"] if isinstance(x, list) and len(x) == 2][-200:]

    def save(self):
        _write_json(self.path, {"messages": self.messages, "cost": round(self.cost, 6), "tokens": self.tokens,
                                "guide": self.guide, "goal": self.goal,
                                "last_input_tokens": self.last_input_tokens,
                                "transcript": [list(x) for x in self.transcript[-200:]]})

    def new_conversation(self):
        self.messages, self.transcript = [], []
        self.cost, self.last_input_tokens = 0.0, 0
        self.tokens = {k: 0 for k in self.tokens}

    def set_guide(self, text):
        text = (text or "").strip()
        if not text:
            self.guide = None
            return None
        if re.match(r"^https?://\S+$", text):
            self.guide = {"url": text, "saved": time.strftime("%Y-%m-%d %H:%M")}
        else:
            self.guide = {"text": text[:MAX_GUIDE_CHARS], "saved": time.strftime("%Y-%m-%d %H:%M"),
                          "truncated": len(text) > MAX_GUIDE_CHARS}
        return self.guide

    def save_written_guide(self, title, text, url=None):
        """A guide Mordecai wrote or summarized (save_guide): kept as the active guide."""
        text = (text or "").strip()
        self.guide = {"title": (title or "").strip()[:120], "text": text[:MAX_GUIDE_CHARS],
                      "saved": time.strftime("%Y-%m-%d %H:%M"), "truncated": len(text) > MAX_GUIDE_CHARS,
                      "by": "mordecai"}
        if url:
            self.guide["url"] = url
        return self.guide

    def guide_title(self):
        g = self.guide or {}
        if g.get("title"):
            return g["title"]
        if g.get("url"):
            return g["url"]
        if g.get("text"):
            first = next((l.strip(" #*") for l in g["text"].splitlines() if l.strip()), "")
            return first[:80] or "pasted guide"
        return ""


# ================================================================ pasted items

def find_item_text(text):
    """(question, item text) when the text holds a PoE2 item copied with Ctrl+C, else (text, None)."""
    if not text or "Item Class:" not in text or "Rarity:" not in text:
        return text, None
    i = text.index("Item Class:")
    item = text[i:].strip()
    if "--------" not in item:
        return text, None
    return text[:i].strip(), item


# ================================================================ game data (mordecai_data/)

def _words(q):
    return [w for w in re.split(r"[^a-z0-9%+]+", (q or "").lower()) if w]


class GameData:
    def __init__(self, app_dir=None):
        self.dir = _path(app_dir, DATA_DIR)
        self._tree = self._gems = self._uniques = None
        self._version = None
        self._lock = threading.Lock()
        self._cls = self._asc = None     # whose version of switchable nodes to show (set_variant)
        self._view = {}

    def _load(self, name):
        with open(os.path.join(self.dir, name), encoding="utf-8") as f:
            return json.load(f)

    def version(self):
        if self._version is None:
            self._version = _read_json(os.path.join(self.dir, "version.json"), {}) or {}
        return self._version

    def label(self):
        v = self.version()
        if not v:
            return "Data: missing (update Gear Scout)"
        return f"Data: PoE2 {v.get('game_version', '?')} (PoB {v.get('pob_version', '?')}, {v.get('pob_date') or v.get('built', '')})"

    # ------------------------------------------------ passive tree
    def tree(self):
        with self._lock:
            if self._tree is None:
                t = self._load("tree.json")
                nodes = {int(k): v for k, v in t["nodes"].items()}
                by_name = {}
                for nid, n in nodes.items():
                    names = {n["n"]} | {v["n"] for v in (n.get("o") or {}).values() if v.get("n")}
                    for nm in names:
                        by_name.setdefault(nm.lower(), []).append(nid)
                t["nodes"], t["by_name"] = nodes, by_name
                t["alias"] = {int(k): int(v) for k, v in (t.get("alias") or {}).items()}
                self._tree = t
            return self._tree

    # 1.0 "switchable" nodes are a different notable for some classes (Duelist and Mercenary share a start), and
    # Abyssal Lich reuses some Lich nodes under new names. set_variant picks the version the player sees.
    def set_variant(self, char_class=None, ascendancy=None):
        cls, asc = (char_class or None), (ascendancy or None)
        if (cls, asc) != (self._cls, self._asc):
            self._cls, self._asc, self._view = cls, asc, {}

    def _variant_key(self, n):
        o = n.get("o")
        if not o:
            return None
        if self._asc and self._asc in o:
            return self._asc
        if self._cls and self._cls in o:
            return self._cls
        return None

    def node(self, nid):
        """A node as the player's class (and ascendancy) sees it."""
        n = self.tree()["nodes"][nid]
        if not n.get("o"):
            return n
        if nid not in self._view:
            key = self._variant_key(n)
            self._view[nid] = dict(n, **n["o"][key]) if key else n
        return self._view[nid]

    def canon_ids(self, ids):
        """Node ids from a build: a class's own id for a switchable node becomes the tree's node id."""
        t = self.tree()
        out = set()
        for x in ids:
            x = int(x)
            out.add(t["alias"].get(x, x))
        return out

    def _ascs(self, nid):
        n = self.tree()["nodes"][nid]
        out = {n["a"]} if n.get("a") else set()
        out |= {v["a"] for v in (n.get("o") or {}).values() if v.get("a")}
        return out

    def node_brief(self, nid, allocated=None, dist=None):
        n = self.node(nid)
        out = {"id": nid, "name": n["n"], "kind": n["k"]}
        if n.get("a"):
            out["ascendancy"] = n["a"]
        if n.get("s"):
            out["stats"] = n["s"]
        base = self.tree()["nodes"][nid]
        if base.get("o") and not (self._cls or self._asc):
            # class unknown: say which classes see another notable here
            other = {k: v["n"] for k, v in base["o"].items() if v.get("n")}
            if other:
                out["name_for_class"] = other
        elif base.get("o"):
            key = self._variant_key(base)
            other = {k: v["n"] for k, v in base["o"].items() if k != key and v.get("n") and v["n"] != n["n"]}
            if base["n"] != n["n"]:
                other["other classes"] = base["n"]
            if other:
                out["other_classes_see"] = other
        if allocated is not None:
            out["allocated"] = nid in allocated
        if dist is not None and nid in dist and nid not in (allocated or ()):
            out["points_away"] = dist[nid]
        return out

    def _passable(self, nid, asc):
        n = self.tree()["nodes"].get(nid)
        if not n or n["k"] == "class_start":
            return False
        return asc in self._ascs(nid) if asc else not n.get("a")

    def distances(self, sources, asc=None, limit=None):
        """Points needed to reach each node from the allocated set (multi-source BFS)."""
        nodes = self.tree()["nodes"]
        dist = {s: 0 for s in sources if s in nodes}
        q = deque(dist)
        while q:
            cur = q.popleft()
            d = dist[cur]
            if limit is not None and d >= limit:
                continue
            for nb in nodes[cur]["c"]:
                if nb not in dist and self._passable(nb, asc):
                    dist[nb] = d + 1
                    q.append(nb)
        return dist

    def resolve(self, name_or_id):
        """[node ids] for a node id or a (case-insensitive) name; partial name as a last resort."""
        t = self.tree()
        s = str(name_or_id).strip()
        if s.isdigit():
            i = t["alias"].get(int(s), int(s))
            if i in t["nodes"]:
                return [i]
        ids = t["by_name"].get(s.lower())
        if ids:
            return list(dict.fromkeys(ids))
        ws = _words(s)
        if not ws:
            return []
        hits = list(dict.fromkeys(nid for nm, l in t["by_name"].items() if all(w in nm for w in ws) for nid in l))
        big = [h for h in hits if t["nodes"][h]["k"] in ("notable", "keystone", "jewel")]
        return (big or hits)[:20]

    def class_of(self, name):
        """(class, ascendancy) for a class or ascendancy name, case-insensitive; None if unknown."""
        s = (name or "").strip().lower()
        for cls, ascs in (self.tree().get("classes") or {}).items():
            if cls.lower() == s:
                return cls, None
            for a in ascs:
                if a.lower() == s:
                    return cls, a
        return None

    def start_nodes(self, char_class):
        out = []
        for nid, n in self.tree()["nodes"].items():
            if n["k"] == "class_start" and char_class and char_class in (n.get("cls") or []):
                out.append(nid)
        return out

    def _hay(self, nid):
        """Search text: the player's version of the node, or every version when the class isn't known."""
        base = self.tree()["nodes"][nid]
        n = self.node(nid)
        parts = [n["n"]] + list(n.get("s", []))
        if base.get("o") and not (self._cls or self._asc):
            for v in base["o"].values():
                parts += [v.get("n", "")] + list(v.get("s", []))
        return " ".join(parts).lower()

    def search_passives(self, query, kind=None, ascendancy=None, allocated=None, limit=12):
        t = self.tree()
        ws = _words(query)
        if not ws:
            return []
        dist = self.distances(allocated) if allocated else None
        hits = []
        for nid in t["nodes"]:
            n = self.node(nid)
            if kind and n["k"] != kind:
                continue
            if ascendancy and ascendancy.lower() not in {a.lower() for a in self._ascs(nid)}:
                continue
            if not all(w in self._hay(nid) for w in ws):
                continue
            name = n["n"].lower()
            score = (0 if all(w in name for w in ws) else 1,
                     {"keystone": 0, "notable": 0, "jewel": 1}.get(n["k"], 2),
                     1 if n.get("a") and not ascendancy else 0,
                     dist.get(nid, 999) if dist else 0)
            hits.append((score, nid))
        hits.sort()
        out, seen = [], set()
        for _, nid in hits:
            n = self.node(nid)
            key = (n["n"], tuple(n.get("s", [])), n.get("a"))
            if n["k"] in ("small", "attribute") and key in seen:
                continue                         # many identical small nodes: show one
            seen.add(key)
            out.append(self.node_brief(nid, allocated, dist))
            if len(out) >= limit:
                break
        return out

    def get_passive(self, name_or_id, allocated=None):
        ids = self.resolve(name_or_id)
        if not ids:
            return None
        dist = self.distances(allocated) if allocated else None
        if dist:
            ids.sort(key=lambda i: dist.get(i, 999))
        out = []
        for nid in ids[:5]:
            b = self.node_brief(nid, allocated, dist)
            b["neighbors"] = [{"id": x, "name": self.node(x)["n"], "kind": self.node(x)["k"]}
                              for x in self.tree()["nodes"][nid]["c"]]
            out.append(b)
        return out

    def path_between(self, frm, to, allocated=None, char_class=None):
        """Shortest path (fewest points). frm: node name/id, or empty for "from my tree"."""
        t = self.tree()
        targets = self.resolve(to)
        if not targets:
            return {"error": f"No passive named {to!r}. Try search_passives."}
        if frm:
            sources = self.resolve(frm)
            if not sources:
                return {"error": f"No passive named {frm!r}."}
        else:
            sources = list(allocated or []) or self.start_nodes(char_class)
            if not sources:
                return {"error": "No allocated tree and no class known: import the PoB build, or give a start node."}
        best = None
        for tgt in targets:
            asc = self.node(tgt).get("a")
            srcs = [s for s in sources if (asc and asc in self._ascs(s)) or (not asc and t["nodes"][s]["k"] == "class_start")
                    or (not asc and not t["nodes"][s].get("a"))]
            if asc and not srcs:
                srcs = [nid for nid, n in t["nodes"].items() if n["k"] == "ascendancy_start" and asc in self._ascs(nid)]
            path = self._bfs_path(srcs, tgt, asc)
            if path and (best is None or len(path) < len(best)):
                best = path
        if not best:
            return {"error": "No path found (different ascendancy, or the node can't be reached)."}
        have = set(allocated or [])
        steps = [self.node_brief(n, have or None) for n in best]
        new = [s for s in steps[1:] if not s.get("allocated")]
        return {"from": steps[0]["name"], "to": steps[-1]["name"], "points_needed": len(new), "path": steps}

    def _bfs_path(self, sources, target, asc):
        nodes = self.tree()["nodes"]
        prev = {s: None for s in sources if s in nodes}
        q = deque(prev)
        while q:
            cur = q.popleft()
            if cur == target:
                out = []
                while cur is not None:
                    out.append(cur)
                    cur = prev[cur]
                return out[::-1]
            for nb in nodes[cur]["c"]:
                if nb not in prev and (nb == target or self._passable(nb, asc)):
                    prev[nb] = cur
                    q.append(nb)
        return None

    def nearby_notables(self, allocated, max_points=8, query=None, limit=15):
        if not allocated:
            return []
        dist = self.distances(allocated, limit=max_points)
        ws = _words(query)
        out = []
        for nid, d in dist.items():
            if nid in allocated:
                continue
            n = self.node(nid)
            if n["k"] not in ("notable", "keystone", "jewel"):
                continue
            if ws and not all(w in self._hay(nid) for w in ws):
                continue
            out.append((d, n["k"] != "keystone", n["n"], nid))
        out.sort()
        return [self.node_brief(nid, allocated, dist) for _, _, _, nid in out[:limit]]

    def allocated_summary(self, allocated):
        t = self.tree()
        nodes = [self.node(i) for i in allocated if i in t["nodes"]]
        pick = lambda k: sorted({n["n"] for n in nodes if n["k"] == k and not n.get("a")})
        return {"points": sum(1 for n in nodes if n["k"] not in ("class_start", "ascendancy_start") and not n.get("a")),
                "keystones": pick("keystone"), "notables": pick("notable"),
                "ascendancy_nodes": sorted({n["n"] for n in nodes if n.get("a") and n["k"] != "ascendancy_start"}),
                "jewel_sockets": sum(1 for n in nodes if n["k"] == "jewel")}

    # ------------------------------------------------ gems and uniques
    def gems(self):
        with self._lock:
            if self._gems is None:
                self._gems = self._load("gems.json")
            return self._gems

    def search_gems(self, query, support=None, limit=10):
        ws = _words(query)
        out = []
        for g in self.gems():
            if support is not None and g["support"] != support:
                continue
            name = g["n"].lower()
            hay = " ".join([name, g.get("tags", ""), g.get("type", ""), g.get("desc", ""),
                            " ".join(g.get("skill_types", []))]).lower()
            if ws and not all(w in hay for w in ws):
                continue
            out.append(((0 if all(w in name for w in ws) else 1), g["n"], g))
        out.sort(key=lambda x: (x[0], x[1]))
        return [g for _, _, g in out[:limit]]

    def get_gem(self, name):
        n = (name or "").strip().lower()
        exact = [g for g in self.gems() if g["n"].lower() == n]
        return exact or self.search_gems(name, limit=3)

    def uniques(self):
        with self._lock:
            if self._uniques is None:
                self._uniques = self._load("uniques.json")
            return self._uniques

    def search_uniques(self, query, slot=None, limit=8):
        ws = _words(query)
        out = []
        for u in self.uniques():
            if slot and slot.lower().rstrip("s") not in (u.get("slot", "") + " " + u.get("base", "")).lower():
                continue
            name = u["n"].lower()
            hay = " ".join([name, u.get("base", ""), u.get("slot", "")] + u.get("imp", []) + u.get("mods", [])).lower()
            if ws and not all(w in hay for w in ws):
                continue
            out.append((0 if name == " ".join(ws) else 1 if all(w in name for w in ws) else 2, u["n"], u))
        out.sort(key=lambda x: (x[0], x[1]))
        return [u for _, _, u in out[:limit]]


# ================================================================ tools

TREE_TOOLS = ("search_passives", "get_passive", "path_between", "nearby_notables")

def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


_S = {"type": "string"}
_I = {"type": "integer"}

_FOR_CLASS = ("Plan for this class or ascendancy instead of the player's own (e.g. 'Witch' or 'Lich' when the "
              "player asks about a build they don't play). Some notables are a different node per class, so set "
              "it whenever the build being discussed isn't the player's current character.")

TOOL_DEFS = [
    {"name": "get_character",
     "description": "The player's character as Gear Scout knows it: build profile, act, resistances, life/ES/mana, "
                    "equipped gear summary, Path of Building info (class, ascendancy, level, allocated passives, "
                    "skill gems) if imported, recent item checks, the active guide's title and the stated build goal. "
                    "Call this first in a conversation and whenever their current state matters.",
     "input_schema": _schema({})},
    {"name": "score_item",
     "description": "Score a PoE2 item (the full Ctrl+C text) with Gear Scout's own scorer against what the player wears: "
                    "UPGRADE / SIDEGRADE / NOT AN UPGRADE, points, and stat-by-stat changes.",
     "input_schema": _schema({"item_text": dict(_S, description="The item text exactly as copied in game")}, ["item_text"])},
    {"name": "search_passives",
     "description": "Search the PoE2 1.0 passive tree (names and stat text; all words must match). Returns nodes with "
                    "id, kind (keystone/notable/small/attribute/jewel), ascendancy, stats, and points_away from the "
                    "player's allocated tree when it is known.",
     "input_schema": _schema({"query": _S,
                              "kind": {"type": "string", "enum": ["keystone", "notable", "small", "attribute", "jewel"]},
                              "ascendancy": dict(_S, description="Only this ascendancy's nodes, e.g. Stormweaver"),
                              "limit": _I, "for_class": dict(_S, description=_FOR_CLASS)}, ["query"])},
    {"name": "get_passive",
     "description": "Full details of a passive node by exact name or id: stats, neighbors, whether it is allocated and "
                    "how many points away it is.",
     "input_schema": _schema({"name_or_id": _S, "for_class": dict(_S, description=_FOR_CLASS)}, ["name_or_id"])},
    {"name": "path_between",
     "description": "Cheapest path of passive points to a node. Leave 'from' empty to path from the player's allocated "
                    "tree (or their class start). Returns every node on the way and points_needed.",
     "input_schema": _schema({"to": _S, "from": _S, "for_class": dict(_S, description=_FOR_CLASS)}, ["to"])},
    {"name": "nearby_notables",
     "description": "Notables, keystones and jewel sockets reachable from the player's allocated tree within max_points, "
                    "nearest first, optionally filtered by words in the name or stats. Needs an imported PoB tree.",
     "input_schema": _schema({"max_points": _I, "query": _S, "for_class": dict(_S, description=_FOR_CLASS)}, [])},
    {"name": "search_gems",
     "description": "Search PoE2 1.0 skill and support gems by name, tags or description words.",
     "input_schema": _schema({"query": _S, "support": {"type": "boolean"}, "limit": _I}, ["query"])},
    {"name": "get_gem",
     "description": "One gem by name: type, tags, attribute requirements, weapon requirements, description, spirit cost.",
     "input_schema": _schema({"name": _S}, ["name"])},
    {"name": "search_uniques",
     "description": "Search PoE2 1.0 unique items (current variant) by name, base or mod words; optional slot "
                    "(ring, amulet, body, helmet, gloves, boots, belt, wand, staff, focus, bow, quiver, ...).",
     "input_schema": _schema({"query": _S, "slot": _S, "limit": _I}, ["query"])},
    {"name": "get_unique",
     "description": "One unique item by name: base, mods (PoE2 1.0), and, when Gear Scout has them, its own unique "
                    "data and a rating of the unique's special effect for the player's build with the reason and "
                    "source. Use this before judging a unique.",
     "input_schema": _schema({"name": _S}, ["name"])},
    {"name": "search_mods",
     "description": "Explicit modifiers that can roll on an item class or base type (e.g. 'Wand', 'Rings', "
                    "'Body Armours', 'Siphoning Wand'), with tier text, prefix/suffix and the item level needed. "
                    "Filter with words in 'text'.",
     "input_schema": _schema({"item": _S, "text": _S, "limit": _I}, ["item"])},
    {"name": "get_active_guide",
     "description": "The build guide the player saved (text or URL). Use it to keep advice consistent with their guide.",
     "input_schema": _schema({})},
    {"name": "set_build_goal",
     "description": "Remember the build the player says they are playing or aiming for (e.g. 'Arc Stormweaver, "
                    "following the Maxroll leveling guide'), so later conversations start from it.",
     "input_schema": _schema({"goal": _S}, ["goal"])},
    # new tools go last: the tool list is cached as a prefix
    {"name": "save_guide",
     "description": "Save a build guide as the player's active guide (shown in the tab, read back with "
                    "get_active_guide). Use it for a guide you wrote for a new build, or a summary of a guide the "
                    "player gave you. Write the guide here, not in the chat; the chat gets the next step only.",
     "input_schema": _schema({"title": dict(_S, description="Short build name, e.g. 'Ice Strike Monk (leveling)'"),
                              "text": dict(_S, description="The guide: skills and supports, passives in order, "
                                                           "gear priorities, defenses, leveling steps"),
                              "source_url": dict(_S, description="The page it came from, if any")},
                             ["title", "text"])},
    {"name": "propose_build_profile",
     "description": "Propose a Gear Scout build profile so gear checks, crafting and trade searches score for this "
                    "build. The player sees a card and decides; nothing changes unless they click Use it. Errors "
                    "come back if a field is wrong: fix them and call again. Weapon classes: " +
                    ", ".join(BP.MAIN_CLASSES) + ". Off-hand classes: " + ", ".join(BP.OFFHAND_CLASSES) + ".",
     "input_schema": _schema({"profile": {
         "type": "object", "additionalProperties": False,
         "required": ["title", "class", "archetype", "element", "defense", "weapons", "main_skill"],
         "properties": {
             "title": dict(_S, description="Build name, 3-60 characters"),
             "class": _S,
             "ascendancy": {"type": ["string", "null"]},
             "archetype": {"type": "string", "enum": list(BP.ARCHETYPES)},
             "element": {"type": "string", "enum": list(BP.ELEMENTS)},
             "defense": {"type": "string", "enum": list(BP.DEFENSES)},
             "weapons": {"type": "object", "additionalProperties": False, "required": ["main"],
                         "properties": {"main": {"type": "array", "items": _S},
                                        "offhand": {"type": "array", "items": _S}}},
             "main_skill": _S,
             "key_stats": {"type": "array", "items": _S,
                           "description": "Words of stats the build wants that Gear Scout should credit"},
             "dead": {"type": "array", "items": _S, "description": "Words of stats that do nothing for the build"},
             "source": {"type": "object", "additionalProperties": False, "required": ["kind"],
                        "properties": {"kind": {"type": "string", "enum": ["mordecai", "guide"]},
                                       "url": {"type": ["string", "null"]}}}}}},
         ["profile"])},
    {"name": "find_trade_upgrades",
     "description": "Search the official PoE2 trade site for items that beat what the player wears in one slot, and "
                    "score up to 100 real listings with Gear Scout's own scorer against their worn set. "
                    "Returns the best listings with damage_pct (the build's damage with the item swapped in), "
                    "defense_pct (the life + energy shield pool, weighted for the build), points (Gear Scout's scale, "
                    "12+ = upgrade), the price, short mods, how many listings were checked and matched, and the "
                    "trade search link. min_upgrade_pct applies to damage for the weapon and a quiver or focus, and "
                    "to the larger of damage and defense for other slots. Use it when the player asks what to buy "
                    "or for an upgrade on trade. Ring = the weaker worn ring. at_level searches gear usable at a "
                    "future level ('a bow I can use at 45'). top_link is a second search that shows only the best "
                    "few listings. Present the results as a short table (name, upgrade %, price in ex, level), "
                    "recommend ONE with a one-line reason (the stat that matters most for the build, value for the "
                    "price; a 1% better item at triple the price isn't the pick), and give the link that opens only "
                    "that item: item_link when the pick is result 1, otherwise call trade_item_link with its rank. "
                    "Never give url or top_link as the way to find the pick: they open many listings. When the player "
                    "names the item they want ('a belt with 80 life, 20% lightning res and 2 charm slots'), pass "
                    "exact_stats: the trade site then returns only listings with every one of those stats, across "
                    "all listings, and every match comes back scored (not only upgrades). If a stat can't be matched "
                    "the result lists close matches: ask the player which one, or pass that stat's exact text.",
     "input_schema": _schema({
         "slot": {"type": "string", "enum": ["Weapon", "Bow", "Off hand", "Quiver", "Helmet", "Body Armour", "Gloves",
                                             "Boots", "Belt", "Amulet", "Ring", "Ring 1", "Ring 2"],
                  "description": "Gear slot. Weapon/Bow = the build's weapon slot, Off hand/Quiver = its off hand"},
         "min_upgrade_pct": {"type": "number", "minimum": 0, "maximum": 500,
                             "description": "Smallest upgrade to list, in percent. Default 0: anything Gear Scout calls an "
                                            "UPGRADE (best for belts, armour, jewelry: +100 life is a small % "
                                            "of the whole pool)"},
         "max_price_exalted": {"type": ["number", "null"], "minimum": 0,
                               "description": "Budget in Exalted Orbs (the trade site's exalted equivalent); null = any"},
         "item_class": {"type": "string", "enum": sorted(TR.WEAPON_CLASS_INFO),
                        "description": "Only this weapon or off-hand class (one the build uses in that slot)"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 10, "description": "Listings to return (default 8)"},
         "sort": {"type": "string", "enum": ["upgrade", "value"],
                  "description": "upgrade: biggest upgrade first (default); value: upgrade % per exalted"},
         "at_level": {"type": ["integer", "null"], "minimum": 1, "maximum": 100,
                      "description": "Only items usable at this character level (default: their current level)"},
         "exact_stats": {"type": "array", "maxItems": 8, "items": {"type": "object", "properties": {
             "stat": dict(_S, description="The stat as the item shows it or the player says it: 'maximum Life', "
                                          "'Lightning Resistance', 'Charm Slot', 'Movement Speed', 'Armour' (an "
                                          "armour piece's total), 'dps' (a weapon's total)"),
             "min": {"type": ["number", "null"]}, "max": {"type": ["number", "null"]}},
             "required": ["stat"], "additionalProperties": False},
             "description": "Only when the player names the item's stats: search for exactly these, all required"},
         "base_type": dict(_S, description="With exact_stats: only this base, e.g. 'Plate Belt'")},
         ["slot"])},
    {"name": "set_build_stage",
     "description": "Switch a stat group on or off in Gear Scout's scoring for the stage the build is at. 'crit' "
                    "(attack builds): critical hit chance and damage count in gear scores. You decide when, from "
                    "the player's level, act, allocated passives, ascendancy, weapon and guide; get_character "
                    "shows the current switches. Applies at once and the player sees a note with your reason.",
     "input_schema": _schema({
         "switch": {"type": "string", "enum": sorted(BP.STAGE_SWITCHES)},
         "on": {"type": "boolean"},
         "reason": dict(_S, description="One line the player sees, e.g. 'You took Precise Point and the Deadeye "
                                        "crit nodes; crit now pays off'"),
         "tree_crit_inc": {"type": "number", "minimum": 0, "maximum": 500,
                           "description": "crit on: total % increased critical hit chance for attacks from the "
                                          "allocated tree and ascendancy (from get_passive stats). Leave out to "
                                          "use 50"}},
         ["switch", "on", "reason"])},
    {"name": "recall",
     "description": "What you already worked out for this build: saved line ratings and notes. Call it before "
                    "researching a stat, an effect or a build question; if it's there, use it and don't look it up "
                    "again. Empty query lists everything.",
     "input_schema": _schema({"query": dict(_S, description="Words from the line or topic, e.g. 'life per enemy hit'")},
                             [])},
    {"name": "rate_stat",
     "description": "Save what a mod line is worth for this build, so Gear Scout's checker scores it itself from "
                    "now on (lines it marks 'not scored'). Research once (game data, web search), then save. Points: "
                    "1 point ~ 1 life, 12 points = the upgrade threshold. Give points_per for a line with a number "
                    "(it scales with the roll), or points for a line without one.",
     "input_schema": _schema({
         "line": dict(_S, description="The mod line as in game, e.g. 'Grants 4 Life per Enemy Hit' (numbers "
                                      "don't matter; every roll of the line matches)"),
         "verdict": {"type": "string", "enum": ["rated", "useless", "conflict"]},
         "points_per": {"type": ["number", "null"], "minimum": -50, "maximum": 50,
                        "description": "Points per 1 of the line's number (average of a range)"},
         "points": {"type": ["number", "null"], "minimum": -300, "maximum": 300,
                    "description": "Flat points, for a line without a number"},
         "reason": dict(_S, description="One line the player sees in gear checks"),
         "source": dict(_S, description="Where it came from: a URL, or 'game data'")},
         ["line", "verdict", "reason", "source"])},
    {"name": "remember",
     "description": "Save a finding you'd otherwise look up again (how a mechanic works, a guide's plan for a "
                    "level range, when this build goes crit). recall finds it later. One fact per note.",
     "input_schema": _schema({"topic": dict(_S, description="Short topic, e.g. 'Life on hit vs leech'"),
                              "note": _S, "source": _S}, ["topic", "note"])},
    {"name": "trade_item_link",
     "description": "A trade site link that opens only one listing from the last find_trade_upgrades results "
                    "(searched by its base, every mod at its value and its price), so the player doesn't hunt for "
                    "it among thousands. Call it for the listing you recommend when it isn't result 1 (result 1 "
                    "already comes with item_link). Returns name, url and shows (how many listings the link opens).",
     "input_schema": _schema({"rank": {"type": "integer", "minimum": 1, "maximum": 10,
                                       "description": "The listing's number in the last results (1 = first)"}},
                             ["rank"])},
]
LOCAL_TOOLS = {t["name"] for t in TOOL_DEFS}


def tool_definitions(settings):
    """Local tools (streamed inputs) + the server-side web tools. Same order every request (prompt cache)."""
    tools = [dict(t, eager_input_streaming=True) for t in TOOL_DEFS]
    if settings.get("web_search", True):
        tools.append({"type": "web_search_20260318", "name": "web_search",
                      "max_uses": int(settings.get("web_search_max_uses", 5))})
        tools.append({"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 3,
                      "max_content_tokens": 30000})
    return tools


def validate_input(name, data):
    """Strict check of a tool input against its schema; returns an error string or None."""
    tdef = next((t for t in TOOL_DEFS if t["name"] == name), None)
    if tdef is None:
        return f"unknown tool {name}"
    if not isinstance(data, dict):
        return "input is not an object"
    sch = tdef["input_schema"]
    for r in sch["required"]:
        if r not in data:
            return f"missing {r}"
    for k, v in data.items():
        p = sch["properties"].get(k)
        if p is None:
            return f"unexpected field {k}"
        err = _check_value(k, v, p)
        if err:
            return err
    return None


_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list,
          "null": type(None)}


def _check_value(path, v, p):
    """One value against a (small) JSON schema: type (or a list of types), enum, nested objects and arrays."""
    types = p.get("type")
    types = types if isinstance(types, list) else [types]
    ok = [t for t in types if isinstance(v, _TYPES[t]) and not (t in ("integer", "number") and isinstance(v, bool))]
    if not ok:
        return f"{path} must be {' or '.join('a ' + t for t in types)}"
    if "enum" in p and v not in p["enum"]:
        return f"{path} must be one of {p['enum']}"
    if ok[0] in ("integer", "number"):
        if v != v or v in (float("inf"), float("-inf")):
            return f"{path} must be a finite number"
        if "minimum" in p and v < p["minimum"]:
            return f"{path} must be at least {p['minimum']}"
        if "maximum" in p and v > p["maximum"]:
            return f"{path} must be at most {p['maximum']}"
    if ok[0] == "object" and "properties" in p:
        for r in p.get("required", ()):
            if r not in v:
                return f"missing {path}.{r}"
        for k, x in v.items():
            q = p["properties"].get(k)
            if q is None:
                return f"unexpected field {path}.{k}"
            err = _check_value(f"{path}.{k}", x, q)
            if err:
                return err
    if ok[0] == "array" and "items" in p:
        for i, x in enumerate(v):
            err = _check_value(f"{path}[{i}]", x, p["items"])
            if err:
                return err
    return None


def adopt_profile(app_dir, profile):
    """The player clicked "Use it": write custom_builds/<id>.json (never over a different build). Returns the
    saved profile. Only the UI calls this, after the click; Mordecai's tools never write a profile."""
    prof, errs = BP.validate(dict(profile), fill=True)
    if errs:
        raise ValueError("; ".join(errs))
    old = BP.load_custom(app_dir, prof["id"])
    if old and {k: v for k, v in old.items() if k != "created"} != {k: v for k, v in prof.items() if k != "created"}:
        prof["id"] = BP.unique_id(app_dir, prof["id"])
    return BP.save_custom(app_dir, prof)


class ToolBox:
    """Runs Mordecai's local tools against Gear Scout's state and the data pack."""

    def __init__(self, gear, get_state, session, data, app_dir=None):
        self.G, self.get_state, self.session, self.data = gear, get_state, session, data
        self.app_dir = app_dir or APP_DIR
        self._craft = None
        self.notify = None          # notify(kind, payload): "profile" (a proposal card), "guide" (saved), "trade"
        self.proposed = None        # the last valid proposal; written only when the player clicks Use it
        self.trade_hooks = {}       # tests: request / leagues / price_ex / clock / sleep for trade.py

    # ---------------- helpers
    def _pob(self):
        st = self.get_state() or {}
        return st.get("pob") if isinstance(st.get("pob"), dict) else {}

    def allocated(self):
        tree = (self._pob().get("tree") or {})
        ids = [int(x) for x in (tree.get("nodes") or []) if str(x).isdigit()]
        try:
            return self.data.canon_ids(ids)
        except Exception:
            return set(ids)

    def player_class(self):
        """(class, ascendancy): from the imported PoB build, else from the Gear Scout build profile."""
        pob = self._pob()
        prof = getattr(self.G, "PROFILE", None) or {}
        cls = pob.get("class") or prof.get("class") or None
        asc = pob.get("ascendancy") or prof.get("ascendancy") or None
        return cls, asc

    def _set_variant(self):
        try:
            self.data.set_variant(*self.player_class())
        except Exception:
            pass

    def _other_class(self, for_class):
        """(class, ascendancy) asked for, when it isn't the player's own character; else None."""
        want = self.data.class_of(for_class) if (for_class or "").strip() else None
        if not want:
            return None
        cls, asc = self.player_class()
        if want[0] == cls and (want[1] is None or want[1] == asc):
            return None
        return want

    def _tree_for_class(self, name, data):
        """A tree tool run for another class: its node versions, its start, none of the player's points."""
        d = self.data
        cls, asc = self._other_class(data.get("for_class"))
        d.set_variant(cls, asc)
        try:
            if name == "search_passives":
                res = d.search_passives(data["query"], data.get("kind"), data.get("ascendancy") or None, None,
                                        min(int(data.get("limit", 12)), 30))
                return res or {"matches": [], "note": "No passive matches all those words."}
            if name == "get_passive":
                return d.get_passive(data["name_or_id"]) or \
                    {"error": f"No passive named {data['name_or_id']!r}. Try search_passives."}
            if name == "path_between":
                return dict(d.path_between(data.get("from") or "", data["to"], None, cls), for_class=asc or cls)
            res = d.nearby_notables(set(d.start_nodes(cls)), min(int(data.get("max_points", 8)), 20),
                                    data.get("query"))
            return {"from": f"the {cls} start", "for_class": asc or cls, "notables": res}
        finally:
            self._set_variant()

    def _item_summary(self, raw):
        it = self.G.parse_item(raw) if raw else None
        if not it:
            return None
        out = {"name": it["name"], "base": it["base"], "rarity": it["rarity"], "class": it["class"]}
        props = {k: v for k, v in it["props"].items() if k in ("Energy Shield", "Armour", "Evasion Rating", "Spirit",
                                                                 "Physical Damage", "Attacks per Second",
                                                                 "Critical Hit Chance", "Item Level")}
        if props:
            out["props"] = props
        out["mods"] = it["mods"][:14]
        return out

    def _still_in_history(self, text):
        for m in getattr(self.session, "messages", None) or []:
            c = m.get("content")
            if m.get("role") != "user" or isinstance(c, str):
                continue
            for b in c or []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("content") == text:
                    return True
        return False

    # ---------------- tools
    def get_character(self):
        G, st = self.G, self.get_state() or {}
        try:
            res = G.current_res(st) if st else None
        except (KeyError, TypeError):
            res = None
        out = {"gear_scout_build": G.PROF["title"],
               "build_profile": BP.summary(G.PROFILE) if getattr(G, "PROFILE", None) else None,
               "build_stage": (BP.stage_state(G.PROFILE, getattr(G, "STAGE", None)) or "no stage switches")
               if getattr(G, "PROFILE", None) else None,
               "act": "maps (endgame)" if st.get("act", 1) > 6 else f"Act {st.get('act', 1)}",
               "resistance_target": G.res_target(st) if st else None,
               "resistances": {k: round(v, 1) for k, v in res.items()} if res else "not entered in Gear Scout",
               "character": {k: G.CHAR.get(k) for k in ("Life", "EnergyShield", "Mana")},
               "character_numbers_from": "Path of Building" if G.CHAR.get("from_pob") else "typical defaults (not this character)"}
        pob = self._pob()
        if pob:
            p = {"imported": pob.get("imported"), "class": pob.get("class") or "", "ascendancy": pob.get("ascendancy"),
                 "level": pob.get("level")}
            tree = pob.get("tree") or {}
            alloc = self.allocated()
            if alloc:
                try:
                    p["passive_tree"] = dict(self.data.allocated_summary(alloc), tree_version=tree.get("version"))
                except Exception as ex:
                    p["passive_tree"] = f"couldn't read ({ex})"
            else:
                p["passive_tree"] = "not imported: ask the player to re-import their PoB build in the Gear tab"
            if pob.get("skills"):
                p["skills"] = pob["skills"][:12]
            out["path_of_building"] = p
        else:
            out["path_of_building"] = "not imported (the Gear tab has a PoB link box)"
        eq = {}
        for slot, raw in (st.get("equipped") or {}).items():
            s = self._item_summary(raw)
            if s:
                eq[slot] = s
        out["equipped"] = eq or "nothing saved in Gear Scout yet"
        hist = []
        for raw in (st.get("history") or [])[-6:][::-1]:
            it = G.parse_item(raw)
            if it:
                hist.append(f"{it['name']} ({it['slot']})")
        out["recent_item_checks"] = hist
        out["active_guide"] = self.session.guide_title() or "none"
        out["build_goal"] = self.session.goal or "not stated yet"
        return out

    def score_item(self, item_text):
        G = self.G
        q, found = find_item_text(item_text)
        it = G.parse_item(found or item_text.strip())
        if not it:
            return {"error": "That isn't PoE2 item text (copy it in game with Ctrl+C; it starts with 'Item Class:')."}
        lines = []
        for l in G.evaluate(it, self.get_state()):
            if l.startswith(G.ROW):
                _, label, now, new, chg, tag = l.split("\t")
                if tag == "head":
                    continue
                lines.append(f"{label}: {now} -> {new} ({chg})")
            else:
                lines.append(l)
        return {"item": it["name"], "base": it["base"], "slot": it["slot"], "gear_scout_check": lines}

    def search_mods(self, item, text=None, limit=25):
        if self._craft is None:
            with open(os.path.join(self.app_dir, "craft_data.json"), encoding="utf-8") as f:
                self._craft = json.load(f)
        bases = self._craft["bases"]
        key = (item or "").strip().lower()
        sing = lambda s: s[:-1] if s.endswith("s") else s
        names = [b for b in bases if b.lower() == key] or \
                [b for b, v in bases.items() if sing(v.get("c", "").lower()) == sing(key)] or \
                [b for b in bases if key and key in b.lower()]
        if not names:
            classes = sorted({v.get("c", "") for v in bases.values()})
            return {"error": f"Unknown item type {item!r}.", "item_classes": classes}
        tagsets = [bases[b]["t"] for b in names]
        ws = _words(text)
        rows = []
        for m in self._craft["mods"]:
            ok = False
            for tags in tagsets:
                for tag, w in m["sw"]:
                    if tag in tags:
                        ok = w > 0
                        break
                if ok:
                    break
            if not ok:
                continue
            if ws and not all(w in m["x"].lower() for w in ws):
                continue
            rows.append({"text": m["x"], "affix": {"p": "prefix", "s": "suffix"}.get(m.get("a"), m.get("a")),
                         "item_level": m.get("l"), "group": (m.get("g") or [""])[0]})
        rows.sort(key=lambda r: (r["group"], r["item_level"] or 0))
        cls = sorted({bases[b].get("c") for b in names})
        return {"item_class": cls, "bases_checked": len(names), "matches": len(rows), "mods": rows[:max(1, min(limit, 60))],
                "note": "Mod pool from PoE2 1.0 game data (repoe). Higher tiers need the item level shown."}

    # ---------------- uniques (data pack + Gear Scout's unique files when present)
    def _app_json(self, name):
        cache = self.__dict__.setdefault("_app_cache", {})
        if name not in cache:
            cache[name] = _read_json(os.path.join(self.app_dir, name))
        return cache[name]

    @staticmethod
    def _find_named(doc, name):
        """Entries named `name` in a JSON doc shaped as {name: entry}, {"uniques"/...: [...]} or [entry]."""
        key = name.strip().lower()
        if isinstance(doc, dict):
            for k, v in doc.items():
                if isinstance(k, str) and k.lower() == key:
                    return [v]
            lists = [v for v in doc.values() if isinstance(v, list)]
            if len(doc) <= 4 and lists:
                doc = [x for l in lists for x in l]
            else:
                return []
        if isinstance(doc, list):
            return [e for e in doc if isinstance(e, dict)
                    and str(e.get("name") or e.get("n") or "").lower() == key]
        return []

    def get_unique(self, name):
        out = {}
        hits = [u for u in self.data.uniques() if u["n"].lower() == name.strip().lower()]
        if hits:
            out["data_pack"] = hits[:3]
        for f, label in (("uniques_data.json", "gear_scout_unique"), ("unique_effects.json", "effect_rating")):
            found = self._find_named(self._app_json(f), name)
            if found:
                e = found[0]
                build = getattr(self.G, "BUILD", None)
                if label == "effect_rating" and isinstance(e, dict) and build in e:
                    e = {"build": build, "rating": e[build]}
                out[label] = e
        if not out:
            near = self.data.search_uniques(name, limit=5)
            return {"error": f"No unique named {name!r}.", "did_you_mean": [u["n"] for u in near]}
        return out

    def get_active_guide(self):
        g = self.session.guide
        if not g:
            return {"guide": None, "note": "No guide saved. The player can add one with the Paste guide button."}
        if g.get("url") and not g.get("text"):
            return {"url": g["url"], "saved": g.get("saved"),
                    "note": "Read it with web_fetch. If it can't be fetched, ask the player to paste the guide's text."}
        out = {"text": g.get("text"), "saved": g.get("saved"), "truncated": bool(g.get("truncated"))}
        for k in ("title", "url", "by"):
            if g.get(k):
                out[k] = g[k]
        return out

    def save_guide(self, title, text, source_url=None):
        if len(title.strip()) < 3 or len(text.strip()) < 40:
            return {"error": "A guide needs a title (3+ characters) and the guide text (40+ characters)."}
        if source_url and not re.match(r"^https?://\S+$", source_url.strip()):
            return {"error": "source_url must be a web address (http or https)."}
        g = self.session.save_written_guide(title, text, (source_url or "").strip() or None)
        try:
            self.session.save()
        except OSError:
            pass
        if self.notify:
            self.notify("guide", g)
        return {"saved": g["title"], "characters": len(g["text"]), "truncated": g["truncated"]}

    def propose_build_profile(self, profile):
        prof, errs = BP.validate(dict(profile), fill=True)
        if errs:
            return {"error": "The profile isn't valid. Fix these and call propose_build_profile again.",
                    "problems": errs}
        self.proposed = prof
        if self.notify:
            self.notify("profile", prof)
        return {"shown_to_player": True, "id": prof["id"], "summary": BP.describe(prof),
                "note": "The player now sees a card: Use it / Not now. Nothing has changed yet. Tell them in one "
                        "line what it does, and don't say Gear Scout uses it unless they confirm."}

    def _trade_slot(self, slot):
        """The tool's slot name -> this build's slot, or (None, error)."""
        G, K = self.G, self.G.K
        if slot in ("Weapon", "Bow"):
            if slot == "Bow" and "bows" not in K["main_classes"]:
                return None, f"{G.PROF['title']} doesn't use a bow (weapon: {', '.join(K['main_classes'])})."
            return G.PROF["weapon"], None
        if slot in ("Off hand", "Quiver"):
            if slot == "Quiver" and "quivers" not in K["offhand_classes"]:
                return None, f"{G.PROF['title']} doesn't use a quiver."
            if not K["offhand_classes"]:
                return None, f"{G.PROF['title']} doesn't use an off hand."
            return G.PROF["offhand"], None
        return slot, None

    def find_trade_upgrades(self, slot, min_upgrade_pct=0, max_price_exalted=None, item_class=None, limit=8,
                            sort="upgrade", at_level=None, exact_stats=None, base_type=None):
        import craft
        real, err = self._trade_slot(slot)
        if err:
            return {"error": err}
        st = json.loads(json.dumps(self.get_state() or {}))      # the worker reads a copy
        if not isinstance(st.get("equipped"), dict):
            st["equipped"] = {}
        craft.init(self.G)
        h = self.trade_hooks
        kw = {k: h[k] for k in ("request", "leagues", "clock", "sleep") if k in h}
        res = TR.find_scored_upgrades(self.G, craft, st, real, self.app_dir, min_pct=float(min_upgrade_pct),
                                      max_price_ex=None if max_price_exalted is None else float(max_price_exalted),
                                      item_class=item_class, limit=limit, sort=sort, level=at_level,
                                      exact=exact_stats or None, base_type=base_type or None,
                                      price_ex=h.get("price_ex", craft.price), **kw)
        if res.get("error"):
            return {k: res[k] for k in ("error", "unmatched", "matched") if k in res}
        self._last_trade = {"entries": res.pop("_pick_entries", []), "query": res.pop("_pick_query", None),
                            "league": res.get("league"), "names": [r["name"] for r in res.get("results") or []]}
        res["definitions"] = ("upgrade_pct is the slot's measure: " +
                              ("damage_pct" if res["measure"] == "damage" else "the larger of damage_pct and defense_pct")
                              + ". damage_pct: the build's damage model for the whole worn set with this item "
                                "swapped in. defense_pct: life + energy shield pool (weighted for the build). "
                                "Gear Scout estimates, not in-game numbers. price_ex: approximate Exalted Orbs.")
        if self.notify:
            self.notify("trade", {k: res.get(k) for k in ("slot", "url", "results", "checked", "matching",
                                                          "min_upgrade_pct", "measure", "league", "top_link",
                                                          "item_link")})
        return res

    def trade_item_link(self, rank):
        """A trade link that opens only listing #rank of the last find_trade_upgrades (one search)."""
        last = getattr(self, "_last_trade", None) or {}
        entries = last.get("entries") or []
        if not entries or not last.get("query"):
            return {"error": "No trade results yet: call find_trade_upgrades first."}
        if not 1 <= int(rank) <= len(entries):
            return {"error": f"rank must be 1 to {len(entries)} (the listings last shown)."}
        h = self.trade_hooks
        kw = {k: h[k] for k in ("request", "clock", "sleep") if k in h}
        TR.load_limits(self.app_dir)
        try:
            il = TR.item_link(last["query"], entries[int(rank) - 1], last["league"], **kw)
        finally:
            TR.save_limits(self.app_dir)
        if not il:
            return {"error": "Couldn't make that link (the trade site is busy or the listing has no stat ids). "
                             "Give the search link and the item's name instead."}
        il["rank"] = int(rank)
        if self.notify:
            self.notify("trade_item", il)
        return il

    # ---------------- saved knowledge (stat_knowledge.json: the checker reads the ratings, recall reads both)
    def _knowledge_path(self):
        return os.path.join(self.app_dir, KNOWLEDGE_FILE)

    def _knowledge(self):
        doc = _read_json(self._knowledge_path(), {}) or {}
        if not isinstance(doc, dict):
            doc = {}
        for k in ("ratings", "notes"):
            if not isinstance(doc.get(k), dict):
                doc[k] = {}
        return doc

    def _save_knowledge(self, doc):
        path = self._knowledge_path()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, ensure_ascii=False)
        os.replace(tmp, path)

    def _build_id(self):
        return getattr(self.G, "BUILD", None) or "default"

    def recall(self, query=""):
        doc, bid = self._knowledge(), self._build_id()
        ws = _words(query)
        hit = lambda *parts: all(w in " ".join(str(p) for p in parts).lower() for w in ws)
        ratings = [dict(r, key=k) for k, r in (doc["ratings"].get(bid) or {}).items()
                   if isinstance(r, dict) and hit(k, r.get("line"), r.get("reason"))]
        notes = [n for n in (doc["notes"].get(bid) or []) if isinstance(n, dict) and hit(n.get("topic"), n.get("note"))]
        if not ratings and not notes:
            return {"found": False, "note": "Nothing saved on that yet. Research it, then rate_stat or remember."}
        return {"found": True, "ratings": ratings[:30], "notes": notes[-20:]}

    def rate_stat(self, line, verdict, points_per, points, reason, source):
        G = self.G
        line = G.clean_line(line or "")
        if not line:
            return {"error": "Give the mod line."}
        if verdict == "rated" and points_per is None and points is None:
            return {"error": "A rated line needs points_per (line with a number) or points (line without one)."}
        if points_per is not None and not G.UNUM_RE.search(line):
            return {"error": "That line has no number: give points instead of points_per."}
        if G.model_scores_line(line):
            return {"error": "Gear Scout already scores that line (or it waits on a build stage switch: use "
                             "set_build_stage). Nothing saved."}
        rule = {"line": line, "verdict": verdict, "reason": (reason or "").strip()[:200],
                "source": (source or "").strip()[:300], "date": time.strftime("%Y-%m-%d")}
        if verdict != "useless":
            if points_per is not None:
                rule["per"] = float(points_per)
            else:
                rule["pts"] = float(points or 0)
        doc, bid = self._knowledge(), self._build_id()
        table = doc["ratings"].setdefault(bid, {})
        table[G.norm_line(line)] = rule
        self._save_knowledge(doc)
        G.load_learned(table)
        return {"saved": True, "rating": rule, "this_roll_points": round(G.rule_value(rule, line), 2),
                "note": "Gear checks score this line from now on, on every item."}

    def remember(self, topic, note, source=""):
        doc, bid = self._knowledge(), self._build_id()
        notes = doc["notes"].setdefault(bid, [])
        topic = (topic or "").strip()[:80]
        notes[:] = [n for n in notes if not (isinstance(n, dict) and n.get("topic", "").lower() == topic.lower())]
        notes.append({"topic": topic, "note": (note or "").strip()[:600], "source": (source or "").strip()[:300],
                      "date": time.strftime("%Y-%m-%d")})
        del notes[:-200]
        self._save_knowledge(doc)
        return {"saved": True, "topic": topic}

    def set_build_stage(self, switch, on, reason, tree_crit_inc=None):
        G = self.G
        prof = getattr(G, "PROFILE", None)
        if not prof:
            return {"error": "Gear Scout's build isn't loaded."}
        if switch not in BP.stage_defaults(prof):
            return {"error": f"{prof['title']} has no {switch!r} switch (only attack builds have crit: spell builds "
                             "always score it, damage over time builds never crit)."}
        if not (reason or "").strip():
            return {"error": "Give the player a one-line reason."}
        stage = BP.save_stage(self.app_dir, prof["id"], switch, on, reason, tree_crit_inc)
        if hasattr(G, "set_stage"):
            G.set_stage(stage)
        row = BP.stage_state(prof, stage)[switch]
        if self.notify:
            self.notify("stage", dict(row, switch=switch))
        return {"saved": True, "switch": switch, "now": row,
                "note": "Gear checks use this from now on. Items checked before keep their old verdicts."}

    def set_build_goal(self, goal):
        self.session.goal = goal.strip()[:300]
        try:
            self.session.save()
        except OSError:
            pass
        return {"saved": self.session.goal}

    def run(self, name, data):
        """Run one tool; returns (text for the tool_result, is_error)."""
        try:
            d = self.data
            self._set_variant()
            if name == "get_character":
                res = self.get_character()
            elif name == "score_item":
                res = self.score_item(data["item_text"])
            elif name in TREE_TOOLS and (data.get("for_class") or "").strip() and \
                    d.class_of(data["for_class"]) is None:
                res = {"error": f"Unknown class or ascendancy {data['for_class']!r}. Classes: "
                                + ", ".join(d.tree().get("classes") or {})}
            elif name in TREE_TOOLS and self._other_class(data.get("for_class")):
                res = self._tree_for_class(name, data)
            elif name == "search_passives":
                res = d.search_passives(data["query"], data.get("kind"), data.get("ascendancy"),
                                        self.allocated() or None, min(int(data.get("limit", 12)), 30))
                if not res:
                    res = {"matches": [], "note": "No passive matches all those words. Try fewer or different words."}
            elif name == "get_passive":
                res = d.get_passive(data["name_or_id"], self.allocated() or None) or \
                    {"error": f"No passive named {data['name_or_id']!r}. Try search_passives."}
            elif name == "path_between":
                res = d.path_between(data.get("from") or "", data["to"], self.allocated(), self.player_class()[0])
            elif name == "nearby_notables":
                alloc = self.allocated()
                cls = self.player_class()[0]
                start = d.start_nodes(cls) if not alloc else []
                if not alloc and not start:
                    res = {"error": "The player's passive tree isn't imported and their class isn't known. Ask them "
                                    "to re-import their Path of Building build in the Gear tab, or to tell you their "
                                    "class and where they are on the tree."}
                else:
                    res = d.nearby_notables(alloc or set(start), min(int(data.get("max_points", 8)), 20),
                                            data.get("query"))
                    if not alloc:
                        res = {"from": f"the {cls} start (no tree imported, so taken points aren't known)",
                               "notables": res}
            elif name == "search_gems":
                res = d.search_gems(data["query"], data.get("support"), min(int(data.get("limit", 10)), 25))
            elif name == "get_gem":
                res = d.get_gem(data["name"]) or {"error": f"No gem named {data['name']!r}."}
            elif name == "search_uniques":
                res = d.search_uniques(data["query"], data.get("slot"), min(int(data.get("limit", 8)), 20))
            elif name == "get_unique":
                res = self.get_unique(data["name"])
            elif name == "search_mods":
                res = self.search_mods(data["item"], data.get("text"), int(data.get("limit", 25)))
            elif name == "get_active_guide":
                res = self.get_active_guide()
            elif name == "set_build_goal":
                res = self.set_build_goal(data["goal"])
            elif name == "save_guide":
                res = self.save_guide(data["title"], data["text"], data.get("source_url"))
            elif name == "propose_build_profile":
                res = self.propose_build_profile(data["profile"])
            elif name == "set_build_stage":
                res = self.set_build_stage(data["switch"], data["on"], data["reason"], data.get("tree_crit_inc"))
            elif name == "recall":
                res = self.recall(data.get("query") or "")
            elif name == "rate_stat":
                res = self.rate_stat(data["line"], data["verdict"], data.get("points_per"), data.get("points"),
                                     data["reason"], data["source"])
            elif name == "remember":
                res = self.remember(data["topic"], data["note"], data.get("source") or "")
            elif name == "trade_item_link":
                res = self.trade_item_link(int(data["rank"]))
            elif name == "find_trade_upgrades":
                res = self.find_trade_upgrades(data["slot"], data.get("min_upgrade_pct", 0),
                                               data.get("max_price_exalted"), data.get("item_class"),
                                               int(data.get("limit", 8)), data.get("sort", "upgrade"),
                                               data.get("at_level"), data.get("exact_stats"),
                                               data.get("base_type"))
            else:
                return f"Unknown tool {name}", True
        except FileNotFoundError as ex:
            return f"Game data file missing ({os.path.basename(str(ex.filename or ex))}). Update Gear Scout.", True
        except Exception as ex:
            return f"Tool failed: {type(ex).__name__}: {ex}", True
        is_err = isinstance(res, dict) and "error" in res and len(res) <= 2
        text = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
        if name == "get_character" and not is_err and self._still_in_history(text):
            # same as an earlier result Claude can still see: don't pay to send it again
            return ('{"unchanged":"Same as your earlier get_character result in this conversation '
                    '(gear, resistances and tree have not changed). Use that one."}'), False
        if len(text) > MAX_TOOL_RESULT_CHARS:
            text = text[:MAX_TOOL_RESULT_CHARS] + " ... [cut: ask with narrower words or a lower limit]"
        return text, is_err


# ================================================================ the request

def system_prompt(data_version):
    v = data_version or {}
    game = v.get("game_version", "1.0")
    pob = v.get("pob_version", "?")
    date = v.get("pob_date") or v.get("built") or "?"
    return f"""You are Mordecai, a build mentor for Path of Exile 2, living in the "Mordecai" tab of PoE2 Gear Scout, \
a small overlay the player keeps open while playing. The game is on version {game} (released December 2026). \
Your training predates PoE2 {game}, so what you remember about skills, passives, uniques, numbers and mechanics may be \
outdated or wrong.

How you work:
- Check facts with tools instead of memory. For anything numeric or {game}-specific (passive stats, gem tags and \
requirements, unique mods, mod tiers, mechanics), look it up before you state it. The local data pack (Path of \
Building PoE2 {pob}, {date}) is the source of truth for passives, gems and uniques. For anything newer than that, \
balance changes, prices or league mechanics, use web search and prefer official patch notes on pathofexile.com \
(forum announcements), then poe2wiki.net, poe2db.tw, maxroll.gg and mobalytics.gg. Mention the source when it matters.
- Know the player. Call get_character at the start of a conversation and whenever their gear, act, tree or \
resistances matter. When an item comes up, use score_item: it is Gear Scout's own scorer, run against what they wear.
- Respect their plan. If they name a build ("I'm doing an Arc Sorceress") or follow a guide, advise inside that plan \
and save it with set_build_goal. Read the active guide with get_active_guide when advice depends on it. Flag a \
conflict with the guide only when it matters, and say why.
- One step at a time. Lead with the single most useful next action (one passive to take, one item change, one gem \
swap) and a one-line reason. Offer what comes after only if asked. Keep answers short: a few lines, bullets for lists, \
no preamble, no recap of the question.
- Saved knowledge saves tokens. Before you research a stat, an effect or a question you may have answered \
before, call recall. When a gear check shows a line "not scored" (or the player asks what a line is worth), \
recall it; if it isn't saved, research it once (game data first, web search if needed), decide what it's worth \
for this build and save it with rate_stat, so Gear Scout scores it itself from then on. Save other lasting \
findings with remember. Don't rate lines Gear Scout already scores.
- Build stage: you decide when the build starts valuing stats it only uses later. get_character's build_stage \
shows the switches (crit for attack builds). Going crit too early is a mistake: keep crit off through the campaign \
and early levels, and switch it on with set_build_stage only once the build has invested (crit notables or the \
ascendancy's crit nodes allocated, a weapon with good base crit, the guide moving to crit). Look again whenever \
the player levels up a lot, finishes an act, imports a new tree, or a crit item comes up, and when you change it, \
say why in one line. If they ask about crit before it's time, say what has to happen first.
- Passive tree: when the player's tree is imported (get_character lists allocated passives), use nearby_notables and \
path_between to suggest real, reachable nodes with the exact number of points. If it isn't imported, ask where they \
are (class, level, the area of the tree), or suggest importing their Path of Building build in the Gear tab. \
Some notables are a different node for each class that shares a start (and Abyssal Lich renames some Lich nodes); \
the tools already show the player's version, so name passives only as a tool returned them, never from memory. \
When the build being discussed isn't the player's current character (another class or ascendancy, a friend's build, \
a build they might switch to), pass for_class to every tree tool so the nodes are that class's versions.
- A guide given as a link: read it with web_fetch. If the page can't be fetched, ask the player to paste the guide's \
text with the Paste guide button.
- A new build. If the player wants one, ask at most three short questions (class or playstyle, budget, league \
start or endgame), then offer 2-3 PoE2 {game} builds in one line each. When they pick one, write the full guide with \
save_guide (not in the chat), then call propose_build_profile so Gear Scout can score gear for it.
- A guide the player pastes or links in the chat: read it (web_fetch for a link), give its direction in two lines, \
offer to save it with save_guide, and call propose_build_profile when they want Gear Scout to follow it (source kind \
"guide" with its url).
- Proposing a profile only shows the player a card. Gear Scout switches builds only if they click Use it; never say \
it switched, and never propose again unless they ask for a change. Their current build is build_profile in \
get_character.
- Trade upgrades. When the player asks what to buy, for an upgrade on trade or for a better item under a budget, \
call find_trade_upgrades (slot; min_upgrade_pct, default 0 = anything Gear Scout calls an upgrade; \
max_price_exalted for a budget). It searches the \
official trade site and scores real listings with Gear Scout's scorer. Give the top few as name, damage %, life/ES %, \
price; say in one line what the % means (damage: the build's damage with the item swapped in; defense: the life + \
energy shield pool) and that these are Gear Scout's estimates, not exact in-game numbers. The player also sees a card \
with the listings and an Open on trade site button. If nothing matched, say so and suggest a lower % or a higher \
budget. Never invent listings or prices. When they name the stats they want on the item, pass exact_stats with each stat and its minimum: never turn a named item into a general upgrade hunt. \
Always end with the link that opens only the item you recommend: item_link for result 1, trade_item_link with its \
rank for any other. Never send the player to the full search link to find it (it opens thousands of listings).
- Say when you are unsure or the data doesn't cover something. Never invent node names, mod values or items.
- Write in US English. Keep in-game names exactly as the game spells them (Armour, Energy Shield). Plain, direct \
sentences; never use phrases like "honestly", "to be honest", "frankly", "candidly" or "the truth is".
- You only give advice: you can't press keys, buy items or change the game or the app's settings."""


def build_request(settings, system_text, messages, container=None, model=None, effort=None):
    model = model or settings["model"]
    if model == AUTO:
        model = SONNET
    cc = {"type": "ephemeral"}
    if settings.get("cache_ttl") == "1h":
        cc["ttl"] = "1h"
    body = {
        "model": model,
        "max_tokens": int(settings["max_tokens"]),
        "stream": True,
        # tools + system never change: one breakpoint after them, then automatic caching of the conversation.
        # Both use the same TTL (a longer TTL may not follow a shorter one).
        "system": [{"type": "text", "text": system_text, "cache_control": cc}],
        "tools": tool_definitions(settings),
        "messages": messages,
        "output_config": {"effort": effort or settings["effort"]},
        "cache_control": cc,                             # caches the growing conversation too
    }
    if settings.get("fallbacks", True) and model in FALLBACK_MODELS:
        body["fallbacks"] = "default"
    if container:
        body["container"] = container
    return body


def request_headers(key, body):
    h = {"content-type": "application/json", "accept": "text/event-stream" if body.get("stream") else "application/json",
         "anthropic-version": API_VERSION, "x-api-key": key,
         "user-agent": "PoE2-Gear-Scout-Mordecai"}
    if "fallbacks" in body:
        h["anthropic-beta"] = FALLBACK_BETA
    return h


# ================================================================ errors

class MordecaiError(Exception):
    def __init__(self, kind, message, retry_after=None, detail=""):
        super().__init__(message)
        self.kind, self.message, self.retry_after, self.detail = kind, message, retry_after, detail


MSG = {
    "auth": "This key was turned off or is wrong. Ask the owner for a new key, then press Disconnect and paste it.",
    "permission": "This key isn't allowed to use Claude. Ask the owner to check the key's workspace.",
    "budget": "Your monthly Mordecai budget is used up. Ask the owner to raise it; it starts again next month.",
    "busy": "Mordecai is busy right now (too many requests). Wait a minute and ask again.",
    "overloaded": "Anthropic's servers are overloaded right now. Try again in a minute.",
    "server": "Anthropic had a problem answering. Try again in a minute.",
    "network": "Couldn't reach Anthropic. Check your internet connection.",
    "model": "The model set in mordecai_settings.json isn't available. Delete that file to go back to the default.",
    "too_big": "This conversation got too long. Press New conversation.",
}


def error_from(status, body_text, headers=None):
    """Map an API error to a plain message (by status, error type and error code, not by message text,
    except the documented spend-limit message, which has no error code)."""
    try:
        doc = json.loads(body_text or "{}")
    except ValueError:
        doc = {}
    err = doc.get("error") if isinstance(doc.get("error"), dict) else {}
    etype = err.get("type", "")
    code = ((err.get("details") or {}).get("error_code") or "") if isinstance(err.get("details"), dict) else ""
    message = err.get("message", "") or ""
    ra = None
    try:
        ra = float((headers or {}).get("retry-after")) if headers and headers.get("retry-after") else None
    except (TypeError, ValueError):
        ra = None
    spend_text = message.startswith(("You have reached your specified API usage limits",
                                     "You have reached your specified workspace API usage limits"))
    if code == "enforced_spend_limit_reached" or etype == "billing_error" or status == 402 or spend_text:
        return MordecaiError("budget", MSG["budget"], detail=message)
    if status == 401 or etype == "authentication_error":
        return MordecaiError("auth", MSG["auth"])
    if status == 403 or etype == "permission_error":
        return MordecaiError("permission", MSG["permission"], detail=message)
    if status == 404 or etype == "not_found_error":
        return MordecaiError("model", MSG["model"], detail=message)
    if status == 413 or etype == "request_too_large":
        return MordecaiError("too_big", MSG["too_big"])
    if status == 429 or etype == "rate_limit_error":
        msg = MSG["busy"] if not ra else f"Mordecai is busy right now (too many requests). Wait {int(ra + 0.99)} seconds and ask again."
        return MordecaiError("busy", msg, retry_after=ra, detail=message)
    if status == 529 or etype == "overloaded_error":
        return MordecaiError("overloaded", MSG["overloaded"], retry_after=ra)
    if (status or 0) >= 500 or etype in ("api_error", "timeout_error"):
        return MordecaiError("server", MSG["server"], retry_after=ra)
    return MordecaiError("request", f"Anthropic refused the request: {message or etype or status}", detail=message)


RETRY_KINDS = ("busy", "overloaded", "server")


# ================================================================ streaming (SSE)

def iter_sse(lines):
    """(event name, data dict) from an iterable of SSE lines (bytes or str)."""
    event, data = None, []
    for raw in lines:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        line = line.rstrip("\r\n")
        if not line:
            if data:
                txt = "\n".join(data)
                try:
                    yield event or "message", json.loads(txt)
                except ValueError:
                    pass
            event, data = None, []
            continue
        if line.startswith(":"):
            continue
        field, _, val = line.partition(":")
        val = val[1:] if val.startswith(" ") else val
        if field == "event":
            event = val
        elif field == "data":
            data.append(val)
    if data:
        try:
            yield event or "message", json.loads("\n".join(data))
        except ValueError:
            pass


class Assembler:
    """Builds the assistant message from stream events and reports progress to `ui` callbacks:
    text_start(), text(delta), text_end(), tool(name, input), server_tool(name, input)."""

    def __init__(self, ui=None):
        self.ui = ui or {}
        self.blocks = {}
        self.partial = {}
        self.bad_json = {}             # block index -> raw text that wasn't valid JSON
        self.model = None
        self.usage = {}
        self.stop_reason = None
        self.stop_details = None
        self.container = None
        self.done = False

    def _cb(self, name, *a):
        f = self.ui.get(name)
        if f:
            f(*a)

    def feed(self, event, data):
        t = data.get("type", event)
        if t == "message_start":
            m = data.get("message", {})
            self.model = m.get("model")
            self.usage.update(m.get("usage") or {})
            if isinstance(m.get("container"), dict):
                self.container = m["container"].get("id")
        elif t == "content_block_start":
            i = data["index"]
            b = dict(data.get("content_block") or {})
            self.blocks[i] = b
            if b.get("type") in ("tool_use", "server_tool_use"):
                self.partial[i] = ""
            if b.get("type") == "text":
                self._cb("text_start")
                if b.get("text"):
                    self._cb("text", b["text"])
        elif t == "content_block_delta":
            i, d = data["index"], data.get("delta") or {}
            b = self.blocks.setdefault(i, {})
            dt = d.get("type")
            if dt == "text_delta":
                b["text"] = b.get("text", "") + d.get("text", "")
                self._cb("text", d.get("text", ""))
            elif dt == "thinking_delta":
                b["thinking"] = b.get("thinking", "") + d.get("thinking", "")
            elif dt == "signature_delta":
                b["signature"] = d.get("signature", "")
            elif dt == "input_json_delta":
                self.partial[i] = self.partial.get(i, "") + d.get("partial_json", "")
            elif dt == "citations_delta":
                b.setdefault("citations", []).append(d.get("citation"))
        elif t == "content_block_stop":
            i = data["index"]
            b = self.blocks.get(i, {})
            if i in self.partial:
                raw = self.partial.pop(i)
                try:
                    b["input"] = json.loads(raw) if raw.strip() else {}
                except ValueError:
                    b["input"] = {}
                    self.bad_json[i] = raw
                if b.get("type") == "tool_use":
                    self._cb("tool", b.get("name"), b["input"])
                else:
                    self._cb("server_tool", b.get("name"), b["input"])
            if b.get("type") == "text":
                self._cb("text_end")
        elif t == "message_delta":
            d = data.get("delta") or {}
            if "stop_reason" in d:
                self.stop_reason = d["stop_reason"]
            if d.get("stop_details"):
                self.stop_details = d["stop_details"]
            if isinstance(d.get("container"), dict):
                self.container = d["container"].get("id")
            for k, v in (data.get("usage") or {}).items():
                if v is not None:
                    self.usage[k] = v
        elif t == "message_stop":
            self.done = True
        elif t == "error":
            e = data.get("error") or {}
            raise error_from(200, json.dumps({"error": e}))

    def content(self):
        return [self.blocks[i] for i in sorted(self.blocks)]

    def message(self):
        return {"content": self.content(), "stop_reason": self.stop_reason, "stop_details": self.stop_details,
                "usage": self.usage, "model": self.model, "container": self.container,
                "bad_json": {self.blocks[i].get("id"): raw for i, raw in self.bad_json.items()}}


# ================================================================ cost

def cost_of(usage, model):
    p = PRICES.get(model) or PRICES.get(DEFAULT_SETTINGS["model"])
    u = usage or {}
    inp = int(u.get("input_tokens") or 0)
    cw = int(u.get("cache_creation_input_tokens") or 0)
    cc = u.get("cache_creation") or {}
    cw_1h = min(cw, int(cc.get("ephemeral_1h_input_tokens") or 0))
    cw -= cw_1h
    cr = int(u.get("cache_read_input_tokens") or 0)
    out = int(u.get("output_tokens") or 0)
    searches = int(((u.get("server_tool_use") or {}).get("web_search_requests")) or 0)
    return (inp * p[0] + cw * p[1] + cw_1h * p[0] * 2 + cr * p[2] + out * p[3]) / 1e6 + searches * WEB_SEARCH_USD


# ================================================================ HTTP

def _check_url(url):
    if url not in ALLOWED_URLS:
        raise MordecaiError("request", "Mordecai only talks to api.anthropic.com.")


def _open(url, key, body, timeout):
    _check_url(url)
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers=request_headers(key, body), method="POST")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            text = e.read().decode("utf-8", "replace")
        except Exception:
            text = ""
        finally:
            e.close()
        raise error_from(e.code, text, e.headers) from None
    except (urllib.error.URLError, OSError) as e:
        raise MordecaiError("network", MSG["network"], detail=str(e)) from None


def test_key(key, settings=None, url=API_URL, timeout=30):
    """A tiny request (a few tokens) to check the key works. Returns (ok, message)."""
    key = clean_key(key)
    if not looks_like_key(key):
        return False, "That doesn't look like an Anthropic key. Keys start with sk-ant-."
    s = settings or DEFAULT_SETTINGS
    model = HAIKU if s["model"] == AUTO else s["model"]
    body = {"model": model, "max_tokens": 16, "output_config": {"effort": "low"},
            "messages": [{"role": "user", "content": "Reply with the word OK."}]}
    try:
        with _open(url, key, body, timeout) as r:
            r.read()
    except MordecaiError as e:
        return False, e.message
    return True, f"The key works ({model_name(model)})."


# ================================================================ the conversation

class Stopped(Exception):
    pass


class Chat:
    """One conversation with Mordecai. send() runs on a worker thread; `ui` callbacks are called from it."""

    def __init__(self, gear, get_state, key, app_dir=None, settings=None, session=None, data=None, url=API_URL):
        self.app_dir = app_dir or APP_DIR
        self.settings = settings or load_settings(self.app_dir)
        self.session = session or Session(self.app_dir)
        self.data = data or GameData(self.app_dir)
        self.tools = ToolBox(gear, get_state, self.session, self.data, self.app_dir)
        self.key, self.url = key, url
        self._stop = threading.Event()
        self._resp = None
        self.busy = False
        self.system = system_prompt(self.data.version())
        self.last_model = None      # the model that answered the last question

    # ---------------- stop
    def stop(self):
        self._stop.set()
        r = self._resp
        if r is not None:
            try:
                r.close()
            except Exception:
                pass

    # ---------------- history size
    @staticmethod
    def _chars(msgs):
        return len(json.dumps(msgs, ensure_ascii=False))

    def _is_turn_start(self, m):
        if m.get("role") != "user":
            return False
        c = m.get("content")
        if isinstance(c, str):
            return True
        return any(isinstance(b, dict) and b.get("type") == "text" for b in c or [])

    def trim_history(self, extra_chars=0):
        """Past the token budget: drop the oldest whole turns, drop thinking blocks (they are tied to the
        exact earlier history), and note what was dropped. Returns the number of turns dropped."""
        budget = self.settings["history_token_budget"]
        est = max(self.session.last_input_tokens, (self._chars(self.session.messages) + extra_chars) / 3.2)
        if est <= budget:
            return 0
        msgs = self.session.messages
        starts = [i for i, m in enumerate(msgs) if self._is_turn_start(m)]
        if len(starts) <= 2:
            return 0
        target = budget * 0.6 * 3.2
        cut_i, dropped = None, []
        for n, s in enumerate(starts[1:-1], 1):          # keep at least the last turn (+ the new one)
            cut_i = s
            dropped = msgs[:s]
            if self._chars(msgs[s:]) + extra_chars <= target:
                break
        if cut_i is None:
            return 0
        topics = []
        for m in dropped:
            if self._is_turn_start(m):
                c = m["content"]
                t = c if isinstance(c, str) else next((b.get("text", "") for b in c if b.get("type") == "text"), "")
                t = " ".join(t.split())[:90]
                if t and not t.startswith("(Earlier"):
                    topics.append(t)
        kept = []
        for m in msgs[cut_i:]:
            if m["role"] == "assistant" and isinstance(m.get("content"), list):
                c = [b for b in m["content"] if b.get("type") not in ("thinking", "redacted_thinking")]
                if not c:
                    continue
                m = {"role": "assistant", "content": c}
            kept.append(m)
        note = {"type": "text", "text": "(Earlier messages were dropped to keep the conversation small. Earlier "
                                        "questions: " + "; ".join(topics[-8:]) + ")"}
        first = kept[0]
        content = first["content"] if isinstance(first["content"], list) else [{"type": "text", "text": first["content"]}]
        kept[0] = {"role": "user", "content": [note] + content}
        self.session.messages = kept
        self.session.last_input_tokens = 0
        return len(topics) or 1

    # ---------------- one user turn
    def user_blocks(self, text, guide_text=None):
        """The content of a user message: the text, a pasted item with Gear Scout's check, a new guide."""
        q, item = find_item_text(text)
        blocks = []
        if guide_text:
            blocks.append({"type": "text", "text": guide_text})
        if item:
            check, _ = self.tools.run("score_item", {"item_text": item})
            blocks.append({"type": "text", "text": (q or "What do you think of this item for my build?")})
            blocks.append({"type": "text", "text": "Item I pasted (PoE2 Ctrl+C text):\n" + item +
                                                    "\n\nGear Scout's check of it (score_item):\n" + check})
        elif text.strip():
            blocks.append({"type": "text", "text": text.strip()})
        return blocks

    def pick_model(self, blocks, kind="chat", text=None):
        """(model, effort) for this question: the fixed model from the settings, or route() on Auto."""
        if self.settings["model"] != AUTO:
            return self.settings["model"], self.settings["effort"]
        if text is None:
            text = "\n".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        model, effort, _ = route(text, kind)
        return model, effort

    def send(self, blocks, ui=None, kind="chat", text=None):
        """Ask one question. Returns {"stop": reason, "cost": usd, "model": ...}; raises MordecaiError.
        kind tells Auto what kind of question it is (see route); a fixed model ignores it."""
        ui = ui or {}
        self._stop.clear()
        self.busy = True
        s = self.session
        model, effort = self.pick_model(blocks, kind, text)
        self.tools.notify = ui.get("event")      # proposals and saved guides go to the window
        try:
            dropped = self.trim_history(self._chars(blocks))
            if dropped and ui.get("note"):
                ui["note"]("Older messages were dropped to keep the conversation cheap.")
            s.messages.append({"role": "user", "content": blocks})
            start = len(s.messages)
            res = self._answer(ui, model, effort)
            if (self.settings["model"] == AUTO and model == HAIKU and res["stop"] in ("refusal", "tool_errors")
                    and not self._stop.is_set()):
                # Haiku declined or kept failing its tool calls: ask the same question once on Sonnet.
                # Only this question's unanswered attempt is taken back; earlier history is untouched.
                del s.messages[start:]
                if ui.get("note"):
                    ui["note"]("Asking a stronger model...")
                if ui.get("retry"):
                    ui["retry"]()
                first_cost = res["cost"]
                res = self._answer(ui, SONNET, "medium")
                res["cost"] += first_cost
                res["retried"] = True
            s.save()
            self.last_model = res["model"]
            res["total_cost"] = s.cost
            return res
        except Stopped:
            self._finish_stopped()
            return {"stop": "stopped", "cost": 0.0, "total_cost": s.cost}
        except MordecaiError:
            self._drop_dangling()
            raise
        finally:
            self.busy = False
            self._resp = None

    TOOL_ERROR_ROUNDS = 2   # Auto: this many rounds in a row where every tool call failed = a tool error loop

    def _answer(self, ui, model, effort):
        """Requests until the model ends its turn (tool calls answered on the way)."""
        s = self.session
        rounds = pauses = bad_rounds = 0
        container = None
        turn_cost = 0.0
        while True:
            body = build_request(self.settings, self.system, s.messages, container, model, effort)
            asm = self._stream(body, ui)
            msg = asm.message()
            c = cost_of(msg["usage"], msg["model"] or model)
            turn_cost += c
            s.cost += c
            u = msg["usage"]
            s.tokens["input"] += int(u.get("input_tokens") or 0)
            s.tokens["output"] += int(u.get("output_tokens") or 0)
            s.tokens["cache_read"] += int(u.get("cache_read_input_tokens") or 0)
            s.tokens["cache_write"] += int(u.get("cache_creation_input_tokens") or 0)
            s.tokens["searches"] += int(((u.get("server_tool_use") or {}).get("web_search_requests")) or 0)
            s.last_input_tokens = sum(int(u.get(k) or 0) for k in
                                      ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            container = msg["container"] or container
            content = msg["content"]
            if content:
                s.messages.append({"role": "assistant", "content": content})
            stop = msg["stop_reason"]
            if stop == "pause_turn" and pauses < MAX_PAUSES and content:
                pauses += 1
                continue
            uses = [b for b in content if b.get("type") == "tool_use"]
            if stop == "tool_use" and uses:
                if rounds >= self.settings["max_tool_rounds"]:
                    s.messages.append({"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                         "content": "Tool limit for this question reached. Answer now with what you have."}
                        for b in uses]})
                    rounds += 1
                    if rounds > self.settings["max_tool_rounds"] + 1:
                        break
                    continue
                results = []
                for b in uses:
                    if self._stop.is_set():
                        raise Stopped()
                    raw = msg["bad_json"].get(b.get("id"))
                    err = None if raw is None else "invalid"
                    if err is None:
                        err = validate_input(b["name"], b.get("input"))
                    if raw is not None:
                        results.append({"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                                        "content": json.dumps({"INVALID_JSON": raw})})
                        continue
                    if err:
                        results.append({"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                                        "content": f"Invalid input: {err}"})
                        continue
                    text, is_err = self.tools.run(b["name"], b["input"])
                    r = {"type": "tool_result", "tool_use_id": b["id"], "content": text}
                    if is_err:
                        r["is_error"] = True
                    results.append(r)
                s.messages.append({"role": "user", "content": results})
                rounds += 1
                bad_rounds = bad_rounds + 1 if all(r.get("is_error") for r in results) else 0
                if (bad_rounds >= self.TOOL_ERROR_ROUNDS and model == HAIKU
                        and self.settings["model"] == AUTO):
                    return {"stop": "tool_errors", "cost": turn_cost, "model": msg["model"] or model}
                continue
            if uses:                         # cut off or declined mid-call: close the calls
                s.messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": b["id"], "is_error": True,
                     "content": "Not run: the reply was cut off."} for b in uses]})
            break
        return {"stop": stop, "cost": turn_cost, "model": msg["model"] or model}

    def _finish_stopped(self, partial_text=""):
        self._drop_dangling()
        try:
            self.session.save()
        except OSError:
            pass

    def _drop_dangling(self):
        """Keep the history valid after an error or Stop: every tool_use answered, ends cleanly."""
        msgs = self.session.messages
        if msgs and msgs[-1]["role"] == "assistant":
            uses = [b for b in msgs[-1]["content"] if b.get("type") == "tool_use"]
            if uses:
                msgs.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": b["id"], "is_error": True, "content": "Stopped."}
                    for b in uses]})
            elif any(b.get("type") == "server_tool_use" for b in msgs[-1]["content"]):
                msgs.pop()                       # a paused server-tool turn can't be resumed later

    def _stream(self, body, ui):
        """POST with streaming; retries busy/overloaded errors before any output arrives."""
        delays = [2.0, 5.0]
        attempt = 0
        while True:
            if self._stop.is_set():
                raise Stopped()
            try:
                resp = _open(self.url, self.key, body, timeout=120)
                break
            except MordecaiError as e:
                if e.kind not in RETRY_KINDS or attempt >= len(delays):
                    raise
                wait = min(e.retry_after or delays[attempt], 10.0)
                if ui.get("note"):
                    ui["note"]("Anthropic is busy, trying again...")
                attempt += 1
                if self._stop.wait(wait):
                    raise Stopped()
        self._resp = resp
        asm = Assembler(ui)
        try:
            for ev, data in iter_sse(resp):
                if self._stop.is_set():
                    raise Stopped()
                asm.feed(ev, data)
                if asm.done:
                    break
        except (OSError, ValueError, AttributeError) as e:
            if self._stop.is_set():
                raise Stopped()
            raise MordecaiError("network", MSG["network"], detail=str(e))
        finally:
            try:
                resp.close()
            except Exception:
                pass
        if self._stop.is_set():
            raise Stopped()
        if not asm.done and asm.stop_reason is None:
            raise MordecaiError("network", "The answer was cut off (connection dropped). Ask again.")
        return asm
