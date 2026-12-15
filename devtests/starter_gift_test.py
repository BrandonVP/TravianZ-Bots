"""Starter supplies for new players (Brandon 2026-12-15), offline: no game, no network.

- a human member of the alliance under beginner's protection, and a player in no alliance who started in the
  alliance's half, get a small fixed shipment once a day while they are playing;
- not: players whose protection is over, who have not been seen for a day, who never played past sign-up, who
  started in the other half, or the other alliance's members;
- the nearest bot gives, from its richest village; a bot further away takes over an hour later;
- a shipment the game refuses is tried again after two hours, not every round;
- every village with a Marketplace is tried, richest first, and savings for a building do not hold it back;
- one note, with the first shipment; a protected member no longer gets the old "young village" gift as well.
"""
import json, pathlib, tempfile, time
from travbot import plan as planmod
from travbot.humans import HumanAllies, STARTER_NEXT_BOT_S, STARTER_RETRY_S

root = pathlib.Path(tempfile.mkdtemp())
now = time.time()
DAY = 86400


def member(uid, name, x, y, bot=False, protect=0, seen=60, reg=30 * DAY, pop=50, corner=3):
    return {"uid": uid, "name": name, "bot": bot, "last_active": now - seen, "registered": now - reg,
            "protect": protect, "joined": 0, "tribe": 1,
            "villages": [{"wref": uid * 100, "name": f"{name}'s village", "x": x, "y": y, "pop": pop, "capital": True,
                          "corner": corner}]}


def recruit(uid, name, x, y, half, protect, seen=60, reg=2 * DAY):
    return {"uid": uid, "name": name, "tribe": 1, "registered": now - reg, "last_active": now - seen,
            "protect": protect, "half": half, "corner": 3 if half == "south" else 1,
            "capital": {"wref": uid * 100, "name": f"{name}'s village", "x": x, "y": y, "pop": 9}}


SOUTH = {"alliance": {"id": 2, "name": "The South", "tag": "S", "leader": 13, "max": 30}, "incoming": [], "members": [
    member(13, "AIMarius", 0, -10, bot=True, pop=900),
    member(16, "AIAmbiorix", -30, -30, bot=True, pop=900),
    member(36, "Tut54", -2, -12, protect=now + 5 * DAY),               # new member, playing
    member(30, "Phoenixmod", -2, -3, pop=2000),                        # protection long over
    member(40, "Sleeper", -3, -11, protect=now + 5 * DAY, seen=2 * DAY),          # not seen for two days
]}
RECRUITS = {"players": [
    recruit(37, "maximilus", 1, -9, "south", now + 6 * DAY, seen=DAY - 600, reg=DAY - 300),   # never played
    recruit(41, "Newcomer", 1, -11, "south", now + 6 * DAY),           # no alliance yet, south half, playing
    recruit(42, "Northerner", 3, 20, "north", now + 6 * DAY),          # the North's to look after
    recruit(43, "OldHand", 2, -9, "south", now - DAY),                 # protection over
]}


class Client:
    def __init__(self, user, refuse=False, merchants=20):
        self.user, self.refuse, self.merchants = user, refuse, merchants
        self.sent, self.letters, self.selected = [], [], None

    def get(self, url):
        return json.dumps(SOUTH)

    def feed(self, action):
        return RECRUITS if action == "recruits" else None

    def select_village(self, vid):
        self.selected = vid

    def market(self, slot):
        return {"merchants": self.merchants, "total": 20, "carry": 1000, "sending_to": set()}

    def village(self):
        return STATES[self.selected]

    def send_resources(self, slot, x, y, ship):
        if self.refuse:
            return False
        self.sent.append(((x, y), dict(ship)))
        return True

    def send_message(self, to, subject, text):
        self.letters.append((to, subject, text))


def state(amount, market=True):
    return {"resources": {k: {"amount": amount, "cap": 80000, "prod": 500} for k in ("wood", "clay", "iron", "crop")},
            "incoming": {"attacks": 0}, "troops": {},
            "buildings": {25: {"name": "Marketplace", "level": 5}} if market else {}, "fields": {}, "queue": []}


STATES = {1: state(50000), 2: state(4000), 3: state(900)}
VILLAGES = [{"id": 2, "name": "village 2", "state": STATES[2], "reserved": None},
            {"id": 1, "name": "capital", "state": STATES[1], "reserved": None}]
plan = planmod.validate({})
sp = plan["share"]
assert (sp["starter"], sp["starter_each"], sp["starter_crop"], sp["starter_every_h"]) == (True, 1000, 500, 24), sp


def bot(folder, user, **kw):
    d = root / folder
    d.mkdir(exist_ok=True)
    h, c = HumanAllies(d), Client(user, **kw)
    h.refresh(c)
    return h, c


# who is looked after
marius, cM = bot("state-marius", "AIMarius")
assert sorted(p["name"] for p in marius.newcomers(cM, "AIMarius")) == ["Newcomer", "Tut54"]

# the bot further away waits; the nearest gives at once, from its richest village, the fixed amount
ambiorix, cA = bot("state-ambiorix", "AIAmbiorix")
assert ambiorix.starter_gifts(cA, VILLAGES, plan, "AIAmbiorix", {}, False) == [] and not cA.sent
acts = marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False)
assert len(acts) == 2 and all(a["village"] == "capital" for a in acts), acts
assert sorted(cM.sent) == [((-2, -12), {"wood": 1000, "clay": 1000, "iron": 1000, "crop": 500}),
                           ((1, -11), {"wood": 1000, "clay": 1000, "iron": 1000, "crop": 500})], cM.sent
assert sorted(l[0] for l in cM.letters) == ["Newcomer", "Tut54"] and "beginner's protection" in cM.letters[0][2]
ledger = json.loads((root / "human_gifts.json").read_text())
assert ledger["36"]["starter_count"] == 1 and ledger["36"]["starter_note"]

# once a day, whichever bot: nothing more today, from either
assert marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False) == []
assert ambiorix.starter_gifts(cA, VILLAGES, plan, "AIAmbiorix", {}, False) == [] and len(cM.sent) == 2


def age(uid, seconds, key="starter"):
    led = json.loads((root / "human_gifts.json").read_text())
    led[str(uid)][key] -= seconds
    (root / "human_gifts.json").write_text(json.dumps(led))


# a day later: again, and no second note
for u in (36, 41):
    age(u, DAY + 60)
assert len(marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False)) == 2 and len(cM.letters) == 2
assert json.loads((root / "human_gifts.json").read_text())["41"]["starter_count"] == 2

# the nearest bot cannot (no merchants): the next bot takes over an hour after the shipment was due
for u in (36, 41):
    age(u, DAY + 60)
    age(u, 3 * DAY, "starter_seen")   # in this test the players were first seen a moment ago
cM.merchants = 0
assert marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False) == []
assert ambiorix.starter_gifts(cA, VILLAGES, plan, "AIAmbiorix", {}, False) == []
for u in (36, 41):
    age(u, STARTER_NEXT_BOT_S)
assert len(ambiorix.starter_gifts(cA, VILLAGES, plan, "AIAmbiorix", {}, False)) == 2 and len(cA.sent) == 2
assert not cA.letters, "the first note was written already"
cM.merchants = 20

# the game refuses: noted, and not tried again every round
for u in (36, 41):
    age(u, DAY + 60)
cM.refuse = True
assert marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False) == []
cM.refuse = False
assert marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False) == []
for u in (36, 41):
    age(u, STARTER_RETRY_S + 60, "starter_refused")
assert len(marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False)) == 2

# a poor donor sends nothing rather than a token; one saving for a building keeps that
assert HumanAllies._starter(STATES[3], {"wood": 1000, "clay": 1000, "iron": 1000, "crop": 500}, 20000) \
    == {"wood": 900, "clay": 900, "iron": 900, "crop": 500}
assert HumanAllies._starter(state(300), {"wood": 1000, "clay": 1000, "iron": 1000, "crop": 500}, 20000) is None
# what a village is saving for a building does not hold the shipment back (a capital is always saving)
saving = [dict(v, reserved={"name": "Palace", "cost": {k: 40000 for k in ("wood", "clay", "iron", "crop")}, "eta": 9})
          for v in VILLAGES]
for u in (36, 41):
    age(u, DAY + 60)
assert len(marius.starter_gifts(cM, saving, plan, "AIMarius", {}, False)) == 2
# the richest village has no merchants free: the next one gives
for u in (36, 41):
    age(u, DAY + 60)
free = cM.market
cM.market = lambda slot: {"merchants": 0 if cM.selected == 1 else 20, "total": 20, "carry": 1000, "sending_to": set()}
acts = marius.starter_gifts(cM, VILLAGES, plan, "AIMarius", {}, False)
assert len(acts) == 2 and all(a["village"] == "village 2" for a in acts), acts
cM.market = free
assert HumanAllies._starter(STATES[1], {"wood": 1000, "clay": 1000, "iron": 1000, "crop": 500}, 1750) \
    == {"wood": 500, "clay": 500, "iron": 500, "crop": 250}

# a protected member is not also given the old "young village" gift; an older small member still is
n = len(cM.sent)
acts = marius.gifts(cM, VILLAGES, plan, "AIMarius", {1: (0, -10), 2: (5, -5)}, False)
assert all("Tut54" not in a["name"] for a in acts), acts

# switched off in the plan: nothing
for u in (36, 41):
    age(u, DAY + 60)
off = planmod.validate({"share": {"starter": False}})
assert marius.starter_gifts(cM, VILLAGES, off, "AIMarius", {}, False) == []

# an older game without the protection fields in its feeds: nobody, no error
for m in SOUTH["members"]:
    m.pop("protect")
for p in RECRUITS["players"]:
    p.pop("protect")
marius.refresh(cM)
assert marius.newcomers(cM, "AIMarius") == []
print("starter_gift_test: ok")
