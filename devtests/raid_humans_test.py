"""Raids on the big human players (raid.kind_of / plan_raids with `big_players`), offline.

python devtests/raid_humans_test.py
"""
import json, pathlib, tempfile, time
from travbot import raid, scoreboard, plan as planmod

ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

now = time.time()
root = pathlib.Path(tempfile.mkdtemp())
(root / "state").mkdir()
board = {"time": now - 600, "rows": [{"name": "Avenger", "bot": False, "pop": 3439}, {"name": "Phoenixmod", "bot": False, "pop": 1940},
                                     {"name": "AISulla", "bot": True, "pop": 1066}, {"name": "Silvanus", "bot": False, "pop": 490},
                                     {"name": "Caesar2k1", "bot": False, "pop": 274}]}
(root / "scoreboard.json").write_text(json.dumps(board))
big = scoreboard.big_humans(root, 500, now=now)
check("big humans: 500 population and more, never a bot", big == {"Avenger", "Phoenixmod"}, big)
check("  an old board names nobody", scoreboard.big_humans(root, 500, now=now + 7 * 3600) == set())
check("  no board names nobody", scoreboard.big_humans(pathlib.Path(tempfile.mkdtemp()), 500) == set())

book = raid.RaidBook(root / "state")
def v(key, x, y, owner, alliance, pop=300, since=now - 3600):
    book.data["villages"][key] = {"x": x, "y": y, "name": owner + " village", "owner": owner, "alliance": alliance,
                                  "tribe": 1, "pop": pop, "since": since, "seen": now}
v("1", 1, 0, "Avenger", "SOUTH"); v("2", 2, 0, "Silvanus", None); v("3", 3, 0, "AISulla", "SOUTH")
v("4", 4, 0, "Caesar2k1", "NORTH"); v("5", 5, 0, "Sleeper", None, since=now - 5 * 86400)
v("6", 6, 0, "AISulla", "SOUTH", since=now - 5 * 86400)
cfg = {**planmod.validate({})["raid"], "big_players": big, "bots": {"AISulla", "AIRoman"}}
kinds = {k: book.kind_of(k, cfg, "AIRoman", set(), "NORTH", now) for k in "123456"}
check("Avenger (South, 3,439): a target for a North bot", kinds["1"] == "active", kinds)
check("Silvanus (490): left alone", kinds["2"] is None)
check("a South bot: never, also when its population has stood still", kinds["3"] is None and kinds["6"] is None)
check("a member of the own alliance: never", kinds["4"] is None)
check("an inactive player: as before", kinds["5"] == "inactive")
plain = planmod.validate({})["raid"]
check("without the list nothing changes: no active player is a target", book.kind_of("1", plain, "AIRoman", set(), "NORTH", now) is None)
t = [x for x in book.plan_raids((0, 0), cfg, "AIRoman", set(), "NORTH", now) if x["key"] == "1"]
check("first a look: scout", t and t[0]["action"] == "scout", t)
book.data["targets"]["1"] = {"scouted": now - 3600, "defended": False}
t = [x for x in book.plan_raids((0, 0), cfg, "AIRoman", set(), "NORTH", now) if x["key"] == "1"]
check("nobody was home an hour ago: raid", t and t[0]["action"] == "raid", t)
book.data["targets"]["1"] = {"scouted": now - 7 * 3600, "defended": False}
t = [x for x in book.plan_raids((0, 0), cfg, "AIRoman", set(), "NORTH", now) if x["key"] == "1"]
check("the look is seven hours old: scout again first", t and t[0]["action"] == "scout", t)
book.data["targets"]["1"] = {"scouted": now - 3600, "defended": True, "blocked_until": now + 86400}
t = [x for x in book.plan_raids((0, 0), cfg, "AIRoman", set(), "NORTH", now) if x["key"] == "1"]
check("defenders at home: left alone for the block time", t == [], t)
print("ALL OK" if ok else "SOME FAILED")
