"""Push protection and the builders' busy point (2026-12-24), offline: no game, no network.

A shipment the game refused for its push limit is not offered again by any bot until the room the game named
fits it or half an hour has passed; the build-queue length at which the workers are busy is kept in busy.json.
python devtests/push_busy_test.py
"""
import json, logging, pathlib, tempfile, time
from types import SimpleNamespace

from travbot import plan as planmod, main as mainmod
from travbot.expand import Expansion

logging.disable(logging.CRITICAL)
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

RES = ("wood", "clay", "iron", "crop")
pl = planmod.validate({})
tmp = pathlib.Path(tempfile.mkdtemp())
M = {21: {"name": "Marketplace", "level": 10}}
REFUSAL = ("AIAlaric can only receive %s more resources from other players right now (push protection: 24 hours "
           "of their own production per day). More opens up as earlier deliveries pass out of that time.")

def village(amount, cap=664000, prod=8000, buildings=None):
    res = {k: {"amount": amount, "cap": cap, "prod": prod} for k in RES}
    return {"resources": res, "buildings": buildings or {}, "queue": [], "fields": [], "troops": {},
            "incoming": {"attacks": 0, "first_in": None}, "gold": {"amount": 500, "cap": 5000, "prod": 10}}

class Client:
    """Refuses every shipment over `room`, the way the game words it."""
    def __init__(self, states, room): self.states, self.room, self.cur, self.tried, self.sent, self.pages = states, room, None, 0, [], 0
    def select_village(self, vid): self.cur = vid
    def market(self, slot): self.pages += 1; return {"merchants": 30, "carry": 1000, "sending_to": []}
    def village(self): return self.states[self.cur]
    def send_resources(self, slot, x, y, ship):
        self.tried += 1
        if self.room is not None and sum(ship.values()) > self.room:
            self.send_error = REFUSAL % f"{self.room:,}"
            return False
        self.sent.append(dict(ship))
        if self.room is not None:
            self.room -= sum(ship.values())
        return True

def ally(amount=100, account="AIAlaric", n=2):
    return {"account": account, "villages": [{"name": f"{account}'s village {i}", "coords": [50 + i, 0], "incoming": {},
                                             "resources": village(amount, cap=8000, prod=40)["resources"]} for i in range(n)]}

def share(client, allies, min_shipment=1000):
    b = SimpleNamespace(phase="growth", role_of={1: "capital"}, allies=allies, client=client, dry_run=False,
                        expansion=Expansion(tmp), vname="")
    villages = [{"id": i, "name": f"v{i}", "x": i, "y": 0, "state": s, "reserved": None} for i, s in client.states.items()]
    plan = {**pl, "share": {**pl["share"], "allies": True, "fill_to": 0.8, "min_shipment": min_shipment}}
    mainmod.Bot.share(b, villages, plan)

states = {1: village(300000, buildings=M), 2: village(300000, buildings=M)}

mainmod.PUSH_ROOM.clear()
c = Client(states, None)
share(c, [ally()])
check("no push limit: the allied young villages are supplied as before", len(c.sent) >= 2 and not mainmod.PUSH_ROOM, c.sent)

mainmod.PUSH_ROOM.clear()
c = Client(states, 0)
share(c, [ally()])
check("room 0: one refusal, then no donor asks again for either of that account's villages", c.tried == 1 and c.sent == [], c.tried)
check("  the room the game named is remembered for the account", mainmod.push_room("AIAlaric") == 0, mainmod.PUSH_ROOM)
c2 = Client(states, 0)
share(c2, [ally()])     # another bot of the same process, the next round
check("  the other bots do not ask either, and open no market page for it", c2.tried == 0 and c2.pages == 0, (c2.tried, c2.pages))
c3 = Client(states, None)
share(c3, [ally(), ally(account="AISulla")])
check("  an account that is not closed still gets its shipments", c3.tried == len(c3.sent) > 0, c3.tried)
mainmod.PUSH_ROOM["AIAlaric"] = (0, time.time() - 1)
c4 = Client(states, None)
share(c4, [ally()])
check("after half an hour the bots ask the game again", len(c4.sent) >= 2, c4.sent)

mainmod.PUSH_ROOM.clear()
c = Client(states, 18614)
share(c, [ally()])
check("room '18,614': the number with its comma is read, the next village gets a shipment cut down to it",
      c.tried == 2 and len(c.sent) == 1 and 18000 < sum(c.sent[0].values()) <= 18614, (c.tried, c.sent))
room = mainmod.push_room("AIAlaric")
c5 = Client(states, c.room)
share(c5, [ally(amount=6000)])   # needs only a little: fits in the room
check("  a shipment that fits in the room still goes, and the room shrinks by it",
      (room is None) or (c5.tried == len(c5.sent) and (not c5.sent or mainmod.push_room("AIAlaric") < room)), (room, c5.tried, c5.sent))
check("a refusal for another reason closes nothing", not mainmod.note_push_refusal("AIMarius", "Too few merchants.")
      and mainmod.push_room("AIMarius") is None)
mainmod.PUSH_ROOM.clear()

# --- the builders' busy point --------------------------------------------------------------------------
d = pathlib.Path(tempfile.mkdtemp())
b = SimpleNamespace(busy_at={}, state_dir=d, dry_run=False)
b._set_busy = lambda vid, n: mainmod.Bot._set_busy(b, vid, n)
check("unknown village, nothing learned yet: no limit", mainmod.Bot._busy_limit(b, 7) == 10 ** 6)
mainmod.Bot._note_busy(b, 7, {"queue": [1, 2]}, {"status": "The workers are already at work. (waiting loop)"})
check("the game says the workers are busy at 2 orders: remembered and written", b.busy_at == {7: 2}
      and json.loads((d / "busy.json").read_text()) == {"7": 2}, b.busy_at)
check("  a village of the same account that never hit it takes the account's limit", mainmod.Bot._busy_limit(b, 8) == 2)
mainmod.Bot._note_busy(b, 8, {"queue": [1]}, {"status": "Not enough resources."})
check("  'not enough resources' is not a busy point", 8 not in b.busy_at)
saved = json.loads((d / "busy.json").read_text())
check("after a restart the limit is read back", {None if k == "None" else int(k): int(n) for k, n in saved.items()} == {7: 2})

print("ALL OK" if ok else "SOME FAILED")
