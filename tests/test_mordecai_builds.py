"""Mordecai making and adopting builds (save_guide, propose_build_profile, the Use it card) and Auto model
routing. Owner only (not shipped to players). No network: a local fake server replays generated streams.

    py -3 -m unittest tests.test_mordecai_builds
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
import build_profiles as BP   # noqa: E402
import mordecai as M          # noqa: E402
import mordecai_ui as MU      # noqa: E402
from test_mordecai import FAKE_KEY, ITEM, FakeAPI, TmpDir, fresh_state, gear   # noqa: E402

PROFILE = {"title": "Ice Strike Monk", "class": "Monk", "ascendancy": "Invoker", "archetype": "attack_melee",
           "element": "cold", "defense": "life_evasion", "weapons": {"main": ["quarterstaves"], "offhand": []},
           "main_skill": "Ice Strike", "key_stats": ["freeze"], "dead": ["minion"]}


def stream(model, blocks, stop, usage_in=1000, usage_out=100):
    """A recorded-style SSE reply: blocks are ("text", str) or ("tool", id, name, input_dict)."""
    ev = [("message_start", {"type": "message_start", "message": {
        "id": "msg_fake", "type": "message", "role": "assistant", "model": model, "content": [],
        "stop_reason": None, "usage": {"input_tokens": usage_in, "cache_creation_input_tokens": 0,
                                       "cache_read_input_tokens": 0, "output_tokens": 1}}})]
    for i, b in enumerate(blocks):
        if b[0] == "text":
            ev.append(("content_block_start", {"type": "content_block_start", "index": i,
                                               "content_block": {"type": "text", "text": ""}}))
            ev.append(("content_block_delta", {"type": "content_block_delta", "index": i,
                                               "delta": {"type": "text_delta", "text": b[1]}}))
        else:
            ev.append(("content_block_start", {"type": "content_block_start", "index": i, "content_block": {
                "type": "tool_use", "id": b[1], "name": b[2], "input": {}}}))
            ev.append(("content_block_delta", {"type": "content_block_delta", "index": i, "delta": {
                "type": "input_json_delta", "partial_json": json.dumps(b[3])}}))
        ev.append(("content_block_stop", {"type": "content_block_stop", "index": i}))
    ev.append(("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop},
                                 "usage": {"output_tokens": usage_out}}))
    ev.append(("message_stop", {"type": "message_stop"}))
    body = "".join(f"event: {e}\ndata: {json.dumps(d)}\n\n" for e, d in ev).encode()
    return 200, "text/event-stream", body


# ================================================================ routing

class Router(unittest.TestCase):
    def r(self, text, kind="chat"):
        return M.route(text, kind)[:2]

    def test_entry_points(self):
        self.assertEqual(self.r("anything", "item"), (M.HAIKU, "low"))          # Ask about last copied item
        self.assertEqual(self.r("anything", "ask_about"), (M.HAIKU, "low"))     # Ask Mordecai links
        self.assertEqual(self.r("short", "guide"), (M.SONNET, "medium"))        # Paste guide
        self.assertEqual(self.r("short", "build"), (M.SONNET, "medium"))

    def test_pasted_items(self):
        self.assertEqual(self.r("Is this good?\n\n" + ITEM), (M.HAIKU, "low"))
        self.assertEqual(self.r(ITEM), (M.HAIKU, "low"))
        self.assertEqual(self.r("Should I craft on this or plan around it?\n" + ITEM), (M.SONNET, "medium"))
        self.assertEqual(self.r("x" * 400 + "\n" + ITEM), (M.SONNET, "medium"))

    def test_lookups_and_planning(self):
        for q in ("What does Surging Currents do?", "what is Ghost Dance", "Which gem gives more crit?",
                  "Explain shock", "How does Archmage work?"):
            self.assertEqual(self.r(q), (M.HAIKU, "low"), q)
        for q in ("What should I take next on the tree?", "Make me a new build for a Monk",
                  "I'm following this guide https://maxroll.gg/poe2/build-guides/x",
                  "What's my crafting plan for boots?", "Which is better for mapping, A or B?",
                  "What is the best gear strategy for act 3?", "hello there",
                  "What does " + "very " * 60 + "long question mean?"):
            self.assertEqual(self.r(q), (M.SONNET, "medium"), q)

    def test_never_opus(self):
        for kind in ("chat", "item", "ask_about", "guide", "build"):
            for q in ("", "x" * 5000, ITEM, "what does X do"):
                self.assertNotIn("opus", M.route(q, kind)[0])


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def put(self, doc):
        with open(os.path.join(self.dir, M.SETTINGS_FILE), "w") as f:
            json.dump(doc, f)

    def test_auto_is_default_and_first_choice(self):
        self.assertEqual(M.DEFAULT_SETTINGS["model"], "auto")
        self.assertEqual(M.MODEL_CHOICES[0][:2], ("auto", "Auto (recommended)"))
        self.assertEqual(M.load_settings(self.dir)["model"], "auto")

    def test_migration_once(self):
        self.put({"model": "claude-sonnet-5-5", "settings_version": 2})
        self.assertEqual(M.load_settings(self.dir)["model"], "auto")
        with open(os.path.join(self.dir, M.SETTINGS_FILE)) as f:
            self.assertEqual(json.load(f)["settings_version"], 3)
        M.save_setting(self.dir, "model", "claude-sonnet-5-5")         # picked again after Auto: stays
        self.assertEqual(M.load_settings(self.dir)["model"], "claude-sonnet-5-5")

    def test_explicit_picks_stay(self):
        for m in ("claude-opus-5-5", "claude-haiku-5-5"):
            self.put({"model": m, "settings_version": 2})
            self.assertEqual(M.load_settings(self.dir)["model"], m)

    def test_fixed_model_is_not_routed(self):
        chat = types.SimpleNamespace(settings=dict(M.DEFAULT_SETTINGS, model="claude-opus-5-5", effort="high"))
        self.assertEqual(M.Chat.pick_model(chat, [], "item", "x"), ("claude-opus-5-5", "high"))
        chat.settings["model"] = "auto"
        self.assertEqual(M.Chat.pick_model(chat, [{"type": "text", "text": "what is Arc"}]), (M.HAIKU, "low"))

    def test_request_uses_routed_model(self):
        b = M.build_request(M.DEFAULT_SETTINGS, "sys", [], model=M.HAIKU, effort="low")
        self.assertEqual((b["model"], b["output_config"]["effort"]), (M.HAIKU, "low"))
        self.assertNotIn("fallbacks", b)                                # Haiku has no fallbacks
        b = M.build_request(M.DEFAULT_SETTINGS, "sys", [])
        self.assertEqual(b["model"], M.SONNET)                          # "auto" never reaches the API


# ================================================================ the new tools

class NewTools(TmpDir):
    def setUp(self):
        super().setUp()
        self.G = gear()
        self.session = M.Session(self.dir)
        self.box = M.ToolBox(self.G, lambda: fresh_state(self.G), self.session, M.GameData(self.dir), self.dir)
        self.events = []
        self.box.notify = lambda k, p: self.events.append((k, p))

    def test_appended_last_and_cache_stable(self):
        names = [t["name"] for t in M.TOOL_DEFS]
        self.assertEqual(names[-8:], ["save_guide", "propose_build_profile", "find_trade_upgrades", "set_build_stage",
                                     "recall", "rate_stat", "remember", "trade_item_link"])
        self.assertEqual(names[0], "get_character")
        a = json.dumps(M.tool_definitions(M.DEFAULT_SETTINGS))
        self.assertEqual(a, json.dumps(M.tool_definitions(M.DEFAULT_SETTINGS)))
        self.assertTrue(all(t.get("eager_input_streaming") for t in M.tool_definitions(M.DEFAULT_SETTINGS)
                            if t["name"] in M.LOCAL_TOOLS))
        s1 = M.system_prompt({"game_version": "1.0"})
        self.assertEqual(s1, M.system_prompt({"game_version": "1.0"}))
        self.assertIn("propose_build_profile", s1)
        for w in ("honestly", "to be honest", "frankly", "the truth is"):
            self.assertNotIn(w, s1.lower().replace('"honestly"', "").replace('"to be honest"', "")
                             .replace('"frankly"', "").replace('"the truth is"', ""))

    def test_input_validation(self):
        v = M.validate_input
        self.assertIsNone(v("propose_build_profile", {"profile": PROFILE}))
        self.assertIsNone(v("save_guide", {"title": "x", "text": "y", "source_url": "https://a.b"}))
        self.assertIn("missing", v("save_guide", {"title": "x"}))
        self.assertIn("must be", v("save_guide", {"title": 3, "text": "y"}))
        self.assertIn("must be", v("propose_build_profile", {"profile": "ice strike"}))
        self.assertIn("profile.archetype", v("propose_build_profile", {"profile": dict(PROFILE, archetype="tank")}))
        self.assertIn("unexpected field profile.color",
                      v("propose_build_profile", {"profile": dict(PROFILE, color="blue")}))
        self.assertIn("profile.weapons.main[0]",
                      v("propose_build_profile", {"profile": dict(PROFILE, weapons={"main": [5]})}))
        self.assertIn("missing profile.title",
                      v("propose_build_profile", {"profile": {k: x for k, x in PROFILE.items() if k != "title"}}))
        self.assertIsNone(v("propose_build_profile", {"profile": dict(PROFILE, ascendancy=None)}))

    def test_propose_never_writes(self):
        text, err = self.box.run("propose_build_profile", {"profile": dict(PROFILE, weapons={"main": ["lightsabers"]})})
        self.assertTrue(err)
        self.assertIn("lightsabers", text)
        self.assertEqual(self.events, [])
        text, err = self.box.run("propose_build_profile", {"profile": PROFILE})
        self.assertFalse(err, text)
        self.assertEqual(json.loads(text)["id"], "custom-ice-strike-monk")
        self.assertEqual(self.events[0][0], "profile")
        self.assertEqual(self.events[0][1]["source"]["kind"], "mordecai")
        self.assertFalse(os.path.exists(os.path.join(self.dir, BP.CUSTOM_DIR)))   # only a card, no file

    def test_save_guide(self):
        text, err = self.box.run("save_guide", {"title": "Ice Strike Monk", "text": "Short."})
        self.assertTrue(err)
        guide = "Ice Strike Monk leveling guide.\n" + "Take Ice Strike, then Shattering Palm. " * 5
        text, err = self.box.run("save_guide", {"title": "Ice Strike Monk", "text": guide,
                                                "source_url": "https://example.com/guide"})
        self.assertFalse(err, text)
        self.assertEqual(self.session.guide_title(), "Ice Strike Monk")
        got = json.loads(self.box.run("get_active_guide", {})[0])
        self.assertEqual((got["title"], got["url"]), ("Ice Strike Monk", "https://example.com/guide"))
        self.assertTrue(got["text"].startswith("Ice Strike Monk leveling"))
        self.assertEqual(self.events[-1][0], "guide")
        self.assertEqual(M.Session(self.dir).guide["title"], "Ice Strike Monk")    # kept after a restart

    def test_get_character_describes_profile(self):
        out = json.loads(self.box.run("get_character", {})[0])
        self.assertEqual(out["build_profile"]["archetype"], "spell")
        self.assertEqual(out["gear_scout_build"], "Arc Sorceress")

    def test_adopt_profile(self):
        prof, _ = BP.validate(dict(PROFILE), fill=True)
        saved = M.adopt_profile(self.dir, prof)
        self.assertTrue(os.path.exists(os.path.join(self.dir, BP.CUSTOM_DIR, saved["id"] + ".json")))
        self.assertEqual(M.adopt_profile(self.dir, prof)["id"], saved["id"])         # same build: same file
        other = M.adopt_profile(self.dir, dict(prof, element="lightning"))
        self.assertEqual(other["id"], saved["id"] + "-2")                            # never overwrites another


class UseItCard(TmpDir):
    """The card's Use it: only on the player's click, it writes the profile and switches."""

    def fake_tab(self, switched):
        G = types.SimpleNamespace(PROF={"title": "Arc Sorceress"})
        return types.SimpleNamespace(G=G, root=None, app_dir=self.dir, session=M.Session(self.dir),
                                     notes=[], note=lambda t, k="note": None,
                                     ctx={"switch_build": lambda b, aside: switched.append((b, aside))})

    def test_use_it_writes_and_switches(self):
        switched, done = [], []
        tab = self.fake_tab(switched)
        prof, _ = BP.validate(dict(PROFILE), fill=True)
        self.assertIsNone(MU.MordecaiTab.use_profile(tab, prof, done.append, ask=lambda: None))   # Cancel
        self.assertEqual(switched, [])
        self.assertFalse(os.path.exists(os.path.join(self.dir, BP.CUSTOM_DIR)))
        saved = MU.MordecaiTab.use_profile(tab, prof, done.append, ask=lambda: True)
        self.assertEqual(switched, [(saved["id"], True)])
        self.assertTrue(BP.load_custom(self.dir, saved["id"]))
        MU.MordecaiTab.use_profile(tab, prof, done.append, ask=lambda: False)   # No: keep the current save
        self.assertEqual(switched[-1], (saved["id"], False))


# ================================================================ flows through the fake server

class Flows(TmpDir):
    def chat(self, api, model="auto"):
        G = gear()
        settings = dict(M.DEFAULT_SETTINGS, model=model)
        return M.Chat(G, lambda: fresh_state(G), FAKE_KEY, self.dir, settings=settings, url=api.url)

    def test_flow_a_describe_to_build(self):
        guide = "Ice Strike Monk.\nSkills: Ice Strike + supports. Passives: cold, evasion. " * 3
        api = FakeAPI([
            stream(M.SONNET, [("text", "Saving your guide."),
                              ("tool", "toolu_g", "save_guide", {"title": "Ice Strike Monk", "text": guide}),
                              ("tool", "toolu_p", "propose_build_profile", {"profile": PROFILE})], "tool_use"),
            stream(M.SONNET, [("text", "Your guide is saved. Press Use it to score gear for it.")], "end_turn")])
        events = []
        try:
            chat = self.chat(api)
            res = chat.send(chat.user_blocks("Make me a new Monk build, I like cold melee"),
                            {"event": lambda k, p: events.append((k, p))})
        finally:
            api.close()
        self.assertEqual(res["stop"], "end_turn")
        self.assertEqual([r[1]["model"] for r in api.requests], [M.SONNET, M.SONNET])
        self.assertEqual(api.requests[0][1]["output_config"], {"effort": "medium"})
        self.assertEqual([k for k, _ in events], ["guide", "profile"])
        self.assertEqual(events[1][1]["title"], "Ice Strike Monk")
        self.assertFalse(os.path.exists(os.path.join(self.dir, BP.CUSTOM_DIR)))     # nothing written by the model
        self.assertFalse(os.path.exists(os.path.join(self.dir, "profile.json")))    # and no switch
        self.assertEqual(chat.session.guide_title(), "Ice Strike Monk")

    def test_flow_b_guide_link(self):
        url = "https://maxroll.gg/poe2/build-guides/ice-strike-monk"
        api = FakeAPI([
            stream(M.SONNET, [("tool", "toolu_p", "propose_build_profile",
                               {"profile": dict(PROFILE, source={"kind": "guide", "url": url})})], "tool_use"),
            stream(M.SONNET, [("text", "It wants cold melee with evasion. Use it to switch.")], "end_turn")])
        events = []
        try:
            chat = self.chat(api)
            chat.send(chat.user_blocks(f"Can I follow this? {url}"), {"event": lambda k, p: events.append((k, p))})
        finally:
            api.close()
        self.assertEqual(api.requests[0][1]["model"], M.SONNET)
        self.assertEqual(events[0][1]["source"], {"kind": "guide", "url": url})

    def test_bad_profile_goes_back_to_the_model(self):
        api = FakeAPI([
            stream(M.SONNET, [("tool", "toolu_p", "propose_build_profile",
                               {"profile": dict(PROFILE, weapons={"main": ["lightsabers"]})})], "tool_use"),
            stream(M.SONNET, [("text", "Fixed.")], "end_turn")])
        events = []
        try:
            chat = self.chat(api)
            chat.send(chat.user_blocks("Make me a build"), {"event": lambda k, p: events.append((k, p))})
        finally:
            api.close()
        result = api.requests[1][1]["messages"][-1]["content"][0]
        self.assertTrue(result["is_error"])
        self.assertIn("lightsabers", result["content"])
        self.assertEqual(events, [])

    def test_item_question_on_haiku_and_cost_by_model(self):
        api = FakeAPI([stream(M.HAIKU, [("text", "Keep your ring.")], "end_turn", usage_in=1000000, usage_out=0)])
        try:
            chat = self.chat(api)
            res = chat.send(chat.user_blocks("Is this good?\n\n" + ITEM), {}, kind="item")
        finally:
            api.close()
        self.assertEqual(api.requests[0][1]["model"], M.HAIKU)
        self.assertEqual(api.requests[0][1]["output_config"], {"effort": "low"})
        self.assertNotIn("fallbacks", api.requests[0][1])
        self.assertEqual(res["model"], M.HAIKU)
        self.assertAlmostEqual(res["cost"], M.PRICES[M.HAIKU][0])                # Haiku's price, not Sonnet's
        self.assertEqual(chat.last_model, M.HAIKU)

    def test_refusal_retried_once_on_sonnet(self):
        api = FakeAPI([stream(M.HAIKU, [("text", "I can't")], "refusal", usage_in=1000000, usage_out=0),
                       stream(M.SONNET, [("text", "Here is the answer.")], "end_turn", usage_in=1000000, usage_out=0)])
        notes, retries = [], []
        try:
            chat = self.chat(api)
            res = chat.send(chat.user_blocks("What does Ghost Dance do?"),
                            {"note": notes.append, "retry": lambda: retries.append(1)})
        finally:
            api.close()
        self.assertEqual([r[1]["model"] for r in api.requests], [M.HAIKU, M.SONNET])
        self.assertEqual(api.requests[1][1]["output_config"], {"effort": "medium"})
        self.assertEqual(res["stop"], "end_turn")
        self.assertTrue(res["retried"])
        self.assertEqual(res["model"], M.SONNET)
        self.assertAlmostEqual(res["cost"], M.PRICES[M.HAIKU][0] + M.PRICES[M.SONNET][0])
        msgs = chat.session.messages
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])        # the refused try is gone
        self.assertEqual(msgs[1]["content"][0]["text"], "Here is the answer.")
        self.assertEqual(api.requests[1][1]["messages"], [msgs[0]])
        self.assertEqual(retries, [1])

    def test_refusal_on_a_fixed_model_is_not_retried(self):
        api = FakeAPI([stream(M.HAIKU, [("text", "I can't")], "refusal")])
        try:
            chat = self.chat(api, model=M.HAIKU)
            res = chat.send(chat.user_blocks("What does Ghost Dance do?"), {})
        finally:
            api.close()
        self.assertEqual(res["stop"], "refusal")
        self.assertEqual(len(api.requests), 1)

    def test_tool_error_loop_retried_on_sonnet(self):
        bad = {"name": 5}
        api = FakeAPI([stream(M.HAIKU, [("tool", "toolu_1", "get_gem", bad)], "tool_use"),
                       stream(M.HAIKU, [("tool", "toolu_2", "get_gem", bad)], "tool_use"),
                       stream(M.SONNET, [("text", "Arc is a lightning spell.")], "end_turn")])
        try:
            chat = self.chat(api)
            res = chat.send(chat.user_blocks("What does the Arc gem do?"), {})
        finally:
            api.close()
        self.assertEqual([r[1]["model"] for r in api.requests], [M.HAIKU, M.HAIKU, M.SONNET])
        self.assertEqual(res["model"], M.SONNET)
        self.assertEqual(len(chat.session.messages), 2)


if __name__ == "__main__":
    unittest.main()
