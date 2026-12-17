"""The answer to an attack (2026-12-11), offline: no game, no network.

- the hostile list is per alliance: a player who attacks the North is the North bots' target, not the South
  bots' (he may be their member); bots are never on it; neither is a player who has joined the alliance since;
- a young account's army stands in its capital: the capital goes on training it and the strike leaves from
  there, until the army village has Barracks 10 and Stable 10;
- scouts that do not come back are followed by a bigger party after half an hour, an hour, two hours; after
  four lost parties the village is left alone for a day; scouting is shared within the alliance (2026-12-14);
  a village found too strong to strike is scouted again after a day, not every six hours;
- a strike is at least three quarters of the army at home; two strikes a day on one player, the second from
  another bot (or the same one six hours later);
- a player who attacks again (any player): 9 scouts first instead of 3, twice the scouts kept, the whole army,
  one more strike a day, hostile two days longer, and his other villages on the map become targets too.
"""
import json, pathlib, tempfile, time
from travbot import combat, plan as planmod, rules
from travbot.army import Army, SCOUT_RETRY_S, SCOUT_REST_S, SCOUT_STRONG_S, scout_retry_s
from travbot.intel import Hostiles
from travbot.roles import Roles

root = pathlib.Path(tempfile.mkdtemp())
BOTS = {"AIBot", "AIRoman", "AIMarius"}
now = time.time()


def state_dir(name):
    d = root / name
    d.mkdir()
    return d


def feed(aid, members, incoming):
    return {"alliance": {"id": aid, "name": f"alliance {aid}"},
            "members": [{"uid": u, "name": n, "bot": n in BOTS} for u, n in members.items()],
            "incoming": incoming}


def attack(move, uid, name, wref, xy, to_owner, kind="attack"):
    return {"moveid": move, "from_owner": uid, "from_name": name, "from": wref, "from_x": xy[0], "from_y": xy[1],
            "to_owner": to_owner, "to": 1, "kind": kind, "arrives": now + 600}


NORTH = {10: "AIBot", 11: "AIRoman", 6: "Brandon"}
SOUTH = {13: "AIMarius", 50: "Phoenixmod"}

# --- 1. the hostile list ---------------------------------------------------------------------------
north, north2, south = (Hostiles(state_dir(n), BOTS) for n in ("state", "state-roman", "state-marius"))
assert north.active(5) == {}                                    # nothing before the first feed
seen = north.observe(feed(1, NORTH, [attack(1, 50, "Phoenixmod", 900, (-2, -3), 10),
                                     attack(2, 13, "AIMarius", 901, (7, -9), 6, "raid")]))
assert seen == [("Phoenixmod", "AIBot")], seen                  # the South bot's raid is not recorded
north2.observe(feed(1, NORTH, []))
south.observe(feed(2, SOUTH, []))
assert set(north.active(5)) == {50} and set(north2.active(5)) == {50}
assert south.active(5) == {}, "a South member must not be the South bots' target"
assert north.active(5, now + 6 * 86400) == {}                   # forgotten after hostile_days
north.observe(feed(1, {**NORTH, 50: "Phoenixmod"}, []))         # he joins the North: no longer a target
assert north.active(5) == {}
north.observe(feed(1, NORTH, []))
assert set(north.active(5)) == {50}

# --- 2. who trains the army ------------------------------------------------------------------------
def village(vid, troops=None, **levels):
    b = {i: {"name": n.replace("_", " "), "level": lv} for i, (n, lv) in enumerate(levels.items(), start=19)}
    return {"id": vid, "name": f"village {vid}",
            "state": {"troops": dict(troops or {}), "incoming": {"attacks": 0, "first_in": None}, "buildings": b,
                      "queue": [], "fields": {},
                      "resources": {k: {"prod": 100} for k in ("wood", "clay", "iron", "crop")}}}


roles = Roles(state_dir("state-x"))
assert roles.military({1: "army"}, 1) == {1: "army"}            # one village does everything
role_of = {1: "capital", 2: "army"}
assert roles.military(role_of, 1) == {1: "army", 2: "feeder"}   # the new village only builds
assert roles.military(role_of, None) == role_of                 # capital unknown: nothing changes
roles.note_ready([village(1), village(2, Barracks=10, Stable=9)], role_of)
assert roles.military(role_of, 1) == {1: "army", 2: "feeder"}
roles.note_ready([village(1), village(2, Barracks=10, Stable=10)], role_of)
assert roles.military(role_of, 1) == role_of                    # the army village takes over
assert Roles(root / "state-x").military(role_of, 1) == role_of  # and that is remembered

# --- 3. the strike ---------------------------------------------------------------------------------
class Client:
    user = "AIBot"

    def __init__(self):
        self.sent = []

    def select_village(self, vid):
        pass

    def send_army(self, x, y, c, slots, **kw):
        self.sent.append({"xy": (x, y), "c": c, "slots": dict(slots), **kw})
        return {"ok": True, "travel": 600, "error": None}

    def send_message(self, *a):
        pass


TRIBE = 3
plan = planmod.validate({})
cfg = plan["counter"]
assert (cfg["hostile_days"], cfg["radius"], cfg["min_share"], cfg["per_target_per_day"]) == (5, 30, 0.75, 2), cfg
scout = combat.SCOUTS[TRIBE]
inf, cav = combat.offence_units(TRIBE)[:2]
defender = rules.basic_defender(TRIBE)
coords = {1: (-8, 8), 2: (-8, 7)}
pop = {900: 903}


def bot(folder, hostiles, user="AIBot"):
    c = Client()
    c.user = user
    return c, Army(c, TRIBE, root / folder, hostiles, False)


def villages(scouts=100, offence=200):
    # the army stands in the capital (1); the army village (2) is new and empty
    return [village(2, {defender: 11}, Rally_Point=3, Barracks=3),
            village(1, {defender: 300, inf: offence, cav: 40, scout: scouts}, Rally_Point=6, Barracks=15)]


c, army = bot("state", north)
acts = army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop)
# 2026-12-17: a village never scouted gets scout_first (100) scouts in one party, not 3
assert len(c.sent) == 1 and c.sent[0]["slots"] == {combat.slot_of(scout): 100} and c.sent[0]["spy"] == 1, c.sent
assert acts[0]["village"] == "village 1"                        # from the capital, where the army is
assert army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop) == []    # scouts on the way

def forget_sent(h, everything=False):
    """The parties that just left are no longer on their way (the reports are set by hand below).
    `everything`: the alliance's shared scouting reports are forgotten too."""
    data = json.loads(h.path.read_text(encoding="utf-8"))
    for recs in data.get("scouting", {}).values():
        for rec in recs.values():
            rec.pop("sent", None)
    if everything:
        data.pop("scouting", None)
    h.path.write_text(json.dumps(data), encoding="utf-8")


def age_strikes(h, seconds):
    """The alliance's strikes so far happened `seconds` earlier."""
    data = json.loads(h.path.read_text(encoding="utf-8"))
    for st in data.get("strikes", []):
        st["time"] -= seconds
    h.path.write_text(json.dumps(data), encoding="utf-8")


assert north.scouting()["900"]["sent"] and north2.scouting()["900"]["sent"]   # the alliance knows a party left
assert south.scouting() == {}                                                 # the other alliance does not
# the scouts died: nothing for half an hour, then four times the party lost (2026-12-17; was 3, 9, all)
army.data["scouting"].clear(); forget_sent(north)
army.data["scouted"]["900"] = {"time": now - 60, "def_troops": None, "info": "", "lost_party": 100}
army.data["scout_fail"]["900"] = 1
assert army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop) == []
army.data["scouted"]["900"]["time"] = now - SCOUT_RETRY_S - 60
n = len(c.sent)
army.strikes(villages(scouts=300), coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == n, "400 needed (four times the 100 lost), 300 at home: no small party that dies"
assert "needs 400 scouts" in army.data["log"][-1]["text"], army.data["log"][-1]
army.strikes(villages(scouts=400), coords, plan, "AIBot", {"Brandon"}, pop)
assert c.sent[-1]["slots"] == {combat.slot_of(scout): 400}, c.sent[-1]
army.data["scouting"].clear(); forget_sent(north)
army.data["scout_fail"]["900"] = 2
army.data["scouted"]["900"]["lost_party"] = 240
n = len(c.sent)
army.strikes(villages(scouts=300), coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == n, "the second lost party is followed after an hour, not half an hour"
army.data["scouted"]["900"]["time"] = now - 2 * SCOUT_RETRY_S - 60
army.strikes(villages(scouts=1000), coords, plan, "AIBot", {"Brandon"}, pop)
assert c.sent[-1]["slots"] == {combat.slot_of(scout): 960}, c.sent[-1]

# 2026-12-14: four parties died -> the village is left alone for a day, then one more party goes
assert [scout_retry_s(f) for f in (1, 2, 3, 4, 13)] == [1800, 3600, 7200, SCOUT_REST_S, SCOUT_REST_S]
army.data["scouting"].clear(); forget_sent(north)
army.data["scout_fail"]["900"] = 4
army.data["scouted"]["900"]["lost_party"] = 20
n = len(c.sent)
for age in (SCOUT_RETRY_S + 60, 8 * 3600, SCOUT_REST_S - 600):
    army.data["scouted"]["900"]["time"] = now - age
    assert army.strikes(villages(scouts=200), coords, plan, "AIBot", {"Brandon"}, pop) == [] and len(c.sent) == n
army.data["scouted"]["900"]["time"] = now - SCOUT_REST_S - 60
army.strikes(villages(scouts=200), coords, plan, "AIBot", {"Brandon"}, pop)
assert c.sent[-1]["slots"] == {combat.slot_of(scout): 100}, c.sent[-1]   # never below scout_first (4 x 20 = 80)

# 2026-12-14: scouting is shared within the alliance. The second North bot knows nothing of its own:
cB, armyB = bot("state-roman", north2)
forget_sent(north)
assert armyB.strikes(villages(), coords, plan, "AIRoman", {"Brandon"}, pop) != [] and len(cB.sent) == 1
assert armyB.strikes(villages(), coords, plan, "AIRoman", {"Brandon"}, pop) == []   # its own party is on its way
armyB.data["scouting"].clear()
assert army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop) == [], "another bot's party is on its way"
army.data["scouted"].pop("900"); army.data["scout_fail"].clear(); army.data["scouting"].clear()
# ... its scouts die: that loss counts for the first bot too, which waits instead of sending its own three
assert north2.note_scouted("900", None, "", "AIRoman", now - 60) == 1
assert army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop) == []
assert north2.note_scouted("900", None, "", "AIRoman", now - SCOUT_RETRY_S - 60) == 2
n = len(c.sent)
assert army.strikes(villages(scouts=200), coords, plan, "AIBot", {"Brandon"}, pop) == [] and len(c.sent) == n
# third lost party: the next waits two hours (until 17 Dec this check passed only because the party sent
# before it was the same size, 81; it now counts the parties)
north2.note_scouted("900", None, "", "AIRoman", now - 2 * SCOUT_RETRY_S - 60, party=70)
n = len(c.sent)
army.strikes(villages(scouts=300), coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == n, "three lost: the next party waits two hours"
data = json.loads(north.path.read_text(encoding="utf-8"))   # two hours later
data["scouting"]["1"]["900"]["time"] = now - 4 * SCOUT_RETRY_S - 60
north.path.write_text(json.dumps(data), encoding="utf-8")
forget_sent(north)
army.strikes(villages(scouts=300), coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == n + 1 and c.sent[-1]["slots"] == {combat.slot_of(scout): 280}, c.sent[-1]   # 4 x the biggest lost
# ... its scouts come back: the first bot strikes on that report without scouting, and scouts again only
# when the report is six hours old
forget_sent(north); army.data["scouting"].clear()
assert north2.note_scouted("900", {defender: 100}, "", "AIRoman", now - 60) == 0
n = len(c.sent)
acts = army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == n + 1 and c.sent[-1].get("spy") != 1, c.sent[-1]
# 2026-12-17: the alliance's next strike on that village is hours later, not the same quarter of an hour
nB = len(cB.sent)
assert armyB.strikes(villages(), coords, plan, "AIRoman", {"Brandon"}, pop) == [] and len(cB.sent) == nB
age_strikes(north, 7 * 3600)
armyB.data["skip"].clear()
assert armyB.strikes(villages(), coords, plan, "AIRoman", {"Brandon"}, pop) != [] and cB.sent[-1].get("spy") != 1
north2.note_scouted("900", {defender: 100}, "", "AIRoman", now - 7 * 3600)
army.data["skip"].clear()
n = len(c.sent)
army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop)
# 2026-12-17: both of the day's strikes on him have gone, so a 7-hour-old report is not scouted again (an alarm
# on his phone, and no strike could follow); after a day it is, with scout_min scouts (the report saw none)
assert len(c.sent) == n, c.sent[-1]
north2.note_scouted("900", {defender: 100}, "", "AIRoman", now - SCOUT_STRONG_S - 60)
army.data["skip"].clear()
army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == n + 1 and c.sent[-1]["spy"] == 1 and c.sent[-1]["slots"] == {combat.slot_of(scout): 10}, c.sent[-1]
# the rest of this file works on the first bot's own records again
data = json.loads(north.path.read_text(encoding="utf-8")); data.pop("scouting"); data["strikes"] = []
north.path.write_text(json.dumps(data), encoding="utf-8")
army.data["skip"].clear()

# the scouts came back: 100 defenders at home -> at least three quarters of the army goes, with the rams
army.data["scouting"].clear()
army.data["scouted"]["900"] = {"time": now - 60, "def_troops": {defender: 100}, "info": ""}
vs = villages()
vs[1]["state"]["troops"][combat.unit_id(TRIBE, 7)] = 20
n = len(c.sent)
acts = army.strikes(vs, coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == n + 1 and c.sent[-1]["c"] == 3 and c.sent[-1]["xy"] == (-2, -3), c.sent[-1]
s = c.sent[-1]["slots"]
assert s[combat.slot_of(inf)] >= 150 and s[combat.slot_of(cav)] >= 30 and s[7] >= 1 and 8 not in s, s
assert "strike back at Phoenixmod" in acts[0]["name"]
assert army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop) == []    # this bot: not again for hours

# too strong: no strike (AIBot's strike above was seven hours ago, so the village is looked at again)
age_strikes(north, 7 * 3600)
c9, army9 = bot("state-x", north, "AIx")
army9.data["scouted"]["900"] = {"time": now - 60, "def_troops": {defender: 5000}, "info": ""}
assert army9.strikes(villages(), coords, plan, "AIx", set(), pop) == [] and not c9.sent
assert any("too strong" in e["text"] for e in army9.data["log"][-2:])
# 2026-12-14: ... and it is not scouted again every six hours (each party rings the player's phone, and tells
# the bots what they know already), but after a day; a new attack by its owner ends that at once
assert army9.data["scouted"]["900"]["strong"]
army9.data["skip"].clear(); army9.data["scouted"]["900"]["time"] = now - 7 * 3600
assert army9.strikes(villages(), coords, plan, "AIx", set(), pop) == [] and not c9.sent
army9.data["skip"].clear(); army9.data["scouted"]["900"]["time"] = now - SCOUT_STRONG_S - 60
army9.strikes(villages(), coords, plan, "AIx", set(), pop)
assert len(c9.sent) == 1 and c9.sent[-1]["spy"] == 1, c9.sent
army9.data["scouting"].clear(); forget_sent(north, everything=True)
army9.data["scouted"]["900"]["time"] = now - 7 * 3600
army9.data["scouted"]["900"]["strong"] = now - 3600
assert army9.strikes(villages(), coords, plan, "AIx", set(), pop) != [] and len(c9.sent) == 2, \
    "he attacked after the village was found too strong: look again at six hours"
army9.data["scouting"].clear(); forget_sent(north, everything=True)
# the mark is the alliance's: set on the shared report, gone with the next report
north2.note_scouted("900", {defender: 5000}, "", "AIRoman", now - 60)
north.note_too_strong("900")
assert north2.scouting()["900"]["strong"]
north2.note_scouted("900", {defender: 5000}, "", "AIRoman", now - 30)
assert "strong" not in north.scouting()["900"]
forget_sent(north, everything=True)

# the second strike of the day is another bot's; there is no third
c2, army2 = bot("state-roman", north2, "AIRoman")
army2.data["scouted"]["900"] = {"time": now - 60, "def_troops": {}, "info": ""}
age_strikes(north, 7 * 3600)   # the first strike was seven hours ago (2026-12-17: not within six hours)
assert len(army2.strikes(villages(), coords, plan, "AIRoman", {"Brandon"}, pop)) == 1
c3, army3 = bot("state-x", north, "AIThird")
army3.data["scouted"]["900"] = {"time": now - 60, "def_troops": {}, "info": ""}
assert army3.strikes(villages(), coords, plan, "AIThird", set(), pop) == [] and not c3.sent

# a South bot does nothing about any of it
c4, army4 = bot("state-marius", south, "AIMarius")
army4.data["scouted"]["900"] = {"time": now - 60, "def_troops": {}, "info": ""}
assert army4.strikes(villages(), coords, plan, "AIMarius", set(), pop) == [] and not c4.sent

# --- 4. attack troops in the other villages count towards the target ---------------------------------
want = army.targets(plan, "growth", villages=2)
calls = []
army._research = lambda *a: None
army._upgrade = lambda *a: None
army._celebrate = lambda *a: None
army._train = lambda state, plan, reserved, actions, uid, target: calls.append((uid, target))
army.village_step(2, village(2)["state"], "army", plan, "growth", None, [], 2, 1, None, {inf: 60, scout: 10})
got = dict(calls)
assert got[inf] == want[inf] - 60 and got[cav] == want[cav] and got[scout] == want[scout], (got, want)

# --- 5. attacking again raises the answer ------------------------------------------------------------
from travbot.intel import INCIDENT_GAP_S
root = pathlib.Path(tempfile.mkdtemp())                         # a world of its own: an empty hostile list
h = Hostiles(state_dir("state-e"), BOTS)
c5 = Client()
army5 = Army(c5, TRIBE, root / "state-e", h, False)
MAP = {"910": {"x": -3, "y": -4, "owner": "Raider", "pop": 515},      # his second village: never attacked from (player 575: above the 500 floor)
       "911": {"x": -9, "y": -13, "owner": "Raider", "pop": 60},      # too small: left alone at every level
       "912": {"x": 0, "y": 0, "owner": "Bystander", "pop": 500}}
pop5 = {int(k): v["pop"] for k, v in MAP.items()}
t0 = now - 3 * 86400


def raid(move, t):
    return h.observe(feed(1, NORTH, [attack(move, 60, "Raider", 905, (-2, -3), 10, "raid")]), now=t)


def sent_to(c):
    return sorted((s["xy"], s["c"], tuple(sorted(s["slots"].items()))) for s in c.sent)


raid(1, t0)
raid(2, t0 + 300)                                               # a second wave of the same attack
p = h.active(5)[60]
assert h.level(p) == 0, p
assert set(h.active(5, t0 + 5.5 * 86400)) == set()              # first attack: forgotten after 5 days
army5.strikes(villages(scouts=100), coords, plan, "AIBot", set(), pop5, map_villages=MAP)
assert sent_to(c5) == [((-2, -3), 3, ((combat.slot_of(scout), 100),))], c5.sent   # 100 scouts, only where he came from
# the only bot of its alliance: it keeps the alliance's scout corps (2026-12-17)
assert army5.threat == 0 and army5.scout_corps and army5.targets(plan, "growth", 2)[scout] == plan["counter"]["scout_corps"]

raid(3, now - 2 * INCIDENT_GAP_S)                               # he attacks again
p = h.active(5)[60]
assert h.level(p) == 1, p
assert 60 in h.active(5, now + 6.5 * 86400) and 60 not in h.active(5, now + 7.5 * 86400)   # hostile 7 days now
c5.sent.clear(); army5.data["scouting"].clear(); forget_sent(h)
army5.strikes(villages(scouts=200), coords, plan, "AIBot", set(), pop5, map_villages=MAP)
got = sent_to(c5)   # the party is sized to what is known of the village, not to how often he attacked (2026-12-17)
assert got == [((-3, -4), 3, ((combat.slot_of(scout), 100),)), ((-2, -3), 3, ((combat.slot_of(scout), 100),))], got
army5.scout_corps = False   # a bot without the corps keeps twice army.scouts against a repeat attacker
assert army5.threat == 1 and army5.targets(plan, "growth", 2)[scout] == 2 * plan["army"]["scouts"]
# both villages scouted and weak: the whole army goes to the nearer one; three strikes a day on him now
c5.sent.clear(); army5.data["scouting"].clear(); forget_sent(h)
for k in ("905", "910", "911", "912"):
    army5.data["scouted"][k] = {"time": now - 60, "def_troops": {defender: 10}, "info": ""}
vs = villages()
acts = army5.strikes(vs, coords, plan, "AIBot", set(), pop5, map_villages=MAP)
assert len(c5.sent) == 1 and c5.sent[0]["c"] == 3, c5.sent
s = c5.sent[0]["slots"]
assert s[combat.slot_of(inf)] == 200 and s[combat.slot_of(cav)] == 40, s            # all of it
assert "attacked us 2 times" in acts[0]["name"], acts
first = c5.sent[0]["xy"]
for name in ("AIRoman", "AIThird", "AIFourth"):                 # two more bots may strike today, a fourth not
    age_strikes(h, 4 * 3600)   # each some hours after the last (2026-12-17: 3 hours apart at least, he attacked twice)
    cN = Client()
    aN = Army(cN, TRIBE, state_dir("state-" + name), h, False)
    for k in ("905", "910"):
        aN.data["scouted"][k] = {"time": now - 60, "def_troops": {}, "info": ""}
    aN.strikes(villages(), coords, plan, name, set(), pop5, map_villages=MAP)
    strikes = [x for x in cN.sent if x["c"] == 3]
    assert len(strikes) == (0 if name == "AIFourth" else 1), (name, cN.sent)
    assert all(x["xy"] in ((-2, -3), (-3, -4)) for x in cN.sent), cN.sent           # never the bystander or the small one
raid(4, now - 1)                                                # and again: level 2; 100 scouts each while there are
assert h.level(h.active(5)[60]) == 2
c5.sent.clear(); army5.data["scouting"].clear(); army5.data["scouted"].clear(); army5.data["skip"].clear()
forget_sent(h, everything=True)
army5.strikes(villages(scouts=160), coords, plan, "AIBot", set(), pop5, map_villages=MAP)
assert [x["slots"][combat.slot_of(scout)] for x in c5.sent] == [100], c5.sent   # 60 left: too few for the second
print("strike_home_test: ok")
