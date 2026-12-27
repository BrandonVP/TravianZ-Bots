"""Stand or step aside (travbot/guard.py and Bot.guard / Bot.reinforce), offline: no game, no network.

python devtests/guard_test.py
"""
import logging, time
from types import SimpleNamespace

from travbot import guard, rules, plan as planmod, main as mainmod

logging.disable(logging.CRITICAL)
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

now = time.time()
PHOENIX = {"71": 31, "72": 3, "73": 727, "75": 746, "76": 17, "77": 23, "271": 509}   # hostiles.json, 13 Dec
AIBOT = {21: 300, 22: 301, 23: 12, 24: 178, 27: 27}                                    # home on 13 Dec, 20:32

def feed(*waves):
    return {"alliance": {"id": 1}, "members": [],
            "incoming": [{"moveid": i, "to": to, "to_owner": 8, "from": 81602, "from_owner": uid, "from_name": name,
                          "from_x": -2, "from_y": -3, "kind": "raid", "arrives": now + s}
                         for i, (to, uid, name, s) in enumerate(waves)]}

# --- pure parts ---------------------------------------------------------------------------------------
a = guard.assault(feed((77185, 30, "Phoenixmod", 500), (77185, 30, "Phoenixmod", 900), (77185, 30, "Phoenixmod", 9000),
                       (999, 30, "Phoenixmod", 100)), 77185, now)
check("assault: the waves within half an hour of the first, on this village only",
      a and round(a["first"] - now) == 500 and round(a["last"] - now) == 900 and a["attackers"] == {30: "Phoenixmod"}, a)
check("assault: none on a village nobody attacks", guard.assault(feed((999, 30, "P", 100)), 77185, now) is None)

attack, share, known = guard.estimate({30: "Phoenixmod"}, {30: PHOENIX}, {})
check("estimate: his known army is about 130,000 attack, a little over half on foot", known and 125000 < attack < 135000 and 0.55 < share < 0.75, (int(attack), round(share, 2)))
attack2, share2, known2 = guard.estimate({30: "Phoenixmod"}, {}, {"Phoenixmod": 1910})
check("estimate: army never seen -> a guess from the population", not known2 and attack2 == 1910 * 40 and share2 == 0.5, attack2)
check("estimate: nothing known at all -> 0", guard.estimate({99: "Stranger"}, {}, {})[0] == 0)

check("names -> ids by tribe", guard.troops_by_id(1, {"Hastatus": 250, "Aries": 30, "Funditor": 15, "unit 31": 7}) == {1: 250, 7: 30, 202: 15})
check("  the same name in another tribe", guard.troops_by_id(2, {"Ram": 30, "Settler": 1}) == {17: 30, 20: 1})
check("wall level", guard.wall_level({"40": {"name": "Palisade", "level": 12}, "19": {"name": "Warehouse", "level": 3}}) == 12)

def post(wref, tribe, xy, troops, attacked=False, wall=0, own=False):
    return {"wref": wref, "name": f"v{wref}", "tribe": tribe, "coords": xy, "troops": troops, "wall": wall,
            "attacked": attacked, "own": own}

aibot = post(77185, 3, (-8, 8), dict(AIBOT), attacked=True, wall=10, own=True)
north = [aibot, post(77586, 3, (-8, 7), {21: 153}),
         post(1, 1, (9, 7), {1: 250, 3: 276}), post(2, 1, (3, 13), {1: 250, 3: 325}),
         post(3, 3, (13, 4), {21: 479, 22: 275}), post(4, 2, (-14, 3), {11: 280, 13: 319}),
         post(5, 1, (60, 60), {1: 5000})]                        # too far away to count
h = guard.helpers(north, aibot, 45, rules.basic_defender)
check("helpers: half of the defenders above 30 from every bot village in range", h == {21: 61 + 224, 1: 220, 11: 125}, h)
res = guard.decide(aibot, north, attack, share, 45, rules.basic_defender)
check("13 Dec, raid 1: AIBot with every helper is far below 1.25 x the attack -> aside",
      res["stance"] == "aside" and res["defence"] < 0.6 * attack, res)
small, sshare, _ = guard.estimate({40: "Raider"}, {40: {"71": 150}}, {})
res = guard.decide(aibot, north, small, sshare, 45, rules.basic_defender)
check("150 Hoplites against the same village -> stand", res["stance"] == "stand", res)
res = guard.decide(aibot, north, 0, 0.5, 45, rules.basic_defender)
check("unknown attacker, no guess possible -> stand (as before)", res["stance"] == "stand", res)

check("marching: everything of the own tribe but chiefs and settlers",
      guard.marching(3, {21: 300, 22: 301, 23: 12, 24: 178, 27: 27, 29: 1, 30: 3, 222: 16, 1: 61}) == {1: 300, 2: 301, 3: 12, 4: 178, 7: 27})
offered = {11: {"cost": {"wood": 95, "clay": 75, "iron": 40, "crop": 40}, "max": 900},
           12: {"cost": {"wood": 150, "clay": 65, "iron": 90, "crop": 45}, "max": 600},
           13: {"cost": {"wood": 130, "clay": 120, "iron": 170, "crop": 70}, "max": 400}}
check("best defender for a Teuton: the Spearman, not the Clubman", guard.best_defender(2, offered) == 12)
check("  only the Clubman on offer -> the Clubman", guard.best_defender(2, {11: offered[11]}) == 11)
check("  nothing affordable -> None", guard.best_defender(2, {12: {**offered[12], "max": 0}}) is None)
check("trip: back 90 s after the last wave", guard.trip_ok(400, now, now + 700) and not guard.trip_ok(300, now, now + 700))
check("trip: not further than three hours one way", not guard.trip_ok(4 * 3600, now, now + 700))

# --- Bot.guard and Bot.reinforce ----------------------------------------------------------------------
class Hostiles:
    def __init__(self, forces): self._f = forces
    def forces(self): return self._f

class Raid:
    data = {"villages": {"81602": {"owner": "Phoenixmod", "pop": 1009, "alliance": 2},
                         "77185": {"owner": "AIBot", "pop": 800, "alliance": 1}}}
    def plan_raids(self, origin, cfg, me, ally_names, own_alliance, now):
        return [{"key": "a", "x": -8, "y": 9, "kind": "oasis", "action": "raid", "name": "oasis"},        # 1 tile: too near
                {"key": "s", "x": -9, "y": 9, "kind": "inactive", "action": "scout", "name": "unscouted"},
                {"key": "b", "x": -8, "y": 20, "kind": "oasis", "action": "raid", "name": "oasis"}]       # 12 tiles

class Client:
    user = "AIBot"
    def __init__(self): self.sent, self.trained, self.reinforced = [], [], []
    def select_village(self, vid): pass
    def train_page(self, slot):
        return {"form": True, "training": {}, "units": {21: {"cost": {"wood": 105, "clay": 125, "iron": 50, "crop": 35}, "max": 5000},
                                                       22: {"cost": {"wood": 140, "clay": 150, "iron": 185, "crop": 60}, "max": 400}}}
    def train(self, slot, unit, count): self.trained.append((unit, count))
    def send_army(self, x, y, c, slots, probe=False, **kw):
        travel = int(abs(y - 8) * 50)             # 50 s a tile
        if not probe:
            self.sent.append({"xy": (x, y), "c": c, "slots": dict(slots)})
        return {"ok": True, "travel": travel, "error": None}
    def send_reinforcement(self, x, y, *a):
        self.reinforced.append((x, y))
        return True

def village(vid, name, troops, attacks=0, crop_prod=5000):
    return {"id": vid, "name": name, "x": 0, "y": 0,
            "state": {"troops": dict(troops), "incoming": {"attacks": attacks, "first_in": 500 if attacks else None},
                      "buildings": {19: {"name": "Barracks", "level": 10}, 39: {"name": "Rally Point", "level": 6},
                                    40: {"name": "Palisade", "level": 10}},
                      "resources": {k: {"amount": 50000, "cap": 551000, "prod": crop_prod if k == "crop" else 8000}
                                    for k in ("wood", "clay", "iron", "crop")}, "queue": [], "fields": []}}

ALLIES = [{"account": "AIRoman", "tribe": 1, "villages": [
    {"id": 77603, "name": "AIRoman's village", "coords": [9, 7], "troops": {"Hastatus": 250, "Princeps": 276},
     "buildings": {}, "incoming": {"attacks": 0}}]}]

def bot(forces, wave_in=500, tmp=[0]):
    import pathlib, tempfile
    c = Client()
    b = SimpleNamespace(client=c, tribe=3, dry_run=False, allies=ALLIES, coords={77185: (-8, 8), 77586: (-8, 7)},
                        humans=SimpleNamespace(ally=feed((77185, 30, "Phoenixmod", wave_in), (77185, 30, "Phoenixmod", wave_in + 200)),
                                               targets=lambda me: [], note_reinforcement=lambda *a, **k: None),
                        hostiles=Hostiles(forces), raid=Raid(), stances={}, stepped_aside={}, vname="",
                        state_dir=pathlib.Path(tempfile.mkdtemp()))
    b._posts = lambda vs: mainmod.Bot._posts(b, vs)
    b._moved = lambda: mainmod.Bot._moved(b)
    b._moved_add = lambda e: mainmod.Bot._moved_add(b, e)
    b._step_aside = lambda *a: mainmod.Bot._step_aside(b, *a)
    return b, c

plan = planmod.validate({})
vs = [village(77185, "AIBot's village", AIBOT, attacks=2), village(77586, "AIBot's village 2", {21: 153})]

b, c = bot({30: PHOENIX})
acts = mainmod.Bot.guard(b, vs, plan)
check("guard: the capital steps aside", b.stances[77185]["stance"] == "aside", b.stances)
check("  the stock goes into Phalanxes, keeping 500 crop an hour", c.trained == [(21, 4500)], c.trained)
check("  all troops leave on a raid to the target 12 tiles away (the near one is back too early)",
      c.sent == [{"xy": (-8, 20), "c": 4, "slots": {1: 300, 2: 301, 3: 12, 4: 178, 7: 27}}], c.sent)
check("  two actions reported", [x["action"] for x in acts] == ["train", "send"], acts)
check("  not a second time for the same assault", mainmod.Bot.guard(b, vs, plan) == [] and len(c.sent) == 1)
c.reinforced.clear()
mainmod.Bot.reinforce(b, vs, plan)
check("reinforce: village 2 sends nothing into the fight", c.reinforced == [], c.reinforced)

b, c = bot({30: PHOENIX}, wave_in=3000)
mainmod.Bot.guard(b, vs, plan)
check("guard: 50 minutes before the first wave nothing leaves yet", c.sent == [] and b.stances[77185]["stance"] == "aside", c.sent)

b, c = bot({30: {"71": 150}})
acts = mainmod.Bot.guard(b, vs, plan)
check("guard: a small raid -> stand, nobody leaves", b.stances[77185]["stance"] == "stand" and c.sent == [] and acts == [], b.stances)
mainmod.Bot.reinforce(b, vs, plan)
check("reinforce: village 2 sends its defenders as before", c.reinforced == [(-8, 8)], c.reinforced)

b, c = bot({})
mainmod.Bot.guard(b, vs, plan)
check("guard: army never seen, 1,009 population known -> a guess of 40,360, the village stands with its helpers",
      b.stances[77185]["attack"] == 40360 and not b.stances[77185]["known"], b.stances)
print("ALL OK" if ok else "SOME FAILED")
