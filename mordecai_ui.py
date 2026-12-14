"""The Mordecai tab (Tkinter). The chat logic lives in mordecai.py; this file only draws it.

build(parent, ctx) returns an object with .show() (tab opened) and .item_copied(item).
ctx carries what poe2_gear_scout.run_gui already has: tk, root, gear module, state, ui_q (worker
threads put callables there; only the Tk thread runs them), the panel/button/text_widget helpers,
fonts and colors, get_last_item(), and switch_build(build_id, set_aside) (saves, switches, restarts).
"""
import re
import threading

import mordecai as M

WELCOME = [
    ("h", "Mordecai, your build guide"),
    ("p", "Ask about your build in plain words. Mordecai checks the PoE2 1.0 passive tree, gems and uniques, "
          "your saved gear and your Path of Building import before it answers, and gives you one step at a time."),
    ("p", "Try:"),
    ("li", "I'm doing an Arc Sorceress. What should I take next on the tree?"),
    ("li", "Paste an item (Ctrl+C in game, then Ctrl+V here) and ask if it's worth wearing."),
    ("li", "Press Paste guide and paste a guide from the web; Mordecai will follow it."),
    ("li", "Ask for a new build (\"I want a tanky minion build\"), or paste a guide's link here to switch to it."),
    ("li", "Find me a 10%+ upgrade for my gloves under 20 exalted."),
]

TOOL_WORDS = {
    "get_character": "checking your character",
    "score_item": "scoring the item against your gear",
    "search_passives": "searching the passive tree",
    "get_passive": "reading a passive",
    "path_between": "finding the path on the tree",
    "nearby_notables": "looking at notables near your tree",
    "search_gems": "searching gems",
    "get_gem": "reading a gem",
    "search_uniques": "searching uniques",
    "search_mods": "checking which mods can roll",
    "get_unique": "reading the unique",
    "get_active_guide": "reading your guide",
    "set_build_goal": "remembering your build",
    "save_guide": "saving the guide",
    "propose_build_profile": "preparing a build for Gear Scout",
    "find_trade_upgrades": "searching the trade site and scoring the listings",
    "trade_item_link": "making a trade link for just that item",
    "set_build_stage": "updating what your gear checks count",
    "recall": "checking what I already know",
    "rate_stat": "saving that rating for your gear checks",
    "remember": "saving that for next time",
}

INLINE = re.compile(r"(\*\*[^*\n]+?\*\*|`[^`\n]+`|\*[^*\s][^*\n]*?\*)")


def build(parent, ctx):
    return MordecaiTab(parent, ctx)


class MordecaiTab:
    def __init__(self, parent, ctx):
        self.ctx = c = ctx
        tk = self.tk = c["tk"]
        self.root, self.G, self.ui_q = c["root"], c["gear"], c["ui_q"]
        self.C = c["colors"]
        self.F = c["fonts"]
        self.app_dir = c["app_dir"]
        self.frame = tk.Frame(parent, bg=self.C["bg"])
        self.session = M.Session(self.app_dir)
        self.data = M.GameData(self.app_dir)
        self.chat = None
        self.busy = False
        self.live = {"buf": "", "in_text": False, "said_name": False, "code": False}
        self.pending_item = None
        self.last_model = None       # Auto: the model that answered last (status line)
        self.cards = []              # build cards in the chat (tests / screenshots)

        outer, inner = c["panel"](self.frame, "Mordecai · build guide")
        outer.pack(fill="both", expand=True)
        self.inner = inner
        self.connect_box = tk.Frame(inner, bg=self.C["panel"])
        self.chat_box = tk.Frame(inner, bg=self.C["panel"])
        self._build_connect()
        self._build_chat()
        self.foot = tk.Label(self.frame, bg=self.C["bg"], fg=self.C["dim"], font=self.F["small"], anchor="w",
                             justify="left")
        self.foot.pack(fill="x", pady=(6, 10))
        self._refresh_mode()

    # ================================================================ connect panel
    def _build_connect(self):
        tk, C, F = self.tk, self.C, self.F
        b = self.connect_box
        tk.Label(b, text="Connect Mordecai", bg=C["panel"], fg=C["head"], font=F["title"]).pack(anchor="w", padx=14, pady=(14, 4))
        tk.Label(b, text="Mordecai runs on Claude, made by Anthropic. Each player has their own key, with a monthly "
                         "budget the owner sets. Paste the key the owner gave you (it starts with sk-ant-), press "
                         "Test, then Save.\n\nThe key is stored only in this Gear Scout folder (mordecai_key.json) "
                         "and is never shown again. Disconnect deletes it.",
                 bg=C["panel"], fg=C["text"], font=F["body"], justify="left", wraplength=640).pack(anchor="w", padx=14)
        row = tk.Frame(b, bg=C["panel"]); row.pack(fill="x", padx=14, pady=(12, 4))
        self.key_var = tk.StringVar()
        self.key_entry = tk.Entry(row, textvariable=self.key_var, show="•", width=46, bg=C["inset"], fg=C["text"],
                                  insertbackground=C["text"], relief="flat", highlightthickness=1,
                                  highlightbackground=C["edge"], highlightcolor=C["edge_hi"], font=F["num"])
        self.key_entry.pack(side="left", ipady=3)
        self.key_entry.bind("<Return>", lambda e: self._save_key())
        self.ctx["button"](row, "Test", self._test_key, padx=(8, 3))
        self.ctx["button"](row, "Save", self._save_key)
        self.key_msg = tk.Label(b, bg=C["panel"], fg=C["dim"], font=F["small"], justify="left", anchor="w",
                                wraplength=640)
        self.key_msg.pack(anchor="w", padx=14, pady=(6, 14))

    def _key_text(self):
        return M.clean_key(self.key_var.get())

    def _test_key(self, then_save=False):
        key = self._key_text()
        if not M.looks_like_key(key):
            self.key_msg.config(text="That doesn't look like an Anthropic key. Keys start with sk-ant-.", fg=self.C["bad"])
            return
        self.key_msg.config(text="Testing the key (a tiny request)...", fg=self.C["dim"])
        settings = M.load_settings(self.app_dir)

        def work():
            ok, msg = M.test_key(key, settings)
            self.ui_q.put(lambda: done(ok, msg))

        def done(ok, msg):
            self.key_msg.config(text=msg, fg=self.C["good"] if ok else self.C["bad"])
            if ok and then_save:
                self._store(key)
        threading.Thread(target=work, daemon=True).start()

    def _save_key(self):
        self._test_key(then_save=True)

    def _store(self, key):
        try:
            M.save_key(key, self.app_dir)
            M.load_settings(self.app_dir, write_defaults=True)
        except Exception as e:
            self.key_msg.config(text=f"Couldn't save the key: {e}", fg=self.C["bad"])
            return
        self.key_var.set("")
        self.chat = None
        self._refresh_mode()
        self.note(f"Connected with key {M.mask_key(key)}.")

    def _disconnect(self):
        from tkinter import messagebox
        if self.busy:
            return
        if not messagebox.askyesno("Mordecai", "Disconnect Mordecai? This deletes the saved key from this PC. "
                                               "You'll need to paste it again to use Mordecai.", parent=self.root):
            return
        M.delete_key(self.app_dir)
        self.chat = None
        self._refresh_mode()
        self.key_msg.config(text="Disconnected. The key was deleted from this PC.", fg=self.C["dim"])

    # ================================================================ chat panel
    def _build_chat(self):
        tk, C, F = self.tk, self.C, self.F
        b = self.chat_box
        bar = tk.Frame(b, bg=C["panel"]); bar.pack(fill="x", padx=8, pady=(8, 0))
        btn = self.ctx["button"]
        btn(bar, "Paste guide", self._guide_dialog, padx=(0, 3))
        btn(bar, "Ask about last copied item", self._ask_item)
        btn(bar, "New conversation", self._new_conversation)
        dis = tk.Label(bar, text="Disconnect", bg=C["panel"], fg=C["dim"], font=F["small"], cursor="hand2")
        dis.pack(side="right", padx=(0, 4))
        self.model_lbl = tk.Label(bar, bg=C["panel"], fg=C["gold"], font=F["small"], cursor="hand2")
        self.model_lbl.pack(side="right", padx=(0, 14))
        self.model_lbl.bind("<Button-1>", self._model_menu)
        self._show_model()
        dis.bind("<Button-1>", lambda e: self._disconnect())
        dis.bind("<Enter>", lambda e: dis.config(fg=C["head"]))
        dis.bind("<Leave>", lambda e: dis.config(fg=C["dim"]))
        self.guide_lbl = tk.Label(b, bg=C["panel"], fg=C["dim"], font=F["small"], anchor="w")
        self.guide_lbl.pack(fill="x", padx=10, pady=(4, 0))

        tf = tk.Frame(b, bg=C["panel"]); tf.pack(fill="both", expand=True, padx=8, pady=(6, 6))
        self.T = T = self.ctx["text_widget"](tf, height=10, width=40, cursor="arrow")
        sb = tk.Scrollbar(tf, command=T.yview, bg=C["panel"], troughcolor=C["inset"], relief="flat", width=12)
        T.config(yscrollcommand=sb.set, state="disabled")
        sb.pack(side="right", fill="y")
        T.pack(side="left", fill="both", expand=True)
        bold = (F["body"][0], F["body"][1], "bold")
        T.tag_config("who_you", foreground=C["gold"], font=(F["body"][0], F["body"][1], "bold"), spacing1=8)
        T.tag_config("who_m", foreground=C["head"], font=(F["body"][0], F["body"][1], "bold"), spacing1=8)
        T.tag_config("you", foreground="#b8b0a0", lmargin1=12, lmargin2=12)
        T.tag_config("m", foreground=C["text"], lmargin1=12, lmargin2=12)
        T.tag_config("b", font=bold, foreground="#e8dcc2")
        T.tag_config("i", font=(F["body"][0], F["body"][1], "italic"))
        T.tag_config("code", font=F["num"], foreground=C["gold"])
        T.tag_config("h", font=F["head"], foreground=C["head"], spacing1=4)
        T.tag_config("li", lmargin1=16, lmargin2=30)
        T.tag_config("tool", foreground=C["dim"], font=(F["small"][0], F["small"][1], "italic"), lmargin1=12)
        T.tag_config("err", foreground=C["bad"], lmargin1=12, lmargin2=12)
        T.tag_config("note", foreground=C["dim"], font=F["small"], lmargin1=12, lmargin2=12)
        T.mark_set("livestart", "end-1c")
        T.mark_gravity("livestart", "left")

        row = tk.Frame(b, bg=C["panel"]); row.pack(fill="x", padx=8, pady=(0, 8))
        self.inp = tk.Text(row, height=3, wrap="word", bg=C["inset"], fg=C["text"], insertbackground=C["text"],
                           relief="flat", highlightthickness=1, highlightbackground=C["edge"],
                           highlightcolor=C["edge_hi"], font=F["body"], padx=8, pady=6, undo=True)
        self.inp.pack(side="left", fill="x", expand=True)
        self.inp.bind("<Return>", self._on_enter)
        self.inp.bind("<Shift-Return>", lambda e: (self.inp.insert("insert", "\n"), "break")[1])
        col = tk.Frame(row, bg=C["panel"]); col.pack(side="left", padx=(6, 0), fill="y")
        self.send_btn = btn(col, "Send", self._send_from_box, side="top", padx=0)
        self.stop_btn = btn(col, "Stop", self._stop, side="top", padx=0)
        self.stop_btn.pack_configure(pady=(4, 0))
        self.status = tk.Label(b, bg=C["panel"], fg=C["dim"], font=F["small"], anchor="w")
        self.status.pack(fill="x", padx=10, pady=(0, 8))

    def _refresh_mode(self):
        key = M.load_key(self.app_dir)
        if key:
            self.connect_box.pack_forget()
            self.chat_box.pack(fill="both", expand=True)
            if not self.T.get("1.0", "end").strip():
                self._replay()
        else:
            self.chat_box.pack_forget()
            self.connect_box.pack(fill="both", expand=True)
        self._update_status()

    # ================================================================ transcript rendering
    def _w(self, fn):
        T = self.T
        T.config(state="normal")
        try:
            fn(T)
        finally:
            T.config(state="disabled")
            T.see("end")

    def _render_inline(self, T, text, tags):
        pos = 0
        for m in INLINE.finditer(text):
            if m.start() > pos:
                T.insert("end", text[pos:m.start()], tags)
            s = m.group(0)
            if s.startswith("**"):
                T.insert("end", s[2:-2], tags + ("b",))
            elif s.startswith("`"):
                T.insert("end", s[1:-1], tags + ("code",))
            else:
                T.insert("end", s[1:-1], tags + ("i",))
            pos = m.end()
        T.insert("end", text[pos:], tags)

    def _render_line(self, T, line, base="m"):
        s = line.rstrip()
        if s.strip().startswith("```"):
            self.live["code"] = not self.live["code"]
            return
        if self.live["code"]:
            T.insert("end", s + "\n", (base, "code"))
            return
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            self._render_inline(T, m.group(2).strip("* "), (base, "h"))
            T.insert("end", "\n", (base,))
            return
        m = re.match(r"^(\s*)[-*•]\s+(.*)$", s)
        if m:
            T.insert("end", "•  ", (base, "li"))
            self._render_inline(T, m.group(2), (base, "li"))
            T.insert("end", "\n", (base, "li"))
            return
        m = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", s)
        if m:
            T.insert("end", f"{m.group(2)}.  ", (base, "li", "b"))
            self._render_inline(T, m.group(3), (base, "li"))
            T.insert("end", "\n", (base, "li"))
            return
        if re.match(r"^\s*([-*_]\s*){3,}$", s):
            T.insert("end", "—" * 12 + "\n", (base, "note"))
            return
        self._render_inline(T, s, (base,))
        T.insert("end", "\n", (base,))

    def _render_block(self, T, text, base="m"):
        self.live["code"] = False
        for line in text.split("\n"):
            self._render_line(T, line, base)

    def _replay(self):
        def go(T):
            T.delete("1.0", "end")
            if not self.session.transcript:
                for kind, text in WELCOME:
                    if kind == "h":
                        T.insert("end", text + "\n", ("h",))
                    elif kind == "li":
                        T.insert("end", "•  " + text + "\n", ("m", "li"))
                    else:
                        T.insert("end", text + "\n", ("m",))
            named = False
            for role, text in self.session.transcript:
                if role == "you":
                    T.insert("end", "You\n", ("who_you",))
                    T.insert("end", text + "\n", ("you",))
                    named = False
                elif role == "m":
                    if not named:
                        T.insert("end", "Mordecai\n", ("who_m",))
                        named = True
                    self._render_block(T, text)
                elif role == "tool":
                    T.insert("end", "· " + text + "\n", ("tool",))
                else:
                    T.insert("end", text + "\n", ("err" if role == "err" else "note",))
            T.mark_set("livestart", "end-1c")
        self._w(go)
        self._update_guide()

    def note(self, text, kind="note"):
        self.session.transcript.append((kind, text))
        self._w(lambda T: (T.insert("end", text + "\n", ("err" if kind == "err" else "note",)),
                           T.mark_set("livestart", "end-1c")))

    # ---------------- live streaming (called on the Tk thread via ui_q)
    def _text_start(self):
        lv = self.live
        lv["buf"], lv["in_text"] = "", True

        def go(T):
            if not lv["said_name"]:
                T.insert("end", "Mordecai\n", ("who_m",))
                lv["said_name"] = True
            T.mark_set("livestart", "end-1c")
        self._w(go)

    def _text_delta(self, s):
        lv = self.live
        lv["buf"] += s
        lv["all"] = lv.get("all", "") + s

        def go(T):
            T.delete("livestart", "end-1c")
            if "\n" in lv["buf"]:
                done, lv["buf"] = lv["buf"].rsplit("\n", 1)
                for line in done.split("\n"):
                    self._render_line(T, line)
                T.mark_set("livestart", "end-1c")
            T.insert("end", lv["buf"], ("m",))
        self._w(go)

    def _text_end(self):
        lv = self.live

        def go(T):
            T.delete("livestart", "end-1c")
            if lv["buf"]:
                self._render_line(T, lv["buf"])
            T.mark_set("livestart", "end-1c")
        self._w(go)
        lv["buf"], lv["in_text"] = "", False
        lv["all"] = lv.get("all", "") + "\n"

    def _tool_line(self, text):
        lv = self.live
        if lv.get("all", "").strip():
            self.session.transcript.append(("m", lv["all"].strip()))
            lv["all"] = ""
        self.session.transcript.append(("tool", text))
        self._w(lambda T: (T.insert("end", "· " + text + "\n", ("tool",)), T.mark_set("livestart", "end-1c")))

    def _on_tool(self, name, data):
        self._tool_line(TOOL_WORDS.get(name, name) + "...")

    def _on_server_tool(self, name, data):
        data = data or {}
        if name == "web_search":
            self._tool_line(f"searching the web: {data.get('query', '')}")
        elif name == "web_fetch":
            self._tool_line(f"reading {data.get('url', 'a page')}")
        else:
            self._tool_line(name + "...")

    # ================================================================ sending
    def _on_enter(self, e):
        self._send_from_box()
        return "break"

    def _send_from_box(self):
        text = self.inp.get("1.0", "end").strip()
        if not text or self.busy:
            return
        self.inp.delete("1.0", "end")
        self.send(text)

    def _ensure_chat(self):
        key = M.load_key(self.app_dir)
        if not key:
            self._refresh_mode()
            return None
        if self.chat is None or self.chat.key != key:
            self.chat = M.Chat(self.G, lambda: self.ctx["state"], key, self.app_dir,
                               settings=M.load_settings(self.app_dir), session=self.session, data=self.data)
        return self.chat

    def send(self, text, guide_text=None, shown=None, kind="chat"):
        chat = self._ensure_chat()
        if not chat or self.busy:
            return
        try:
            blocks = chat.user_blocks(text, guide_text)
        except Exception as e:
            self.note(f"Couldn't read that: {e}", "err")
            return
        if not blocks:
            return
        shown = shown or text
        _, item = M.find_item_text(text)
        if item:
            it = self.G.parse_item(item)
            q = M.find_item_text(text)[0] or "What do you think of this item for my build?"
            shown = f"{q}\n[item: {it['name'] if it else 'pasted item'}]"
        if not self.session.transcript:                 # first question: the welcome text goes
            self._w(lambda T: T.delete("1.0", "end"))
        self.session.transcript.append(("you", shown))
        self._w(lambda T: (T.insert("end", "You\n", ("who_you",)), T.insert("end", shown + "\n", ("you",)),
                           T.mark_set("livestart", "end-1c")))
        self.live.update(buf="", in_text=False, said_name=False, all="", code=False)
        self._set_busy(True)
        q = self.ui_q
        ui = {"text_start": lambda: q.put(self._text_start),
              "text": lambda s: q.put(lambda: self._text_delta(s)),
              "text_end": lambda: q.put(self._text_end),
              "tool": lambda n, d: q.put(lambda: self._on_tool(n, d)),
              "server_tool": lambda n, d: q.put(lambda: self._on_server_tool(n, d)),
              "note": lambda s: q.put(lambda: self.note(s)),
              "retry": lambda: q.put(self._retry_reset),
              "event": lambda k, p: q.put(lambda: self._on_event(k, p))}

        def work():
            try:
                res = chat.send(blocks, ui, kind=kind, text=text)
                err = None
            except M.MordecaiError as e:
                res, err = None, e.message
            except Exception as e:                       # keep the app alive
                res, err = None, f"Something went wrong: {type(e).__name__}: {e}"
            q.put(lambda: self._done(res, err))
        threading.Thread(target=work, daemon=True).start()

    def _done(self, res, err):
        lv = self.live
        if lv["in_text"]:
            self._text_end()
        if lv.get("all", "").strip():
            self.session.transcript.append(("m", lv["all"].strip()))
            lv["all"] = ""
        if res and res.get("model"):
            self.last_model = res["model"]
        if err:
            self.note(err, "err")
        elif res:
            stop = res.get("stop")
            if stop == "stopped":
                self.note("Stopped.")
            elif stop == "max_tokens":
                self.note("The answer was cut off (too long). Ask for a shorter answer, or ask it to continue.")
            elif stop == "refusal":
                self.note("Mordecai can't help with that one. Try asking another way.")
        self._set_busy(False)
        self._scroll_end()
        try:
            self.session.save()
        except OSError:
            pass
        self._update_status()

    def _set_busy(self, on):
        self.busy = on
        self.send_btn.config(fg=self.C["dim"] if on else self.C["gold"])
        self.stop_btn.config(fg=self.C["gold"] if on else self.C["dim"])
        if on:
            self.status.config(text="Mordecai is thinking...")

    def _stop(self):
        if self.busy and self.chat:
            self.chat.stop()

    def _show_model(self):
        m = M.load_settings(self.app_dir)["model"]
        label = next((l for i, l, _ in M.MODEL_CHOICES if i == m), M.model_name(m))
        self.model_lbl.config(text=f"Model: {label} \u25be")

    def _model_menu(self, event):
        tk = self.tk
        menu = tk.Menu(self.root, tearoff=0, bg=self.C["panel"], fg=self.C["text"],
                       activebackground=self.C["edge"], activeforeground=self.C["head"], font=self.F["small"])
        cur = M.load_settings(self.app_dir)["model"]
        for mid, label, note in M.MODEL_CHOICES:
            menu.add_command(label=("\u2713 " if mid == cur else "   ") + f"{label}  ({note})",
                             command=lambda mid=mid: self._set_model(mid))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _set_model(self, mid):
        if self.busy:
            return
        M.save_setting(self.app_dir, "model", mid)
        self._show_model()
        self._update_status()

    def _update_status(self):
        s = M.load_settings(self.app_dir)
        cost = self.session.cost
        cost_txt = "under $0.01" if 0 < cost < 0.01 else f"about ${cost:.2f}"
        n = sum(1 for r, _ in self.session.transcript if r == "you")
        key = M.load_key(self.app_dir)
        name = M.model_name(s["model"])
        if s["model"] == M.AUTO and self.last_model:
            name = f"Auto · last answer: {M.short_model_name(self.last_model)}"
        if not self.busy:
            self.status.config(text=f"{name}  ·  this conversation: {n} question"
                                    f"{'' if n == 1 else 's'}, {cost_txt}" + (f"  ·  key {M.mask_key(key)}" if key else ""))
        self.foot.config(text=self.data.label() + "  ·  Mordecai sends your chat, build and gear summary to "
                                                 "Anthropic with your key. Enter sends, Shift+Enter adds a line.")

    def _update_guide(self):
        t = self.session.guide_title()
        goal = self.session.goal
        parts = []
        if goal:
            parts.append(f"Build: {goal}")
        if t:
            parts.append(f"Guide: {t}")
        self.guide_lbl.config(text="   ·   ".join(parts) if parts else "No guide saved. Paste guide to have Mordecai follow one.")

    # ================================================================ buttons
    def _ask_item(self):
        it = self.ctx["get_last_item"]()
        if not it:
            self.note("Copy an item in game first (hover it and press Ctrl+C), then press this again.")
            return
        self.send("What do you think of this item for my build? One clear answer, then the reason.\n\n" + it["raw"],
                  kind="item")

    def ask_about(self, item_text, question):
        """From elsewhere in the app (e.g. "Ask Mordecai" on a unique): send the question with the item."""
        if not M.load_key(self.app_dir):
            self._refresh_mode()
            self.key_msg.config(text="Connect Mordecai first: paste your key, press Test, then Save.",
                                fg=self.C["mid"])
            return
        if self.busy:
            self.note("Mordecai is still answering. Ask again when it's done.")
            return
        self.send((question or "What do you think of this item for my build?").strip() + "\n\n" + (item_text or "").strip(),
                  kind="ask_about")

    def _new_conversation(self):
        if self.busy:
            return
        self.session.new_conversation()
        try:
            self.session.save()
        except OSError:
            pass
        self._replay()
        self._update_status()

    def _guide_dialog(self):
        tk, C, F = self.tk, self.C, self.F
        if self.busy:
            return
        top = tk.Toplevel(self.root)
        top.title("Mordecai: your build guide")
        top.configure(bg=C["bg"])
        top.attributes("-topmost", bool(self.root.attributes("-topmost")))   # match the main window
        top.transient(self.root)
        top.geometry("640x460")
        tk.Label(top, text="Paste the guide's text, or its web address (link). Mordecai keeps it as your active "
                           "guide and follows it until you change it.", bg=C["bg"], fg=C["text"], font=F["body"],
                 wraplength=600, justify="left").pack(anchor="w", padx=12, pady=(12, 6))
        box = tk.Text(top, wrap="word", bg=C["inset"], fg=C["text"], insertbackground=C["text"], relief="flat",
                      highlightthickness=1, highlightbackground=C["edge"], highlightcolor=C["edge_hi"],
                      font=F["body"], padx=8, pady=6)
        box.pack(fill="both", expand=True, padx=12)
        g = self.session.guide or {}
        if g.get("url") or g.get("text"):
            box.insert("1.0", g.get("url") or g.get("text"))
        row = tk.Frame(top, bg=C["bg"]); row.pack(fill="x", padx=12, pady=10)

        def save():
            text = box.get("1.0", "end").strip()
            top.destroy()
            if not text:
                return
            g = self.session.set_guide(text)
            self.session.save()
            self._update_guide()
            if g.get("url"):
                self.send(f"I'm following this build guide: {g['url']}\nRead it (web_fetch), tell me in two lines "
                          "what it wants, and give me my next step.",
                          shown=f"New guide: {g['url']}", kind="guide")
            else:
                note = " (cut to the first 60,000 characters)" if g.get("truncated") else ""
                self.send("I saved this as my active build guide" + note + ". Tell me in two lines what it wants, "
                          "and give me my next step.",
                          guide_text="My build guide (active guide):\n\n" + g["text"],
                          shown=f"New guide saved: {self.session.guide_title()}", kind="guide")

        def clear():
            top.destroy()
            self.session.set_guide("")
            self.session.save()
            self._update_guide()
            self.note("Guide cleared.")
        self.ctx["button"](row, "Save guide", save, padx=(0, 3))
        self.ctx["button"](row, "Clear guide", clear)
        self.ctx["button"](row, "Cancel", top.destroy, side="right", padx=0)
        box.focus_set()

    # ================================================================ new builds from Mordecai
    def _retry_reset(self):
        """Auto: the cheap model's attempt is dropped and the question goes to Sonnet."""
        if self.live["in_text"]:
            self._text_end()
        self.live.update(buf="", all="", said_name=False)

    def _on_event(self, kind, payload):
        if kind == "guide":
            self._update_guide()
            self.note(f"Guide saved: {payload.get('title') or self.session.guide_title()} (Paste guide shows it).")
        elif kind == "profile":
            self._profile_card(payload)
        elif kind == "trade":
            self._trade_card(payload)
        elif kind == "trade_item":
            self._item_link_card(payload)
        elif kind == "stage":
            what = payload.get("label") or payload.get("switch", "")
            self.note(f"Gear checks: {what} {'now count' if payload.get('on') else 'no longer count'}. "
                      f"Mordecai: {payload.get('reason', '')}")

    def _profile_card(self, prof):
        """"Use <title> in Gear Scout?" with Use it / Not now. Nothing is written or switched before Use it."""
        tk, C, F = self.tk, self.C, self.F
        import build_profiles as BP
        if self.live["in_text"]:
            self._text_end()
        if self.live.get("all", "").strip():           # keep the transcript in the order it was shown
            self.session.transcript.append(("m", self.live["all"].strip()))
            self.live["all"] = ""
        card = tk.Frame(self.T, bg=C["inset"], highlightthickness=1, highlightbackground=C["gold"], padx=12, pady=9)
        tk.Label(card, text=f"Use {prof['title']} in Gear Scout?", bg=C["inset"], fg=C["head"],
                 font=(F["body"][0], F["body"][1], "bold"), anchor="w").pack(fill="x")
        tk.Label(card, text="This switches your gear checks to it.", bg=C["inset"], fg=C["text"], font=F["body"],
                 anchor="w").pack(fill="x")
        tk.Label(card, text=BP.describe(prof), bg=C["inset"], fg=C["dim"], font=F["small"], anchor="w",
                 justify="left", wraplength=420).pack(fill="x", pady=(2, 6))
        row = tk.Frame(card, bg=C["inset"]); row.pack(fill="x")
        state = {"done": False}
        msg = tk.Label(card, text="", bg=C["inset"], fg=C["dim"], font=F["small"], anchor="w", justify="left",
                       wraplength=420)

        def finish(text):
            state["done"] = True
            for w in row.winfo_children():
                w.destroy()
            msg.config(text=text)
            msg.pack(fill="x", pady=(4, 0))
            self.session.transcript.append(("note", text))

        def use():
            if state["done"] or self.busy:
                return
            self.use_profile(prof, finish)

        def later():
            if not state["done"]:
                finish(f"Not now. Gear checks stay on {self.G.PROF['title']}. Ask Mordecai if you change your mind.")
        self.ctx["button"](row, "Use it", use, padx=(0, 6))
        self.ctx["button"](row, "Not now", later)
        self._w(lambda T: (T.window_create("end", window=card, padx=12, pady=4), T.insert("end", "\n"),
                           T.mark_set("livestart", "end-1c")))
        self.session.transcript.append(("note", f"Mordecai proposed a build for Gear Scout: {prof['title']}."))
        self.cards.append({"frame": card, "profile": prof, "use": use, "later": later})
        self._scroll_end()
        return card

    @staticmethod
    def trade_row_text(n, r):
        """'1. Doom Song (Recurve Bow) · +14.2% damage · +1.5% life/ES · 5 exalted (~5 ex)'."""
        sign = lambda v: f"{'+' if v > 0 else ''}{v:g}%"
        price = r.get("price") or "no price"
        if r.get("price_ex") is not None and not price.endswith(" exalted"):
            price += f" (~{r['price_ex']:g} ex)"
        name = r["name"] + (f" ({r['base']})" if r.get("base") and r["base"] != r["name"] else "")
        return (f"{n}. {name} · {sign(r['damage_pct'])} damage · {sign(r['defense_pct'])} life/ES · {price}")

    def _trade_card(self, res):
        """Trade results: one row per listing (click copies its name) and Open on trade site."""
        tk, C, F = self.tk, self.C, self.F
        import webbrowser
        if self.live["in_text"]:
            self._text_end()
        if self.live.get("all", "").strip():
            self.session.transcript.append(("m", self.live["all"].strip()))
            self.live["all"] = ""
        rows = res.get("results") or []
        pct = res.get("min_upgrade_pct") or 0
        slot = res.get("slot") or "that slot"
        if rows:
            title = f"Trade: {res.get('matching', len(rows))} of {res.get('checked', 0)} listings are a {pct:g}%+ upgrade ({slot})"
        else:
            title = f"Trade: no {pct:g}%+ upgrade in {res.get('checked', 0)} listings ({slot})"
        card = tk.Frame(self.T, bg=C["inset"], highlightthickness=1, highlightbackground=C["gold"], padx=12, pady=9)
        tk.Label(card, text=title, bg=C["inset"], fg=C["head"], font=(F["body"][0], F["body"][1], "bold"),
                 anchor="w").pack(fill="x")
        msg = tk.Label(card, text="", bg=C["inset"], fg=C["dim"], font=F["small"], anchor="w", justify="left")

        def copy(name):
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(name)
                msg.config(text=f"Copied: {name}")
            except Exception:
                pass
        labels = []
        for n, r in enumerate(rows, 1):
            good = r.get("verdict") == "UPGRADE" and not r.get("warnings")
            lb = tk.Label(card, text=self.trade_row_text(n, r), bg=C["inset"], fg=C["good"] if good else C["mid"],
                          font=F["small"], anchor="w", justify="left", cursor="hand2", wraplength=560)
            lb.pack(fill="x", pady=(2, 0))
            lb.bind("<Button-1>", lambda e, nm=r["name"]: copy(nm))
            labels.append(lb)
        tk.Label(card, text=("Click a row to copy its name. " if rows else "") +
                 "% = Gear Scout's estimate with the item swapped into your gear.", bg=C["inset"], fg=C["dim"],
                 font=F["small"], anchor="w", justify="left", wraplength=560).pack(fill="x", pady=(4, 6))
        row = tk.Frame(card, bg=C["inset"]); row.pack(fill="x")
        url = res.get("url")

        def open_site():
            opener = self.ctx.get("open_url") or webbrowser.open
            try:
                opener(url)
            except Exception:
                msg.config(text=f"Open this link: {url}")
        if url:
            self.ctx["button"](row, "Open on trade site", open_site, padx=(0, 6))
        top = res.get("top_link") or {}

        def open_top():
            opener = self.ctx.get("open_url") or webbrowser.open
            try:
                opener(top["url"])
            except Exception:
                msg.config(text=f"Open this link: {top['url']}")
        pick = res.get("item_link") or {}

        def open_pick():
            opener = self.ctx.get("open_url") or webbrowser.open
            try:
                opener(pick["url"])
            except Exception:
                msg.config(text=f"Open this link: {pick['url']}")
        if pick.get("url"):
            self.ctx["button"](row, f"Open {pick.get('name') or 'the pick'} only", open_pick, padx=(0, 6))
        if top.get("url"):
            self.ctx["button"](row, f"Open the best {len(top.get('best') or [])}", open_top, padx=(0, 6))
        msg.pack(fill="x", pady=(4, 0))
        self._w(lambda T: (T.window_create("end", window=card, padx=12, pady=4), T.insert("end", "\n"),
                           T.mark_set("livestart", "end-1c")))
        self.session.transcript.append(("note", title + (f": {url}" if url else "")))
        self.cards.append({"frame": card, "trade": res, "rows": labels, "open": open_site, "copy": copy,
                           "open_top": open_top, "open_pick": open_pick})
        self._scroll_end()
        return card

    def _item_link_card(self, il):
        """One button that opens the trade site on just the item Mordecai picked."""
        tk, C, F = self.tk, self.C, self.F
        import webbrowser
        if self.live["in_text"]:
            self._text_end()
        if self.live.get("all", "").strip():
            self.session.transcript.append(("m", self.live["all"].strip()))
            self.live["all"] = ""
        name = il.get("name") or "the pick"
        shows = il.get("shows")
        card = tk.Frame(self.T, bg=C["inset"], highlightthickness=1, highlightbackground=C["gold"], padx=12, pady=9)
        note = f"Trade link for {name}" + (" (only that listing)" if shows == 1 else
                                            f" ({shows} listings match it)" if shows else "")
        tk.Label(card, text=note, bg=C["inset"], fg=C["head"], font=(F["body"][0], F["body"][1], "bold"),
                 anchor="w").pack(fill="x")
        msg = tk.Label(card, text="", bg=C["inset"], fg=C["dim"], font=F["small"], anchor="w", justify="left")

        def open_it():
            opener = self.ctx.get("open_url") or webbrowser.open
            try:
                opener(il["url"])
            except Exception:
                msg.config(text=f"Open this link: {il['url']}")
        row = tk.Frame(card, bg=C["inset"]); row.pack(fill="x", pady=(6, 0))
        self.ctx["button"](row, f"Open {name} on trade site", open_it, padx=(0, 6))
        msg.pack(fill="x", pady=(4, 0))
        self._w(lambda T: (T.window_create("end", window=card, padx=12, pady=4), T.insert("end", "\n"),
                           T.mark_set("livestart", "end-1c")))
        self.session.transcript.append(("note", f"{note}: {il.get('url')}"))
        self.cards.append({"frame": card, "item_link": il, "open": open_it})
        self._scroll_end()
        return card

    def _scroll_end(self):
        """see("end") misjudges heights once a card sits in the text: scroll again after it is drawn."""
        if self.cards:
            self.root.after(60, lambda: self.T.yview_moveto(1.0))

    def use_profile(self, prof, finish=None, ask=None):
        """The player clicked Use it: ask about the gear save, write custom_builds/<id>.json, switch, restart."""
        from tkinter import messagebox
        old = self.G.PROF["title"]
        ask = ask or (lambda: messagebox.askyesnocancel(
            "Gear Scout", f"Switch to {prof['title']}?\n\nYes: set your {old} gear aside (recommended). It comes back "
            "when you switch back.\nNo: keep your current save (armor, jewelry and resistances).\n\n"
            "Gear Scout restarts after you switch.", parent=self.root))
        choice = ask()
        if choice is None:
            return None
        try:
            saved = M.adopt_profile(self.app_dir, prof)
        except Exception as e:
            self.note(f"Couldn't save that build ({e}).", "err")
            return None
        if finish:
            finish(f"Switching to {saved['title']}. Gear Scout restarts.")
        try:
            self.session.save()
        except OSError:
            pass
        switch = self.ctx.get("switch_build")
        if switch:
            switch(saved["id"], bool(choice))
        else:
            self.note("Saved. Pick it with Change build... (top right).")
        return saved

    # ================================================================ from the app
    def show(self):
        self._refresh_mode()
        try:
            if M.load_key(self.app_dir):
                self.inp.focus_set()
            else:
                self.key_entry.focus_set()
        except Exception:
            pass

    def item_copied(self, item):
        if item and M.load_key(self.app_dir) and not self.busy:
            self.status.config(text=f"Copied: {item['name']}. Press \"Ask about last copied item\", or paste it "
                                    "into your question.")
