"""Joint strikes (travbot/ops.py, Army.joint, timed waves), offline: no game, no network.

python devtests/joint_strike_test.py
"""
import logging, pathlib, tempfile, time

from travbot import combat, ops, plan as planmod, army as armymod
from travbot.army import Army
from travbot.intel import Hostiles

logging.disable(logging.CRITICAL)
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

now = time.time()
PHOENIX = {71: 31, 72: 3, 73: 727, 75: 746, 76: 17, 271: 509}     # the army he showed on 13 Dec, without rams
d0 = combat.defence_power(PHOENIX, 0.7)

# --- the calculator ------------------------------------------------------------------------------------
check("value: 100 Princeps cost 60,500", ops.value({3: 100}) == 60500)
big = {3: 3000, 5: 800}       # 287,000 attack
res = ops.simulate([big], PHOENIX)
check("one army of 287,000 attack beats it alone", res["won"] and res["used"] == 1 and res["our_loss"] < ops.value(big), res)
w = {3: 1000, 5: 300}         # 99,500 attack each: no single one wins
res1 = ops.simulate([w], PHOENIX)
check("one wave of 99,500 loses everything and kills about half", not res1["won"] and res1["our_loss"] == ops.value(w)
      and 0.35 * ops.value(PHOENIX) < res1["their_loss"] < 0.65 * ops.value(PHOENIX), res1)
res2 = ops.simulate([w, w], PHOENIX)
check("two such waves seconds apart: the second wins", res2["won"] and res2["used"] == 2 and res2["our_loss"] < 2 * ops.value(w), res2)
res3 = ops.simulate([w, w, w], PHOENIX)
check("  a third is not needed", res3["used"] == 2 and res3["our_loss"] == res2["our_loss"])
check("with the 1.5 margin two waves are not enough", not ops.simulate([w, w], PHOENIX, 1.5)["won"])
res4 = ops.simulate([w] * 4, PHOENIX, 1.5)
check("  four are, at a price", res4["won"] and res4["used"] in (3, 4), res4)
check("no defenders at all: the first wave wins without loss worth naming", ops.simulate([w], {})["won"])

small, strong = {3: 400}, {3: 1500, 5: 600}
P = [{"bot": "A", "force": small}, {"bot": "B", "force": strong}, {"bot": "C", "force": w}]
order, res = ops.best_order(P, PHOENIX)
alt = ops.simulate([strong, w, small], PHOENIX)
check("order: the one that costs least is taken, and only the waves it needs",
      order and res["won"] and res["our_loss"] <= alt["our_loss"] and len(order) == res["used"], ([p["bot"] for p in order], res, alt))
order, res = ops.best_order([{"bot": "A", "force": small}], PHOENIX)
check("400 Princeps alone: no order", order is None and not res["won"], res)

# --- the shared file -----------------------------------------------------------------------------------
root = pathlib.Path(tempfile.mkdtemp())
o = ops.Ops(root)
op = o.propose(1, 30, "Phoenixmod", 81602, -2, -3, PHOENIX, "AIRoman", now)
check("propose: a gathering operation", op and op["state"] == "gathering" and op["id"] == 1)
check("  not a second one for the same village", o.propose(1, 30, "Phoenixmod", 81602, -2, -3, PHOENIX, "AILucius", now + 60) is None)
check("  another alliance has its own", o.propose(2, 30, "Phoenixmod", 81602, -2, -3, PHOENIX, "AIMarius", now) is not None)
def pl(vid, force, travel):
    return {"vid": vid, "vname": f"v{vid}", "force": force, "slots": {combat.slot_of(u): n for u, n in force.items()}, "travel": travel}
o.pledge(1, "AIRoman", pl(1, w, 1800), now)
o.pledge(1, "AILucius", pl(2, w, 2400), now + 60)
check("held: a pledged village keeps its army at home", o.held(1, "AIRoman", now + 100) == {1: 1} and o.held(1, "AIBot", now + 100) == {})
check("decide before the gathering time is over: still gathering", o.decide(1, 1.0, now + 300)["state"] == "gathering")
go = o.decide(1, 1.0, now + ops.GATHER_S + 10)
t0 = now + ops.GATHER_S + 10
check("decide after it: go, two waves", go["state"] == "go" and len(go["waves"]) == 2, go.get("last_try"))
check("  landing = the longest march + the buffer; waves %d s apart; each leaves at landing minus its march" % ops.WAVE_GAP_S,
      abs(go["land"] - (t0 + 2400 + ops.GO_BUFFER_S)) < 1 and go["waves"][1]["land"] - go["waves"][0]["land"] == ops.WAVE_GAP_S
      and all(abs(wv["depart"] - (wv["land"] - wv["travel"])) < 1e-6 for wv in go["waves"])
      and min(wv["depart"] for wv in go["waves"]) >= t0 + ops.GO_BUFFER_S - 1)
check("  held until the wave has left", o.held(1, "AIRoman", t0 + 60) == {1: 1} and o.held(1, "AIRoman", go["land"] + 5) == {})
check("  a pledge after go changes nothing", o.pledge(1, "AIBot", pl(3, w, 600), t0 + 5) is False)
check("open: one operation for alliance 1, state go", [x["state"] for x in o.open(1, t0 + 60)] == ["go"])
check("ten minutes after landing: done, nothing open", o.open(1, go["land"] + 700) == [])
check("  and the village is left alone for the cooldown", o.propose(1, 30, "Phoenixmod", 81602, -2, -3, PHOENIX, "AIRoman", go["land"] + 3600) is None
      and o.propose(1, 30, "Phoenixmod", 81602, -2, -3, PHOENIX, "AIRoman", go["land"] + 700 + ops.COOLDOWN_S + 10) is not None)

root2 = pathlib.Path(tempfile.mkdtemp())
o2 = ops.Ops(root2)
o2.propose(1, 30, "Phoenixmod", 81602, -2, -3, PHOENIX, "AIRoman", now)
o2.pledge(1, "AIRoman", pl(1, small, 1800), now)
st = o2.decide(1, 1.0, now + ops.GATHER_S + 10)
check("too little pledged: no go, the try is recorded", st["state"] == "gathering" and st["last_try"]["won"] is False, st["last_try"])
o2.pledge(1, "AILucius", pl(2, w, 2400), now)   # an old pledge
st = o2.decide(1, 1.0, now + ops.GATHER_S + ops.PLEDGE_MAX_AGE_S + 100)
check("pledges not renewed for half an hour do not count", st["state"] == "gathering" and st["last_try"]["pledges"] == 0, st["last_try"])
check("a gathering that never went is called off after three hours", o2.open(1, now + ops.OP_MAX_AGE_S + 10) == []
      and o2.all()[0]["state"] == "off")

# --- two bots, end to end ------------------------------------------------------------------------------
class Client:
    def __init__(self, user, troops, travel): self.user, self.troops, self.travel, self.sent, self.probes = user, troops, travel, [], 0
    def select_village(self, vid): pass
    def village(self): return {"troops": dict(self.troops)}
    def send_army(self, x, y, c, slots, probe=False, **kw):
        if probe:
            self.probes += 1
            return {"ok": True, "travel": self.travel, "error": None}
        self.sent.append({"xy": (x, y), "c": c, "slots": dict(slots)})
        return {"ok": True, "travel": self.travel, "error": None}
    def send_message(self, *a): pass

world = pathlib.Path(tempfile.mkdtemp())
FEED = {"alliance": {"id": 1, "name": "NORTH"},
        "members": [{"uid": 10, "name": "AIRoman", "bot": True}, {"uid": 11, "name": "AILucius", "bot": True}],
        "incoming": [{"moveid": 1, "from_owner": 30, "from_name": "Phoenixmod", "from": 81602, "from_x": -2, "from_y": -3,
                      "to_owner": 10, "to": 1, "kind": "raid", "arrives": now + 600}]}
def bot(name, folder, troops, travel):
    d = world / folder
    d.mkdir()
    h = Hostiles(d, {"AIRoman", "AILucius"})
    h.observe(FEED)
    h.note_force(30, {str(u): n for u, n in PHOENIX.items()})
    c = Client(name, troops, travel)
    a = Army(c, 1, d, h, False)
    a.data["scouted"]["81602"] = {"time": now - 60, "def_troops": {}, "info": ""}
    return c, a
def village(vid, name, troops):
    return [{"id": vid, "name": name, "state": {"troops": troops, "incoming": {"attacks": 0, "first_in": None},
             "buildings": {39: {"name": "Rally Point", "level": 7}}, "queue": [], "fields": {},
             "resources": {k: {"prod": 100} for k in ("wood", "clay", "iron", "crop")}}}]
plan = planmod.validate({})
plan["counter"]["margin"] = 1.0     # the test's armies are sized for the plain numbers
MAPV = {"81602": {"x": -2, "y": -3, "owner": "Phoenixmod"}}
POP = {81602: 1009}
home = {3: 1000, 5: 300, 7: 40, 4: 12}
cr, ar = bot("AIRoman", "state-roman", dict(home), 1800)
cl, al = bot("AILucius", "state-lucius", dict(home), 2400)
vr, vl = village(1, "AIRoman's village", dict(home)), village(2, "AILucius's village", dict(home))
ar.strikes(vr, {1: (9, 7)}, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("AIRoman alone is too weak: no strike, a joint strike is proposed",
      cr.sent == [] and [x["state"] for x in ar.ops.open("1")] == ["gathering"], [e["text"] for e in ar.data["log"]])
ar.joint(vr, {1: (9, 7)}, plan, "AIRoman")
al.joint(vl, {2: (3, 13)}, plan, "AILucius")
op = ar.ops.open("1")[0]
check("both bots pledge their army with rams and the march the game gives",
      set(op["pledges"]) == {"AIRoman", "AILucius"} and op["pledges"]["AILucius"]["travel"] == 2400
      and op["pledges"]["AIRoman"]["slots"] == {"3": 1000, "5": 300, "7": 40}, op["pledges"])
ar.data["skip"] = {}
ar.strikes(vr, {1: (9, 7)}, plan, "AIRoman", set(), POP, map_villages=MAPV)
check("while pledged, AIRoman starts no strike of its own", cr.sent == [])
real_time = time.time
armymod.time.time = ops.time.time = lambda: real_time() + ops.GATHER_S + 30     # the gathering time is over
try:
    ar.joint(vr, {1: (9, 7)}, plan, "AIRoman")
    al.joint(vl, {2: (3, 13)}, plan, "AILucius")
    op = ar.ops.open("1")[0]
    check("after the gathering time: go, and each bot has scheduled its own wave, to the second",
          op["state"] == "go" and len(ar.data["schedule"]) == 1 and len(al.data["schedule"]) == 1
          and ar.data["schedule"][0]["exact"] and ar.data["schedule"][0]["depart"] == next(w["depart"] for w in op["waves"] if w["bot"] == "AIRoman"),
          (op["state"], ar.data["schedule"], op.get("last_try")))
    ar.joint(vr, {1: (9, 7)}, plan, "AIRoman")
    check("  not scheduled twice", len(ar.data["schedule"]) == 1)
    lands = sorted(e["depart"] + (1800 if e["bot"] == "AIRoman" else 2400) for e in ar.data["schedule"] + al.data["schedule"])
    check("  the two waves land %d seconds apart" % ops.WAVE_GAP_S, abs(lands[1] - lands[0] - ops.WAVE_GAP_S) < 1e-6, lands)
    check("nothing leaves before its time", ar.run_schedule() == [] and cr.sent == [])
    dep = ar.data["schedule"][0]["depart"]
    armymod.time.time = ops.time.time = lambda: dep - 2
    cr.troops[3] = 900                                # a raid took 100 Princeps since the pledge
    acts = ar.run_schedule()
    check("two seconds before its departure the wave goes, with what is at home (900 of the 1,000 Princeps)",
          len(cr.sent) == 1 and cr.sent[0]["c"] == 3 and cr.sent[0]["slots"] == {3: 900, 5: 300, 7: 40} and len(acts) == 1, cr.sent)
    check("  and the strike is on the hostile list", len(ar.hostiles.strikes_since(0, uid=30)) == 1)
    depl = al.data["schedule"][0]["depart"]
    armymod.time.time = ops.time.time = lambda: depl + 45
    al.run_schedule()
    check("a wave that is 45 seconds late does not go at all", cl.sent == [] and al.data["schedule"] == [], al.data["log"][-1]["text"])
finally:
    armymod.time.time = ops.time.time = real_time

cx, ax = bot("AIRoman", "state-x", dict(home), 1800)
ax.schedule({"depart": time.time() - 1, "vid": 1, "vname": "v", "x": -2, "y": -3, "c": 3, "slots": {"3": 1000, "5": 300},
             "exact": True, "what": "joint strike", "uid": 30, "wref": 81602, "bot": "AIRoman"})
cx.troops = {3: 200, 5: 50}
ax.run_schedule()
check("less than 70 % of the pledged attack at home: the wave stays", cx.sent == [], ax.data["log"][-1]["text"])
ax.schedule({"depart": time.time() + 1.5, "vid": 1, "vname": "v", "x": -2, "y": -3, "c": 3, "slots": {"3": 100},
             "exact": True, "what": "joint strike"})
cx.troops = {3: 100}
t = time.time()
ax.run_due(hold_s=60)
check("run_due waits for a send that is seconds away instead of starting a round", len(cx.sent) == 1 and time.time() - t < 10, time.time() - t)
ax.schedule({"depart": time.time() + 900, "vid": 1, "vname": "v", "x": 0, "y": 0, "c": 3, "slots": {"3": 1}, "what": "later"})
t = time.time()
ax.run_due(hold_s=60)
check("  and does not wait for one that is 15 minutes away", time.time() - t < 2 and len(ax.data["schedule"]) == 1)
print("ALL OK" if ok else "SOME FAILED")
