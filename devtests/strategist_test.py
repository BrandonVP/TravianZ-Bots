"""The model's new job: the alliance's main enemy and the daily review (2026-12-13, strategy reset step 6), offline.

python devtests/strategist_test.py
"""
import json, pathlib, tempfile, time
from travbot import client, parse, plan as planmod, strategist
from travbot.army import Army
from travbot.intel import Hostiles

root = pathlib.Path(tempfile.mkdtemp())
now = time.time()
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

# --- the plan is fixed rules ------------------------------------------------------------------------------
d = root / "p"; d.mkdir()
(d / "plan.json").write_text(json.dumps({"source": "llm:strata", "created": now, "field_max_level": 7,
                                         "expansion": {"max_villages": 4}, "army": {"unit_target": 300}}))
p, src = planmod.load(d / "plan.json", 6)
check("a plan file written by the model is not read", src == "fixed rules" and p["field_max_level"] == 20
      and p["army"]["unit_target"] == 600 and p["expansion"]["max_villages"] == 12, src)
(d / "plan.json").write_text(json.dumps({"source": "manual: test", "created": 1, "field_max_level": 7}))
p, src = planmod.load(d / "plan.json", 6)
check("a plan file written by hand still counts, however old", src.startswith("file (manual") and p["field_max_level"] == 7, src)
check("no plan file: fixed rules", planmod.load(d / "none.json", 6)[1] == "fixed rules")
names = [t["name"] for t in planmod.DEFAULT_PLAN["building_targets"]]
check("the building list goes to Barracks 20 and Stable 20",
      {"name": "Barracks", "level": 20} in planmod.DEFAULT_PLAN["building_targets"]
      and {"name": "Stable", "level": 20} in planmod.DEFAULT_PLAN["building_targets"], len(names))
level = {}
rising = True
for t in planmod.DEFAULT_PLAN["building_targets"]:
    rising &= t["level"] > level.get(t["name"], 0)
    level[t["name"]] = t["level"]
check("  and no building is listed at a level below an earlier entry", rising)

# --- map ids, profile page -----------------------------------------------------------------------------------
check("village id 81602 is (-2|-3)", strategist.wref_xy(81602) == (-2, -3), strategist.wref_xy(81602))
check("the reverse of client.tile_id", all(strategist.wref_xy(client.tile_id(x, y)) == (x, y)
                                           for x, y in ((0, 0), (-200, 200), (200, -200), (17, -45))))
PROFILE = ('<div class="tz-prof-vname"><a href="karte.php?d=81602&c=ab">Wardmire</a><span class="tz-ally-role">Capital</span></div>'
           '<div class="tz-prof-vname"><a href="karte.php?d=82002&c=cd">Second</a></div><a href="karte.php?d=5">map</a>')
check("profile page: the villages in the list, nothing else", parse.parse_profile_villages(PROFILE) == [81602, 82002])
OLD = '<table id="villages"><tr><td class="nam"><a href="karte.php?d=81602&c=ab">W</a> (Capital)</td></tr></table>'
check("profile page, old layout", parse.parse_profile_villages(OLD) == [81602])
class PageClient:
    def get(self, url): return PROFILE
check("client.player_villages gives coordinates",
      client.GameClient.player_villages(PageClient(), 30) == {"81602": [-2, -3], "82002": [-3, -4]},
      client.GameClient.player_villages(PageClient(), 30))

# --- who may be the main enemy -----------------------------------------------------------------------------
def bot(name, alliance, pop=1100, villages=3):
    return {"name": name, "uid": 100 + len(name), "alliance": alliance, "villages": villages, "pop": pop, "bot": True,
            "attack_points": 0, "defence_points": 0, "troops": 700, "attack": 30000, "defence": 40000,
            "income": 29000, "banked_hours": 30.0, "age_s": 60}
def human(name, uid, alliance, pop, villages=1, seen=None, ap=0):
    r = {"name": name, "uid": uid, "alliance": alliance, "villages": villages, "pop": pop, "bot": False,
         "attack_points": ap, "defence_points": 0}
    if seen:
        r["seen"] = seen
    return r
BOARD = {"day": 21, "time": int(now), "gaps": [{"weight": 10, "bot": "AIBrennus", "text": "holds 62 hours of income in storage (1,700,780)"}],
         "rows": [human("Avenger", 22, "SOUTH", 3439, 6), human("Phoenixmod", 30, "SOUTH", 1940, 5, {"troops": 2056, "attack": 134672}, 5000),
                  bot("AIRoman", "NORTH"), bot("AIBot", "NORTH"), bot("AIMarius", "SOUTH", villages=2),
                  human("Silvanus", 40, "", 490), human("Caesar2k1", 41, "NORTH", 274), human("Bigfree", 42, "", 800, 2)],
         "best_human": {"name": "Avenger", "villages": 6, "pop": 3439},
         "threat": {"name": "Phoenixmod", "troops": 2056, "attack": 134672},
         "totals": {"bots": {"count": 3, "villages": 8, "pop": 3300, "troops": 2100},
                    "humans": {"count": 5, "villages": 15, "pop": 6943}}}
north = strategist.candidates(BOARD, "NORTH", 500, {"Phoenixmod": 6})
check("North may choose Phoenixmod, Avenger or Bigfree: the attacker first", [c["name"] for c in north] == ["Phoenixmod", "Avenger", "Bigfree"], [c["name"] for c in north])
south = strategist.candidates(BOARD, "SOUTH", 500, {})
check("South may choose only Bigfree: never a member, a bot or a player under 500", [c["name"] for c in south] == ["Bigfree"], [c["name"] for c in south])
check("the bot's alliance comes from the board", strategist.alliance_of(BOARD, "AIMarius") == "SOUTH" and strategist.alliance_of(BOARD, "Nobody") is None)

# --- the model's answer is checked against the list -------------------------------------------------------
o = strategist.choose(north, {"main_enemy": "Avenger", "reason": "The biggest rival."}, None, now)
check("a name on the list is taken", (o["main_enemy"], o["uid"], o["by"]) == ("Avenger", 22, "model"), o)
o = strategist.choose(north, {"main_enemy": "AIMarius", "reason": "x"}, None, now)
check("a bot's name is not an answer: the rule chooses the attacker", (o["main_enemy"], o["by"]) == ("Phoenixmod", "rule"), o)
o = strategist.choose(north, {"main_enemy": "Silvanus", "reason": "x"}, None, now)
check("a small player's name is not an answer either", o["main_enemy"] == "Phoenixmod" and o["by"] == "rule", o)
o = strategist.choose(north, {"main_enemy": "none", "reason": "Too strong for now."}, None, now)
check('"none" is an answer', o["main_enemy"] is None and o["uid"] is None and o["by"] == "model", o)
o = strategist.choose(south, None, None, now)
check("no answer and nobody attacked: nobody", o["main_enemy"] is None and o["by"] == "rule", o)
old = {"main_enemy": "Avenger", "uid": 22, "reason": "The biggest rival.", "time": now - 7 * 3600, "chosen": now - 7 * 3600}
o = strategist.choose(north, None, old, now)
check("no answer: yesterday's choice stays for a day", o["main_enemy"] == "Avenger" and o["chosen"] == int(now - 7 * 3600), o)
o = strategist.choose(north, None, {**old, "chosen": now - 25 * 3600}, now)
check("  and then the rule chooses", o["main_enemy"] == "Phoenixmod", o)

# --- maybe_objectives ----------------------------------------------------------------------------------------
w = root / "world"; w.mkdir()
(w / "scoreboard.json").write_text(json.dumps(BOARD))
asked = []
def ask(messages, schema):
    asked.append((messages, schema))
    return {"main_enemy": "Phoenixmod", "reason": "He attacked the alliance six times."}
line = strategist.maybe_objectives(w, "AIRoman", 500, {"Phoenixmod": 6}, ask,
                                   lambda uid: {"81602": [-2, -3], "82002": [-1, -4]}, "1", now)
check("North's bot asks the model and writes the objective", line and "Phoenixmod" in line and len(asked) == 1, line)
check("  the question lists only the allowed names", asked[0][1]["properties"]["main_enemy"]["enum"] == ["Phoenixmod", "Avenger", "Bigfree", "none"])
check("  and says what the alliance has", "AIRoman: 3 villages" in asked[0][0][1]["content"] and "AIMarius" not in asked[0][0][1]["content"])
e = strategist.main_enemy(w, "AIBot", now)
check("every North bot has that main enemy, with his villages", e == {"name": "Phoenixmod", "uid": 30, "villages": {"81602": [-2, -3], "82002": [-1, -4]}}, e)
check("a South bot does not", strategist.main_enemy(w, "AIMarius", now) is None)
check("no second question within six hours", strategist.maybe_objectives(w, "AIBot", 500, {}, ask, None, "1", now + 3600) is None and len(asked) == 1)
check("the objective is dropped after a day without a new one", strategist.main_enemy(w, "AIBot", now + 25 * 3600) is None)
line = strategist.maybe_objectives(w, "AIMarius", 500, {}, lambda m, s: None, None, "2", now)
check("South: the model does not answer, nobody attacked: nobody, by rule", line and "nobody" in line and strategist.main_enemy(w, "AIMarius", now) is None, line)
data = json.loads((w / "objectives.json").read_text())
check("  and the model is asked again in half an hour, not in six",
      strategist.OBJ_EVERY_S - (now - data["alliances"]["SOUTH"]["time"]) <= strategist.RETRY_S + 1)
check("both alliances are in the file", set(data["alliances"]) == {"NORTH", "SOUTH"}, list(data["alliances"]))
stale = root / "stale"; stale.mkdir()
(stale / "scoreboard.json").write_text(json.dumps({**BOARD, "time": int(now - 5 * 3600)}))
check("an old scoreboard: no question", strategist.maybe_objectives(stale, "AIRoman", 500, {}, ask, None, "1", now) is None and len(asked) == 1)

# --- the main enemy in Army.strikes ---------------------------------------------------------------------------
class Client:
    user = "AIRoman"
    def __init__(self): self.sent = []
    def select_village(self, vid): pass
    def send_army(self, x, y, c, slots, **kw):
        self.sent.append({"xy": (x, y), "c": c, "slots": dict(slots), **kw})
        return {"ok": True, "travel": 600, "error": None}
    def send_message(self, *a): pass
def army(world, enemy=None, bots=("AIBot", "AIRoman")):
    d = root / world / "state"
    d.mkdir(parents=True)
    if enemy:
        (root / world / "objectives.json").write_text(json.dumps({"alliances": {"NORTH": {
            "main_enemy": enemy[0], "uid": enemy[1], "time": now, "bots": ["AIRoman", "AIBot"],
            "villages": {"81602": [-2, -3], "82002": [-1, -4]}}}}))
    h = Hostiles(d, set(bots))
    h.observe({"alliance": {"id": 1, "name": "NORTH"}, "incoming": [],
               "members": [{"uid": 8, "name": "AIBot", "bot": True}, {"uid": 10, "name": "AIRoman", "bot": True},
                           {"uid": 41, "name": "Caesar2k1"}]})
    c = Client()
    return c, Army(c, 1, d, h, False)
def village(troops):
    return [{"id": 1, "name": "AIRoman's village",
             "state": {"troops": troops, "incoming": {"attacks": 0, "first_in": None},
                       "buildings": {39: {"name": "Rally Point", "level": 7}}, "queue": [], "fields": {},
                       "resources": {k: {"prod": 100} for k in ("wood", "clay", "iron", "crop")}}}]
plan = planmod.validate({})
coords = {1: (9, 7)}
home = {3: 276, 4: 40, 7: 18}

c, a = army("s0")
check("nobody attacked, no objective: nothing is sent", a.strikes(village(dict(home)), coords, plan, "AIRoman", set(), {}) == [] and c.sent == [])
c, a = army("s1", ("Phoenixmod", 30))
a.strikes(village(dict(home)), coords, plan, "AIRoman", set(), {})
check("nobody attacked, Phoenixmod is the main enemy: scouts go to both his villages",
      sorted(s["xy"] for s in c.sent) == [(-2, -3), (-1, -4)] and all(s.get("spy") == 1 for s in c.sent), c.sent)
check("  with the bigger party sent at a repeat attacker", all(s["slots"] == {4: 9} for s in c.sent), [s["slots"] for s in c.sent])
c, a = army("s2", ("Phoenixmod", 30))
a.data["scouted"]["81602"] = {"time": now - 60, "def_troops": {}, "info": ""}
a.data["scouted"]["82002"] = {"time": now - 60, "def_troops": {"73": 5000}, "info": ""}
a.strikes(village(dict(home)), coords, plan, "AIRoman", set(), {})
check("scouted empty: the whole army strikes that village; the defended one is left",
      [s["xy"] for s in c.sent] == [(-2, -3)] and c.sent[0]["slots"].get(3) == 276, c.sent)
check("  and the log says why", a.data["log"][-1]["text"].endswith("the alliance's main enemy"), a.data["log"][-1]["text"])
c, a = army("s2b", ("Phoenixmod", 30))
a.data["scouted"]["81602"] = {"time": now - 60, "def_troops": {"73": 5000}, "info": ""}
a.data["scouted"]["82002"] = {"time": now - 60, "def_troops": {"73": 5000}, "info": ""}
a.strikes(village(dict(home)), coords, plan, "AIRoman", set(), {})
check("both defended: no strike, a joint strike is proposed", c.sent == [] and any("proposed a joint strike" in e["text"] for e in a.data["log"]), [e["text"] for e in a.data["log"]])
c, a = army("s3", ("AIBot", 8))
check("a bot is never the main enemy, whatever the file says", a.strikes(village(dict(home)), coords, plan, "AIRoman", set(), {}) == [] and c.sent == [])
c, a = army("s4", ("Caesar2k1", 41))
check("nor a member of the own alliance", a.strikes(village(dict(home)), coords, plan, "AIRoman", set(), {}) == [] and c.sent == [])
c, a = army("s5", ("Phoenixmod", 30))
far = {1: (60, 60)}
check("out of reach (30 tiles): nothing is sent", a.strikes(village(dict(home)), far, plan, "AIRoman", set(), {}) == [] and c.sent == [])

# --- the daily review -----------------------------------------------------------------------------------------
(w / "state").mkdir()
(w / "state" / "status.json").write_text(json.dumps({"account": "AIRoman", "army": {"log": [
    {"time": int(now - 600), "text": "Phoenixmod's village (-2|-3) is too strong to strike now (defence ~155238, our attack 5800)"},
    {"time": int(now - 3 * 86400), "text": "an old line"}]}}))
(w / "scoreboard-history.jsonl").write_text(json.dumps({"day": 20, "time": int(now - 86400),
    "players": {"AIRoman": [2, 1000, 0, 0], "Avenger": [5, 3200, 0, 0], "Phoenixmod": [5, 1900, 4000, 0]},
    "bots": {"AIRoman": {"troops": 900, "attack": 1, "defence": 1, "banked_hours": 20, "income": 1}}}) + "\n")
seen = []
def write(messages, schema):
    seen.append(messages)
    return {"headline": "The bots still bank their income.", "went_wrong": ["AIBrennus holds 62 hours of income."] * 7,
            "do_next": ["Watch the troop queues."], "extra": 1}
line = strategist.maybe_review(w, [w / "state"], write, now)
facts = seen[0][1]["content"]
check("the review is written once a day", line and line.startswith("review of day 21"), line)
check("  the model reads the gaps, the change since yesterday, the objective and the army log",
      "AIBrennus: holds 62 hours" in facts and "AIRoman (NORTH): 3 villages (+1)" in facts and "700 troops (-200)" in facts
      and "NORTH: main enemy: Phoenixmod" in facts and "too strong to strike now" in facts and "an old line" not in facts
      and "attack points 5,000 (+1,000)" in facts)
r = json.loads((w / "review.json").read_text())
check("  at most five points each, nothing else kept", r["day"] == 21 and len(r["went_wrong"]) == 5 and r["do_next"] == ["Watch the troop queues."] and "extra" not in r, r)
check("  no second review for the same day", strategist.maybe_review(w, [w / "state"], write, now + 7200) is None and len(seen) == 1)
check("  one line in reviews.jsonl", len((w / "reviews.jsonl").read_text().splitlines()) == 1)
check("an answer without a headline is not a review", strategist.clean_review({"went_wrong": ["x"]}) is None and strategist.clean_review("text") is None)
w2 = root / "world2"; w2.mkdir()
(w2 / "scoreboard.json").write_text(json.dumps(BOARD))
def broken(messages, schema): raise ValueError("no JSON")
strategist._tried.clear()
check("the model fails: no review, no file, no error", strategist.maybe_review(w2, [], broken, now) is None and not (w2 / "review.json").exists())
check("  and no new attempt for half an hour", strategist.maybe_review(w2, [], write, now + 600) is None and len(seen) == 1)

# --- maybe_run: the PC is asked only when there is work, and a busy PC means the rule -----------------------
strategist._tried.clear()
w3 = root / "world3"; w3.mkdir()
(w3 / "scoreboard.json").write_text(json.dumps(BOARD))
idle_calls = []
def busy():
    idle_calls.append(1)
    return False, "PC busy: game"
lines = strategist.maybe_run(w3, [], "AIRoman", 500, {"Phoenixmod": 6}, write, busy, None, "1", now)
check("PC busy: the main enemy is chosen by rule, no review, the model is not asked",
      len(lines) == 1 and "by rule" in lines[0] and "Phoenixmod" in lines[0] and len(seen) == 1 and len(idle_calls) == 1, lines)
check("nothing to do: the PC is not even checked", strategist.maybe_run(w, [], "AIBot", 500, {}, write, busy, None, "1", now + 60) == [] and len(idle_calls) == 1)

print("ALL OK" if ok else "SOME FAILED")
