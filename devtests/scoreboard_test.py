"""The scoreboard (travbot/scoreboard.py and the /scoreboard page), offline: no game, no network.

python devtests/scoreboard_test.py
"""
import json, logging, pathlib, tempfile, time

from travbot import scoreboard, web, world
from travbot.unitstats import STATS

logging.disable(logging.CRITICAL)
ok = True
def check(what, good, shown=""):
    global ok
    ok &= bool(good)
    print("OK  " if good else "FAIL", what, shown)

now = time.time()

def table(tid, rows, points=False):
    body = ""
    for i, (name, uid, ally, pop, vil, po) in enumerate(rows, 1):
        al = f'<td class="al"><a href="allianz.php?aid=1">{ally}</a></td>' if ally else '<td class="al">-</td>'
        body += (f'<tr><td class="ra tz-rank"><span>{i}</span></td><td class="pla"><a href="spieler.php?uid={uid}">{name}</a></td>'
                 + ("" if points else al) + f'<td class="pop">{pop:,}</td><td class="vil">{vil}</td>'
                 + (f'<td class="po">{po:,}</td>' if points else "") + '</tr>')
    return (f'<table id="{tid}"><thead><tr><th colspan="5">The largest players</th></tr>'
            f'<tr><td></td><td>Player</td><td>Population</td></tr></thead><tbody>{body}</tbody></table>')

PLAYERS = [("Etruscans", 3, None, 20221, 113, 0), ("Avenger", 19, "SOUTH", 3374, 6, 0), ("Phoenixmod", 30, "SOUTH", 1910, 5, 0),
           ("AIRoman", 10, "NORTH", 1250, 3, 0), ("AITeuton", 9, "NORTH", 990, 2, 0), ("Farm1", 40, None, 513, 1, 0),
           ("Newcomer", 41, None, 84, 1, 0)]
ATT = [("Phoenixmod", 30, None, 1910, 5, 25122), ("AIRoman", 10, None, 1250, 3, 1400)]
DEF = [("AIRoman", 10, None, 1250, 3, 900)]

rows = scoreboard.parse_ranking(table("player", PLAYERS))
check("ranking: every row with name, uid, alliance, population and villages",
      len(rows) == 7 and rows[1] == {"rank": 2, "name": "Avenger", "uid": 19, "alliance": "SOUTH", "pop": 3374, "villages": 6, "points": None}, rows[1])
check("  no alliance -> None", rows[6]["alliance"] is None)
rows = scoreboard.parse_ranking(table("player_off", ATT, points=True))
check("attackers: points", rows[0]["points"] == 25122 and rows[0]["alliance"] is None, rows[0])

class Client:
    def __init__(self): self.asked = []
    def get(self, url):
        self.asked.append(url)
        if "rank=1" not in url.split("&")[-1] or not url.endswith("rank=1"):
            return table("player", [])
        return table("player", PLAYERS) if "id=1&" in url else table("x", ATT if "id=31" in url else DEF, points=True)

c = Client()
r = scoreboard.read_rankings(c)
check("read: players, attack and defence points; a short page ends the paging",
      len(r["players"]) == 7 and r["attack"] == {"Phoenixmod": 25122, "AIRoman": 1400} and r["defence"] == {"AIRoman": 900}
      and c.asked == ["statistiken.php?id=1&rank=1", "statistiken.php?id=31&rank=1", "statistiken.php?id=32&rank=1"], c.asked)

def res(amount, prod, cap=400000):
    return {k: {"amount": amount, "cap": cap, "prod": prod} for k in ("wood", "clay", "iron", "crop")}
roman = {"account": "AIRoman", "tribe": 1, "updated": now - 60, "villages": [
    {"troops": {"Hastatus": 179, "Princeps": 21, "Cataphract": 200, "Funditor": 15}, "resources": res(330000, 8000)},
    {"troops": {"Hastatus": 70}, "resources": res(21000, 900, 31000)}]}
teuton = {"account": "AITeuton", "tribe": 2, "updated": now - 3 * 3600, "villages": [
    {"troops": {"Clubman": 70, "Axeman": 418}, "resources": res(9000, 8000)}]}
n = scoreboard.bot_numbers(roman, now)
check("a bot's own numbers: 485 troops, income 26,700, 39 hours of it in storage",
      n["troops"] == 485 and n["income"] == 26700 and n["stock"] == 1053000 and n["banked_hours"] == 39.4
      and n["attack"] == 179 * 41 + 70 * 41 + 21 * 65 + 200 * 185 + 15 * STATS[202]["atk"], n)

PHOENIX = {"71": 31, "72": 3, "73": 727, "75": 746, "76": 17, "77": 23, "271": 509}
b = scoreboard.build(r, {"AIRoman": roman, "AITeuton": teuton}, {"30": PHOENIX}, 21, now)
names = [x["name"] for x in b["rows"]]
check("board: Etruscans and farm accounts are not players; sorted by population",
      names == ["Avenger", "Phoenixmod", "AIRoman", "AITeuton", "Newcomer"], names)
check("best human: Avenger", b["best_human"] == {"name": "Avenger", "villages": 6, "pop": 3374}, b["best_human"])
check("threat: the army Phoenixmod has shown", b["threat"]["name"] == "Phoenixmod" and b["threat"]["troops"] == 2056, b["threat"])
texts = [(g["bot"], g["text"]) for g in b["gaps"]]
def has(bot, part): return any(bb == bot and part in t for bb, t in texts)
check("gap: AIRoman holds 39 hours of income", has("AIRoman", "holds 39 hours of income"), texts)
check("gap: AIRoman 3 villages, Avenger has 6", has("AIRoman", "3 villages, Avenger has 6"))
check("gap: AIRoman population 1,250, Avenger has 3,374", has("AIRoman", "population 1,250, Avenger has 3,374"))
check("gap: AIRoman's defence is below the attack Phoenixmod has shown", has("AIRoman", "Phoenixmod has shown"))
check("gap: AITeuton has not reported for 180 minutes, and it comes first", b["gaps"][0]["bot"] == "AITeuton" and "180 minutes" in b["gaps"][0]["text"], b["gaps"][0])
check("no gap for banking where a bot holds one hour of income", not has("AITeuton", "hours of income"))
check("totals", b["totals"]["bots"] == {"count": 2, "villages": 5, "pop": 2240, "troops": 973} and b["totals"]["humans"]["count"] == 3, b["totals"])

# --- files and the page ---------------------------------------------------------------------------------
root = pathlib.Path(tempfile.mkdtemp())
for name, st in (("state", roman), ("state-teuton", teuton)):
    (root / name).mkdir()
    (root / name / "status.json").write_text(json.dumps(st), encoding="utf-8")
    (root / name / "bot-account.json").write_text("{}", encoding="utf-8")
dirs = [root / "state", root / "state-teuton"]
c = Client()
first = scoreboard.maybe_refresh(c, root, dirs, {"30": PHOENIX}, 21, now)
check("first call: board and one history line written",
      first and (root / "scoreboard.json").is_file() and len(scoreboard.read_history(root)) == 1)
c2 = Client()
check("again within the hour: nothing read, nothing written", scoreboard.maybe_refresh(c2, root, dirs, {}, 21, now + 600) is None and c2.asked == [])
again = scoreboard.maybe_refresh(Client(), root, dirs, {}, 21, now + 4000)
check("after an hour: a new board, still one history line for the day", again and len(scoreboard.read_history(root)) == 1)
roman["villages"][0]["troops"]["Hastatus"] = 400
PLAYERS[3] = ("AIRoman", 10, "NORTH", 1400, 4, 0)
(root / "state" / "status.json").write_text(json.dumps(roman), encoding="utf-8")
nxt = scoreboard.maybe_refresh(Client(), root, dirs, {}, 22, now + 90000)
check("next day: a second history line", nxt and [h["day"] for h in scoreboard.read_history(root)] == [21, 22])
check("previous: day 21 for day 22, none for day 21", scoreboard.previous(root, 22)["day"] == 21 and scoreboard.previous(root, 21) is None)
page = web.render_scoreboard(root, "")
check("page: every player, the gaps, and the change since yesterday (+1 village, +150 population, +221 troops)",
      all(x in page for x in ("Avenger", "Phoenixmod", "<b>AIRoman</b>", "Gaps, worst first", "+1</span>", "+150</span>", "+221</span>")), len(page))
check("page without a board: says so", "No scoreboard yet" in web.render_scoreboard(pathlib.Path(tempfile.mkdtemp()), ""))

check("world: relics on day 30, Wonder on day 50 (the game's settings)",
      (world.RELICS_DAY, world.WONDER_DAY) == (30, 50) and world.phase(29) == "growth" and world.phase(30) == "relics" and world.phase(50) == "wonder")
print("ALL OK" if ok else "SOME FAILED")
