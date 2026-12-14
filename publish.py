"""Publish a Gear Scout update (owner only; not shipped to players).

    py -3 publish.py                       bump patch (1.0.0 -> 1.0.1), asks for a changelog line
    py -3 publish.py -m "Fixed ring slots" same, with the line given
    py -3 publish.py --minor -m "..."      1.0.x -> 1.1.0   (--major: 1.x -> 2.0.0)
    py -3 publish.py --dry-run -m "..."    show what would happen, change nothing
    py -3 publish.py --check               only run the safety checks

Safety (the repo is public): before anything is changed, and again right before the push, it
refuses if a per-user file is tracked (profile.json, saves, prices, icons, backups, *.bak), or
any tracked text file contains a local folder path, an email address or something that looks
like a secret (passcode, key or access token). It also refuses if a .py file doesn't compile or tests fail.

What it does: checks every .py compiles, bumps version.txt, adds the line to the top of
CHANGELOG.txt, rewrites manifest.json (the list of files players receive = every tracked file
except the owner-only ones below), stages tracked files, commits and pushes.
Players then see "Update available" in Gear Scout and press it.
"""
import argparse
import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# Tracked files that players never receive.
OWNER_ONLY = {"publish.py", "Publish_Update.bat", ".gitignore", "build_essence_data.py", "pob_bases.json", "tools/make_art.py", "tools/build_uniques.py",
              "assets/social_preview.png", "assets/app_icon.svg", "tools/build_mordecai_data.py", "OWNER_SETUP_MORDECAI.txt"}
OWNER_ONLY_DIRS = ("tests/",)

# Per-user files that must never be in the public repo.
USER_FILES = {"profile.json", "gear_scout_save.json", "prices.json", "trade_stats_cache.json", "build_stage.json",
              "stat_knowledge.json", "trade_listings_cache.json", "trade_limits.json",
              "mordecai_key.json", "mordecai_settings.json", "mordecai_session.json"}
USER_DIRS = ("icons/", ".update_tmp/", ".update_backup/", "custom_builds/")

# Things that must never be published. Patterns are split up so this file doesn't flag itself.
LEAK_PATTERNS = [
    ("local folder path", re.compile(r"[A-Za-z]:[\\/]+Users[\\/]", re.I)),
    ("local folder path", re.compile(r"/" + r"Users/|/" + r"home/")),
    ("email address", re.compile(r"[A-Za-z0-9._%+-]+" + "@" + r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?!(?:png|jpe?g|gif|ico|svg|webp)\b)[A-Za-z]{2,}\b")),
    ("GitHub token", re.compile(r"\b(?:gh" + r"o_|gh" + r"p_|gh[usr]_|github" + r"_pat_)[A-Za-z0-9_]{8,}")),
    ("Anthropic key (sk-ant-)", re.compile(r"s" + r"k-an" + r"t-[A-Za-z0-9_-]{4,}")),
    ("API key (sk-)", re.compile(r"\bs" + r"k-[A-Za-z0-9_-]{8,}")),
    ("AWS key", re.compile(r"\bAK" + r"IA[0-9A-Z]{12,}")),
    ("the word pass" "word", re.compile("pass" + "word", re.I)),
    # an api-key name assigned a literal value (a header *name* such as x-api-key passing a variable is fine)
    ("an api" "_key value", re.compile("api" + r"[_-]?" + "key" + r"""["']?\s*[:=]\s*["'0-9]""", re.I)),
]


def user_file_hits(paths):
    """Tracked/staged paths that are per-user files."""
    out = []
    for p in paths:
        q = p.replace("\\", "/")
        base = q.rsplit("/", 1)[-1]
        if (base in USER_FILES or base.lower().endswith(".bak")
                or re.match(r"gear_scout_save\..+\.json$", base, re.I)
                or any(q.startswith(d) or ("/" + d) in q for d in USER_DIRS)):
            out.append(p)
    return out


def leak_hits(name, text):
    """[(file, line number, what, snippet)] for anything that must not be published."""
    out = []
    for no, line in enumerate(text.splitlines(), 1):
        for what, rx in LEAK_PATTERNS:
            m = rx.search(line)
            if m:
                a = max(0, m.start() - 20)
                out.append((name, no, what, line[a:m.end() + 20].strip()))
    return out


def safety_scan(files):
    """files: {path: bytes}. Returns a list of problem strings (empty = safe)."""
    problems = [f"per-user file is tracked: {p}" for p in user_file_hits(files)]
    for p, data in files.items():
        if b"\0" in data[:8192]:
            continue                         # binary
        for f, no, what, snip in leak_hits(p, data.decode("utf-8", "replace")):
            problems.append(f"{f}:{no}: {what}: {snip}")
    return problems


def index_files():
    """{path: bytes} for everything in the git index (what a commit would contain)."""
    out = {}
    for p in [f for f in git("ls-files").splitlines() if f]:
        r = subprocess.run(["git", "show", f":{p}"], cwd=HERE, capture_output=True)
        out[p] = r.stdout
    return out


def refuse_if_unsafe(when):
    problems = safety_scan(index_files())
    if problems:
        print(f"REFUSING ({when}): the repo is public and these must not be published:")
        for p in problems:
            print("   ", p)
        sys.exit(1)


def run_tests():
    tdir = os.path.join(HERE, "tests")
    if not os.path.isdir(tdir):
        return
    r = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=HERE)
    if r.returncode != 0:
        sys.exit("Not publishing: tests failed.")


def git(*args, check=True):
    r = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed:\n{r.stderr.strip()}")
    return r.stdout


def export_ignored(paths):
    """Files marked export-ignore in .gitattributes: not in GitHub's zip, so they must not be in the manifest
    (the updater refuses a download that lacks a manifest file)."""
    if not paths:
        return set()
    out = git("check-attr", "export-ignore", "--", *paths)
    return {line.split(": ")[0] for line in out.splitlines() if line.endswith(": set")}


def manifest_missing_from_archive():
    """Build the same zip GitHub serves (git archive honours export-ignore) and list manifest files it lacks."""
    import io, zipfile
    data = subprocess.run(["git", "archive", "--format=zip", "HEAD"], cwd=HERE, capture_output=True).stdout
    names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
    files = json.loads(git("show", "HEAD:manifest.json"))["files"]
    return [f for f in files if f not in names]


def bump(ver, part):
    nums = [int(x) for x in ver.strip().split(".")]
    nums += [0] * (3 - len(nums))
    i = {"major": 0, "minor": 1, "patch": 2}[part]
    nums[i] += 1
    for j in range(i + 1, 3):
        nums[j] = 0
    return ".".join(map(str, nums[:3]))


def main():
    ap = argparse.ArgumentParser(description="Publish a Gear Scout update.")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--minor", action="store_true")
    g.add_argument("--major", action="store_true")
    ap.add_argument("-m", "--message", help="one changelog line (what changed, for the players)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-push", action="store_true", help="commit but do not push")
    ap.add_argument("--check", action="store_true", help="only run the safety checks and tests")
    a = ap.parse_args()

    git("rev-parse", "--is-inside-work-tree")
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()

    # 1. Every tracked .py must compile.
    tracked = [f for f in git("ls-files").splitlines() if f]
    with tempfile.TemporaryDirectory() as tmp:
        for f in tracked:
            if f.endswith(".py") and os.path.exists(os.path.join(HERE, f)):
                try:
                    py_compile.compile(os.path.join(HERE, f), cfile=os.path.join(tmp, "x.pyc"), doraise=True)
                except py_compile.PyCompileError as e:
                    sys.exit(f"Not publishing: {f} has an error.\n{e.msg}")
    for f in tracked:
        if f.endswith(".json") and os.path.exists(os.path.join(HERE, f)):
            try:
                with open(os.path.join(HERE, f), encoding="utf-8") as fh:
                    json.load(fh)
            except Exception as e:
                sys.exit(f"Not publishing: {f} is not valid JSON ({e}).")

    git("add", "-u")                 # what will be committed: every tracked file as it is now
    refuse_if_unsafe("before publishing")
    run_tests()
    if a.check:
        print("Safety checks and tests passed.")
        return

    untracked = [f for f in git("ls-files", "--others", "--exclude-standard").splitlines() if f]
    if untracked:
        print("Note: these new files are NOT tracked, so players won't get them:")
        for f in untracked:
            print("   ", f)
        print("  (run  git add <file>  first if they should ship)\n")

    # 2. Version + changelog.
    with open(os.path.join(HERE, "version.txt"), encoding="utf-8") as fh:
        old = fh.read().strip()
    new = bump(old, "major" if a.major else "minor" if a.minor else "patch")
    line = a.message
    if not line:
        line = input(f"What changed in {new}? (one line for the players): ").strip()
    if not line:
        sys.exit("Not publishing: a changelog line is needed.")
    bad = leak_hits("changelog line", line)
    if bad:
        sys.exit(f"Not publishing: the changelog line contains {bad[0][2]}.")

    ignored = export_ignored(tracked)       # GitHub leaves these out of the download zip
    manifest = sorted(set(f for f in tracked if f not in OWNER_ONLY and not f.startswith(OWNER_ONLY_DIRS)
                          and f not in ignored) | {"version.txt", "CHANGELOG.txt", "manifest.json"})
    print(f"Version {old} -> {new} on branch {branch}")
    print(f"Changelog: {line}")
    print(f"Files shipped to players ({len(manifest)}): {', '.join(manifest)}")
    if branch != "main" and not a.no_push:
        print(f"Warning: you are on branch {branch}; players only update from main, so it won't be pushed.")
    if a.dry_run:
        print("\nDry run: nothing changed.")
        return

    with open(os.path.join(HERE, "version.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(new + "\n")
    cl_path = os.path.join(HERE, "CHANGELOG.txt")
    try:
        with open(cl_path, encoding="utf-8") as fh:
            old_cl = fh.read().strip()
    except FileNotFoundError:
        old_cl = ""
    entry = f"{new} - {time.strftime('%Y-%m-%d')}\n- {line}"
    with open(cl_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(entry + ("\n\n" + old_cl if old_cl else "") + "\n")
    with open(os.path.join(HERE, "manifest.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"version": new, "files": manifest}, fh, indent=1)
        fh.write("\n")

    # 3. Commit and push.
    git("add", "-u")
    git("add", "version.txt", "CHANGELOG.txt", "manifest.json")
    refuse_if_unsafe("before commit")
    git("commit", "-m", f"Release {new}: {line}")
    print(f"Committed {new}.")
    if a.no_push:
        print("Not pushed (--no-push).")
        return
    if branch != "main":
        sys.exit(f"Committed on branch {branch}, not pushed: players only update from main.")
    refuse_if_unsafe("before push")
    missing = manifest_missing_from_archive()
    if missing:
        sys.exit("Not pushed: these manifest files would be missing from the download, so every player's "
                 f"update would be refused: {', '.join(missing)}")
    r = subprocess.run(["git", "push", "origin", branch], cwd=HERE)
    if r.returncode != 0:
        sys.exit("Push failed. The release is committed locally; fix the problem and run  git push")
    print(f"Published {new}. Players will see 'Update available ({new})' next time Gear Scout starts.")


if __name__ == "__main__":
    main()
