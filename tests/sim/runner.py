"""Run an alliance's bots against a test world for some days of game time, offline.

The bots' real army code plays (travbot/army.py, intel.py, ops.py: reports, scouting, strikes, joint strikes)
through FakeClient; everything else a bot does (building, raiding, letters, the AI model) is left out. Game
time is a clock the travbot modules read instead of the real one, so four days take seconds.

    from tests.sim.runner import run
    result = run(days=4)            # NORTH against the players on its hostile list, from the 17 Dec world
    print(result.summary())
"""
import collections
import json
import logging
import pathlib
import shutil
import sys
import tempfile
import time as _time

from .game import World, FakeClient

ROUND_S = 15 * 60          # a bot's round comes about every 15 minutes
SCOUTS_PER_HOUR = 15       # what one village's Stable / Barracks trains in an hour (speed 5, cost aside)
PATCHED = ("army", "intel", "ops", "strategist", "asks")


class _Time:
    """Stands in for the `time` module inside travbot: the world's clock instead of the real one."""

    def __init__(self, clock):
        self._clock = clock

    def time(self):
        return self._clock.now

    def sleep(self, s):
        self._clock.now += s

    def __getattr__(self, name):
        return getattr(_time, name)


class Result:
    def __init__(self, world, bots, days):
        self.world, self.bots, self.days = world, bots, days

    def by_village(self):
        """{village name: {...counts...}} of everything sent at the bots' targets."""
        out = collections.OrderedDict()
        for e in self.world.events:
            if e["what"] not in ("scouted", "battle"):
                continue
            v = self.world.villages[e["to"]]
            r = out.setdefault(f"{e['target']}: {v['name']} ({v['x']}|{v['y']})", collections.Counter())
            if e["what"] == "scouted":
                r["scout parties"] += 1
                r["scouts sent"] += e["sent"]
                r["scouts lost"] += e["dead"]
                r["reports"] += e["through"]
            else:
                r["strikes"] += 1
                r["strikes won"] += e["won"]
                r["troops lost"] += e["dead"]
                r["defenders killed"] += e["def_dead"]
        return out

    def totals(self):
        t = collections.Counter()
        for r in self.by_village().values():
            t.update(r)
        t["alarms"] = t["scout parties"] + t["strikes"]   # every party shows as an attack on the player's page
        return t

    def notes(self):
        """The bots' own log lines (army.json "log"), in order."""
        lines = []
        for name, b in self.bots.items():
            lines += [(e["time"], name, e["text"]) for e in b.army.data["log"]]
        return [f"{_time.strftime('%d %b %H:%M', _time.localtime(t))} {n}: {x}" for t, n, x in sorted(lines)]

    def summary(self):
        rows = [f"{self.days} days, bots: {', '.join(self.bots)}"]
        for name, r in self.by_village().items():
            rows.append(f"  {name}: " + ", ".join(f"{k} {v}" for k, v in r.items()))
        t = self.totals()
        rows.append("  TOTAL: " + ", ".join(f"{k} {v}" for k, v in sorted(t.items())))
        return "\n".join(rows)


class SimBot:
    def __init__(self, world, name, root, members, bot_names, plan):
        from travbot.army import Army
        from travbot.intel import Hostiles
        self.world, self.name, self.plan = world, name, plan
        self.uid = world.uid(name)
        self.state = root / f"state-{name}"
        self.state.mkdir(parents=True, exist_ok=True)
        self.client = FakeClient(world, name)
        self.hostiles = Hostiles(self.state, bots=bot_names)
        self.feed = {"alliance": {"id": world.players[self.uid]["alliance"],
                                  "name": world.players[self.uid].get("alliance_name")},
                     "members": members, "incoming": []}
        self.hostiles.observe(self.feed)
        self.army = Army(self.client, world.players[self.uid]["tribe"], self.state, self.hostiles, False)

    def villages(self):
        out = []
        for w, v in self.world.villages_of(self.name).items():
            out.append({"id": w, "name": v["name"],
                        "state": {"troops": dict(v["troops"]), "incoming": {"attacks": 0, "first_in": None},
                                  "buildings": {39: {"name": "Rally Point", "level": 10}}, "queue": [],
                                  "fields": {}, "resources": {}}})
        return out

    def train(self, hours):
        """Scouts grow towards what the army wants in the bot's strongest village (training, roughly)."""
        from travbot import combat
        scout = combat.SCOUTS.get(self.world.players[self.uid]["tribe"])
        if not scout:
            return
        vs = self.villages()
        best = max(vs, key=lambda v: sum(combat.attack_power({u: n for u, n in v["state"]["troops"].items()
                                                              if u in combat.offence_units(self.army.tribe)})))
        want = self.army.targets(self.plan, "growth", len(vs), 1).get(scout, 0)
        troops = self.world.villages[best["id"]]["troops"]
        have = sum(v["state"]["troops"].get(scout, 0) for v in vs)
        if have < want:
            troops[scout] = troops.get(scout, 0) + min(want - have, int(SCOUTS_PER_HOUR * hours + 0.5))

    def round(self, map_pop, map_villages):
        seen = self.villages()
        coords = {w: (self.world.villages[w]["x"], self.world.villages[w]["y"]) for w in self.world.villages_of(self.name)}
        self.hostiles.observe(self.feed)
        self.army.learn([v["name"] for v in seen])
        self.army.run_schedule()
        self.army.strikes(seen, coords, self.plan, self.name, set(), map_pop, map_villages=map_villages)
        self.army.joint(self.villages(), coords, self.plan, self.name)
        self.army.save()


def run(days=4, alliance="NORTH", fixture="world-2026-12-17.json", root=None, quiet=True, setup=None):
    """Play `alliance`'s bots for `days` of game time. `setup(world)` may change the world first."""
    import travbot
    from travbot import plan as planmod
    world = World(fixture)
    if setup:
        setup(world)
    root = pathlib.Path(root or tempfile.mkdtemp(prefix="travbot-sim-"))
    if not quiet:
        logging.basicConfig(level=logging.INFO, format="%(message)s")
    else:
        logging.getLogger("travbot").setLevel(logging.WARNING)
    shim = _Time(world.clock)
    saved = {}
    for m in PATCHED:
        mod = sys.modules.get(f"travbot.{m}") or __import__(f"travbot.{m}", fromlist=["x"])
        saved[m] = mod.time
        mod.time = shim
    try:
        (root / "hostiles.json").write_text(json.dumps({"players": world.fixture["hostiles"], "moves": {},
                                                        "strikes": []}), encoding="utf-8")
        plan = planmod.validate({})
        names = [p["name"] for p in world.players.values() if p["bot"] and p.get("alliance_name") == alliance]
        members = [{"uid": world.uid(n), "name": n, "bot": True} for n in names]
        bot_names = {p["name"] for p in world.players.values() if p["bot"]}
        bots = {n: SimBot(world, n, root, members, bot_names, plan) for n in sorted(names)}
        map_villages = {str(w): {"x": v["x"], "y": v["y"], "owner": world.players[v["owner"]]["name"],
                                 "pop": v["pop"]} for w, v in world.villages.items()}
        map_pop = {w: v["pop"] for w, v in world.villages.items()}
        end = world.clock.now + days * 86400
        while world.clock.now < end:
            objectives = json.loads(json.dumps(world.fixture["objectives"]))
            for o in objectives.get("alliances", {}).values():
                o["time"] = world.clock.now   # the alliance's main enemy is chosen again every day
            (root / "objectives.json").write_text(json.dumps(objectives), encoding="utf-8")
            day_end = min(end, world.clock.now + 86400)
            while world.clock.now < day_end:
                for b in bots.values():
                    b.round(map_pop, map_villages)
                    b.train(ROUND_S / 3600)
                world.advance(ROUND_S)
        return Result(world, bots, days)
    finally:
        for m, t in saved.items():
            sys.modules[f"travbot.{m}"].time = t
        if root.name.startswith("travbot-sim-"):
            shutil.rmtree(root, ignore_errors=True)
