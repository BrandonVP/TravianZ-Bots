"""Letters to players (2026-12-18): no answer to a bare thank-you, real distances for the model, no repeated
reply, and one "help is on the way" letter per attack for the whole alliance.

    python -m unittest tests.test_letters
"""
import json
import pathlib
import tempfile
import time
import unittest

from travbot import humans, mailer
from travbot.diplomacy import template_letter

NOW = time.time()


class BareAck(unittest.TestCase):
    QUOTE = "\n_________________________\nReply: AIAlaric\nGreetings Tut54,\nMy nearest village is about 30 squares"

    def test_thank_yous_need_no_answer(self):
        for body in ("thanks", "Thanks!", "thank you very much", "ok thanks", "got it, thanks :)", "ty", "👍",
                     "thanks" + self.QUOTE, "Thanks for the support!"):
            self.assertTrue(mailer.bare_ack(body), body)

    def test_letters_that_say_something_are_answered(self):
        for body in ("I'm fine for now", "thanks for the support. I'm growing step by step. I will start the "
                     "attacks only when I'll have a stronger army", "thanks, can you send clay?", "yes",
                     "help", "", "send help to (-1|2) it lands 21:30"):
            self.assertFalse(mailer.bare_ack(body), body)

    def test_the_quoted_letter_is_not_the_writers_words(self):
        self.assertEqual(mailer.own_words("thanks" + self.QUOTE), "thanks")


def make_mailer(feed=None):
    d = pathlib.Path(tempfile.mkdtemp()) / "state-alaric"
    d.mkdir()
    (d / "status.json").write_text(json.dumps({"villages": [
        {"name": "AIAlaric's village", "coords": [-10, -2]}, {"name": "AIAlaric's village 3", "coords": [-15, -3]}]}))
    m = mailer.Mailer(None, "AIAlaric", 2, d, "http://x", [], ["AIAlaric"])
    m.ally_feed = (lambda: feed) if feed is not None else None
    return m


class Where(unittest.TestCase):
    FEED = {"members": [{"name": "Tut54", "bot": False,
                         "villages": [{"name": "Tut54's village", "x": -40, "y": -21, "wref": 1}]}]}

    def test_the_model_is_told_the_real_distance(self):
        text = make_mailer(self.FEED)._where("Tut54")
        self.assertIn("Tut54's village (-40|-21)", text)
        self.assertIn("AIAlaric's village 3 (-15|-3), 31 squares", text)   # hypot(25, 18) = 30.8
        self.assertIn("near only if that is under 10 squares", text)

    def test_a_stranger_is_neither_near_nor_far(self):
        self.assertIn("do not say whether you are near", make_mailer(self.FEED)._where("Phoenixmod"))
        self.assertIn("do not say whether you are near", make_mailer()._where("Tut54"))
        self.assertEqual(make_mailer()._where(None), "")


class NoRepeat(unittest.TestCase):
    FIRST = ("Tut54, you are most welcome. My villages stand close to yours, and a friendly hand is what allies "
             "are for. If your village ever needs troops to defend it or resources in hard times, send word my way.")

    def setUp(self):
        self.m = make_mailer()
        self.m._remember("Tut54", self.FIRST)

    def test_the_same_reply_is_written_again(self):
        asked = []
        new = "Good to hear you are growing step by step. Write when you want clay or iron."
        self.assertEqual(self.m._unrepeated("Tut54", self.FIRST, lambda last: asked.append(last) or new), new)
        self.assertEqual(asked, [self.FIRST])

    def test_still_the_same_nothing_is_sent(self):
        self.assertIsNone(self.m._unrepeated("Tut54", self.FIRST, lambda last: self.FIRST.replace("Tut54", "Tut")))

    def test_another_player_or_a_new_reply_goes_as_written(self):
        self.assertEqual(self.m._unrepeated("Caesar2k1", self.FIRST, lambda last: None), self.FIRST)
        other = "Your fields are coming along. My merchants leave tomorrow morning with clay."
        self.assertEqual(self.m._unrepeated("Tut54", other, lambda last: None), other)

    def test_only_the_last_few_are_kept(self):
        for i in range(10):
            self.m._remember("Tut54", f"letter {i}")
        self.assertEqual(self.m._load()["recent"]["AIAlaric"]["Tut54"], [f"letter {i}" for i in range(5, 10)])


class Client:
    def __init__(self):
        self.sent = []

    def send_message(self, to, subject, text):
        self.sent.append((to, subject, text))


class HelpLetter(unittest.TestCase):
    """Kat of the Dead, 15 Dec 15:15-15:20: four South bots sent troops for one attack, four letters."""
    TARGET = {"human": "Kat of the Dead", "village": "Kat of the Dead's village", "arrives": NOW + 3 * 3600}

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.bots = {}
        for name in ("AIAmbiorix", "AIMarius", "AIAlaric", "AIArminius", "AISulla"):
            d = self.root / f"state-{name}"
            d.mkdir()
            self.bots[name] = (humans.HumanAllies(d), Client())

    def note(self, bot, what, troops, t, target=None):
        h, c = self.bots[bot]
        h.note_reinforcement(c, target or self.TARGET, what, bot, False, troops, now=t)

    def flush(self, bot, t):
        h, c = self.bots[bot]
        return h.send_help_letters(c, bot, False, now=t)

    def all_sent(self):
        return [(b, *m) for b, (_, c) in self.bots.items() for m in c.sent]

    def test_one_letter_for_the_whole_alliance(self):
        self.note("AIAmbiorix", "160 Phalanx and 4 Slinger", 164, NOW)
        self.note("AIMarius", "220 Hastatus, 89 Triarius and 7 Funditor", 316, NOW + 120)
        self.note("AIAlaric", "283 Clubman, 171 Spearman and 80 Paladin", 534, NOW + 180)
        self.assertEqual(self.all_sent(), [])                 # still gathering
        for b in self.bots:
            self.flush(b, NOW + humans.HELP_LETTER_GATHER_S + 1)
        sent = self.all_sent()
        self.assertEqual(len(sent), 1, sent)
        bot, to, subject, text = sent[0]
        self.assertIn(bot, ("AIAmbiorix", "AIMarius", "AIAlaric"))   # one of the bots that sent troops
        self.assertEqual(to, "Kat of the Dead")
        self.assertIn("I have sent", text)
        for part in ("160 Phalanx and 4 Slinger", "220 Hastatus", "283 Clubman", "1,014 troops in all"):
            self.assertIn(part, text)
        self.assertTrue(text.rstrip().endswith(bot))

    def test_help_after_the_letter_is_not_written_about_again(self):
        self.note("AIAmbiorix", "160 Phalanx", 160, NOW)
        self.flush("AIAmbiorix", NOW + humans.HELP_LETTER_GATHER_S + 1)
        self.note("AISulla", "190 Hastatus", 190, NOW + humans.HELP_LETTER_GATHER_S + 60)
        self.flush("AISulla", NOW + humans.HELP_LETTER_GATHER_S + 2000)
        self.assertEqual(len(self.all_sent()), 1)

    def test_the_next_attack_hours_later_gets_its_own_letter(self):
        self.note("AIAmbiorix", "160 Phalanx", 160, NOW)
        self.flush("AIAmbiorix", NOW + humans.HELP_LETTER_GATHER_S + 1)
        later = NOW + humans.HELP_LETTER_GROUP_S + 60
        self.note("AIMarius", "154 Hastatus", 154, later, {**self.TARGET, "arrives": later + 3600})
        self.flush("AIMarius", later + humans.HELP_LETTER_GATHER_S + 1)
        self.assertEqual(len(self.all_sent()), 2)

    def test_an_attack_that_lands_soon_is_not_waited_for(self):
        soon = {**self.TARGET, "arrives": NOW + 120}
        self.note("AIMarius", "30 Hastatus", 30, NOW, soon)
        sent = self.all_sent()
        self.assertEqual(len(sent), 1)
        self.assertIn("not many, but you will not face them alone", sent[0][3])   # one bot, few troops

    def test_a_bot_that_sent_nothing_does_not_write(self):
        self.note("AIAmbiorix", "160 Phalanx", 160, NOW)
        self.assertEqual(self.flush("AISulla", NOW + humans.HELP_LETTER_GATHER_S + 1), [])
        self.assertEqual(self.flush("AIAmbiorix", NOW + humans.HELP_LETTER_GATHER_S + 1), ["Kat of the Dead"])

    def test_a_failed_letter_is_tried_again(self):
        self.note("AIAmbiorix", "160 Phalanx", 160, NOW)
        h, c = self.bots["AIAmbiorix"]

        def fail(*a):
            raise OSError("game down")
        c.send_message = fail
        self.assertEqual(self.flush("AIAmbiorix", NOW + humans.HELP_LETTER_GATHER_S + 1), [])
        c.send_message = Client.send_message.__get__(c)
        self.assertEqual(self.flush("AIAmbiorix", NOW + humans.HELP_LETTER_GATHER_S + 60), ["Kat of the Dead"])


class Standing(unittest.TestCase):
    """2026-12-20: Avenger (SOUTH) taunted AIRoman (NORTH) about its scouts and was offered help in return."""
    BOARD = {"rows": [{"name": "AIAlaric", "alliance": "SOUTH", "bot": True},
                      {"name": "Tut54", "alliance": "SOUTH", "bot": False},
                      {"name": "Phoenixmod", "alliance": "NORTH", "bot": False},
                      {"name": "Loner", "alliance": None, "bot": False}]}

    def setUp(self):
        self.m = make_mailer()
        root = self.m.state_dir.parent
        (root / "scoreboard.json").write_text(json.dumps(self.BOARD))
        (root / "objectives.json").write_text(json.dumps({"alliances": {"SOUTH": {"main_enemy": "Phoenixmod"}}}))
        self.prompts = []

        def chat(url, model, msgs, *a, **k):
            self.prompts.append(msgs[0]["content"])
            return json.dumps({"text": "A reply long enough to be sent. AIAlaric"})
        self.chat, mailer.llm.chat = mailer.llm.chat, chat
        self.m.models = ["m"]

    def tearDown(self):
        mailer.llm.chat = self.chat

    def test_who_stands_where(self):
        self.assertEqual(self.m._standing("Tut54"), ("member", "SOUTH"))
        self.assertEqual(self.m._standing("phoenixmod"), ("rival", "NORTH"))
        self.assertEqual(self.m._standing("Loner"), ("outsider", None))
        self.assertEqual(self.m._standing("Nobody"), ("outsider", None))
        self.m.ally_feed = lambda: {"members": [{"name": "Loner"}]}
        self.assertEqual(self.m._standing("Loner")[0], "member")   # the game's feed says so

    def test_a_rival_is_offered_nothing_and_told_nothing(self):
        self.m._write("Phoenixmod wrote: I saw your scouts.", None, "Phoenixmod")
        p = self.prompts[-1]
        self.assertIn("rival alliance NORTH", p)
        self.assertIn("main enemy", p)
        self.assertIn("friendly taunt back", p)
        self.assertNotIn("Your villages right now", p)   # no stores, no weakest village
        self.assertNotIn("(-10|-2)", p)
        self.assertNotIn("name it exactly with its coordinates", p)

    def test_the_rival_is_told_both_alliances_and_no_did_not_act_line(self):
        self.m._write("Phoenixmod wrote: I saw your scouts.",
                      ["The writer is not a member of your alliance, so you did not act on any request."], "Phoenixmod")
        p = self.prompts[-1]
        self.assertIn("you are in the alliance SOUTH", p)   # it called its own side "Rome" without this
        self.assertNotIn("did not act", p)

    def test_a_reply_in_the_wrong_shape_is_asked_for_again(self):
        answers = iter(['{"type":"object","properties":{"text":{"type":"string"}}}',
                        '{"text":"Scouts are scouts, Phoenixmod. AIAlaric"}'])
        mailer.llm.chat = lambda *a, **k: next(answers)
        self.assertEqual(self.m._write("Phoenixmod wrote: hi", None, "Phoenixmod"),
                         "Scouts are scouts, Phoenixmod. AIAlaric")

    def test_an_outsider_is_neutral(self):
        self.m._write("Loner wrote: hi", None, "Loner")
        p = self.prompts[-1]
        self.assertIn("polite and neutral", p)
        self.assertNotIn("(-10|-2)", p)

    def test_a_member_gets_the_friendly_letter_as_before(self):
        self.m._write("Tut54 wrote: which village needs clay?", None, "Tut54")
        p = self.prompts[-1]
        self.assertIn("AIAlaric's village (-10|-2)", p)
        self.assertIn("friendly", p)
        self.assertNotIn("rival", p)


class Template(unittest.TestCase):
    def test_one_bots_help_reads_as_before(self):
        _, text = template_letter("reinforce", {"me": "AISulla", "to": "Kat", "village": "Kat's village",
                                                "what": "190 Hastatus", "small": False})
        self.assertIn("I have sent 190 Hastatus to stand with you - hold the walls", text)


if __name__ == "__main__":
    unittest.main()
