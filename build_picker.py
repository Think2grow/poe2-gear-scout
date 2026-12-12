"""Which build this copy of Gear Scout scores for: profile.json, the "Pick your build" window and
switching builds. Only Python's standard library is used.

profile.json holds the choice: {"build": "deadeye"}, {"build": "lich"} or {"build": "arc"}.
- profile.json present: that build (anything unreadable or unknown counts as Deadeye, as before).
- No profile.json but a gear_scout_save.json: an install from before the picker existed, which was
  always Deadeye. It stays Deadeye and is never asked.
- Neither: a brand-new install. poe2_gear_scout.py shows the picker before it builds anything that
  depends on the build, so the first launch needs no restart.

Switching builds later ("Change build..." in the main window) writes profile.json and restarts
the app. Saved gear belongs to one build, so the current save can be set aside as
gear_scout_save.<oldbuild>.json and the new build's own set-aside save comes back.
"""
import json
import os

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_NAME = "profile.json"
SAVE_NAME = "gear_scout_save.json"
DEFAULT_BUILD = "deadeye"

# (key, title, one-line description), in the order the picker shows them
BUILDS = [
    ("deadeye", "Lightning Arrow Deadeye",
     "Bow and quiver. Scores bow damage, attack speed, life and resistances."),
    ("lich", "ED Contagion Lich",
     "Chaos caster with a wand or staff and a focus. Scores spell levels, chaos damage and energy shield."),
    ("arc", "Arc Sorceress",
     "Lightning caster with a wand or staff and a focus. Scores spell levels, lightning damage and energy shield."),
]
TITLES = {k: t for k, t, _ in BUILDS}
CARRY_KEYS = ("geometry", "ui_version")     # window placement follows you to the other build's save

# Same palette as the main window (poe2_gear_scout.py), which isn't built yet when the picker runs
C_BG = "#0b0907"; C_PANEL = "#15110c"; C_EDGE = "#4b3d27"; C_EDGE_HI = "#8a7148"
C_GOLD = "#c8aa6e"; C_TEXT = "#c9c3b5"; C_DIM = "#7d7666"; C_HEAD = "#d9bf8c"
C_SEL = "#1d1710"; C_GOOD = "#6fcf5f"


# ----------------------------------------------------------------- files

def normalize(value):
    """A known build key for value, or None."""
    s = str(value or "").strip().lower()
    return s if s in TITLES else None


def profile_path(app_dir=APP_DIR):
    return os.path.join(app_dir, PROFILE_NAME)


def save_path(app_dir=APP_DIR, build=None):
    """gear_scout_save.json, or gear_scout_save.<build>.json for a build's set-aside save."""
    return os.path.join(app_dir, f"gear_scout_save.{build}.json" if build else SAVE_NAME)


def read_profile(app_dir=APP_DIR):
    """The build in profile.json, or None when there is no profile.json."""
    p = profile_path(app_dir)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return normalize(data.get("build") if isinstance(data, dict) else None) or DEFAULT_BUILD
    except Exception:
        return DEFAULT_BUILD


def resolve_build(app_dir=APP_DIR, env=None):
    """Returns (build, needs_picker). needs_picker is True only for a brand-new install."""
    env = os.environ if env is None else env
    if env.get("GEAR_SCOUT_BUILD"):                      # tests score all three builds from one folder
        return normalize(env["GEAR_SCOUT_BUILD"]) or DEFAULT_BUILD, False
    build = read_profile(app_dir)
    if build:
        return build, False
    if os.path.exists(save_path(app_dir)):
        return DEFAULT_BUILD, False                      # older install: always Deadeye, never asked
    return DEFAULT_BUILD, True


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def write_profile(app_dir, build):
    b = normalize(build)
    if not b:
        raise ValueError(f"unknown build {build!r}")
    _write_json(profile_path(app_dir), {"build": b})
    return b


def write_readme(app_dir=APP_DIR):
    """README.txt for the build in profile.json (updater.ensure_readme). Never raises."""
    try:
        import updater
        return updater.ensure_readme(app_dir, force=True)
    except Exception:
        return False


def _carry_over(app_dir, carried):
    """Copies window placement into the (new) current save, creating a minimal one if needed."""
    if not carried:
        return
    p = save_path(app_dir)
    data = {}
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return                                       # leave a damaged save for the app to report
        if not isinstance(data, dict):
            return
    data.update(carried)
    _write_json(p, data)


def switch_build(app_dir, old, new, set_aside=True):
    """Points this copy at build `new`, keeping saves apart when set_aside.

    set_aside: gear_scout_save.json -> gear_scout_save.<old>.json, then gear_scout_save.<new>.json
    (if there is one) -> gear_scout_save.json. Window placement carries over. Without set_aside the
    save stays as it is. profile.json is written last; on failure the save files are put back.
    Returns {"build", "set_aside": path or None, "restored": path or None}."""
    old = normalize(old) or DEFAULT_BUILD
    new = normalize(new)
    if not new:
        raise ValueError("unknown build")
    cur, stash, back = save_path(app_dir), save_path(app_dir, old), save_path(app_dir, new)
    out = {"build": new, "set_aside": None, "restored": None}
    if not set_aside or old == new:
        write_profile(app_dir, new)
        write_readme(app_dir)
        return out
    carried = {}
    if os.path.exists(cur):
        try:
            with open(cur, encoding="utf-8") as f:
                s = json.load(f)
            carried = {k: s[k] for k in CARRY_KEYS if isinstance(s, dict) and k in s}
        except Exception:
            pass
    moved = []
    try:
        if os.path.exists(cur):
            os.replace(cur, stash); moved.append((stash, cur)); out["set_aside"] = stash
        if os.path.exists(back):
            os.replace(back, cur); moved.append((cur, back)); out["restored"] = cur
        write_profile(app_dir, new)
    except Exception:
        for a, b in reversed(moved):                     # undo: same files, same names as before
            try:
                os.replace(a, b)
            except OSError:
                pass
        raise
    try:
        _carry_over(app_dir, carried)
    except Exception:
        pass
    write_readme(app_dir)
    return out


def restart(app_dir=APP_DIR):
    """Starts a fresh copy of the app (updater.restart_app)."""
    import updater
    updater.restart_app(app_dir)


# ----------------------------------------------------------------- window

def _fonts(tkfont):
    fams = set(tkfont.families())
    serif = next((f for f in ("Fontin SmallCaps", "Fontin", "Palatino Linotype", "Book Antiqua", "Georgia",
                              "DejaVu Serif") if f in fams), "TkDefaultFont")
    return serif


def _decorate(win, tk, assets):
    """Window icon from assets (same as the main window). Returns the images to keep alive."""
    try:
        win.iconbitmap(default=os.path.join(assets, "app.ico"))
    except Exception:
        pass
    imgs = []
    for n in ("app_icon_16.png", "app_icon_32.png", "app_icon_48.png", "app_icon.png"):
        try:
            imgs.append(tk.PhotoImage(master=win, file=os.path.join(assets, n)))
        except Exception:
            pass
    if imgs:
        try:
            win.iconphoto(True, *imgs)
        except Exception:
            pass
    return imgs


def pick(app_dir=APP_DIR, current=None, parent=None):
    """Shows "Pick your build". Returns {"build", "set_aside"} or None when closed.

    parent None: its own window (first launch, before the main window exists).
    parent = the main window: a modal window; picking another build then asks what to do with the
    saved gear (set it aside, recommended, or keep it)."""
    import tkinter as tk
    import tkinter.font as tkfont

    changing = parent is not None
    if changing:
        win = tk.Toplevel(parent)
        win.transient(parent)
    else:
        try:                              # own taskbar icon instead of pythonw's (as run_gui does)
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PoE2GearScout")
        except Exception:
            pass
        win = tk.Tk()
    assets = os.path.join(app_dir, "assets")
    win._art = _decorate(win, tk, assets)
    win.title("PoE2 Gear Scout  ·  Change build" if changing else "PoE2 Gear Scout  ·  Pick your build")
    win.configure(bg=C_BG)
    win.resizable(False, False)
    win.attributes("-topmost", True)

    serif = _fonts(tkfont)
    F_H1 = (serif, 16, "bold"); F_CARD = (serif, 12, "bold"); F_BODY = (serif, 10); F_SMALL = (serif, 9)

    result = {"value": None}
    keys_on = {"enter": lambda: None}             # what Enter does on the page that's showing
    sel = {"build": normalize(current)}

    body = tk.Frame(win, bg=C_BG, padx=32, pady=24)
    body.pack(fill="both", expand=True)

    try:
        big = win.winfo_fpixels("1i") > 140
        logo = tk.PhotoImage(master=win, file=os.path.join(assets, "logo@2x.png" if big else "logo.png"))
        win._art.append(logo)
        tk.Label(body, image=logo, bg=C_BG).pack(pady=(0, 14))
    except Exception:
        tk.Label(body, text="PoE2 Gear Scout", bg=C_BG, fg=C_GOLD, font=F_H1).pack(pady=(0, 14))

    page = tk.Frame(body, bg=C_BG)
    page.pack(fill="both", expand=True)

    def clear():
        for w in page.winfo_children():
            w.destroy()

    def heading(text, sub):
        tk.Label(page, text=text, bg=C_BG, fg=C_HEAD, font=F_H1).pack()
        tk.Label(page, text=sub, bg=C_BG, fg=C_DIM, font=F_BODY, wraplength=500, justify="center"
                 ).pack(pady=(4, 16))

    def button(parent_, text, cmd, primary=False):
        b = tk.Label(parent_, text=text, bg="#241b10" if primary else C_SEL, fg=C_HEAD if primary else C_GOLD,
                     font=(serif, 11, "bold") if primary else F_BODY, padx=22 if primary else 14, pady=7,
                     highlightthickness=1, highlightbackground=C_GOLD if primary else C_EDGE, cursor="hand2")
        b.enabled = True

        def click(_e=None):
            if b.enabled:
                cmd()
        b.bind("<Button-1>", click)
        b.bind("<Enter>", lambda e: b.enabled and b.config(highlightbackground=C_HEAD if primary else C_EDGE_HI))
        b.bind("<Leave>", lambda e: b.enabled and b.config(highlightbackground=C_GOLD if primary else C_EDGE))

        def enable(on):
            b.enabled = on
            b.config(fg=(C_HEAD if primary else C_GOLD) if on else C_DIM, cursor="hand2" if on else "arrow",
                     highlightbackground=(C_GOLD if primary else C_EDGE) if on else "#2a2218",
                     bg=("#241b10" if primary else C_SEL) if on else C_PANEL)
        b.enable = enable
        return b

    def card_list(options, chosen, on_pick, on_double=None):
        """Big selectable cards. options: [(key, title, desc, tag)]. Returns {key: refresh}."""
        cards = {}

        def paint():
            for k, (ring, outer, inner, dot, labels) in cards.items():
                on = chosen() == k
                ring.config(bg=C_GOLD if on else C_BG)           # selected: a 2px gold frame, same size
                outer.config(bg=C_GOLD if on else C_EDGE)
                bg = C_SEL if on else C_PANEL
                for w in [inner] + labels:
                    w.config(bg=bg)
                dot.config(bg=bg)
                dot.delete("all")
                dot.create_oval(3, 3, 19, 19, outline=C_GOLD if on else C_EDGE_HI, width=2)
                if on:
                    dot.create_oval(8, 8, 14, 14, fill=C_GOLD, outline=C_GOLD)

        for key, title, desc, tag in options:
            ring = tk.Frame(page, bg=C_BG, padx=1, pady=1)
            ring.pack(fill="x", pady=4)
            outer = tk.Frame(ring, bg=C_EDGE, padx=1, pady=1)
            outer.pack(fill="x")
            inner = tk.Frame(outer, bg=C_PANEL, padx=14, pady=11, cursor="hand2")
            inner.pack(fill="x")
            dot = tk.Canvas(inner, width=22, height=22, bg=C_PANEL, highlightthickness=0, cursor="hand2")
            dot.pack(side="left", anchor="n", padx=(0, 12), pady=(2, 0))
            txt = tk.Frame(inner, bg=C_PANEL, cursor="hand2")
            txt.pack(side="left", fill="x", expand=True)
            row = tk.Frame(txt, bg=C_PANEL, cursor="hand2")
            row.pack(fill="x")
            t = tk.Label(row, text=title, bg=C_PANEL, fg=C_GOLD, font=F_CARD, anchor="w", cursor="hand2")
            t.pack(side="left")
            labels = [txt, row, t]
            if tag:
                g = tk.Label(row, text=tag, bg=C_PANEL, fg=C_DIM, font=F_SMALL, cursor="hand2")
                g.pack(side="left", padx=(8, 0), pady=(3, 0))
                labels.append(g)
            d = tk.Label(txt, text=desc, bg=C_PANEL, fg=C_TEXT, font=F_BODY, anchor="w", justify="left",
                         wraplength=430, cursor="hand2")
            d.pack(fill="x", pady=(2, 0))
            labels.append(d)
            cards[key] = (ring, outer, inner, dot, labels)

            def hover(on, k=key, o=outer):
                if chosen() != k:
                    o.config(bg=C_EDGE_HI if on else C_EDGE)
            for w in [inner, dot] + labels:
                w.bind("<Button-1>", lambda e, k=key: (on_pick(k), paint()))
                if on_double:
                    w.bind("<Double-Button-1>", lambda e, k=key: (on_pick(k), paint(), on_double()))
                w.bind("<Enter>", lambda e, h=hover: h(True))
                w.bind("<Leave>", lambda e, h=hover: h(False))
        paint()
        return paint

    def finish(value):
        result["value"] = value
        win.destroy()

    # ---- page 1: the three builds
    def show_builds():
        clear()
        if changing:
            heading("Which build are you playing?",
                    f"Gear Scout is scoring for {TITLES.get(normalize(current), TITLES[DEFAULT_BUILD])}. "
                    "Pick another build to switch.")
        else:
            heading("Which build are you playing?",
                    "Gear Scout scores every item for one build. You can change it later.")
        cont = {}

        def choose(k):
            sel["build"] = k
            if cont:
                cont["b"].enable(True)
        paint = card_list([(k, t, d, "current" if changing and k == normalize(current) else "")
                           for k, t, d in BUILDS], lambda: sel["build"], choose, on_double=lambda: go())

        bar = tk.Frame(page, bg=C_BG)
        bar.pack(fill="x", pady=(18, 0))
        tk.Label(bar, text="Your choice is stored in profile.json\nin the Gear Scout folder.", bg=C_BG,
                 fg=C_DIM, font=F_SMALL, justify="left").pack(side="left")
        cont["b"] = button(bar, "Continue", lambda: go(), primary=True)
        cont["b"].pack(side="right")
        if changing:
            button(bar, "Cancel", lambda: finish(None)).pack(side="right", padx=(0, 8))
        cont["b"].enable(bool(sel["build"]))
        keys_on.update(enter=go, paint=paint, cont=cont["b"])
        fit()

    def go():
        b = sel["build"]
        if not b:
            return
        if not changing:
            finish({"build": b, "set_aside": True})
        elif b == normalize(current):
            finish(None)
        else:
            show_confirm(b)

    # ---- page 2 (change only): what happens to the saved gear
    def show_confirm(new):
        clear()
        old = normalize(current) or DEFAULT_BUILD
        old_t, new_t = TITLES[old], TITLES[new]
        heading(f"Switch to {new_t}?",
                "Saved gear and recent checks belong to one build. Choose what to do with "
                f"the {old_t} save. Gear Scout restarts after you switch.")
        has_back = os.path.exists(save_path(app_dir, new))
        how = {"v": "aside"}
        card_list([
            ("aside", f"Set my {old_t} gear aside", (
                f"Recommended. It comes back when you switch back. "
                + (f"Your {new_t} gear from last time is restored." if has_back
                   else f"{new_t} starts with an empty gear list.")), ""),
            ("keep", "Keep my current save", (
                f"Keeps your armor, jewelry and resistances. Items {new_t} can't use, "
                "like the other build's weapon, are left out."), ""),
        ], lambda: how["v"], lambda k: how.__setitem__("v", k), on_double=lambda: done())

        def done():
            finish({"build": new, "set_aside": how["v"] == "aside"})
        bar = tk.Frame(page, bg=C_BG)
        bar.pack(fill="x", pady=(18, 0))
        button(bar, "Back", show_builds).pack(side="left")
        button(bar, "Switch and restart", done, primary=True).pack(side="right")
        keys_on["enter"] = done
        fit()

    def key_move(step):
        if keys_on.get("enter") is not go:
            return
        keys = [k for k, _, _ in BUILDS]
        i = keys.index(sel["build"]) if sel["build"] in keys else (-1 if step > 0 else 0)
        sel["build"] = keys[(i + step) % len(keys)]
        keys_on["paint"]()
        keys_on["cont"].enable(True)

    def fit():
        """Size the window to the page that's showing; placed once, then only resized."""
        win.update_idletasks()
        w, h = max(win.winfo_reqwidth(), 580), win.winfo_reqheight()
        if keys_on.get("placed"):
            win.geometry(f"{w}x{h}")
            return
        keys_on["placed"] = True
        if changing:
            x = parent.winfo_rootx() + max(0, (parent.winfo_width() - w) // 2)
            y = parent.winfo_rooty() + max(0, (parent.winfo_height() - h) // 3)
        else:
            x = (win.winfo_screenwidth() - w) // 2
            y = max(0, (win.winfo_screenheight() - h) // 3)
        win.geometry(f"{w}x{h}+{x}+{y}")

    show_builds()
    win.bind("<Escape>", lambda e: finish(None))
    win.bind("<Return>", lambda e: keys_on["enter"]())
    win.bind("<Up>", lambda e: key_move(-1))
    win.bind("<Down>", lambda e: key_move(1))
    win.protocol("WM_DELETE_WINDOW", lambda: finish(None))

    win.focus_force()
    if changing:
        win.grab_set()
        parent.wait_window(win)
    else:
        win.mainloop()
    return result["value"]


def first_run(app_dir=APP_DIR):
    """The first-launch picker: writes profile.json and README.txt for the pick. Returns the build,
    or None when the window was closed without picking (the app then quits; next launch asks again).
    If the window can't be shown at all, Deadeye is used without writing anything."""
    try:
        res = pick(app_dir)
    except Exception:
        return DEFAULT_BUILD
    if not res:
        return None
    b = write_profile(app_dir, res["build"])
    write_readme(app_dir)
    return b
