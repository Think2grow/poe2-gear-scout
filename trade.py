"""
Find an upgrade on the official Path of Exile 2 trade site (Mordecai's find_trade_upgrades tool and the
Crafting tab's "Find a base on trade").

How it works (the method of Exiled Exchange 2, https://github.com/Kvan7/Exiled-Exchange-2, MIT,
see THIRD_PARTY_NOTICES.txt): every mod text is matched to the trade site's own stat id from
/api/trade2/data/stats, a search is POSTed to /api/trade2/search/poe2/<league>, and the results
page https://www.pathofexile.com/trade2/search/poe2/<league>/<query id> is opened in the browser.

What is searched for comes from Gear Scout's own value model: every mod that can roll on the slot
is scored the way the Gear tab scores items (craft.Scorer swaps a rebuilt item into the worn set),
and the stats worth the most points to this build go into the search, with minimums set so that a
listing that matches beats what is worn. See build_upgrade_plan.

Network rules:
- HTTPS to www.pathofexile.com only, User-Agent "PoE2-Gear-Scout", nothing about the player
  (no login, no cookies, no POESESSID, no account or character names).
- One search per click, never more often than MIN_GAP seconds, and the trade site's own
  X-Rate-Limit-* / Retry-After headers are obeyed (RateLimited says how long to wait).
- Listing fetches (find_scored_upgrades) have their own limiter: at most MAX_FETCH_CALLS calls of
  10 listings per search, never closer than FETCH_GAP seconds, the fetch policy's headers obeyed;
  a 429 stops the fetching (no retry) and what was already fetched is scored.
- The stat list is cached in trade_stats_cache.json and refreshed once a week.
- Every call has a timeout. Nothing here touches Tk: the GUI runs it on a worker thread.
"""
import json
import math
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HOST = "www.pathofexile.com"
STATS_URL = f"https://{HOST}/api/trade2/data/stats"
SEARCH_URL = f"https://{HOST}/api/trade2/search/poe2/{{league}}"
FETCH_URL = f"https://{HOST}/api/trade2/fetch/{{ids}}?query={{id}}&realm=poe2"
RESULTS_URL = f"https://{HOST}/trade2/search/poe2/{{league}}/{{id}}"
USER_AGENT = "PoE2-Gear-Scout"
TIMEOUT = 10                       # seconds per request
CACHE_FILE = "trade_stats_cache.json"
STATS_MAX_AGE = 7 * 86400          # refresh the stat list once a week
MIN_GAP = 5.0                      # at most one search per 5 s from this app (EE2's default rule)
FETCH_GAP = 1.0                    # at most one listing fetch per second (the site allows 12 per 4 s)
FETCH_IDS = 10                     # listings per fetch call (the site's maximum)
MAX_FETCH_CALLS = 10               # every listing one search returns (100), paced by the site's headers
LISTINGS_TTL = 15 * 60             # a search's listings are reused this long (no new requests)
LISTINGS_FILE = "trade_listings_cache.json"   # a user file: item data and prices only, never sellers
MAX_SLEEP = 6.0                    # a worker waits out a limit this short; longer = "try again in N s"
KEEP_GROUPS = ("pseudo", "explicit", "implicit")

# ---------------------------------------------------------------- errors


class TradeError(Exception):
    pass


class RateLimited(TradeError):
    def __init__(self, wait):
        self.wait = max(1, int(math.ceil(wait)))
        super().__init__(f"Trade site is rate limiting, try again in {self.wait} s")


# ---------------------------------------------------------------- stat ids

def norm_text(text):
    """'+(5-8)% to Fire Resistance' / '+#% to Fire Resistance' -> '#% to fire resistance'."""
    t = re.sub(r"\((-?\d+(?:\.\d+)?)\s*[-—–]\s*(-?\d+(?:\.\d+)?)\)", "#", text)
    t = re.sub(r"-?\d+(?:\.\d+)?", "#", t)
    t = t.replace("+#", "#")
    return re.sub(r"\s+", " ", t).strip().lower()


class StatIndex:
    """Trade stat ids by normalized text. Built from the /data/stats response (or its cache)."""

    def __init__(self, doc):
        self.texts = {}
        self.by_text = {}             # (group, text, local) -> id
        for grp in (doc or {}).get("result", []):
            gid = grp.get("id")
            if gid not in KEEP_GROUPS:
                continue
            for e in grp.get("entries", []):
                sid, text = e.get("id"), e.get("text")
                if not sid or not text:
                    continue
                self.texts[sid] = text
                t = norm_text(text)
                local = t.endswith(" (local)")
                if local:
                    t = t[: -len(" (local)")]
                self.by_text.setdefault((gid, t, local), sid)

    def __len__(self):
        return len(self.texts)

    def has(self, sid):
        return sid in self.texts

    def explicit(self, line, local=False):
        """Explicit stat id for one mod line, or None. local: prefer the '(Local)' variant
        (armour and weapon mods that change the item's own numbers)."""
        t = norm_text(line)
        for cand in (t, t.replace("% reduced ", "% increased ").replace(" reduced ", " increased ")):
            order = (True, False) if local else (False, True)
            for loc in order:
                sid = self.by_text.get(("explicit", cand, loc))
                if sid:
                    return sid
        return None


# Mod line (normalized) -> pseudo stat. Pseudo stats add up every spelling of a stat on the
# item (e.g. fire resistance from a fire mod plus an all-resistances mod), so one filter
# covers them all.
PSEUDO = {
    "# to maximum life": "pseudo.pseudo_total_life",
    "# to maximum mana": "pseudo.pseudo_total_mana",
    "#% to fire resistance": "pseudo.pseudo_total_fire_resistance",
    "#% to cold resistance": "pseudo.pseudo_total_cold_resistance",
    "#% to lightning resistance": "pseudo.pseudo_total_lightning_resistance",
    "#% to chaos resistance": "pseudo.pseudo_total_chaos_resistance",
    "# to strength": "pseudo.pseudo_total_strength",
    "# to dexterity": "pseudo.pseudo_total_dexterity",
    "# to intelligence": "pseudo.pseudo_total_intelligence",
    "#% increased movement speed": "pseudo.pseudo_increased_movement_speed",
}
PSEUDO_NONLOCAL = {      # only on items without local defences (rings, amulets, belts, quivers, wands)
    "# to maximum energy shield": "pseudo.pseudo_total_energy_shield",
    "#% increased maximum energy shield": "pseudo.pseudo_increased_energy_shield",
}
RES_PSEUDO = {e: f"pseudo.pseudo_total_{e.lower()}_resistance" for e in ("Fire", "Cold", "Lightning", "Chaos")}
TOTAL_ELE_RES = "pseudo.pseudo_total_elemental_resistance"
MOVE_PSEUDO = "pseudo.pseudo_increased_movement_speed"
AFFIX_COUNT = "pseudo.pseudo_number_of_affix_mods"
# Built-in texts for the pseudo stats used here, so a search still works without the stat list.
PSEUDO_TEXT = {
    "pseudo.pseudo_total_life": "+# total maximum Life",
    "pseudo.pseudo_total_mana": "+# total maximum Mana",
    "pseudo.pseudo_total_fire_resistance": "+#% total to Fire Resistance",
    "pseudo.pseudo_total_cold_resistance": "+#% total to Cold Resistance",
    "pseudo.pseudo_total_lightning_resistance": "+#% total to Lightning Resistance",
    "pseudo.pseudo_total_chaos_resistance": "+#% total to Chaos Resistance",
    "pseudo.pseudo_total_elemental_resistance": "+#% total Elemental Resistance",
    "pseudo.pseudo_total_strength": "+# total to Strength",
    "pseudo.pseudo_total_dexterity": "+# total to Dexterity",
    "pseudo.pseudo_total_intelligence": "+# total to Intelligence",
    "pseudo.pseudo_total_energy_shield": "+# total maximum Energy Shield",
    "pseudo.pseudo_increased_energy_shield": "#% total increased maximum Energy Shield",
    "pseudo.pseudo_increased_movement_speed": "#% increased Movement Speed",
    "pseudo.pseudo_number_of_affix_mods": "# Modifiers",
}


# ---------------------------------------------------------------- network

_lock = threading.Lock()
_limit = {"until": 0.0, "last": 0.0}        # searches
_flimit = {"until": 0.0, "last": 0.0}       # listing fetches (a separate policy on the trade site)
_leagues = {"list": None, "at": 0.0}


def _check_url(url):
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or (u.hostname or "").lower() != HOST:
        raise TradeError("blocked URL")


def _request(url, body=None):
    """(parsed JSON, headers). HTTPS to www.pathofexile.com only, no cookies, no login."""
    _check_url(url)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                          **({"Content-Type": "application/json"} if data else {})})
    # a plain opener: no cookie jar, no stored credentials
    opener = urllib.request.build_opener()
    try:
        with opener.open(req, timeout=TIMEOUT) as r:
            return json.loads(r.read(8_000_000).decode("utf-8")), dict(r.headers.items())
    except urllib.error.HTTPError as ex:
        hdrs = dict(ex.headers.items()) if ex.headers else {}
        try:
            doc = json.loads(ex.read(200_000).decode("utf-8"))
        except Exception:
            doc = {}
        if ex.code == 429:
            raise RateLimited(retry_after(hdrs) or 60)
        msg = ((doc or {}).get("error") or {}).get("message") if isinstance(doc, dict) else None
        raise TradeError(f"Trade site said: {msg}" if msg else f"Trade site error {ex.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as ex:
        raise TradeError("Couldn't reach the trade site") from ex


def _hdr(headers, name):
    for k, v in (headers or {}).items():
        if k.lower() == name.lower():
            return v
    return None


def retry_after(headers):
    v = _hdr(headers, "Retry-After")
    try:
        return float(v) if v is not None else None
    except ValueError:
        return None


def limit_wait(headers):
    """Seconds to wait before the next search, from the trade site's rate limit headers.

    X-Rate-Limit-Rules: Ip,Account
    X-Rate-Limit-Ip: 8:10:60,15:60:120,60:300:1800        max hits : period s : penalty s
    X-Rate-Limit-Ip-State: 1:10:0,1:60:0,1:300:0          hits now : period s : penalty left s
    A rule at its max means wait out its period; an active penalty means wait it out."""
    wait = retry_after(headers) or 0.0
    rules = _hdr(headers, "X-Rate-Limit-Rules")
    for rule in (rules.split(",") if rules else []):
        rule = rule.strip()
        lim, st = _hdr(headers, f"X-Rate-Limit-{rule}"), _hdr(headers, f"X-Rate-Limit-{rule}-State")
        if not lim or not st:
            continue
        for l_part, s_part in zip(lim.split(","), st.split(",")):
            try:
                mx, period, _pen = (float(x) for x in l_part.split(":"))
                hits, _p, active = (float(x) for x in s_part.split(":"))
            except ValueError:
                continue
            if active > 0:
                wait = max(wait, active)
            elif hits >= mx - 1:                 # one short of the max: Mordecai and the upgrade hunt
                wait = max(wait, period)         # may both be searching from this PC
    return wait


def note_headers(headers, now=None, lim=None):
    now = time.time() if now is None else now
    lim = _limit if lim is None else lim
    w = limit_wait(headers)
    with _lock:
        if w > 0:
            lim["until"] = max(lim["until"], now + w)


def wait_needed(now=None):
    """Seconds until a search is allowed (0 = go)."""
    now = time.time() if now is None else now
    with _lock:
        return max(0.0, _limit["until"] - now, _limit["last"] + MIN_GAP - now)


def fetch_wait_needed(now=None):
    """Seconds until a listing fetch is allowed (0 = go)."""
    now = time.time() if now is None else now
    with _lock:
        return max(0.0, _flimit["until"] - now, _flimit["last"] + FETCH_GAP - now)


LIMITS_FILE = "trade_limits.json"    # the pacing state, shared by every Gear Scout process on this PC


def load_limits(app_dir):
    """Take in what other runs (Mordecai, the upgrade hunt) learned about the trade site's limits: each
    process used to start blind and could fire into a full window and earn a 10-minute penalty."""
    try:
        with open(os.path.join(app_dir, LIMITS_FILE), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return
    with _lock:
        for name, lim in (("search", _limit), ("fetch", _flimit)):
            got = doc.get(name) if isinstance(doc, dict) else None
            if isinstance(got, dict):
                for k in ("until", "last"):
                    try:
                        lim[k] = max(lim[k], float(got.get(k, 0.0)))
                    except (TypeError, ValueError):
                        pass


def save_limits(app_dir):
    with _lock:
        doc = {"search": dict(_limit), "fetch": dict(_flimit)}
    path = os.path.join(app_dir, LIMITS_FILE)
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(doc, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def reset_limits():
    with _lock:
        _limit.update(until=0.0, last=0.0)
        _flimit.update(until=0.0, last=0.0)


def search(query, league, request=None, now=None):
    """POST one search. Returns {"id", "total", "url"}. Raises RateLimited or TradeError."""
    w = wait_needed(now)
    if w > 0:
        raise RateLimited(w)
    with _lock:
        _limit["last"] = time.time() if now is None else now
    request = request or _request
    url = SEARCH_URL.format(league=urllib.parse.quote(league))
    try:
        doc, headers = request(url, query)
    except RateLimited as ex:
        with _lock:
            _limit["until"] = max(_limit["until"], (time.time() if now is None else now) + ex.wait)
        raise
    note_headers(headers, now)
    if not isinstance(doc, dict) or doc.get("error"):
        msg = ((doc or {}).get("error") or {}).get("message", "no answer") if isinstance(doc, dict) else "no answer"
        raise TradeError(f"Trade site said: {msg}")
    qid = doc.get("id")
    if not qid:
        raise TradeError("Trade site gave no search id")
    ids = [x for x in (doc.get("result") or []) if isinstance(x, str)]
    return {"id": qid, "total": int(doc.get("total") or len(ids)), "url": results_url(league, qid), "ids": ids}


def fetch(ids, qid, request=None, now=None):
    """GET one batch of listings (up to FETCH_IDS) for a search. Returns the "result" list.
    Raises RateLimited (nothing sent) when the fetch limiter says wait, or on a 429."""
    ids = [i for i in ids if isinstance(i, str) and re.fullmatch(r"[0-9a-fA-F]{16,128}", i)][:FETCH_IDS]
    if not ids:
        return []
    w = fetch_wait_needed(now)
    if w > 0:
        raise RateLimited(w)
    with _lock:
        _flimit["last"] = time.time() if now is None else now
    url = FETCH_URL.format(ids=",".join(ids), id=urllib.parse.quote(str(qid), safe=""))
    try:
        doc, headers = (request or _request)(url)
    except RateLimited as ex:
        with _lock:
            _flimit["until"] = max(_flimit["until"], (time.time() if now is None else now) + ex.wait)
        raise
    note_headers(headers, now, _flimit)
    if not isinstance(doc, dict) or doc.get("error"):
        msg = ((doc or {}).get("error") or {}).get("message", "no answer") if isinstance(doc, dict) else "no answer"
        raise TradeError(f"Trade site said: {msg}")
    return [r for r in (doc.get("result") or []) if isinstance(r, dict)]


def results_url(league, qid):
    return RESULTS_URL.format(league=urllib.parse.quote(league), id=urllib.parse.quote(str(qid)))


def cache_path(app_dir):
    return os.path.join(app_dir, CACHE_FILE)


def _slim(doc):
    """Keep only the stat groups this module reads (about a third of the full list)."""
    out = {"result": []}
    for grp in (doc or {}).get("result", []):
        if grp.get("id") in KEEP_GROUPS:
            out["result"].append({"id": grp["id"], "label": grp.get("label", ""),
                                  "entries": [{"id": e["id"], "text": e["text"]}
                                              for e in grp.get("entries", []) if e.get("id") and e.get("text")]})
    return out


_stats_mem = {}


def load_stats(app_dir, request=None, now=None, allow_fetch=True):
    """StatIndex from the cache, refreshed from the trade site when older than a week.
    Falls back to a stale cache, then to an empty index (pseudo stats still work)."""
    now = time.time() if now is None else now
    if app_dir in _stats_mem and now - _stats_mem[app_dir][0] < STATS_MAX_AGE:
        return _stats_mem[app_dir][1]
    cached = None
    try:
        with open(cache_path(app_dir), encoding="utf-8") as f:
            cached = json.load(f)
    except Exception:
        cached = None
    fresh = isinstance(cached, dict) and isinstance(cached.get("stats"), dict) \
        and now - float(cached.get("fetched") or 0) < STATS_MAX_AGE \
        and cached.get("groups") == list(KEEP_GROUPS)     # a cache saved before implicits were kept: refresh
    if not fresh and allow_fetch:
        try:
            doc, _ = (request or _request)(STATS_URL)
            slim = _slim(doc)
            if sum(len(g["entries"]) for g in slim["result"]) > 100:
                cached = {"fetched": now, "stats": slim, "groups": list(KEEP_GROUPS)}
                tmp = cache_path(app_dir) + ".tmp"
                try:
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(cached, f, separators=(",", ":"))
                    os.replace(tmp, cache_path(app_dir))
                except Exception:
                    pass
        except RateLimited:
            raise
        except Exception:
            pass                        # use whatever we have
    idx = StatIndex(cached.get("stats") if isinstance(cached, dict) else None)
    _stats_mem[app_dir] = (now if len(idx) else now - STATS_MAX_AGE + 300, idx)
    return idx


def pick_league(app_dir, fetch=None):
    """The trade league: the one set in prices.json, else the current softcore trade league
    (same rule as the live prices)."""
    import prices_live
    wanted, user_set = prices_live.LEAGUE_DEFAULT, False
    try:
        with open(os.path.join(app_dir, "prices.json"), encoding="utf-8-sig") as f:
            doc = json.load(f)
        lg = (doc.get("settings") or {}).get("league") if isinstance(doc.get("settings"), dict) else doc.get("league")
        if isinstance(lg, str) and lg.strip():
            user_set = lg.strip() != prices_live.LEAGUE_DEFAULT
            wanted = lg.strip()
    except Exception:
        pass
    if user_set:
        return wanted
    if _leagues["list"] is None or time.time() - _leagues["at"] > 6 * 3600:
        got = (fetch or prices_live.fetch_leagues)()
        if got:
            _leagues.update(list=got, at=time.time())
    return prices_live.pick_league(wanted, False, _leagues["list"] or [])


# ---------------------------------------------------------------- what to search for

CATEGORY = {"bows": "weapon.bow", "quivers": "armour.quiver", "wands": "weapon.wand", "staves": "weapon.staff",
            "foci": "armour.focus", "shields": "armour.shield", "sceptres": "weapon.sceptre",
            "helmets": "armour.helmet", "body armours": "armour.chest", "gloves": "armour.gloves",
            "boots": "armour.boots", "belts": "accessory.belt", "rings": "accessory.ring",
            "amulets": "accessory.amulet"}
# Slot -> (Item Class line, craft_data base class) used when nothing is worn there.
SLOT_CLASS = {"Bow": ("Bows", "Bow"), "Quiver": ("Quivers", "Quiver"), "Weapon": ("Wands", "Wand"),
              "Off hand": ("Foci", "Focus"), "Helmet": ("Helmets", "Helmet"),
              "Body Armour": ("Body Armours", "Body Armour"), "Gloves": ("Gloves", "Gloves"),
              "Boots": ("Boots", "Boots"), "Belt": ("Belts", "Belt"), "Amulet": ("Amulets", "Amulet"),
              "Ring": ("Rings", "Ring"), "Ring 1": ("Rings", "Ring"), "Ring 2": ("Rings", "Ring")}
# More weapon and off-hand classes for custom builds: item class -> (Item Class line, craft_data base
# class or None when the crafting data has no bases for it, trade category).
WEAPON_CLASS_INFO = {
    "bows": ("Bows", "Bow", "weapon.bow"), "crossbows": ("Crossbows", "Crossbow", "weapon.crossbow"),
    "wands": ("Wands", "Wand", "weapon.wand"), "staves": ("Staves", "Staff", "weapon.staff"),
    "sceptres": ("Sceptres", "Sceptre", "weapon.sceptre"),
    "quarterstaves": ("Quarterstaves", "Warstaff", "weapon.warstaff"),
    "one hand maces": ("One Hand Maces", "One Hand Mace", "weapon.onemace"),
    "two hand maces": ("Two Hand Maces", "Two Hand Mace", "weapon.twomace"),
    "spears": ("Spears", "Spear", "weapon.spear"), "talismans": ("Talismans", "Talisman", "weapon.talisman"),
    "daggers": ("Daggers", None, "weapon.dagger"), "claws": ("Claws", None, "weapon.claw"),
    "flails": ("Flails", None, "weapon.flail"), "one hand swords": ("One Hand Swords", None, "weapon.onesword"),
    "two hand swords": ("Two Hand Swords", None, "weapon.twosword"),
    "one hand axes": ("One Hand Axes", None, "weapon.oneaxe"), "two hand axes": ("Two Hand Axes", None, "weapon.twoaxe"),
    "quivers": ("Quivers", "Quiver", "armour.quiver"), "foci": ("Foci", "Focus", "armour.focus"),
    "shields": ("Shields", "Shield", "armour.shield"), "bucklers": ("Bucklers", None, "armour.buckler"),
}
for _c, (_line, _base, _cat) in WEAPON_CLASS_INFO.items():
    CATEGORY.setdefault(_c, _cat)


def slot_class(G, slot):
    """(Item Class line, craft_data base class) to search when nothing is worn in a slot. The weapon
    and off hand follow the build's profile (its first item class there)."""
    K = getattr(G, "K", None)
    if K and slot in (K["weapon_slot"], K["offhand_slot"]):
        classes = K["main_classes"] if slot == K["weapon_slot"] else K["offhand_classes"]
        for c in classes:
            info = WEAPON_CLASS_INFO.get(c)
            if info and info[1]:
                return info[0], info[1]
        return None, None
    return SLOT_CLASS.get(slot, (None, None))


CLASS_LABEL = {"armour.focus": "Focus", "weapon.bow": "Bow", "armour.quiver": "Quiver", "weapon.wand": "Wand",
               "weapon.staff": "Staff", "armour.shield": "Shield", "armour.helmet": "Helmet",
               "armour.chest": "Body Armour", "armour.gloves": "Gloves", "armour.boots": "Boots",
               "accessory.belt": "Belt", "accessory.ring": "Ring", "accessory.amulet": "Amulet",
               "weapon.sceptre": "Sceptre", "weapon.crossbow": "Crossbow", "weapon.warstaff": "Quarterstaff",
               "weapon.onemace": "One Hand Mace", "weapon.twomace": "Two Hand Mace", "weapon.spear": "Spear",
               "weapon.talisman": "Talisman", "weapon.dagger": "Dagger", "weapon.claw": "Claw",
               "weapon.flail": "Flail", "weapon.onesword": "One Hand Sword", "weapon.twosword": "Two Hand Sword",
               "weapon.oneaxe": "One Hand Axe", "weapon.twoaxe": "Two Hand Axe", "armour.buckler": "Buckler"}
DEF_PROP = {"es": ("es", "Energy Shield", "ES"), "ev": ("evasion", "Evasion Rating", "Evasion"),
            "ar": ("armour", "Armour", "Armour")}
MAX_TERMS = 6            # stats in the "count" group
MIN_TERM_PTS = 5.0       # a stat worth fewer points than this at a good roll isn't searched for
F_MIN, F_MAX = 0.3, 0.85 # each minimum is this share of a good roll (see _solve)
MOD_LEVEL_TOP = 82
RES_MUST_MIN = 5       # resistance shortfalls smaller than this aren't made a must-have


def _num_of(line):
    """The number the trade site filters on: the value, or for 'Adds # to # ...' the average."""
    ns = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", line)]
    if not ns:
        return None
    if len(ns) >= 2 and re.match(r"\s*adds -?\d", line, re.I):
        return (ns[0] + ns[1]) / 2
    return ns[0]


def player_level(state):
    pob = state.get("pob") if isinstance(state.get("pob"), dict) else {}
    try:
        lvl = int(float(pob.get("level")))
        return lvl if 1 <= lvl <= 100 else None
    except (TypeError, ValueError):
        return None


def _blank_item(G, cls_line, base_name, ilvl=82):
    raw = f"Item Class: {cls_line}\nRarity: Normal\n{base_name}\n--------\nItem Level: {ilvl}\n--------\n"
    return G.parse_item(raw)


def _default_base(C, base_class, level, build):
    want = C.preferred_def(build)
    best = None
    for n, b in C.data()["bases"].items():
        if b["c"] != base_class or n.startswith(("Runeforged", "Runemastered")):
            continue
        if level and b.get("lvl", 0) > level:
            continue
        p = b.get("p", {})
        if any(k in p for k in ("ar", "ev", "es")) and want and (want not in p or len(p) > 1):
            continue                                  # pure bases of the build's defence
        if "no_" in " ".join(b["t"]):
            continue                                  # wands that block whole spell families
        key = (b.get("lvl", 0), sum(p.get(k, 0) for k in ("ar", "ev", "es")))
        if best is None or key > best[0]:
            best = (key, n)
    return best[1] if best else None


def _template(G, C, state, slot):
    """(template item, base name, category, worn item or None) for a gear slot."""
    worn = None
    if state["equipped"].get(slot):
        worn = G.parse_item(state["equipped"][slot])
    level = player_level(state)
    if worn and G.is_wrong_offhand(worn):
        worn_for_base = None                          # a sceptre in a focus build: look for a focus
    else:
        worn_for_base = worn
    base_name = C.find_base(worn_for_base) if worn_for_base else None
    cls_line, base_class = slot_class(G, slot)
    if worn_for_base and base_name:
        tmpl = worn_for_base
        cat = CATEGORY.get(worn_for_base["class"].lower())
    else:
        base_name = _default_base(C, base_class, level, G.BUILD) if base_class else None
        if not base_name:
            return None, None, None, worn
        tmpl = _blank_item(G, cls_line, base_name)
        tmpl["slot"] = "Ring" if slot.startswith("Ring") else slot
        cat = CATEGORY.get(cls_line.lower())
    return tmpl, base_name, cat, worn


def _mod_level_cap(state):
    lvl = player_level(state)
    # a mod's level is roughly 1.25 x the level it asks of the player (requirement = 80% of mod level)
    return min(MOD_LEVEL_TOP, int(lvl / 0.8)) if lvl else MOD_LEVEL_TOP


def _scorer(C, state, tmpl, base_name, slot):
    sc = C.Scorer(state, tmpl, base_name)
    if slot in ("Ring 1", "Ring 2"):
        sc.slots = [slot]
    return sc


def weaker_ring(G, C, state):
    """Which ring an upgrade should replace: an empty ring slot, else the ring worth fewer points."""
    eq = state["equipped"]
    for s in ("Ring 1", "Ring 2"):
        if not eq.get(s):
            return s
    best = None
    for s in ("Ring 1", "Ring 2"):
        tmpl, base_name, _cat, _w = _template(G, C, state, s)
        if not tmpl:
            continue
        loss = _scorer(C, state, tmpl, base_name, s).lines_score([])   # bare ring in its place
        if best is None or loss > best[0]:
            best = (loss, s)
    return best[1] if best else "Ring 1"


def stat_terms(G, C, state, slot, stats, tmpl, base_name, scorer):
    """Every stat worth searching for on this slot: {key: term}. A term is
    {"kind": "stat"|"equip", "id": trade stat id or equipment filter, "label", "ppu": points per
     1 of the stat, "good": the stat at a good roll (best tier the player can use, average roll),
     "pts": points at that roll, "offset": the stat on a bare base (equipment filters only)}.
    Points come from craft.Scorer: the bare base with just that one mod, swapped into the worn
    set, minus the bare base alone. So resistances you'd fall short of without the worn item
    score high (RES_UNDER) and stats this build doesn't use score zero."""
    cap = _mod_level_cap(state)
    blank = scorer.lines_score([])
    blank_it = C.synth(tmpl, base_name, [])
    local_def = tmpl["class"].lower() in G.ARMOUR_CLASSES
    # an attack build's weapon: its damage is the item's own numbers (a DPS equipment filter)
    is_bow = tmpl["class"].lower() in (("bows",) if getattr(G, "K", None) is None else
                                       tuple(G.K["main_classes"]) if G.K["attack"] else ())
    best = {}                                   # (key, mod group) -> (mod level, amount, points)
    for m, w, est in C.pool(base_name):
        if m["l"] > cap:
            continue
        lines = C.render(m["x"])
        it = C.synth(tmpl, base_name, lines)
        v = scorer.lines_score(lines) - blank
        cands = []
        if local_def:
            ch = {k: it["stats"].get(st, 0.0) - blank_it["stats"].get(st, 0.0) for k, (st, _p, _l) in DEF_PROP.items()}
            ch = {k: d for k, d in ch.items() if abs(d) > 0.5}
            if ch and all(re.search(r"armour|evasion|energy shield", l, re.I) for l in lines):
                if len(ch) == 1:                # one defence: an equipment filter
                    k, d = next(iter(ch.items()))
                    cands.append(("equip:" + k, d, v))
                else:
                    continue                    # hybrid defence mods: covered by the defence filters
        if is_bow and all(G.LOCAL_WEAPON_RE.search(l) for l in lines):
            d = _bow_dps(G, it) - _bow_dps(G, blank_it)
            if d > 0.5:
                cands.append(("equip:dps", d, v))
            if not cands:
                continue
        if not cands and len(lines) == 1:
            line = lines[0]
            n = norm_text(line)
            val = _num_of(line)
            if val:
                sid = PSEUDO.get(n) or (None if local_def else PSEUDO_NONLOCAL.get(n))
                if not sid:
                    sid = stats.explicit(line, local=local_def or is_bow)
                if sid:
                    cands.append(("stat:" + sid, abs(val), v))
        grp = m["g"][0] if m.get("g") else m["id"]
        for key, amount, pts in cands:
            if amount <= 0 or pts <= 0:
                continue
            prev = best.get((key, grp))
            # the best tier the player can use: highest mod level, then most points
            if prev is None or (m["l"], pts) > (prev[0], prev[2]):
                best[(key, grp)] = (m["l"], amount, pts)
    out = {}
    for (key, grp), (_lvl, amount, pts) in best.items():
        out.setdefault(key, []).append((amount, pts))
    terms = {}
    for key, rolls in out.items():
        kind, ident = key.split(":", 1)
        if kind == "equip":
            # a good item has a flat and a % defence mod (or two damage mods): add the best two
            rolls = sorted(rolls, key=lambda r: -r[1])[:2]
        else:
            rolls = [max(rolls, key=lambda r: r[1])]
        amount, pts = sum(r[0] for r in rolls), sum(r[1] for r in rolls)
        term = {"kind": kind, "id": ident, "ppu": pts / amount, "good": amount, "pts": pts}
        if kind == "equip":
            term["offset"] = _bow_dps(G, blank_it) if ident == "dps" else blank_it["stats"].get(DEF_PROP[ident][0], 0.0)
            term["label"] = "DPS" if ident == "dps" else DEF_PROP[ident][2]
        else:
            term["label"] = _label(ident, stats)
        terms[key] = term
    return terms


def _bow_dps(G, it):
    p = it.get("props", {})
    hit = sum(G.avg_range(part) for k, v in p.items() if k.endswith("Damage") for part in v.split(","))
    return hit * (G.avg_range(p.get("Attacks per Second", "")) or 1.2)


def _label(sid, stats):
    """The trade site's text for a stat ('#% increased Cast Speed'), without '(Local)'."""
    text = stats.texts.get(sid) or PSEUDO_TEXT.get(sid) or sid
    return text.replace(" (Local)", "")


SHORT = {"pseudo.pseudo_total_life": ("Life", ""), "pseudo.pseudo_total_mana": ("Mana", ""),
         "pseudo.pseudo_total_energy_shield": ("ES", ""),
         "pseudo.pseudo_increased_energy_shield": ("increased ES", "%"),
         "pseudo.pseudo_total_fire_resistance": ("Fire res", "%"),
         "pseudo.pseudo_total_cold_resistance": ("Cold res", "%"),
         "pseudo.pseudo_total_lightning_resistance": ("Lightning res", "%"),
         "pseudo.pseudo_total_chaos_resistance": ("Chaos res", "%"),
         "pseudo.pseudo_total_elemental_resistance": ("Elemental res (total)", "%"),
         "pseudo.pseudo_total_strength": ("Strength", ""), "pseudo.pseudo_total_dexterity": ("Dexterity", ""),
         "pseudo.pseudo_total_intelligence": ("Intelligence", ""),
         "pseudo.pseudo_increased_movement_speed": ("Movement speed", "%")}


def show(term, value):
    """'Cast Speed +15%'-style text for the preview line: 'increased Cast Speed >= 15%'."""
    sid = term.get("id", "")
    if sid in SHORT:
        name, unit = SHORT[sid]
    elif term.get("kind") == "equip":
        name, unit = term["label"], ""
    else:
        text = term["label"]
        unit = "%" if re.match(r"^\+?#%", text) else ""
        if re.match(r"^adds # to # ", text, re.I):
            name = "Adds " + text[len("Adds # to # "):] + " (average)"
        else:
            name = re.sub(r"^\+?#%? ?(to )?", "", text)
    return f"{name} >= {value:g}{unit}"


def _merge_res(terms):
    """Fire, cold and lightning resistance that are worth about the same per 1% become one
    'total Elemental Resistance' stat, so an item with any mix of them counts."""
    ele = [t for k, t in terms.items() if t["kind"] == "stat" and t["id"] in
           (RES_PSEUDO["Fire"], RES_PSEUDO["Cold"], RES_PSEUDO["Lightning"])]
    if len(ele) < 2:
        return terms
    lo, hi = min(t["ppu"] for t in ele), max(t["ppu"] for t in ele)
    if hi > lo * 1.25:
        return terms                     # one element is short and worth far more: keep them apart
    out = {k: t for k, t in terms.items() if t not in ele}
    out["stat:" + TOTAL_ELE_RES] = {"kind": "stat", "id": TOTAL_ELE_RES, "label": "Elemental Resistance",
                                    "ppu": sum(t["ppu"] for t in ele) / len(ele),
                                    "good": sum(t["good"] for t in ele[:2]),
                                    "pts": sum(t["ppu"] for t in ele) / len(ele) * sum(t["good"] for t in ele[:2])}
    return out


def _solve(chosen, need, required=()):
    """Pick which stats to search for, K (how many of them a listing must have) and f (each
    minimum as a share of a good roll) so that ANY listing that passes has at least `need`
    points from them: every required stat (equipment filters) at its minimum plus the K weakest
    optional stats at their minimums must add up to `need`.

    A weak stat in the list lowers that guarantee, so the weakest are dropped (down to 3 stats)
    when they stop the search from reaching `need`. Among the choices that work, the broadest
    search wins: the most optional stats (stats minus K), then the smallest K, then the lowest
    minimums. When nothing works (the worn item is already very good), the search asks for
    strong rolls (F_MAX) on 3 of the best stats: the closest thing the market has.
    Returns (stats used, K, f, reachable)."""
    chosen = sorted(chosen, key=lambda t: -t["ppu"] * t["good"])
    req = sum(t["ppu"] * t["good"] for t in required)
    if not chosen:
        if req > 0:
            f = max(F_MIN, need / req)
            return [], 0, min(f, F_MAX), f <= F_MAX
        return [], 0, F_MIN, need <= 0
    best = None
    for n in range(len(chosen), min(3, len(chosen)) - 1, -1):    # never fewer than 3 stats
        use = chosen[:n]
        full = sorted(t["ppu"] * t["good"] for t in use)
        for k in range(min(3, n), n + 1):
            weakest = req + sum(full[:k])
            if weakest <= 0:
                continue
            f = max(F_MIN, need / weakest)
            if f <= F_MAX:
                key = (n - k, -k, -f)
                if best is None or key > best[0]:
                    best = (key, use, k, f)
                break                                   # a bigger K for this n is only narrower
    if best:
        return best[1], best[2], best[3], True
    return chosen, min(3, len(chosen)), F_MAX, False


def build_upgrade_plan(G, C, state, slot, stats, league, margin=None):
    """The search for a better item in this slot. Returns a plan dict:
    {"query": trade API body, "preview": one line for the window, "terms", "musts", "k", "f",
     "need", "reachable", "slot", "category"} or {"error": text}.

    The logic, so that what the trade site lists is likely an upgrade:
    1. Value every stat for this slot with the Gear tab's model (stat_terms).
    2. need = points the worn item is worth over a bare base + UPGRADE margin (UP_PTS, or `margin`).
    3. Must-haves go in an "and" group: Deadeye boots keep at least the worn movement speed;
       an element that would fall below your resistance target without the worn item keeps
       at least the shortfall. Their points count toward `need`.
    4. The best remaining stats (up to 6, at least MIN_TERM_PTS each at a good roll) go in a
       "count" group: at least K of them, each at least f x a good roll, where K and f are set
       so that the K weakest at their minimums still cover the rest of `need` (_solve).
       Weighted sums would be more exact, but the trade site refuses them without a login.
    5. Local defences (ES / evasion / armour on armour pieces) and bow DPS are item properties,
       not mods, so when they make the cut they go in as equipment filters: always required,
       minimum = bare base + f x what two good mods add, and they count in full toward `need`."""
    if slot == "Ring":
        slot = weaker_ring(G, C, state)
    if slot.startswith("Charm"):
        return {"error": "Charms aren't searched on trade; Gear Scout's points don't cover charm mods."}
    if slot not in G.SET_SLOTS:
        return {"error": f"{G.PROF['title']} doesn't wear anything in {slot}."}
    tmpl, base_name, cat, worn = _template(G, C, state, slot)
    if not tmpl or not cat:
        return {"error": f"Can't search for {slot}: no base type known for it."}
    scorer = _scorer(C, state, tmpl, base_name, slot)
    terms = stat_terms(G, C, state, slot, stats, tmpl, base_name, scorer)
    blank = scorer.lines_score([])
    # Scorer scores against the worn set: the worn item itself is 0, a bare base is `blank`.
    # So the worn item's mods are worth -blank, and a listing must bring that plus UP_PTS.
    need = -blank + (G.UP_PTS if margin is None else margin)
    musts = []

    # attack builds (the Deadeye): never trade away movement speed on boots
    if slot == "Boots" and G.K["keep_move_speed"] and worn and worn["stats"].get("move", 0) > 0:
        mv = worn["stats"]["move"]
        t = terms.pop("stat:" + MOVE_PSEUDO, None) or {"ppu": G.W_MOVE, "label": "Movement Speed"}
        musts.append({"id": MOVE_PSEUDO, "min": math.floor(mv), "label": "Movement Speed",
                      "pts": t["ppu"] * math.floor(mv)})

    # resistances: keep what you'd be short of without the worn item
    res_now = G.current_res(state)
    small = []
    if res_now and worn:
        target = G.res_target(state)
        for e in ("Fire", "Cold", "Lightning"):
            r = worn["stats"]["res"].get(e, 0.0)
            short = target - (res_now[e] - r)
            if r > 0 and short > 0:
                lack = math.ceil(min(r, short))
                if lack < RES_MUST_MIN:          # a small gap: easy to make up elsewhere, and a
                    small.append(f"{e} {lack}%")  # must-have here would hide most listings
                    continue
                t = terms.pop("stat:" + RES_PSEUDO[e], None) or {"ppu": G.RES_UNDER}
                musts.append({"id": RES_PSEUDO[e], "min": lack, "label": f"{e} res", "pts": t["ppu"] * lack})

    terms = _merge_res(terms)
    ranked = sorted(terms.values(), key=lambda t: -t["pts"])
    ranked = [t for t in ranked if t["pts"] >= MIN_TERM_PTS][:MAX_TERMS]
    equip = [t for t in ranked if t["kind"] == "equip"]
    chosen = [t for t in ranked if t["kind"] == "stat"]

    # equipment filters are always required, so they count in full toward `need` (see _solve)
    rest = need - sum(m["pts"] for m in musts)
    chosen, k, f, reachable = _solve(chosen, rest, required=equip)
    for t in chosen:
        t["min"] = max(1, int(math.ceil(f * t["good"] - 1e-9)))     # round up: the guarantee holds
    equip_filters = {}
    for t in equip:
        mn = max(1, int(math.ceil(t["offset"] + f * t["good"] - 1e-9)))
        equip_filters[t["id"]] = mn
        musts.append({"equip": t["id"], "kind": "equip", "min": mn, "label": t["label"],
                      "pts": t["ppu"] * max(0.0, mn - t["offset"])})

    query = {"query": {"status": {"option": "available"},
                       "stats": [], "filters": {
                           "type_filters": {"filters": {"category": {"option": cat},
                                                        "rarity": {"option": "nonunique"}}}}},
             "sort": {"price": "asc"}}
    q = query["query"]
    and_filters = [{"id": m["id"], "value": {"min": m["min"]}} for m in musts if "id" in m]
    q["stats"].append({"type": "and", "filters": and_filters})
    if chosen:
        q["stats"].append({"type": "count", "value": {"min": k},
                           "filters": [{"id": t["id"], "value": {"min": t["min"]}} for t in chosen]})
    if equip_filters:
        q["filters"]["equipment_filters"] = {"filters": {kk: {"min": v} for kk, v in equip_filters.items()}}
    lvl = player_level(state)
    if lvl:
        q["filters"]["req_filters"] = {"filters": {"lvl": {"max": lvl}}}

    label = CLASS_LABEL.get(cat, slot)
    parts = [show(m, m["min"]) for m in musts]
    if chosen:
        inner = ", ".join(show(t, t["min"]) for t in chosen)
        parts.append(f"{k} of: {inner}" if k < len(chosen) else inner)
    preview = f"Searching {label}" + (f" for {slot}" if slot.startswith("Ring ") else "") + ": " + \
        ("; ".join(parts) if parts else "any non-unique") + \
        (f"; level {lvl} or lower" if lvl else "") + f"  (league {league})"
    notes = []
    if small:
        notes.append(f"Without your {slot.lower()} you'd be a little under your resistance target "
                     f"({', '.join(small)}); not required here.")
    if not reachable:
        notes.append("Even strong rolls on these stats rarely beat what you wear; these are the closest listings.")
    note = " ".join(notes) or None
    return {"query": query, "preview": preview, "terms": chosen, "musts": musts, "k": k, "f": f, "need": need,
            "reachable": reachable, "slot": slot, "category": cat, "base": base_name, "note": note,
            "ranked": ranked}


def build_base_plan(G, C, base_name, min_ilvl, league, state=None):
    """Search for a white or magic base to craft on: that base type, item level at least
    `min_ilvl`, at most 2 mods (normal or magic), not corrupted, cheapest first."""
    b = C.data()["bases"].get(base_name)
    if not b:
        return {"error": f"Unknown base type {base_name}."}
    query = {"query": {"status": {"option": "available"}, "type": base_name,
                       "stats": [{"type": "and", "filters": [
                           {"id": AFFIX_COUNT, "value": {"max": 2}}]}],
                       "filters": {"type_filters": {"filters": {"rarity": {"option": "nonunique"},
                                                                "ilvl": {"min": int(min_ilvl)}}},
                                   "misc_filters": {"filters": {"corrupted": {"option": "false"}}}}},
             "sort": {"price": "asc"}}
    preview = (f"Searching {base_name}: white or magic, item level {int(min_ilvl)} or higher, "
               f"not corrupted  (league {league})")
    return {"query": query, "preview": preview, "base": base_name, "min_ilvl": int(min_ilvl)}


BASE_RE = re.compile(r"Base: (.+?)(?: \(needs level \d+\))? (?:hits|has) .*can drop at this item level")
FRESH_RE = re.compile(r"NO, START FRESH: a white (.+?) crafted the same way")
BETTER_BASE_RE = re.compile(r"Look for a better base|gets more from \w[\w ]* bases")
FOCUS_RE = re.compile(r"craft on a focus instead")


def base_hint(lines, item, C=None, build=None):
    """From the Crafting tab's lines: (base type, minimum item level) worth buying, or None.
    A better base named under WORTH CRAFTING? wins; START FRESH means the same base, fresh.
    "Look for a better base" / "<build> gets more from <defence> bases" / "craft on a focus
    instead" mean the best base of the right kind at this item level (needs craft as C)."""
    try:
        ilvl = int(re.search(r"Item Level:\s*(\d+)", item.get("raw", "")).group(1))
    except Exception:
        ilvl = 1
    fresh = None
    vague = None
    for text, _tag in lines or []:
        t = (text or "").strip()
        m = BASE_RE.search(t)
        if m:
            return m.group(1), ilvl
        m = FRESH_RE.search(t)
        if m:
            fresh = m.group(1)
        if FOCUS_RE.search(t):
            vague = vague or "Focus"
        elif BETTER_BASE_RE.search(t):
            vague = vague or "same"
    if fresh:
        return fresh, ilvl
    if vague and C is not None:
        try:
            cur = C.find_base(item)
            cls = "Focus" if vague == "Focus" else C.data()["bases"][cur]["c"]
            best = _default_base(C, cls, ilvl, build)
        except Exception:
            best = None
        if best and best != cur:
            return best, ilvl
    return None


# ---------------------------------------------------------------- one click, end to end

def find_upgrade(G, C, state, slot, app_dir, request=None, leagues=None):
    """Plan and run one upgrade search. Worker thread only. Returns the plan with "result"
    ({"id", "total", "url"}) or "error"."""
    w = wait_needed()
    if w > 0:
        return {"error": str(RateLimited(w)), "limited": True}
    try:
        stats = load_stats(app_dir, request=request)
        league = pick_league(app_dir, fetch=leagues)
        plan = build_upgrade_plan(G, C, state, slot, stats, league)
        if plan.get("error"):
            return plan
        plan["league"] = league
        plan["result"] = search(plan["query"], league, request=request)
        return plan
    except RateLimited as ex:
        return {"error": str(ex), "limited": True}
    except TradeError as ex:
        return {"error": str(ex)}


def find_base(G, C, base_name, min_ilvl, app_dir, request=None, leagues=None):
    w = wait_needed()
    if w > 0:
        return {"error": str(RateLimited(w)), "limited": True}
    try:
        league = pick_league(app_dir, fetch=leagues)
        plan = build_base_plan(G, C, base_name, min_ilvl, league)
        if plan.get("error"):
            return plan
        plan["league"] = league
        plan["result"] = search(plan["query"], league, request=request)
        return plan
    except RateLimited as ex:
        return {"error": str(ex), "limited": True}
    except TradeError as ex:
        return {"error": str(ex)}


# ---------------------------------------------------------------- scored upgrades (Mordecai's find_trade_upgrades)
#
# One search built like build_upgrade_plan (the stats worth the most to this build, minimums set so a
# match beats the worn item), then up to MAX_FETCH_CALLS fetches of 10 listings, cheapest first. Each
# listing becomes Ctrl+C item text (to_item_text) and is scored by the Gear tab's own engine against the
# worn set with it swapped in (score_in_slot). What is measured:
#
#   damage_pct  = change of the build's damage model (attack_damage / caster_mult / minion / aura, the
#                 same functions the Gear tab uses) for the whole worn set with the listing swapped in.
#   defense_pct = change of the life + energy shield pool: (change in life x W_LIFE + change in ES x W_ES)
#                 / (character Life x W_LIFE + character ES x W_ES). Character numbers come from the
#                 Path of Building import when there is one (else the build's typical defaults), and the
#                 weights are the build's (ES counts fully for ES builds, life counts 0 for CI).
#   points      = the Gear tab's points for the swap (about 1 point per life, 12+ = UPGRADE).
#
# min_upgrade_pct applies to the slot's primary measure (primary_measure): damage for the weapon slot
# and for a quiver or focus off hand; for every other slot (armour, jewelry, belt, shields) the larger
# of damage_pct and defense_pct. A listing must also be worth more than 0 points overall, so a damage
# gain that costs more than it brings (lost resistances, life) is not offered.

DAMAGE_OFFHANDS = ("quivers", "foci")
CATEGORY_LINE = {}                     # trade category -> the game's "Item Class:" line
for _c, _cat in CATEGORY.items():
    CATEGORY_LINE.setdefault(_cat, _c.title())
# Trade site currency ids -> the names Gear Scout prices (craft.price: prices.json, poe.ninja, defaults)
CURRENCY_NAME = {"exalted": "Exalted Orb", "divine": "Divine Orb", "chaos": "Chaos Orb", "alch": "Orb of Alchemy",
                 "regal": "Regal Orb", "annul": "Orb of Annulment", "transmute": "Orb of Transmutation",
                 "aug": "Orb of Augmentation", "vaal": "Vaal Orb", "chance": "Orb of Chance",
                 "greater-exalted-orb": "Greater Exalted Orb", "perfect-exalted-orb": "Perfect Exalted Orb",
                 "greater-chaos-orb": "Greater Chaos Orb", "perfect-chaos-orb": "Perfect Chaos Orb",
                 "greater-regal-orb": "Greater Regal Orb", "perfect-regal-orb": "Perfect Regal Orb",
                 "fracturing-orb": "Fracturing Orb", "mirror": "Mirror of Kalandra"}
FALLBACK_EX = {"Exalted Orb": 1.0, "Divine Orb": 62.5}     # if no price is known (built-in, 2026-12-12)
MARKUP_RE = re.compile(r"\[([^\]|]*)\|([^\]]*)\]|\[([^\]]*)\]")
MOD_KEYS = (("enchantMods", " (enchant)"), ("runeMods", " (rune)"), ("implicitMods", " (implicit)"))
EXPLICIT_KEYS = (("fracturedMods", " (fractured)"), ("explicitMods", ""), ("desecratedMods", " (desecrated)"),
                 ("craftedMods", " (crafted)"))


def unmark(text):
    """'+48 to maximum [EnergyShield|Energy Shield]' -> '+48 to maximum Energy Shield'."""
    return MARKUP_RE.sub(lambda m: m.group(2) if m.group(2) is not None else m.group(3), str(text or ""))


def _mod_lines(mods, tag=""):
    out = []
    for m in mods or []:
        text = m.get("description") if isinstance(m, dict) else m
        for line in unmark(text).split("\n"):
            line = line.strip()
            if line:
                out.append(line + tag)
    return out


def to_item_text(entry, class_line):
    """One fetched listing ({"item": {...}, "listing": {...}}) as the text the game puts on the clipboard
    with Ctrl+C, so parse_item and the scorer read it exactly like a copied item. Only the item is used:
    nothing about the seller. Returns None for items Gear Scout can't score (unidentified, no base)."""
    it = (entry or {}).get("item") if isinstance(entry, dict) else None
    if not isinstance(it, dict) or it.get("identified") is False:
        return None
    base = unmark(it.get("baseType") or it.get("typeLine") or "").strip()
    if not base:
        return None
    rarity = str(it.get("rarity") or it.get("frameTypeId") or "Rare").strip().title()
    name = unmark(it.get("name") or "").strip()
    head = [f"Item Class: {class_line}", f"Rarity: {rarity}"]
    if rarity == "Magic":
        head.append(unmark(it.get("typeLine") or base))
    elif rarity == "Normal" or not name:
        head.append(base)
    else:
        head += [name, base]
    secs = [head]
    props = []
    for p in it.get("properties") or []:
        vals = [str(v[0]) for v in (p.get("values") or []) if isinstance(v, (list, tuple)) and v]
        pname = unmark(p.get("name") or "").strip()
        if not vals or not pname:
            continue                              # the item class line ("Gloves", "[Bow]")
        if "{0}" in pname:
            for i, v in enumerate(vals):
                pname = pname.replace("{%d}" % i, v)
            props.append(pname)
        else:
            props.append(f"{pname}: {', '.join(vals)}")
    if props:
        secs.append(props)
    req = []
    for r in it.get("requirements") or []:
        vals = [str(v[0]) for v in (r.get("values") or []) if isinstance(v, (list, tuple)) and v]
        if vals:
            rn = unmark(r.get("name") or "")
            req.append(f"{rn} {vals[0]}" if rn == "Level" else f"{vals[0]} {rn}")
    if req:
        secs.append(["Requires: " + ", ".join(req)])
    try:
        secs.append([f"Item Level: {int(it.get('ilvl'))}"])
    except (TypeError, ValueError):
        pass
    for key, tag in MOD_KEYS:
        lines = _mod_lines(it.get(key), tag)
        if lines:
            secs.append(lines)
    explicit = [l for key, tag in EXPLICIT_KEYS for l in _mod_lines(it.get(key), tag)]
    if explicit:
        secs.append(explicit)
    if it.get("corrupted"):
        secs.append(["Corrupted"])
    return "\n--------\n".join("\n".join(s) for s in secs) + "\n"


def listing_price(entry):
    """{"amount", "currency"} of a listing's asking price, or None."""
    pr = (((entry or {}).get("listing") or {}).get("price")) if isinstance(entry, dict) else None
    if not isinstance(pr, dict):
        return None
    try:
        amount = float(pr.get("amount"))
    except (TypeError, ValueError):
        return None
    cur = str(pr.get("currency") or "").strip()
    if not cur or not amount > 0:
        return None
    return {"amount": amount, "currency": cur}


def to_exalted(price, price_ex=None):
    """Approximate price in Exalted Orbs (Gear Scout's prices: prices.json, then poe.ninja, then the
    built-in defaults), or None for a currency it has no price for."""
    if not price:
        return None
    name = CURRENCY_NAME.get(price["currency"], price["currency"])
    each = 0.0
    if price_ex:
        try:
            each = float(price_ex(name) or 0.0)
        except Exception:
            each = 0.0
    if not each > 0:
        each = FALLBACK_EX.get(name, 0.0)
    return round(price["amount"] * each, 2) if each > 0 else None


DAMAGE_CATEGORIES = tuple(CATEGORY[c] for c in DAMAGE_OFFHANDS)


def primary_measure(G, slot, category=None):
    """"damage" for the weapon slot and a quiver or focus off hand; "best" (the larger of damage and
    defense) for every other slot, shields and bucklers included. category: the trade category being
    searched (decides the off hand); without it, every off-hand class the build uses must be a quiver
    or focus."""
    K = getattr(G, "K", None) or {}
    if slot == G.PROF["weapon"]:
        return "damage"
    if slot == G.PROF["offhand"]:
        if category:
            return "damage" if category in DAMAGE_CATEGORIES else "best"
        classes = [c for c in (K.get("offhand_classes") or []) if c not in K.get("wrong_offhand", ())]
        if classes and all(c in DAMAGE_OFFHANDS for c in classes):
            return "damage"
    return "best"


def _guess_category(G, state, slot, item_class=None):
    """The category a search for this slot will use (before the plan is built)."""
    if item_class and item_class in WEAPON_CLASS_INFO:
        return WEAPON_CLASS_INFO[item_class][2]
    raw = (state.get("equipped") or {}).get(slot)
    worn = G.parse_item(raw) if raw else None
    if worn and not G.is_wrong_offhand(worn):
        return CATEGORY.get(worn["class"].lower())
    line = slot_class(G, slot)[0]
    return CATEGORY.get(line.lower()) if line else None


def defense_pool(G):
    """The life + ES pool defense_pct is measured against (weighted the way the build values them)."""
    return max(0.0, G.CHAR.get("Life", 0.0)) * G.W_LIFE + max(0.0, G.CHAR.get("EnergyShield", 0.0)) * G.W_ES


def score_in_slot(G, state, item, slot):
    """Score one parsed item in one slot (Ring 1 / Ring 2 for rings) with the Gear tab's engine.
    Returns {"damage_pct", "defense_pct", "points", "verdict", "warnings", "life", "es"} or None when
    the item doesn't go in that slot."""
    if not item or not G.is_build_gear(item):
        return None
    cur = G.worn_set(state)
    if item["slot"] == "Ring":
        if slot not in ("Ring 1", "Ring 2"):
            return None
        old, new = cur.get(slot), dict(cur, **{slot: item})
    else:
        if item["slot"] != slot:
            return None
        _cur, trials = G.trial_sets(item, state)
        _lab, old, new = trials[0]
    target, base, res_now = G.res_target(state), G.gear_base_res(state), G.current_res(state)
    pts, dmg_pct, pa, pb, _parts = G.compare_sets(cur, new, base, target)
    warn = G._swap_warnings(item, item["slot"], old, pa, pb, res_now, target)
    d_life, d_es = pb["life"] - pa["life"], pb["es"] - pa["es"]
    pool = defense_pool(G)
    def_pct = 100.0 * (d_life * G.W_LIFE + d_es * G.W_ES) / pool if pool > 0 else 0.0
    return {"damage_pct": round(dmg_pct, 1), "defense_pct": round(def_pct, 1), "points": round(pts, 1),
            "verdict": G._swap_word(pts, warn), "warnings": warn, "life": round(d_life), "es": round(d_es)}


def upgrade_pct(score, measure):
    return score["damage_pct"] if measure == "damage" else max(score["damage_pct"], score["defense_pct"])


def rank(rows, min_pct, measure, sort="upgrade", max_price_ex=None, up_pts=12.0):
    """Listings that clear the bar, best first. rows: dicts with a "score" and "price_ex".
    The bar: upgrade_pct >= min_pct on the slot's primary measure, points > 0, and (with a budget)
    an exalted price at or under it. sort "upgrade": biggest upgrade_pct first, cheaper first on ties;
    "value": upgrade_pct per exalted (a price under 1 ex counts as 1 ex; unknown prices last).
    min_pct 0: Gear Scout's own verdict decides (points >= up_pts, an UPGRADE), since a slot judged on
    life/ES can be a big upgrade in points (+100 life) and still a small % of the whole pool. Slots judged on
    either measure rank by points: that's the full verdict (resistances, attributes, life together)."""
    keep = []
    for r in rows:
        s = r.get("score")
        if not s or s["points"] <= 0:
            continue
        if (min_pct > 0 and upgrade_pct(s, measure) < min_pct) or (min_pct <= 0 and s["points"] < up_pts):
            continue
        if max_price_ex is not None and r.get("price_ex") is not None and r["price_ex"] > max_price_ex:
            continue
        keep.append(r)
    big = float("inf")
    if sort == "value":
        keep.sort(key=lambda r: (r.get("price_ex") is None,
                                 -upgrade_pct(r["score"], measure) / max(r.get("price_ex") or 1.0, 1.0),
                                 r.get("price_ex") if r.get("price_ex") is not None else big))
    elif measure != "damage":
        keep.sort(key=lambda r: (-r["score"]["points"], r.get("price_ex") if r.get("price_ex") is not None else big))
    else:
        keep.sort(key=lambda r: (-upgrade_pct(r["score"], measure),
                                 r.get("price_ex") if r.get("price_ex") is not None else big))
    return keep


def pct_margin(G, slot, min_pct, category=None):
    """Points the search asks a listing to beat the worn item by, from min_upgrade_pct: the points
    that much more damage is worth (DMG_PTS per 1% more, compounded), or for slots judged on either
    measure the smaller of that and the points that much more life/ES is worth. Three quarters of it,
    so the search stays a little broader than the bar the scored listings must clear."""
    if min_pct <= 0:
        return G.UP_PTS
    dmg = G.DMG_PTS * 100 * math.log(1 + min_pct / 100.0)
    if primary_measure(G, slot, category) != "damage":
        pool = defense_pool(G) * getattr(G, "DEF_SCALE", 1.0)
        if pool > 0:
            dmg = min(dmg, pool * min_pct / 100.0)
    return max(G.UP_PTS, 0.75 * dmg)


def _short_mods(item, n=6):
    return [m if len(m) <= 70 else m[:67] + "..." for m in item["mods"][:n]]


def _price_text(price):
    if not price:
        return "no price"
    a = price["amount"]
    return f"{a:g} {price['currency']}"


def listing_stats(entry):
    """{trade stat id: value} for a fetched listing's explicit mods; an 'Adds # to #' line counts as the
    average, like the trade site's own stat filter."""
    out = {}
    it = (entry or {}).get("item") or {}
    mods = it.get("explicitMods") or []
    pairs = []                                     # (stat id, mod text)
    for m in mods:
        if isinstance(m, dict) and str(m.get("hash", "")).startswith("stat."):
            pairs.append((m["hash"][5:], str(m.get("description", ""))))
    if not pairs:                                  # plain-text mods: the ids are in extended.hashes
        for sid, idx in ((it.get("extended") or {}).get("hashes") or {}).get("explicit") or []:
            for i in idx or []:
                if isinstance(i, int) and 0 <= i < len(mods) and isinstance(mods[i], str):
                    pairs.append((sid, mods[i]))
    for sid, text in pairs:
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", re.sub(r"\[[^\]|]*\|([^\]]*)\]", r"\1", text))]
        if nums:
            out[sid] = out.get(sid, 0.0) + sum(nums) / len(nums)
    return out


def top_query(query, top_entries, key_ids=()):
    """A search that shows the top listings and little else. Over the build's key stats (the ones the
    upgrade search used): each at the lowest value any top listing has it, and at least as many of them as
    the top listing with the fewest; the weapon's DPS at least the lowest top DPS; and a price cap in their
    currency. Without key stats, the stats all of them share. None when there is nothing to filter on."""
    stats = [listing_stats(e) for e in top_entries]
    if not stats or not all(stats):
        return None
    q = json.loads(json.dumps(query))
    qq = q["query"]
    keys = [k for k in dict.fromkeys(key_ids) if any(k in s for s in stats)]
    if keys:
        need = min(sum(1 for k in keys if k in s) for s in stats)
        filters = [{"id": k, "value": {"min": math.floor(min(s[k] for s in stats if k in s))}} for k in keys]
        if need < 1:
            return None
        qq["stats"] = [{"type": "count", "value": {"min": need}, "filters": filters}]
    else:
        shared = set(stats[0]).intersection(*stats[1:])
        filters = [{"id": sid, "value": {"min": math.floor(min(s[sid] for s in stats))}}
                   for sid in sorted(shared) if min(s[sid] for s in stats) >= 1]
        if not filters:
            return None
        qq["stats"] = [{"type": "and", "filters": filters}]
    dps = [((e.get("item") or {}).get("extended") or {}).get("dps") for e in top_entries]
    if all(isinstance(d, (int, float)) and d > 0 for d in dps):
        qq["filters"]["equipment_filters"] = {"filters": {"dps": {"min": math.floor(min(dps))}}}
        q["sort"] = {"dps": "desc"}                # the strongest first: the best listings lead the page
    else:
        qq["filters"].pop("equipment_filters", None)
    prices = [listing_price(e) for e in top_entries]
    if all(prices) and len({p["currency"] for p in prices}) == 1:
        qq["filters"]["trade_filters"] = {"filters": {"price": {
            "max": math.ceil(max(p["amount"] for p in prices)), "option": prices[0]["currency"]}}}
    else:
        qq["filters"].pop("trade_filters", None)
    return q


ITEM_MOD_KEYS = ("implicitMods", "explicitMods", "fracturedMods", "enchantMods", "runeMods", "desecratedMods")


def item_stats(entry):
    """{trade stat id: value} for every mod a fetched listing shows with its stat id (implicit, explicit,
    fractured, enchant/rune, desecrated); plain-text explicit mods fall back to listing_stats."""
    out = {}
    it = (entry or {}).get("item") or {}
    for key in ITEM_MOD_KEYS:
        for m in it.get(key) or []:
            if not (isinstance(m, dict) and str(m.get("hash", "")).startswith("stat.")):
                continue
            text = re.sub(r"\[[^\]|]*\|([^\]]*)\]", r"\1", str(m.get("description", "")))
            nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", text)]
            if nums:
                sid = m["hash"][5:]
                out[sid] = out.get(sid, 0.0) + sum(nums) / len(nums)
    for sid, v in listing_stats(entry).items():
        out.setdefault(sid, v)
    return out


def item_query(query, entry):
    """A search that finds this one listing and nothing else, so the player doesn't hunt for it among
    thousands (Scott, 2026-12-13): its base (its name too when unique), every mod at its listed value, the
    same level cap and category, and at most its price in its currency. None when it shows no stat ids."""
    it = (entry or {}).get("item") or {}
    stats = item_stats(entry)
    if not stats or not it.get("baseType"):
        return None
    q = json.loads(json.dumps(query))
    qq = q["query"]
    qq["type"] = it["baseType"]
    if str(it.get("rarity", "")).lower() == "unique" and it.get("name"):
        qq["name"] = it["name"]
    filters = []
    for sid, v in stats.items():
        filters.append({"id": sid, "value": {"min": math.floor(v)} if v >= 0 else {"max": math.ceil(v)}})
    qq["stats"] = [{"type": "and", "filters": filters}]
    flt = qq.setdefault("filters", {})
    flt.pop("equipment_filters", None)
    tf = (flt.get("type_filters") or {}).get("filters") or {}
    tf.pop("rarity", None)                       # the base and mods already pin it down
    dps = (it.get("extended") or {}).get("dps")
    if isinstance(dps, (int, float)) and dps > 0:
        flt["equipment_filters"] = {"filters": {"dps": {"min": math.floor(dps)}}}
    price = listing_price(entry)
    if price:
        flt["trade_filters"] = {"filters": {"price": {"max": math.ceil(price["amount"]),
                                                      "option": price["currency"]}}}
    else:
        flt.pop("trade_filters", None)
    q["sort"] = {"price": "asc"}
    return q


def item_link(query, entry, league, request=None, clock=time.time, sleep=time.sleep):
    """Run item_query: {"name", "url", "shows"} (shows = how many listings the link opens, 1 when only this
    one), or None when it can't be made or the site asks to wait too long."""
    q = item_query(query, entry)
    if not q:
        return None
    try:
        w = wait_needed(clock())
        if w > MAX_SLEEP:
            return None
        if w > 0:
            sleep(w)
        tr = search(q, league, request=request, now=clock())
    except (RateLimited, TradeError):
        return None
    it = entry.get("item") or {}
    return {"name": it.get("name") or it.get("baseType"), "url": tr["url"], "shows": tr["total"]}


def broad_query(plan, q):
    """One broad search: this slot, level and budget, any of the build's useful stats at a fair roll
    (half a good roll), must-haves kept, cheapest first. Gear Scout then scores every listing itself and
    filters on its side: one search instead of several keeps clear of the trade site's rate limits."""
    b = json.loads(json.dumps({"query": q, "sort": {"price": "asc"}}))
    b["query"]["filters"].pop("equipment_filters", None)
    musts = [{"id": m["id"], "value": {"min": m["min"]}} for m in plan.get("musts", []) if "id" in m]
    terms = [t for t in plan.get("ranked") or [] if t.get("id") and t["kind"] == "stat"]
    stats = [{"type": "and", "filters": musts}] if musts else []
    if terms:
        stats.append({"type": "count", "value": {"min": 1}, "filters": [
            {"id": t["id"], "value": {"min": max(1, math.floor(0.5 * t["good"]))}} for t in terms]})
    b["query"]["stats"] = stats
    return b


def _slim_entry(e):
    """What the cache keeps of a listing: the item and its price, never the seller."""
    pr = ((e.get("listing") or {}).get("price")) if isinstance(e, dict) else None
    return {"id": e.get("id"), "item": e.get("item"), "listing": {"price": pr} if pr else {}}


def cached_listings(app_dir, key, now):
    doc = _read_cache(app_dir)
    hit = doc.get(key)
    if isinstance(hit, dict) and now - float(hit.get("at", 0)) < LISTINGS_TTL:
        return hit
    return None


def _read_cache(app_dir):
    try:
        with open(os.path.join(app_dir, LISTINGS_FILE), encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def store_listings(app_dir, key, now, url, total, entries, cap=None):
    doc = {k: v for k, v in _read_cache(app_dir).items()
           if isinstance(v, dict) and now - float(v.get("at", 0)) < LISTINGS_TTL}
    doc[key] = {"at": now, "url": url, "total": total, "cap": cap, "entries": [_slim_entry(e) for e in entries]}
    path = os.path.join(app_dir, LISTINGS_FILE)
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(doc, f)
        os.replace(path + ".tmp", path)
    except OSError:
        pass


# Words players use -> the trade site's wording (matched as whole words, before the stat list is searched)
STAT_WORDS = {"res": "resistance", "resist": "resistance", "resists": "resistance", "resistances": "resistance",
              "ms": "movement speed", "movespeed": "movement speed", "armor": "armour",
              "es": "energy shield", "hp": "life", "crit": "critical", "inc": "increased",
              "dmg": "damage", "ele": "elemental", "str": "strength", "dex": "dexterity",
              "int": "intelligence", "acc": "accuracy", "proj": "projectile", "slots": "slot",
              "charms": "charm", "lvl": "level", "levels": "level", "skill": "skills"}
FILLER = {"%", "to", "of", "your", "has", "total", "global", "local", "maximum", "a", "the", "with", "an"}
OFF_TOPIC = {"map", "maps", "monster", "monsters", "expedition", "allocates", "forgemark", "area", "areas",
             "waystone", "tablet", "ritual", "delirium", "breach", "abyss", "boss", "bosses", "sanctum"}
# The item's own totals (equipment filters) for armour and weapons
EQUIP_WORDS = {("armour",): "ar", ("evasion",): "ev", ("evasion", "rating"): "ev", ("energy", "shield"): "es",
               ("dps",): "dps", ("total", "dps"): "dps", ("physical", "dps"): "pdps", ("pdps",): "pdps",
               ("elemental", "dps"): "edps", ("edps",): "edps", ("attacks", "per", "second"): "aps",
               ("aps",): "aps"}
EQUIP_TEXT = {"ar": "Armour", "ev": "Evasion Rating", "es": "Energy Shield", "dps": "DPS",
              "pdps": "Physical DPS", "edps": "Elemental DPS", "aps": "Attacks per Second"}


def _stat_words(text):
    t = norm_text(text).replace("#", " ")
    t = re.sub(r"\ball (ele |elemental )?res(ist(ance)?s?)?\b", "all elemental resistances", t)
    words = []
    for w in re.findall(r"[a-z%]+", t):
        words += STAT_WORDS.get(w, w).split()
    return words


def _plain(text):
    return re.sub(r"\s*\((local|global)\)", "", text.lower()).replace("has ", "").strip()


def same_stat_ids(idx, sid):
    """Every explicit or implicit id with the same wording as this one ('Has # Charm Slot' is a base
    implicit on one belt and a mod on another): the item matches if any of them does."""
    if sid.startswith(("pseudo.", "equip.")) or not idx.has(sid):
        return [sid]
    want, loc = _plain(idx.texts[sid]), "(local)" in idx.texts[sid].lower()   # a weapon's own attack speed
    return [sid] + [i for i, t in idx.texts.items()                           # isn't the global one
                    if i != sid and not i.startswith("pseudo.") and _plain(t) == want
                    and ("(local)" in t.lower()) == loc]


def resolve_stat(idx, text, local=False, equip=False):
    """The trade stat id for a stat as a player names it ("lightning res", "+# to maximum Life",
    "2 charm slots", "armour", or a stat id). Returns (id, the site's text) or (None, [close matches]).
    Totals (pseudo stats) win, so "lightning res" also counts an all-resistances mod; then explicit mods,
    then implicits. local: the item is a weapon or armour piece, so "(Local)" mods are the ones meant, and
    equip: "armour", "dps"... mean the item's own total (returned as "equip.<id>").
    A name that fits several different stats about equally well is ambiguous: no guess."""
    text = (text or "").strip()
    if text in PSEUDO_TEXT or idx.has(text):
        return text, PSEUDO_TEXT.get(text) or idx.texts[text]
    if text.startswith("equip.") and text[6:] in EQUIP_TEXT:
        return text, EQUIP_TEXT[text[6:]]
    t = norm_text(text)
    for cand in (t, "#" + t, "# " + t):
        if cand in PSEUDO:
            return PSEUDO[cand], PSEUDO_TEXT[PSEUDO[cand]]
    if "#" in t:
        sid = idx.explicit(text, local=local)
        if sid:
            return sid, idx.texts[sid]
    want = [w for w in _stat_words(text) if w not in FILLER]
    if equip and tuple(want) in EQUIP_WORDS:
        eid = EQUIP_WORDS[tuple(want)]
        return "equip." + eid, EQUIP_TEXT[eid]
    want = set(want)
    if not want:
        return None, []
    pool = dict(PSEUDO_TEXT)
    pool.update(idx.texts)
    order = {"pseudo": 0, "explicit": 1, "implicit": 2}
    hits = []
    for sid, stext in pool.items():
        words = set(_stat_words(stext))
        if not want <= words or (words & OFF_TOPIC) - want:
            continue
        is_local = "(local)" in stext.lower()
        hits.append((len(words - want - FILLER), order.get(sid.split(".")[0], 3), is_local != local,
                     len(stext), sid, stext))
    if not hits:
        return None, []
    hits.sort()
    best = hits[0]
    rivals = [h for h in hits[1:] if h[:3] == best[:3] and _plain(h[5]) != _plain(best[5])]
    if rivals:
        seen, close = set(), []
        for h in hits:
            if h[5] not in seen:
                seen.add(h[5])
                close.append(h[5])
        return None, close[:6]
    return best[4], best[5]


def exact_query(base, wants, idx, local=False):
    """The search for an item with exactly these stats, every one required. wants: [{"stat", "min"?, "max"?}]
    (a number in the stat's own words is its minimum when no min is given: "2 charm slots").
    Returns (query, [{"asked", "searched", "min"?, "max"?}], problems): problems lists the stats that couldn't
    be matched, with close matches, and then nothing should be searched."""
    q = json.loads(json.dumps(base))
    filt = q["query"]["filters"]
    filt.pop("equipment_filters", None)
    (filt.get("type_filters") or {}).get("filters", {}).pop("rarity", None)
    stat_f, equip_f, matched, problems, any_of = [], {}, [], [], []
    for w in wants or []:
        asked = str(w.get("stat", ""))
        sid, found = resolve_stat(idx, asked, local=local, equip=local)
        if not sid:
            problems.append({"stat": asked, "close_matches": found})
            continue
        value = {k: float(w[k]) for k in ("min", "max") if w.get(k) is not None}
        if not value and not sid.startswith("equip."):
            n = re.findall(r"-?\d+(?:\.\d+)?", asked)
            if len(n) == 1 and asked.strip() not in PSEUDO_TEXT and not idx.has(asked.strip()):
                value = {"min": float(n[0])}
        if sid.startswith("equip."):
            equip_f[sid[6:]] = value
        else:
            ids = same_stat_ids(idx, sid)
            if len(ids) == 1:
                stat_f.append({"id": sid, "value": value} if value else {"id": sid})
            else:
                any_of.append({"type": "count", "value": {"min": 1},
                               "filters": [{"id": i, "value": value} if value else {"id": i} for i in ids]})
        matched.append({"asked": asked, "searched": found, **value})
    q["query"]["stats"] = ([{"type": "and", "filters": stat_f}] if stat_f else []) + any_of
    if equip_f:
        filt["equipment_filters"] = {"filters": equip_f}
    q["sort"] = {"price": "asc"}
    return q, matched, problems


def run_search(query, league, app_dir, request=None, clock=time.time, sleep=time.sleep,
               max_fetch_calls=MAX_FETCH_CALLS):
    """One search and up to max_fetch_calls fetches, paced by the site's headers; listings reused from the
    cache for LISTINGS_TTL (the key ignores the price cap, which moves with the chaos rate; a cache made
    with a smaller budget isn't reused). Returns {"entries", "stopped", "url", "total_listed", "searches",
    "from_cache"?}. Raises RateLimited when the search itself has to wait too long."""
    cap = (((query["query"]["filters"].get("trade_filters") or {}).get("filters") or {}).get("price") or {}).get("max")
    keyq = json.loads(json.dumps(query))
    keyq["query"]["filters"].pop("trade_filters", None)
    key = league + "|" + json.dumps(keyq, sort_keys=True)
    hit = cached_listings(app_dir, key, clock())
    if hit and hit.get("cap") is not None and (cap is None or float(hit["cap"]) < float(cap) * 0.95):
        hit = None
    if hit:
        entries = list(hit.get("entries") or [])
        return {"entries": entries, "stopped": None, "url": hit.get("url"),
                "total_listed": hit.get("total", len(entries)), "searches": 0,
                "from_cache": f"listings from {int((clock() - hit['at']) // 60)} min ago (no new requests)"}
    w = wait_needed(clock())
    if w > MAX_SLEEP:
        raise RateLimited(w)
    if w > 0:
        sleep(w)
    res = search(query, league, request=request, now=clock())
    entries, stopped = [], None
    ids = res["ids"][:max_fetch_calls * FETCH_IDS]
    for i in range(0, len(ids), FETCH_IDS):
        w = fetch_wait_needed(clock())
        if w > MAX_SLEEP:
            stopped = f"stopped after {len(entries)} listings: {RateLimited(w)}"
            break
        if w > 0:
            sleep(w)
        try:
            entries += fetch(ids[i:i + FETCH_IDS], res["id"], request=request, now=clock())
        except RateLimited as ex:
            stopped = f"stopped after {len(entries)} listings: {ex}"
            break
    if entries and not stopped:
        store_listings(app_dir, key, clock(), res["url"], res["total"], entries, cap)
    return {"entries": entries, "stopped": stopped, "url": res["url"], "total_listed": res["total"],
            "searches": 1}


def at_level(state, level):
    """A copy of the state as if the character were this level (searching for gear to use later)."""
    st = json.loads(json.dumps(state))
    pob = st.get("pob") if isinstance(st.get("pob"), dict) else {}
    pob["level"] = int(level)
    st["pob"] = pob
    return st


def find_scored_upgrades(G, C, state, slot, app_dir, *args, **kw):
    """find_scored_upgrades with the trade site's pacing shared across processes (trade_limits.json)."""
    load_limits(app_dir)
    try:
        return _find_scored_upgrades(G, C, state, slot, app_dir, *args, **kw)
    finally:
        save_limits(app_dir)


def _find_scored_upgrades(G, C, state, slot, app_dir, min_pct=10.0, max_price_ex=None, item_class=None,
                         limit=8, sort="upgrade", request=None, leagues=None, price_ex=None,
                         clock=time.time, sleep=time.sleep, max_fetch_calls=MAX_FETCH_CALLS,
                         level=None, top_n=3, exact=None, base_type=None, pick_link=True):
    """Search the trade site for this slot and score every listing fetched. Worker thread only.
    level: search for gear usable at that character level (default: the imported PoB level).
    top_n: also make a second search link that shows just the best top_n listings (0 = none).
    pick_link: also make "item_link", a search that opens only the best listing (one more search).
    "_pick_entries" (the shown listings, raw) and "_pick_query" let a caller make another listing's link
    with item_link(); strip both before showing the result to anyone.
    exact: [{"stat", "min"?, "max"?}] searches for an item with every one of these stats instead of an
    upgrade hunt: the trade site does the filtering, across all listings, and every match is shown, scored
    (base_type narrows it to one base). A stat that can't be matched stops the search with close matches.
    Returns {"slot", "league", "url", "measure", "checked", "matching", "results": [...], "top_link"?, ...}
    or {"error", "limited"?}. Listings carry only item data and the price: never the seller."""
    if level:
        state = at_level(state, level)
    if slot == "Ring":
        slot = weaker_ring(G, C, state)
    w = wait_needed(clock())
    if w > MAX_SLEEP:
        return {"error": str(RateLimited(w)), "limited": True}
    try:
        stats = load_stats(app_dir, request=request)
        league = pick_league(app_dir, fetch=leagues)
        guess = _guess_category(G, state, slot, item_class) if slot in G.SET_SLOTS else None
        plan = build_upgrade_plan(G, C, state, slot, stats, league, margin=pct_margin(G, slot, min_pct, guess))
        if plan.get("error"):
            return plan
        slot = plan["slot"]
        q = plan["query"]["query"]
        cat = plan["category"]
        if item_class:
            info = WEAPON_CLASS_INFO.get(item_class)
            allowed = set(G.K["main_classes"] if slot == G.PROF["weapon"] else
                          G.K["offhand_classes"] if slot == G.PROF["offhand"] else ())
            if not info or item_class not in allowed:
                return {"error": f"{item_class} isn't an item class {G.PROF['title']} uses in {slot}."
                                 + (f" Classes there: {', '.join(sorted(allowed))}." if allowed else "")}
            cat = info[2]
            q["filters"]["type_filters"]["filters"]["category"]["option"] = cat
        if max_price_ex is not None:
            # no "option": the trade site reads the price box as Chaos Orb equivalent (checked 2026-12-13:
            # "max 3" listed 3 chaos items), so the budget in exalted is turned into chaos
            chaos_ex = to_exalted({"amount": 1.0, "currency": "chaos"}, price_ex)
            cap = round(max_price_ex / chaos_ex, 2) if chaos_ex else max_price_ex
            q["filters"]["trade_filters"] = {"filters": {"price": {"max": max(cap, 0.01)}}}
        measure = primary_measure(G, slot, cat)
        out = {"slot": slot, "league": league, "measure": measure, "searched_for": plan["preview"]}
        if plan.get("note"):
            out["search_note"] = plan["note"]
        if exact:
            if base_type:
                q["type"] = base_type
            query, matched, problems = exact_query({"query": q}, exact, stats,
                                                   local=not cat.startswith("accessory."))
            if problems:
                return {"error": "Couldn't match " + ", ".join(repr(p["stat"]) for p in problems)
                                 + " to a trade stat, so nothing was searched. Name it as the item shows it.",
                        "unmatched": problems, "matched": matched}
            out.update(searched_for="exact: " + "; ".join(
                f"{m['searched']} {m.get('min', '')}{'-' + str(m['max']) if 'max' in m else '+' if 'min' in m else ''}"
                for m in matched), exact=matched)
        else:
            query = broad_query(plan, q)
        got = run_search(query, league, app_dir, request, clock, sleep, max_fetch_calls)
        entries, stopped = got.pop("entries"), got.pop("stopped")
        out.update(got)
    except RateLimited as ex:
        return {"error": str(ex), "limited": True}
    except TradeError as ex:
        return {"error": str(ex)}

    class_line = CATEGORY_LINE.get(cat, "")
    rows, skipped = [], 0
    for e in entries:
        text = to_item_text(e, class_line)
        item = G.parse_item(text) if text else None
        score = score_in_slot(G, state, item, slot) if item else None
        if not score:
            skipped += 1
            continue
        price = listing_price(e)
        rows.append({"item": item, "score": score, "price": price, "price_ex": to_exalted(price, price_ex),
                     "entry": e})
    if exact:                       # the site already filtered: show every match, scored, not only upgrades
        big = float("inf")
        good = sorted(rows, key=lambda r: (r.get("price_ex") if r.get("price_ex") is not None else big)
                      if sort == "price" else (-r["score"]["points"] if measure != "damage"
                                               else -upgrade_pct(r["score"], measure)))
        # the site capped the price by its own currency rates; a match it let through that costs more at
        # Gear Scout's (poe.ninja) rates is still shown, marked, since the player asked for this item
    else:
        good = rank(rows, min_pct, measure, sort, max_price_ex, up_pts=getattr(G, "UP_PTS", 12.0))
    worn = G.parse_item(state["equipped"][slot]) if state["equipped"].get(slot) else None
    out.update(compared_with=(worn["name"] if worn else f"nothing ({slot} is empty in Gear Scout)"),
               checked=len(rows), matching=len(good), min_upgrade_pct=min_pct, sort=sort)
    if skipped:
        out["not_scored"] = skipped
    if stopped:
        out["note"] = stopped
    results = []
    for r in good[:max(1, min(int(limit), 10))]:
        it, s = r["item"], r["score"]
        row = {"name": it["name"], "base": it["base"], "item_level": it.get("ilvl"),
               "price": _price_text(r["price"]), "price_ex": r["price_ex"],
               "upgrade_pct": round(upgrade_pct(s, measure), 1), "damage_pct": s["damage_pct"],
               "defense_pct": s["defense_pct"], "points": s["points"], "verdict": s["verdict"],
               "mods": _short_mods(it)}
        if s["life"] or s["es"]:
            row["life_es_change"] = f"{s['life']:+d} life, {s['es']:+d} ES"
        if s["warnings"]:
            row["warnings"] = s["warnings"]
        if exact and max_price_ex is not None and r.get("price_ex") is not None and r["price_ex"] > max_price_ex:
            row["over_budget"] = (f"about {r['price_ex']:g} ex at poe.ninja prices (the trade site counts it "
                                  f"under {max_price_ex:g} ex)")
        results.append(row)
    out["results"] = results
    if level:
        out["for_level"] = int(level)
    # the pick's own link: a search that opens only the first listing (Scott: "identify the item, then set up
    # a search that will return only that item"). Others on request with item_link(out["_pick_query"], ...).
    out["_pick_entries"] = [r["entry"] for r in good[:len(results)]]
    out["_pick_query"] = query
    if results and pick_link and (len(good) > 1 or (out.get("total_listed") or 0) > 1):
        il = item_link(query, good[0]["entry"], league, request, clock, sleep)
        if il:
            out["item_link"] = dict(il, rank=1)
    key_ids = [f["id"] for grp in plan["query"]["query"].get("stats", []) for f in grp.get("filters", [])
               if f.get("id")]
    tq = top_query(plan["query"], [r["entry"] for r in good[:top_n]], key_ids) \
        if top_n and len(good) >= 2 and not exact else None   # an exact search is its own link
    if tq:
        try:
            w = wait_needed(clock())
            if w <= MAX_SLEEP:
                if w > 0:
                    sleep(w)
                tr = search(tq, league, request=request, now=clock())
                out["top_link"] = {"url": tr["url"], "shows": tr["total"],
                                   "best": [r["item"]["name"] for r in good[:top_n]]}
        except (RateLimited, TradeError):
            pass
    if exact and not results:
        out["advice"] = ("No listing has all of these stats" + (f" at {max_price_ex:g} ex or less"
                         if max_price_ex is not None else "") + ". Lower a minimum or drop one stat.")
    elif not results:
        out["advice"] = (f"None of the {len(rows)} listings checked is a {min_pct:g}%+ upgrade"
                         + (f" at {max_price_ex:g} ex or less" if max_price_ex is not None else "")
                         + ". Try a lower min_upgrade_pct" + (" or a higher max_price_exalted." if max_price_ex
                                                              is not None else ", or open the search link."))
    return out
