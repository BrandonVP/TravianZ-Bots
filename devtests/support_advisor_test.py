"""Dry-run: Wonder/relic support with a simulated alliance Wonder (read-only). The advisor prompt this also
tried is gone: the model writes no plans since 2026-12-13 (travbot/strategist.py, devtests/strategist_test.py)."""
import copy, json, logging, os, pathlib, sys, time
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
from travbot.client import GameClient
from travbot import plan as planmod
from travbot.main import Bot, _alliance_summary
from travbot.advisor import Advisor
from travbot.diplomacy import Diplomacy, template_letter
d = pathlib.Path(sys.argv[1]).resolve()
acc = json.loads((d / "bot-account.json").read_text())
c = GameClient("http://192.168.68.205/dev", acc["user"], acc["pw"])
bot = Bot(c, int(acc["tribe"]), d, 6, True, Diplomacy(d, acc["user"], lambda k, ctx: template_letter(k, ctx)))
plan = planmod.validate({})
bot.tick({**plan})
bot.humans.refresh(c)
feed = copy.deepcopy(bot.humans.ally)
br = next(m for m in feed["members"] if m["name"] == "Brandon")
br["villages"][0].update(ww=True, ww_level=12)
br["villages"][1]["relics"] = [{"type": 2, "size": 1, "active": True, "name": "test relic"}]
print("wonders:", [(v["name"], v["x"], v["y"]) for v in br["villages"] if v.get("ww")])
for a in bot.support.step(bot.last_seen, bot.coords, plan, feed, natars_attacking=True):
    print("  support:", a["village"], "->", a["name"], "|", a["reason"])
