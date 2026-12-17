"""A member asks for an attack by letter (travbot/asks.py, letters.Requests._attack), offline: no game, no
network, no model.

python devtests/ask_attack_test.py
"""
import json, logging, pathlib, tempfile, time, types

from travbot import asks as asksmod, combat, ops, plan as planmod
from travbot.army import Army, SCOUT_WAIT_S
from travbot.asks import Asks
from travbot.intel import Hostiles
from travbot.letters import Requests

logging.disable(logging.CRITICAL)
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, "" if good else shown)

real_time = time.time
T = [real_time()]
time.time = lambda: T[0]          # the test's clock: every module reads this one

PHOENIX = {71: 31, 72: 3, 73: 727, 75: 746, 76: 17, 271: 509}     # the army he showed on 13 Dec
HOME = {3: 1000, 5: 300, 7: 40, 4: 12}                             # 99,500 attack: no single one beats it
TARGET = {"x": -2, "y": -3, "wref": 81602, "owner": "Phoenixmod", "village": "Sparta", "pop": 1009, "tribe": 8}
TILES = [TARGET,
         {"x": 5, "y": 5, "wref": 500, "owner": "Peaceful", "village": "Quiet", "pop": 400, "tribe": 1},
         {"x": -3, "y": -3, "wref": 81601, "owner": "Phoenixmod", "village": "Hamlet", "pop": 40, "tribe": 8},
         {"x": 7, "y": 1, "wref": 700, "owner": "Etruscans", "village": "Veii", "pop": 300, "tribe": 5},
         {"x": 1, "y": 1, "wref": 900, "owner": "Tiny", "village": "Hut", "pop": 150, "tribe": 2}]
BRANDON = {"uid": 19, "name": "Brandon"}

class Client:
    def __init__(self, user, troops, travel):
        self.user, self.troops, self.travel = user, troops, travel
        self.sent, self.mail, self.rep, self.detail, self.refuse = [], [], [], {}, False
    def select_village(self, vid): pass
    def village(self): return {"troops": dict(self.troops)}
    def send_army(self, x, y, c, slots, probe=False, **kw):
        if self.refuse:
            return {"ok": False, "travel": None, "error": "beginners protection"}
        if not probe:
            self.sent.append({"xy": (x, y), "c": c, "slots": dict(slots), **{k: v for k, v in kw.items() if v is not None}})
        return {"ok": True, "travel": self.travel, "error": None}
    def send_message(self, to, subject, text): self.mail.append((to, subject, text))
    def map_block(self, x, y): return TILES
    def reports(self): return self.rep
    def report_detail(self, rid): return self.detail.get(rid)

def village(vid, name, troops, attacks=0, rally=7):
    return [{"id": vid, "name": name, "state": {"troops": troops, "incoming": {"attacks": attacks, "first_in": None},
             "buildings": {39: {"name": "Rally Point", "level": rally}}, "queue": [], "fields": {},
             "resources": {k: {"prod": 100} for k in ("wood", "clay", "iron", "crop")}}}]

def world(force=PHOENIX, attackers=((30, "Phoenixmod", 81602, -2, -3), (31, "Tiny", 900, 1, 1))):
    """Two bots of one alliance and the member who writes to them; Phoenixmod and Tiny attacked the alliance."""
    root = pathlib.Path(tempfile.mkdtemp())
    feed = {"alliance": {"id": 1, "name": "NORTH"},
            "members": [{"uid": 10, "name": "AIRoman", "bot": True}, {"uid": 11, "name": "AILucius", "bot": True},
                        {"uid": 19, "name": "Brandon", "bot": False}],
            "incoming": [{"moveid": i + 1, "from_owner": uid, "from_name": name, "from": wref, "from_x": x, "from_y": y,
                          "to_owner": 10, "to": 1, "kind": "raid", "arrives": T[0] + 600}
                         for i, (uid, name, wref, x, y) in enumerate(attackers)]}
    plan = planmod.validate({})
    plan["counter"]["margin"] = 1.0     # the test's armies are sized for the plain numbers
    out = []
    for name, folder, vid, xy, travel in (("AIRoman", "state-roman", 1, (9, 7), 1800), ("AILucius", "state-lucius", 2, (3, 13), 2400)):
        d = root / folder
        d.mkdir()
        h = Hostiles(d, {"AIRoman", "AILucius"})
        h.observe(feed)
        if force:
            h.note_force(30, {str(u): n for u, n in force.items()})
        c = Client(name, dict(HOME), travel)
        seen = village(vid, f"{name}'s village", dict(HOME))
        bot = types.SimpleNamespace(client=c, tribe=1, state_dir=d, dry_run=False, hostiles=h, last_seen=seen,
                                    last_plan=plan, coords={vid: xy},
                                    raid=types.SimpleNamespace(data={"villages": {
                                        "81602": {"x": -2, "y": -3, "owner": "Phoenixmod", "pop": 1009},
                                        "900": {"x": 1, "y": 1, "owner": "Tiny", "pop": 150}}}))
        bot.army = Army(c, 1, d, h, False)
        bot.asks = Asks(bot, "http://model", ["m"])
        bot.req = Requests(bot, "http://model", ["m"])
        out.append(bot)
    return plan, out

def ask(bot, plan, x=-2, y=-3, land_at=""):
    return bot.req._attack(BRANDON, {"type": "attack", "x": x, "y": y, "land_at": land_at, "resource": "any"}, plan, {})

def round_(bot, plan):
    """What one round of the bot does for joint strikes and asked attacks."""
    bot.army.run_schedule()
    bot.army.learn([v["name"] for v in bot.last_seen])
    bot.army.joint(bot.last_seen, bot.coords, plan, bot.client.user)
    return bot.asks.step(bot.last_seen, bot.coords, plan, T[0])

def scouts_back(bot, troops):
    """The scouting report is in (Army.learn does this from the report page)."""
    bot.army.data["scouted"]["81602"] = {"time": int(T[0]), "def_troops": troops, "info": ""}
    bot.army.data["scouting"].pop("81602", None)
    bot.hostiles.note_scouted("81602", troops, "", bot.client.user, T[0])

def model(go, reason="", fail=False):
    def chat(url, name, messages, schema, **kw):
        if fail:
            raise ValueError("model is down")
        chat.asked.append(messages[1]["content"])
        return json.dumps({"go": go, "reason": reason})
    chat.asked = []
    asksmod.llm.chat = chat
    return chat

def state(bot):
    return [a["state"] for a in bot.asks.data["asks"]]

try:
    # --- the calculator's small additions ----------------------------------------------------------------
    w = {3: 1000, 5: 300}
    P = [{"bot": "A", "force": w}]
    order, res = ops.best_order(P, {})
    check("an empty village: one wave wins and the price is acceptable (nothing to lose on either side)",
          ops.acceptable(order, res) and res["their_loss"] == 0, res)
    order, res = ops.best_order(P, PHOENIX)
    check("one army against Phoenixmod's: not acceptable", not ops.acceptable(order, res))

    # --- the rules before anything is taken up ----------------------------------------------------------
    plan, (rom, luc) = world()
    fact, done = ask(rom, plan, 5, 5)
    check("a player who has not attacked the alliance: no", not done and "has not attacked your alliance" in fact and state(rom) == [], fact)
    fact, done = ask(rom, plan, -3, -3)
    check("a village of 40 people: left alone", not done and "too small" in fact and state(rom) == [], fact)

    # --- scouting on request has the same target rule (it had none) -------------------------------------
    def scout(x, y):
        return rom.req._scout(BRANDON, {"type": "scout", "x": x, "y": y, "land_at": "", "resource": "any"}, plan, {})
    fact, done = scout(5, 5)
    check("scouts are not sent at a player who has not attacked the alliance",
          not done and "has not attacked your alliance" in fact and "You sent no scouts." in fact and rom.client.sent == [], fact)
    fact, done = scout(-3, -3)
    check("  nor at a village of 40 people", not done and "too small" in fact and rom.client.sent == [], fact)
    fact, done = scout(1, 1)
    check("  nor at a small player", not done and "small player" in fact and rom.client.sent == [], fact)
    fact, done = scout(20, 20)
    check("  nor at an empty square", not done and "no player village" in fact and rom.client.sent == [], fact)
    fact, done = scout(-2, -3)
    check("  a hostile player's village is scouted, and the member will hear what was seen",
          done and len(rom.client.sent) == 1 and rom.client.sent[0]["xy"] == (-2, -3) and rom.client.sent[0]["spy"] == 1
          and "Brandon" in rom.army.data["scout_requests"].values(), (fact, rom.client.sent))
    fact, done = scout(7, 1)
    check("  an Etruscan village too", done and len(rom.client.sent) == 2 and rom.client.sent[1]["xy"] == (7, 1), fact)
    plan, (rom, luc) = world()
    fact, done = ask(rom, plan, 1, 1)
    check("a small player (150 people in all): left alone, though he attacked", not done and "small player" in fact and state(rom) == [], fact)
    plan["counter"]["enabled"] = False
    fact, done = ask(rom, plan)
    check("counter-strikes switched off: no", not done and "not planning attacks" in fact, fact)
    plan["counter"]["enabled"] = True

    # --- yes: scouts, gathering, the ruler's call, the landing time, the outcome --------------------------
    fact, done = ask(rom, plan)
    check("an attack on a hostile player is taken up, not sent: nothing promised, nothing marching",
          done and "NOT promised" in fact and state(rom) == ["scout"] and rom.client.sent == [], fact)
    fact, done = ask(rom, plan)
    check("the same village again: already looking into it", not done and "already looking" in fact and len(state(rom)) == 1, fact)
    acts = round_(rom, plan)
    # 2026-12-17: a village never scouted needs scout_first (100); with 12 at home, all 12 go (a member waits)
    check("first round: the bot's 12 scouts go (fewer than the 100 wanted), and the alliance knows a party is on its way",
          len(acts) == 1 and len(rom.client.sent) == 1 and rom.client.sent[0]["xy"] == (-2, -3)
          and rom.client.sent[0]["slots"] == {4: 12} and rom.client.sent[0]["spy"] == 1
          and rom.hostiles.scouting()["81602"].get("sent"), rom.client.sent)
    ask(luc, plan)
    round_(luc, plan)
    check("the same letter to a second bot: it waits for those scouts, sends none", luc.client.sent == [] and state(luc) == ["scout"])
    T[0] += 600
    round_(rom, plan)
    check("no report yet: nothing more is sent", len(rom.client.sent) == 1 and state(rom) == ["scout"])
    T[0] += 600
    scouts_back(rom, {73: 200})
    round_(rom, plan)
    op = rom.army.ops.all()[0]
    check("scouts back: an operation is opened for the member, with the army he last showed (not just the 200 seen)",
          state(rom) == ["gather"] and op["ask"] == {"bot": "AIRoman", "member": "Brandon"} and op["defenders"]["73"] == 727, op)
    round_(luc, plan)
    check("the second bot passes on how the first one's operation is decided (watch), and pledges its army to it",
          state(luc) == ["watch"] and "AILucius" in rom.army.ops.all()[0]["pledges"], state(luc))
    T[0] += ops.GATHER_S + 30
    round_(luc, plan)
    check("the gathering time is over: another bot's round does not let an asked operation go",
          rom.army.ops.all()[0]["state"] == "gathering")
    round_(rom, plan)
    check("the asked bot's calculator passes it: now it is this ruler's call",
          state(rom) == ["verdict"] and rom.asks.data["asks"][0]["calc"]["bots"] and rom.army.ops.all()[0]["state"] == "gathering",
          rom.asks.data["asks"][0].get("calc"))
    m = model(True, "It is a fair price.")
    rom.asks.after_round(lambda task: None, busy=True, now=T[0])
    check("a timed wave is near: the model is not asked, nothing is decided", m.asked == [] and state(rom) == ["verdict"])
    words = []
    def write(task):
        words.append(task)
        return "Friend, here is my word.\n" + task.split("---")[1].strip() + "\nAIRoman"
    rom.asks.after_round(write, now=T[0])
    op = rom.army.ops.all()[0]
    t1 = time.strftime("%H:%M:%S", time.localtime(op["land"]))
    t2 = time.strftime("%H:%M:%S", time.localtime(op["waves"][-1]["land"] + asksmod.LAND_AFTER_S))
    mail = rom.client.mail
    check("the model says go: the operation goes, and the member gets the landing second and when to land his own",
          state(rom) == ["go"] and op["state"] == "go" and len(mail) == 1 and mail[0][0] == "Brandon"
          and t1 in mail[0][2] and t2 in mail[0][2] and "(-2|-3)" in mail[0][2] and "we go" in mail[0][2], mail)
    check("  the model was given the numbers and whether its own villages are under attack",
          len(m.asked) == 1 and "would attack in waves" in m.asked[0] and "FOR: a fair price" in m.asked[0]
          and "FOR: none of your own villages is under attack" in m.asked[0], m.asked)
    hard = {**rom.asks.data["asks"][0], "calc": {"our_loss": 2000000, "their_loss": 1420000, "bots": ["AIRoman"]},
            "saw": {"time": T[0] - 5 * 3600, "troops": {"73": 727}}}
    rom.last_seen[0]["state"]["incoming"]["attacks"] = 1
    rom.asks._judge(hard, T[0])
    rom.last_seen[0]["state"]["incoming"]["attacks"] = 0
    check("  a bad price, an old report and a village under attack are spelled out in words, not left to its arithmetic",
          "AGAINST: a bad price" in m.asked[-1] and "about 1.4 times as much" in m.asked[-1]
          and "AGAINST: your scouts' report is 5 hours old" in m.asked[-1] and "A SMALL THING AGAINST: AIRoman's village" in m.asked[-1], m.asked[-1])
    check("  his own army lands after the last wave", op["waves"][-1]["land"] + asksmod.LAND_AFTER_S > op["waves"][-1]["land"] >= op["land"])
    round_(luc, plan)
    luc.asks.after_round(lambda task: "Dear Brandon, we march soon. AILucius", now=T[0])
    check("the watching bot writes too; a model letter that lost the time is replaced by the plain one",
          len(luc.client.mail) == 1 and t1 in luc.client.mail[0][2] and "the alliance attacks" in luc.client.mail[0][2], luc.client.mail)
    round_(rom, plan)
    check("each bot schedules its wave for the operation", len(rom.army.data["schedule"]) == 1 and rom.army.data["schedule"][0]["op"] == op["id"]
          and len(luc.army.data["schedule"]) == 1)
    T[0] = rom.army.data["schedule"][0]["depart"] - 2
    round_(rom, plan)
    T[0] = luc.army.data["schedule"][0]["depart"] - 2
    luc.client.troops = {3: 100}                       # a raid emptied his village since the pledge
    round_(luc, plan)
    waves = {w["bot"]: w for w in rom.army.ops.all()[0]["waves"]}
    check("departure: one wave leaves, the other stays (too few at home), and the operation knows both",
          len([s for s in rom.client.sent if s["c"] == 3 and "spy" not in s]) == 1 and waves["AIRoman"]["left"] is True
          and waves["AILucius"]["left"] is False and "too few" in waves["AILucius"]["why"], waves)
    T[0] = op["land"] + 60
    rom.client.rep = [{"id": 7, "topic": "AIRoman's village attacks Sparta"}]
    rom.client.detail = {7: {"target": 81602, "sent": {3: 1000, 5: 300, 7: 40}, "dead": {3: 1000, 5: 300, 7: 40},
                             "defenders": 2033, "def_dead": 990, "def_troops": {}, "info": ""}}
    round_(rom, plan)
    check("the wave's own battle report goes into the operation",
          rom.army.ops.all()[0]["waves"][0].get("result") or rom.army.ops.all()[0]["waves"][1].get("result"),
          rom.army.ops.all()[0]["waves"])
    check("  nothing is written before every bot has had a round to read its report", len(rom.client.mail) == 1 and state(rom) == ["go"])
    T[0] = op["land"] + asksmod.AFTER_S + 10
    round_(rom, plan)
    rom.asks.after_round(write, now=T[0])
    last = rom.client.mail[-1][2]
    check("afterwards: how it went, as it was (who left, who did not, what the report counted)",
          len(rom.client.mail) == 2 and state(rom) == ["done"] and "sent 1,340 troops and lost 1,340" in last
          and "AILucius's army did not leave" in last and "2,033 defending troops, of which 990 fell" in last, last)
    fact, done = ask(rom, plan)
    check("asked again the same day: the alliance was there already", not done and "attacked" in fact and "again today" in fact, fact)

    # --- no: too well defended ---------------------------------------------------------------------------
    plan, (rom, luc) = world(force={u: n * 5 for u, n in PHOENIX.items()})
    scouts_back(rom, {73: 3000})
    ask(rom, plan)
    round_(rom, plan)
    check("a fresh report of the alliance's is enough: no scouts are sent", rom.client.sent == [] and state(rom) == ["gather"])
    round_(luc, plan)
    T[0] += ops.GATHER_S + 30
    round_(rom, plan); round_(luc, plan)
    check("the armies do not add up after 20 minutes: still counting", state(rom) == ["gather"])
    T[0] += asksmod.GATHER_MAX_S
    round_(luc, plan); round_(rom, plan)
    m = model(True)
    rom.asks.after_round(None, now=T[0])
    check("  after 45 minutes the answer is no, and the model is not asked (it cannot say yes to this)",
          state(rom) == ["off"] and rom.army.ops.all()[0]["state"] == "off" and m.asked == [] and rom.client.sent == [])
    check("  the plain letter waits a while for the model's wording", rom.client.mail == [])
    T[0] += asksmod.LETTER_WAIT_S + 5
    rom.asks.after_round(None, now=T[0])
    text = rom.client.mail[0][2] if rom.client.mail else ""
    check("  then it goes: too well defended, what the scouts saw, what our armies would do to it",
          "too well defended" in text and "3,635 Homoioi" in text and "% of the defenders" in text and "2 of our armies" in text, text)
    fact, done = ask(luc, plan)
    check("another bot asked the same day knows the alliance looked at it", not done and "did not attack" in fact, fact)

    # --- no: the ruler decides against what the numbers allow ---------------------------------------------
    plan, (rom, luc) = world()
    scouts_back(rom, {})
    ask(rom, plan)
    rom.last_seen[0]["state"]["incoming"]["attacks"] = 0
    round_(rom, plan); round_(luc, plan)
    T[0] += ops.GATHER_S + 30
    round_(luc, plan); round_(rom, plan)
    m = model(False, "My own walls need the army tonight.")
    rom.asks.after_round(write, now=T[0])
    op = rom.army.ops.all()[0]
    check("the model says no to an attack that would win: called off, and the member is told this ruler's reason",
          state(rom) == ["off"] and op["state"] == "off" and "decided against" in op["why"] and len(rom.client.mail) == 1
          and "My own walls need the army tonight." in rom.client.mail[0][2] and rom.army.data["schedule"] == [], rom.client.mail)
    round_(luc, plan)
    check("  no bot marches", luc.army.data["schedule"] == [] and [s for s in luc.client.sent if s["c"] == 3 and "spy" not in s] == [])

    # --- the model does not answer: the calculator's word stands -------------------------------------------
    plan, (rom, luc) = world()
    scouts_back(rom, {})
    ask(rom, plan, land_at=time.strftime("%H:%M", time.localtime(T[0] + 600)))   # asked for ten minutes from now
    round_(rom, plan); round_(luc, plan)
    T[0] += ops.GATHER_S + 30
    round_(luc, plan); round_(rom, plan)
    model(True, fail=True)
    rom.asks.after_round(lambda task: None, now=T[0])
    check("model down: the ruler waits", state(rom) == ["verdict"] and rom.client.mail == [])
    T[0] += asksmod.VERDICT_WAIT_S + 5
    round_(luc, plan); round_(rom, plan)
    rom.asks.after_round(lambda task: None, now=T[0])
    text = rom.client.mail[0][2] if rom.client.mail else ""
    check("  half an hour later the operation goes on the numbers, and the landing time goes out in plain words at once",
          state(rom) == ["go"] and "we go" in text and text.endswith("AIRoman"), text)
    check("  the hour he asked for could not be kept, and the letter says so", "later than the" in text, text)

    # --- the hour the member asked for is kept when the armies can make it ----------------------------------
    plan, (rom, luc) = world()
    scouts_back(rom, {})
    want = time.strftime("%H:%M", time.localtime(T[0] + 2 * 3600 + 120))
    fact, done = ask(rom, plan, land_at=want)
    a = rom.asks.data["asks"][0]
    check("asked for an hour two hours away: looked at now", done and a["start_at"] <= T[0] and a["land_at"] > T[0] + 3600, fact)
    round_(rom, plan); round_(luc, plan)
    T[0] += ops.GATHER_S + 30
    round_(luc, plan); round_(rom, plan)
    model(True)
    rom.asks.after_round(write, now=T[0])
    op = rom.army.ops.all()[0]
    check("  the first wave lands at that hour, to the second", op["state"] == "go" and abs(op["land"] - a["land_at"]) < 1e-6
          and "later than" not in rom.client.mail[0][2], (op.get("land"), a["land_at"]))
    plan, (rom, luc) = world()
    far = time.strftime("%H:%M", time.localtime(T[0] + 9 * 3600))
    fact, done = ask(rom, plan, land_at=far)
    round_(rom, plan)
    check("asked for an hour nine hours away: nothing happens until three hours before it",
          done and "before that" in fact and state(rom) == ["scout"] and rom.client.sent == [], fact)

    # --- scouts that do not come back, and other dead ends -------------------------------------------------
    plan, (rom, luc) = world()
    ask(rom, plan)
    round_(rom, plan)
    T[0] += 900
    scouts_back(rom, None)
    round_(rom, plan)
    T[0] += asksmod.LETTER_WAIT_S + 5
    rom.asks.after_round(None, now=T[0])
    check("the scouts did not come back: no, and no bigger party is sent after them for this",
          state(rom) == ["off"] and len(rom.client.sent) == 1 and "did not come back" in rom.client.mail[0][2], rom.client.mail)
    plan, (rom, luc) = world()
    ask(rom, plan)
    round_(rom, plan)
    T[0] += SCOUT_WAIT_S + 60
    round_(rom, plan)
    check("no report at all in three hours: no", state(rom) == ["off"] and rom.asks.data["asks"][0]["why"] == "no_report" and len(rom.client.sent) == 1)
    plan, (rom, luc) = world()
    rom.client.refuse = True
    ask(rom, plan)
    round_(rom, plan)
    check("the game refuses the scouts (protection): no", state(rom) == ["off"] and rom.asks.data["asks"][0]["why"] == "refused")
    plan, (rom, luc) = world()
    rom.last_seen[0]["state"]["troops"] = {3: 1000, 5: 300}
    ask(rom, plan)
    round_(rom, plan)
    T[0] += asksmod.SCOUT_GIVE_UP_S + 60
    round_(rom, plan)
    check("no scouts at home for two hours: no", state(rom) == ["off"] and rom.asks.data["asks"][0]["why"] == "no_scouts")

    # --- limits, the Etruscans, what is kept on disk --------------------------------------------------------
    plan, (rom, luc) = world(attackers=((30, "Phoenixmod", 81602, -2, -3), (32, "Other", 500, 5, 5)))
    TILES[1]["owner"], TILES[1]["pop"] = "Other", 900
    ask(rom, plan); ask(rom, plan, 5, 5)
    fact, done = ask(rom, plan, 7, 1)
    check("two attacks in hand: a third has to wait", not done and "has to wait" in fact and len(state(rom)) == 2, fact)
    check("the asks are on disk and read back after a restart",
          [a["state"] for a in Asks(rom, "", []).data["asks"]] == ["scout", "scout"])
    TILES[1]["owner"], TILES[1]["pop"] = "Peaceful", 400

    plan, (rom, luc) = world()
    for b in (rom, luc):
        b.last_seen[0]["state"]["troops"] = {**HOME, 8: 30}
        b.last_seen[0]["state"]["buildings"][39]["level"] = 10
        b.client.troops = {**HOME, 8: 30}
    fact, done = ask(rom, plan, 7, 1)
    check("an Etruscan village is taken up the same way", done and state(rom) == ["scout"], fact)
    round_(rom, plan)
    rom.army.data["scouted"]["700"] = {"time": int(T[0]), "def_troops": dict(PHOENIX), "info": ""}
    rom.army.data["scouting"].pop("700", None)
    rom.hostiles.note_scouted("700", dict(PHOENIX), "", "AIRoman", T[0])
    round_(rom, plan); round_(luc, plan)
    T[0] += ops.GATHER_S + 30
    round_(luc, plan); round_(rom, plan)
    model(True)
    rom.asks.after_round(write, now=T[0])
    op = rom.army.ops.all()[0]
    cats = [("8" in w["slots"], w.get("ctar1")) for w in op.get("waves", [])]
    check("  catapults ride only with the wave that wins, aimed at the Treasury", op["state"] == "go" and cats == [(False, None), (True, 27)], cats)
    plan, (rom, luc) = world()
    for b in (rom, luc):
        b.last_seen[0]["state"]["troops"] = {**HOME, 8: 30}
    scouts_back(rom, {})
    ask(rom, plan)
    round_(rom, plan); round_(luc, plan)
    check("  never against a player", all("8" not in p["slots"] for p in rom.army.ops.all()[0]["pledges"].values()), rom.army.ops.all()[0]["pledges"])
finally:
    time.time = real_time
print("ALL OK" if ok else "SOME FAILED")
