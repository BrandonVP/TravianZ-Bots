"""Diplomacy after a lost Embassy (2026-12-29): the founder goes back in by invitation, the member the game made
leader invites it and gives its rights back, and one more village keeps a spare Embassy."""
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from travbot import diplomacy
from travbot.diplomacy import Diplomacy

FOUNDER = {"role": "founder", "tag": "NORTH", "name": "The North Alliance", "invite": ["AILucius"]}
MEMBER = {"role": "member", "accept_from": ["The North Alliance", "NORTH"], "founder": "AIBot"}
VILLAGES = [{"id": 1, "name": "cap", "state": {}}]


class Client:
    def __init__(self):
        self.gets, self.posts = [], []

    def select_village(self, vid):
        pass

    def get(self, url):
        self.gets.append(url)
        return url

    def post(self, url, data):
        self.posts.append((url, data))
        return "post"

    def send_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = pathlib.Path(tempfile.mkdtemp())
        self.client = Client()
        self.pages = []          # what parse_embassy returns, in order
        self.ids = {}            # what parse_alliance_member_ids returns
        self.err = None          # what parse_form_error returns
        self.rights = {1, 2, 3, 4, 5, 6, 100}   # what parse_alliance_rights returns (the leader's)
        ps = [mock.patch.object(diplomacy.rules, "find_slot", lambda state, name: 25),
              mock.patch.object(diplomacy.rules, "building_level", lambda state, name: state.get(name, 3)),
              mock.patch.object(diplomacy.parse, "parse_embassy", lambda html: self.pages.pop(0)),
              mock.patch.object(diplomacy.parse, "parse_alliance_member_ids", lambda html: dict(self.ids)),
              mock.patch.object(diplomacy.parse, "parse_alliance_members", lambda html: list(self.ids)),
              mock.patch.object(diplomacy.parse, "parse_alliance_rights", lambda html: set(self.rights)),
              mock.patch.object(diplomacy.parse, "parse_form_error", lambda html: self.err)]
        for p in ps:
            p.start()
            self.addCleanup(p.stop)

    def bot(self, cfg, me):
        (self.dir / "diplomacy.json").write_text(json.dumps(cfg), encoding="utf-8")
        return Diplomacy(self.dir, me)

    def state(self):
        return json.loads((self.dir / "diplomacy_state.json").read_text(encoding="utf-8"))


class FounderOut(Base):
    def test_accepts_the_invitation_back_into_its_own_alliance(self):
        d = self.bot(FOUNDER, "AIBot")
        self.pages = [{"alliance": None, "invites": [{"alliance": "The North Alliance", "accept_href": "acc"}]},
                      {"alliance": "The North Alliance", "invites": []}]
        msg = d.step(self.client, VILLAGES)
        self.assertIn("back in The North Alliance", msg)
        self.assertIn("acc", self.client.gets)
        self.assertEqual(self.client.posts, [])          # no founding attempt
        self.assertEqual(self.state()["alliance"], "The North Alliance")

    def test_ignores_another_alliances_invitation(self):
        d = self.bot(FOUNDER, "AIBot")
        self.pages = [{"alliance": None, "invites": [{"alliance": "Other", "accept_href": "acc"}]},
                      {"alliance": None, "invites": []}]
        d.step(self.client, VILLAGES)
        self.assertNotIn("acc", self.client.gets)

    def test_a_refused_founding_is_not_repeated_every_round(self):
        d = self.bot(FOUNDER, "AIBot")
        self.pages = [{"alliance": None, "invites": []}, {"alliance": None, "invites": []},
                      {"alliance": None, "invites": []}]
        self.assertIn("waiting for an invitation", d.step(self.client, VILLAGES))
        self.assertEqual(len(self.client.posts), 1)
        self.assertIsNone(d.step(self.client, VILLAGES))
        self.assertEqual(len(self.client.posts), 1)

    def test_back_as_a_plain_member_it_stays_quiet_when_it_may_not_invite(self):
        d = self.bot(FOUNDER, "AIBot")
        self.pages = [{"alliance": "The North Alliance", "invites": []}]
        self.ids, self.rights = {"AIBot": 8}, set()
        self.assertIsNone(d.step(self.client, VILLAGES))
        self.assertEqual(self.client.posts, [])


class MemberLooksAfterFounder(Base):
    def test_invites_the_missing_founder_then_gives_the_rights_back(self):
        d = self.bot(MEMBER, "AILucius")
        self.pages = [{"alliance": "The North Alliance", "invites": []}] * 3
        self.ids = {"AILucius": 11, "AIRoman": 10}
        msg = d.step(self.client, VILLAGES)
        self.assertIn("invited the founder AIBot back", msg)
        self.assertEqual(self.client.posts[-1][1]["a_name"], "AIBot")
        self.assertIsNone(d.step(self.client, VILLAGES))           # checked hourly, not every round
        st = self.state()
        st["founder_check"] = 0
        (self.dir / "diplomacy_state.json").write_text(json.dumps(st), encoding="utf-8")
        self.ids["AIBot"] = 8
        msg = d.step(self.client, VILLAGES)
        self.assertIn("rights back", msg)
        data = self.client.posts[-1][1]
        self.assertEqual((data["o"], data["a_user"], data["e1"], data["e4"], data["e7"]), (1, 8, 1, 1, 1))
        self.assertNotIn("restore", self.state())

    def test_a_member_without_the_right_to_invite_stays_quiet(self):
        d = self.bot(MEMBER, "AIRoman")
        self.pages = [{"alliance": "The North Alliance", "invites": []}]
        self.ids, self.rights = {"AIRoman": 10}, set()
        (self.dir / "diplomacy_state.json").write_text(json.dumps({"restore": "AIBot"}), encoding="utf-8")
        self.assertIsNone(d.step(self.client, VILLAGES))
        self.assertEqual(self.client.posts, [])
        self.assertNotIn("restore", self.state())      # a flag set by mistake is dropped

    def test_nothing_is_sent_while_the_founder_is_a_member(self):
        d = self.bot(MEMBER, "AILucius")
        self.pages = [{"alliance": "The North Alliance", "invites": []}]
        self.ids = {"AILucius": 11, "AIBot": 8}
        self.assertIsNone(d.step(self.client, VILLAGES))
        self.assertEqual(self.client.posts, [])

    def test_an_unreadable_member_list_sends_nothing(self):
        d = self.bot(MEMBER, "AILucius")
        self.pages = [{"alliance": "The North Alliance", "invites": []}]
        self.assertIsNone(d.step(self.client, VILLAGES))
        self.assertEqual(self.client.posts, [])


class SpareEmbassy(Base):
    def setUp(self):
        super().setUp()
        self.slot = None
        p = mock.patch.object(diplomacy.rules, "find_slot", lambda state, name: self.slot)
        p.start()
        self.addCleanup(p.stop)

    def test_one_village_takes_the_spare_and_keeps_it(self):
        d = self.bot(MEMBER, "AIRoman")
        grown, young = {"Main Building": 8}, {"Main Building": 2}
        self.assertIsNone(d.spare_embassy_target(3, young, {2, 3, 4}))
        self.assertEqual(d.spare_embassy_target(2, grown, {2, 3, 4}), {"name": "Embassy", "level": 1})
        self.assertIsNone(d.spare_embassy_target(4, grown, {2, 3, 4}))
        self.slot = 25      # built: the same village still holds the job, the target is simply met
        self.assertEqual(d.spare_embassy_target(2, grown, {2, 3, 4}), {"name": "Embassy", "level": 1})

    def test_a_founder_keeps_a_level_3_spare_and_a_lost_village_is_replaced(self):
        d = self.bot(FOUNDER, "AIBot")
        grown = {"Main Building": 8}
        self.assertEqual(d.spare_embassy_target(2, grown, {2, 4})["level"], 3)
        self.assertEqual(d.spare_embassy_target(4, grown, {4})["level"], 3)

    def test_a_village_with_an_embassy_is_not_picked(self):
        d = self.bot(MEMBER, "AIRoman")
        self.slot = 25
        self.assertIsNone(d.spare_embassy_target(2, {"Main Building": 8}, {2}))

    def test_no_role_no_spare(self):
        d = self.bot({"role": "none"}, "X")
        self.assertIsNone(d.spare_embassy_target(2, {"Main Building": 8}, {2}))


if __name__ == "__main__":
    unittest.main()
