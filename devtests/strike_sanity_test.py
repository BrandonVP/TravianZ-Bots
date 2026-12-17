"""A strike expects the army that hit us to be at home, and small players are left alone (2026-12-13), offline.

13 Dec: Phoenixmod raided AIBot with 778 Homoioi, 900 Spartan Riders and 496 archers. The North bots scouted his
village while that army was out, saw it empty, and sent 276 Princeps, then 207 Swordsmen + 169 Horsemen, then
325 Princeps + 500 Cataphracts into the army that had come home. All died.

python devtests/strike_sanity_test.py
"""
import pathlib, tempfile, time
from travbot import combat, plan as planmod
from travbot.army import Army
from travbot.intel import Hostiles

root = pathlib.Path(tempfile.mkdtemp())
now = time.time()
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

# --- combat.expected_defenders -------------------------------------------------------------------------
FORCE = {"71": 31, "72": 3, "73": 727, "75": 746, "76": 17, "77": 23, "271": 509}    # hostiles.json, 13 Dec
e = combat.expected_defenders({}, FORCE)
check("empty village + known army: the army is expected, without the rams", e == {71: 31, 72: 3, 73: 727, 75: 746, 76: 17, 271: 509}, e)
e = combat.expected_defenders({"73": 900, "75": 5, "21": 300}, FORCE)
check("more at home than he sent: the bigger number per kind, reinforcements kept", (e[73], e[75], e[21]) == (900, 746, 300), e)
check("nothing known: nothing expected", combat.expected_defenders({}, None) == {})
roman = {3: 276}
d = combat.defence_power(combat.expected_defenders({}, FORCE), 1.0)
check("AIRoman's 276 Princeps against it: 17,940 attack, defence over 150,000", sum(combat.attack_power(roman)) == 17940 and d > 150000, int(d))

# --- Army.strikes ---------------------------------------------------------------------------------------
class Client:
    user = "AIRoman"
    def __init__(self): self.sent = []
    def select_village(self, vid): pass
    def send_army(self, x, y, c, slots, **kw):
        self.sent.append({"xy": (x, y), "c": c, "slots": dict(slots), **kw})
        return {"ok": True, "travel": 600, "error": None}
    def send_message(self, *a): pass

def setup(name, force, scouted, attacker="Phoenixmod", uid=30):
    d = root / name / "state"      # hostiles.json lives next to the state folder: one world per case
    d.mkdir(parents=True)
    h = Hostiles(d, {"AIBot", "AIRoman"})
    h.observe({"alliance": {"id": 1, "name": "NORTH"},
               "members": [{"uid": 8, "name": "AIBot", "bot": True}, {"uid": 10, "name": "AIRoman", "bot": True}],
               "incoming": [{"moveid": 1, "from_owner": uid, "from_name": attacker, "from": 81602, "from_x": -2,
                             "from_y": -3, "to_owner": 8, "to": 1, "kind": "raid", "arrives": now + 600}]})
    if force:
        h.note_force(uid, force)
    c = Client()
    a = Army(c, 1, d, h, False)
    a.data["scouted"]["81602"] = {"time": now - 60, "def_troops": scouted, "info": ""}
    return c, a

def village(troops):
    return [{"id": 1, "name": "AIRoman's village",
             "state": {"troops": troops, "incoming": {"attacks": 0, "first_in": None},
                       "buildings": {39: {"name": "Rally Point", "level": 7}}, "queue": [], "fields": {},
                       "resources": {k: {"prod": 100} for k in ("wood", "clay", "iron", "crop")}}}]

plan = planmod.validate({})
check("the small-player floor is 500", plan["counter"]["min_player_pop"] == 500)
coords = {1: (9, 7)}
MAPV = {"81602": {"x": -2, "y": -3, "owner": "Phoenixmod"}, "82002": {"x": -1, "y": -4, "owner": "Phoenixmod"}}
POP = {81602: 1009, 82002: 414}
army_home = {3: 276, 7: 18, 4: 100}   # 100 scouts: a first scouting party (scout_first, 2026-12-17)

c, a = setup("a", FORCE, {})
acts = a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("scouts saw an empty village, his army is known: NO strike", c.sent == [] and acts == [], c.sent)
check("  and the log says why, and that a joint strike is proposed instead",
      "too strong" in a.data["log"][-2]["text"] and "proposed a joint strike" in a.data["log"][-1]["text"],
      [e["text"] for e in a.data["log"][-2:]])

c, a = setup("b", None, {})
a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("empty village, nothing known about his army: the strike goes (as before)", len(c.sent) == 1 and c.sent[0]["slots"].get(3, 0) >= 207, c.sent)

c, a = setup("c", {"71": 40}, {})
a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("a small raiding party is known: the strike goes", len(c.sent) == 1, c.sent)

c, a = setup("d", {"71": 40}, {}, attacker="Halvard", uid=22)
a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), {81602: 184},
          map_villages={"81602": {"x": -2, "y": -3, "owner": "Halvard"}})
check("a player of 184 population: left alone", c.sent == [], c.sent)

c, a = setup("e", {"71": 40}, {}, attacker="Stranger", uid=99)
a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), {}, map_villages={})
check("a player the map does not know: not protected by the floor", len(c.sent) == 1, c.sent)
# --- the day's strike limit holds back strikes only (2026-12-14) ---------------------------------------
# 14 Dec: three strikes on Phoenixmod the evening before meant no North bot scouted his villages or proposed a
# joint strike for a day, although he had just been named the alliance's main enemy.
def capped(name, force, scouted):
    c, a = setup(name, force, scouted)
    for bot in ("AIBot", "AIBrennus"):                  # two strikes today: the limit for a first attack
        a.hostiles.note_strike(30, bot, 82002, {3: 100}, now - 3600)   # his other village (a strike on this one
                                                                       # stops a joint strike on the old report, 2026-12-17)
    return c, a

c, a = capped("f", {"71": 40}, {})
a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("limit reached, weak village: no strike", c.sent == [], c.sent)

c, a = capped("g", {"71": 40}, {})
del a.data["scouted"]["81602"]
a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("limit reached, village not scouted: the scouts still go, and nothing else",
      len(c.sent) == 1 and c.sent[0].get("spy") == 1 and set(c.sent[0]["slots"]) == {4}, c.sent)

c, a = capped("h", FORCE, {})
a.strikes(village(dict(army_home)), coords, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("limit reached, village too strong: no strike, the joint strike is still proposed",
      c.sent == [] and "proposed a joint strike" in a.data["log"][-1]["text"], [e["text"] for e in a.data["log"][-2:]])
print("ALL OK" if ok else "SOME FAILED")
