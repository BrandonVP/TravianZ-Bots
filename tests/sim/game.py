"""A small offline copy of the game for the bots' tests: villages, troops, movements, scouting and battles,
reports. No network and no database: the bots' own code (travbot) plays against it through FakeClient.

The scouting fight is the game's (GameEngine/Battle.php, 2026-12-17): attacking scouts score 35 each, defending
scouts 20, both raised by their Smithy / Armoury level as 35 + (35 + 300 * pop / 7) * (1.007 ** level - 1);
the defence is multiplied by the wall (and +10); only scouts defend; all attackers die when the defence is
the bigger, otherwise (defence / attack) ** 1.5 of them; defending scouts never die, and a village with no
scouts sees nothing.
A normal attack follows the game's main rule (attack against defence by the attack's infantry / cavalry mix,
wall, losses (smaller / bigger) ** M with the game's M factor) without upgrades, champions, morale, heroes'
items or artefacts: close enough to tell a won strike from a lost one, not to the last soldier.
"""
import copy
import itertools
import json
import math
import pathlib

from travbot.unitstats import STATS, CAVALRY

SCOUT_UNITS = frozenset([4, 14, 23, 44, 52, 64, 74, 82])
WALL_FACTORS = {1: 1.030, 2: 1.020, 3: 1.025, 6: 1.015, 7: 1.030, 8: 1.028, 9: 1.022}
FIXTURES = pathlib.Path(__file__).resolve().parent.parent / "fixtures"


def tribe_of(uid):
    return (uid - 1) // 10 + 1 if uid <= 100 else None


def slot_of(uid):
    return (uid - 1) % 10 + 1


def upgraded(base, level, pop):
    return base + (base + 300 * pop / 7) * (1.007 ** level - 1) if level else base


def m_factor(involved):
    if involved < 1000:
        return 1.5
    return min(1.5, max(1.2578, 2 * round(1.8592 - involved ** 0.015, 4)))


def scout_fight(n, att_level, defenders, def_level, wall, tribe):
    """(scouts that die, whether the village noticed) when `n` scouts with Smithy level `att_level` meet the
    village's troops `defenders` ({uid: n}; its own scouts upgraded to `def_level`)."""
    pop = 2
    ap = n * upgraded(35, att_level, pop)
    dp, seen = 0.0, False
    for u, k in defenders.items():
        if u in SCOUT_UNITS and k > 0:
            dp += k * upgraded(20, def_level, STATS.get(u, {}).get("pop", 2))
            seen = True
    if not seen:
        return 0, False
    if wall:
        dp = dp * round(WALL_FACTORS.get(tribe, 1.025) ** wall, 3) + 10
    loss = 1.0 if dp > ap else (dp / ap) ** 1.5
    return min(n, int(round(n * loss))), True


def fight(attackers, defenders, wall, tribe):
    """A normal attack: (attackers' dead {uid: n}, defenders' dead {uid: n}, attacker won)."""
    inf = sum(STATS[u]["atk"] * k for u, k in attackers.items() if u in STATS and u not in CAVALRY)
    cav = sum(STATS[u]["atk"] * k for u, k in attackers.items() if u in STATS and u in CAVALRY)
    ap = inf + cav
    share = inf / ap if ap else 0.5
    dp = sum(k * (STATS[u]["di"] * share + STATS[u]["dc"] * (1 - share)) for u, k in defenders.items() if u in STATS)
    mult = round(WALL_FACTORS.get(tribe, 1.025) ** wall, 3) if wall else 1.0
    dp = dp * mult if dp else 10 * mult * wall
    m = m_factor(sum(attackers.values()) + sum(defenders.values()))
    if ap > dp:
        a_loss, d_loss, won = (dp / ap) ** m if ap else 1.0, 1.0, True
    else:
        a_loss, d_loss, won = 1.0, (ap / dp) ** m if dp else 0.0, False
    dead = lambda troops, f: {u: min(k, int(round(k * f))) for u, k in troops.items() if int(round(k * f))}
    return dead(attackers, a_loss), dead(defenders, d_loss), won


class Clock:
    def __init__(self, now):
        self.now = float(now)


class World:
    """Players, villages and movements of a test world (a fixture file from tests/tools/make_fixture.py)."""

    def __init__(self, fixture="world-2026-12-17.json"):
        data = json.loads((FIXTURES / fixture).read_text(encoding="utf-8")) if isinstance(fixture, str) else fixture
        self.fixture = data
        self.clock = Clock(data["snapshot"])
        self.speed = data.get("speed", 1)
        self.players = {int(k): dict(v) for k, v in data["players"].items()}
        self.villages = {}
        for w, v in data["villages"].items():
            v = copy.deepcopy(v)
            v["troops"] = {int(u): n for u, n in v["troops"].items()}
            v["reinforcements"] = {int(u): n for u, n in v["reinforcements"].items()}
            self.villages[int(w)] = v
        self.by_xy = {(v["x"], v["y"]): w for w, v in self.villages.items()}
        self.moves = []
        self.reports = {}          # player name -> [report]
        self.events = []           # everything that happened, for the summaries and the tests' checks
        self._ids = itertools.count(1)

    # --- lookups -------------------------------------------------------------------------------------------
    def uid(self, name):
        return next(u for u, p in self.players.items() if p["name"] == name)

    def villages_of(self, name):
        uid = self.uid(name)
        return {w: v for w, v in self.villages.items() if v["owner"] == uid}

    def tribe(self, name):
        return self.players[self.uid(name)]["tribe"]

    def travel(self, frm, to, troops):
        a, b = self.villages[frm], self.villages[to]
        d = math.hypot(a["x"] - b["x"], a["y"] - b["y"])
        slowest = min(STATS[u]["speed"] for u, n in troops.items() if n > 0)
        return max(1, int(d / slowest * 3600 / self.speed))

    # --- orders --------------------------------------------------------------------------------------------
    def send(self, name, frm, to, troops, scout=False):
        """Send `troops` ({uid: n}) from village `frm` of player `name` to village `to`; returns (travel s, error)."""
        v = self.villages.get(frm)
        if v is None or self.players[v["owner"]]["name"] != name:
            return None, "not your village"
        if to not in self.villages:
            return None, "no village there"
        if any(v["troops"].get(u, 0) < n for u, n in troops.items()):
            return None, "not enough troops"
        troops = {u: n for u, n in troops.items() if n > 0}
        if not troops:
            return None, "no troops"
        for u, n in troops.items():
            v["troops"][u] -= n
        t = self.travel(frm, to, troops)
        self.moves.append({"id": next(self._ids), "kind": "scout" if scout else "attack", "by": name, "from": frm,
                           "to": to, "troops": troops, "land": self.clock.now + t, "back": None})
        target = self.players[self.villages[to]["owner"]]["name"]
        self.events.append({"time": self.clock.now, "what": "sent", "kind": "scout" if scout else "attack",
                            "by": name, "from": frm, "to": to, "target": target, "troops": dict(troops)})
        return t, None

    def away(self, wref, seconds, units=None):
        """The village's troops (or only `units`) are out raiding and come home after `seconds`."""
        v = self.villages[wref]
        out = {u: n for u, n in v["troops"].items() if n > 0 and (units is None or u in units)}
        for u in out:
            v["troops"][u] = 0
        self.moves.append({"id": next(self._ids), "kind": "attack", "by": self.players[v["owner"]]["name"],
                           "from": wref, "to": wref, "troops": out, "land": self.clock.now,
                           "back": self.clock.now + seconds})

    # --- time ----------------------------------------------------------------------------------------------
    def advance(self, seconds):
        """Let `seconds` of game time pass: movements land and come home in order."""
        end = self.clock.now + seconds
        while True:
            due = [m for m in self.moves if (m["back"] or m["land"]) <= end]
            if not due:
                break
            m = min(due, key=lambda m: m["back"] or m["land"])
            self.clock.now = max(self.clock.now, m["back"] or m["land"])
            if m["back"]:
                home = self.villages[m["from"]]
                for u, n in m["troops"].items():
                    home["troops"][u] = home["troops"].get(u, 0) + n
                self.moves.remove(m)
            else:
                self._land(m)
        self.clock.now = end

    def _land(self, m):
        v = self.villages[m["to"]]
        owner = self.players[v["owner"]]
        att = self.players[self.uid(m["by"])]
        defenders = {u: v["troops"].get(u, 0) + v["reinforcements"].get(u, 0)
                     for u in set(v["troops"]) | set(v["reinforcements"])}
        sent = dict(m["troops"])
        frm = self.villages[m["from"]]
        if m["kind"] == "scout":
            n = sum(sent.values())
            dead_n, noticed = scout_fight(n, att.get("smithy_scout", 0), defenders, owner.get("armoury_scout", 0),
                                          v["wall"], owner["tribe"])
            dead = {u: dead_n for u in sent} if len(sent) == 1 else {}
            seen = None if dead_n >= n else {u: k for u, k in defenders.items() if k > 0}
            topic = f"{frm['name']} scouts {v['name']}"
            detail = {"target": m["to"], "sent": sent, "dead": dead, "def_troops": seen, "def_dead": 0,
                      "loot": 0, "carry": 0, "defenders": None if seen is None else sum(seen.values()),
                      "attacker_uid": self.uid(m["by"]), "attacker_wref": m["from"],
                      "info": "" if seen is None else "resources"}
            self.events.append({"time": self.clock.now, "what": "scouted", "by": m["by"], "to": m["to"],
                                "target": owner["name"], "sent": n, "dead": dead_n, "noticed": noticed,
                                "through": seen is not None})
        else:
            a_dead, d_dead, won = fight(sent, defenders, v["wall"], owner["tribe"])
            for u, k in d_dead.items():   # the village's own troops fall first, then reinforcements
                own = min(k, v["troops"].get(u, 0))
                v["troops"][u] = v["troops"].get(u, 0) - own
                if k - own:
                    v["reinforcements"][u] = v["reinforcements"].get(u, 0) - (k - own)
            dead = a_dead
            topic = f"{frm['name']} attacks {v['name']}"
            detail = {"target": m["to"], "sent": sent, "dead": dead, "def_troops": defenders if won else None,
                      "def_dead": sum(d_dead.values()), "loot": 0, "carry": 0,
                      "defenders": sum(defenders.values()) if won else None,
                      "attacker_uid": self.uid(m["by"]), "attacker_wref": m["from"], "info": ""}
            self.events.append({"time": self.clock.now, "what": "battle", "by": m["by"], "to": m["to"],
                                "target": owner["name"], "sent": sum(sent.values()), "dead": sum(dead.values()),
                                "def_dead": sum(d_dead.values()), "won": won,
                                "attack": sum(STATS[u]["atk"] * k for u, k in sent.items() if u in STATS)})
        self.reports.setdefault(m["by"], []).append({"id": next(self._ids), "topic": topic, "detail": detail})
        survivors = {u: k - dead.get(u, 0) for u, k in sent.items() if k - dead.get(u, 0) > 0}
        if survivors:
            m["troops"], m["back"] = survivors, self.clock.now + self.travel(m["to"], m["from"], survivors)
        else:
            self.moves.remove(m)


class FakeClient:
    """The part of travbot.client.GameClient the army code uses, played against a World."""

    def __init__(self, world, user):
        self.world, self.user = world, user
        self.tribe = world.tribe(user)
        self.current = next(iter(world.villages_of(user)))
        self.letters = []

    def select_village(self, vid):
        if vid is not None:
            self.current = vid

    def village(self):
        return {"troops": dict(self.world.villages[self.current]["troops"])}

    def send_army(self, x, y, c, slots, champion=False, ctar1=None, spy=None, probe=False, champ_id=None):
        to = self.world.by_xy.get((x, y))
        troops = {(self.tribe - 1) * 10 + s: n for s, n in slots.items() if n}
        if to is None:
            return {"ok": False, "travel": None, "error": "no village there"}
        if probe:
            return {"ok": True, "travel": self.world.travel(self.current, to, troops), "error": None}
        t, err = self.world.send(self.user, self.current, to, troops, scout=bool(spy))
        return {"ok": err is None, "travel": t, "error": err}

    def reports(self):
        return [{"id": r["id"], "topic": r["topic"]} for r in self.world.reports.get(self.user, [])]

    def report_detail(self, rid):
        return next((copy.deepcopy(r["detail"]) for r in self.world.reports.get(self.user, [])
                     if r["id"] == rid), None)

    def send_message(self, to, subject, text):
        self.letters.append((to, subject, text))
