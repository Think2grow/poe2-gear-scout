"""Tests for updater.py and publish.py's safety scan. Owner only (not shipped to players).

    py -3 -m unittest discover -s tests

The updater is pointed at a local fake server (http://127.0.0.1) by widening its allowlist and
replacing load_source inside the test only; the shipped code allows HTTPS to GitHub only.
"""
import hashlib
import http.server
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
import updater   # noqa: E402
import publish   # noqa: E402

PREFIX = "poe2-gear-scout-main/"
MARKER = "# TEST-UPDATE-MARKER 1.0.1\n"


def shipped_files():
    with open(os.path.join(REPO, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)["files"]


def snapshot(folder):
    out = {}
    for root, dirs, files in os.walk(folder):
        for n in files:
            p = os.path.join(root, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, folder)] = hashlib.sha256(f.read()).hexdigest()
    return out


def make_zip(version="1.0.1", files=None, extra=None, manifest=None, top=PREFIX, py_override=None):
    """Release zip shaped like GitHub's (one top folder). files: list of shipped files to include."""
    files = shipped_files() if files is None else files
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in files:
            with open(os.path.join(REPO, *rel.split("/")), "rb") as f:
                data = f.read()
            if rel == "version.txt":
                data = (version + "\n").encode()
            elif rel == "craft.py":
                data = data + b"\n" + MARKER.encode()
            elif rel == "CHANGELOG.txt":
                data = f"{version} - 2026-12-13\n- Test release.\n\n".encode() + data
            elif rel == "manifest.json" and manifest is not None:
                data = json.dumps({"files": manifest}).encode()
            if py_override and rel in py_override:
                data = py_override[rel]
            z.writestr(top + rel, data)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


class FakeServer:
    """Serves /version.txt, /CHANGELOG.txt, /update.zip and /redirect from memory."""

    def __init__(self):
        self.content = {}
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", f"http://localhost:{outer.port}/update.zip")
                    self.end_headers()
                    return
                data = outer.content.get(path)
                if data is None:
                    self.send_response(404); self.end_headers(); return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown(); self.httpd.server_close()


class UpdaterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = FakeServer()

    @classmethod
    def tearDownClass(cls):
        cls.srv.close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gs_test_")
        self.app = os.path.join(self.tmp, "install")
        os.makedirs(self.app)
        for rel in shipped_files():
            d = os.path.join(self.app, *rel.split("/"))
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copyfile(os.path.join(REPO, *rel.split("/")), d)
        # The test install is always 1.0.0, whatever the repo's current version is.
        with open(os.path.join(self.app, "version.txt"), "w") as f:
            f.write("1.0.0\n")
        # Per-user files.
        self.user = {
            "profile.json": b'{"build": "lich"}',
            "gear_scout_save.json": b'{"equipped": {"Helmet": "my helmet"}, "act": 3}',
            "prices.json": b'{"chaos": 0.07}',
            "icons/abc.png": b"\x89PNG fake icon",
            "old.bak": b"backup",
            "README.txt": b"old readme",
        }
        for rel, data in self.user.items():
            d = os.path.join(self.app, *rel.split("/"))
            os.makedirs(os.path.dirname(d), exist_ok=True)
            with open(d, "wb") as f:
                f.write(data)
        # Point the updater at the fake server, for this test only.
        self._saved = (updater.ALLOWED_SCHEMES, updater.ALLOWED_HOSTS, updater.load_source)
        updater.ALLOWED_SCHEMES = ("http",)
        updater.ALLOWED_HOSTS = ("127.0.0.1",)
        base = self.srv.base
        self.urls = {"version_url": base + "/version.txt", "changelog_url": base + "/CHANGELOG.txt",
                     "zip_url": base + "/update.zip"}
        updater.load_source = lambda app_dir=None: dict(self.urls)
        self.srv.content = {"/version.txt": b"1.0.1\n",
                            "/CHANGELOG.txt": b"1.0.1 - 2026-12-13\n- Test release.\n\n1.0.0 - x\n- old\n",
                            "/update.zip": make_zip()}

    def tearDown(self):
        updater.ALLOWED_SCHEMES, updater.ALLOWED_HOSTS, updater.load_source = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def user_files_intact(self, skip_readme=False):
        for rel, data in self.user.items():
            if skip_readme and rel == "README.txt":
                continue
            with open(os.path.join(self.app, *rel.split("/")), "rb") as f:
                self.assertEqual(f.read(), data, rel)

    def assert_unchanged(self, before):
        after = snapshot(self.app)
        self.assertEqual(before, after)

    # ---- config
    def test_unconfigured_placeholder(self):
        updater.load_source = self._saved[2]
        with open(os.path.join(self.app, "update_source.json"), "w") as f:
            json.dump({"repo": "OWNER/REPO", "branch": "main"}, f)
        r = updater.check(self.app)
        self.assertEqual(r["status"], "unconfigured")
        self.assertEqual(r["message"], updater.MSG_UNCONFIGURED)
        self.assertFalse(updater.apply_update(self.app)["ok"])

    def test_unconfigured_missing_or_other_branch(self):
        updater.load_source = self._saved[2]
        os.remove(os.path.join(self.app, "update_source.json"))
        self.assertEqual(updater.check(self.app)["status"], "unconfigured")
        with open(os.path.join(self.app, "update_source.json"), "w") as f:
            json.dump({"repo": "Think2grow/poe2-gear-scout", "branch": "dev"}, f)
        self.assertIsNone(updater.load_source(self.app))

    def test_shipped_source_is_github_https(self):
        src = self._saved[2](REPO)
        self.assertIsNotNone(src)
        updater.ALLOWED_SCHEMES, updater.ALLOWED_HOSTS = self._saved[0], self._saved[1]
        for k, u in src.items():
            if k == "repo":
                continue
            self.assertTrue(updater.url_allowed(u), u)
            self.assertIn("/main", u)

    def test_url_allowlist(self):
        updater.ALLOWED_SCHEMES, updater.ALLOWED_HOSTS = self._saved[0], self._saved[1]
        self.assertTrue(updater.url_allowed("https://raw.githubusercontent.com/a/b/main/version.txt"))
        self.assertFalse(updater.url_allowed("http://raw.githubusercontent.com/a/b/main/version.txt"))
        self.assertFalse(updater.url_allowed("https://evil.example.com/x.zip"))
        self.assertFalse(updater.url_allowed("https://raw.githubusercontent.com.evil.com/x"))
        self.assertFalse(updater.url_allowed("file:///C:/x.zip"))

    # ---- check
    def test_no_update(self):
        self.srv.content["/version.txt"] = b"1.0.0\n"
        r = updater.check(self.app)
        self.assertEqual(r["status"], "current")

    def test_older_remote_is_not_offered(self):
        self.srv.content["/version.txt"] = b"0.9.9\n"
        self.assertEqual(updater.check(self.app)["status"], "current")

    def test_network_down(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        self.urls = {k: f"http://127.0.0.1:{port}/x" for k in self.urls}
        r = updater.check(self.app, timeout=2)
        self.assertEqual(r["status"], "error")
        self.assertTrue(r["message"].startswith(updater.MSG_UNREACHABLE))
        before = snapshot(self.app)
        a = updater.apply_update(self.app, timeout=2)
        self.assertFalse(a["ok"])
        self.assertIn(updater.MSG_UNREACHABLE, a["message"])
        self.assert_unchanged(before)

    def test_off_host_redirect_refused(self):
        self.urls["zip_url"] = self.srv.base + "/redirect"
        before = snapshot(self.app)
        a = updater.apply_update(self.app)
        self.assertFalse(a["ok"])
        self.assertIn("Refused a redirect", a["message"])
        self.assert_unchanged(before)

    # ---- apply
    def test_update_applied(self):
        r = updater.check(self.app)
        self.assertEqual(r["status"], "available")
        self.assertEqual(r["remote"], "1.0.1")
        self.assertIn("Test release", r["changelog"])
        self.assertNotIn("old", r["changelog"])
        a = updater.apply_update(self.app)
        self.assertTrue(a["ok"], a["message"])
        self.assertEqual(updater.local_version(self.app), "1.0.1")
        with open(os.path.join(self.app, "craft.py"), encoding="utf-8") as f:
            self.assertIn(MARKER.strip(), f.read())
        self.user_files_intact(skip_readme=True)
        with open(os.path.join(self.app, "README.txt"), "rb") as f, \
                open(os.path.join(REPO, "readme", "README_lich.txt"), "rb") as g:
            self.assertEqual(f.read(), g.read())
        self.assertFalse(os.path.exists(os.path.join(self.app, updater.TMP_DIR_NAME)))
        backups = os.listdir(os.path.join(self.app, updater.BACKUP_DIR_NAME))
        self.assertEqual(len(backups), 1)
        self.assertTrue(backups[0].startswith("1.0.0-"))
        self.assertFalse([n for n in os.listdir(self.app) if n.endswith(".new")])
        # Now up to date.
        self.assertEqual(updater.check(self.app)["status"], "current")

    def test_corrupt_zip(self):
        good = self.srv.content["/update.zip"]
        before = snapshot(self.app)
        for bad in (b"this is not a zip", good[: len(good) // 2], good[:200] + b"\0" * 500 + good[700:]):
            self.srv.content["/update.zip"] = bad
            a = updater.apply_update(self.app)
            self.assertFalse(a["ok"])
            self.assertIn("Nothing was changed", a["message"])
            self.assert_unchanged(before)

    def test_compile_error_rejected(self):
        self.srv.content["/update.zip"] = make_zip(py_override={"craft.py": b"def broken(:\n"})
        before = snapshot(self.app)
        a = updater.apply_update(self.app)
        self.assertFalse(a["ok"])
        self.assertIn("craft.py", a["message"])
        self.assert_unchanged(before)

    def test_downgrade_zip_rejected(self):
        self.srv.content["/update.zip"] = make_zip(version="0.9.0")
        before = snapshot(self.app)
        a = updater.apply_update(self.app)
        self.assertFalse(a["ok"])
        self.assertIn("not newer", a["message"])
        self.assert_unchanged(before)

    def test_zip_slip_rejected(self):
        outside = os.path.join(self.tmp, "evil.py")
        for name in ("../evil.py", PREFIX + "../../evil.py", "/abs_evil.py", "C:/evil.py", PREFIX + "a/../../evil.py"):
            self.srv.content["/update.zip"] = make_zip(extra={name: b"print('pwned')\n"})
            before = snapshot(self.app)
            a = updater.apply_update(self.app)
            self.assertFalse(a["ok"], name)
            self.assertIn("unsafe path", a["message"], name)
            self.assert_unchanged(before)
            self.assertFalse(os.path.exists(outside))

    def test_manifest_unsafe_path_rejected(self):
        man = shipped_files() + ["../evil.py"]
        self.srv.content["/update.zip"] = make_zip(manifest=man)
        before = snapshot(self.app)
        a = updater.apply_update(self.app)
        self.assertFalse(a["ok"])
        self.assertIn("unsafe path", a["message"])
        self.assert_unchanged(before)

    def test_manifest_cannot_touch_user_files(self):
        files = shipped_files() + ["profile.json", "prices.json", "icons/abc.png"]
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(make_zip()), "r") as src, \
                zipfile.ZipFile(buf, "w") as z:
            for i in src.infolist():
                data = src.read(i)
                if i.filename.endswith("manifest.json"):
                    data = json.dumps({"files": files}).encode()
                z.writestr(i, data)
            z.writestr(PREFIX + "profile.json", b'{"build": "deadeye"}')
            z.writestr(PREFIX + "prices.json", b"{}")
            z.writestr(PREFIX + "icons/abc.png", b"replaced")
        self.srv.content["/update.zip"] = buf.getvalue()
        a = updater.apply_update(self.app)
        self.assertTrue(a["ok"], a["message"])
        self.user_files_intact(skip_readme=True)

    def test_files_outside_manifest_not_extracted(self):
        self.srv.content["/update.zip"] = make_zip(extra={PREFIX + "surprise.py": b"x = 1\n"})
        a = updater.apply_update(self.app)
        self.assertTrue(a["ok"], a["message"])
        self.assertFalse(os.path.exists(os.path.join(self.app, "surprise.py")))

    def test_size_cap(self):
        old = updater.MAX_ZIP_BYTES
        updater.MAX_ZIP_BYTES = 1000
        try:
            before = snapshot(self.app)
            a = updater.apply_update(self.app)
            self.assertFalse(a["ok"])
            self.assertIn("too big", a["message"])
            self.assert_unchanged(before)
        finally:
            updater.MAX_ZIP_BYTES = old

    def test_failure_mid_install_rolls_back(self):
        before = snapshot(self.app)
        real = updater.os.replace
        calls = {"n": 0}

        def flaky(a, b):
            calls["n"] += 1
            if calls["n"] == 4:
                raise OSError("disk full (simulated)")
            return real(a, b)
        updater.os.replace = flaky
        try:
            a = updater.apply_update(self.app)
        finally:
            updater.os.replace = real
        self.assertFalse(a["ok"])
        self.assertIn("Nothing was changed", a["message"])
        after = snapshot(self.app)
        after = {k: v for k, v in after.items() if not k.startswith(updater.BACKUP_DIR_NAME)}
        self.assertEqual(before, after)


class PublishScanTests(unittest.TestCase):
    def test_clean_repo_passes(self):
        files = {}
        for rel in shipped_files() + ["publish.py", "tests/test_updater.py"]:
            with open(os.path.join(REPO, *rel.split("/")), "rb") as f:
                files[rel] = f.read()
        self.assertEqual(publish.safety_scan(files), [])

    def test_planted_leaks_caught(self):
        # Built from pieces so this file itself stays clean.
        planted = {
            "a.py": ("x = r'C:" + "\\Users" + "\\someone\\file.txt'\n").encode(),
            "b.txt": ("see /" + "home/someone/notes\n").encode(),
            "c.txt": ("mail me at some.one" + "@" + "example.com\n").encode(),
            "d.json": ('{"t": "gh' + 'p_' + 'A' * 36 + '"}').encode(),
            "e.py": ("KEY = 's" + "k-" + "abcdef1234567890'\n").encode(),
            "f.py": ("pass" + "word = 'hunter2'\n").encode(),
            "g.py": ("AK" + "IA" + "ABCDEFGHIJKLMNOP\n").encode(),
            "h.py": ("API" + "_KEY = 1\n").encode(),
        }
        problems = publish.safety_scan(planted)
        for name in planted:
            self.assertTrue(any(p.startswith(name + ":") for p in problems), (name, problems))

    def test_user_files_caught(self):
        paths = ["profile.json", "gear_scout_save.json", "prices.json", "icons/a.png", "x.bak",
                 ".update_tmp/u.zip", ".update_backup/1.0.0/craft.py", "craft.py"]
        hits = publish.user_file_hits(paths)
        self.assertEqual(sorted(hits), sorted(paths[:-1]))


if __name__ == "__main__":
    unittest.main()
