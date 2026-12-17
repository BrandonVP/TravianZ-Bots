"""Scouting by the numbers (2026-12-17): the game's scouting fight, the party sizes the bots choose, and where
a hostile player's army is expected.

    python -m unittest tests.test_scouting
"""
import json
import pathlib
import tempfile
import time
import unittest

from travbot import combat, plan as planmod
from travbot.army import Army
from travbot.intel import Hostiles
from tests.sim.game import scout_fight, World

PLAN = planmod.validate({})
CFG = PLAN["counter"]


class GameScoutFight(unittest.TestCase):
    """tests/sim/game.py against numbers worked out by hand from GameEngine/Battle.php."""

    def test_no_scouts_at_home_nothing_dies_and_nobody_notices(self):
        self.assertEqual(scout_fight(3, 0, {71: 500}, 0, 20, 7), (0, False))

    def test_more_defence_than_attack_all_die(self):
        # 31 Roman scouts with Armoury 9 behind a level 20 wall: 31 x 26.85 x 1.806 + 10 = 1,513 > 40 x 35
        self.assertEqual(scout_fight(40, 0, {4: 31}, 9, 20, 1), (40, True))

    def test_a_big_party_loses_fewer_scouts_not_just_a_smaller_share(self):
        losses = [scout_fight(n, 0, {74: 39}, 0, 16, 8)[0] for n in (60, 100, 200, 400)]
        self.assertEqual(losses, sorted(losses, reverse=True), losses)
        self.assertLess(losses[1], 30)   # 100 scouts get past Wardmire's 39 for about 21

    def test_bot_side_estimate_matches_the_game_without_wall_or_upgrades(self):
        for n, s in ((50, 10), (100, 39), (200, 150)):
            self.assertEqual(combat.scout_losses(n, s * 20), scout_fight(n, 0, {4: s}, 0, 0, 1)[0])


class PartySize(unittest.TestCase):

    def test_a_sized_party_stays_within_the_loss_it_was_sized_for(self):
        # sized on the careful guess (level 20 wall, Armoury level 9); the real village is no stronger
        for scouts in (5, 39, 116, 300):
            n = combat.scout_party(combat.scout_defence({74: scouts}), CFG["scout_max_loss"])
            dead, _ = scout_fight(n, 0, {74: scouts}, 9, 20, 8)
            self.assertLessEqual(dead, CFG["scout_max_loss"] * n + 1, (scouts, n, dead))   # one for rounding

    def test_wardmire_needs_well_under_two_hundred_not_three(self):
        n = combat.scout_party(combat.scout_defence({74: 39, 73: 531}), CFG["scout_max_loss"])
        self.assertTrue(100 <= n <= 200, n)

    def test_no_scouts_seen_means_no_scouting_defence(self):
        self.assertEqual(combat.scout_defence({71: 166, 73: 5}), 0)
        self.assertEqual(combat.scout_party(0, 0.2), 0)


class ArmyAtHome(unittest.TestCase):
    FORCE = {"73": 770, "75": 602, "76": 292}

    def test_the_army_counts_only_where_it_came_from(self):
        p = {"force": self.FORCE, "villages": {"81602": [-2, -3]}}
        self.assertEqual(combat.army_force(p, 81602), self.FORCE)
        self.assertIsNone(combat.army_force(p, 83606))

    def test_main_enemy_villages_do_not_count_as_where_the_army_lives(self):
        # army.strikes() merges the main enemy's villages into "villages" and keeps the real ones in "from"
        p = {"force": self.FORCE, "villages": {"81602": [-2, -3], "83606": [-3, -8]}, "from": {"81602": [-2, -3]}}
        self.assertIsNone(combat.army_force(p, 83606))
        self.assertIsNone(combat.army_force({**p, "from": {}}, 81602))


class Rules(unittest.TestCase):
    """Army.strikes() on a hand-made alliance: one bot, Phoenixmod hostile, his army last seen at Wardmire."""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.now = time.time()
        self.state = self.root / "state"
        self.state.mkdir()
        self.h = Hostiles(self.state, {"AIBot"})
        for move, t in ((1, self.now - 7200), (2, self.now - 60)):   # he attacked twice: all his villages count
            self.h.observe({"alliance": {"id": 1, "name": "NORTH"}, "members": [{"uid": 8, "name": "AIBot", "bot": True}],
                            "incoming": [{"moveid": move, "from_owner": 30, "from_name": "Phoenixmod", "from": 81602,
                                          "from_x": -2, "from_y": -3, "to_owner": 8, "to": 1, "kind": "attack",
                                          "arrives": t}]}, now=t)
        self.h.note_force(30, {"73": 770, "75": 602, "76": 292, "271": 1188})
        self.sent = []
        bot = self

        class Client:
            user = "AIBot"

            def select_village(self, vid):
                pass

            def send_army(self, x, y, c, slots, **kw):
                bot.sent.append({"xy": (x, y), "slots": dict(slots), **kw})
                return {"ok": True, "travel": 600, "error": None}

            def send_message(self, *a):
                pass
        self.army = Army(Client(), 3, self.state, self.h, False)
        self.map = {"81602": {"x": -2, "y": -3, "owner": "Phoenixmod"},
                    "83606": {"x": -3, "y": -8, "owner": "Phoenixmod"}}
        self.pop = {81602: 1168, 83606: 353}

    def village(self, scouts=0, offence=500):
        return [{"id": 1, "name": "AIBot's village",
                 "state": {"troops": {23: scouts, 22: offence, 24: 100}, "incoming": {"attacks": 0},
                           "buildings": {39: {"name": "Rally Point", "level": 10}}, "queue": []}}]

    def strike(self, **kw):
        return self.army.strikes(self.village(**kw), {1: (0, -5)}, PLAN, "AIBot", set(), self.pop,
                                 map_villages=self.map)

    def test_an_empty_village_he_did_not_attack_from_is_struck(self):
        self.army.data["scouted"]["83606"] = {"time": self.now - 60, "def_troops": {}, "info": ""}
        self.army.data["scouted"]["81602"] = {"time": self.now - 60, "def_troops": {}, "info": ""}
        self.strike(scouts=0)
        self.assertEqual([s["xy"] for s in self.sent], [(-3, -8)], self.sent)   # not Wardmire: his army lives there

    def test_no_party_smaller_than_needed(self):
        self.strike(scouts=40)   # nothing known: scout_first (100) needed
        self.assertEqual(self.sent, [])
        self.assertIn("needs 100 scouts", self.army.data["log"][-1]["text"])
        self.strike(scouts=250)
        self.assertEqual(sorted(s["slots"][3] for s in self.sent if s.get("spy")), [100, 100])

    def test_a_fortress_is_not_scouted_again(self):
        good = {"time": self.now - 3600, "def_troops": {21: 9000, 23: 30}, "info": ""}
        self.army.data["scouted"]["83606"] = {**good, "time": self.now - 7 * 3600, "good": good}
        self.h.note_army("AIBot", 50000, 300, self.now)
        data = json.loads(self.h.path.read_text())
        data["players"]["30"]["last"] = self.now - 86400   # his last attack was before that report
        self.h.path.write_text(json.dumps(data))
        self.army.data["scouted"]["81602"] = {"time": self.now - 60, "def_troops": {}, "info": ""}   # seen just now
        self.strike(scouts=300)
        self.assertEqual([x for x in self.sent if x.get("spy")], [])
        self.assertTrue(any("(-3|-8) is too strong for all our bots together" in e["text"] for e in self.army.data["log"]),
                        self.army.data["log"])

    def test_a_won_strike_counts_as_a_report(self):
        self.army.data["skip"]["83606"] = self.now + 3600
        bot = self

        def reports():
            return [{"id": 7, "topic": "AIBot's village attacks Rhodonvale"}]

        def detail(rid):
            return {"target": 83606, "sent": {22: 300}, "dead": {22: 4}, "def_troops": {71: 10}, "info": ""}
        self.army.c.reports, self.army.c.report_detail = reports, detail
        self.army.learn(["AIBot's village"])
        self.assertEqual(self.army.data["scouted"]["83606"]["def_troops"], {})
        self.assertEqual(self.h.scouting()["83606"]["def_troops"], {})

    def test_the_bot_with_the_biggest_army_keeps_the_scout_corps(self):
        self.h.note_army("AIOther", 10**6, 0, self.now)
        self.strike(scouts=0)
        self.assertFalse(self.army.scout_corps)
        self.assertEqual(self.army.targets(PLAN, "growth")[23], PLAN["army"]["scouts"] * (1 + self.army.threat))
        data = json.loads(self.h.path.read_text())
        data["armies"]["1"]["AIOther"]["time"] = self.now - 7 * 3600   # its record is old: not counted
        self.h.path.write_text(json.dumps(data))
        self.strike(scouts=0)
        self.assertTrue(self.army.scout_corps)
        self.assertEqual(self.army.targets(PLAN, "growth")[23], CFG["scout_corps"])


if __name__ == "__main__":
    unittest.main()
