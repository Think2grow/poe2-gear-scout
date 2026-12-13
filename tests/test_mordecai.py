"""Mordecai tests (mordecai.py). Owner only (not shipped to players). No network: the API is a local
fake server replaying recorded streams (tests/fixtures/mordecai_stream_*.sse).

    py -3 -m unittest tests.test_mordecai

Keys here are fakes built by joining pieces, so no key-shaped string sits in the repo.
"""
import http.server
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import mordecai as M   # noqa: E402
import pob_import       # noqa: E402
import publish          # noqa: E402
import updater          # noqa: E402

FIX = os.path.join(REPO, "tests", "fixtures")
FAKE_KEY = "sk" + "-ant-" + "api03-" + "TESTONLY" + "x" * 40
ITEM = """Item Class: Rings
Rarity: Rare
Storm Loop
Sapphire Ring
--------
Item Level: 40
--------
+16% to Cold Resistance (implicit)
--------
+30% to Lightning Resistance
+22% to Fire Resistance
+40 to maximum Mana
"""

_G = None


def readf(path, mode="r"):
    with open(path, mode, **({} if "b" in mode else {"encoding": "utf-8"})) as f:
        return f.read()


def gear():
    """poe2_gear_scout loaded for the arc build (the scorer Mordecai's score_item uses)."""
    global _G
    if _G is None:
        os.environ["GEAR_SCOUT_BUILD"] = "arc"
        try:
            spec = importlib.util.spec_from_file_location("gs_mordecai_arc", os.path.join(REPO, "poe2_gear_scout.py"))
            _G = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(_G)
        finally:
            del os.environ["GEAR_SCOUT_BUILD"]
    _G.set_char({})
    return _G


def fresh_state(G):
    st = G.default_state()
    G.set_panel(st, {e: 20.0 for e in G.ELEMENTS}, 2)
    return st


# the tree and skills of a level-14 Deadeye from a PoB 1.0 export, cut down to the parts Mordecai reads
DEADEYE_XML = """<PathOfBuilding2>
<Build level="14" className="Ranger" ascendClassName="Deadeye"/>
<Skills activeSkillSet="1"><SkillSet id="1">
<Skill enabled="true" label="Lightning Arrow"><Gem nameSpec="Lightning Arrow" level="20"/><Gem nameSpec="Innervate" level="1"/></Skill>
<Skill enabled="false" label="Off"><Gem nameSpec="Frost Bomb" level="20"/></Skill>
</SkillSet></Skills>
<Tree activeSpec="1"><Spec title="Level 1-14 (Act 1)" treeVersion="1_0" nodes="4313,6789,22049,22795,26068,28050,28061,28992,35234,35878,37389,42416,42781,46990,50884,55429,56651,60505,61461,63888"/></Tree>
</PathOfBuilding2>"""


class TmpDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mordecai_test_")
        # the data pack and craft data are read from the app folder: point at the repo's copies
        shutil.copytree(os.path.join(REPO, "mordecai_data"), os.path.join(self.dir, "mordecai_data"))
        shutil.copy(os.path.join(REPO, "craft_data.json"), self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


# ================================================================ the key

class KeyStorage(TmpDir):
    def test_save_load_mask_delete(self):
        self.assertIsNone(M.load_key(self.dir))
        M.save_key("  " + FAKE_KEY + "\n", self.dir)
        self.assertEqual(M.load_key(self.dir), FAKE_KEY)
        masked = M.mask_key(FAKE_KEY)
        self.assertNotIn(FAKE_KEY[10:-4], masked)
        self.assertTrue(masked.startswith(FAKE_KEY[:7]) and masked.endswith(FAKE_KEY[-4:]))
        self.assertTrue(M.delete_key(self.dir))
        self.assertFalse(os.path.exists(os.path.join(self.dir, M.KEY_FILE)))
        self.assertIsNone(M.load_key(self.dir))
        self.assertTrue(M.delete_key(self.dir))          # deleting twice is fine

    def test_rejects_non_keys(self):
        for bad in ("", "hello", "sk" + "-proj-abc", FAKE_KEY[:12]):
            with self.assertRaises(ValueError):
                M.save_key(bad, self.dir)
        self.assertFalse(os.path.exists(os.path.join(self.dir, M.KEY_FILE)))

    def test_key_never_in_settings_or_session(self):
        M.save_key(FAKE_KEY, self.dir)
        M.load_settings(self.dir, write_defaults=True)
        s = M.Session(self.dir)
        s.save()
        for f in (M.SETTINGS_FILE, M.SESSION_FILE):
            self.assertNotIn(FAKE_KEY, readf(os.path.join(self.dir, f)))

    def test_settings_defaults_and_bad_values(self):
        s = M.load_settings(self.dir, write_defaults=True)
        self.assertEqual(s["model"], "auto")
        self.assertTrue(os.path.exists(os.path.join(self.dir, M.SETTINGS_FILE)))
        with open(os.path.join(self.dir, M.SETTINGS_FILE), "w") as f:
            json.dump({"model": "claude-sonnet-5-5", "effort": "silly", "max_tokens": "lots", "zzz": 1,
                       "settings_version": 3}, f)
        s = M.load_settings(self.dir)
        self.assertEqual(s["model"], "claude-sonnet-5-5")
        self.assertEqual(s["effort"], "medium")
        self.assertEqual(s["max_tokens"], M.DEFAULT_SETTINGS["max_tokens"])
        self.assertNotIn("zzz", s)


class ProtectedFiles(unittest.TestCase):
    FILES = (M.KEY_FILE, M.SETTINGS_FILE, M.SESSION_FILE)

    def test_updater_never_touches_them(self):
        for f in self.FILES:
            self.assertTrue(updater.is_protected(f), f)
            self.assertTrue(updater.is_protected(f + ".tmp"), f)

    def test_publish_refuses_them(self):
        for f in self.FILES:
            self.assertIn(f, publish.USER_FILES)

    def test_gitignored(self):
        text = readf(os.path.join(REPO, ".gitignore")).split()
        for f in self.FILES:
            self.assertIn(f, text)

    def test_leak_scan_catches_a_key(self):
        hits = publish.leak_hits("x.py", "key = '" + FAKE_KEY + "'")
        self.assertTrue(any("Anthropic" in str(h) for h in hits), hits)

    def test_owner_only_builder(self):
        self.assertIn("tools/build_mordecai_data.py", publish.OWNER_ONLY)
        self.assertIn("OWNER_SETUP_MORDECAI.txt", publish.OWNER_ONLY)

    def test_runtime_files_in_manifest(self):
        files = json.loads(readf(os.path.join(REPO, "manifest.json")))["files"]
        for f in ("mordecai.py", "mordecai_ui.py", "mordecai_data/tree.json", "mordecai_data/gems.json",
                  "mordecai_data/uniques.json", "mordecai_data/version.json", "assets/glyphs/mordecai.png"):
            self.assertIn(f, files)
        for f in self.FILES + ("tools/build_mordecai_data.py",):
            self.assertNotIn(f, files)


# ================================================================ requests

class RequestShape(unittest.TestCase):
    def setUp(self):
        self.s = dict(M.DEFAULT_SETTINGS)
        self.sys = M.system_prompt({"game_version": "1.0", "pob_version": "0.24.0", "pob_date": "2026-12-08"})

    def test_body(self):
        msgs = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
        b = M.build_request(self.s, self.sys, msgs)
        self.assertEqual(b["model"], "claude-sonnet-5-5")
        self.assertTrue(b["stream"])
        self.assertEqual(b["system"][-1]["cache_control"], {"type": "ephemeral", "ttl": "1h"})
        self.assertEqual(b["cache_control"], {"type": "ephemeral", "ttl": "1h"})
        b5 = M.build_request(dict(self.s, cache_ttl="5m"), self.sys, msgs)
        self.assertEqual(b5["cache_control"], {"type": "ephemeral"})
        self.assertEqual(b["output_config"], {"effort": "medium"})
        self.assertEqual(b["fallbacks"], "default")
        for banned in ("thinking", "temperature", "top_p", "top_k", "tool_choice"):
            self.assertNotIn(banned, b)                    # Opus 5.5 rejects these (400)
        names = [t["name"] for t in b["tools"]]
        self.assertEqual(names[-2:], ["web_search", "web_fetch"])
        self.assertEqual(b["tools"][-2]["type"], "web_search_20260318")
        self.assertEqual(b["tools"][-1]["type"], "web_fetch_20260318")
        for t in b["tools"][:-2]:
            self.assertTrue(t["eager_input_streaming"])
            self.assertFalse(t["input_schema"]["additionalProperties"])
            self.assertTrue(t["description"])
        self.assertIs(b["messages"], msgs)
        json.dumps(b)                                       # serializable

    def test_stable_prefix(self):
        """Tools and system are byte-identical across requests (prompt cache)."""
        a = M.build_request(self.s, self.sys, [{"role": "user", "content": "a"}])
        b = M.build_request(self.s, self.sys, [{"role": "user", "content": "b"}], container="c1")
        self.assertEqual(json.dumps(a["tools"]), json.dumps(b["tools"]))
        self.assertEqual(json.dumps(a["system"]), json.dumps(b["system"]))
        self.assertEqual(b["container"], "c1")

    def test_headers(self):
        b = M.build_request(self.s, self.sys, [])
        h = M.request_headers(FAKE_KEY, b)
        self.assertEqual(h["anthropic-version"], "2026-10-21")
        self.assertEqual(h["x-api-key"], FAKE_KEY); self.assertNotIn("authorization", h)
        self.assertEqual(h["anthropic-beta"], "server-side-fallback-2026-07-01")
        s = dict(self.s, fallbacks=False, web_search=False)
        b = M.build_request(s, self.sys, [])
        self.assertNotIn("anthropic-beta", M.request_headers(FAKE_KEY, b))
        self.assertNotIn("web_search", [t["name"] for t in b["tools"]])

    def test_system_prompt_rules(self):
        low = self.sys.lower()
        self.assertIn("1.0", self.sys)
        self.assertIn("us english", low)
        self.assertIn("pathofexile.com", low)
        self.assertIn("one step at a time", low)

    def test_only_anthropic(self):
        with self.assertRaises(M.MordecaiError):
            M._check_url("https://example.com/v1/messages")
        self.assertEqual(M.API_URL, "https://api.anthropic.com/v1/messages")

    def test_validate_input(self):
        self.assertIsNone(M.validate_input("search_passives", {"query": "arc"}))
        self.assertIsNotNone(M.validate_input("search_passives", {}))
        self.assertIsNotNone(M.validate_input("search_passives", {"query": 3}))
        self.assertIsNotNone(M.validate_input("search_passives", {"query": "a", "bogus": 1}))
        self.assertIsNotNone(M.validate_input("search_passives", {"query": "a", "kind": "huge"}))
        self.assertIsNotNone(M.validate_input("nearby_notables", {"max_points": True}))
        self.assertIsNotNone(M.validate_input("nope", {}))


# ================================================================ streaming

class Streaming(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(FIX, name), "rb") as f:
            return f.read().splitlines(keepends=True)

    def test_tool_turn(self):
        seen = []
        ui = {"text": lambda s: seen.append(("t", s)), "tool": lambda n, d: seen.append(("tool", n, d))}
        a = M.Assembler(ui)
        for ev, data in M.iter_sse(self.read("mordecai_stream_tool.sse")):
            a.feed(ev, data)
        m = a.message()
        self.assertTrue(a.done)
        self.assertEqual(m["stop_reason"], "tool_use")
        types = [b["type"] for b in m["content"]]
        self.assertEqual(types, ["thinking", "text", "tool_use", "tool_use"])
        self.assertTrue(m["content"][0]["signature"])          # thinking block kept intact for replay
        self.assertEqual(m["content"][1]["text"], "Let me check your character first.")
        self.assertEqual(m["content"][2]["input"], {})
        self.assertEqual(m["content"][3]["input"], {"query": "lightning penetrates", "kind": "notable"})
        self.assertEqual(m["usage"]["output_tokens"], 96)
        self.assertEqual(m["usage"]["cache_creation_input_tokens"], 5120)
        self.assertIn(("tool", "search_passives", {"query": "lightning penetrates", "kind": "notable"}), seen)

    def test_text_turn_with_search(self):
        a = M.Assembler({})
        for ev, data in M.iter_sse(self.read("mordecai_stream_text.sse")):
            a.feed(ev, data)
        m = a.message()
        self.assertEqual(m["stop_reason"], "end_turn")
        self.assertEqual([b["type"] for b in m["content"]], ["server_tool_use", "web_search_tool_result", "text"])
        self.assertEqual(m["content"][0]["input"], {"query": "poe2 1.0 arc patch notes"})
        self.assertIn("Surging Currents", m["content"][2]["text"])
        self.assertEqual(len(m["content"][2]["citations"]), 1)
        self.assertEqual(m["usage"]["server_tool_use"]["web_search_requests"], 1)
        c = M.cost_of(m["usage"], m["model"])
        expect = (980 * 4 + 5120 * 0.2 + 210 * 20) / 1e6 + 0.01
        self.assertAlmostEqual(c, expect, places=9)

    def test_bad_json_is_flagged(self):
        a = M.Assembler({})
        a.feed("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "tool_use", "id": "toolu_x", "name": "get_gem", "input": {}}})
        a.feed("content_block_delta", {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "input_json_delta", "partial_json": "{\"name\": \"Ar"}})
        a.feed("content_block_stop", {"type": "content_block_stop", "index": 0})
        self.assertEqual(a.message()["bad_json"], {"toolu_x": "{\"name\": \"Ar"})

    def test_stream_error_event(self):
        a = M.Assembler({})
        with self.assertRaises(M.MordecaiError) as cm:
            a.feed("error", {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}})
        self.assertEqual(cm.exception.kind, "overloaded")

    def test_sse_framing(self):
        lines = [": comment\n", "event: ping\n", "data: {\"type\":\"ping\"}\n", "\n",
                 "data: {\"a\":\n", "data: 1}\n", "\n"]
        self.assertEqual(list(M.iter_sse(lines)), [("ping", {"type": "ping"}), ("message", {"a": 1})])


# ================================================================ errors

class Errors(unittest.TestCase):
    def err(self, status, etype, message="x", code=None, headers=None):
        e = {"type": etype, "message": message}
        if code:
            e["details"] = {"error_code": code}
        return M.error_from(status, json.dumps({"type": "error", "error": e}), headers)

    def test_mapping(self):
        e = self.err(401, "authentication_error", "invalid authentication credentials")
        self.assertEqual(e.kind, "auth")
        self.assertIn("turned off or is wrong", e.message)
        self.assertEqual(self.err(429, "rate_limit_error").kind, "busy")
        r = self.err(429, "rate_limit_error", headers={"retry-after": "12"})
        self.assertEqual(r.retry_after, 12.0)
        self.assertIn("12 seconds", r.message)
        self.assertEqual(self.err(529, "overloaded_error").kind, "overloaded")
        self.assertEqual(self.err(500, "api_error").kind, "server")
        self.assertEqual(self.err(404, "not_found_error").kind, "model")
        self.assertEqual(self.err(403, "permission_error").kind, "permission")
        self.assertEqual(M.error_from(502, "<html>bad gateway</html>").kind, "server")

    def test_budget(self):
        for e in (self.err(429, "rate_limit_error", code="enforced_spend_limit_reached"),
                  self.err(400, "invalid_request_error",
                           "You have reached your specified workspace API usage limits. You will regain access on 2027-01-01 at 00:00 UTC."),
                  self.err(400, "invalid_request_error", "You have reached your specified API usage limits."),
                  self.err(402, "billing_error")):
            self.assertEqual(e.kind, "budget")
            self.assertIn("monthly Mordecai budget is used up", e.message)
        self.assertEqual(self.err(400, "invalid_request_error", "messages: bad").kind, "request")


# ================================================================ tools on the real data

class Tools(TmpDir):
    def setUp(self):
        super().setUp()
        self.G = gear()
        self.state = fresh_state(self.G)
        self.session = M.Session(self.dir)
        self.data = M.GameData(self.dir)
        self.box = M.ToolBox(self.G, lambda: self.state, self.session, self.data, self.dir)

    def run_tool(self, name, data):
        self.assertIsNone(M.validate_input(name, data))
        text, err = self.box.run(name, data)
        self.assertNotIn("[cut", text)
        return (json.loads(text) if text[:1] in "[{" else text), err

    def test_data_version(self):
        v = self.data.version()
        self.assertEqual(v["game_version"], "1.0")
        self.assertIn("PoE2 1.0", self.data.label())
        size = sum(os.path.getsize(os.path.join(self.dir, "mordecai_data", f)) for f in os.listdir(os.path.join(self.dir, "mordecai_data")))
        self.assertLess(size, 8 * 1024 * 1024)

    def test_gems(self):
        res, err = self.run_tool("get_gem", {"name": "Arc"})
        self.assertFalse(err)
        self.assertEqual(res[0]["n"], "Arc")
        self.assertIn("Lightning", res[0]["tags"])
        res, _ = self.run_tool("search_gems", {"query": "lightning", "support": True, "limit": 5})
        self.assertTrue(res and all(g["support"] for g in res))

    def test_uniques(self):
        res, _ = self.run_tool("search_uniques", {"query": "choir of the storm"})
        self.assertEqual(res[0]["n"], "Choir of the Storm")

    def test_passives(self):
        res, _ = self.run_tool("search_passives", {"query": "lightning penetration", "kind": "notable"})
        self.assertIsInstance(res, (list, dict))
        res, _ = self.run_tool("search_passives", {"query": "chaos inoculation"})
        self.assertEqual(res[0]["kind"], "keystone")
        res, _ = self.run_tool("get_passive", {"name_or_id": "Chaos Inoculation"})
        self.assertTrue(res[0]["stats"] and res[0]["neighbors"])
        cls = self.box.player_class()[0]
        res, err = self.run_tool("nearby_notables", {})     # no tree imported: from the class start
        self.assertFalse(err)
        self.assertIn(cls, res["from"])
        self.assertTrue(res["notables"])

    def test_class_versions_of_shared_start_notables(self):
        # Duelist and Mercenary share a start; the same nodes are different notables for each (PoE2 1.0).
        self.state["pob"] = {"class": "Duelist", "ascendancy": None, "tree": {}}
        res, err = self.run_tool("nearby_notables", {"max_points": 7})
        self.assertFalse(err)
        names = {n["name"] for n in res["notables"]}
        self.assertTrue({"Guts and Glory", "Untouchable", "Effortless Grace"} <= names, names)
        self.assertFalse({"Remorseless", "Battle-hardened"} & names)
        res, _ = self.run_tool("path_between", {"to": "Guts and Glory"})
        self.assertEqual(res["from"], "DUELIST")
        self.assertEqual(res["to"], "Guts and Glory")
        res, _ = self.run_tool("get_passive", {"name_or_id": "Untouchable"})
        self.assertIn("10% increased Block chance", res[0]["stats"])
        self.state["pob"] = {"class": "Mercenary", "ascendancy": None, "tree": {}}
        res, _ = self.run_tool("nearby_notables", {"max_points": 6})
        names = {n["name"] for n in res["notables"]}
        self.assertTrue({"Remorseless", "Battle-hardened"} <= names, names)
        # class unknown: the node says what each class sees there
        self.data.set_variant(None, None)
        hit = self.data.search_passives("Untouchable")[0]
        self.assertEqual(hit["name_for_class"], {"Duelist": "Untouchable"})

    def test_witch_sees_living_death_where_ranger_sees_rapid_recharge(self):
        # Node 17973: Rapid Recharge for most classes, Living Death for the Witch (and so every Lich).
        self.state["pob"] = {"class": "Ranger", "ascendancy": "Deadeye", "tree": {}}
        res, _ = self.run_tool("get_passive", {"name_or_id": "17973"})
        self.assertEqual(res[0]["name"], "Rapid Recharge")
        self.assertEqual(res[0]["other_classes_see"], {"Witch": "Living Death"})
        self.state["pob"] = {"class": "Witch", "ascendancy": "Lich", "tree": {}}
        res, _ = self.run_tool("get_passive", {"name_or_id": "17973"})
        self.assertEqual(res[0]["name"], "Living Death")
        self.assertEqual(res[0]["other_classes_see"], {"other classes": "Rapid Recharge"})
        res, _ = self.run_tool("nearby_notables", {"max_points": 20, "query": "Rapid Recharge"})
        self.assertFalse(any(n["name"] == "Rapid Recharge" for n in res["notables"]))
        # a Ranger asking about a Lich build: for_class gives the Witch's versions, from the Witch start
        self.state["pob"] = {"class": "Ranger", "ascendancy": "Deadeye", "tree": {}}
        res, _ = self.run_tool("get_passive", {"name_or_id": "17973", "for_class": "Lich"})
        self.assertEqual(res[0]["name"], "Living Death")
        res, _ = self.run_tool("path_between", {"to": "17973", "for_class": "lich"})
        self.assertEqual((res["from"], res["to"], res["for_class"]), ("WITCH", "Living Death", "Lich"))
        res, _ = self.run_tool("nearby_notables", {"max_points": 6, "for_class": "Witch"})
        self.assertIn("Witch", res["from"])
        res, _ = self.run_tool("get_passive", {"name_or_id": "17973"})        # back to the player's own view
        self.assertEqual(res[0]["name"], "Rapid Recharge")
        res, err = self.run_tool("get_passive", {"name_or_id": "17973", "for_class": "Wizard"})
        self.assertIn("Unknown class", res["error"])

    def test_abyssal_lich_nodes(self):
        self.state["pob"] = {"class": "Witch", "ascendancy": "Abyssal Lich", "tree": {}}
        res, _ = self.run_tool("search_passives", {"query": "Steward of Kulemak"})
        self.assertEqual(res[0]["ascendancy"], "Abyssal Lich")
        res, _ = self.run_tool("path_between", {"to": "Steward of Kulemak"})
        self.assertGreaterEqual(res["points_needed"], 1)
        self.state["pob"] = {"class": "Witch", "ascendancy": "Lich", "tree": {}}
        res, _ = self.run_tool("search_passives", {"query": "Price of Power"})
        self.assertEqual(res[0]["name"], "Price of Power")

    def test_tree_from_pob(self):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(DEADEYE_XML)
        tree = pob_import.passive_tree(root)
        self.assertEqual(tree["version"], "1_0")
        self.assertEqual(len(tree["nodes"]), 20)
        self.assertEqual(pob_import.skill_groups(root), [{"gems": ["Lightning Arrow (20)", "Innervate (1)"],
                                                           "label": "Lightning Arrow"}])
        self.state["pob"] = {"class": "Ranger", "ascendancy": "Deadeye", "tree": tree}
        res, err = self.run_tool("nearby_notables", {"max_points": 4})
        self.assertFalse(err)
        self.assertTrue(res and all(not n["allocated"] and 1 <= n["points_away"] <= 4 for n in res))
        target = res[-1]["name"]
        res, _ = self.run_tool("path_between", {"to": target})
        self.assertEqual(res["to"], target)
        self.assertGreaterEqual(res["points_needed"], 1)
        self.assertTrue(res["path"][0]["allocated"])
        ch, _ = self.run_tool("get_character", {})
        self.assertGreater(ch["path_of_building"]["passive_tree"]["points"], 0)

    def test_repeat_character_is_not_resent(self):
        text, _ = self.box.run("get_character", {})
        self.session.messages = [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": text}]}]
        again, err = self.box.run("get_character", {})
        self.assertFalse(err)
        self.assertIn("unchanged", again)
        self.state["act"] = 5                                   # something changed: full result again
        changed, _ = self.box.run("get_character", {})
        self.assertNotIn("unchanged", changed)
        self.session.messages = []                              # trimmed away: send it in full
        self.state["act"] = self.state.get("act")
        self.assertNotIn("unchanged", self.box.run("get_character", {})[0])

    def test_path_from_class_start(self):
        self.state["pob"] = {"class": "Witch"}
        res, _ = self.run_tool("path_between", {"to": "Chaos Inoculation"})
        self.assertNotIn("error", res)
        self.assertGreater(res["points_needed"], 3)
        self.assertFalse(any(s.get("ascendancy") for s in res["path"][1:]))   # never through ascendancies

    def test_get_unique(self):
        res, err = self.run_tool("get_unique", {"name": "Choir of the Storm"})
        self.assertFalse(err)
        self.assertEqual(res["data_pack"][0]["n"], "Choir of the Storm")
        self.assertNotIn("effect_rating", res)               # Gear Scout's unique files are optional
        with open(os.path.join(self.dir, "unique_effects.json"), "w", encoding="utf-8") as f:
            json.dump({"Choir of the Storm": {self.G.BUILD: {"rating": "good", "reason": "test", "source": "t"}}}, f)
        with open(os.path.join(self.dir, "uniques_data.json"), "w", encoding="utf-8") as f:
            json.dump([{"name": "Choir of the Storm", "base": "Amulet", "mods": ["x"]}], f)
        box = M.ToolBox(self.G, lambda: self.state, self.session, self.data, self.dir)
        res = json.loads(box.run("get_unique", {"name": "choir of the storm"})[0])
        self.assertEqual(res["effect_rating"]["rating"]["rating"], "good")
        self.assertEqual(res["gear_scout_unique"]["base"], "Amulet")
        res, err = self.run_tool("get_unique", {"name": "Choir of the Stork"})
        self.assertTrue(err or "did_you_mean" in res)

    def test_search_mods(self):
        res, err = self.run_tool("search_mods", {"item": "Rings", "text": "lightning resistance"})
        self.assertFalse(err)
        self.assertGreater(res["matches"], 0)
        self.assertTrue(all("Lightning Resistance" in m["text"] for m in res["mods"]))
        res, err = self.run_tool("search_mods", {"item": "Toaster"})
        self.assertTrue(err)

    def test_score_item_and_character(self):
        res, err = self.run_tool("score_item", {"item_text": ITEM})
        self.assertFalse(err)
        self.assertEqual(res["slot"], "Ring")
        self.assertTrue(any("UPGRADE" in l or "SIDEGRADE" in l or "NOT AN UPGRADE" in l for l in res["gear_scout_check"]))
        res, err = self.run_tool("score_item", {"item_text": "just words"})
        self.assertTrue(err)
        ch, _ = self.run_tool("get_character", {})
        self.assertEqual(ch["act"], "Act 2")
        self.assertIn("Arc", ch["gear_scout_build"])

    def test_guide_and_goal(self):
        res, _ = self.run_tool("get_active_guide", {})
        self.assertIsNone(res["guide"])
        self.session.set_guide("Arc Stormweaver leveling\nTake Arc at level 1.")
        res, _ = self.run_tool("get_active_guide", {})
        self.assertIn("Take Arc", res["text"])
        self.run_tool("set_build_goal", {"goal": "Arc Stormweaver"})
        self.assertEqual(M.Session(self.dir).goal, "Arc Stormweaver")
        self.session.set_guide("https://example.com/arc-guide")
        self.assertEqual(self.session.guide_title(), "https://example.com/arc-guide")


# ================================================================ history and items

class History(TmpDir):
    def chat(self, budget=8000):
        s = dict(M.DEFAULT_SETTINGS, history_token_budget=budget)
        return M.Chat(gear(), lambda: fresh_state(gear()), FAKE_KEY, self.dir, settings=s)

    def turn(self, i, big=0):
        return [{"role": "user", "content": [{"type": "text", "text": f"question {i} " + "x" * big}]},
                {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "sig"},
                                                  {"type": "text", "text": f"answer {i}"}]}]

    def test_small_history_untouched(self):
        c = self.chat()
        for i in range(3):
            c.session.messages += self.turn(i)
        before = json.dumps(c.session.messages)
        self.assertEqual(c.trim_history(), 0)
        self.assertEqual(json.dumps(c.session.messages), before)

    def test_trim_drops_oldest_turns_and_thinking(self):
        c = self.chat(budget=8000)
        for i in range(12):
            c.session.messages += self.turn(i, big=4000)
        dropped = c.trim_history()
        msgs = c.session.messages
        self.assertGreater(dropped, 0)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertIn("Earlier messages were dropped", msgs[0]["content"][0]["text"])
        self.assertIn("question 11", json.dumps(msgs))
        self.assertNotIn("question 0 ", json.dumps(msgs))
        self.assertFalse(any(b.get("type") == "thinking" for m in msgs if isinstance(m["content"], list)
                             for b in m["content"]))
        for a, b in zip(msgs, msgs[1:]):
            self.assertNotEqual(a["role"], b["role"])        # still alternates

    def test_trim_keeps_tool_pairs(self):
        c = self.chat(budget=8000)
        for i in range(10):
            c.session.messages += [
                {"role": "user", "content": [{"type": "text", "text": f"q{i} " + "y" * 4000}]},
                {"role": "assistant", "content": [{"type": "tool_use", "id": f"t{i}", "name": "get_character", "input": {}}]},
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": "{}"}]},
                {"role": "assistant", "content": [{"type": "text", "text": f"a{i}"}]}]
        c.trim_history()
        msgs = c.session.messages
        uses = {b["id"] for m in msgs for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_use"}
        results = {b["tool_use_id"] for m in msgs for b in m["content"] if isinstance(b, dict) and b.get("type") == "tool_result"}
        self.assertEqual(uses, results)

    def test_item_detection(self):
        q, item = M.find_item_text("is this good for me?\n" + ITEM)
        self.assertEqual(q, "is this good for me?")
        self.assertTrue(item.startswith("Item Class: Rings"))
        self.assertEqual(M.find_item_text("what passive next?"), ("what passive next?", None))
        self.assertIsNone(M.find_item_text("Item Class: and Rarity: talk")[1])

    def test_pasted_item_is_scored_in_message(self):
        c = self.chat()
        blocks = c.user_blocks(ITEM)
        joined = " ".join(b["text"] for b in blocks)
        self.assertIn("What do you think of this item", joined)
        self.assertIn("Gear Scout's check", joined)
        self.assertIn("Sapphire Ring", joined)

    def test_session_roundtrip(self):
        c = self.chat()
        c.session.messages += self.turn(1)
        c.session.cost = 0.123
        c.session.transcript.append(("you", "hello"))
        c.session.save()
        s = M.Session(self.dir)
        self.assertEqual(len(s.messages), 2)
        self.assertAlmostEqual(s.cost, 0.123)
        self.assertEqual(s.transcript, [("you", "hello")])
        s.new_conversation()
        self.assertEqual((s.messages, s.cost, s.transcript), ([], 0.0, []))


# ================================================================ the whole loop against a fake API

class FakeAPI:
    """Replays recorded SSE streams in order; records each request's headers and body."""

    def __init__(self, replies):
        self.replies, self.requests = list(replies), []
        api = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("content-length", 0))
                api.requests.append((dict(self.headers), json.loads(self.rfile.read(n))))
                status, ctype, body = api.replies.pop(0)
                self.send_response(status)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/v1/messages"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        M.ALLOWED_URLS.append(self.url)

    def close(self):
        M.ALLOWED_URLS.remove(self.url)
        self.srv.shutdown()
        self.srv.server_close()


def sse(name):
    return (200, "text/event-stream", readf(os.path.join(FIX, name), "rb"))


class Loop(TmpDir):
    def test_tool_round_trip(self):
        api = FakeAPI([sse("mordecai_stream_tool.sse"), sse("mordecai_stream_text.sse")])
        try:
            G = gear()
            chat = M.Chat(G, lambda: fresh_state(G), FAKE_KEY, self.dir, url=api.url)
            texts, tools = [], []
            res = chat.send(chat.user_blocks("What should I take next?"),
                            {"text": texts.append, "tool": lambda n, d: tools.append(n)})
        finally:
            api.close()
        self.assertEqual(res["stop"], "end_turn")
        self.assertIn("Surging Currents", "".join(texts))
        self.assertEqual(tools, ["get_character", "search_passives"])
        self.assertEqual(len(api.requests), 2)
        h, first = api.requests[0]
        self.assertEqual(h.get("anthropic-version") or h.get("Anthropic-Version"), "2026-10-21")
        self.assertEqual(first["messages"][0]["content"][0]["text"], "What should I take next?")
        _, second = api.requests[1]
        roles = [m["role"] for m in second["messages"]]
        self.assertEqual(roles, ["user", "assistant", "user"])
        self.assertEqual(second["messages"][1]["content"][0]["type"], "thinking")    # replayed unchanged
        results = second["messages"][2]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["toolu_01FakeCharacter", "toolu_01FakePassives"])
        self.assertIn("gear_scout_build", results[0]["content"])
        self.assertEqual(json.dumps(first["tools"]), json.dumps(second["tools"]))     # cache-stable
        saved = json.loads(readf(os.path.join(self.dir, M.SESSION_FILE)))
        self.assertEqual(len(saved["messages"]), 4)
        self.assertGreater(saved["cost"], 0)
        self.assertNotIn(FAKE_KEY, json.dumps(saved))

    def test_errors_surface_and_history_stays_valid(self):
        body = json.dumps({"type": "error", "error": {"type": "authentication_error", "message": "invalid"}}).encode()
        api = FakeAPI([(401, "application/json", body)])
        try:
            G = gear()
            chat = M.Chat(G, lambda: fresh_state(G), FAKE_KEY, self.dir, url=api.url)
            with self.assertRaises(M.MordecaiError) as cm:
                chat.send(chat.user_blocks("hi"), {})
        finally:
            api.close()
        self.assertEqual(cm.exception.kind, "auth")
        self.assertNotIn(FAKE_KEY, cm.exception.message)

    def test_overloaded_is_retried(self):
        body = json.dumps({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}).encode()
        api = FakeAPI([(529, "application/json", body), sse("mordecai_stream_text.sse")])
        try:
            G = gear()
            chat = M.Chat(G, lambda: fresh_state(G), FAKE_KEY, self.dir, url=api.url)
            chat._stop.wait = lambda t: False                  # no real waiting in tests
            res = chat.send(chat.user_blocks("hi"), {})
        finally:
            api.close()
        self.assertEqual(res["stop"], "end_turn")
        self.assertEqual(len(api.requests), 2)

    def test_test_key(self):
        api = FakeAPI([(200, "application/json", b'{"type":"message","content":[{"type":"text","text":"OK"}]}')])
        try:
            ok, msg = M.test_key(FAKE_KEY, url=api.url)
        finally:
            api.close()
        self.assertTrue(ok, msg)
        body = api.requests[0][1]
        self.assertEqual(body["max_tokens"], 16)
        self.assertNotIn("stream", body)
        ok, msg = M.test_key("nope")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()


class CostSaving(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_old_settings_move_to_cheaper_defaults_once(self):
        with open(os.path.join(self.dir, M.SETTINGS_FILE), "w") as f:
            json.dump({"model": "claude-opus-5-5", "history_token_budget": 60000, "web_search_max_uses": 5}, f)
        s = M.load_settings(self.dir)
        self.assertEqual((s["model"], s["history_token_budget"], s["web_search_max_uses"]),
                         ("auto", 40000, 3))
        M.save_setting(self.dir, "model", "claude-opus-5-5")      # a player who picks Opus again keeps it
        self.assertEqual(M.load_settings(self.dir)["model"], "claude-opus-5-5")

    def test_one_hour_cache_writes_priced_at_double_input(self):
        u = {"cache_creation_input_tokens": 1000000, "cache_creation": {"ephemeral_1h_input_tokens": 1000000}}
        self.assertAlmostEqual(M.cost_of(u, "claude-sonnet-5-5"), 4.00)
        u5 = {"cache_creation_input_tokens": 1000000}
        self.assertAlmostEqual(M.cost_of(u5, "claude-sonnet-5-5"), 2.50)

    def test_unknown_model_falls_back(self):
        with open(os.path.join(self.dir, M.SETTINGS_FILE), "w") as f:
            json.dump({"model": "gpt-9", "settings_version": 2}, f)
        self.assertEqual(M.load_settings(self.dir)["model"], "auto")
