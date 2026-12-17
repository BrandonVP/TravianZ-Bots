"""The NORTH bots' army against the 17 Dec world for four days of game time (tests/sim): what they send, what it
costs, what it does. Each test is a lesson from the live game; the limits are what the 17 Dec code reaches
with room to spare, and what the code before it did not (it lost 239 scouts here and struck nothing).

    python -m unittest tests.test_sim            (about half a minute)
    python tests/simulate.py --notes             (the same, printed, with the bots' log lines)
"""
import unittest

from travbot import plan as planmod
from tests.sim.runner import run

PLAN = planmod.validate({})
WARDMIRE, TIBIRIUS = 81602, 81205   # Phoenixmod's army village (he attacked from it); Avenger's capital


class FourDays(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run(days=4)
        cls.ev = cls.r.world.events
        cls.parties = [e for e in cls.ev if e["what"] == "scouted"]
        cls.battles = [e for e in cls.ev if e["what"] == "battle"]

    def test_the_bots_strike_back(self):
        # 13-17 Dec: Phoenixmod's three empty villages were 'too strong' (his one army counted in each): no strike
        self.assertGreaterEqual(len(self.battles), 10, self.r.summary())

    def test_every_strike_is_won(self):
        lost = [e for e in self.battles if not e["won"]]
        self.assertEqual(lost, [], self.r.summary())

    def test_no_single_bot_strike_into_an_army(self):
        self.assertFalse([e for e in self.battles if e["to"] in (WARDMIRE, TIBIRIUS)], self.r.summary())

    def test_few_scouts_die(self):
        # 13-17 Dec in the real game: 611 scouts lost, 558 of them at Tibirius in parties of 3 to 40
        self.assertLessEqual(sum(e["dead"] for e in self.parties), 120, self.r.summary())

    def test_no_small_parties(self):
        small = [e for e in self.parties if e["sent"] < PLAN["counter"]["scout_min"]]
        self.assertEqual(small, [])

    def test_a_guarded_village_is_scouted_once_or_twice_not_fifty_times(self):
        self.assertLessEqual(len([e for e in self.parties if e["to"] == TIBIRIUS]), 2, self.r.summary())

    def test_one_village_is_not_struck_by_several_bots_at_once(self):
        # 17 Dec, first sim on the live records: four bots struck one empty village within 15 minutes
        sent = sorted((e["to"], e["time"]) for e in self.ev if e["what"] == "sent" and e["kind"] == "attack")
        close = [(a, b) for a, b in zip(sent, sent[1:]) if a[0] == b[0] and b[1] - a[1] < 3 * 3600]
        self.assertEqual(close, [], self.r.summary())

    def test_few_alarms(self):
        # every party and every strike shows as an attack on the player's page; 80 in four days before the
        # strike reports counted as reports and the day's used-up strikes stopped the six-hourly parties
        self.assertLessEqual(self.r.totals()["alarms"], 60, self.r.summary())


class ArmyOutRaiding(unittest.TestCase):
    """13 Dec: the bots scouted Phoenixmod's village while his army was out raiding, saw it empty and struck;
    the army came home first and 1,550 attack troops died. His army must be expected at home."""

    def test_no_strike_into_the_army_that_comes_home(self):
        def setup(world):
            world.away(WARDMIRE, 3 * 3600)   # every soldier of Wardmire is out for three hours
        r = run(days=1, setup=setup)
        lost = [e for e in r.world.events if e["what"] == "battle" and e["to"] == WARDMIRE]
        self.assertEqual(lost, [], r.summary())


if __name__ == "__main__":
    unittest.main()
