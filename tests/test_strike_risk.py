"""Strikes and the help the defender gets (2026-12-18), the battle report's defender count, and NPC trades
while the builders are busy.

    python -m unittest tests.test_strike_risk

On 18 Dec AILucius's joint strike on Phoenixmod's capital met defenders that AISulla and AIAlaric sent after
it left: all 603 died. The bots now learn from each landed operation how much help a player got, count half of
it, and still take a chance now and then (Brandon: no "100% guarantee", or the war stalls).
"""
import json
import pathlib
import tempfile
import time
import unittest
from types import SimpleNamespace

from travbot import combat, ops, parse, plan as planmod
from travbot import main as mainmod

PLAN = planmod.validate({})
NOW = time.time()
W = {3: 600, 5: 500}   # a Roman wave: 594 Princeps + 514 Eques was AILucius's, about 102,000 attack


def report_html(defender_tables, attacker=((3, 594, 314), (5, 514, 253))):
    """A battle report as Templates/Notice/1.tpl writes it, with its unclosed Troops row."""
    def table(head, tribe, rows, attrs):
        units = "".join(f'<td><img class="unit u{(tribe - 1) * 10 + i}" /></td>' for i in range(1, 11))
        troops = ["0"] * 10
        dead = ["0"] * 10
        for u, n, d in rows:
            troops[(u - 1) % 10], dead[(u - 1) % 10] = str(n), str(d)
        return (f'<table {attrs}><thead><tr><td class="role">x</td><td>{head}</td></tr></thead>'
                f'<tbody class="units"><tr><td>&nbsp;</td>{units}'
                f'</tr><tr><th>Troops</th>' + "".join(f"<td>{c}</td>" for c in troops)
                + '<tr><th>Casualties</th>' + "".join(f"<td>{c}</td>" for c in dead) + '</tr></tbody></table>')
    html = table('<a href="spieler.php?uid=11">AILucius</a> <a href="karte.php?d=75191">v</a>', 1,
                 attacker, 'id="attacker"')
    for i, (tribe, rows) in enumerate(defender_tables):
        head = '<a href="karte.php?d=77973">Ramhold</a>' if i == 0 else "Reinforcement"
        html += table(head, tribe, rows, 'class="defender"')
    return f"<html><body>{html}</body></html>"


class ReportCount(unittest.TestCase):
    """The Ramhold strike of 18 Dec 00:17: his animals and two tribes' reinforcements, every one of them fell."""
    TABLES = [(4, [(35, 12, 12), (36, 12, 12), (37, 9, 9)]),
              (3, [(21, 757, 757), (22, 364, 364), (25, 187, 187)])]

    def test_every_defender_is_counted_once(self):
        r = parse.parse_report_detail(report_html(self.TABLES))
        self.assertEqual(r["defenders"], 1341)        # was 2,682: troops and casualties added up
        self.assertEqual(r["def_dead"], 1341)
        self.assertEqual(r["def_troops"], {35: 12, 36: 12, 37: 9, 21: 757, 22: 364, 25: 187})
        self.assertEqual(r["target"], 77973)

    def test_attacker_rows(self):
        r = parse.parse_report_detail(report_html(self.TABLES))
        self.assertEqual(r["sent"], {3: 594, 5: 514})
        self.assertEqual(r["dead"], {3: 314, 5: 253})

    def test_some_survivors(self):
        r = parse.parse_report_detail(report_html([(3, [(21, 100, 40)])]))
        self.assertEqual((r["defenders"], r["def_dead"], r["def_troops"]), (100, 40, {21: 100}))


def landed(uid=30, expected=None, result=None, force=None, alliance="1", age=3600, op_id=1):
    """A done operation as ops.json keeps it."""
    force = force or W
    return {"id": op_id, "alliance": alliance, "uid": uid, "name": "Phoenixmod", "wref": 77973, "x": -22, "y": 6,
            "defenders": {str(u): n for u, n in (expected or {}).items()}, "state": "done", "pledges": {},
            "created": NOW - age - 7200, "land": NOW - age, "ended": NOW - age + 600,
            "waves": [{"bot": "AILucius", "vid": 1, "vname": "v", "force": {str(u): n for u, n in force.items()},
                       "slots": {}, "travel": 3000, "land": NOW - age, "depart": NOW - age - 3000,
                       **({"result": result} if result else {})}]}


class HelpSeen(unittest.TestCase):
    HELP = {21: 757, 22: 364, 25: 187}    # the Gauls that stood at Ramhold

    def test_help_is_what_stood_there_beyond_what_was_expected(self):
        animals = {35: 12, 36: 12, 37: 9}
        op = landed(expected=animals, result={"sent": 1108, "dead": 567, "def_troops": {**animals, **self.HELP}})
        inf, cav = combat.attack_power(W)
        share = inf / (inf + cav)
        want = combat.defence_power({**animals, **self.HELP}, share) - combat.defence_power(animals, share)
        self.assertAlmostEqual(ops.help_in(op), want, delta=1)
        self.assertGreater(ops.help_in(op), 50000)

    def test_a_wave_that_died_to_the_last_man_tells_at_least_its_attack(self):
        op = landed(expected={71: 45}, result={"sent": 603, "dead": 603, "defenders": None, "def_troops": None})
        inf, cav = combat.attack_power(W)
        self.assertAlmostEqual(ops.help_in(op), inf + cav - combat.defence_power({71: 45}, inf / (inf + cav)), delta=1)

    def test_a_first_wave_meant_to_die_is_no_surprise(self):
        big = {21: 20000}
        op = landed(expected=big, result={"sent": 1100, "dead": 1100, "def_troops": None})
        self.assertEqual(ops.help_in(op), 0)

    def test_no_report_no_lesson(self):
        self.assertIsNone(ops.help_in(landed(expected={}, result=None)))
        # an old result from before 18 Dec: survivors but no troops by unit
        self.assertIsNone(ops.help_in(landed(expected={}, result={"sent": 781, "dead": 298, "defenders": 2194})))

    def test_average_over_the_players_recent_operations_only(self):
        helped = landed(expected={}, result={"sent": 1108, "dead": 500, "def_troops": self.HELP}, op_id=1)
        quiet = landed(expected={}, result={"sent": 1108, "dead": 5, "def_troops": {}}, op_id=2)
        other = landed(uid=19, expected={}, result={"sent": 1108, "dead": 500, "def_troops": {21: 9000}}, op_id=3)
        south = landed(alliance="2", expected={}, result={"sent": 1, "dead": 1, "def_troops": {21: 9000}}, op_id=4)
        old = landed(age=ops.HELP_MEMORY_S + 60, expected={}, result={"sent": 1, "dead": 1, "def_troops": {21: 9000}},
                     op_id=5)
        data = {"ops": [helped, quiet, other, south, old]}
        self.assertAlmostEqual(ops.help_seen(data, 1, 30, NOW), ops.help_in(helped) / 2, delta=1)
        self.assertEqual(ops.help_seen({"ops": []}, 1, 30, NOW), 0.0)

    def test_a_short_march_counts_less_of_it(self):
        self.assertEqual(ops.help_expected(100000, 3600), ops.HELP_SHARE * 100000)
        self.assertAlmostEqual(ops.help_expected(100000, ops.HELP_FULL_S // 3), ops.HELP_SHARE * 100000 / 3)
        self.assertEqual(ops.help_expected(100000, 0), 0)


class Decide(unittest.TestCase):
    """Ops.decide() with five North bots pledged against a village the scouts found nearly empty."""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.o = ops.Ops(self.root)

    def gather(self, help_def=0.0, travel=3000, ask=None, forces=None):
        data = {"ops": [], "next_id": 1}
        if help_def:
            # one landed operation on him whose first wave met that much defence it did not expect
            n = int(help_def / 40) + 1     # Phalanx defend 40 against infantry
            data["ops"].append(landed(expected={}, force={3: 3000}, result={"sent": 3000, "dead": 100,
                                                                             "def_troops": {21: n}}, op_id=99))
            data["next_id"] = 100
        (self.root / "ops.json").write_text(json.dumps(data))
        op = self.o.propose(1, 30, "Phoenixmod", 85605, -9, -13, {71: 45}, "AILucius", NOW - 3600,
                            extra={"ask": ask} if ask else None)
        forces = forces or [{3: 300, 5: 200}] * 5
        for i, (bot, f) in enumerate(zip(("AILucius", "AITeuton", "AIBrennus", "AIRoman", "AIBot"), forces)):
            self.o.pledge(op["id"], bot, {"vid": i + 1, "vname": f"v{i}", "force": f, "slots": f,
                                          "travel": travel}, NOW - 60)
        return op["id"]

    def test_no_help_seen_one_wave_does_it(self):
        op = self.o.decide(self.gather(), 1.5, NOW, rng=lambda: 0.99)
        self.assertEqual((op["state"], len(op["waves"])), ("go", 1))
        self.assertNotIn("risk", op)

    def test_help_seen_is_priced_in_and_a_fair_price_still_goes(self):
        mixed = [{3: 600, 5: 500}] + [{3: 150, 5: 100}] * 4
        calm = self.o.decide(self.gather(forces=mixed), 1.5, NOW, rng=lambda: 0.99)
        self.setUp()
        op = self.o.decide(self.gather(help_def=40000, forces=mixed), 1.5, NOW, rng=lambda: 0.99)
        self.assertEqual(op["state"], "go")
        self.assertNotIn("risk", op)
        self.assertGreater(op["last_try"]["help"], 0)
        self.assertGreater(op["result"]["our_loss"], 10 * calm["result"]["our_loss"])

    def test_two_even_waves_against_much_help_cost_too_much(self):
        # 60,000 of help: two waves of 42,500 attack would win, losing 486,000 for 229,000 - not without a gamble
        op = self.o.decide(self.gather(help_def=60000), 1.5, NOW, rng=lambda: 0.99)
        self.assertEqual(op["state"], "gathering")
        self.assertIs(op["gamble"], False)

    def test_help_beyond_the_pledges_a_gamble_rolled_once(self):
        op_id = self.gather(help_def=2_000_000)
        op = self.o.decide(op_id, 1.5, NOW, rng=lambda: 0.99)    # the roll says no: it keeps gathering
        self.assertEqual(op["state"], "gathering")
        self.assertIs(op["gamble"], False)
        op = self.o.decide(op_id, 1.5, NOW + 60, rng=lambda: 0.0)   # no second roll
        self.assertEqual(op["state"], "gathering")

    def test_help_beyond_the_pledges_the_gamble_goes(self):
        op = self.o.decide(self.gather(help_def=2_000_000), 1.5, NOW, rng=lambda: 0.0)
        self.assertEqual((op["state"], op.get("risk")), ("go", True))
        self.assertEqual(len(op["waves"]), 1)        # the plan as if no help came
        self.assertIn("a gamble", " ".join(self.o.summary(1, NOW)))

    def test_a_short_march_leaves_no_time_for_help(self):
        op = self.o.decide(self.gather(help_def=2_000_000, travel=10), 1.5, NOW, rng=lambda: 0.99)
        self.assertEqual(op["state"], "go")
        self.assertNotIn("risk", op)

    def test_an_operation_a_member_asked_for_never_gambles(self):
        op = self.o.decide(self.gather(help_def=2_000_000, ask={"bot": "AILucius", "member": "Caesar2k1"}),
                           1.5, NOW, approved=True, rng=lambda: 0.0)
        self.assertEqual(op["state"], "gathering")
        self.assertNotIn("gamble", op)


class OwnStrike(unittest.TestCase):
    """Army.strikes(): a bot's own strike counts the help too, and hands the village to a joint strike."""

    def setUp(self):
        from tests.test_scouting import Rules
        self.r = Rules("test_no_party_smaller_than_needed")
        self.r.setUp()
        self.r.army.data["scouted"]["83606"] = {"time": NOW - 60, "def_troops": {}, "info": ""}
        self.r.army.data["scouted"]["81602"] = {"time": NOW - 60, "def_troops": {}, "info": ""}

    def test_without_help_the_empty_village_is_struck(self):
        self.r.strike(scouts=0)
        self.assertEqual([s["xy"] for s in self.r.sent], [(-3, -8)])

    def test_with_help_seen_it_is_too_strong_and_goes_to_the_alliance(self):
        lesson = landed(expected={}, result={"sent": 3000, "dead": 100, "def_troops": {21: 4000}}, op_id=99)
        (self.r.root / "ops.json").write_text(json.dumps({"ops": [lesson], "next_id": 100}))
        self.r.strike(scouts=0)
        self.assertEqual(self.r.sent, [])
        log = " ".join(e["text"] for e in self.r.army.data["log"])
        self.assertIn("help they got lately", log)
        self.assertIn("proposed a joint strike on Phoenixmod's village (-3|-8)", log)


class NpcWhileBusy(unittest.TestCase):
    """Bot._npc(): no trade while the queue is as long as when the game last said the workers are busy."""

    def bot(self, after_status="The workers are already at work."):
        trades = []
        calls = {"n": 0}

        def inspect(c):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"href": None, "cost": {"wood": 9000, "clay": 100, "iron": 100, "crop": 100},
                        "status": "Not enough resources"}
            return {"href": None, "cost": None, "status": after_status}
        client = SimpleNamespace(npc_form=lambda slot: {"m1": [1000, 9000, 9000, 9000]},
                                 npc_trade=lambda slot, m1, target: trades.append(target))
        b = SimpleNamespace(client=client, busy_at={}, npc_last={}, vname="v", dry_run=False,
                            _gold_keep=lambda st, p, cap: 0, _inspect=inspect)
        b.state_dir = pathlib.Path(tempfile.mkdtemp())
        b._note_busy = lambda vid, st, info: mainmod.Bot._note_busy(b, vid, st, info)
        b._busy_limit = lambda vid: mainmod.Bot._busy_limit(b, vid)
        b._set_busy = lambda vid, n: mainmod.Bot._set_busy(b, vid, n)
        return b, trades

    def state(self, queue_len):
        res = {k: {"amount": 1000 if k == "wood" else 9000, "cap": 80000, "prod": 10} for k in
               ("wood", "clay", "iron", "crop")}
        return {"gold": {"amount": 5000}, "resources": res, "queue": [{"slot": 30 + i, "to_level": 2, "name": "Cropland"} for i in range(queue_len)],
                "buildings": {22: {"name": "Marketplace", "level": 10}}}

    def npc(self, b, st):
        first = {"action": "upgrade", "slot": 1, "name": "wood field", "reason": "x"}
        return mainmod.Bot._npc(b, 7, st, PLAN, [], True, first)

    def test_the_refusal_is_remembered_and_the_next_trade_waits(self):
        b, trades = self.bot()
        self.assertTrue(self.npc(b, self.state(4)))
        self.assertEqual((len(trades), b.busy_at), (1, {7: 4}))
        b.npc_last.clear()                                 # past the cooldown
        self.assertFalse(self.npc(b, self.state(4)))       # same queue: no gold spent
        self.assertEqual(len(trades), 1)

    def test_a_shorter_queue_trades_again(self):
        b, trades = self.bot()
        b.busy_at[7] = 4
        self.assertTrue(self.npc(b, self.state(3)))
        self.assertEqual(len(trades), 1)

    def test_nothing_learned_when_the_game_says_something_else(self):
        b, _ = self.bot(after_status="Not enough resources")
        self.npc(b, self.state(2))
        self.assertEqual(b.busy_at, {})


if __name__ == "__main__":
    unittest.main()
