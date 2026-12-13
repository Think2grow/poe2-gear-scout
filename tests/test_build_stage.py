"""Build stage: Mordecai decides when stats like crit start counting in Gear Scout's scores."""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import build_profiles as BP   # noqa: E402
import mordecai as M          # noqa: E402
import publish                # noqa: E402
import updater                # noqa: E402

QUIVER = """Item Class: Quivers
Rarity: Rare
Behemoth Bite
Fire Quiver
--------
Requires: Level 8
--------
Item Level: 19
--------
Adds 3 to 5 Fire damage to Attacks (implicit)
--------
Adds 3 to 9 Fire damage to Attacks
+15 to Accuracy Rating
34% increased Critical Hit Chance for Attacks
"""

_G = None


def deadeye():
    global _G
    if _G is None:
        os.environ["GEAR_SCOUT_BUILD"] = "deadeye"
        try:
            spec = importlib.util.spec_from_file_location("gs_stage_deadeye", os.path.join(REPO, "poe2_gear_scout.py"))
            _G = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_G)
        finally:
            del os.environ["GEAR_SCOUT_BUILD"]
    _G.set_char({})
    _G.set_stage({})
    return _G


class Stage(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.G = deadeye()

    def tearDown(self):
        self.G.set_stage({})
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_defaults(self):
        self.assertEqual(BP.stage_defaults(BP.BUILTINS["deadeye"]), {"crit": False})
        self.assertEqual(BP.stage_defaults(BP.BUILTINS["arc"]), {})        # spells always score crit
        self.assertEqual(BP.stage_defaults(BP.BUILTINS["lich"]), {})       # DoT never crits
        k = BP.knobs(BP.BUILTINS["deadeye"])
        self.assertFalse(k["model"]["crit"])
        self.assertIn("critical", k["dead"])

    def test_save_and_load(self):
        BP.save_stage(self.dir, "deadeye", "crit", True, "took the crit nodes", 80, today="2026-12-13")
        st = BP.load_stage(self.dir, "deadeye")
        self.assertEqual(st["crit"], {"on": True, "reason": "took the crit nodes", "date": "2026-12-13",
                                      "tree_crit_inc": 80.0})
        self.assertEqual(BP.load_stage(self.dir, "arc"), {})
        k = BP.knobs(BP.BUILTINS["deadeye"], st)
        self.assertTrue(k["model"]["crit"])
        self.assertNotIn("critical", k["dead"])
        self.assertTrue(BP.CRIT_KEYS <= k["model"]["keys"])
        self.assertEqual(k["crit_inc_base"], 80.0)

    def test_crit_waits_then_counts(self):
        G = self.G
        st = G.default_state()
        G.set_panel(st, {e: 20.0 for e in G.ELEMENTS}, 3)
        item = G.parse_item(QUIVER)
        off = "\n".join(G.evaluate(item, st))
        self.assertIn("Critical Hit Chance for Attacks  (not counted yet", off)
        G.set_stage({"crit": {"on": True, "reason": "ready"}})
        on = "\n".join(G.evaluate(item, st))
        self.assertNotIn("not counted yet", on)
        self.assertIn("Damage changes:", on)
        self.assertGreater(G.attack_damage([item]), 0)
        G.set_stage({})
        self.assertIn("not counted yet", "\n".join(G.evaluate(item, st)))
        self.assertIn("critical", G.DEAD_STAT_WORDS)

    def test_mordecai_sets_it(self):
        G = self.G
        session = M.Session(self.dir)
        box = M.ToolBox(G, lambda: G.default_state(), session, M.GameData(self.dir), self.dir)
        seen = []
        box.notify = lambda kind, p: seen.append((kind, p))
        ch = json.loads(box.run("get_character", {})[0])
        self.assertEqual(ch["build_stage"]["crit"]["on"], False)
        data = {"switch": "crit", "on": True, "reason": "Level 70, crit nodes taken", "tree_crit_inc": 90}
        self.assertIsNone(M.validate_input("set_build_stage", data))
        res = json.loads(box.run("set_build_stage", data)[0])
        self.assertTrue(res["now"]["on"])
        self.assertTrue(G.K["model"]["crit"])
        self.assertEqual(seen[0][0], "stage")
        self.assertEqual(BP.load_stage(self.dir, "deadeye")["crit"]["on"], True)
        res = json.loads(box.run("set_build_stage", {"switch": "crit", "on": True, "reason": " "})[0])
        self.assertIn("error", res)

    def test_user_file_is_protected(self):
        self.assertTrue(updater.is_protected(BP.STAGE_FILE))
        self.assertTrue(updater.is_protected(BP.STAGE_FILE + ".tmp"))
        self.assertIn(BP.STAGE_FILE, publish.USER_FILES)
        with open(os.path.join(REPO, ".gitignore"), encoding="utf-8") as f:
            self.assertIn(BP.STAGE_FILE, f.read().split())


if __name__ == "__main__":
    unittest.main()
