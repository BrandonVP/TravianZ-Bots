"""The scoreboard: every bot next to every human player, once an hour, so that a gap shows on the day it
opens and not when somebody notices it in the game (strategy reset step 4, 2026-12-13).

On day 21 the bots had two or three villages and 600-900 troops each while holding 300,000-800,000 resources;
the best human had six villages. Nothing measured that. Now one bot per hour reads the game's rankings
(statistiken.php: population and villages, attack points, defence points) and puts them beside what the bots
report about themselves in their status files: troops, income, and how many hours of income sit in storage.

Files, next to the state folders:
  scoreboard.json            the latest board (also at /scoreboard on the status page)
  scoreboard-history.jsonl   one line per world day, the first board of that day

`gaps` in the board is the list to act on, worst first: villages and population behind the best human, hours of
income banked, an army smaller than one a hostile player has shown, a bot that stopped reporting.
"""
import json
import logging
import threading
import time

from bs4 import BeautifulSoup

from . import combat, guard
from .plan import DEFAULT_PLAN, SYSTEM_ACCOUNTS

log = logging.getLogger(__name__)

EVERY_S = 3600             # a new board at most this often
PAGE = 20                  # players per ranking page
MAX_PAGES = 5
NOT_PLAYERS = set(SYSTEM_ACCOUNTS) | {"Etruscans"} | set(DEFAULT_PLAN["raid"]["farm_accounts"])
STALE_S = 30 * 60          # a bot whose status file is older than this is "not reporting"
BANKED_HOURS = 6           # more hours of income than this in storage is a gap
VILLAGES_BEHIND = 2        # this many villages behind the best human is a gap
POP_SHARE = 0.6            # less than this share of the best human's population is a gap
_lock = threading.Lock()


def _int(text):
    digits = "".join(ch for ch in (text or "") if ch.isdigit())
    return int(digits) if digits else 0


def parse_ranking(html):
    """A ranking table of statistiken.php (players, attackers, defenders):
    [{"rank", "name", "uid", "alliance", "pop", "villages", "points"}]. Columns a table lacks are None."""
    soup = BeautifulSoup(html, "html.parser")
    out = []
    for row in soup.find_all("tr"):
        pla = row.find("td", class_="pla")
        if pla is None:
            continue
        link = pla.find("a")
        uid = None
        if link is not None and "uid=" in (link.get("href") or ""):
            uid = _int(link["href"].split("uid=")[1].split("&")[0])

        def cell(cls, number=True):
            td = row.find("td", class_=cls)
            if td is None:
                return None
            text = td.get_text(" ", strip=True)
            return _int(text) if number else text
        alliance = cell("al", False)
        out.append({"rank": cell("ra"), "name": pla.get_text(" ", strip=True), "uid": uid,
                    "alliance": None if alliance in (None, "", "-") else alliance,
                    "pop": cell("pop"), "villages": cell("vil"), "points": cell("po")})
    return out


def read_rankings(client):
    """{"players": [...], "attack": {name: points}, "defence": {name: points}} from the game (read-only)."""
    def pages(kind):
        rows = []
        for i in range(MAX_PAGES):
            got = parse_ranking(client.get(f"statistiken.php?id={kind}&rank={i * PAGE + 1}"))
            fresh = [r for r in got if r["name"] not in {x["name"] for x in rows}]
            rows += fresh
            if len(got) < PAGE or not fresh:
                break
        return rows
    return {"players": pages(1),
            "attack": {r["name"]: r["points"] or 0 for r in pages(31)},
            "defence": {r["name"]: r["points"] or 0 for r in pages(32)}}


def bot_numbers(status, now):
    """What a bot reports about itself (its status.json): troops, income, stock."""
    troops = {}
    income = stock = crop = 0
    for v in status.get("villages") or []:
        for u, n in guard.troops_by_id(status.get("tribe"), v.get("troops")).items():
            troops[u] = troops.get(u, 0) + n
        res = v.get("resources") or {}
        for k in ("wood", "clay", "iron"):
            income += max((res.get(k) or {}).get("prod", 0), 0)
            stock += (res.get(k) or {}).get("amount", 0)
        crop += (res.get("crop") or {}).get("prod", 0)
    inf, cav = combat.attack_power(troops)
    return {"troops": sum(troops.values()), "upkeep": combat.upkeep(troops), "attack": int(inf + cav),
            "defence": int(combat.defence_power(troops, 0.5) - combat.BASE_DEFENCE),
            "income": int(income), "crop_spare": int(crop), "stock": int(stock),
            "banked_hours": round(stock / income, 1) if income > 0 else None,
            "age_s": int(now - (status.get("updated") or 0))}


def build(rankings, bots, forces, day, now):
    """The board. `bots`: {account: status.json}; `forces`: {uid: {unit: n}}, the army each hostile player last
    showed (intel.Hostiles.forces)."""
    rows = []
    for p in rankings["players"]:
        if p["name"] in NOT_PLAYERS:
            continue
        row = {"name": p["name"], "uid": p["uid"], "alliance": p["alliance"], "villages": p["villages"] or 0,
               "pop": p["pop"] or 0, "attack_points": rankings["attack"].get(p["name"], 0),
               "defence_points": rankings["defence"].get(p["name"], 0), "bot": p["name"] in bots}
        if row["bot"]:
            row.update(bot_numbers(bots[p["name"]], now))
        else:
            force = forces.get(str(p["uid"])) or forces.get(p["uid"])
            if force:
                seen = {int(u): n for u, n in force.items()}
                inf, cav = combat.attack_power(seen)
                row["seen"] = {"troops": sum(seen.values()), "attack": int(inf + cav)}
        rows.append(row)
    rows.sort(key=lambda r: (-r["pop"], r["name"]))
    humans = [r for r in rows if not r["bot"]]
    mine = [r for r in rows if r["bot"]]
    best = max(humans, key=lambda r: (r["pop"], r["villages"]), default=None)
    most_villages = max(humans, key=lambda r: r["villages"], default=None)
    shown = [r for r in humans if r.get("seen")]
    threat = max(shown, key=lambda r: r["seen"]["attack"], default=None)
    gaps = []

    def gap(weight, bot, text):
        gaps.append({"weight": round(weight, 2), "bot": bot, "text": text})
    for r in mine:
        if r["age_s"] > STALE_S:
            gap(10, r["name"], f"has not reported for {r['age_s'] // 60} minutes")
        if most_villages and most_villages["villages"] - r["villages"] >= VILLAGES_BEHIND:
            gap(most_villages["villages"] - r["villages"], r["name"],
                f"{r['villages']} villages, {most_villages['name']} has {most_villages['villages']}")
        if best and best["pop"] and r["pop"] < POP_SHARE * best["pop"]:
            gap(2 * (1 - r["pop"] / best["pop"]), r["name"],
                f"population {r['pop']:,}, {best['name']} has {best['pop']:,}")
        if r["banked_hours"] is not None and r["banked_hours"] > BANKED_HOURS:
            gap(r["banked_hours"] / BANKED_HOURS, r["name"],
                f"holds {r['banked_hours']:.0f} hours of income in storage ({r['stock']:,})")
        # the strongest army shown by a player who is not in this bot's own alliance
        foe = max((h for h in shown if not r["alliance"] or h["alliance"] != r["alliance"]),
                  key=lambda h: h["seen"]["attack"], default=None)
        if foe and r["defence"] < foe["seen"]["attack"]:
            gap(1 + (1 - r["defence"] / foe["seen"]["attack"]), r["name"],
                f"defence {r['defence']:,} with every troop at home, {foe['name']} has shown "
                f"{foe['seen']['attack']:,} attack")
    gaps.sort(key=lambda g: -g["weight"])

    def total(group, key):
        return sum(r.get(key) or 0 for r in group)
    return {"day": day, "time": int(now), "rows": rows, "gaps": gaps,
            "best_human": best and {"name": best["name"], "villages": best["villages"], "pop": best["pop"]},
            "threat": threat and {"name": threat["name"], **threat["seen"]},
            "totals": {"bots": {"count": len(mine), "villages": total(mine, "villages"), "pop": total(mine, "pop"),
                                "troops": total(mine, "troops")},
                       "humans": {"count": len(humans), "villages": total(humans, "villages"),
                                  "pop": total(humans, "pop")}}}


def big_humans(root, floor, max_age_s=6 * 3600, now=None):
    """Names of the human players whose villages together have at least `floor` population, from the latest
    board (empty when there is none or it is old). These are the players the bots may raid and strike
    (Brandon 2026-12-13: more aggressive towards human players, but the small ones are left alone)."""
    try:
        board = json.loads((root / "scoreboard.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not board or (now or time.time()) - board.get("time", 0) > max_age_s:
        return set()
    return {r["name"] for r in board.get("rows", []) if not r.get("bot") and (r.get("pop") or 0) >= floor}


def history_line(board):
    return {"day": board["day"], "time": board["time"],
            "players": {r["name"]: [r["villages"], r["pop"], r["attack_points"], r["defence_points"]]
                        for r in board["rows"]},
            "bots": {r["name"]: {"troops": r["troops"], "attack": r["attack"], "defence": r["defence"],
                                 "banked_hours": r["banked_hours"], "income": r["income"]}
                     for r in board["rows"] if r["bot"]}}


def read_history(root):
    out = []
    try:
        for line in (root / "scoreboard-history.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
    except (OSError, ValueError):
        pass
    return out


def previous(root, day):
    """The history line of the last day before `day`, or None."""
    older = [h for h in read_history(root) if h.get("day") is not None and day is not None and h["day"] < day]
    return older[-1] if older else None


def maybe_refresh(client, root, state_dirs, forces, day, now=None):
    """Write a new board when the last one is older than EVERY_S. Called by every bot each round; one of them
    does the work. `state_dirs`: the bots' folders. Returns the board when one was written, else None."""
    now = now or time.time()
    path = root / "scoreboard.json"
    if not _lock.acquire(blocking=False):
        return None
    try:
        try:
            if now - path.stat().st_mtime < EVERY_S:
                return None
        except OSError:
            pass
        bots = {}
        for d in state_dirs:
            try:
                st = json.loads((d / "status.json").read_text(encoding="utf-8"))
                bots[st["account"]] = st
            except (OSError, ValueError, KeyError):
                continue
        board = build(read_rankings(client), bots, forces, day, now)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(board), encoding="utf-8")
        tmp.replace(path)
        hist = read_history(root)
        if day is not None and not any(h.get("day") == day for h in hist):
            with (root / "scoreboard-history.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(history_line(board)) + "\n")
            b = board["best_human"]
            log.info("scoreboard, day %s: best human %s; %d gaps", day,
                     f"{b['name']} ({b['villages']} villages, {b['pop']:,} population)" if b else "none",
                     len(board["gaps"]))
            for g in board["gaps"][:12]:
                log.info("scoreboard: %s: %s", g["bot"], g["text"])
        return board
    finally:
        _lock.release()
