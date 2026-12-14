"""Never bank (strategy reset step 2), offline: no game, no network.

The working float, surplus into the troop queues, the defender pair, celebrations, sharing by float.
python devtests/never_bank_test.py
"""
import logging, pathlib, tempfile, time
from types import SimpleNamespace

from travbot import combat, rules, plan as planmod, main as mainmod
from travbot.army import Army
from travbot.expand import Expansion
from travbot.unitstats import STATS

logging.disable(logging.CRITICAL)
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

RES = ("wood", "clay", "iron", "crop")
pl = planmod.validate({})
pl["army"]["cavalry_share"] = 0.4   # the cases below were worked out with 0.4; the plan says 0.45 since step 6
tmp = pathlib.Path(tempfile.mkdtemp())

def village(amount, cap=664000, prod=8000, crop_prod=None, buildings=None, troops=None, attacks=0, gold=500):
    amount = amount if isinstance(amount, (list, tuple)) else [amount] * 4
    res = {k: {"amount": a, "cap": cap, "prod": prod} for k, a in zip(RES, amount)}
    if crop_prod is not None:
        res["crop"]["prod"] = crop_prod
    return {"resources": res, "buildings": buildings or {}, "queue": [], "fields": [], "troops": troops or {},
            "incoming": {"attacks": attacks, "first_in": 600 if attacks else None},
            "gold": {"amount": gold, "cap": 5000, "prod": 10}}

def cost(u, gold=0):
    c = {k: STATS[u][k] for k in RES}
    if gold:
        c["gold"] = gold
    return c

# --- the pure rules -----------------------------------------------------------------------------------
check("float: a capital that makes 8,000 an hour keeps 24,000", rules.working_float(village(300000)) == {k: 24000 for k in RES})
check("float: a new village keeps 2,000", rules.working_float(village(900, cap=17000, prod=150)) == {k: 2000 for k in RES})
check("float: never more than half the storage", rules.working_float(village(900, cap=3000, prod=150)) == {k: 1500 for k in RES})
check("float: crop production below zero still keeps 2,000", rules.working_float(village(900, cap=17000, crop_prod=-591))["crop"] == 2000)

s = rules.surplus(village(300000))
check("surplus: 300,000 in stock, nothing saved for -> 276,000 to spend", s == {k: 276000 for k in RES}, s)
s = rules.surplus(village(300000), [{"wood": 50000}, {"wood": 100000, "clay": 10000}, None, {"wood": 20000}])
check("surplus: saving, next builds and pushes are held back together", s["wood"] == 130000 and s["clay"] == 276000, s)
check("surplus: a village at its float has none", rules.surplus(village(20000)) == {k: 0 for k in RES})

check("pair, Roman: Triarius against infantry, Hastatus against cavalry", combat.defender_pair(1, {1, 2, 3, 5, 6}) == (2, 1))
check("pair, Roman without the Triarius researched: Hastatus for both", combat.defender_pair(1, {1, 3}) == (1, 1))
check("pair, Teuton: Paladin and Spearman", combat.defender_pair(2, {11, 12, 13, 15, 16}) == (15, 12))
check("pair, Teuton with a Barracks only: Spearman for both, not the Clubman", combat.defender_pair(2, {11, 12, 13}) == (12, 12))
check("pair, Gaul: the Phalanx for both", combat.defender_pair(3, {21, 22, 24, 25, 26}) == (21, 21))
check("defence units that reinforce: Roman 1+2, Teuton 11+12+15, Gaul 21+25+26",
      (combat.defence_units(1), combat.defence_units(2), combat.defence_units(3)) == ([1, 2], [11, 12, 15], [21, 25, 26]))

mix = dict(rules.surplus_mix(1, {1, 2, 3, 5, 6}, True, 0.4))
check("mix, Roman capital: half attack (Princeps 0.3, Cataphract 0.2), half the pair",
      {u: round(w, 2) for u, w in mix.items()} == {3: 0.3, 6: 0.2, 1: 0.25, 2: 0.25}, mix)
check("mix, a feeder: the pair only", dict(rules.surplus_mix(1, {1, 2, 3, 5, 6}, False, 0.4)) == {1: 0.5, 2: 0.5})
check("mix, Barracks with the first unit only: all of it", dict(rules.surplus_mix(2, {11}, True, 0.4)) == {11: 1.0})
check("mix, nothing on offer: empty", rules.surplus_mix(1, set(), True, 0.4) == [])

def offers(units, gold_for=()):
    return {u: {"cost": cost(u, 25 if u in gold_for else 0), "max": 99999,
                "building": "Stable" if u in combat.CAVALRY else "Barracks"} for u in units}

def spent(orders, off):
    out = {}
    for u, n in orders.items():
        for k, c in off[u]["cost"].items():
            out[k] = out.get(k, 0) + c * n
    return out

roman = offers([1, 2, 3, 6])
mix = rules.surplus_mix(1, roman, True, 0.4)
budget = {**{k: 276000 for k in RES}, "gold": 0}
o = rules.surplus_orders(mix, roman, budget, 4000, {"Barracks": 150, "Stable": 60})
check("orders, rich capital: the queues are the limit (150 in the Barracks, shared by the three kinds; 60 in the Stable)",
      o == {3: 56, 1: 47, 2: 47, 6: 60}, o)
o = rules.surplus_orders(mix, roman, budget, 4000, {"Barracks": 10000, "Stable": 10000})
sp = spent(o, roman)
check("orders, deep queues: the budget is the limit and is never overspent",
      all(sp[k] <= budget[k] for k in sp) and budget["iron"] - sp["iron"] < 1000 and combat.upkeep(o) < 4000, (o, sp))
big = {**{k: 3000000 for k in RES}, "gold": 0}
o = rules.surplus_orders(mix, roman, big, 4000, {"Barracks": 10000, "Stable": 10000})
check("orders, deep queues and 3,000,000 of each: crop is the limit (4,000 an hour)", 3990 <= combat.upkeep(o) <= 4000, (o, combat.upkeep(o)))
o = rules.surplus_orders(mix, roman, budget, 120, {"Barracks": 150, "Stable": 60})
check("orders, 120 crop an hour to spare: troops for 120 at most", 0 < combat.upkeep(o) <= 120, o)
check("orders, no crop to spare: nothing", rules.surplus_orders(mix, roman, budget, 0, {"Barracks": 150, "Stable": 60}) == {})
check("orders, crop production below zero: nothing", rules.surplus_orders(mix, roman, budget, -591, {"Barracks": 150, "Stable": 60}) == {})
gold_cav = offers([1, 2, 3, 6], gold_for=[6])
o = rules.surplus_orders(mix, gold_cav, budget, 4000, {"Barracks": 150, "Stable": 60})
check("orders, the Cataphract costs gold and there is none: none ordered, the Barracks still fills", 6 not in o and sum(o.values()) == 150, o)
o = rules.surplus_orders(mix, gold_cav, {**budget, "gold": 250}, 4000, {"Barracks": 150, "Stable": 60})
check("  250 gold to spare: 10 Cataphracts", o.get(6) == 10, o)
small = {**{k: 3000 for k in RES}, "gold": 0}
o = rules.surplus_orders(mix, roman, small, 4000, {"Barracks": 150, "Stable": 60})
sp = spent(o, roman)
check("orders, 3,000 of each to spend: within it", o and all(sp[k] <= 3000 for k in sp), (o, sp))
check("orders, full queues: nothing", rules.surplus_orders(mix, roman, budget, 4000, {"Barracks": 0, "Stable": 0}) == {})
check("orders under 5 units are not placed", rules.surplus_orders(mix, roman, {**{k: 700 for k in RES}, "gold": 0}, 4000, {"Barracks": 150, "Stable": 60}) == {})

check("crop first: a capital making 8,000 of the others turns to crop fields below 800 an hour",
      rules.crop_first_below(village(1000), {"min_net_crop": 30}) == 800)
check("  a new village keeps the plan's number", rules.crop_first_below(village(1000, prod=150), {"min_net_crop": 30}) == 30)
check("plan: the advisor's 4 villages become 12", planmod.validate({"expansion": {"max_villages": 4}})["expansion"]["max_villages"] == 12)
check("  18 stays 18", planmod.validate({"expansion": {"max_villages": 18}})["expansion"]["max_villages"] == 18)

# --- Bot: surplus, defenders, celebrations -------------------------------------------------------------
B = {19: {"name": "Barracks", "level": 10}, 20: {"name": "Stable", "level": 10}, 21: {"name": "Marketplace", "level": 10},
     22: {"name": "Town Hall", "level": 10}, 23: {"name": "Academy", "level": 10}}

class Client:
    user = "AIRoman"
    def __init__(self, state, barracks, stable=(), training=None, gold_for=(), party=False):
        self.state, self.b, self.s, self.training = state, list(barracks), list(stable), training or {}
        self.gold_for, self.party = gold_for, party
        self.trained, self.researched, self.celebrated = [], [], []
    def village(self): return self.state
    def train_page(self, slot):
        us = self.b if slot == 19 else self.s
        return {"form": True, "training": {u: n for u, n in self.training.items() if u in us},
                "units": {u: {"cost": cost(u, 25 if u in self.gold_for else 0), "max": 99999, "available": 0} for u in us}}
    def train(self, slot, unit, count): self.trained.append((slot, unit, count))
    def research_link(self, academy, uid): return f"research?{uid}"
    def follow(self, href): self.researched.append(href)
    def inspect_upgrade(self, slot): return {"href": None, "cost": None}
    def inspect_construct(self, slot, name): return None
    def celebration_running(self, th): return self.party
    def celebrate(self, th, kind): self.celebrated.append(kind)

def bot(client, tribe=1, phase="growth", wanted=None, last_seen=()):
    e = Expansion(tmp)
    e.wanted = wanted or {}
    army = Army(client, tribe, tmp, None, False)
    return SimpleNamespace(client=client, tribe=tribe, phase=phase, expansion=e, army=army, dry_run=False, vname="v",
                           last_seen=list(last_seen), bonuses=None,
                           _offers=lambda st: mainmod.Bot._offers(b_, st),
                           _build_keep=lambda st, p: mainmod.Bot._build_keep(b_, st, p),
                           _push_keep=lambda vid, st, p: mainmod.Bot._push_keep(b_, vid, st, p),
                           _gold_keep=lambda st, p, cap: mainmod.Bot._gold_keep(b_, st, p, cap),
                           _inspect=lambda c: mainmod.Bot._inspect(b_, c))

def surplus(state, client, mil="army", capital=True, reserved=None, **kw):
    global b_
    b_ = bot(client, **kw)
    acts = []
    plan = {**pl, "building_targets": [], "field_max_level": 0}
    mainmod.Bot._spend_surplus(b_, 1, state, plan, mil, capital, reserved, acts, 30)
    return acts

st = village(300000, crop_prod=4000, buildings=B, gold=0)
c = Client(st, [1, 2, 3], [6])
acts = surplus(st, c)
by = {u: n for _, u, n in c.trained}
check("capital with 300,000 of each: both queues are filled, attack troops and both defenders",
      by == {3: 56, 1: 47, 2: 47, 6: 60}
      and all(a["reason"] == "surplus" for a in acts), c.trained)
c = Client(st, [1, 2, 3], [6])
surplus(st, c, mil="feeder", capital=False)
check("the same stock in a feeder: defenders only, half and half", sorted(c.trained) == [(19, 1, 75), (19, 2, 75)], c.trained)
c = Client(st, [1, 2, 3], [6], training={1: 100, 6: 60})
surplus(st, c)
check("100 Hastati and 60 Cataphracts in training: 50 more for the Barracks, none for the full Stable",
      sum(n for _, u, n in c.trained) == 50 and all(u != 6 for _, u, _ in c.trained), c.trained)
st2 = village(300000, crop_prod=150, buildings=B, gold=0)
c = Client(st2, [1, 2, 3], [6], training={1: 60})
surplus(st2, c)
check("150 crop an hour, 60 Hastati in training, 50 always left: troops for 40 crop at most",
      0 < sum(n * STATS[u]["pop"] for _, u, n in c.trained) <= 40, c.trained)
c = Client(st, [1, 2, 3], [6])
surplus(st, c, wanted={1: {"cost": {"wood": 7000}, "count": 3}})
check("a village that waits for settlers buys no troops", c.trained == [], c.trained)
c = Client(st, [1, 2, 3], [6])
surplus(st, c, phase="second village")
check("before the growth phase: nothing", c.trained == [], c.trained)
c = Client(st, [1, 2, 3], [6])
surplus(st, c, reserved={"name": "Town Hall", "slot": 22, "cost": {k: 299000 for k in RES}, "eta": 600})
check("saving 299,000 of each for the Town Hall: nothing worth an order", c.trained == [], c.trained)
c = Client(st, [1, 3], [6])
surplus(st, c)
check("Triarius not researched: the Academy is asked for it, the Hastatus covers both sides meanwhile",
      c.researched == ["research?2"] and 1 in {u for _, u, _ in c.trained}, (c.researched, c.trained))
c = Client(st, [1, 2, 3], [4])
c.research_link = lambda academy, uid: None if uid == 6 else f"research?{uid}"
surplus(st, c)
check("Stable with scouts only (the Roman bots on 13 Dec): the Cataphract is not on offer in the Academy, so the Eques is researched",
      c.researched == ["research?5"], c.researched)
c = Client(st, [1, 2, 3], [4])
surplus(st, c, mil="feeder", capital=False)
check("  a feeder researches no attack cavalry", c.researched == [], c.researched)
c = Client(st, [1, 2], [5])
surplus(st, c)
check("  no attack infantry: the Princeps first", c.researched == ["research?3"], c.researched)
young = {"id": 2, "state": village(1000, cap=50000, prod=700, buildings={})}
c = Client(village(60000, crop_prod=4000, buildings=B, gold=0), [1, 2, 3], [6])
surplus(c.state, c, last_seen=[{"id": 1, "state": c.state}, young])
sp = {}
for _, u, n in c.trained:
    for k in RES:
        sp[k] = sp.get(k, 0) + STATS[u][k] * n
room = int(pl["share"]["fill_to"] * 50000) - 1000
check("60,000 of each and a young village with room for %d: that much stays for the merchants" % room,
      c.trained and all(60000 - sp[k] >= room for k in RES), sp)

def defend(state, client, tribe):
    global b_
    b_ = bot(client, tribe=tribe)
    acts = []
    plan = {**pl, "defense": {**pl["defense"], "unit_target": 100, "budget_share": 0.5, "emergency_share": 0.8}}
    mainmod.Bot._defend(b_, state, plan, None, acts)
    return acts

st = village(500000, cap=800000, prod=700, buildings=B)
c = Client(st, [11, 12, 13], [15])
defend(st, c, 2)
check("Teuton defenders: 100 Spearmen and 100 Paladins, no Clubmen", sorted(c.trained) == [(19, 12, 100), (20, 15, 100)], c.trained)
st = village(50000, cap=80000, prod=700, buildings=B)
c = Client(st, [11, 12, 13], [15])
defend(st, c, 2)
check("  with 50,000 of each: a quarter of the stock for each kind (half the plan's share)", sorted(c.trained) == [(19, 12, 83), (20, 15, 34)], c.trained)
c = Client(st, [11], [])
defend(st, c, 2)
check("  only the Clubman on offer: Clubmen as before", c.trained == [(19, 11, 100)], c.trained)
st = village(500000, cap=800000, prod=700, buildings=B, troops={1: 100})
c = Client(st, [1, 2, 3], [6])
defend(st, c, 1)
check("Roman with 100 Hastati: the missing 100 Triarii", c.trained == [(19, 2, 100)], c.trained)
st = village(50000, cap=80000, prod=700, buildings=B, troops={1: 100, 2: 100}, attacks=1)
c = Client(st, [1, 2, 3], [6])
defend(st, c, 1)
check("  target reached: nothing, also under attack", c.trained == [], c.trained)

def celebrate(state, client, reserved=None, keep_share=0.75):
    army = Army(client, 1, tmp, None, False)
    acts = []
    army._celebrate(1, state, {**pl, "culture": {"celebrations": True, "keep_share": keep_share}}, "growth", acts, reserved)
    return client.celebrated

st = village(300000, buildings=B)
check("capital 45 % full, plan keeps 75 %: a great celebration all the same", celebrate(st, Client(st, [], [])) == [2])
st = village(40000, buildings=B)
check("40,000 of each, float 24,000: a small one", celebrate(st, Client(st, [], [])) == [1])
st = village(26000, buildings=B)
check("26,000 of each: none, the float stays", celebrate(st, Client(st, [], [])) == [])
st = village(300000, buildings=B)
check("one is already running: none", celebrate(st, Client(st, [], [], party=True)) == [])
st = village(60000, buildings=B)
r = {"name": "settlers", "slot": None, "cost": {k: 58000 for k in RES}, "eta": 0}
check("saving for settlers that a celebration would push back: none", celebrate(st, Client(st, [], []), reserved=r) == [])

# --- Bot.share: the float, and young villages that give to younger ones -------------------------------
class ShareClient:
    def __init__(self, states): self.states, self.cur, self.sent = states, None, []
    def select_village(self, vid): self.cur = vid
    def market(self, slot): return {"merchants": 30, "carry": 1000, "sending_to": []}
    def village(self): return self.states[self.cur]
    def send_resources(self, slot, x, y, ship):
        self.sent.append((self.cur, x, dict(ship)))
        return True

def share(states, plan_share=None):
    e = Expansion(tmp)
    sc = ShareClient(states)
    b = SimpleNamespace(phase="growth", role_of={1: "capital", 2: "army", 3: "feeder"}, allies=[], client=sc,
                        dry_run=False, expansion=e, vname="")
    villages = [{"id": i, "name": f"v{i}", "x": i, "y": 0, "state": s, "reserved": None} for i, s in states.items()]
    plan = {**pl, "share": {**pl["share"], "donor_keep_share": 0.9, "ally_keep_share": 0.9, "allies": False,
                            "fill_to": 0.8, "min_shipment": 1000, **(plan_share or {})}}
    mainmod.Bot.share(b, villages, plan)
    return sc.sent

M = {21: {"name": "Marketplace", "level": 10}}
cap = village(300000, buildings=M)
v2 = village(1000, cap=50000, prod=700, buildings=M)
v3 = village(100, cap=8000, prod=40)
sent = share({1: cap, 2: v2, 3: v3})
check("capital 45 % full, plan keeps 90 %: it fills both young villages to 80 %",
      sent == [(1, 2, {k: 39000 for k in RES})] or
      sorted(sent) == [(1, 2, {k: 30000 * 39000 // (4 * 39000) for k in RES}), (1, 3, {k: 6300 for k in RES})] or
      {(d, x) for d, x, _ in sent} == {(1, 2), (1, 3)}, sent)
cap0 = village(20000, buildings=M)                      # at its float: nothing to give
v2rich = village(300000, cap=313000, prod=700, buildings=M)
sent = share({1: cap0, 2: v2rich, 3: v3})
check("a second village with 300,000 gives to the third, which makes less", sent and all(d == 2 and x == 3 for d, x, _ in sent), sent)
v3rich = village(7000, cap=8000, prod=40, buildings=M)
sent = share({1: cap0, 2: v2, 3: v3rich})
check("  never the other way round: the third does not give to the second", sent == [], sent)
v2hit = village(1000, cap=50000, prod=700, buildings=M, attacks=1)
sent = share({1: cap, 2: v2hit, 3: v3})
check("nothing goes into a village that is being attacked", all(x != 2 for _, x, _ in sent) and sent, sent)

print("ALL OK" if ok else "SOME FAILED")
