r"""Self-update for PoE2 Gear Scout (standard library only).

Where updates come from: update_source.json next to this file (shipped with the app).
    {"repo": "OWNER/NAME", "branch": "main"}
Only the "main" branch is accepted. Only HTTPS to GitHub's own hosts (ALLOWED_HOSTS) is used,
redirects to any other host are refused, downloads are size-capped, and nothing about this PC
is sent (no uploads, no telemetry; the only header is a plain User-Agent).

What an update does
1. Downloads the repo zip into .update_tmp\ (inside this folder).
2. Checks it: a valid zip, has poe2_gear_scout.py, version.txt and manifest.json, every .py
   compiles, every .json parses, and the version is newer than the one installed.
3. Copies over ONLY the files listed in the zip's manifest.json. Per-user files (profile.json,
   gear_scout_save.json, gear_scout_save.<build>.json, prices.json, prices_live_cache.json, icons\,
   mordecai_key.json, mordecai_settings.json, mordecai_session.json, build_stage.json, stat_knowledge.json, backups, *.bak) are never
   written or deleted.
4. Every file it replaces is copied to .update_backup\<old version>-<time>\ first. If anything
   fails part way, all replaced files are put back and new files removed (rollback).
5. Writes README.txt from readme\README_<build>.txt for this copy's build (profile.json).
"""
import json
import os
import re
import py_compile
import shutil
import sys
import time
import urllib.parse
import urllib.request
import zipfile

APP_DIR = os.path.dirname(os.path.abspath(__file__))
TMP_DIR_NAME = ".update_tmp"
BACKUP_DIR_NAME = ".update_backup"
KEEP_BACKUPS = 3
TIMEOUT = 8            # seconds, for the version check
ZIP_TIMEOUT = 60       # seconds, for the download
MAIN_SCRIPT = "poe2_gear_scout.py"
BRANCH = "main"                     # the only branch updates come from
ALLOWED_SCHEMES = ("https",)
ALLOWED_HOSTS = ("raw.githubusercontent.com", "codeload.github.com", "api.github.com")
MAX_TEXT_BYTES = 256 * 1024         # version.txt / CHANGELOG.txt
MAX_ZIP_BYTES = 50 * 1024 * 1024    # the download
MAX_UNZIPPED_BYTES = 200 * 1024 * 1024

# Never written, replaced or deleted by an update, whatever the manifest says.
PROTECTED_FILES = {"profile.json", "gear_scout_save.json", "prices.json", "prices_live_cache.json",
                   "trade_stats_cache.json", "build_stage.json", "stat_knowledge.json", "trade_listings_cache.json", "trade_limits.json",
                   "mordecai_key.json", "mordecai_settings.json", "mordecai_session.json"}   # Mordecai: key, settings, chat
PROTECTED_DIRS = {"icons", TMP_DIR_NAME, BACKUP_DIR_NAME, ".git", "__pycache__",
                  "custom_builds"}                                           # builds the player made
PROTECTED_SUFFIXES = (".bak",)
PROTECTED_SAVE_RE = re.compile(r"^gear_scout_save\.[^/]+\.json$", re.I)

MSG_UNCONFIGURED = "Updates not set up yet."
MSG_UNREACHABLE = "Couldn't reach update server."


class UpdateError(Exception):
    pass


# ---------------------------------------------------------------- basics

def _read_text(path, default=""):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except Exception:
        return default


def local_version(app_dir=APP_DIR):
    return _read_text(os.path.join(app_dir, "version.txt"), "0.0.0").strip() or "0.0.0"


def parse_version(s):
    """'1.2.3' -> (1, 2, 3). Raises ValueError on anything else."""
    parts = s.strip().lstrip("vV").split(".")
    if not 1 <= len(parts) <= 4 or not all(p.isdigit() for p in parts):
        raise ValueError(f"bad version {s!r}")
    nums = [int(p) for p in parts]
    return tuple(nums + [0] * (3 - len(nums))) if len(nums) < 3 else tuple(nums)


def is_newer(remote, local):
    try:
        return parse_version(remote) > parse_version(local)
    except ValueError:
        return False


def current_build(app_dir=APP_DIR):
    try:
        with open(os.path.join(app_dir, "profile.json"), encoding="utf-8") as f:
            return str(json.load(f).get("build", "deadeye")).strip().lower() or "deadeye"
    except Exception:
        return "deadeye"


def load_source(app_dir=APP_DIR):
    """Returns {"version_url", "changelog_url", "zip_url"} or None when not set up.
    The repo comes only from the shipped update_source.json; the branch must be main."""
    try:
        with open(os.path.join(app_dir, "update_source.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        return None
    if not isinstance(cfg, dict):
        return None
    repo = str(cfg.get("repo") or "").strip().strip("/")
    branch = str(cfg.get("branch") or BRANCH).strip()
    if branch != BRANCH or repo.upper() == "OWNER/REPO" or repo.count("/") != 1:
        return None
    owner, name = repo.split("/")
    ok = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")
    if not owner or not name or not set(repo.replace("/", "")) <= ok or ".." in repo:
        return None
    raw = f"https://raw.githubusercontent.com/{repo}/{BRANCH}"
    return {"version_url": raw + "/version.txt", "changelog_url": raw + "/CHANGELOG.txt",
            "zip_url": f"https://codeload.github.com/{repo}/zip/refs/heads/{BRANCH}",
            "sha_url": f"https://api.github.com/repos/{repo}/commits/{BRANCH}", "repo": repo}


def pin_source(src, timeout):
    """Pin the URLs to main's current commit. raw.githubusercontent.com caches a branch for ~5 minutes,
    so a fresh release could look missing, or the zip could be older than version.txt. Commit URLs
    never change, so they are never stale. Falls back to the branch URLs if the API can't be reached
    (e.g. its 60-requests-an-hour limit)."""
    if not src or not src.get("sha_url") or src.get("sha"):
        return src
    try:
        sha = _fetch(src["sha_url"], timeout, accept="application/vnd.github.sha").decode("ascii", "replace").strip()
    except Exception:
        return src
    if len(sha) != 40 or not all(c in "0123456789abcdef" for c in sha):
        return src
    repo = src["repo"]
    raw = f"https://raw.githubusercontent.com/{repo}/{sha}"
    return dict(src, sha=sha, version_url=raw + "/version.txt", changelog_url=raw + "/CHANGELOG.txt",
                zip_url=f"https://codeload.github.com/{repo}/zip/{sha}")


def url_allowed(url):
    try:
        u = urllib.parse.urlsplit(url)
    except Exception:
        return False
    return u.scheme.lower() in ALLOWED_SCHEMES and (u.hostname or "").lower() in ALLOWED_HOSTS


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        if not url_allowed(newurl):
            raise UpdateError(f"Refused a redirect to an unexpected address ({urllib.parse.urlsplit(newurl).hostname}).")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url, timeout, limit=MAX_TEXT_BYTES, accept=None):
    """GET url (HTTPS, allowed hosts only, redirects checked), at most `limit` bytes."""
    if not url_allowed(url):
        raise UpdateError(f"Refused an unexpected update address ({url}).")
    url += ("&" if "?" in url else "?") + f"t={int(time.time())}"   # dodge stale CDN copies
    headers = {"User-Agent": "PoE2-Gear-Scout-Updater"}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(_GuardedRedirect())
    with opener.open(req, timeout=timeout) as r:
        if not url_allowed(r.geturl()):
            raise UpdateError("Refused an answer from an unexpected address.")
        size = r.headers.get("Content-Length")
        if size and size.isdigit() and int(size) > limit:
            raise UpdateError(f"The download is too big ({int(size) // 1024} KB).")
        data = bytearray()
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            data += chunk
            if len(data) > limit:
                raise UpdateError("The download is too big.")
        return bytes(data)


# ---------------------------------------------------------------- changelog

def changelog_since(text, local):
    """Entries newer than `local` from CHANGELOG.txt. Entries are separated by blank lines and
    start with a version number, e.g.
        1.0.1 - 2026-12-12
        - Fixed the ring slots.
    """
    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        block = block.strip()
        if not block:
            continue
        head = block.split()[0]
        try:
            parse_version(head)
        except ValueError:
            continue
        if is_newer(head, local):
            out.append(block)
    return "\n\n".join(out)


# ---------------------------------------------------------------- check

def check(app_dir=APP_DIR, timeout=TIMEOUT):
    """Never raises. Returns a dict:
    status: "unconfigured" | "error" | "current" | "available"
    local, remote, changelog, message
    """
    local = local_version(app_dir)
    res = {"status": "error", "local": local, "remote": None, "changelog": "", "message": ""}
    src = pin_source(load_source(app_dir), timeout)
    if not src:
        res.update(status="unconfigured", message=MSG_UNCONFIGURED)
        return res
    try:
        remote = _fetch(src["version_url"], timeout).decode("utf-8", "replace").strip()
        parse_version(remote)
    except ValueError:
        res["message"] = MSG_UNREACHABLE + " (the version number it sent was not readable)"
        return res
    except UpdateError as e:
        res["message"] = f"{MSG_UNREACHABLE} {e}"
        return res
    except Exception as e:
        res["message"] = f"{MSG_UNREACHABLE} ({type(e).__name__})"
        return res
    res["remote"] = remote
    if not is_newer(remote, local):
        res.update(status="current", message=f"You're up to date (v{local}).")
        return res
    try:
        res["changelog"] = changelog_since(_fetch(src["changelog_url"], timeout).decode("utf-8", "replace"), local)
    except Exception:
        pass
    res.update(status="available", message=f"Version {remote} is available (you have {local}).")
    return res


# ---------------------------------------------------------------- validate

def _safe_rel(name):
    """Normalized forward-slash relative path, or None if unsafe."""
    name = name.replace("\\", "/").strip()
    if not name or name.startswith("/") or ":" in name:
        return None
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def is_protected(rel):
    parts = rel.split("/")
    if parts[0] in PROTECTED_DIRS:
        return True
    if rel in PROTECTED_FILES or rel == "README.txt":   # README.txt is written from readme/ below
        return True
    if rel.endswith(".tmp") and rel[:-4] in PROTECTED_FILES:   # half-written copies of them
        return True
    if PROTECTED_SAVE_RE.match(rel):                    # gear_scout_save.<build>.json: set-aside saves
        return True
    return rel.lower().endswith(PROTECTED_SUFFIXES)


def validate_zip(zip_path, work_dir, local):
    """Checks the downloaded zip and extracts the manifest files into work_dir/files.
    Returns (new_version, [relative paths]). Raises UpdateError."""
    if not zipfile.is_zipfile(zip_path):
        raise UpdateError("The download is not a valid zip file.")
    try:
        with zipfile.ZipFile(zip_path) as z:
            bad = z.testzip()
            if bad:
                raise UpdateError(f"The download is damaged ({bad}).")
            for n in z.namelist():
                if _safe_rel(n) is None or n.replace("\\", "/").split("/")[0] == "":
                    raise UpdateError(f"The download contains an unsafe path ({n!r}). Refused.")
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED_BYTES:
                raise UpdateError("The download is too big once unpacked.")
            names = [n for n in z.namelist() if not n.endswith("/")]
            # GitHub zips put everything in one top folder (repo-branch/). Find it.
            mains = sorted((n for n in names if n.replace("\\", "/").split("/")[-1] == MAIN_SCRIPT),
                           key=lambda n: n.count("/"))
            if not mains:
                raise UpdateError(f"The download has no {MAIN_SCRIPT}.")
            prefix = mains[0][: -len(MAIN_SCRIPT)]
            inner = {n[len(prefix):]: n for n in names if n.startswith(prefix)}
            for need in ("version.txt", "manifest.json"):
                if need not in inner:
                    raise UpdateError(f"The download has no {need}.")
            new_ver = z.read(inner["version.txt"]).decode("utf-8", "replace").strip()
            try:
                parse_version(new_ver)
            except ValueError:
                raise UpdateError(f"The download has an unreadable version ({new_ver!r}).")
            if not is_newer(new_ver, local):
                raise UpdateError(f"The download (v{new_ver}) is not newer than v{local}.")
            try:
                manifest = json.loads(z.read(inner["manifest.json"]).decode("utf-8"))
                files = manifest["files"] if isinstance(manifest, dict) else manifest
                assert isinstance(files, list) and all(isinstance(x, str) for x in files)
            except Exception:
                raise UpdateError("The download's manifest.json is not readable.")
            rels = []
            for f in files:
                rel = _safe_rel(f)
                if rel is None:
                    raise UpdateError(f"The manifest lists an unsafe path: {f!r}")
                if is_protected(rel):
                    continue          # never touch per-user files, even if listed
                if rel not in inner:
                    raise UpdateError(f"The manifest lists {rel}, but it is missing from the download.")
                if rel not in rels:
                    rels.append(rel)
            for need in (MAIN_SCRIPT, "version.txt"):
                if need not in rels:
                    raise UpdateError(f"The manifest does not include {need}.")
            # Extract only manifest files, by reading bytes (no zip-slip possible).
            files_dir = os.path.join(work_dir, "files")
            for rel in rels:
                dest = os.path.join(files_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as out:
                    out.write(z.read(inner[rel]))
    except UpdateError:
        raise
    except Exception as e:
        raise UpdateError(f"The download could not be read ({type(e).__name__}: {e}).")

    files_dir = os.path.join(work_dir, "files")
    cdir = os.path.join(work_dir, "compiled")
    for rel in rels:
        src = os.path.join(files_dir, *rel.split("/"))
        if rel.endswith(".py"):
            try:
                py_compile.compile(src, cfile=os.path.join(cdir, rel.replace("/", "_") + "c"), doraise=True)
            except py_compile.PyCompileError as e:
                raise UpdateError(f"{rel} in the update has an error:\n{e.msg}")
        elif rel.endswith(".json"):
            try:
                with open(src, encoding="utf-8") as f:
                    json.load(f)
            except Exception:
                raise UpdateError(f"{rel} in the update is not valid JSON.")
    # version.txt last: if the PC dies part way, the old version number stays and the next
    # update simply runs again.
    rels.sort(key=lambda r: r == "version.txt")
    return new_ver, rels


# ---------------------------------------------------------------- apply

def _readme_source(app_dir, build):
    names = [f"README_{build}.txt", "README_deadeye.txt"]
    if build.startswith("custom-"):                  # a build the player made (custom_builds/)
        names = ["README_custom.txt"] + names[1:]
    for name in names:
        p = os.path.join(app_dir, "readme", name)
        if os.path.isfile(p):
            return p
    return None


def ensure_readme(app_dir=APP_DIR, force=False):
    """Writes README.txt for this copy's build. Without force, only when README.txt is missing."""
    dest = os.path.join(app_dir, "README.txt")
    if os.path.exists(dest) and not force:
        return False
    src = _readme_source(app_dir, current_build(app_dir))
    if not src:
        return False
    shutil.copyfile(src, dest + ".new")
    os.replace(dest + ".new", dest)
    return True


def _prune_backups(app_dir):
    root = os.path.join(app_dir, BACKUP_DIR_NAME)
    try:
        olds = sorted(os.listdir(root), key=lambda n: os.path.getmtime(os.path.join(root, n)))
    except OSError:
        return
    for name in olds[:-KEEP_BACKUPS]:
        shutil.rmtree(os.path.join(root, name), ignore_errors=True)


def install_files(app_dir, files_dir, rels, old_version):
    """Copies rels from files_dir into app_dir with backup + rollback. Also rewrites README.txt.
    Returns the backup folder. Raises UpdateError after rolling back."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = os.path.join(app_dir, BACKUP_DIR_NAME, f"{old_version}-{stamp}")
    replaced, created = [], []      # rel paths
    readme_src = None

    root_real = os.path.realpath(app_dir)

    def dest_of(rel):
        d = os.path.realpath(os.path.join(app_dir, *rel.split("/")))
        if os.path.commonpath([root_real, d]) != root_real or d == root_real:
            raise UpdateError(f"Refused to write outside the Gear Scout folder ({rel}).")
        return d

    try:
        os.makedirs(backup, exist_ok=True)
        targets = list(rels)
        for rel in targets:
            d = dest_of(rel)
            if os.path.exists(d):
                b = os.path.join(backup, *rel.split("/"))
                os.makedirs(os.path.dirname(b), exist_ok=True)
                shutil.copy2(d, b)
        if os.path.exists(dest_of("README.txt")):
            shutil.copy2(dest_of("README.txt"), os.path.join(backup, "README.txt"))

        for rel in targets:
            d = dest_of(rel)
            existed = os.path.exists(d)
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copyfile(os.path.join(files_dir, *rel.split("/")), d + ".new")
            os.replace(d + ".new", d)
            (replaced if existed else created).append(rel)

        readme_src = _readme_source(app_dir, current_build(app_dir))
        if readme_src:
            d = dest_of("README.txt")
            existed = os.path.exists(d)
            shutil.copyfile(readme_src, d + ".new")
            os.replace(d + ".new", d)
            (replaced if existed else created).append("README.txt")
    except Exception as e:
        problems = []
        for rel in replaced:
            try:
                b = os.path.join(backup, *rel.split("/"))
                shutil.copyfile(b, dest_of(rel) + ".new")
                os.replace(dest_of(rel) + ".new", dest_of(rel))
            except Exception:
                problems.append(rel)
        for rel in created:
            try:
                os.remove(dest_of(rel))
            except Exception:
                problems.append(rel)
        for rel in list(rels) + ["README.txt"]:
            try:
                os.remove(dest_of(rel) + ".new")
            except OSError:
                pass
        if problems:
            raise UpdateError(f"The update failed ({e}) and these files could not be put back: "
                              f"{', '.join(problems)}. Copies are in {backup}")
        raise UpdateError(f"The update failed ({type(e).__name__}: {e}). Nothing was changed.")
    _prune_backups(app_dir)
    return backup


def apply_update(app_dir=APP_DIR, timeout=ZIP_TIMEOUT):
    """Downloads, checks and installs the update. Never raises.
    Returns {"ok": bool, "message": str, "version": new version or None}."""
    local = local_version(app_dir)
    src = pin_source(load_source(app_dir), timeout)
    if not src:
        return {"ok": False, "message": MSG_UNCONFIGURED, "version": None}
    work = os.path.join(app_dir, TMP_DIR_NAME)
    shutil.rmtree(work, ignore_errors=True)
    try:
        os.makedirs(work, exist_ok=True)
        try:
            data = _fetch(src["zip_url"], timeout, limit=MAX_ZIP_BYTES)
        except UpdateError as e:
            return {"ok": False, "message": f"{e}\nNothing was changed.", "version": None}
        except Exception as e:
            return {"ok": False, "message": f"{MSG_UNREACHABLE} ({type(e).__name__}) Nothing was changed.",
                    "version": None}
        zip_path = os.path.join(work, "update.zip")
        with open(zip_path, "wb") as f:
            f.write(data)
        try:
            new_ver, rels = validate_zip(zip_path, work, local)
        except UpdateError as e:
            return {"ok": False, "message": f"{e}\nNothing was changed.", "version": None}
        try:
            install_files(app_dir, os.path.join(work, "files"), rels, local)
        except UpdateError as e:
            return {"ok": False, "message": str(e), "version": None}
        return {"ok": True, "message": f"Updated to v{new_ver}.", "version": new_ver}
    except Exception as e:
        return {"ok": False, "message": f"The update failed ({type(e).__name__}: {e}).", "version": None}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def restart_app(app_dir=APP_DIR):
    """Starts a fresh copy of the app with the same Python (pythonw under the .bat)."""
    import subprocess
    exe = sys.executable
    if os.path.basename(exe).lower() == "python.exe":
        w = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(w):
            exe = w
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([exe, os.path.join(app_dir, MAIN_SCRIPT)], cwd=app_dir, creationflags=flags,
                     close_fds=True)


# ---------------------------------------------------------------- Tk glue

def attach_gui(root, bar, button, on_close, colors):
    """Adds the version label and Update button to `bar` (right side).
    button: the app's button(parent, text, cmd, side=..., padx=...) helper.
    on_close: saves state and destroys the window (called before restarting).
    colors: dict with keys bg, good, gold, head, dim, edge, edge_hi.
    Every network call runs on a worker thread; results come back through a queue that only the
    Tk thread reads (Tk must never be called from another thread)."""
    import queue
    import threading
    import tkinter as tk
    from tkinter import messagebox

    try:
        ensure_readme()
    except Exception:
        pass

    st = {"check": None, "busy": False}
    glyph = (getattr(root, "_art", {}) or {}).get("glyphs", {}).get("update")
    try:
        btn = button(bar, " Check for updates", lambda: on_click(), side="right", padx=(3, 0), img=glyph)
    except TypeError:                      # older app without image support
        btn = button(bar, "Check for updates", lambda: on_click(), side="right", padx=(3, 0))
    tk.Label(bar, text=f"v{local_version()}", bg=colors["bg"], fg=colors["dim"],
             font=btn.cget("font")).pack(side="right", padx=(6, 3))

    def style(text, highlight=False):
        btn.config(text=(" " if glyph else "") + text.lstrip())
        if highlight:
            btn.config(bg="#1c2a14", fg=colors["good"], highlightbackground=colors["good"])
            btn.bind("<Leave>", lambda e: btn.config(highlightbackground=colors["good"], fg=colors["good"]))
        else:
            btn.config(bg="#1d1710", fg=colors["gold"], highlightbackground=colors["edge"])
            btn.bind("<Leave>", lambda e: btn.config(highlightbackground=colors["edge"], fg=colors["gold"]))

    results = queue.Queue()

    def poll_results():
        while True:
            try:
                done, res = results.get_nowait()
            except queue.Empty:
                break
            done(res)
        try:
            root.after(100, poll_results)
        except Exception:
            pass                        # window already closed

    def in_thread(work, done):
        def run():
            try:
                res = work()
            except Exception as e:      # belt and braces: check/apply never raise
                res = {"status": "error", "ok": False, "message": f"{MSG_UNREACHABLE} ({e})"}
            results.put((done, res))
        threading.Thread(target=run, daemon=True).start()

    def checked(res, silent):
        st["busy"] = False
        st["check"] = res
        if res["status"] == "available":
            style(f"Update available ({res['remote']})", highlight=True)
            if not silent:
                offer(res)
            return
        style("Check for updates")
        if not silent:
            if res["status"] == "current":
                messagebox.showinfo("Gear Scout update", res["message"], parent=root)
            else:
                messagebox.showwarning("Gear Scout update", res["message"], parent=root)

    def offer(res):
        notes = res.get("changelog") or "(no notes for this version)"
        if len(notes) > 1500:
            notes = notes[:1500] + "\n..."
        if not messagebox.askyesno(
                "Gear Scout update",
                f"Update from v{res['local']} to v{res['remote']}?\n\nWhat's new:\n{notes}\n\n"
                "Your saved gear, prices and build choice are kept.\nGear Scout restarts when it's done.",
                parent=root):
            return
        st["busy"] = True
        style("Updating...")
        in_thread(apply_update, applied)

    def applied(res):
        st["busy"] = False
        if not res.get("ok"):
            style("Check for updates")
            st["check"] = None
            messagebox.showerror("Gear Scout update", res.get("message", "The update failed."), parent=root)
            return
        style(f"Updated to {res['version']}")
        messagebox.showinfo("Gear Scout update", f"{res['message']} Gear Scout will restart now.", parent=root)
        try:
            restart_app()
        except Exception as e:
            messagebox.showinfo("Gear Scout update",
                                f"Updated, but it couldn't restart by itself ({e}).\n"
                                "Close Gear Scout and start it again.", parent=root)
            return
        on_close()

    def on_click():
        if st["busy"]:
            return
        res = st["check"]
        if res and res["status"] == "available":
            offer(res)
            return
        st["busy"] = True
        style("Checking...")
        in_thread(check, lambda r: checked(r, silent=False))

    # Silent check shortly after startup; never blocks or interrupts.
    def startup_check():
        if st["busy"]:
            return
        st["busy"] = True
        in_thread(lambda: check(timeout=5), lambda r: checked(r, silent=True))
    root.after(100, poll_results)
    root.after(1500, startup_check)
    return btn
