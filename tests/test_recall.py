"""Reinforcements go home once the village they defend has been quiet (Bot.recall, 2026-12-18)."""
import json
import pathlib
import tempfile
import time
import unittest

from travbot import parse
from travbot.client import tile_id, wref_xy
from travbot.main import Bot, RECALL_CHECK_S

# the Rally Point overview as Templates/Build/16.tpl draws it: own troops, reinforcements to me (a2b.php?w=),
# troops in other villages (a2b.php?r=, first link = the village defended), troops in an oasis (first link =
# the player)
RALLY = """
<h3 class="tz-rp-h">Troops in the village</h3>
<div class="tz-tcard"><div class="tz-tcard-head"><span class="tz-tcard-title"><a href="karte.php?d=1000&amp;c=aa">Home</a></span>
<span class="tz-tcard-sub"><a href="spieler.php?uid=5">Own troops</a></span></div>
<div class="tz-tcard-units"><span class="tz-tu"><img class="unit u81"><b>40</b><small>Hoplite</small></span></div></div>
<div class="tz-tcard"><div class="tz-tcard-head"><span class="tz-tcard-title"><a href="karte.php?d=2000&amp;c=bb">Friend</a></span>
<span class="tz-tcard-sub"><a href="spieler.php?uid=9">Ally troops</a></span></div>
<div class="tz-tcard-units"><span class="tz-tu"><img class="unit u21"><b>7</b></span></div>
<a class="tz-rp-btn" href="a2b.php?w=77">Send back</a></div>
<h3 class="tz-rp-h">Troops in other village <span class="tz-rp-count">2</span></h3>
<div class="tz-tcard"><div class="tz-tcard-head"><span class="tz-tcard-title"><a href="karte.php?d=1000&amp;c=aa">Home</a></span>
<span class="tz-tcard-sub"><a href="karte.php?d=%(far)d&amp;c=cc">Reinforcement to Tut54's village</a></span></div>
<div class="tz-tcard-units"><span class="tz-tu"><img class="unit u81"><b>1,250</b></span>
<span class="tz-tu"><img class="unit u83"><b>30</b></span></div>
<a class="tz-rp-btn" href="a2b.php?r=501">Send back</a></div>
<div class="tz-tcard"><div class="tz-tcard-head"><span class="tz-tcard-title"><a href="karte.php?d=1000&amp;c=aa">Home</a></span>
<span class="tz-tcard-sub"><a href="karte.php?d=%(ww)d&amp;c=dd">Reinforcement to Wonder</a></span></div>
<div class="tz-tcard-units"><span class="tz-tu"><img class="unit u81"><b>200</b></span>
<span class="tz-tu"><img class="unit uhero"><b>1</b></span></div>
<a class="tz-rp-btn" href="a2b.php?r=502">Send back</a></div>
<h3 class="tz-rp-h">Troops in oasis</h3>
<div class="tz-tcard"><div class="tz-tcard-head"><span class="tz-tcard-title"><a href="karte.php?d=3000&amp;c=ee">Oasis</a></span>
<span class="tz-tcard-sub"><a href="spieler.php?uid=5">Me troops</a> from <a href="karte.php?d=1000&amp;c=aa">Home</a></span></div>
<div class="tz-tcard-units"><span class="tz-tu"><img class="unit u81"><b>9</b></span></div>
<a class="tz-rp-btn" href="a2b.php?r=503">Send back</a></div>
"""
FAR, WW = tile_id(12, -7), tile_id(-3, 4)


class ParseStationed(unittest.TestCase):
    def test_only_troops_in_other_villages(self):
        rows = parse.parse_stationed(RALLY % {"far": FAR, "ww": WW})
        self.assertEqual(rows, [{"id": 501, "at": FAR, "units": {81: 1250, 83: 30}},
                                {"id": 502, "at": WW, "units": {81: 200}}])

    def test_wref_round_trip(self):
        for x, y in ((0, 0), (12, -7), (-200, 200), (200, -200), (-3, 4)):
            self.assertEqual(wref_xy(tile_id(x, y)), (x, y))


class FakeClient:
    def __init__(self, rows):
        self.rows = rows
        self.sent_back, self.selected, self.reads = [], [], 0

    def select_village(self, vid):
        self.selected.append(vid)

    def stationed(self):
        self.reads += 1
        return [r for r in self.rows if r["id"] not in self.sent_back]

    def send_back(self, enforce_id):
        self.sent_back.append(enforce_id)
        return True


class Humans:
    def __init__(self, feed):
        self.ally = feed


def make_bot(tmp, rows, feed):
    bot = Bot.__new__(Bot)
    bot.client = FakeClient(rows)
    bot.dry_run = False
    bot.state_dir = pathlib.Path(tmp)
    bot.humans = Humans(feed)
    bot.recall_checked = 0.0
    bot.recall_state = None
    bot.vname = ""
    return bot


PLAN = {"defense": {"recall_quiet_hours": 6}}
VILLAGES = [{"id": 1000, "name": "Home", "state": {"buildings": {39: {"name": "Rally Point", "level": 1}}, "queue": []}}]


def feed(incoming=(), ww=None):
    members = [{"name": "Tut54", "villages": [{"wref": FAR, "x": 12, "y": -7, "name": "t"}]}]
    if ww:
        members.append({"name": "Builder", "villages": [{"wref": ww, "x": -3, "y": 4, "name": "w", "ww": 1}]})
    return {"incoming": list(incoming), "members": members}


class Recall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rows = [{"id": 501, "at": FAR, "units": {81: 1250}}, {"id": 502, "at": WW, "units": {81: 200}}]

    def tearDown(self):
        self.tmp.cleanup()

    def run_recall(self, bot):
        return bot.recall(VILLAGES, PLAN)

    def test_quiet_village_troops_go_home_wonder_garrison_stays(self):
        bot = make_bot(self.tmp.name, self.rows, feed(ww=WW))
        acts = self.run_recall(bot)
        self.assertEqual(bot.client.sent_back, [501])
        self.assertEqual([a["action"] for a in acts], ["recall"])

    def test_attack_on_its_way_keeps_them(self):
        bot = make_bot(self.tmp.name, self.rows, feed([{"to": FAR, "arrives": time.time() + 900}], ww=WW))
        self.run_recall(bot)
        self.assertEqual(bot.client.sent_back, [])

    def test_waits_the_quiet_hours_after_an_attack(self):
        now = time.time()
        bot = make_bot(self.tmp.name, self.rows, feed([{"to": FAR, "arrives": now - 600}], ww=WW))
        bot.humans.ally["incoming"] = []   # it landed: noted, no longer coming
        bot.recall_state = {"last_attack": {str(FAR): now - 2 * 3600}}
        self.run_recall(bot)
        self.assertEqual(bot.client.sent_back, [])
        # 7 hours later it is quiet enough
        bot.recall_state["last_attack"][str(FAR)] = now - 7 * 3600
        bot.recall_checked = 0.0
        self.run_recall(bot)
        self.assertEqual(bot.client.sent_back, [501])

    def test_attack_noted_between_rally_point_reads(self):
        now = time.time()
        bot = make_bot(self.tmp.name, self.rows, feed(ww=WW))
        bot.recall_checked = now   # Rally Points read a moment ago: this tick only notes the feed
        bot.humans.ally["incoming"] = [{"to": FAR, "arrives": now - 60}]
        self.run_recall(bot)
        self.assertEqual(bot.client.reads, 0)
        bot.humans.ally["incoming"] = []
        bot.recall_checked = now - RECALL_CHECK_S - 1
        self.run_recall(bot)
        self.assertEqual(bot.client.sent_back, [])   # the attack a minute ago still counts
        saved = json.loads((pathlib.Path(self.tmp.name) / "recall.json").read_text(encoding="utf-8"))
        self.assertIn(str(FAR), saved["last_attack"])

    def test_recent_reinforcement_counts_as_an_attack(self):
        x, y = wref_xy(FAR)
        (pathlib.Path(self.tmp.name) / "reinforce.json").write_text(json.dumps({f"{x}|{y}": time.time() - 3600}))
        bot = make_bot(self.tmp.name, self.rows, feed(ww=WW))
        self.run_recall(bot)
        self.assertEqual(bot.client.sent_back, [])

    def test_off_and_hourly(self):
        bot = make_bot(self.tmp.name, self.rows, feed(ww=WW))
        bot.recall(VILLAGES, {"defense": {"recall_quiet_hours": 0}})
        self.assertEqual(bot.client.reads, 0)
        bot.recall(VILLAGES, PLAN)
        bot.recall(VILLAGES, PLAN)
        self.assertEqual(bot.client.reads, 1)

    def test_no_feed_does_nothing(self):
        bot = make_bot(self.tmp.name, self.rows, None)
        self.assertEqual(bot.recall(VILLAGES, PLAN), [])
        self.assertEqual(bot.client.reads, 0)


if __name__ == "__main__":
    unittest.main()
