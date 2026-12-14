"""Upgrade hunt: search the PoE2 trade site for one gear slot, score every listing against the gear saved in
Gear Scout, and print a short table of the best buys plus two links (the full search, and one showing only
the best few), plus a link that opens only the pick (--pick N for another listing). The same engine as Mordecai's trade search; printed compactly so a run costs few tokens.

    py -3 tools\\upgrade_hunt.py bow --budget 5 --level 45
    py -3 tools\\upgrade_hunt.py ring --budget 20 --min 5 --app "C:\\path\\to\\Gear Scout"

--app is the Gear Scout folder whose build, saved gear and code are used (default: the folder above tools\\).
Reads only; nothing is saved. Searches the official trade site (pathofexile.com) with its rate limits.
"""
import argparse
import os
import re
import sys

SLOTS = {"bow": "Bow", "weapon": "Weapon", "quiver": "Quiver", "offhand": "Off hand", "off hand": "Off hand",
         "helmet": "Helmet", "helm": "Helmet", "body": "Body Armour", "body armour": "Body Armour",
         "chest": "Body Armour", "gloves": "Gloves", "boots": "Boots", "belt": "Belt", "amulet": "Amulet",
         "ring": "Ring", "ring1": "Ring 1", "ring 1": "Ring 1", "ring2": "Ring 2", "ring 2": "Ring 2"}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find scored gear upgrades on the PoE2 trade site.")
    ap.add_argument("slot", help="bow, quiver, helmet, body, gloves, boots, belt, amulet, ring, weapon, offhand")
    ap.add_argument("--budget", type=float, default=None, help="max price in exalted orbs")
    ap.add_argument("--level", type=int, default=None, help="usable at this character level (default: current)")
    ap.add_argument("--min", type=float, default=0.0, dest="min_pct",
                    help="smallest upgrade %% (default 0: anything Gear Scout calls an UPGRADE)")
    ap.add_argument("--top", type=int, default=3, help="how many to show and put in the best-of link")
    ap.add_argument("--sort", choices=("upgrade", "value"), default="upgrade")
    ap.add_argument("--stat", action="append", default=[], metavar='"STAT MIN[-MAX]"',
                    help='exact item: every --stat is required, e.g. --stat "maximum life 80" '
                         '--stat "lightning res 20" --stat "charm slot 2"')
    ap.add_argument("--base", default=None, help="exact item: only this base, e.g. 'Plate Belt'")
    ap.add_argument("--pick", type=int, default=1,
                    help="make the only-this-item link for listing N instead of the first (1 = best)")
    ap.add_argument("--app", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    a = ap.parse_args(argv)

    slot = SLOTS.get(a.slot.strip().lower())
    if not slot:
        print(f"Unknown slot {a.slot!r}. Use one of: {', '.join(sorted(set(SLOTS)))}")
        return 2
    app = os.path.abspath(a.app)
    sys.path.insert(0, app)
    os.chdir(app)
    import craft
    import poe2_gear_scout as G
    import trade as TR

    st = G.load_state()
    G.set_char(((st.get("pob") or {}).get("stats")) or {})
    if slot in ("Bow", "Weapon"):
        slot = G.PROF["weapon"]
    elif slot in ("Quiver", "Off hand"):
        slot = G.PROF["offhand"]
    craft.init(G)
    res = TR.find_scored_upgrades(G, craft, st, slot, app, min_pct=a.min_pct, max_price_ex=a.budget,
                                  limit=max(a.top, 1), sort=a.sort, price_ex=craft.price, level=a.level,
                                  top_n=a.top, exact=[parse_stat(x) for x in a.stat] or None, base_type=a.base,
                                  pick_link=a.pick == 1)
    if res.get("error"):
        print("Error:", res["error"])
        for p in res.get("unmatched") or []:
            print(f"  {p['stat']!r} could mean: " + (" | ".join(p["close_matches"]) or "nothing found"))
        return 1
    lvl = res.get("for_level") or TR.player_level(st)
    print(f"{G.PROF['title']} | {res['slot']} vs {res['compared_with']} | league {res['league']}"
          + (f" | level {lvl} or lower" if lvl else "") + (f" | budget {a.budget:g} ex" if a.budget else ""))
    bar = f"{a.min_pct:g}%+ upgrades" if a.min_pct > 0 else "upgrades"
    if res.get("exact"):
        print("Exact search: " + "; ".join(
            f"{m['searched']} " + (f"{m.get('min', ''):g}" if "min" in m else "")
            + (f"-{m['max']:g}" if "max" in m else "+" if "min" in m else "") for m in res["exact"]))
        bar = "listed (every one has all of these stats)"
    src = res.get("from_cache") or f"1 search, {res['total_listed']} listed"
    print(f"Scored {res['checked']} listings ({src}); {res['matching']} are {bar}.")
    for i, r in enumerate(res["results"][:a.top], 1):
        ex = f"~{r['price_ex']:g} ex" if r.get("price_ex") is not None else "price ?"
        extra = f", {r['life_es_change']}" if r.get("life_es_change") else ""
        print(f"{i}. {r['name']} ({r['base']}) {r['upgrade_pct']:+g}% ({r['points']:+.0f} pts{extra}) | "
              f"{r['price']} ({ex}) | " + "; ".join(r["mods"]))
        if r.get("over_budget"):
            print(f"   ! over budget: {r['over_budget']}")
        for w in r.get("warnings") or []:
            print(f"   ! {w}")
    if not res["results"]:
        print(res.get("advice", "No upgrades found."))
    il = res.get("item_link")
    entries = res.get("_pick_entries") or []
    if a.pick != 1 and 1 <= a.pick <= len(entries):
        TR.load_limits(app)
        try:
            il = TR.item_link(res["_pick_query"], entries[a.pick - 1], res["league"])
        finally:
            TR.save_limits(app)
        if il:
            il["rank"] = a.pick
    if il:
        only = "only that listing" if il["shows"] == 1 else f"{il['shows']} listings match it"
        print(f"Pick #{il['rank']} {il['name']} link ({only}): {il['url']}")
    top = res.get("top_link")
    if top:
        print(f"Best {len(top['best'])} link (shows {top['shows']} listings): {top['url']}")
    print(f"Full search: {res['url']}")
    if res.get("note"):
        print("Note:", res["note"])
    return 0


def parse_stat(text):
    """'maximum life 80' -> {"stat": "maximum life", "min": 80}; 'lightning res 20-30' -> min 20, max 30;
    a number inside the words ('+# to Level of all Projectile Skills') stays part of the name."""
    m = re.match(r"^(.*?)\s+(-?\d+(?:\.\d+)?)(?:\s*-\s*(-?\d+(?:\.\d+)?))?\s*%?$", text.strip())
    if not m:
        return {"stat": text.strip()}
    out = {"stat": m.group(1).strip(), "min": float(m.group(2))}
    if m.group(3):
        out["max"] = float(m.group(3))
    return out


if __name__ == "__main__":
    sys.exit(main())
