"""
Live currency prices for the Crafting tab, from poe.ninja (Path of Exile 2 currency exchange).

- Runs in a background thread; nothing here ever blocks the window or raises into the app.
- Only HTTPS GET requests to poe.ninja and www.pathofexile.com (league list), with a plain
  User-Agent and nothing about the player in them.
- Results are cached in prices_live_cache.json next to the script and refreshed when older
  than an hour. Every price is converted to Exalted Orbs.
- craft.py decides what wins: a price the player set in prices.json, then these live prices,
  then the built-in defaults.
"""
import json
import os
import statistics
import threading
import time
import urllib.parse
import urllib.request

CACHE_FILE = "prices_live_cache.json"
LEAGUE_DEFAULT = "Conquerors of Wraeclast"   # 1.0 softcore trade league
MAX_AGE = 3600                                # seconds before the cache is refreshed
RETRY_AFTER = 300                             # seconds before trying again after a failed fetch
TIMEOUT = 8                                   # seconds per request
USER_AGENT = "PoE2-Gear-Scout"
ALLOWED_HOSTS = ("poe.ninja", "www.pathofexile.com")

NINJA_URL = "https://poe.ninja/poe2/api/economy/exchange/current/overview?league={league}&type={type}"
LEAGUES_URL = "https://www.pathofexile.com/api/trade2/data/leagues"

# poe.ninja "type" values that hold something the crafting advisor prices.
TYPES = (
    "Currency",      # orbs (Transmutation ... Perfect Exalted, Annulment, Fracturing)
    "Essences",      # every essence tier, plus Hysteria / Delirium / Horror / Insanity / the Breach
    "Ritual",        # omens
    "Abyss",         # abyssal bones (Gnawed / Preserved / Ancient Jawbone, Rib, Collarbone)
    "Breach",        # catalysts
    "Expedition",    # fluxes
    "Verisium",      # alloys (Runes of Aldur)
)

# poe.ninja name -> the name craft.py uses, where they differ. Everything else is used as is
# (craft.py looks names up exactly as the game spells them).
NAME_MAP = {}

# Generic keys craft.py falls back on for names it has no exact price for.
# key -> (how to pick the items it covers, from the live names)
ESSENCE_TIERS = ("Lesser", "Greater", "Perfect")
CORRUPTED_ESSENCES = ("Essence of Hysteria", "Essence of Delirium", "Essence of Horror",
                      "Essence of Insanity", "Essence of the Breach", "Essence of the Abyss")


def _essence_tier(name):
    """'Lesser Essence' / 'Essence' / 'Greater Essence' / 'Perfect Essence', or None."""
    if "Essence" not in name or name in CORRUPTED_ESSENCES:
        return None
    for t in ESSENCE_TIERS:
        if name.startswith(t + " Essence"):
            return t + " Essence"
    return "Essence" if name.startswith("Essence of") else None


# ---------------------------------------------------------------- parsing

def parse_overview(doc):
    """One poe.ninja exchange overview response -> {item name: price in Exalted Orbs}.

    Shape (checked live, 2026-12-12):
      {"core": {"primary": "divine", "rates": {"exalted": 62.5, "chaos": 16.9}, "items": [...]},
       "lines": [{"id": "alch", "primaryValue": 0.0087, "volumePrimaryValue": 90.7, ...}, ...],
       "items": [{"id": "alch", "name": "Orb of Alchemy", ...}, ...]}
    primaryValue is in the core's primary currency (Divine Orbs); rates.exalted is how many
    Exalted Orbs one primary is worth."""
    out = {}
    if not isinstance(doc, dict):
        return out
    core = doc.get("core") or {}
    primary = core.get("primary", "divine")
    if primary == "exalted":
        rate = 1.0
    else:
        try:
            rate = float((core.get("rates") or {})["exalted"])
        except (KeyError, TypeError, ValueError):
            return out
    if not rate > 0:
        return out
    names = {}
    for it in doc.get("items") or []:
        if isinstance(it, dict) and it.get("id") and it.get("name"):
            names[it["id"]] = it["name"]
    for line in doc.get("lines") or []:
        if not isinstance(line, dict):
            continue
        name = names.get(line.get("id"))
        try:
            v = float(line.get("primaryValue"))
        except (TypeError, ValueError):
            continue
        if not name or not v > 0:
            continue
        out[NAME_MAP.get(name, name)] = round(v * rate, 4)
    if out:
        out["Exalted Orb"] = 1.0          # the unit itself, not its rounded market rate
    return out


def divine_in_ex(doc):
    try:
        core = doc["core"]
        return float(core["rates"]["exalted"]) if core.get("primary", "divine") == "divine" else None
    except (KeyError, TypeError, ValueError):
        return None


def derived(prices):
    """Generic fallback keys from the live prices: the median of each essence tier and of all
    catalysts. Only used for names poe.ninja doesn't list."""
    out = {}
    tiers = {}
    for n, v in prices.items():
        t = _essence_tier(n)
        if t:
            tiers.setdefault(t, []).append(v)
    for t, vs in tiers.items():
        out[t] = round(statistics.median(vs), 4)
    cats = [v for n, v in prices.items() if n.endswith(" Catalyst")]
    if cats:
        out["Catalyst"] = round(statistics.median(cats), 4)
    return out


# ---------------------------------------------------------------- network

def _allowed(url):
    u = urllib.parse.urlsplit(url)
    return u.scheme == "https" and (u.hostname or "").lower() in ALLOWED_HOSTS


def _get_json(url):
    if not _allowed(url):
        raise ValueError("blocked URL")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read(4_000_000).decode("utf-8"))


def fetch_leagues():
    """Trade league names for PoE2, or [] if the list can't be read."""
    try:
        doc = _get_json(LEAGUES_URL)
        return [l["id"] for l in doc.get("result", []) if l.get("realm", "poe2") == "poe2" and l.get("id")]
    except Exception:
        return []


def pick_league(wanted, user_set, leagues):
    """The league to price in. A league the player chose is always used. The default is swapped
    for the current softcore trade league if the default has ended."""
    if user_set or not leagues or wanted in leagues:
        return wanted
    for l in leagues:
        low = l.lower()
        if l not in ("Standard", "Hardcore") and not low.startswith(("hc ", "ssf ", "hardcore")) \
                and "ssf" not in low and "ruthless" not in low:
            return l
    return wanted


def fetch(league, user_set=False, get=None):
    """Fetch every type and return a cache record. Never raises."""
    get = get or _get_json
    rec = {"league": league, "fetched": time.time(), "prices": {}, "divine_ex": None, "errors": []}
    try:
        if not user_set:
            leagues = fetch_leagues() if get is _get_json else []
            rec["league"] = league = pick_league(league, user_set, leagues)
        for t in TYPES:
            url = NINJA_URL.format(league=urllib.parse.quote(league), type=t)
            try:
                doc = get(url)
            except Exception as ex:
                rec["errors"].append(f"{t}: {type(ex).__name__}")
                continue
            got = parse_overview(doc)
            if not got:
                rec["errors"].append(f"{t}: no prices")
            rec["prices"].update(got)
            if rec["divine_ex"] is None:
                rec["divine_ex"] = divine_in_ex(doc)
    except Exception as ex:                      # never let the thread die noisily
        rec["errors"].append(type(ex).__name__)
    rec["derived"] = derived(rec["prices"])
    return rec


# ---------------------------------------------------------------- cache and background refresh

_lock = threading.Lock()
_thread = None
_mem = {}            # app_dir -> last cache record read or fetched
_tried = {}          # (app_dir, league) -> time of the last fetch that got nothing


def cache_path(app_dir):
    return os.path.join(app_dir, CACHE_FILE)


def load_cache(app_dir):
    with _lock:
        if app_dir in _mem:
            return _mem[app_dir]
    try:
        with open(cache_path(app_dir), encoding="utf-8") as f:
            rec = json.load(f)
        if not isinstance(rec, dict) or not isinstance(rec.get("prices"), dict):
            rec = None
    except Exception:
        rec = None
    if rec is not None:
        with _lock:
            _mem.setdefault(app_dir, rec)
    return rec


def _save_cache(app_dir, rec):
    path = cache_path(app_dir)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass


def age(rec, now=None):
    try:
        return max(0.0, (now or time.time()) - float(rec["fetched"]))
    except Exception:
        return None


def is_fresh(rec, league, now=None):
    a = age(rec, now)
    return rec is not None and a is not None and a < MAX_AGE and rec.get("prices") \
        and rec.get("wanted", rec.get("league")) == league


def busy():
    t = _thread
    return t is not None and t.is_alive()


def refresh(app_dir, league=LEAGUE_DEFAULT, user_set=False, force=False):
    """Start a background fetch if the cache is missing, stale or for another league.
    Returns the thread (or None if nothing was started). Never blocks, never raises."""
    global _thread
    try:
        rec = load_cache(app_dir)
        if not force and is_fresh(rec, league):
            return None
        with _lock:
            if _thread is not None and _thread.is_alive():
                return _thread
            if not force and time.time() - _tried.get((app_dir, league), 0) < RETRY_AFTER:
                return None

            def work():
                new = fetch(league, user_set)
                new["wanted"] = league
                if new["prices"]:
                    _save_cache(app_dir, new)
                    with _lock:
                        _mem[app_dir] = new
                else:
                    with _lock:
                        _tried[(app_dir, league)] = time.time()
                        old = _mem.get(app_dir)
                        if old is not None:
                            old["last_error"] = "; ".join(new["errors"])[:200] or "no prices"
                            old["last_try"] = time.time()

            _thread = threading.Thread(target=work, name="prices-live", daemon=True)
            _thread.start()
            return _thread
    except Exception:
        return None


def wait(seconds):
    """Wait up to this long for a running fetch (only call from a worker thread)."""
    t = _thread
    if t is not None and t.is_alive():
        t.join(seconds)


def current(app_dir, league=LEAGUE_DEFAULT):
    """(prices in Exalted Orbs incl. derived fallbacks, age in seconds) from the cache for this
    league, or ({}, None) if there's nothing usable."""
    rec = load_cache(app_dir)
    if not rec or rec.get("wanted", rec.get("league")) != league:
        return {}, None
    p = dict(rec.get("derived") or {})
    for k, v in (rec.get("prices") or {}).items():
        try:
            p[k] = float(v)
        except (TypeError, ValueError):
            pass
    return p, age(rec)


def forget(app_dir=None):
    """Drop the in-memory copy (tests)."""
    with _lock:
        _tried.clear()
        if app_dir is None:
            _mem.clear()
        else:
            _mem.pop(app_dir, None)
