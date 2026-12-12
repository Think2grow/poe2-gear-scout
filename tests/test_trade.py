"""Tests for trade.py ("Find upgrade on trade"). Owner only (not shipped to players).

    py -3 -m unittest discover -s tests

No network: every request goes through a fake, and urllib is blocked while these tests run.
Fixtures in tests/fixtures/ are real trade site responses captured 2026-12-12:
trade2_stats_subset.json (the pseudo stats plus every explicit stat a craft_data.json mod can
roll), trade2_leagues.json, trade2_search_response.json and trade2_search_headers.json.
"""
import importlib.util
import json
import math
import os
import shutil
import sys
import tempfile
import time
import unittest
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(REPO, "tests", "fixtures")
sys.path.insert(0, REPO)
import craft as C   # noqa: E402
import trade as T   # noqa: E402

_MODS = {}


def gs(build):
    """poe2_gear_scout loaded for one build (it reads its build at import time)."""
    if build not in _MODS:
        os.environ["GEAR_SCOUT_BUILD"] = build
        try:
            spec = importlib.util.spec_from_file_location(f"gs_trade_{build}", os.path.join(REPO, "poe2_gear_scout.py"))
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
        finally:
            del os.environ["GEAR_SCOUT_BUILD"]
        _MODS[build] = m
    G = _MODS[build]
    C.init(G)
    C.LIVE = False
    return G


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return json.load(f)


STATS = T.StatIndex(fixture("trade2_stats_subset.json"))
LEAGUE = "Conquerors of Wraeclast"

BOOTS = """Item Class: Boots
Rarity: Rare
Woe League
Bronze Greaves
--------
Armour: 114
--------
Requires: Level 16
--------
Item Level: 19
--------
20% increased Movement Speed (fractured)
+40 to Armour
+18 to maximum Mana
9% increased Rarity of Items found
+6 to Strength
+14% to Cold Resistance
"""

FOCUS = """Item Class: Foci
Rarity: Rare
Gloom Song
Runed Focus
--------
Energy Shield: 84
--------
Requires: Level 45
--------
Item Level: 52
--------
+24 to maximum Energy Shield
+42 to maximum Mana
+16% to Cold Resistance
+11% to Fire Resistance
"""

SCEPTRE = """Item Class: Sceptres
Rarity: Magic
Shrine Sceptre of the Brute
--------
Spirit: 100
--------
Item Level: 30
--------
+8 to Strength
"""

RING = """Item Class: Rings
Rarity: Rare
Storm Loop
Sapphire Ring
--------
Requires: Level 60
--------
Item Level: 72
--------
+20% to Cold Resistance (implicit)
--------
+38 to maximum Life
+27% to Lightning Resistance
+18% to Fire Resistance
+52 to maximum Mana
"""

WEAK_RING = """Item Class: Rings
Rarity: Magic
Iron Ring of the Bear
--------
Item Level: 10
--------
+5 to Strength
"""


def deadeye_state(G):
    st = G.default_state()
    st["equipped"]["Boots"] = BOOTS
    G.set_panel(st, {"Fire": 14, "Cold": 34, "Lightning": 45, "Chaos": 0}, 2)
    st["pob"] = {"link": "", "level": "20"}
    G.set_char(st)
    return st


def lich_state(G, offhand=FOCUS):
    st = G.default_state()
    st["equipped"]["Off hand"] = offhand
    G.set_panel(st, {"Fire": 38, "Cold": 31, "Lightning": 36, "Chaos": 5}, 5)
    st["pob"] = {"link": "", "level": "52"}
    G.set_char(st)
    return st


def arc_state(G):
    st = G.default_state()
    st["equipped"]["Ring 1"] = RING
    st["equipped"]["Ring 2"] = WEAK_RING
    G.set_panel(st, {"Fire": 90, "Cold": 82, "Lightning": 95, "Chaos": 0}, 7)
    st["pob"] = {"link": "", "level": "74"}
    G.set_char(st)
    return st


def guaranteed(plan):
    """Points any listing that passes the search is sure to bring (the K weakest count stats at
    their minimums plus every must-have)."""
    weakest = sorted(t["ppu"] * t["min"] for t in plan["terms"])[:plan["k"]]
    return sum(weakest) + sum(m["pts"] for m in plan["musts"])


def groups(plan):
    return {g["type"]: g for g in plan["query"]["query"]["stats"]}


class NoNetwork(unittest.TestCase):
    def setUp(self):
        self._open, self._urlopen = urllib.request.OpenerDirector.open, urllib.request.urlopen

        def blocked(*a, **k):
            raise AssertionError("network used in a test")
        urllib.request.OpenerDirector.open = blocked
        urllib.request.urlopen = blocked
        T.reset_limits()

    def tearDown(self):
        urllib.request.OpenerDirector.open, urllib.request.urlopen = self._open, self._urlopen
        T.reset_limits()


# ---------------------------------------------------------------- stat ids

class StatIds(NoNetwork):
    def test_index_loaded(self):
        self.assertGreater(len(STATS), 200)
        self.assertTrue(STATS.has("pseudo.pseudo_total_life"))

    def test_explicit_lines(self):
        self.assertEqual(STATS.explicit("+35 to maximum Life"), "explicit.stat_3299347043")
        self.assertEqual(STATS.explicit("+(10-15)% to Fire Resistance"), "explicit.stat_3372524247")
        self.assertEqual(STATS.explicit("+1 to Level of all Spell Skills"), "explicit.stat_124131830")
        self.assertIsNone(STATS.explicit("Totally made up modifier 12"))

    def test_local_variant_preferred_on_armour(self):
        loc = STATS.explicit("+24 to maximum Energy Shield", local=True)
        glob = STATS.explicit("+24 to maximum Energy Shield", local=False)
        self.assertEqual(loc, "explicit.stat_4052037485")        # (Local)
        self.assertEqual(glob, "explicit.stat_3489782002")

    def test_reduced_matches_increased(self):
        sid = STATS.explicit("10% reduced Attribute Requirements")
        if sid:                                                   # only if the subset has it
            self.assertIn("increased", STATS.texts[sid].lower())

    def test_norm_text(self):
        self.assertEqual(T.norm_text("+(5-8)% to Fire Resistance"), "#% to fire resistance")
        self.assertEqual(T.norm_text("+#% to Fire Resistance"), "#% to fire resistance")
        self.assertEqual(T.norm_text("Adds 3 to 9 Fire damage to Attacks"), "adds # to # fire damage to attacks")

    def test_adds_uses_average(self):
        self.assertEqual(T._num_of("Adds 4 to 10 Lightning Damage"), 7.0)
        self.assertEqual(T._num_of("+25% to Fire Resistance"), 25.0)


# ---------------------------------------------------------------- query building

class Plans(NoNetwork):
    def check_common(self, plan, cat, level):
        self.assertNotIn("error", plan)
        q = plan["query"]["query"]
        self.assertEqual(q["filters"]["type_filters"]["filters"]["category"]["option"], cat)
        self.assertEqual(q["filters"]["type_filters"]["filters"]["rarity"]["option"], "nonunique")
        self.assertEqual(q["status"]["option"], "available")
        self.assertEqual(plan["query"]["sort"], {"price": "asc"})
        self.assertEqual(q["filters"]["req_filters"]["filters"]["lvl"]["max"], level)
        cnt = groups(plan).get("count")
        if cnt:
            self.assertLessEqual(len(cnt["filters"]), T.MAX_TERMS)
            self.assertGreaterEqual(cnt["value"]["min"], 1)
            self.assertLessEqual(cnt["value"]["min"], len(cnt["filters"]))
            for f in cnt["filters"]:
                self.assertTrue(STATS.has(f["id"]) or f["id"] in T.PSEUDO_TEXT, f["id"])
                self.assertGreaterEqual(f["value"]["min"], 1)
        # no stat id twice across the groups (the trade site would read that as two stats)
        ids = [f["id"] for g in q["stats"] for f in g["filters"]]
        self.assertEqual(len(ids), len(set(ids)))
        # a listing that passes beats the worn item by the upgrade margin
        if plan["reachable"]:
            self.assertGreaterEqual(guaranteed(plan) + 1e-6, plan["need"])
        json.dumps(plan["query"])                       # sendable as is
        self.assertIn(LEAGUE, plan["preview"])

    def test_deadeye_boots(self):
        G = gs("deadeye")
        st = deadeye_state(G)
        plan = T.build_upgrade_plan(G, C, st, "Boots", STATS, LEAGUE)
        self.check_common(plan, "armour.boots", 20)
        must = {f["id"]: f["value"]["min"] for f in groups(plan)["and"]["filters"]}
        self.assertEqual(must[T.MOVE_PSEUDO], 20)                       # keeps the worn movement speed
        # cold: 34 now, the boots give 14, target 30 in act 2 -> short by 10 without them
        self.assertEqual(must[T.RES_PSEUDO["Cold"]], 10)
        self.assertNotIn(T.RES_PSEUDO["Lightning"], must)                # 45 - 0 stays above 30
        self.assertIn("Movement speed >= 20", plan["preview"])
        ids = [t["id"] for t in plan["terms"]]
        self.assertIn(T.RES_PSEUDO["Fire"], ids)                         # fire is short: high value
        self.assertNotIn(T.MOVE_PSEUDO, ids)

    def test_deadeye_bow_has_dps_filter(self):
        G = gs("deadeye")
        st = deadeye_state(G)
        plan = T.build_upgrade_plan(G, C, st, "Bow", STATS, LEAGUE)
        self.check_common(plan, "weapon.bow", 20)
        eq = plan["query"]["query"]["filters"].get("equipment_filters", {}).get("filters", {})
        self.assertIn("dps", eq)
        self.assertTrue(any("Lightning" in t["label"] for t in plan["terms"]))

    def test_lich_focus(self):
        G = gs("lich")
        st = lich_state(G)
        plan = T.build_upgrade_plan(G, C, st, "Off hand", STATS, LEAGUE)
        self.check_common(plan, "armour.focus", 52)
        eq = plan["query"]["query"]["filters"]["equipment_filters"]["filters"]
        self.assertGreater(eq["es"]["min"], 84)                          # more ES than the worn focus
        self.assertIn("explicit.stat_124131830", [t["id"] for t in plan["terms"]])   # + level of spell skills
        must = {f["id"]: f["value"]["min"] for f in groups(plan)["and"]["filters"]}
        self.assertEqual(must[T.RES_PSEUDO["Cold"]], 15)                 # 31 - 16 = 15, target 30
        self.assertTrue(plan["preview"].startswith("Searching Focus:"))
        # nothing the Lich doesn't use
        for t in plan["terms"]:
            self.assertNotRegex(t["label"].lower(), r"attack|projectile|accuracy|bow")

    def test_lich_sceptre_worn_still_searches_focus(self):
        G = gs("lich")
        st = lich_state(G, offhand=SCEPTRE)
        plan = T.build_upgrade_plan(G, C, st, "Off hand", STATS, LEAGUE)
        self.assertEqual(plan["category"], "armour.focus")

    def test_arc_ring(self):
        G = gs("arc")
        st = arc_state(G)
        plan = T.build_upgrade_plan(G, C, st, "Ring 1", STATS, LEAGUE)
        self.check_common(plan, "accessory.ring", 74)
        self.assertIn("for Ring 1", plan["preview"])
        labels = " ".join(t["label"].lower() for t in plan["terms"])
        self.assertNotIn("chaos damage", labels)                         # Arc doesn't use chaos damage
        self.assertNotIn("attack", labels)

    def test_ring_picks_weaker_ring(self):
        G = gs("arc")
        st = arc_state(G)
        self.assertEqual(T.weaker_ring(G, C, st), "Ring 2")
        del st["equipped"]["Ring 2"]
        self.assertEqual(T.weaker_ring(G, C, st), "Ring 2")              # empty slot first
        plan = T.build_upgrade_plan(G, C, st, "Ring", STATS, LEAGUE)
        self.assertEqual(plan["slot"], "Ring 2")

    def test_empty_slot_and_no_level(self):
        G = gs("arc")
        st = G.default_state()
        G.set_char(st)
        plan = T.build_upgrade_plan(G, C, st, "Off hand", STATS, LEAGUE)
        self.assertEqual(plan["category"], "armour.focus")
        self.assertNotIn("req_filters", plan["query"]["query"]["filters"])
        self.assertEqual(plan["f"], T.F_MIN)                             # anything is an upgrade on nothing

    def test_charm_and_unknown_slots(self):
        G = gs("deadeye")
        st = deadeye_state(G)
        self.assertIn("error", T.build_upgrade_plan(G, C, st, "Charm 1", STATS, LEAGUE))
        self.assertIn("error", T.build_upgrade_plan(G, C, st, "Off hand", STATS, LEAGUE))

    def test_works_without_stat_list(self):
        G = gs("deadeye")
        st = deadeye_state(G)
        plan = T.build_upgrade_plan(G, C, st, "Boots", T.StatIndex(None), LEAGUE)
        self.assertNotIn("error", plan)
        for g in plan["query"]["query"]["stats"]:
            for f in g["filters"]:
                self.assertTrue(f["id"].startswith("pseudo."))

    def test_solve(self):
        t = lambda ppu, good: {"ppu": ppu, "good": good}
        use, k, f, ok = T._solve([t(1, 100), t(1, 50), t(1, 50)], 60)
        self.assertTrue(ok)
        self.assertEqual(k, 3)
        self.assertAlmostEqual(f, 0.3)                                  # 60/200 = 0.3
        use, k, f, ok = T._solve([t(1, 100), t(1, 50), t(1, 50), t(0.1, 10)], 150)
        self.assertTrue(ok)
        self.assertNotIn(1.0, [x["good"] for x in use if x["ppu"] == 0.1])
        self.assertEqual(len(use), 3)                                   # the weak stat is dropped
        self.assertAlmostEqual(f, 0.75)
        use, k, f, ok = T._solve([t(1, 10)], 500)
        self.assertFalse(ok)
        self.assertEqual(f, T.F_MAX)
        self.assertEqual(T._solve([], 5)[3], False)

    def test_merge_res(self):
        terms = {f"stat:{T.RES_PSEUDO[e]}": {"kind": "stat", "id": T.RES_PSEUDO[e], "ppu": 0.5, "good": 30,
                                              "pts": 15, "label": e} for e in ("Fire", "Cold", "Lightning")}
        out = T._merge_res(terms)
        self.assertEqual(list(out), ["stat:" + T.TOTAL_ELE_RES])
        terms["stat:" + T.RES_PSEUDO["Fire"]]["ppu"] = 5.0             # fire is short: keep apart
        self.assertEqual(len(T._merge_res(terms)), 3)


# ---------------------------------------------------------------- base search (Crafting tab)

class BaseSearch(NoNetwork):
    def test_base_plan(self):
        G = gs("lich")
        plan = T.build_base_plan(G, C, "Runed Focus", 52, LEAGUE)
        q = plan["query"]["query"]
        self.assertEqual(q["type"], "Runed Focus")
        self.assertEqual(q["filters"]["type_filters"]["filters"]["ilvl"]["min"], 52)
        self.assertEqual(q["stats"][0]["filters"][0], {"id": T.AFFIX_COUNT, "value": {"max": 2}})
        self.assertEqual(q["filters"]["misc_filters"]["filters"]["corrupted"]["option"], "false")
        self.assertIn("error", T.build_base_plan(G, C, "Not A Base", 1, LEAGUE))

    def test_base_hint(self):
        item = {"base": "Runed Focus", "raw": "Item Class: Foci\nRarity: Rare\nX\nRuned Focus\n--------\nItem Level: 52\n"}
        fresh = [("WORTH CRAFTING?", "gold"),
                 ("NO, START FRESH: a white Runed Focus crafted the same way does better (about +40 points vs +10).", "bad")]
        self.assertEqual(T.base_hint(fresh, item), ("Runed Focus", 52))
        better = fresh + [("  Base: Whorl Focus (needs level 51) has 30% more energy shield and can drop at this item level.", "mid")]
        self.assertEqual(T.base_hint(better, item), ("Whorl Focus", 52))
        bow = [("  Base: Dualstring Bow hits 25% harder before mods and can drop at this item level.", "mid")]
        self.assertEqual(T.base_hint(bow, item), ("Dualstring Bow", 52))
        self.assertIsNone(T.base_hint([("YES: worth crafting.", "good"),
                                       ("  Base: as strong as any base of this type you can get at this level.", "dim")], item))

    def test_hint_picks_right_defence_base(self):
        G = gs("deadeye")
        item = G.parse_item(BOOTS)
        lines = [("NO: even perfect rolls on the open slots only reach 0 points, so it can't beat what you "
                  "wear. Look for a better base or a different slot.", "bad"),
                 ("  Base: gives armour; Lightning Arrow Deadeye gets more from evasion bases.", "mid")]
        base, ilvl = T.base_hint(lines, item, C, "deadeye")
        self.assertEqual(ilvl, 19)
        self.assertIn("ev", C.data()["bases"][base]["p"])                # an evasion base
        self.assertLessEqual(C.data()["bases"][base]["lvl"], 19)
        self.assertIsNone(T.base_hint(lines, item))                      # no craft data: no guess
        G2 = gs("lich")
        sc = G2.parse_item(SCEPTRE)
        base, _ = T.base_hint([("  Base: a sceptre; ED Contagion Lich uses a focus in the off hand (energy "
                                "shield + spell mods), so craft on a focus instead.", "bad")], sc, C, "lich")
        self.assertEqual(C.data()["bases"][base]["c"], "Focus")

    def test_hint_matches_craft_wording(self):
        """The Crafting tab's own sentences still parse (catches a rewording in craft.py)."""
        G = gs("lich")
        note = C._base_note("Runed Focus", 82)
        if note and "can drop" in note[0]:
            self.assertIsNotNone(T.base_hint([("  " + note[0], note[1])], {"raw": "Item Level: 82"}))
        with open(os.path.join(REPO, "craft.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn("NO, START FRESH: a white {base_name} crafted the same way", src)


# ---------------------------------------------------------------- network rules

class FakeRequest:
    def __init__(self, doc=None, headers=None, exc=None):
        self.doc, self.headers, self.exc, self.calls = doc, headers or {}, exc, []

    def __call__(self, url, body=None):
        self.calls.append((url, body))
        if self.exc:
            raise self.exc
        return self.doc, self.headers


class Network(NoNetwork):
    def test_search_url_and_result(self):
        fake = FakeRequest(fixture("trade2_search_response.json"), fixture("trade2_search_headers.json"))
        res = T.search({"query": {}}, LEAGUE, request=fake, now=1000.0)
        url, body = fake.calls[0]
        self.assertEqual(url, "https://www.pathofexile.com/api/trade2/search/poe2/Conquerors%20of%20Wraeclast")
        self.assertEqual(body, {"query": {}})
        self.assertEqual(res["total"], 4)
        self.assertTrue(res["url"].startswith(
            "https://www.pathofexile.com/trade2/search/poe2/Conquerors%20of%20Wraeclast/"))
        self.assertTrue(res["url"].endswith(res["id"]))

    def test_one_search_per_gap(self):
        fake = FakeRequest(fixture("trade2_search_response.json"), {})
        T.search({}, LEAGUE, request=fake, now=1000.0)
        with self.assertRaises(T.RateLimited) as cm:
            T.search({}, LEAGUE, request=fake, now=1002.0)
        self.assertEqual(cm.exception.wait, 3)
        self.assertEqual(str(cm.exception), "Trade site is rate limiting, try again in 3 s")
        self.assertEqual(len(fake.calls), 1)                            # the second click sent nothing
        T.search({}, LEAGUE, request=fake, now=1000.0 + T.MIN_GAP)

    def test_limit_headers(self):
        h = fixture("trade2_search_headers.json")
        self.assertEqual(T.limit_wait(h), 0)                            # 1 of 5 used: fine
        h_full = dict(h, **{"X-Rate-Limit-Ip-State": "5:10:0,5:60:0,5:300:0,5:21600:0"})
        self.assertEqual(T.limit_wait(h_full), 10)                      # 5 of 5 in 10 s: wait 10 s
        h_pen = dict(h, **{"X-Rate-Limit-Ip-State": "6:10:60,6:60:0,6:300:0,6:21600:0"})
        self.assertEqual(T.limit_wait(h_pen), 60)                       # penalty running
        self.assertEqual(T.limit_wait({"Retry-After": "42"}), 42)
        self.assertEqual(T.limit_wait({}), 0)

    def test_full_limit_blocks_next_search(self):
        h_full = dict(fixture("trade2_search_headers.json"), **{"X-Rate-Limit-Ip-State": "5:10:0,5:60:0,5:300:0,5:21600:0"})
        fake = FakeRequest(fixture("trade2_search_response.json"), h_full)
        T.search({}, LEAGUE, request=fake, now=1000.0)
        self.assertAlmostEqual(T.wait_needed(now=1006.0), 4.0)
        self.assertEqual(T.wait_needed(now=1011.0), 0.0)

    def test_429(self):
        fake = FakeRequest(exc=T.RateLimited(30))
        with self.assertRaises(T.RateLimited):
            T.search({}, LEAGUE, request=fake, now=1000.0)
        self.assertGreaterEqual(T.wait_needed(now=1001.0), 29)

    def test_error_message(self):
        fake = FakeRequest({"error": {"code": 2, "message": "Query is too complex."}}, {})
        with self.assertRaises(T.TradeError) as cm:
            T.search({}, LEAGUE, request=fake, now=1000.0)
        self.assertIn("Query is too complex", str(cm.exception))

    def test_only_trade_site_https(self):
        for url in ("http://www.pathofexile.com/api/trade2/data/stats", "https://evil.example/api",
                    "https://pathofexile.com.evil.example/x"):
            with self.assertRaises(T.TradeError):
                T._check_url(url)
        T._check_url("https://www.pathofexile.com/api/trade2/data/stats")

    def test_request_headers_carry_nothing_about_the_player(self):
        seen = {}

        class Opener:
            def open(self, req, timeout=None):
                seen["req"], seen["timeout"] = req, timeout
                raise OSError("stop")
        real = urllib.request.build_opener
        urllib.request.build_opener = lambda *a: Opener()
        try:
            with self.assertRaises(T.TradeError):
                T._request("https://www.pathofexile.com/api/trade2/search/poe2/x", {"query": {}})
        finally:
            urllib.request.build_opener = real
        hdrs = {k.lower(): v for k, v in seen["req"].header_items()}
        self.assertEqual(hdrs["user-agent"], "PoE2-Gear-Scout")
        self.assertNotIn("cookie", hdrs)
        self.assertNotIn("authorization", hdrs)
        self.assertEqual(seen["timeout"], T.TIMEOUT)


class StatsCache(NoNetwork):
    def setUp(self):
        super().setUp()
        self.dir = tempfile.mkdtemp()
        T._stats_mem.clear()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)
        T._stats_mem.clear()
        super().tearDown()

    def test_download_cache_and_weekly_refresh(self):
        fake = FakeRequest(fixture("trade2_stats_subset.json"), {})
        idx = T.load_stats(self.dir, request=fake, now=1000.0)
        self.assertEqual(len(fake.calls), 1)
        self.assertGreater(len(idx), 200)
        self.assertTrue(os.path.exists(os.path.join(self.dir, T.CACHE_FILE)))
        T._stats_mem.clear()
        T.load_stats(self.dir, request=fake, now=1000.0 + 86400)         # a day later: cache
        self.assertEqual(len(fake.calls), 1)
        T._stats_mem.clear()
        T.load_stats(self.dir, request=fake, now=1000.0 + 8 * 86400)     # a week later: refresh
        self.assertEqual(len(fake.calls), 2)

    def test_stale_cache_used_when_offline(self):
        T.load_stats(self.dir, request=FakeRequest(fixture("trade2_stats_subset.json"), {}), now=1000.0)
        T._stats_mem.clear()
        idx = T.load_stats(self.dir, request=FakeRequest(exc=T.TradeError("offline")), now=1000.0 + 30 * 86400)
        self.assertGreater(len(idx), 200)

    def test_nothing_at_all(self):
        idx = T.load_stats(self.dir, request=FakeRequest(exc=T.TradeError("offline")), now=1000.0)
        self.assertEqual(len(idx), 0)

    def test_league(self):
        leagues = [l["id"] for l in fixture("trade2_leagues.json")["result"]]
        T._leagues.update(list=None, at=0.0)
        self.assertEqual(T.pick_league(self.dir, fetch=lambda: leagues), LEAGUE)
        with open(os.path.join(self.dir, "prices.json"), "w", encoding="utf-8") as f:
            json.dump({"league": "Standard", "overrides": {}}, f)
        self.assertEqual(T.pick_league(self.dir, fetch=lambda: leagues), "Standard")

    def test_find_upgrade_end_to_end(self):
        G = gs("deadeye")
        st = deadeye_state(G)
        shutil.copy(os.path.join(FIX, "trade2_stats_subset.json"), os.path.join(self.dir, "x.json"))

        def fake(url, body=None):
            if url.endswith("/data/stats"):
                return fixture("trade2_stats_subset.json"), {}
            return fixture("trade2_search_response.json"), fixture("trade2_search_headers.json")
        T._leagues.update(list=None, at=0.0)
        res = T.find_upgrade(G, C, st, "Boots", self.dir, request=fake, leagues=lambda: [LEAGUE])
        self.assertNotIn("error", res)
        self.assertEqual(res["result"]["total"], 4)
        again = T.find_upgrade(G, C, st, "Boots", self.dir, request=fake, leagues=lambda: [LEAGUE])
        self.assertTrue(again.get("limited"))                            # second click within 5 s
        self.assertIn("try again in", again["error"])


class Packaging(unittest.TestCase):
    def test_shipped_and_protected(self):
        import updater
        self.assertIn(T.CACHE_FILE, updater.PROTECTED_FILES)
        with open(os.path.join(REPO, "manifest.json"), encoding="utf-8") as f:
            self.assertIn("trade.py", json.load(f)["files"])
        with open(os.path.join(REPO, ".gitignore"), encoding="utf-8") as f:
            self.assertIn(T.CACHE_FILE, f.read())


if __name__ == "__main__":
    unittest.main()
