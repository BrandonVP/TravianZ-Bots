"""Joint strikes: the alliance's bots hit one village in waves that land seconds apart (strategy reset step 5,
2026-12-13).

Until now every bot struck alone, and only when its own army beat the defence with a margin. Against a player
whose army is bigger than any one bot's that never happens: on 13 Dec Phoenixmod's ~2,050 troops defended with
about 155,000 while the best bot attacked with 100,000, so each bot noted "too strong to strike now" and he
farmed the North twice in an evening. Armies cannot be merged in this game - every wave fights the whole defence
on its own - but waves that land together wear it down before he can react: a wave that loses still kills
(attack / defence) ^ 1.5 of the defenders, and the next wave meets what is left.

How it runs (shared file ops.json next to the state folders; every bot thread reads and writes it under a lock):
  1. A bot whose strike is "too strong" proposes an operation on that village, with the defenders it expects
     (what the scouts saw and the army that player last showed, combat.expected_defenders).
  2. For GATHER_S every bot of that alliance pledges, each round, the attack troops of its strongest village in
     range, with the travel time the game gives for them.
  3. decide() plays the waves through the calculator, in the order that costs least. The operation goes when
     the defenders end up dead and the alliance loses no more (in resources) than MAX_LOSS_RATIO of what they
     lose. Only the waves that are needed are sent.
  4. The landing time is the longest march plus GO_BUFFER_S, so every bot has had a round to see it. Each bot
     schedules its departure for landing minus its own march (Army.schedule, sent to the second by
     Army.run_due). Waves land WAVE_GAP_S apart.
A gathering that never reaches "go" ends after OP_MAX_AGE_S; the village is then left alone for COOLDOWN_S.

An operation a member asked for by letter (travbot/asks.py, 2026-12-16) carries "ask": {"bot", "member"}. The
other bots pledge to it as usual, but only the bot that was asked can let it go (decide(approved=True)) or call
it off: the calculator has to pass it first, and then that bot's own judgment. It may carry "land_at", the
landing time the member asked for (kept when the armies can make it), and "etruscan": then the last wave
brings its catapults. Every wave notes whether it left and what its report said (note_wave).

Help the defender gets (2026-12-18). The scouts see a village as it stands; the strike lands up to an hour or
two later. On 18 Dec AILucius sent 603 troops at Phoenixmod's capital, which the scouts had found lightly held;
within 20 minutes AISulla and AIAlaric of his alliance sent defenders there, and all 603 died for about 200 kills.
So each landed operation leaves a lesson: how much more defence stood there than expected (help_in). The
calculator counts HELP_SHARE of the help a player got lately (help_seen), less for a short march, which leaves
the defenders less time to react. It is not a guarantee, and it is not meant to be one (Brandon: "If they only
ever attack when there is a 100% guarantee of success then it could be more of a stalemate"): help may not come,
or not in time. So when the waves would win without the help but not with it, the operation rolls once:
GAMBLE_CHANCE of them go anyway ("risk": True), the rest keep gathering for more waves.
"""
import json
import random
import threading
import time

from . import combat
from .unitstats import STATS

_LOCK = threading.Lock()
GATHER_S = 20 * 60         # pledges are collected at least this long (a bot's round comes at most every 15 min)
PLEDGE_MAX_AGE_S = 30 * 60   # a pledge not renewed for this long no longer counts
OP_MAX_AGE_S = 3 * 3600    # a gathering that has not gone by then is called off
GO_BUFFER_S = 30 * 60      # from "go" to the first departure: every bot gets a round to schedule its wave
WAVE_GAP_S = 3             # seconds between two waves landing
COOLDOWN_S = 12 * 3600     # after an operation (gone or called off) the village is not proposed again this long
MAX_LOSS_RATIO = 1.5       # go only if the alliance loses at most this much per resource the defender loses
                           # (ten bots make ten times a player's income: an even trade and worse still pays)
SMALL_LOSS_SHARE = 0.03    # ... or next to nothing: an empty village has nothing to lose, and is still worth a strike
MAX_WAVES = 8
KEEP_S = 3 * 86400         # finished operations are kept this long (the cooldown and the status page read them)
HELP_MEMORY_S = KEEP_S     # the help a player got in operations that landed this recently is remembered
HELP_SHARE = 0.5           # the calculator counts this share of it: help may not come, or not in time
HELP_FULL_S = 30 * 60      # a march at least this long gives the defenders time to send all of it; shorter, less
GAMBLE_CHANCE = 0.35       # operations that win only if no help comes and go anyway
HELP_RES_PER_DEF = 7       # resources per defence point of help whose units are unknown (a Phalanx: 315 / ~45)


def value(troops):
    """Resources it cost to train {unit id: n}."""
    total = 0
    for u, n in troops.items():
        s = STATS.get(int(u))
        if s and n > 0:
            total += n * (s["wood"] + s["clay"] + s["iron"] + s["crop"])
    return total


def simulate(waves, defenders, margin=1.0, wall=0, extra=0.0):
    """Play `waves` ([{unit id: n}], in landing order) against `defenders` ({unit id: n}) and `extra` defence
    points of expected help, whose defence is taken `margin` times as strong as the stats say (walls and upgrades
    are not known). Returns {"won": the defenders are dead, "used": waves needed, "our_loss", "their_loss"}
    (losses in resources; their loss is counted on the real numbers, not the margin)."""
    alive = 1.0                       # share of the defenders still standing
    worth = value(defenders) + extra * HELP_RES_PER_DEF
    our = 0.0
    for i, wave in enumerate(waves):
        dfn = {int(u): n * alive * margin for u, n in defenders.items()}
        b = combat.battle({int(u): n for u, n in wave.items()}, dfn, wall, extra * alive * margin)
        if b["win"]:
            our += value(wave) * b["att_loss"]
            return {"won": True, "used": i + 1, "our_loss": int(our), "their_loss": int(worth)}
        our += value(wave)
        alive *= 1.0 - b["def_loss"]
    return {"won": False, "used": len(waves), "our_loss": int(our), "their_loss": int(worth * (1 - alive))}


def best_order(pledges, defenders, margin=1.0, extra=0.0):
    """The landing order of `pledges` ([{"bot", "force", ...}]) that kills the defenders at the lowest cost:
    weakest first (the strongest army survives) or strongest first. Returns (ordered pledges that are needed,
    simulate() result) or (None, result of the better failed try)."""
    def attack(p):
        return sum(combat.attack_power({int(u): n for u, n in p["force"].items()}))
    ranked = sorted(pledges, key=lambda p: (-attack(p), p["bot"]))[:MAX_WAVES]
    best = None
    for order in (list(reversed(ranked)), ranked):
        res = simulate([p["force"] for p in order], defenders, margin, extra=extra)
        if res["won"]:
            cand = (order[:res["used"]], res)
            if best is None or not best[1]["won"] or res["our_loss"] < best[1]["our_loss"]:
                best = cand
        elif best is None:
            best = (None, res)
    return best if best else (None, {"won": False, "used": 0, "our_loss": 0, "their_loss": 0})


def acceptable(order, res):
    """The waves win, at a price the alliance accepts."""
    if not order or not res.get("won"):
        return False
    if res["our_loss"] <= MAX_LOSS_RATIO * res["their_loss"]:
        return True
    return res["our_loss"] <= SMALL_LOSS_SHARE * sum(value(p["force"]) for p in order)


def help_in(op):
    """Defence points that stood in the operation's village beyond what it expected, from the report of its
    first wave to land; None when no report tells. A wave that died to the last man saw nothing, but the defence
    was at least its attack."""
    waves = [w for w in op.get("waves", []) if w.get("result")]
    if not waves:
        return None
    w = min(waves, key=lambda w: w["land"])
    r = w["result"]
    inf, cav = combat.attack_power({int(u): n for u, n in w["force"].items()})
    share = inf / max(inf + cav, 1)
    expected = combat.defence_power({int(u): n for u, n in op["defenders"].items()}, share)
    if r.get("def_troops") is not None:
        actual = combat.defence_power({int(u): n for u, n in r["def_troops"].items()}, share)
        return max(0.0, actual - expected)
    if r.get("sent") and (r.get("dead") or 0) >= r["sent"]:
        return max(0.0, inf + cav - expected)
    return None


def help_seen(data, alliance, uid, now):
    """The help (defence points) player `uid` got, on average, in the alliance's operations that landed lately;
    0 when none tells. An operation that met no help counts too: it lowers the average."""
    seen = []
    for op in data["ops"]:
        if op["alliance"] == str(alliance) and op.get("uid") == uid and op["state"] == "done" \
                and now - op.get("land", 0) <= HELP_MEMORY_S:
            h = help_in(op)
            if h is not None:
                seen.append(h)
    return sum(seen) / len(seen) if seen else 0.0


def help_expected(help, travel):
    """The help the calculator counts for a march of `travel` seconds."""
    return HELP_SHARE * help * min(1.0, max(0, travel) / HELP_FULL_S)


def _weigh(op, margin, now, help=0.0):
    """(pledges that still count, the order to send them in or None, simulate() result, help counted)."""
    fresh = [p for p in op["pledges"].values() if now - p["time"] <= PLEDGE_MAX_AGE_S and p.get("travel")]
    extra = help_expected(help, max((p["travel"] for p in fresh), default=0))
    order, res = best_order(fresh, op["defenders"], margin, extra)
    return fresh, order, res, extra


class Ops:
    def __init__(self, root):
        self.path = root / "ops.json"

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data.get("ops"), list):
                return data
        except (OSError, ValueError, AttributeError):
            pass
        return {"ops": [], "next_id": 1}

    def _save(self, data):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _age(data, now):
        """Close what is over: gatherings that never went, operations that have landed."""
        for op in data["ops"]:
            if op["state"] == "gathering" and now - op["created"] > OP_MAX_AGE_S:
                op.update(state="off", ended=now, why="not enough attack pledged in time")
            elif op["state"] == "go" and now > op["land"] + 600:
                op.update(state="done", ended=now)
        data["ops"] = [op for op in data["ops"] if op["state"] in ("gathering", "go") or now - op.get("ended", now) < KEEP_S]

    def propose(self, alliance, uid, name, wref, x, y, defenders, by, now=None, extra=None):
        """Start gathering for a strike on this village unless one is open or just over. Returns the
        operation when a new one was started, else None. `extra`: more fields for the operation ("ask",
        "land_at", "etruscan", "village")."""
        now = now or time.time()
        with _LOCK:
            data = self._load()
            self._age(data, now)
            for op in data["ops"]:
                if op["alliance"] == str(alliance) and op["wref"] == int(wref) and (
                        op["state"] in ("gathering", "go") or now - op.get("ended", 0) < COOLDOWN_S):
                    return None
            op = {"id": data["next_id"], "alliance": str(alliance), "uid": uid, "name": name, "wref": int(wref),
                  "x": x, "y": y, "defenders": {str(u): n for u, n in defenders.items()}, "by": by,
                  "created": now, "state": "gathering", "pledges": {}, **(extra or {})}
            data["next_id"] += 1
            data["ops"].append(op)
            self._save(data)
            return op

    def open(self, alliance, now=None):
        """The alliance's operations that are gathering or under way."""
        now = now or time.time()
        with _LOCK:
            data = self._load()
            before = json.dumps(data)
            self._age(data, now)
            if json.dumps(data) != before:
                self._save(data)
            return [op for op in data["ops"] if op["alliance"] == str(alliance) and op["state"] in ("gathering", "go")]

    def all(self):
        return self._load()["ops"]

    def pledge(self, op_id, bot, pledge, now=None):
        """Set (or with pledge=None withdraw) a bot's pledge on a gathering operation:
        {"vid", "vname", "force": {unit id: n}, "slots": {form slot: n}, "travel": seconds}."""
        now = now or time.time()
        with _LOCK:
            data = self._load()
            for op in data["ops"]:
                if op["id"] == op_id and op["state"] == "gathering":
                    if pledge is None:
                        op["pledges"].pop(bot, None)
                    else:
                        op["pledges"][bot] = {**pledge, "bot": bot, "time": now,
                                              "force": {str(u): n for u, n in pledge["force"].items()},
                                              "slots": {str(s): n for s, n in pledge["slots"].items()}}
                    self._save(data)
                    return True
        return False

    def held(self, alliance, bot, now=None):
        """{village id: operation id} of the villages whose attack troops this bot has pledged to an operation
        that is gathering, or committed to one that has not left yet. They stay at home until then."""
        now = now or time.time()
        out = {}
        for op in self._load()["ops"]:
            if op["alliance"] != str(alliance):
                continue
            if op["state"] == "gathering" and bot in op["pledges"] \
                    and now - op["pledges"][bot]["time"] <= PLEDGE_MAX_AGE_S:
                out[op["pledges"][bot]["vid"]] = op["id"]
            elif op["state"] == "go":
                for w in op["waves"]:
                    if w["bot"] == bot and w["depart"] > now - 60:
                        out[w["vid"]] = op["id"]
        return out

    def find(self, alliance, wref):
        """The alliance's newest operation on this village, whatever its state, or None."""
        mine = [op for op in self._load()["ops"] if op["alliance"] == str(alliance) and op["wref"] == int(wref)]
        return max(mine, key=lambda op: op["created"]) if mine else None

    def get(self, op_id):
        return next((op for op in self._load()["ops"] if op["id"] == op_id), None)

    def help_for(self, alliance, uid, now=None):
        """help_seen() for this player: what a bot's own strike should expect on top of the scouts' count."""
        return help_seen(self._load(), alliance, uid, now or time.time())

    def evaluate(self, op_id, margin, now=None):
        """What decide() would say now, without letting the operation go: (operation, the waves pass the
        calculator, simulate() result, [bots whose waves are needed])."""
        now = now or time.time()
        with _LOCK:
            data = self._load()
            op = next((o for o in data["ops"] if o["id"] == op_id), None)
            if op is None or op["state"] != "gathering":
                return op, False, None, []
            fresh, order, res, extra = _weigh(op, margin, now, help_seen(data, op["alliance"], op.get("uid"), now))
            op["last_try"] = {"time": now, "pledges": len(fresh), **res, "help": int(extra)}
            self._save(data)
            return op, acceptable(order, res), res, [p["bot"] for p in order or []]

    def decide(self, op_id, margin, now=None, approved=False, rng=None):
        """Once the gathering time is over: go if the pledged waves kill the defenders, and the help they got
        lately (help_seen), at an acceptable price; when they win only without the help, a gamble (GAMBLE_CHANCE,
        rolled once per operation with `rng`). Returns the operation (state "go" with "land" and "waves" when it
        goes). An operation a member asked for goes only with `approved` (the asked bot's call,
        travbot/asks.py), and never as a gamble."""
        now = now or time.time()
        with _LOCK:
            data = self._load()
            op = next((o for o in data["ops"] if o["id"] == op_id), None)
            if op is None or op["state"] != "gathering" or now - op["created"] < GATHER_S:
                return op
            if op.get("ask") and not approved:
                return op
            fresh, order, res, extra = _weigh(op, margin, now, help_seen(data, op["alliance"], op.get("uid"), now))
            op["last_try"] = {"time": now, "pledges": len(fresh), **res, "help": int(extra)}
            go = acceptable(order, res)
            if not go and extra > 0 and not op.get("ask"):
                bare, bare_res = best_order(fresh, op["defenders"], margin)
                if acceptable(bare, bare_res):
                    if "gamble" not in op:   # one roll per operation, not one per round
                        op["gamble"] = (rng or random.random)() < GAMBLE_CHANCE
                    if op["gamble"]:
                        order, res, go = bare, bare_res, True
                        op["risk"] = True
            if go:
                # the hour the member asked for when the armies can make it, else as soon as they can
                land = max(now + max(p["travel"] for p in order) + GO_BUFFER_S, op.get("land_at") or 0)
                last = len(order) - 1
                op.update(state="go", land=land, result=res, waves=[
                    # catapults (form slot 8, Etruscan targets) ride with the wave that wins, not with those
                    # that die breaking the defence
                    {"bot": p["bot"], "vid": p["vid"], "vname": p["vname"],
                     "slots": {s: n for s, n in p["slots"].items() if str(s) != "8" or i == last},
                     "force": p["force"], "travel": p["travel"], "land": land + i * WAVE_GAP_S,
                     "depart": land + i * WAVE_GAP_S - p["travel"],
                     **({"ctar1": p["ctar1"]} if p.get("ctar1") and i == last else {})}
                    for i, p in enumerate(order)])
            self._save(data)
            return op

    def call_off(self, op_id, why, now=None):
        """End a gathering operation (the asked bot said no, or its armies do not add up)."""
        now = now or time.time()
        with _LOCK:
            data = self._load()
            for op in data["ops"]:
                if op["id"] == op_id and op["state"] == "gathering":
                    op.update(state="off", ended=now, why=why)
                    self._save(data)
                    return True
        return False

    def note_wave(self, op_id, bot, **info):
        """A bot's word on its own wave of an operation that went: left=True/False (with why), and later
        result={"sent", "dead", "defenders", "def_dead"} from its battle report."""
        with _LOCK:
            data = self._load()
            for op in data["ops"]:
                if op["id"] == op_id:
                    for w in op.get("waves", []):
                        if w["bot"] == bot:
                            w.update(info)
                            self._save(data)
                            return True
        return False

    def summary(self, alliance, now=None):
        """Short lines for the status page and the log."""
        now = now or time.time()
        out = []
        for op in self._load()["ops"]:
            if op["alliance"] != str(alliance):
                continue
            where = f"{op['name']}'s village ({op['x']}|{op['y']})"
            if op["state"] == "gathering":
                out.append(f"gathering for {where}: {len(op['pledges'])} bots pledged")
            elif op["state"] == "go":
                out.append(f"joint strike on {where}: {len(op['waves'])} waves land in {int((op['land'] - now) // 60)} min"
                           + (" (a gamble: it wins only if no help comes)" if op.get("risk") else ""))
            elif op["state"] == "done":
                out.append(f"joint strike on {where} landed {int((now - op['land']) // 3600)} h ago")
        return out[-5:]
