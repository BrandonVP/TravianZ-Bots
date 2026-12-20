"""Looking after the alliance's smallest human members (Brandon 2026-12-16), offline: no game, no network.

- focus: the smallest active human members, one for every three who play, at most three, and only members
  smaller than the alliance's bots are on average; never one who has not played for three days;
- supplies: once a day, most of what the member's village is lowest on, never past 80% of its storage, never
  below the donor's reserve; an even split when the game does not say what the village holds;
- the nearest bot gives, the next one an hour later; a refused shipment is tried again after two hours; nothing
  into a village under attack; a protected member gets the starter supplies instead;
- one note with the first gift, the next one a week later;
- the check-in letter: once, from the nearest bot, a day after joining, not at night, not while a wave is due;
- the news letter: three days after the check-in, then weekly, from facts; the model's wording is used only
  when it holds no number that is not in the facts.
"""
import json, pathlib, tempfile, time
from travbot import care as caremod, plan as planmod
from travbot.care import Care, CHECKIN_AFTER_JOIN_S, NEWS_EVERY_S, NEWS_FIRST_S, NEXT_BOT_S
from travbot.humans import HumanAllies, STARTER_NEXT_BOT_S, STARTER_RETRY_S
from travbot.intel import Hostiles

DAY = 86400
now = time.time()
checks = 0


def ok(cond, what=""):
    global checks
    assert cond, what
    checks += 1


def member(uid, name, x, y, bot=False, pop=50, seen=60, protect=0, joined=7 * DAY, res=None, store=40000, t=None):
    t = t or now
    v = {"wref": uid * 100, "name": f"{name}'s village" if bot else f"{name}burg", "x": x, "y": y, "pop": pop,
         "capital": True, "corner": 1}
    if res:
        v.update(res=dict(zip(("wood", "clay", "iron", "crop"), res)), store=store, granary=store)
    return {"uid": uid, "name": name, "bot": bot, "last_active": t - seen, "registered": t - 30 * DAY,
            "protect": protect, "joined": t - joined, "tribe": 3, "villages": [v]}


def feed(members, incoming=(), t=None):
    return {"alliance": {"id": 1, "name": "The North", "tag": "N", "leader": 4, "max": 30},
            "incoming": list(incoming), "members": members}


class Client:
    def __init__(self, user, data):
        self.user, self.data, self.refuse, self.merchants = user, data, False, 20
        self.sent, self.letters, self.selected = [], [], None

    def get(self, url):
        return json.dumps(self.data)

    def feed(self, action):
        return None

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


def state(amount, cap=80000):
    amount = amount if isinstance(amount, dict) else {k: amount for k in ("wood", "clay", "iron", "crop")}
    return {"resources": {k: {"amount": amount[k], "cap": cap, "prod": 500} for k in amount},
            "incoming": {"attacks": 0}, "troops": {},
            "buildings": {25: {"name": "Marketplace", "level": 5}}, "fields": {}, "queue": []}


STATES = {1: state(50000), 2: state(30000)}
VILLAGES = [{"id": 2, "name": "village 2", "state": STATES[2], "reserved": None},
            {"id": 1, "name": "capital", "state": STATES[1], "reserved": None}]
plan = planmod.validate({})
sp = plan["share"]
ok(sp["human_gift_max"] == 4000 and "human_gift_hours" not in sp and "human_young_pop" not in sp, sp)

CAESAR = (13100, 1900, 11900, 31400)   # what the member this was built for held on 2026-12-16: clay, of all things


def north(extra=(), incoming=(), **caesar):
    return feed([member(4, "AIBot", -6, 20, bot=True, pop=1500), member(9, "AILucius", 30, 40, bot=True, pop=1700),
                 member(34, "Caesar", -9, 17, pop=338, res=CAESAR, **caesar),
                 member(50, "Legate", -8, 19, pop=4000),                    # bigger than the bots: needs no looking after
                 member(51, "Ghost", -7, 18, pop=40, seen=5 * DAY),         # not seen for five days
                 *extra], incoming)


def helper(root, folder, user, data):
    d = root / folder
    d.mkdir(exist_ok=True)
    h, c = HumanAllies(d), Client(user, data)
    h.refresh(c)
    return h, c


# --- who is looked after -------------------------------------------------------------------------------------
root = pathlib.Path(tempfile.mkdtemp())
aibot, cB = helper(root, "state", "AIBot", north())
ok([m["name"] for m in aibot.focus("AIBot")] == ["Caesar"], "one small active member: that one")
few = [member(60 + i, f"Small{i}", i, 30, pop=100 + 10 * i) for i in range(2)]       # 4 active humans with Legate
h, _ = helper(root, "state", "AIBot", north(few))
ok([m["name"] for m in h.focus("AIBot")] == ["Small0", "Small1"], "four active: the two smallest")
many = [member(60 + i, f"Small{i}", i, 30, pop=100 + 10 * i) for i in range(9)]      # 11 active humans
h, _ = helper(root, "state", "AIBot", north(many))
ok([m["name"] for m in h.focus("AIBot")] == ["Small0", "Small1", "Small2"], "never more than three")
h, _ = helper(root, "state", "AIBot", feed([member(4, "AIBot", 0, 0, bot=True, pop=300), member(34, "Caesar", 1, 1, pop=338)]))
ok(h.focus("AIBot") == [], "a member bigger than the bots is not looked after")
h, _ = helper(root, "state", "AIBot", feed([member(4, "AIBot", 0, 0, bot=True, pop=900), member(51, "Ghost", 1, 1, seen=5 * DAY)]))
ok(h.focus("AIBot") == [], "nobody playing: nobody")

# --- what a gift holds ----------------------------------------------------------------------------------------
target = north()["members"][2]["villages"][0]
ok(HumanAllies._gift(STATES[1], sp, 20000, target) == {"wood": 0, "clay": 4000, "iron": 0, "crop": 0},
   "all of it to the one thing the village is short of")
two = dict(target, res={"wood": 1000, "clay": 2000, "iron": 20000, "crop": 30000})
ship = HumanAllies._gift(STATES[1], sp, 20000, two)
ok(ship["iron"] == ship["crop"] == 0 and abs(ship["wood"] - 2500) <= 1 and abs(ship["clay"] - 1500) <= 1
   and 3998 <= sum(ship.values()) <= 4000, ship)                       # both raised to the same level
full = dict(target, res={k: 31950 for k in ("wood", "clay", "iron", "crop")})
ok(HumanAllies._gift(STATES[1], sp, 20000, full) is None, "a village that is nearly full gets nothing: it would overflow")
almost = dict(target, res={"wood": 31000, "clay": 31000, "iron": 39000, "crop": 39000})
ok(HumanAllies._gift(STATES[1], sp, 20000, almost) == {"wood": 1000, "clay": 1000, "iron": 0, "crop": 0},
   "never past 80% of the storage")
ok(HumanAllies._gift(STATES[1], sp, 20000, {"name": "x"}) == {"wood": 1142, "clay": 1142, "iron": 1142, "crop": 571},
   "the game does not say what the village holds: an even split, less crop")
ok(HumanAllies._gift(STATES[1], sp, 1500, target) == {"wood": 0, "clay": 1500, "iron": 0, "crop": 0}, "what the merchants carry")
poor = state({"wood": 60000, "clay": 500, "iron": 60000, "crop": 60000})
ok(HumanAllies._gift(poor, sp, 20000, target) is None, "a donor short of clay does not send iron in its place")
half = state({"wood": 60000, "clay": 2500, "iron": 60000, "crop": 60000})
ok(HumanAllies._gift(half, sp, 20000, target) == {"wood": 0, "clay": 2500, "iron": 0, "crop": 0}, "what it has, when that is half or more")
# a bot's village as they really stand (AILucius, 2026-12-16): a warehouse for a million, a few thousand in it
real = state({"wood": 7275, "clay": 5753, "iron": 7328, "crop": 3835}, cap=379000)
ok(HumanAllies._gift(real, sp, 20000, target) == {"wood": 0, "clay": 4000, "iron": 0, "crop": 0},
   "a nearly empty giant warehouse still gives the clay (a reserve of 30% of storage never could)")
ok(HumanAllies._gift(state(100), sp, 20000, {"name": "x"}) is None, "a donor with next to nothing sends no token")
ok(HumanAllies._gift(STATES[1], planmod.validate({"share": {"human_gift_max": 9000}})["share"], 20000, target)
   == {"wood": 0, "clay": 9000, "iron": 0, "crop": 0}, "the size is a setting")

# --- who gives, and when --------------------------------------------------------------------------------------
lucius, cL = helper(root, "state-lucius", "AILucius", north())
ok(lucius.gifts(cL, VILLAGES, plan, "AILucius", {}, False) == [] and not cL.sent, "the bot further away waits")
acts = aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False)
ok(len(acts) == 1 and acts[0]["village"] == "capital" and cB.selected == 1 and cB.sent == [((-9, 17), {"wood": 0, "clay": 4000, "iron": 0, "crop": 0})],
   (acts, cB.sent))
ok(len(cB.letters) == 1 and cB.letters[0][0] == "Caesar" and "4,000 clay" in cB.letters[0][2]
   and "Mostly clay this time" in cB.letters[0][2] and " 0 " not in cB.letters[0][2], cB.letters)
led = json.loads((root / "human_gifts.json").read_text())
ok(len(led["34"]["gifts"]) == 1 and led["34"]["gifts"][0][1] == 4000 and "50" not in led and "51" not in led, led)
ok(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False) == [] and lucius.gifts(cL, VILLAGES, plan, "AILucius", {}, False) == [],
   "once a day, whichever bot")


def age(seconds, *keys, uid=34, path=None):
    path = path or root / "human_gifts.json"
    led = json.loads(path.read_text())
    for key in keys:
        if key == "gifts":
            led[str(uid)]["gifts"] = [[t - seconds, n] for t, n in led[str(uid)]["gifts"]]
        elif key in led[str(uid)]:
            led[str(uid)][key] -= seconds
    path.write_text(json.dumps(led))


age(DAY + 60, "gift", "gift_seen", "note", "gifts")
ok(len(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False)) == 1 and len(cB.letters) == 1, "next day: again, and no second note")
age(7 * DAY, "gift", "gift_seen", "note", "gifts")
ok(len(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False)) == 1 and len(cB.letters) == 2
   and cB.letters[1][1].startswith("More supplies") and "write and say what" in cB.letters[1][2], cB.letters[-1])
ok(len(json.loads((root / "human_gifts.json").read_text())["34"]["gifts"]) == 3, "single gifts are remembered for the news")

# the nearest bot has no merchants: the next one gives an hour after the gift was due
age(DAY + 60, "gift")
cB.merchants = 0
ok(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False) == [] and lucius.gifts(cL, VILLAGES, plan, "AILucius", {}, False) == [])
age(STARTER_NEXT_BOT_S, "gift")
ok(len(lucius.gifts(cL, VILLAGES, plan, "AILucius", {}, False)) == 1 and len(cL.sent) == 1 and not cL.letters,
   "the next bot takes over, without a second note")
cB.merchants = 20
# the village that holds what is wanted gives, not the one that is richest in everything else
age(DAY + 60, "gift")
STATES[3] = state({"wood": 70000, "clay": 500, "iron": 70000, "crop": 70000})
STATES[4] = state({"wood": 2500, "clay": 6000, "iron": 2500, "crop": 2500})
picky = [{"id": 3, "name": "rich but no clay", "state": STATES[3], "reserved": None},
         {"id": 4, "name": "the clay pit", "state": STATES[4], "reserved": None}]
acts = aibot.gifts(cB, picky, plan, "AIBot", {}, False)
ok(len(acts) == 1 and acts[0]["village"] == "the clay pit" and cB.sent[-1][1]["clay"] == 4000, acts)
ok(aibot.gifts(cB, picky[:1], plan, "AIBot", {}, False) == [])

# refused by the game (its push limit): not tried again every round
age(DAY + 60, "gift")
cB.refuse = True
ok(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False) == [])
cB.refuse = False
ok(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False) == [], "not again at once")
age(STARTER_RETRY_S + 60, "gift_refused")
ok(len(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, False)) == 1)

# the member's storage is full (away since the morning): nothing is sent to ride home again; the gift stays due
# and goes in the round after there is room
age(DAY + 60, "gift")
brim = north()
brim["members"][2]["villages"][0].update(res={k: 39000 for k in ("wood", "clay", "iron", "crop")})
h, c = helper(root, "state", "AIBot", brim)
ok(h.gifts(c, VILLAGES, plan, "AIBot", {}, False) == [] and not c.sent and 34 in h._full, "full: nothing sent")
brim["members"][2]["villages"][0]["res"]["clay"] = 2000          # he came back and built
h.refresh(c)
acts = h.gifts(c, VILLAGES, plan, "AIBot", {}, False)
ok(len(acts) == 1 and c.sent == [((-9, 17), {"wood": 0, "clay": 4000, "iron": 0, "crop": 0})] and 34 not in h._full, c.sent)

# nothing into a village under attack; nothing from a village under attack; a protected member: the starter supplies
age(DAY + 60, "gift")
h, c = helper(root, "state", "AIBot", north(incoming=[{"to": 3400, "arrives": now + 600}]))
ok(h.gifts(c, VILLAGES, plan, "AIBot", {}, False) == [], "resources sent into an attack feed the attacker")
hit = [dict(v, state=dict(v["state"], incoming={"attacks": 1})) for v in VILLAGES]
ok(aibot.gifts(cB, hit, plan, "AIBot", {}, False) == [])
h, c = helper(root, "state", "AIBot", north(protect=now + 3 * DAY))
ok(h.gifts(c, VILLAGES, plan, "AIBot", {}, False) == [], "under protection: the starter supplies, not both")
ok(aibot.gifts(cB, VILLAGES, planmod.validate({"share": {"human_gift_max": 0}}), "AIBot", {}, False) == [], "switched off")
ok(aibot.gifts(cB, VILLAGES, planmod.validate({"share": {"humans": False}}), "AIBot", {}, False) == [])
n = len(cB.sent)
ok(aibot.gifts(cB, VILLAGES, plan, "AIBot", {}, True) and len(cB.sent) == n, "a dry run sends nothing")

# --- letters -----------------------------------------------------------------------------------------------
root2 = pathlib.Path(tempfile.mkdtemp())
lt = time.localtime(now)
T = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 12, 0, 0, 0, 0, -1))   # noon today: the bots are awake


class World:
    day = 24

    def info(self):
        return {"day": self.day, "phase": "growth", "relics_day": 30, "wonder_day": 50}


class Bot:
    def __init__(self, folder, user, data, dry=False):
        self.humans, self.client = helper(root2, folder, user, data)
        (root2 / folder / "bot-account.json").write_text(json.dumps({"user": user}))
        self.hostiles = Hostiles(root2 / folder)
        self.hostiles.observe(data, T)
        self.world, self.last_plan, self.tribe, self.dry_run = World(), plan, 3, dry


def north2(pop=338, joined=7 * DAY, t=T, **kw):
    f = feed([member(4, "AIBot", -6, 20, bot=True, pop=1500, t=t), member(9, "AILucius", 30, 40, bot=True, pop=1700, t=t),
              member(34, "Caesar", -9, 17, pop=pop, res=CAESAR, joined=joined, t=t, **kw),
              member(50, "Legate", -8, 19, pop=4000, t=t)])
    f["members"][2]["joined"] = T - joined      # the day he joined does not move
    return f


(root2 / "state").mkdir()
(root2 / "state-lucius").mkdir()
for folder, user in (("state", "AIBot"), ("state-lucius", "AILucius")):
    (root2 / folder / "bot-account.json").write_text(json.dumps({"user": user}))
near, far = Bot("state", "AIBot", north2()), Bot("state-lucius", "AILucius", north2())
cN, cF = Care(near), Care(far)
ok(cF.after_round(False, T) == [] and not far.client.letters, "the bot further away does not write")
ok(Care(Bot("state", "AIBot", north2(), dry=True)).after_round(False, T) == [], "a dry run writes nothing")
ok(cN.after_round(True, T) == [] and not near.client.letters, "not while a timed wave is due")
night = T - 9 * 3600                                                       # three in the morning
ok(cN.after_round(False, night) == [] and not near.client.letters, "not at night")
fresh = Bot("state", "AIBot", north2(joined=3600))
ok(Care(fresh).after_round(False, T) == [] and not fresh.client.letters, "joined an hour ago: the welcome letter has just gone")

ok(cN.after_round(False, T) == [("Caesar", "check-in")] and len(near.client.letters) == 1)
to, subject, text = near.client.letters[0]
ok(to == "Caesar" and subject == "How are things at Caesarburg?", subject)
for must in ("Greetings Caesar,", "I should have written sooner", "Caesarburg (-9|17) stands at 338 people", "about 4 squares", "Resources -", "Defenders -",
             "Scouts -", "An attack together -", "once a day", "honestly yes or no", "the second my troops land"):
    ok(must in text, f"check-in letter lacks: {must}")
ok(text.rstrip().endswith("AIBot") and len(text) < 1700, len(text))
ok(cN.after_round(False, T + 600) == [] and cF.after_round(False, T + 600) == [] and len(near.client.letters) == 1,
   "the check-in is written once, by one ruler")
led = json.loads((root2 / "human_gifts.json").read_text())["34"]
ok(led["news_pop"] == 338 and led["news_members"] == 4 and led["news_ally_pop"] == 7538 and led["checkin"] == T, led)
print("--- the check-in letter ---\n" + text + "\n---")

# a village that still has the game's default name is "your village" in a letter to its owner
from travbot.diplomacy import own_name, template_letter
s, x = template_letter("checkin", {"me": "AIBot", "to": "Caesar", "village": "Caesar's village", "x": -9, "y": 17,
                                   "pop": 338, "squares": 4, "late": True})
ok(s == "How are things at your village?" and "Your village (-9|17) stands at 338 people" in x and "Caesar's village" not in x, x)
s, x = template_letter("gift", {"me": "AIBot", "to": "Caesar", "village": "Caesar's village", "what": "4,000 clay", "most": "clay"})
ok(s == "Supplies for your village" and "on the road to your village with 4,000 clay. Mostly clay" in x, x)
ok(own_name("Nova Roma", "Caesar") == "Nova Roma" and own_name("Livia's village", "Caesar") == "Livia's village")

# requests switched off in the plan: the letter does not offer them
ok("Resources -" not in __import__("travbot.diplomacy", fromlist=["x"]).template_letter(
    "checkin", {"me": "AIBot", "to": "Caesar", "village": "Caesarburg", "x": -9, "y": 17, "pop": 338, "squares": 4,
                "requests": False, "gifts": True})[1])

# the news: not before three days have gone by
ok(cN.after_round(False, T + NEWS_FIRST_S - 3600) == [], "no news yet")
T3 = T + NEWS_FIRST_S + 60
World.day = 27
grown = north2(pop=402, t=T3)
grown["members"][0]["villages"][0]["pop"] = 1600
grown["incoming"] = [{"moveid": 71, "from_owner": 77, "from_name": "Brutus", "from": 7700, "from_x": 3, "from_y": 3,
                      "to": 3400, "to_owner": 34, "arrives": T3 + 900, "kind": 3}]
near3, far3 = Bot("state", "AIBot", grown), Bot("state-lucius", "AILucius", grown)
near3.hostiles.observe(grown, T3 - DAY)                      # Brutus attacked yesterday ...
near3.hostiles.note_strike(77, "AIBot", 7700, {21: 300}, T3 - 3600)       # ... and was answered
near3.hostiles.note_strike(77, "AIMarius", 7700, {1: 300}, T3 - 3600)     # (the other alliance's bot: not ours to tell)
age(-(T - now), "gift", uid=34, path=root2 / "human_gifts.json")          # no gifts in this ledger yet
ledp = root2 / "human_gifts.json"
led = json.loads(ledp.read_text())
led["34"]["gifts"] = [[T3 - 2 * DAY, 4000], [T3 - DAY, 3500], [T3 - 9 * DAY, 999]]
ledp.write_text(json.dumps(led))
c3 = Care(near3)
facts = c3.facts(grown["members"][2], grown["members"][2]["villages"][0], led["34"], T3)
ok(facts[0] == "Caesarburg grew from 338 to 402 people in the 3 days since I last wrote.", facts[0])
ok(facts[1] == "The North counts 4 members and 7,702 people, 164 more than when I last wrote.", facts[1])
ok(facts[2] == "In the last seven days members of the alliance were attacked by Brutus (1 time). "
               "We struck back at their villages 1 time.", facts[2])
ok(facts[3] == "Our merchants brought you 7,500 resources in 2 shipments over those seven days.", facts[3])
ok(facts[4] == "It is day 27 of this world. The relics appear on day 30, 3 days from now, and the Wonder villages on day 50.",
   facts[4])

ok(Care(far3).after_round(False, T3) == [], "the news too comes from the nearest bot")
ok(c3.after_round(False, T3) == [("Caesar", "news")] and len(near3.client.letters) == 1)
to, subject, text = near3.client.letters[0]
ok(subject == "News from The North" and text.startswith("Greetings Caesar,") and text.rstrip().endswith("AIBot")
   and all(f in text for f in facts) and "write to me" in text, text)
print("--- the news letter in plain words ---\n" + text + "\n---")
ok(c3.after_round(False, T3 + 3600) == [] and c3.after_round(False, T3 + NEWS_EVERY_S - 3600) == [], "once a week")

# a week later, with a model: its words when it keeps the numbers, the plain letter when it makes one up
T10 = T3 + NEWS_EVERY_S + 60
World.day = 34
calls = []


def fake_chat(reply):
    def chat(url, model, messages, schema, **kw):
        calls.append(messages)
        return json.dumps({"text": reply})
    return chat


later = north2(pop=455, t=T10)
bot10 = Bot("state", "AIBot", later)
c10 = Care(bot10, "http://model", ["strata"])
good = ("Greetings Caesar,\n\nCaesarburg keeps growing - from 402 to 455 people in the 7 days since I last wrote, well done. "
        "The North counts 4 members and 7,655 people. Nobody attacked a member of the alliance in the last seven days, "
        "which is how I like it. It is day 34 of this world: the relics are in the world, and the Wonder villages appear "
        "on day 50, 16 days from now. Write to me if you are short of anything or someone troubles you.\n\nAIBot")
caremod.llm.chat = fake_chat(good)
ok(c10.after_round(False, T10) == [("Caesar", "news")] and bot10.client.letters[0][2] == good, bot10.client.letters)
ok("Caesarburg grew from 402 to 455 people in the 7 days" in calls[0][1]["content"]
   and "Nobody attacked a member" in calls[0][1]["content"] and "day 50, 16 days from now" in calls[0][1]["content"]
   and "Our merchants" not in calls[0][1]["content"], calls[0][1]["content"])
T17 = T10 + NEWS_EVERY_S + 60
bot17 = Bot("state", "AIBot", north2(pop=500, t=T17))
c17 = Care(bot17, "http://model", ["strata"])
caremod.llm.chat = fake_chat(good.replace("7,655 people", "7,700 people and 12 villages"))
ok(c17.after_round(False, T17) == [("Caesar", "news")] and "12 villages" not in bot17.client.letters[0][2]
   and "Some news from our corner" in bot17.client.letters[0][2], "an invented number: the plain letter goes")
T24 = T17 + NEWS_EVERY_S + 60
bot24 = Bot("state", "AIBot", north2(pop=520, t=T24))
c24 = Care(bot24, "http://model", ["strata"])
caremod.llm.chat = fake_chat("Greetings Caesar, as an AI I cannot say much, but your village holds 520 people and the "
                             "alliance is well. " + "Write to me whenever you like. " * 6)
ok(c24.after_round(False, T24) == [("Caesar", "news")] and "as an AI" not in bot24.client.letters[0][2])
# the model made the member's village its own ("Our village grew from 206 to 297", 2026-12-19): the plain letter goes
ok("never 'our village'" in calls[0][0]["content"], "the model is told the first fact is the member's village")
ok(caremod._theirs("Your village grew from 206 to 297 people. We are well.", 297))
ok(caremod._theirs("Caesarburg keeps growing - from 402 to 455 people.", 455, ["Caesarburg"]))
ok(caremod._theirs("You have 1,250 people now.", 1250), "a number with a comma")
ok(not caremod._theirs("Greetings Tut54,\n\nOur village has grown from 206 to 297 people in three days.", 297))
ok(not caremod._theirs("My village grew to 455 people. Your alliance is strong.", 455), "sentence by sentence")
ok(caremod._theirs("The North counts 4 members and 7,655 people.", 455), "other numbers are not the member's size")
ok(caremod._numbers("Caesar2k1 has 1,250 people on day 27, in 3 shipments.") == {"1250", "27", "3"}, "digits in a name are not numbers")
ok(caremod.TURNED.search("Your merchants delivered 500") and caremod.TURNED.search("since your last letter")
   and not caremod.TURNED.search("Our merchants brought you 500 since I last wrote"))


def boom(*a, **kw):
    raise ValueError("model down")


T31 = T24 + NEWS_EVERY_S + 60
bot31 = Bot("state", "AIBot", north2(pop=520, t=T31))
caremod.llm.chat = boom
ok(Care(bot31, "http://model", ["strata"]).after_round(False, T31) == [("Caesar", "news")]
   and "Caesarburg stands at 520 people." in bot31.client.letters[0][2], "the model is down, no growth: still a letter")

# a week on, the model words every fact but makes Caesarburg "our village": the plain letter goes
T38 = T31 + NEWS_EVERY_S + 60
bot38 = Bot("state", "AIBot", north2(pop=560, t=T38))
calls.clear()


def turned_chat(url, model, messages, schema, **kw):
    calls.append(messages)
    return json.dumps({"text": "Greetings Caesar,\n\n" + messages[1]["content"].replace("\n", " ").replace(
        "Caesarburg grew", "Our village grew") + " Write to me if you are short of anything.\n\nAIBot"})


caremod.llm.chat = turned_chat
ok(Care(bot38, "http://model", ["strata"]).after_round(False, T38) == [("Caesar", "news")], "a letter still goes")
ok("Caesarburg grew from 520 to 560" in calls[0][1]["content"], calls and calls[0][1]["content"])
ok("Our village grew" not in bot38.client.letters[0][2] and "Some news from our corner" in bot38.client.letters[0][2]
   and "Caesarburg grew from 520 to 560" in bot38.client.letters[0][2], bot38.client.letters[0][2])

# the nearest bot is away: the next one writes a day later
root2 = pathlib.Path(tempfile.mkdtemp())
for folder in ("state", "state-lucius"):
    (root2 / folder).mkdir()
alone = Bot("state-lucius", "AILucius", north2())
cA = Care(alone)
ok(cA.after_round(False, T) == [] and cA.after_round(False, T + NEXT_BOT_S - 3600) == [])
ok(cA.after_round(False, T + NEXT_BOT_S + 60) == [("Caesar", "check-in")] and "squares" in alone.client.letters[0][2])
young = Bot("state", "AIBot", north2(joined=2 * DAY))
ok(Care(young).after_round(False, T + 2 * NEXT_BOT_S) == [] and not young.client.letters, "written already by the other ruler")
root2 = pathlib.Path(tempfile.mkdtemp())
(root2 / "state").mkdir()
young = Bot("state", "AIBot", north2(joined=2 * DAY))
ok(Care(young).after_round(False, T) == [("Caesar", "check-in")]
   and "I should have written sooner" not in young.client.letters[0][2], "joined two days ago: nothing to be sorry for")

# a member in the focus who stops playing gets nothing more; one who outgrows the bots neither
root2 = pathlib.Path(tempfile.mkdtemp())
(root2 / "state").mkdir()
ok(Care(Bot("state", "AIBot", north2(seen=4 * DAY))).after_round(False, T) == [])
ok(Care(Bot("state", "AIBot", north2(pop=2500))).after_round(False, T) == [])
print(f"care_test: ALL OK ({checks} checks)")
