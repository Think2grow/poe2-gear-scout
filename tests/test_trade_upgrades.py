"""Mordecai's find_trade_upgrades (trade.find_scored_upgrades): the search, listing fetches, fetch JSON ->
item text, scoring each listing with the Gear tab's engine, the % bar, sorting, rate limits, privacy, the
tool's input checks, Auto routing and the trade card. Owner only (not shipped to players).

    py -3 -m unittest tests.test_trade_upgrades

No network: every request goes through a fake, and urllib is blocked while these tests run.
tests/fixtures/trade2_fetch_response.json holds real fetch results captured 2026-12-12 (seller fields
removed); the other listings here are built in the same shape.
"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
import craft as C             # noqa: E402
import mordecai as M          # noqa: E402
import mordecai_ui as MU      # noqa: E402
import trade as T             # noqa: E402
from test_trade import (LEAGUE, NoNetwork, arc_state, deadeye_state, fixture, gs,  # noqa: E402
                        lich_state)
import test_profiles as TP    # noqa: E402

SELLER, CHAR, WHISPER = "SecretSeller#1234", "SecretCharName", "@SecretCharName Hi, I would like to buy"
PRICES = {"Exalted Orb": 1.0, "Divine Orb": 100.0, "Orb of Alchemy": 0.5, "Chaos Orb": 4.0}

WORN_BOW = """Item Class: Bows
Rarity: Rare
Grim Arc
Recurve Bow
--------
Physical Damage: 20-40
Critical Hit Chance: 5.00%
Attacks per Second: 1.10
--------
Item Level: 20
--------
+10 to Dexterity
"""

WORN_BODY = """Item Class: Body Armours
Rarity: Rare
Gloom Wrap
Silk Robe
--------
Energy Shield: 100
--------
Item Level: 40
--------
+20% to Fire Resistance
"""

_n = [0]


def entry(name, base, mods=(), props=(), price=(5, "exalted"), implicit=(), rarity="Rare", ilvl=80, req=40,
          mod_objects=False):
    """One listing in the /api/trade2/fetch shape, with seller fields that must never come through."""
    _n[0] += 1
    ex = [{"description": m, "domain": "explicit"} for m in mods] if mod_objects else list(mods)
    it = {"realm": "poe2", "name": name, "typeLine": base, "baseType": base, "rarity": rarity, "ilvl": ilvl,
          "identified": True, "properties": [{"name": "Thing", "values": [], "displayMode": 0}] +
          [{"name": n, "values": [[v, 0] for v in (vs if isinstance(vs, (list, tuple)) else [vs])], "displayMode": 0}
           for n, vs in props],
          "requirements": [{"name": "Level", "values": [[str(req), 0]], "displayMode": 0}],
          "explicitMods": ex}
    if implicit:
        it["implicitMods"] = list(implicit)
    lst = {"method": "psapi", "account": {"name": SELLER, "lastCharacterName": CHAR, "online": {"league": LEAGUE}},
           "whisper": WHISPER + f" your {name}", "stash": {"name": "~price 5 exalted", "x": 1, "y": 2}}
    if price:
        lst["price"] = {"type": "~price", "amount": price[0], "currency": price[1]}
    return {"id": f"{_n[0]:064x}", "listing": lst, "item": it}


class Clock:
    def __init__(self, t=1000.0):
        self.t, self.sleeps = t, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


class FakeSite:
    """The trade site: stats, one search, fetches. fetch_headers / fetch_errors per fetch call."""

    def __init__(self, entries, fetch_headers=None, fetch_errors=None, total=None):
        self.entries = {e["id"]: e for e in entries}
        self.order = [e["id"] for e in entries]
        self.calls, self.fetch_headers, self.fetch_errors = [], fetch_headers or {}, fetch_errors or {}
        self.total = total

    def __call__(self, url, body=None):
        self.calls.append((url, body))
        if url.endswith("/data/stats"):
            return fixture("trade2_stats_subset.json"), {}
        if "/api/trade2/search/" in url:
            return {"id": "QID123", "result": self.order, "total": self.total or len(self.order)}, \
                fixture("trade2_search_headers.json")
        if "/api/trade2/fetch/" in url:
            n = len(self.fetches()) - 1
            if n in self.fetch_errors:
                raise self.fetch_errors[n]
            ids = url.split("/api/trade2/fetch/")[1].split("?")[0].split(",")
            return {"result": [self.entries[i] for i in ids]}, self.fetch_headers.get(n, {})
        raise AssertionError(url)

    def fetches(self):
        return [c for c in self.calls if "/api/trade2/fetch/" in c[0]]

    def search_body(self):
        """The first search: the broad pass."""
        return next(b for u, b in self.calls if "/api/trade2/search/" in u)

    def strict_body(self):
        """The last search: the upgrade plan's own (strict) search."""
        return [b for u, b in self.calls if "/api/trade2/search/" in u][-1]


class Base(NoNetwork):
    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp(prefix="gs_trade_up_")
        T._stats_mem.clear()
        T._leagues.update(list=None, at=0.0)
        self.clock = Clock()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        T._stats_mem.clear()
        super().tearDown()

    def run_find(self, G, st, slot, site, **kw):
        return T.find_scored_upgrades(G, C, st, slot, self.dir, request=site, leagues=lambda: [LEAGUE],
                                      price_ex=PRICES.get, clock=self.clock, sleep=self.clock.sleep, **kw)


def bow_state(G):
    st = deadeye_state(G)
    st["equipped"]["Bow"] = WORN_BOW
    return st


def bow(name, phys, aps="1.20", mods=(), price=(5, "exalted")):
    return entry(name, "Recurve Bow", mods, [("[Physical] Damage", phys), ("[Critical|Critical Hit] Chance", "5.00%"),
                                             ("Attacks per Second", aps)], price)


# ================================================================ fetch JSON -> item text

class Conversion(NoNetwork):
    def test_real_fetch_results(self):
        """Every real listing converts, parses and keeps its numbers (2026-12-12 capture)."""
        G = gs("deadeye")
        doc = fixture("trade2_fetch_response.json")
        lines = {"Gloves": "Gloves", "Bow": "Bows", "Helmet": "Helmets", "Body Armour": "Body Armours",
                 "Boots": "Boots", "Focus": "Foci"}
        seen = set()
        for e in doc["result"]:
            it = e["item"]
            cls = next((v for k, v in lines.items() if T.unmark(it["properties"][0]["name"]) == k), "Traps")
            text = T.to_item_text(e, cls)
            self.assertNotIn("[", text, text)                                   # no trade markup left
            p = G.parse_item(text)
            self.assertEqual((p["name"], p["base"], p["class"]), (it["name"], it["baseType"], cls))
            self.assertEqual(p["ilvl"], str(it["ilvl"]))
            n_mods = len(it.get("explicitMods") or []) + len(it.get("implicitMods") or [])
            self.assertEqual(len(p["mods"]), n_mods)
            for prop in it["properties"][1:]:
                name = T.unmark(prop["name"])
                if name == "Quality":
                    continue
                self.assertIn(name, p["props"])
            if "Energy Shield" in p["props"]:
                seen.add("es")
                self.assertEqual(p["stats"]["es"], float(it["properties"][-1]["values"][0][0]))
            if "Evasion Rating" in p["props"]:
                seen.add("ev")
            if "Armour" in p["props"]:
                seen.add("ar")
            if "Elemental Damage" in p["props"]:
                seen.add("ele")
                self.assertEqual(G.avg_range("7-10"), 8.5)
        self.assertEqual(seen, {"es", "ev", "ar", "ele"})

    def test_real_bow_scores_like_a_copied_bow(self):
        G = gs("deadeye")
        e = next(x for x in fixture("trade2_fetch_response.json")["result"] if x["item"]["baseType"] == "Tribal Bow")
        p = G.parse_item(T.to_item_text(e, "Bows"))
        self.assertEqual(p["slot"], "Bow")
        self.assertEqual(p["props"]["Physical Damage"], "46-75")
        self.assertEqual(p["props"]["Attacks per Second"], "1.15")
        self.assertIn("Adds 9 to 20 Physical Damage", p["mods"])
        self.assertIn("Targets can be affected by +1 of your Poisons at the same time", p["mods"])
        self.assertGreater(G.attack_damage([p]), 0)

    def test_mod_objects_markup_and_names(self):
        e = entry("Doom Song", "Recurve Bow", ["+48 to maximum [EnergyShield|Energy Shield]", "[Attack] Speed line"],
                  [("[ElementalDamage|Elemental] Damage", ["7-10", "2-28"])], mod_objects=True,
                  implicit=["+20% to [Resistances|Cold Resistance]"])
        text = T.to_item_text(e, "Bows")
        self.assertIn("+48 to maximum Energy Shield\n", text)
        self.assertIn("Attack Speed line", text)
        self.assertIn("Elemental Damage: 7-10, 2-28\n", text)
        self.assertIn("+20% to Cold Resistance (implicit)", text)
        self.assertTrue(text.startswith("Item Class: Bows\nRarity: Rare\nDoom Song\nRecurve Bow\n"))
        self.assertNotIn(SELLER, text)
        self.assertNotIn(CHAR, text)
        magic = entry("", "Sapphire Ring of the Bear", ["+5 to Strength"], rarity="Magic")
        magic["item"]["baseType"] = "Sapphire Ring"
        self.assertIn("Rarity: Magic\nSapphire Ring of the Bear\n--------", T.to_item_text(magic, "Rings"))
        unid = entry("", "Sapphire Ring")
        unid["item"]["identified"] = False
        self.assertIsNone(T.to_item_text(unid, "Rings"))
        bad = entry("X", "")
        bad["item"]["typeLine"] = ""
        self.assertIsNone(T.to_item_text(bad, "Rings"))
        cor = entry("X", "Sapphire Ring", ["+5 to Strength"])
        cor["item"]["corrupted"] = True
        self.assertTrue(gs("arc").parse_item(T.to_item_text(cor, "Rings"))["corrupted"])

    def test_prices(self):
        self.assertEqual(T.listing_price(entry("a", "b", price=(2, "divine"))), {"amount": 2.0, "currency": "divine"})
        self.assertIsNone(T.listing_price(entry("a", "b", price=None)))
        self.assertEqual(T.to_exalted({"amount": 2, "currency": "divine"}, PRICES.get), 200.0)
        self.assertEqual(T.to_exalted({"amount": 3, "currency": "alch"}, PRICES.get), 1.5)
        self.assertEqual(T.to_exalted({"amount": 2, "currency": "divine"}, lambda n: 0.0), 125.0)   # built-in
        self.assertIsNone(T.to_exalted({"amount": 2, "currency": "weird-shard"}, PRICES.get))
        self.assertIsNone(T.to_exalted(None))


# ================================================================ the % numbers

class Percentages(Base):
    def test_weapon_damage_pct(self):
        G = gs("deadeye")
        st = bow_state(G)
        it = G.parse_item(T.to_item_text(bow("Better", "30-60", "1.20", ["+12 to Dexterity"]), "Bows"))
        s = T.score_in_slot(G, st, it, "Bow")
        cur = G.worn_set(st)
        new = dict(cur, Bow=it)
        want = (G.attack_damage(list(new.values())) / G.attack_damage(list(cur.values())) - 1) * 100
        self.assertAlmostEqual(s["damage_pct"], round(want, 1))
        self.assertGreater(s["damage_pct"], 50)
        self.assertGreater(s["points"], G.UP_PTS)
        self.assertEqual(s["verdict"], "UPGRADE")
        self.assertEqual(T.primary_measure(G, "Bow"), "damage")
        self.assertEqual(T.primary_measure(G, "Quiver"), "damage")
        self.assertEqual(T.primary_measure(G, "Boots"), "best")
        self.assertIsNone(T.score_in_slot(G, st, it, "Boots"))                  # a bow doesn't go there

    def test_armour_defense_pct(self):
        G = gs("lich")
        st = lich_state(G)
        st["equipped"]["Body Armour"] = WORN_BODY
        G.set_char(st)
        e = entry("Tough Robe", "Silk Robe", ["+20% to Fire Resistance", "+40 to maximum Life"],
                  [("[EnergyShield|Energy Shield]", "300")])
        it = G.parse_item(T.to_item_text(e, "Body Armours"))
        s = T.score_in_slot(G, st, it, "Body Armour")
        pool = G.CHAR["Life"] * G.W_LIFE + G.CHAR["EnergyShield"] * G.W_ES
        self.assertEqual((s["life"], s["es"]), (40, 200))
        self.assertAlmostEqual(s["defense_pct"], round(100 * (40 * G.W_LIFE + 200 * G.W_ES) / pool, 1))
        self.assertGreater(s["defense_pct"], 0)
        self.assertEqual(T.primary_measure(G, "Body Armour"), "best")
        self.assertEqual(T.primary_measure(G, "Off hand", "armour.focus"), "damage")
        self.assertEqual(T.primary_measure(G, "Off hand", "armour.shield"), "best")
        self.assertEqual(T.primary_measure(G, "Off hand"), "best")              # focus or shield: either measure

    def test_ring_vs_weaker_ring(self):
        G = gs("arc")
        st = arc_state(G)
        ring = entry("New Loop", "Sapphire Ring", ["+60 to maximum Life", "+30% to Lightning Resistance"],
                     implicit=["+20% to Cold Resistance"])
        site = FakeSite([ring])
        res = self.run_find(G, st, "Ring", site, min_pct=0)
        self.assertEqual(res["slot"], "Ring 2")
        self.assertEqual(res["compared_with"], "Iron Ring of the Bear")
        it = G.parse_item(T.to_item_text(ring, "Rings"))
        self.assertEqual(res["results"][0]["points"], T.score_in_slot(G, st, it, "Ring 2")["points"])
        res1 = self.run_find(G, st, "Ring 1", FakeSite([ring]), min_pct=0)     # the one asked for
        self.assertEqual(res1["compared_with"], "Storm Loop")
        self.assertLess(res1["results"][0]["points"] if res1["results"] else 0, res["results"][0]["points"])


# ================================================================ the bar and the order

class Ranking(unittest.TestCase):
    def row(self, dmg, dfn, pts, price):
        return {"score": {"damage_pct": dmg, "defense_pct": dfn, "points": pts}, "price_ex": price}

    def test_threshold_and_measure(self):
        rows = [self.row(12, 0, 40, 5), self.row(5, 15, 30, 2), self.row(20, -30, -5, 1), self.row(9.9, 0, 30, 1)]
        dmg = T.rank(rows, 10, "damage")
        self.assertEqual([r["score"]["damage_pct"] for r in dmg], [12])           # only damage counts
        best = T.rank(rows, 10, "best")
        self.assertEqual([r["score"]["points"] for r in best], [40, 30])          # either measure: by points
        self.assertEqual(T.rank(rows, 10, "best", max_price_ex=3)[0]["price_ex"], 2)
        self.assertEqual(len(T.rank(rows, 10, "best", max_price_ex=1)), 0)
        self.assertEqual(len(T.rank(rows, 0, "damage")), 3)                       # points <= 0 never listed
        # no % bar: Gear Scout's verdict decides; +100 life is a small % of the pool but a clear upgrade
        belt = [self.row(0, 6.8, 101, 1.35), self.row(0, 9, 8, 1)]
        self.assertEqual([r["score"]["points"] for r in T.rank(belt, 0, "best")], [101])
        self.assertEqual(T.rank(belt, 10, "best"), [])

    def test_sorting(self):
        rows = [self.row(30, 0, 90, 100), self.row(15, 0, 45, 2), self.row(15, 0, 45, 1), self.row(12, 0, 35, None)]
        up = T.rank(rows, 10, "damage")
        self.assertEqual([(r["score"]["damage_pct"], r["price_ex"]) for r in up],
                         [(30, 100), (15, 1), (15, 2), (12, None)])
        val = T.rank(rows, 10, "damage", sort="value")
        self.assertEqual([r["price_ex"] for r in val], [1, 2, 100, None])        # % per exalted; unknown last

    def test_margin_follows_pct(self):
        G = gs("deadeye")
        G.set_char({})
        self.assertEqual(T.pct_margin(G, "Bow", 0), G.UP_PTS)
        self.assertGreater(T.pct_margin(G, "Bow", 20), T.pct_margin(G, "Bow", 10))
        self.assertAlmostEqual(T.pct_margin(G, "Bow", 10), 0.75 * G.DMG_PTS * 100 * 0.0953101798, places=3)


# ================================================================ searches, end to end

class Searches(Base):
    def test_deadeye_bow_query_and_results(self):
        G = gs("deadeye")
        st = bow_state(G)
        listings = [bow("Weak", "18-38", "1.10", price=(1, "alch")), bow("Strong", "40-80", "1.25", price=(2, "divine")),
                    bow("Good", "28-55", "1.20", price=(8, "exalted")),
                    entry("Unid", "Recurve Bow")]
        listings[-1]["item"]["identified"] = False
        site = FakeSite(listings)
        res = self.run_find(G, st, "Bow", site, min_pct=10, limit=8)
        broad = site.search_body()["query"]
        self.assertNotIn("equipment_filters", broad["filters"])                   # broad first
        self.assertEqual(broad["stats"][-1]["type"], "count")
        self.assertEqual(broad["stats"][-1]["value"], {"min": 1})
        self.assertEqual(res["searches"], 1)                                      # one search, scored here
        q = broad
        self.assertEqual(q["filters"]["type_filters"]["filters"]["category"]["option"], "weapon.bow")
        self.assertEqual(q["filters"]["req_filters"]["filters"]["lvl"]["max"], 20)
        self.assertEqual(q["status"]["option"], "available")
        self.assertNotIn("trade_filters", q["filters"])
        self.assertEqual((res["checked"], res["matching"], res.get("not_scored")), (3, 2, 1))
        self.assertEqual([r["name"] for r in res["results"]], ["Strong", "Good"])
        self.assertEqual(res["results"][0]["price"], "2 divine")
        self.assertEqual(res["results"][0]["price_ex"], 200.0)
        self.assertEqual(res["measure"], "damage")
        self.assertTrue(res["url"].endswith("/QID123"))
        self.assertTrue(all(r["upgrade_pct"] >= 10 for r in res["results"]))
        sv = self.run_find(G, st, "Bow", FakeSite(listings), min_pct=10, sort="value")
        self.assertEqual([r["name"] for r in sv["results"]], ["Good", "Strong"])

    def test_budget_filter_and_none_found(self):
        G = gs("deadeye")
        st = bow_state(G)
        site = FakeSite([bow("Strong", "40-80", "1.25", price=(2, "divine")), bow("Weak", "18-38", "1.10")])
        res = self.run_find(G, st, "Bow", site, min_pct=10, max_price_ex=50)
        chaos_ex = T.to_exalted({"amount": 1.0, "currency": "chaos"}, PRICES.get)
        for u, b in site.calls:                       # the site reads the price box in chaos: 50 ex -> chaos
            if "/api/trade2/search/" in u:
                self.assertEqual(b["query"]["filters"]["trade_filters"],
                                 {"filters": {"price": {"max": round(50 / chaos_ex, 2)}}})
        self.assertEqual(res["results"], [])                                    # 200 ex is over budget
        self.assertIn("Try a lower min_upgrade_pct or a higher max_price_exalted", res["advice"])
        self.assertEqual(res["checked"], 2)

    def test_lich_focus_and_class_rules(self):
        G = gs("lich")
        st = lich_state(G)
        focus = entry("Bright Focus", "Runed Focus", ["+2 to Level of all Spell Skills", "+30 to maximum Energy Shield"],
                      [("[EnergyShield|Energy Shield]", "120")])
        site = FakeSite([focus])
        res = self.run_find(G, st, "Off hand", site, min_pct=5)
        self.assertEqual(site.search_body()["query"]["filters"]["type_filters"]["filters"]["category"]["option"],
                         "armour.focus")
        self.assertEqual(res["measure"], "damage")
        self.assertEqual(res["results"][0]["name"], "Bright Focus")
        self.assertGreater(res["results"][0]["damage_pct"], 5)
        bad = self.run_find(G, st, "Off hand", FakeSite([]), item_class="quivers")
        self.assertIn("isn't an item class", bad["error"])

    def test_custom_melee_build(self):
        G = TP.gs("melee")
        st = TP.state(G, {"Weapon": TP.item("Two Hand Maces", [], props=["Physical Damage: 20-40",
                                                                          "Attacks per Second: 1.1"])})
        st["pob"] = {"link": "", "level": "60"}
        mace = entry("Big Mace", "Temple Maul", ["80% increased Physical Damage"],
                     [("[Physical] Damage", "70-130"), ("Attacks per Second", "1.20")])
        site = FakeSite([mace])
        res = self.run_find(G, st, "Weapon", site, min_pct=10)
        f = site.search_body()["query"]["filters"]
        self.assertEqual(f["type_filters"]["filters"]["category"]["option"], "weapon.twomace")
        self.assertEqual(f["req_filters"]["filters"]["lvl"]["max"], 60)
        self.assertEqual(res["results"][0]["name"], "Big Mace")
        self.assertEqual(res["measure"], "damage")
        site2 = FakeSite([])
        self.run_find(G, st, "Weapon", site2, item_class="one hand maces")
        self.assertEqual(site2.search_body()["query"]["filters"]["type_filters"]["filters"]["category"]["option"],
                         "weapon.onemace")
        self.assertIn("error", self.run_find(G, st, "Weapon", FakeSite([]), item_class="bows"))
        self.assertEqual(T.primary_measure(G, "Off hand"), "best")              # a shield: either measure

    def test_same_search_for_any_pct_and_cached(self):
        """The % bar is applied here, not on the site: a second ask with another bar makes no requests."""
        G = gs("deadeye")
        st = bow_state(G)
        listings = [bow("Strong", "40-80", "1.25", price=(1, "exalted")), bow("Good", "28-55", "1.20")]
        lo = FakeSite(listings)
        a = self.run_find(G, st, "Bow", lo, min_pct=0)
        self.assertEqual(a["searches"], 1)
        hi = FakeSite(listings)
        b = self.run_find(G, st, "Bow", hi, min_pct=40)
        self.assertEqual([c for c in hi.calls if "/search/" in c[0] or "/fetch/" in c[0]], [])
        self.assertIn("no new requests", b["from_cache"])
        self.assertEqual(b["checked"], a["checked"])
        with open(os.path.join(self.dir, T.LISTINGS_FILE), encoding="utf-8") as f:
            cached = f.read()
        self.assertNotIn(SELLER, cached)                                          # never the seller
        self.assertNotIn("whisper", cached)
        self.clock.t += T.LISTINGS_TTL + 1                                        # stale: searched again
        c = FakeSite(listings)
        self.run_find(G, st, "Bow", c, min_pct=0)
        self.assertTrue([x for x in c.calls if "/search/" in x[0]])


# ================================================================ rate limits

class RateLimits(Base):
    def many(self, n):
        return [bow(f"Bow {i}", "25-50", "1.15") for i in range(n)]

    def test_fetch_caps_and_shape(self):
        G = gs("deadeye")
        site = FakeSite(self.many(100))
        res = self.run_find(G, bow_state(G), "Bow", site, min_pct=0)
        f = site.fetches()
        self.assertEqual(len(f), T.MAX_FETCH_CALLS)                             # all 100 a search returns
        self.assertEqual(res["checked"], 100)
        self.assertEqual(res["searches"], 1)
        for url, body in f:
            self.assertIsNone(body)                                             # GET
            self.assertTrue(url.startswith("https://www.pathofexile.com/api/trade2/fetch/"))
            self.assertIn("?query=QID123", url)
            self.assertEqual(len(url.split("/fetch/")[1].split("?")[0].split(",")), 10)
        self.assertLessEqual(len([c for c in site.calls if "/search/" in c[0]]), 2)   # broad (+ best-N link)
        self.assertTrue(all(s <= T.MAX_SLEEP for s in self.clock.sleeps))
        self.assertGreaterEqual(sum(self.clock.sleeps), (T.MAX_FETCH_CALLS - 1) * T.FETCH_GAP)   # spaced out

    def test_fetch_headers_obeyed(self):
        G = gs("deadeye")
        full = {"X-Rate-Limit-Rules": "Ip", "X-Rate-Limit-Ip": "12:4:10,16:12:300",
                "X-Rate-Limit-Ip-State": "12:4:0,5:12:0"}
        site = FakeSite(self.many(30), fetch_headers={0: full})
        self.run_find(G, bow_state(G), "Bow", site, min_pct=0)
        self.assertIn(4.0, self.clock.sleeps)                                   # waited out the 4 s window
        pen = {"X-Rate-Limit-Rules": "Ip", "X-Rate-Limit-Ip": "12:4:10", "X-Rate-Limit-Ip-State": "13:4:60"}
        T.reset_limits()
        os.remove(os.path.join(self.dir, T.LISTINGS_FILE))                     # not the cached listings
        site = FakeSite(self.many(30), fetch_headers={0: pen})
        res = self.run_find(G, bow_state(G), "Bow", site, min_pct=0)
        self.assertEqual(len(site.fetches()), 1)                                # a 60 s penalty: stop, no hammering
        self.assertIn("stopped after 10 listings", res["note"])
        self.assertEqual(res["checked"], 10)

    def test_retry_after_429_stops(self):
        G = gs("deadeye")
        site = FakeSite(self.many(30), fetch_errors={1: T.RateLimited(30)})
        res = self.run_find(G, bow_state(G), "Bow", site, min_pct=0)
        self.assertEqual(len(site.fetches()), 2)                                # no retry after the 429
        self.assertIn("try again in 30 s", res["note"])
        self.assertEqual(res["checked"], 10)                                    # the first batch is still scored
        self.assertGreaterEqual(T.fetch_wait_needed(now=self.clock() + 1), 28)

    def test_search_limit(self):
        G = gs("deadeye")
        st = bow_state(G)
        T._limit["until"] = self.clock() + 40
        site = FakeSite(self.many(5))
        res = self.run_find(G, st, "Bow", site)
        self.assertTrue(res["limited"])
        self.assertIn("try again in 40 s", res["error"])
        self.assertEqual(site.calls, [])                                        # nothing sent
        T.reset_limits()
        os.remove(os.path.join(self.dir, T.LIMITS_FILE))                       # the shared state too
        T._limit["last"] = self.clock() - 2                                     # a search 2 s ago: wait 3 s
        site = FakeSite(self.many(5))
        res = self.run_find(G, st, "Bow", site)
        self.assertNotIn("error", res)
        self.assertEqual(self.clock.sleeps[0], 3.0)

    def test_fetch_rejects_odd_ids(self):
        self.assertEqual(T.fetch(["../../etc", "x" * 5], "q", request=lambda *a: self.fail("sent")), [])


# ================================================================ Mordecai: tool, privacy, routing, card

class Tool(Base):
    def setUp(self):
        super().setUp()
        shutil.copy(os.path.join(REPO, "craft_data.json"), self.dir)
        self.G = gs("deadeye")
        self.st = bow_state(self.G)
        self.session = M.Session(self.dir)
        self.box = M.ToolBox(self.G, lambda: self.st, self.session, M.GameData(self.dir), self.dir)
        self.events = []
        self.box.notify = lambda k, p: self.events.append((k, p))
        self.site = FakeSite([bow("Strong", "40-80", "1.25", price=(2, "divine")), bow("Good", "28-55", "1.20")])
        self.box.trade_hooks = {"request": self.site, "leagues": lambda: [LEAGUE], "price_ex": PRICES.get,
                                "clock": self.clock, "sleep": self.clock.sleep}

    def test_appended_last(self):
        self.assertEqual([t["name"] for t in M.TOOL_DEFS][-7:-5], ["propose_build_profile", "find_trade_upgrades"])
        self.assertIn("find_trade_upgrades", M.LOCAL_TOOLS)
        self.assertIn("find_trade_upgrades", M.system_prompt({"game_version": "1.0"}))
        self.assertIn("find_trade_upgrades", MU.TOOL_WORDS)

    def test_validation(self):
        v = M.validate_input
        self.assertIsNone(v("find_trade_upgrades", {"slot": "Bow"}))
        self.assertIsNone(v("find_trade_upgrades", {"slot": "Ring", "min_upgrade_pct": 12.5, "max_price_exalted": None,
                                                    "item_class": "bows", "limit": 3, "sort": "value"}))
        self.assertIsNone(v("find_trade_upgrades", {"slot": "Gloves", "max_price_exalted": 40}))
        self.assertIn("missing slot", v("find_trade_upgrades", {}))
        self.assertIn("slot must be one of", v("find_trade_upgrades", {"slot": "Charm 1"}))
        self.assertIn("at least 0", v("find_trade_upgrades", {"slot": "Bow", "min_upgrade_pct": -5}))
        self.assertIn("must be a number", v("find_trade_upgrades", {"slot": "Bow", "min_upgrade_pct": "10"}))
        self.assertIn("must be a number", v("find_trade_upgrades", {"slot": "Bow", "min_upgrade_pct": True}))
        self.assertIn("at most 10", v("find_trade_upgrades", {"slot": "Bow", "limit": 11}))
        self.assertIn("must be a integer", v("find_trade_upgrades", {"slot": "Bow", "limit": 2.5}))
        self.assertIn("item_class must be one of", v("find_trade_upgrades", {"slot": "Bow", "item_class": "lances"}))
        self.assertIn("unexpected field", v("find_trade_upgrades", {"slot": "Bow", "seller": "x"}))
        self.assertIn("finite", v("find_trade_upgrades", {"slot": "Bow", "max_price_exalted": float("nan")}))

    def test_run_privacy_and_card_event(self):
        text, err = self.box.run("find_trade_upgrades", {"slot": "Bow", "min_upgrade_pct": 10})
        self.assertFalse(err, text)
        for secret in (SELLER, CHAR, "whisper", "Hi, I would like", "~price 5 exalted", "SecretSeller"):
            self.assertNotIn(secret, text)
            self.assertNotIn(secret, json.dumps(self.events))
        out = json.loads(text)
        self.assertEqual(out["slot"], "Bow")
        self.assertEqual(out["checked"], 2)
        self.assertIn("damage_pct", out["definitions"])
        self.assertEqual(out["results"][0]["name"], "Strong")
        self.assertLess(len(text), M.MAX_TOOL_RESULT_CHARS)
        self.assertEqual(self.events[0][0], "trade")
        self.assertEqual(self.events[0][1]["url"], out["url"])

    def test_slot_names(self):
        text, err = self.box.run("find_trade_upgrades", {"slot": "Weapon"})
        self.assertFalse(err, text)
        self.assertEqual(json.loads(text)["slot"], "Bow")
        lich = M.ToolBox(gs("lich"), lambda: lich_state(gs("lich")), self.session, M.GameData(self.dir), self.dir)
        text, err = lich.run("find_trade_upgrades", {"slot": "Bow"})
        self.assertTrue(err)
        self.assertIn("doesn't use a bow", text)
        text, err = lich.run("find_trade_upgrades", {"slot": "Quiver"})
        self.assertIn("doesn't use a quiver", text)

    def test_limited_is_an_error_for_the_model(self):
        T._limit["until"] = self.clock() + 100
        text, err = self.box.run("find_trade_upgrades", {"slot": "Bow"})
        self.assertTrue(err)
        self.assertIn("try again in", text)


class Routing(unittest.TestCase):
    def test_trade_requests(self):
        for q in ("Find me a 10% bow upgrade under 50 ex", "find upgrades for my gloves",
                  "what should I buy for my rings?", "Search the trade site for better boots",
                  "show me helmets on trade under 20 exalted", "buy me a better amulet"):
            self.assertEqual(M.route(q)[:2], (M.HAIKU, "low"), q)
            self.assertEqual(M.route(q)[2], "trade search")
        for q in ("Find me upgrades and plan my passive tree", "find an upgrade path for my build",
                  "Should I craft or buy a bow? Compare them", "find upgrades https://pobb.in/abc",
                  "find me upgrades " + "for my gear " * 20):
            self.assertEqual(M.route(q)[:2], (M.SONNET, "medium"), q)


class Card(unittest.TestCase):
    RES = {"slot": "Bow", "url": "https://www.pathofexile.com/trade2/search/poe2/Conquerors%20of%20Wraeclast/QID123",
           "checked": 37, "matching": 3, "min_upgrade_pct": 10, "measure": "damage", "league": LEAGUE,
           "results": [{"name": "Doom Song", "base": "Recurve Bow", "price": "2 divine", "price_ex": 200.0,
                        "damage_pct": 31.5, "defense_pct": 0.0, "points": 82.0, "verdict": "UPGRADE"},
                       {"name": "Grim Arc", "base": "Recurve Bow", "price": "8 exalted", "price_ex": 8.0,
                        "damage_pct": 14.2, "defense_pct": -1.5, "points": 30.1, "verdict": "UPGRADE"},
                       {"name": "Pain Song", "base": "Tribal Bow", "price": "1 alch", "price_ex": 0.5,
                        "damage_pct": 10.4, "defense_pct": 0.0, "points": 9.0, "verdict": "SIDEGRADE",
                        "warnings": ["Fire resistance drops to 20% (target 30%)"]}]}

    def test_row_text(self):
        rows = self.RES["results"]
        self.assertEqual(MU.MordecaiTab.trade_row_text(1, rows[0]),
                         "1. Doom Song (Recurve Bow) · +31.5% damage · 0% life/ES · 2 divine (~200 ex)")
        self.assertEqual(MU.MordecaiTab.trade_row_text(2, rows[1]),
                         "2. Grim Arc (Recurve Bow) · +14.2% damage · -1.5% life/ES · 8 exalted")

    def test_card_renders(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception as ex:                                  # no display: skip the smoke test
            self.skipTest(f"no Tk: {ex}")
        try:
            root.withdraw()
            opened = []
            tab = make_tab(root, opened.append)
            card = tab._trade_card(self.RES)
            root.update()
            c = tab.cards[-1]
            self.assertEqual(len(c["rows"]), 3)
            self.assertIn("Doom Song", c["rows"][0].cget("text"))
            c["open"]()
            self.assertEqual(opened, [self.RES["url"]])
            c["copy"]("Doom Song")
            self.assertEqual(root.clipboard_get(), "Doom Song")
            self.assertIn(self.RES["url"], tab.session.transcript[-1][1])
            self.assertTrue(card.winfo_exists())
            tab._trade_card(dict(self.RES, results=[], matching=0))
            self.assertIn("no 10%+ upgrade in 37 listings", tab.session.transcript[-1][1])
        finally:
            root.destroy()


def make_tab(root, open_url, session_dir=None):
    """A MordecaiTab with just what the trade card needs (no key, no network)."""
    import tkinter as tk
    tab = MU.MordecaiTab.__new__(MU.MordecaiTab)
    tab.tk, tab.root = tk, root
    tab.C = {"bg": "#0b0907", "panel": "#15110c", "inset": "#0e0c09", "edge": "#4b3d27", "edge_hi": "#8a7148",
             "gold": "#c8aa6e", "text": "#c9c3b5", "dim": "#7d7666", "good": "#6fcf5f", "mid": "#e0b54a",
             "bad": "#e0574f", "head": "#d9bf8c"}
    tab.F = {"title": ("Georgia", 14, "bold"), "head": ("Georgia", 11, "bold"), "body": ("Georgia", 10),
             "small": ("Georgia", 9), "num": ("Consolas", 10)}

    def button(parent, text, cmd, side="left", padx=3, img=None):
        b = tk.Label(parent, text=text, bg="#1d1710", fg=tab.C["gold"], padx=10, pady=3, cursor="hand2")
        b.pack(side=side, padx=padx)
        b.bind("<Button-1>", lambda e: cmd())
        return b
    tab.ctx = {"button": button, "open_url": open_url}
    tab.T = tk.Text(root, bg=tab.C["panel"], fg=tab.C["text"], width=90, height=16, wrap="word")
    tab.T.pack(fill="both", expand=True)
    tab.live = {"buf": "", "in_text": False, "said_name": False, "code": False}
    tab.session = M.Session(session_dir or tempfile.mkdtemp(prefix="gs_card_"))
    tab.cards = []
    return tab


if __name__ == "__main__":
    unittest.main()


class TopLink(unittest.TestCase):
    """The 'best N' link: a second search that shows the top listings and little else."""

    @staticmethod
    def listing(mods, dps, price=(1, "chaos"), objects=True):
        ex = [{"description": d, "hash": "stat." + sid} for sid, d in mods] if objects else [d for _, d in mods]
        it = {"explicitMods": ex, "extended": {"dps": dps}}
        if not objects:
            it["extended"]["hashes"] = {"explicit": [[sid, [i]] for i, (sid, _) in enumerate(mods)]}
        return {"item": it, "listing": {"price": {"amount": price[0], "currency": price[1]}}}

    def test_key_stats_count_dps_and_price(self):
        PROJ, LIGHT, ELE = "explicit.stat_1202301673", "explicit.stat_3336890334", "explicit.stat_387439868"
        top = [self.listing([(PROJ, "+3 to Level of all [Projectile] Skills"),
                             (LIGHT, "Adds 2 to 57 [Lightning|Lightning] Damage"),
                             (ELE, "61% increased [ElementalDamage|Elemental] Damage with [Attack|Attacks]")], 130.5),
               self.listing([(PROJ, "+2 to Level of all Projectile Skills"),
                             (LIGHT, "Adds 2 to 59 Lightning Damage")], 140.2, (2, "chaos"), objects=False)]
        self.assertEqual(T.listing_stats(top[1]), {PROJ: 2.0, LIGHT: 30.5})
        base = {"query": {"status": {"option": "available"}, "stats": [{"type": "and", "filters": []}],
                          "filters": {"type_filters": {"filters": {"category": {"option": "weapon.bow"}}},
                                      "req_filters": {"filters": {"lvl": {"max": 45}}}}}, "sort": {"price": "asc"}}
        q = T.top_query(base, top, [PROJ, LIGHT, ELE])["query"]
        self.assertEqual(q["stats"], [{"type": "count", "value": {"min": 2}, "filters": [
            {"id": PROJ, "value": {"min": 2}}, {"id": LIGHT, "value": {"min": 29}}, {"id": ELE, "value": {"min": 61}}]}])
        self.assertEqual(q["filters"]["equipment_filters"], {"filters": {"dps": {"min": 130}}})
        self.assertEqual(T.top_query(base, top, [PROJ, LIGHT, ELE])["sort"], {"dps": "desc"})
        self.assertEqual(q["filters"]["trade_filters"], {"filters": {"price": {"max": 2, "option": "chaos"}}})
        self.assertEqual(q["filters"]["req_filters"], {"filters": {"lvl": {"max": 45}}})
        self.assertEqual(base["query"]["stats"], [{"type": "and", "filters": []}])       # the original is untouched
        self.assertIsNone(T.top_query(base, [self.listing([], 10)], [PROJ]))

    def test_at_level(self):
        st = {"pob": {"level": 32}, "equipped": {}}
        self.assertEqual(T.player_level(T.at_level(st, 45)), 45)
        self.assertEqual(st["pob"]["level"], 32)


class SharedPacing(Base):
    """A new process (the upgrade hunt, Mordecai) must know about requests other runs just made."""

    def test_limits_carry_over_between_runs(self):
        G = gs("deadeye")
        full = {"X-Rate-Limit-Rules": "Ip", "X-Rate-Limit-Ip": "12:4:10,16:12:300",
                "X-Rate-Limit-Ip-State": "11:4:0,5:12:0"}               # one short of the max: pause
        self.run_find(G, bow_state(G), "Bow", FakeSite([bow("A", "25-50")], fetch_headers={0: full}), min_pct=0)
        self.assertTrue(os.path.exists(os.path.join(self.dir, T.LIMITS_FILE)))
        T.reset_limits()                                             # a fresh process...
        T.load_limits(self.dir)                                      # ...that reads the shared file
        self.assertGreater(T.fetch_wait_needed(self.clock()), 0)

    def test_cache_ignores_small_budget_moves(self):
        G = gs("deadeye")
        st = bow_state(G)
        listings = [bow("Strong", "40-80", "1.25", price=(1, "exalted"))]
        self.run_find(G, st, "Bow", FakeSite(listings), min_pct=0, max_price_ex=3)
        again = FakeSite(listings)
        res = self.run_find(G, st, "Bow", again, min_pct=0, max_price_ex=2.9)   # chaos rate moved a little
        self.assertIn("from_cache", res)
        bigger = FakeSite(listings)
        self.run_find(G, st, "Bow", bigger, min_pct=0, max_price_ex=10)          # more budget: search again
        self.assertTrue([c for c in bigger.calls if "/search/" in c[0]])


# ================================================================ exact item searches

def stat_index(*entries):
    """A StatIndex from (group, id, text) triples, plus the fixture's."""
    doc = fixture("trade2_stats_subset.json")
    doc = json.loads(json.dumps(doc))
    for gid, sid, text in entries:
        grp = next((g for g in doc["result"] if g["id"] == gid), None)
        if grp is None:
            grp = {"id": gid, "entries": []}
            doc["result"].append(grp)
        grp["entries"].append({"id": sid, "text": text})
    return T.StatIndex(doc)


class ExactStats(NoNetwork):
    """'A belt with 80 life, 20% lightning res and 2 charm slots': every stat matched to one trade filter."""

    def setUp(self):
        super().setUp()
        self.idx = stat_index(("explicit", "explicit.stat_charm", "Has # Charm Slot"),
                              ("explicit", "explicit.stat_charm_g", "# Charm Slot (Global)"),
                              ("implicit", "implicit.stat_charm", "Has # Charm Slot"),
                              ("explicit", "explicit.stat_regen", "# Life Regeneration per second"),
                              ("explicit", "explicit.stat_regen_pct", "#% increased Life Regeneration rate"),
                              ("explicit", "explicit.stat_map", "Map has #% increased Monster Rarity"))

    def test_player_words(self):
        r = lambda t, **kw: T.resolve_stat(self.idx, t, **kw)[0]
        self.assertEqual(r("life"), "pseudo.pseudo_total_life")                  # totals win
        self.assertEqual(r("+# to maximum Life"), "pseudo.pseudo_total_life")
        self.assertEqual(r("lightning res"), "pseudo.pseudo_total_lightning_resistance")
        self.assertEqual(r("2 charm slots"), "explicit.stat_charm")             # same stat, local/global
        self.assertEqual(r("rarity"), "explicit.stat_3917489142")              # map stats left out
        self.assertEqual(r("attack speed", local=True), "explicit.stat_210067635")   # a weapon's own
        self.assertEqual(r("attack speed"), "explicit.stat_681332047")
        self.assertEqual(r("armour", local=True, equip=True), "equip.ar")      # an armour piece's total
        self.assertEqual(r("pseudo.pseudo_total_life"), "pseudo.pseudo_total_life")   # an id as given

    def test_ambiguous_or_unknown_is_not_guessed(self):
        sid, close = T.resolve_stat(self.idx, "life regeneration")
        self.assertIsNone(sid)
        self.assertIn("# Life Regeneration per second", close)
        self.assertIn("#% increased Life Regeneration rate", close)
        self.assertEqual(T.resolve_stat(self.idx, "zebra stripes"), (None, []))

    def test_query_requires_every_stat(self):
        base = {"query": {"status": {"option": "available"}, "stats": [{"type": "count", "filters": []}],
                          "filters": {"type_filters": {"filters": {"category": {"option": "accessory.belt"},
                                                                   "rarity": {"option": "nonunique"}}},
                                      "equipment_filters": {"filters": {"dps": {"min": 1}}}}}}
        q, matched, problems = T.exact_query(base, [{"stat": "life", "min": 80}, {"stat": "lightning res", "min": 20},
                                                    {"stat": "2 charm slots"}], self.idx)
        self.assertEqual(problems, [])
        self.assertEqual(q["query"]["stats"], [{"type": "and", "filters": [
            {"id": "pseudo.pseudo_total_life", "value": {"min": 80.0}},
            {"id": "pseudo.pseudo_total_lightning_resistance", "value": {"min": 20.0}}]},
            {"type": "count", "value": {"min": 1}, "filters": [                 # a mod on one belt, the
                {"id": "explicit.stat_charm", "value": {"min": 2.0}},           # base's own on another
                {"id": "explicit.stat_charm_g", "value": {"min": 2.0}},
                {"id": "implicit.stat_charm", "value": {"min": 2.0}}]}])        # the number in the words
        self.assertNotIn("rarity", q["query"]["filters"]["type_filters"]["filters"])  # uniques too
        self.assertNotIn("equipment_filters", q["query"]["filters"])
        self.assertEqual(q["sort"], {"price": "asc"})
        self.assertEqual(len(matched), 3)


class ExactSearch(Base):
    def test_one_search_every_match_scored(self):
        G = gs("deadeye")
        st = bow_state(G)
        listings = [bow("Strong", "40-80", "1.25", price=(2, "exalted")), bow("Weak", "5-9", "1.00", price=(1, "exalted"))]
        site = FakeSite(listings)
        res = self.run_find(G, st, "Bow", site, exact=[{"stat": "attack speed", "min": 10}], max_price_ex=5)
        searches = [b for u, b in site.calls if "/search/" in u]
        self.assertEqual(len(searches), 1)                  # no best-N link; no pick link (no stat ids here)
        self.assertNotIn("item_link", res)
        self.assertEqual(searches[0]["query"]["stats"], [{"type": "and", "filters": [
            {"id": "explicit.stat_210067635", "value": {"min": 10.0}}]}])       # a bow: the local stat
        self.assertEqual(res["checked"], 2)
        self.assertEqual(len(res["results"]), 2)                                # the weak one too
        self.assertEqual(res["results"][0]["name"], "Strong")                   # best first
        self.assertIn("exact", res["searched_for"])
        self.assertNotIn("over_budget", res["results"][0])
        T.reset_limits()
        os.remove(os.path.join(self.dir, T.LIMITS_FILE))
        pricey = FakeSite([bow("Pricey", "40-80", "1.25", price=(3, "divine"))])    # the site let it through
        res = self.run_find(G, st, "Bow", pricey, exact=[{"stat": "attack speed", "min": 12}], max_price_ex=5)
        self.assertIn("poe.ninja", res["results"][0]["over_budget"])             # shown, marked

    def test_unmatched_stat_searches_nothing(self):
        G = gs("deadeye")
        site = FakeSite([bow("A", "25-50")])
        res = self.run_find(G, bow_state(G), "Bow", site, exact=[{"stat": "zebra stripes", "min": 3}])
        self.assertIn("zebra stripes", res["error"])
        self.assertEqual(res["unmatched"][0]["stat"], "zebra stripes")
        self.assertEqual([c for c in site.calls if "/search/" in c[0]], [])

    def test_mordecai_passes_exact_stats(self):
        tool = next(t for t in M.TOOL_DEFS if t["name"] == "find_trade_upgrades")
        self.assertIn("exact_stats", tool["input_schema"]["properties"])
        self.assertIn("exact_stats", M.SYSTEM_PROMPT if hasattr(M, "SYSTEM_PROMPT") else json.dumps(tool))


class HuntScript(unittest.TestCase):
    def test_parse_stat(self):
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import upgrade_hunt as U
        self.assertEqual(U.parse_stat("maximum life 80"), {"stat": "maximum life", "min": 80.0})
        self.assertEqual(U.parse_stat("lightning res 20-30"), {"stat": "lightning res", "min": 20.0, "max": 30.0})
        self.assertEqual(U.parse_stat("lightning res 20%"), {"stat": "lightning res", "min": 20.0})
        self.assertEqual(U.parse_stat("Has # Charm Slot"), {"stat": "Has # Charm Slot"})


# ================================================================ the pick's own link (only that listing)

def hashed(name, base, mods, price=(1, "chaos"), implicit=()):
    """A listing whose mods carry their trade stat ids, like the real fetch."""
    e = entry(name, base, price=price)
    e["item"]["explicitMods"] = [{"description": d, "hash": "stat." + sid} for sid, d in mods]
    if implicit:
        e["item"]["implicitMods"] = [{"description": d, "hash": "stat." + sid} for sid, d in implicit]
    return e


LIFE, LRES, ALLRES = "explicit.stat_3299347043", "explicit.stat_1671376347", "explicit.stat_2901986750"
RARITY = "implicit.stat_3917489142"


class ItemLink(Base):
    FATE = (("Fate Noose", "Gold Amulet", [(LIFE, "+151 to maximum Life"), (LRES, "+25% to [Lightning|Lightning] Resistance"),
                                           (ALLRES, "+6% to all [ElementalResistances|Elemental Resistances]")]),
            {"implicit": [(RARITY, "17% increased [ItemRarity|Rarity of Items] found")]})

    def test_query_pins_the_one_listing(self):
        (name, base, mods), kw = self.FATE
        e = hashed(name, base, mods, price=(1, "chaos"), **kw)
        broad = {"query": {"status": {"option": "available"}, "stats": [{"type": "count", "filters": []}],
                           "filters": {"type_filters": {"filters": {"category": {"option": "accessory.amulet"},
                                                                    "rarity": {"option": "nonunique"}}},
                                       "req_filters": {"filters": {"lvl": {"max": 50}}}}}, "sort": {"price": "asc"}}
        q = T.item_query(broad, e)["query"]
        self.assertEqual(q["type"], "Gold Amulet")
        self.assertNotIn("name", q)                                    # a rare's name isn't searchable
        self.assertEqual(sorted((f["id"], f["value"]["min"]) for f in q["stats"][0]["filters"]),
                         sorted([(LIFE, 151), (LRES, 25), (ALLRES, 6), (RARITY, 17)]))
        self.assertEqual(q["stats"][0]["type"], "and")
        self.assertEqual(q["filters"]["trade_filters"], {"filters": {"price": {"max": 1, "option": "chaos"}}})
        self.assertEqual(q["filters"]["req_filters"], {"filters": {"lvl": {"max": 50}}})
        self.assertEqual(broad["query"]["stats"], [{"type": "count", "filters": []}])   # untouched
        u = hashed("Doom Loop", "Gold Amulet", mods)
        u["item"]["rarity"] = "Unique"
        self.assertEqual(T.item_query(broad, u)["query"]["name"], "Doom Loop")
        self.assertIsNone(T.item_query(broad, entry("Plain", "Gold Amulet")))          # nothing to pin it by

    def test_hunt_returns_the_picks_link(self):
        G = gs("deadeye")
        st = deadeye_state(G)
        (name, base, mods), kw = self.FATE
        listings = [hashed(name, base, mods, **kw),
                    hashed("Lesser Noose", base, [(LIFE, "+60 to maximum Life"), (LRES, "+10% to Lightning Resistance")])]
        site = FakeSite(listings)
        res = self.run_find(G, st, "Amulet", site, min_pct=0, top_n=0)
        self.assertEqual(res["results"][0]["name"], "Fate Noose")
        self.assertEqual(res["item_link"]["name"], "Fate Noose")
        self.assertEqual(res["item_link"]["rank"], 1)
        last = [b for u, b in site.calls if "/search/" in u][-1]["query"]
        self.assertEqual(last["type"], "Gold Amulet")
        self.assertIn({"id": LIFE, "value": {"min": 151}}, last["stats"][0]["filters"])
        self.assertEqual(len(res["_pick_entries"]), len(res["results"]))



class ItemLinkTool(Base):
    def setUp(self):
        super().setUp()
        shutil.copy(os.path.join(REPO, "craft_data.json"), self.dir)
        self.G = gs("deadeye")
        self.st = deadeye_state(self.G)
        self.box = M.ToolBox(self.G, lambda: self.st, M.Session(self.dir), M.GameData(self.dir), self.dir)
        self.events = []
        self.box.notify = lambda k, p: self.events.append((k, p))
        self.box.trade_hooks = {"leagues": lambda: [LEAGUE], "price_ex": PRICES.get,
                                "clock": self.clock, "sleep": self.clock.sleep}
        (name, base, mods), kw = ItemLink.FATE
        self.site = FakeSite([hashed(name, base, mods, **kw),
                              hashed("Lesser Noose", base, [(LIFE, "+90 to maximum Life"),
                                                            (LRES, "+12% to Lightning Resistance")])])
        self.box.trade_hooks["request"] = self.site

    def test_pick_link_and_another_rank(self):
        text, err = self.box.run("trade_item_link", {"rank": 1})
        self.assertTrue(err)
        self.assertIn("find_trade_upgrades first", text)
        text, err = self.box.run("find_trade_upgrades", {"slot": "Amulet"})
        self.assertFalse(err, text)
        out = json.loads(text)
        self.assertNotIn("_pick_entries", out)                       # raw listings never reach the model
        self.assertNotIn("_pick_query", out)
        self.assertEqual(out["item_link"]["name"], out["results"][0]["name"])
        self.assertEqual(self.events[-1][1]["item_link"], out["item_link"])       # the card's button
        text, err = self.box.run("trade_item_link", {"rank": 2})
        self.assertFalse(err, text)
        il = json.loads(text)
        self.assertEqual((il["name"], il["rank"]), (out["results"][1]["name"], 2))
        self.assertEqual(self.events[-1][0], "trade_item")
        last = [b for u, b in self.site.calls if "/search/" in u][-1]["query"]
        self.assertEqual(last["type"], "Gold Amulet")
        for secret in (SELLER, CHAR, "whisper"):
            self.assertNotIn(secret, text)
        text, err = self.box.run("trade_item_link", {"rank": 9})
        self.assertTrue(err)
        self.assertIn("rank must be 1 to 2", text)
        self.assertIn("trade_item_link", M.system_prompt({"game_version": "1.0"}))
