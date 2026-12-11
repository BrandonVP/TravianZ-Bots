"""The answer to an attack (2026-12-11), offline: no game, no network.

- the hostile list is per alliance: a player who attacks the North is the North bots' target, not the South
  bots' (he may be their member); bots are never on it; neither is a player who has joined the alliance since;
- a young account's army stands in its capital: the capital goes on training it and the strike leaves from
  there, until the army village has Barracks 10 and Stable 10;
- scouts that do not come back are followed by a bigger party after half an hour;
- a strike is at least three quarters of the army at home; two strikes a day on one player, the second from
  another bot (or the same one six hours later).
"""
import pathlib, tempfile, time
from travbot import combat, plan as planmod, rules
from travbot.army import Army, SCOUT_RETRY_S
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


def villages(scouts=10, offence=200):
    # the army stands in the capital (1); the army village (2) is new and empty
    return [village(2, {defender: 11}, Rally_Point=3, Barracks=3),
            village(1, {defender: 300, inf: offence, cav: 40, scout: scouts}, Rally_Point=6, Barracks=15)]


c, army = bot("state", north)
acts = army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop)
assert len(c.sent) == 1 and c.sent[0]["slots"] == {combat.slot_of(scout): 3} and c.sent[0]["spy"] == 1, c.sent
assert acts[0]["village"] == "village 1"                        # from the capital, where the army is
assert army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop) == []    # scouts on the way

# the scouts died: nothing for half an hour, then three times as many, then all that are left
army.data["scouting"].clear()
army.data["scouted"]["900"] = {"time": now - 60, "def_troops": None, "info": ""}
army.data["scout_fail"]["900"] = 1
assert army.strikes(villages(), coords, plan, "AIBot", {"Brandon"}, pop) == []
army.data["scouted"]["900"]["time"] = now - SCOUT_RETRY_S - 60
army.strikes(villages(scouts=12), coords, plan, "AIBot", {"Brandon"}, pop)
assert c.sent[-1]["slots"] == {combat.slot_of(scout): 9}, c.sent[-1]
army.data["scouting"].clear()
army.data["scout_fail"]["900"] = 2
army.strikes(villages(scouts=12), coords, plan, "AIBot", {"Brandon"}, pop)
assert c.sent[-1]["slots"] == {combat.slot_of(scout): 12}, c.sent[-1]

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

# too strong: no strike
c9, army9 = bot("state-x", north, "AIx")
army9.data["scouted"]["900"] = {"time": now - 60, "def_troops": {defender: 5000}, "info": ""}
assert army9.strikes(villages(), coords, plan, "AIx", set(), pop) == [] and not c9.sent
assert "too strong" in army9.data["log"][-1]["text"]

# the second strike of the day is another bot's; there is no third
c2, army2 = bot("state-roman", north2, "AIRoman")
army2.data["scouted"]["900"] = {"time": now - 60, "def_troops": {}, "info": ""}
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
print("strike_home_test: ok")
