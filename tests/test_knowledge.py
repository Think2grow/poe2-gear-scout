"""Mordecai's saved knowledge: a line rated once is scored by the checker from then on, with no API call."""
import json
import os
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tests"))
import mordecai as M                  # noqa: E402
import publish                        # noqa: E402
import updater                        # noqa: E402
from test_build_stage import deadeye  # noqa: E402

BOW = """Item Class: Bows
Rarity: Rare
Test Bow
Composite Bow
--------
Physical Damage: 28-46
Attacks per Second: 1.20
--------
Item Level: 35
--------
Grants 4 Life per Enemy Hit
"""
BOW_BIG = BOW.replace("Grants 4 Life", "Grants 8 Life")
RING = """Item Class: Rings
Rarity: Rare
Test Loop
Sapphire Ring
--------
Item Level: 28
--------
+29% to Cold Resistance (implicit)
--------
11% increased Rarity of Items found
"""


class Knowledge(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.G = deadeye()
        self.G.load_learned({})
        self.box = M.ToolBox(self.G, lambda: self.state, M.Session(self.dir), M.GameData(self.dir), self.dir)
        self.state = self.G.default_state()
        self.G.set_panel(self.state, {e: 20.0 for e in self.G.ELEMENTS}, 3)
        self.state["equipped"]["Bow"] = BOW.replace("Grants 4 Life per Enemy Hit", "+10 to Accuracy Rating")

    def tearDown(self):
        self.G.load_learned({})
        shutil.rmtree(self.dir, ignore_errors=True)

    def tool(self, name, data):
        self.assertIsNone(M.validate_input(name, data))
        text, err = self.box.run(name, data)
        return json.loads(text), err

    def check(self, raw):
        return "\n".join(self.G.evaluate(self.G.parse_item(raw), self.state))

    def test_unrated_line_offers_mordecai(self):
        out = self.check(BOW)
        self.assertIn("Grants 4 Life per Enemy Hit  (not scored) Ask Mordecai", out)
        q = self.G.rate_question({"name": "Test Bow", "base": "Composite Bow"}, "Grants 4 Life per Enemy Hit")
        self.assertIn("Grants 4 Life per Enemy Hit", q)

    def test_rate_once_then_scored_locally(self):
        before = self.G.learned_points(self.G.parse_item(BOW))
        self.assertEqual(before, 0.0)
        res, err = self.tool("rate_stat", {"line": "Grants 4 Life per Enemy Hit", "verdict": "rated",
                                           "points_per": 1.5, "points": None, "reason": "steady sustain for a fast bow",
                                           "source": "https://www.poe2wiki.net/wiki/Life_on_hit"})
        self.assertFalse(err)
        self.assertEqual(res["this_roll_points"], 6.0)
        self.assertEqual(self.G.learned_points(self.G.parse_item(BOW)), 6.0)
        self.assertEqual(self.G.learned_points(self.G.parse_item(BOW_BIG)), 12.0)     # scales with the roll
        out = self.check(BOW)
        self.assertIn("(rated by Mordecai: +6, steady sustain for a fast bow)", out)
        self.assertIn("rated by Mordecai +6", out)                                    # in the points line
        self.assertNotIn("Ask Mordecai", out)
        with open(os.path.join(self.dir, M.KNOWLEDGE_FILE), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertIn("grants # life per enemy hit", doc["ratings"]["deadeye"])
        res, _ = self.tool("recall", {"query": "life per enemy hit"})
        self.assertTrue(res["found"])
        self.assertEqual(res["ratings"][0]["per"], 1.5)

    def test_useless_and_refusals(self):
        res, _ = self.tool("rate_stat", {"line": "11% increased Rarity of Items found", "verdict": "useless",
                                         "reason": "loot only", "source": "game data"})
        self.assertTrue(res["saved"])
        self.assertIn("(rated by Mordecai: 0, loot only)", self.check(RING))
        res, _ = self.tool("rate_stat", {"line": "+40 to maximum Life", "verdict": "rated", "points_per": 1,
                                         "reason": "x", "source": "x"})
        self.assertIn("already scores", res["error"])
        res, _ = self.tool("rate_stat", {"line": "14% increased Critical Hit Chance for Attacks", "verdict": "rated",
                                         "points_per": 1, "reason": "x", "source": "x"})
        self.assertIn("set_build_stage", res["error"])
        res, _ = self.tool("rate_stat", {"line": "Grants 4 Life per Enemy Hit", "verdict": "rated",
                                         "reason": "x", "source": "x"})
        self.assertIn("error", res)

    def test_notes(self):
        res, _ = self.tool("recall", {"query": "crit timing"})
        self.assertFalse(res["found"])
        self.tool("remember", {"topic": "Crit timing", "note": "Go crit after the second ascendancy", "source": "maxroll"})
        self.tool("remember", {"topic": "crit timing", "note": "Go crit at level 70 with Precise Point", "source": "maxroll"})
        res, _ = self.tool("recall", {"query": "crit"})
        self.assertEqual([n["note"] for n in res["notes"]], ["Go crit at level 70 with Precise Point"])

    def test_user_file_is_protected(self):
        self.assertTrue(updater.is_protected(M.KNOWLEDGE_FILE))
        self.assertTrue(updater.is_protected(M.KNOWLEDGE_FILE + ".tmp"))
        self.assertIn(M.KNOWLEDGE_FILE, publish.USER_FILES)
        with open(os.path.join(REPO, ".gitignore"), encoding="utf-8") as f:
            self.assertIn(M.KNOWLEDGE_FILE, f.read().split())


if __name__ == "__main__":
    unittest.main()
