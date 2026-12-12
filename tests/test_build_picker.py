"""Tests for build_picker.py (profile.json resolution and build switching). Owner only.

    py -3 -m unittest discover -s tests

Everything runs in a temporary folder; no window is opened and the real save is never read.
"""
import json
import os
import shutil
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import build_picker as bp  # noqa: E402
import updater  # noqa: E402


def write(path, data):
    with open(path, "w", encoding="utf-8") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="gs_picker_")
        os.makedirs(os.path.join(self.dir, "readme"))
        for b in ("deadeye", "lich", "arc"):
            write(os.path.join(self.dir, "readme", f"README_{b}.txt"), f"readme for {b}\n")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def p(self, name):
        return os.path.join(self.dir, name)


class ResolveTests(Base):
    def test_new_install_needs_picker(self):
        self.assertEqual(bp.resolve_build(self.dir, env={}), ("deadeye", True))

    def test_old_install_with_save_stays_deadeye_silently(self):
        write(self.p("gear_scout_save.json"), {"equipped": {}})
        self.assertEqual(bp.resolve_build(self.dir, env={}), ("deadeye", False))
        self.assertFalse(os.path.exists(self.p("profile.json")))      # nothing written for them

    def test_explicit_values(self):
        for raw, want in (("deadeye", "deadeye"), ("lich", "lich"), ("arc", "arc"), (" Lich ", "lich"),
                          ("ARC", "arc")):
            write(self.p("profile.json"), {"build": raw})
            self.assertEqual(bp.resolve_build(self.dir, env={}), (want, False), raw)

    def test_unknown_or_broken_profile_is_deadeye(self):
        for content in ('{"build": "necro"}', "{}", "not json", "[1, 2]", '{"build": null}'):
            write(self.p("profile.json"), content)
            self.assertEqual(bp.resolve_build(self.dir, env={}), ("deadeye", False), content)

    def test_env_override_wins(self):
        write(self.p("profile.json"), {"build": "lich"})
        self.assertEqual(bp.resolve_build(self.dir, env={"GEAR_SCOUT_BUILD": "arc"}), ("arc", False))

    def test_write_profile_always_writes_deadeye_too(self):
        bp.write_profile(self.dir, "deadeye")
        self.assertEqual(read(self.p("profile.json")), {"build": "deadeye"})
        with self.assertRaises(ValueError):
            bp.write_profile(self.dir, "necro")

    def test_readme_follows_the_pick(self):
        bp.write_profile(self.dir, "arc")
        self.assertTrue(bp.write_readme(self.dir))
        with open(self.p("README.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "readme for arc\n")


class SwitchTests(Base):
    def setUp(self):
        super().setUp()
        bp.write_profile(self.dir, "deadeye")
        write(self.p("gear_scout_save.json"), {"equipped": {"Bow": "deadeye bow"}, "geometry": "800x700+5+5",
                                               "ui_version": 4, "act": 3})

    def test_set_aside_to_fresh_build(self):
        out = bp.switch_build(self.dir, "deadeye", "lich", set_aside=True)
        self.assertEqual(read(self.p("profile.json")), {"build": "lich"})
        self.assertEqual(read(self.p("gear_scout_save.deadeye.json"))["equipped"], {"Bow": "deadeye bow"})
        cur = read(self.p("gear_scout_save.json"))           # fresh, but the window stays where it was
        self.assertEqual(cur, {"geometry": "800x700+5+5", "ui_version": 4})
        self.assertEqual(out["set_aside"], self.p("gear_scout_save.deadeye.json"))
        self.assertIsNone(out["restored"])
        with open(self.p("README.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "readme for lich\n")

    def test_set_aside_restores_previous_save(self):
        write(self.p("gear_scout_save.lich.json"), {"equipped": {"Weapon": "lich wand"}, "act": 6,
                                                    "geometry": "1x1+0+0"})
        out = bp.switch_build(self.dir, "deadeye", "lich", set_aside=True)
        cur = read(self.p("gear_scout_save.json"))
        self.assertEqual(cur["equipped"], {"Weapon": "lich wand"})
        self.assertEqual(cur["act"], 6)
        self.assertEqual(cur["geometry"], "800x700+5+5")       # placement carried, gear untouched
        self.assertFalse(os.path.exists(self.p("gear_scout_save.lich.json")))
        self.assertEqual(out["restored"], self.p("gear_scout_save.json"))
        # and back again: the Deadeye gear returns, the Lich gear is set aside
        bp.switch_build(self.dir, "lich", "deadeye", set_aside=True)
        self.assertEqual(read(self.p("gear_scout_save.json"))["equipped"], {"Bow": "deadeye bow"})
        self.assertEqual(read(self.p("gear_scout_save.lich.json"))["equipped"], {"Weapon": "lich wand"})
        self.assertEqual(read(self.p("profile.json")), {"build": "deadeye"})

    def test_keep_save(self):
        bp.switch_build(self.dir, "deadeye", "arc", set_aside=False)
        self.assertEqual(read(self.p("profile.json")), {"build": "arc"})
        self.assertEqual(read(self.p("gear_scout_save.json"))["equipped"], {"Bow": "deadeye bow"})
        self.assertFalse(os.path.exists(self.p("gear_scout_save.deadeye.json")))

    def test_no_save_yet(self):
        os.remove(self.p("gear_scout_save.json"))
        out = bp.switch_build(self.dir, "deadeye", "arc", set_aside=True)
        self.assertIsNone(out["set_aside"])
        self.assertFalse(os.path.exists(self.p("gear_scout_save.json")))
        self.assertEqual(read(self.p("profile.json")), {"build": "arc"})

    def test_failure_puts_files_back(self):
        write(self.p("gear_scout_save.lich.json"), {"equipped": {"Weapon": "lich wand"}})
        real = bp.write_profile

        def boom(*a, **k):
            raise OSError("disk full")
        bp.write_profile = boom
        try:
            with self.assertRaises(OSError):
                bp.switch_build(self.dir, "deadeye", "lich", set_aside=True)
        finally:
            bp.write_profile = real
        self.assertEqual(read(self.p("gear_scout_save.json"))["equipped"], {"Bow": "deadeye bow"})
        self.assertEqual(read(self.p("gear_scout_save.lich.json"))["equipped"], {"Weapon": "lich wand"})
        self.assertFalse(os.path.exists(self.p("gear_scout_save.deadeye.json")))
        self.assertEqual(read(self.p("profile.json")), {"build": "deadeye"})


class ProtectedTests(unittest.TestCase):
    def test_set_aside_saves_are_protected(self):
        for rel in ("gear_scout_save.deadeye.json", "gear_scout_save.lich.json", "gear_scout_save.arc.json",
                    "gear_scout_save.json", "profile.json"):
            self.assertTrue(updater.is_protected(rel), rel)
        self.assertFalse(updater.is_protected("build_picker.py"))
        self.assertFalse(updater.is_protected("readme/gear_scout_save.lich.json.txt"))

    def test_publish_refuses_set_aside_saves(self):
        import publish
        self.assertEqual(publish.user_file_hits(["gear_scout_save.lich.json", "build_picker.py"]),
                         ["gear_scout_save.lich.json"])


if __name__ == "__main__":
    unittest.main()
