"""Settlers the village cannot pay for: it saves for them and the capital ships what is missing (no game).

python devtests/settler_save_test.py
"""
import logging
import tempfile
from pathlib import Path
from types import SimpleNamespace

from travbot import rules, plan as planmod, main as mainmod
from travbot.expand import Expansion, FOUND_COST

logging.disable(logging.CRITICAL)
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

RES = ("wood", "clay", "iron", "crop")
COST = {"wood": 7485, "clay": 5510, "iron": 5945, "crop": 6810, "gold": 25}   # Teuton settler
SETTLER = rules.settler_unit(2)

def village(amounts, cap=8000, prod=500, residence=10, troops=None, cp=(9000, 5200), market=None, attacks=0):
    b = {19: {"name": "Residence", "level": residence}, 26: {"name": "Main Building", "level": 10},
         39: {"name": "Rally Point", "level": 3}}
    if market:
        b[30] = {"name": "Marketplace", "level": market}
    return {"resources": {k: {"amount": a, "cap": cap, "prod": prod} for k, a in zip(RES, amounts)},
            "gold": {"amount": 500, "cap": 8000, "prod": 10}, "buildings": b, "queue": [], "fields": [],
            "troops": dict(troops or {}), "incoming": {"attacks": attacks, "first_in": None}, "cp": cp}

class Client:
    """The Residence page of a village: offers settlers (or not), `max` from the stock."""
    def __init__(self, state, offered=True, training=0):
        self.state, self.offered, self.training, self.trained = state, offered, training, []
    def train_page(self, slot):
        units = {}
        if self.offered:
            stock = rules.stock(self.state)
            units[SETTLER] = {"cost": dict(COST), "available": 0,
                              "max": min(3, min(stock[k]["amount"] // n for k, n in COST.items()))}
        return {"form": self.offered, "units": units, "training": {SETTLER: self.training} if self.training else {}}
    def train(self, slot, unit, count):
        self.trained.append(count)
    def tile(self, x, y):
        return {"free": False, "wref": 1, "fields": [4, 4, 4, 6]}
    def culture_points(self):
        return self.state["cp"]

pl = planmod.validate({})
pl["expansion"].update(enabled=True, max_villages=4, search_radius=0)
tmp = Path(tempfile.mkdtemp())

# --- Expansion.step: what is noted as wanted -------------------------------------------------------
e = Expansion(tmp)
st = village([900, 900, 5000, 4000])
note = e.step(Client(st), 7, (0, 0), st, pl, 2, 2, None)
check("poor village: nothing trained, 3 settlers wanted", note is None and e.wanted.get(7, {}).get("count") == 3, e.wanted)
check("stock asked for = storage (3 settlers do not fit in 8,000)", e.settler_stock(7, st) == {k: 8000 for k in RES}, e.settler_stock(7, st))
big = village([900, 900, 5000, 4000], cap=80000)
check("big storage: 3 settlers + the founding", e.settler_stock(7, big)["wood"] == 3 * 7485 + FOUND_COST, e.settler_stock(7, big))

st = village([8000, 8000, 8000, 8000])
c = Client(st)
note = e.step(c, 7, (0, 0), st, pl, 2, 2, {"name": "wood field", "slot": 1, "cost": {"wood": 7000}, "eta": 10})
check("enough for one: trains 1 although a field was being saved for", c.trained == [1] and "train 1" in (note or ""), note)
check("  and still wants 2 more", e.wanted.get(7, {}).get("count") == 2, e.wanted)

st = village([900, 900, 900, 900])
note = e.step(Client(st, offered=False), 7, (0, 0), st, pl, 2, 2, None)
check("no settlers offered (slot used, e.g. the capital): nothing wanted", 7 not in e.wanted, e.wanted)

st = village([900, 900, 900, 900], cp=(4000, 5200))
e.step(Client(st), 7, (0, 0), st, pl, 2, 2, None)
check("too few culture points: nothing wanted", 7 not in e.wanted, e.wanted)

st = village([900, 900, 900, 900])
e.step(Client(st, training=3), 7, (0, 0), st, pl, 2, 2, None)
check("3 settlers in training: nothing wanted", 7 not in e.wanted, e.wanted)

st = village([900, 900, 900, 900])
e.step(Client(st), 7, (0, 0), st, pl, 2, 4, None)
check("account has its villages: nothing wanted", 7 not in e.wanted, e.wanted)

st = village([200, 900, 900, 900], troops={SETTLER: 3})
e.step(Client(st), 7, (0, 0), st, pl, 2, 2, None)
check("3 settlers home, short of the founding cost: 750 of each wanted",
      e.settler_stock(7, st) == {k: FOUND_COST for k in RES}, e.settler_stock(7, st))
st = village([900, 900, 900, 900], troops={SETTLER: 3})
e.step(Client(st), 7, (0, 0), st, pl, 2, 2, None)
check("3 settlers home with the founding cost: nothing wanted", 7 not in e.wanted, e.wanted)

# --- rules.shipment with `upto` -------------------------------------------------------------------
donor = village([53000, 38000, 41000, 46000], cap=313000, prod=7000)
poor = village([900, 900, 5000, 4000])
sp = {**pl["share"], "donor_keep_share": 0.85}
check("plan share 0.85 of a 313,000 storage: the capital ships nothing", rules.shipment(donor, poor, 20, 1000, sp) is None)
ship = rules.shipment(donor, poor, 30, 1000, {**sp, "donor_keep_share": 0, "min_shipment": 300}, None, {k: 8000 for k in RES})
check("for settlers: tops the village up to 8,000 of each", ship == {"wood": 7100, "clay": 7100, "iron": 3000, "crop": 4000}, ship)
ship = rules.shipment(donor, poor, 30, 1000, {**sp, "donor_keep_share": 0, "min_shipment": 300}, {"wood": 50000}, {k: 8000 for k in RES})
check("  but the donor keeps what it saves for itself", ship and ship["wood"] == 3000, ship)

# --- Bot.share: the capital ships for the settlers ------------------------------------------------
class ShareClient:
    def __init__(self, donor_state):
        self.donor_state, self.sent = donor_state, []
    def select_village(self, vid): pass
    def market(self, slot): return {"merchants": 30, "carry": 1000, "sending_to": []}
    def village(self): return self.donor_state
    def send_resources(self, slot, x, y, ship):
        self.sent.append((x, y, dict(ship)))
        return True

def share(wanted, v2_state, donor_state, phase="growth", donor_reserved=None):
    e = Expansion(tmp)
    e.wanted = wanted
    sc = ShareClient(donor_state)
    bot = SimpleNamespace(phase=phase, role_of={1: "capital", 2: "army"}, allies=[], client=sc, dry_run=False,
                          expansion=e, vname="")
    villages = [{"id": 1, "name": "cap", "x": 0, "y": 0, "state": donor_state, "reserved": donor_reserved},
                {"id": 2, "name": "v2", "x": 1, "y": 0, "state": v2_state, "reserved": None}]
    plan = {**pl, "share": {**pl["share"], "donor_keep_share": 0.85, "allies": False, "fill_to": 0.7, "min_shipment": 2000}}
    acts = mainmod.Bot.share(bot, villages, plan)
    return sc.sent, acts

donor = village([53000, 38000, 41000, 46000], cap=313000, prod=7000, market=15)
poor = village([900, 900, 5000, 4000], prod=3000)   # not "young" by production (3,000 of 7,000)
sent, acts = share({}, poor, donor)
check("no settlers wanted: the army village is filled to 0.7 (the donor keeps its float, not the plan's 0.85)",
      sent == [(1, 0, {"wood": 4700, "clay": 4700, "iron": 600, "crop": 1600})], sent)
sent, acts = share({2: {"cost": dict(COST), "count": 3}}, poor, donor)
check("settlers wanted: the capital fills the village", sent == [(1, 0, {"wood": 7100, "clay": 7100, "iron": 3000, "crop": 4000})], sent)
sent, acts = share({2: {"cost": dict(COST), "count": 3}}, poor, donor,
                   donor_reserved={"name": "Town Hall", "slot": 32, "cost": {k: 120000 for k in RES}, "eta": 9000})
check("  also while the capital saves for its Town Hall", sent == [(1, 0, {"wood": 7100, "clay": 7100, "iron": 3000, "crop": 4000})], sent)
sent, acts = share({2: {"cost": dict(COST), "count": 3}}, village([900, 900, 5000, 4000], attacks=1), donor)
check("settlers wanted but the village is under attack: nothing shipped", sent == [], sent)
sent, acts = share({2: {"cost": dict(COST), "count": 1}}, village([7600, 5000, 6500, 7000], cap=12000, prod=3000), donor)
check("one settler missing, 12,000 storage: ships only the gap to settler + founding",
      sent == [(1, 0, {"wood": 635, "clay": 1260, "iron": 195, "crop": 560})], sent)

print("ALL OK" if ok else "SOME FAILED")
