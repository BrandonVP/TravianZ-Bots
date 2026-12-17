"""A member asks for an attack: the bot looks first, then says yes or no (Brandon 2026-12-16).

Until now a letter asking for an attack on a hostile player sent half the nearest army at once, whatever stood
in the village. Now the request becomes an "ask" that runs over several rounds, like a player who answers "let
me have a look" and writes again later:

  scout    a report on the village no older than counter.scout_max_age_h is needed (the alliance's shared
           reports count); otherwise this bot's scouts go, once. Scouts that do not come back end it: no.
  gather   the bot opens a joint strike (travbot/ops.py) marked as asked for. The alliance's bots pledge as
           for any joint strike. The member's own army is NOT counted: it cannot be checked, and a wave that
           comes late would turn a win into a loss. Pledges that do not add up by GATHER_MAX_S: no.
  verdict  the calculator passed it. The model, as this ruler, gets the numbers and the bot's own situation
           and may still say no (Brandon: "it can tell the player no"). It cannot say yes to what the
           calculator refused. No answer from the model for VERDICT_WAIT_S: the calculator's word stands.
  go       the operation goes. The member is told the second the waves land and when to land their own army
           (just after the last wave; the armies still fight one by one). After the landing the bot writes
           how it went, from what each wave noted in the operation.
  watch    the alliance already has an operation on that village (another bot was asked, or the bots began
           it themselves): this bot only passes on how it is decided.
  done / off

What does not change: only members of the bot's alliance, only players on the hostile list or the Etruscans
(travbot/letters.py checks that before an ask exists), never a small village or a small player, no catapults
against a player.

The letters say only what happened. A bot that agreed and then cannot march (its army was hit, the departure
was missed) writes that too. Brandon: "I want it to feel like a real player and real players can be
unreliable" - the unreliable part is the real one: slow answers, a ruler who is not keen, an army that is
not home.

The work is split by what it needs: step() runs inside the round (it sends scouts and reads the shared files),
after_round() runs after it (the model's verdict and the letters: a model answer can take minutes and must
not sit in front of a timed wave).
"""
import json
import logging
import math
import time

import requests as http

from . import combat, llm, ops as opsmod, rules, units
from .army import SCOUT_WAIT_S, scout_retry_s

log = logging.getLogger("travbot")

START_AHEAD_S = 3 * 3600     # an attack asked for a later hour is looked at this long before that hour
SCOUT_GIVE_UP_S = 2 * 3600   # no scouts at home for this long: the bot says so and drops it
GATHER_MAX_S = 45 * 60       # pledges that do not add up by then: the answer is no
VERDICT_WAIT_S = 30 * 60     # the model does not answer for this long: the calculator's word stands
LETTER_WAIT_S = 20 * 60      # ... and a letter that is not pressing goes out in plain words
AFTER_S = 25 * 60            # after the landing every bot has had a round to read its report
LAND_AFTER_S = 5             # the member is asked to land this long after the alliance's last wave
MAX_OPEN = 2                 # attacks one bot looks into at a time
KEEP_S = 3 * 86400
OPEN = ("scout", "gather", "verdict", "go", "watch")

VERDICT_SCHEMA = {"type": "object", "properties": {"go": {"type": "boolean"}, "reason": {"type": "string"}},
                  "required": ["go", "reason"]}
TASK = ("You owe {member} word about the attack on {where} that they asked you for. Write {member} a short letter "
        "that says exactly what follows: keep every time, every coordinate and every number as written, leave "
        "nothing out, promise nothing more.\n---\n{text}\n---")


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data.get("asks"), list):
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {"asks": [], "next_id": 1}


def clock(ts, now=None, seconds=True):
    """'21:40:05', with ' tomorrow' when that is not today (server time = the bot's time zone)."""
    now = now or time.time()
    text = time.strftime("%H:%M:%S" if seconds else "%H:%M", time.localtime(ts))
    return text if time.localtime(ts)[:3] == time.localtime(now)[:3] else text + " tomorrow"


def ago(seconds):
    hours = int(seconds // 3600)
    return "less than an hour ago" if hours < 1 else f"{hours} hour{'s' if hours > 1 else ''} ago"


def troops_text(troops):
    """'746 Spartan Riders, 727 Homoioi and 2 more kinds' of {unit id: n}; 'no troops' when empty."""
    rows = sorted(((n, int(u)) for u, n in (troops or {}).items() if n > 0), reverse=True)
    if not rows:
        return "no troops"
    text = ", ".join(f"{n:,} {units.plural(units.name(u)) if n != 1 else units.name(u)}" for n, u in rows[:5])
    more = len(rows) - 5
    return text + (f" and {more} more kind{'s' if more > 1 else ''}" if more > 0 else "")


class Asks:
    def __init__(self, bot, ollama_url, models):
        self.bot = bot
        self.ollama = (ollama_url or "").rstrip("/")
        self.models = models
        self.path = bot.state_dir / "asks.json"
        self.data = _load(self.path)

    # --- the record --------------------------------------------------------------------------------

    @property
    def ops(self):
        return self.bot.army.ops

    @property
    def me(self):
        return self.bot.client.user

    def open(self):
        return [a for a in self.data["asks"] if a["state"] in OPEN]

    def save(self, now=None):
        now = now or time.time()
        self.data["asks"] = [a for a in self.data["asks"]
                             if a["state"] in OPEN or a["outbox"] or now - a.get("ended", now) < KEEP_S]
        if self.bot.dry_run:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def where(a):
        return f"{a['owner']}'s {a.get('village') or 'village'} ({a['x']}|{a['y']})"

    def _new(self, member, tile, owner_uid, etruscan, land_at, state, now, op=None):
        a = {"id": self.data["next_id"], "member": member, "x": tile["x"], "y": tile["y"], "wref": int(tile["wref"]),
             "owner": tile["owner"], "owner_uid": owner_uid, "etruscan": bool(etruscan),
             "village": tile.get("village"), "land_at": land_at, "created": now,
             "start_at": max(now, land_at - START_AHEAD_S) if land_at else now,
             "state": state, "op": op, "outbox": []}
        self.data["next_id"] += 1
        self.data["asks"].append(a)
        return a

    def _queue(self, a, text, must=(), urgent=False, now=None):
        a["outbox"].append({"text": text, "must": list(must), "urgent": urgent, "time": now or time.time()})

    def _off(self, a, kind, now, **more):
        """The answer is no: close the ask and owe the member a letter that says why."""
        a.update(state="off", ended=now, why=kind)
        self._queue(a, self._no_text(a, kind, now, **more), now=now)
        self.bot.army._note(f"no attack on {self.where(a)} for {a['member']}: {kind.replace('_', ' ')}")

    # --- a letter asks for an attack (called by letters.Requests._attack) -----------------------------

    def add(self, member, tile, owner_uid, etruscan, land_at, now=None):
        """Take the request up. Returns (fact for the reply, it counts as one of the member's daily requests)."""
        now = now or time.time()
        alliance = self.bot.hostiles.alliance
        if alliance is None or tile.get("wref") is None:
            return ("You cannot plan an attack right now.", False)
        probe = {"owner": tile["owner"], "village": tile.get("village"), "x": tile["x"], "y": tile["y"]}
        where = self.where(probe)
        mine = self.open()
        if any(a["wref"] == int(tile["wref"]) for a in mine):
            return (f"You are already looking into an attack on {where}; you will write when it is decided.", False)
        op = self.ops.find(alliance, tile["wref"])
        if op and op["state"] == "go" and op["land"] > now:
            return (f"Your alliance already has an attack on {where} under way: {self._go_times(op, now)} "
                    f"You promise nothing more than that.", False)
        if op and op["state"] == "gathering":
            lead = (op.get("ask") or {}).get("bot")
            self._new(member, tile, owner_uid, etruscan, land_at, "watch", now, op=op["id"])
            self.save(now)
            return ((f"{lead} is" if lead and lead != self.me else "The rulers of your alliance are")
                    + f" already gathering the alliance's armies for an attack on {where}, and it is not decided "
                      f"yet. You will write again when it is; you promise nothing yet.", False)
        if op and now - op.get("ended", 0) < opsmod.COOLDOWN_S:
            when = ago(now - op["ended"])
            if op["state"] == "done":
                return (f"Your alliance attacked {where} {when}; you do not go there again today.", False)
            return (f"Your alliance looked at {where} {when} and did not attack ({op.get('why') or 'too strong'}); "
                    f"you do not look at it again today.", False)
        if len(mine) >= MAX_OPEN:
            return (f"You are already looking into {len(mine)} attacks for members; this one has to wait until "
                    f"one of them is decided. You did nothing about it.", False)
        a = self._new(member, tile, owner_uid, etruscan, land_at, "scout", now)
        self.save(now)
        later = ""
        if a["start_at"] > now:
            later = (f" They asked for {clock(land_at, now, seconds=False)}; you will start looking at it about "
                     f"{START_AHEAD_S // 3600} hours before that.")
        return (f"You have NOT promised to attack. You will first look at {where}: your scouts go there if no "
                f"fresh report exists, then you ask the other rulers of your alliance to pledge their armies and "
                f"work out whether the attack can win at a fair price. You will write again with a clear yes or "
                f"no, usually within two or three hours. If it is a yes, that letter names the exact landing time, "
                f"so that they can land their own army just after yours.{later}", True)

    # --- inside the round ----------------------------------------------------------------------------

    def step(self, villages, coords, plan, now=None):
        """One round's work on the open asks. Returns actions (scouting parties sent)."""
        cfg = plan["counter"]
        if self.bot.dry_run or not cfg["enabled"] or not cfg.get("joint", True) \
                or self.bot.hostiles.alliance is None:
            return []
        now = now or time.time()
        actions = []
        for a in self.open():
            if a["start_at"] > now:
                continue
            if a["state"] in ("scout", "gather", "verdict"):
                # this bot's own counter-strike leaves the village alone meanwhile: the member was told to
                # wait for a yes or no, not to watch half an army leave on its own
                skip = self.bot.army.data["skip"]
                skip[str(a["wref"])] = max(skip.get(str(a["wref"]), 0), now + 1800)
            try:
                if a["state"] == "scout":
                    actions += self._scout(a, villages, coords, cfg, now)
                elif a["state"] in ("gather", "verdict"):
                    self._gather(a, cfg, now)
                elif a["state"] == "watch":
                    self._watch(a, now)
                elif a["state"] == "go":
                    self._after(a, now)
            except (KeyError, TypeError, ValueError) as e:   # one ask must not stop the others
                log.warning("ask %s (%s) failed: %s: %s", a["id"], self.where(a), type(e).__name__, e)
        self.save(now)
        return actions

    def _scout(self, a, villages, coords, cfg, now):
        army, host = self.bot.army, self.bot.hostiles
        key = str(a["wref"])
        seen, fails, on_way = army._scout_state(key, host.scouting())
        fresh = bool(seen) and now - seen["time"] <= cfg["scout_max_age_h"] * 3600
        if fresh and seen["def_troops"] is not None:
            self._propose(a, seen, now)
            return []
        if fresh and (a.get("scouts_sent") or now - seen["time"] < scout_retry_s(fails)):
            self._off(a, "scouts_lost", now)   # the party sent for this, or one just before it, died there
            return []
        if now - on_way < SCOUT_WAIT_S:
            return []                          # a party is on its way (this bot's or another's)
        if a.get("scouts_sent"):
            self._off(a, "no_report", now)     # sent once and nothing came back in time
            return []
        scout = combat.SCOUTS.get(self.bot.tribe)
        # one party big enough for what the village showed (travbot/army.py scout_need, 2026-12-17); without a
        # village that holds that many, the best this bot has, if at least scout_min (a member is waiting)
        need, _ = army.scout_need(key, host.scouting(), cfg, fails)
        have = max((v["state"]["troops"].get(scout, 0) for v in villages
                    if coords.get(v["id"]) and rules.find_slot(v["state"], "Rally Point")), default=0) if scout else 0
        n = need if have >= need else have if have >= cfg["scout_min"] else need
        near = []
        for v in villages:
            c = coords.get(v["id"])
            st = v["state"]
            if scout and c and rules.find_slot(st, "Rally Point") and st["troops"].get(scout, 0) >= n:
                near.append((math.hypot(c[0] - a["x"], c[1] - a["y"]), v["name"], v))
        for _, _, v in sorted(near, key=lambda t: t[:2]):
            sent = army._send(v, a["x"], a["y"], 3, {combat.slot_of(scout): n},
                              f"scout {self.where(a)} before the attack {a['member']} asked for", spy=1)
            if not sent:
                self._off(a, "refused", now)
                return []
            a["scouts_sent"] = now
            army.data["scouting"][key] = int(now)
            host.note_scouts_sent(key, self.me, now)
            return sent
        if now - a["start_at"] > SCOUT_GIVE_UP_S:
            self._off(a, "no_scouts", now)
        return []

    def _propose(self, a, seen, now):
        alliance = self.bot.hostiles.alliance
        op = self.ops.find(alliance, a["wref"])
        if op and op["state"] in ("gathering", "go"):
            a.update(state="watch", op=op["id"])   # the alliance was quicker: pass on how it is decided
            return
        if op and now - op.get("ended", 0) < opsmod.COOLDOWN_S:
            self._off(a, "cooldown", now, op=op)
            return
        # the army a hostile player last sent counts in the village it came from only (2026-12-17)
        force = None if a["etruscan"] else combat.army_force(self.bot.hostiles.player(a["owner_uid"]), a["wref"])
        expect = combat.expected_defenders(seen["def_troops"], force)
        a["saw"] = {"time": seen["time"], "troops": {str(u): n for u, n in expect.items()}}
        extra = {"ask": {"bot": self.me, "member": a["member"]}}
        if a.get("land_at"):
            extra["land_at"] = a["land_at"]
        if a["etruscan"]:
            extra.update(etruscan=True, village=a.get("village"))
        op = self.ops.propose(alliance, a["owner_uid"], a["owner"], a["wref"], a["x"], a["y"], expect, self.me, now,
                              extra=extra)
        if op is None:
            return   # another bot proposed in the same minute: the next round finds its operation
        a.update(state="gather", op=op["id"])
        self.bot.army._note(f"gathering the alliance for an attack on {self.where(a)} that {a['member']} asked for")

    def _gather(self, a, cfg, now):
        op = self.ops.get(a["op"])
        if op is None or op["state"] == "off":
            self._off(a, "called_off", now, op=op)
            return
        if op["state"] in ("go", "done"):
            self._went(a, op, now)
            return
        if now - op["created"] < opsmod.GATHER_S:
            return
        op, ok, res, bots = self.ops.evaluate(a["op"], cfg["margin"], now)
        if res is None:
            return
        a["calc"] = {**res, "bots": bots, "pledges": (op.get("last_try") or {}).get("pledges", 0)}
        if ok:
            if a["state"] != "verdict":
                a.update(state="verdict", verdict_since=now)
            return
        a["state"] = "gather"   # armies were withdrawn since the calculator passed it: count again
        a.pop("verdict_since", None)
        if now - op["created"] >= GATHER_MAX_S:
            self.ops.call_off(a["op"], "the armies pledged cannot break it", now)
            self._off(a, "too_strong", now)

    def _watch(self, a, now):
        op = self.ops.get(a["op"])
        if op is None or op["state"] == "done":
            a.update(state="done", ended=now)
        elif op["state"] == "go":
            self._queue(a, f"News about {self.where(a)}: the alliance attacks. {self._go_times(op, now)}",
                        must=self._go_must(a, op, now), urgent=True, now=now)
            a.update(state="done", ended=now)
        elif op["state"] == "off":
            self._off(a, "called_off", now, op=op)

    def _went(self, a, op, now):
        """The operation goes: the member learns when to land."""
        a["state"] = "go"
        r = op.get("result") or {}
        text = (f"About the attack on {self.where(a)} that you asked for: we go. {self._go_times(op, now)} "
                f"By our count the defenders ({troops_text((a.get('saw') or {}).get('troops') or op['defenders'])}) "
                f"will not survive it; we expect to lose troops worth about {r.get('our_loss', 0):,} resources "
                f"against {r.get('their_loss', 0):,} of theirs.")
        if a.get("land_at") and op["land"] - a["land_at"] > 60:
            text += (f" That is later than the {clock(a['land_at'], now, seconds=False)} you asked for: our "
                     f"armies cannot be there sooner.")
        self._queue(a, text, must=self._go_must(a, op, now), urgent=True, now=now)
        self.bot.army._note(f"told {a['member']}: the attack on {self.where(a)} goes, landing "
                            f"{clock(op['land'], now)}")

    def _after(self, a, now):
        op = self.ops.get(a["op"])
        if op is None:
            a.update(state="done", ended=now)
            return
        waves = op.get("waves", [])
        mine = next((w for w in waves if w["bot"] == self.me), None)
        if mine and mine.get("left") is False and not a.get("told_stay") and now < op["land"] + AFTER_S:
            a["told_stay"] = True
            others = " The other armies of the alliance go as planned." if len(waves) > 1 else ""
            self._queue(a, f"Bad news about the attack on {self.where(a)}: my own army did not leave "
                           f"({mine.get('why') or 'it could not'}).{others}", urgent=True, now=now)
        if now < op["land"] + AFTER_S:
            return
        lines, last = [], None
        for w in waves:
            r = w.get("result")
            who = "my army" if w["bot"] == self.me else f"{w['bot']}'s army"
            if w.get("left") is False:
                if not (w["bot"] == self.me and a.get("told_stay")):
                    lines.append(f"{who} did not leave ({w.get('why') or 'it could not'})")
            elif r:
                lines.append(f"{who} sent {r['sent']:,} troops and lost {r['dead']:,}")
                if r.get("defenders") is not None:
                    last = r
            elif w.get("left"):
                lines.append(f"{who} left, but I have not seen its report")
            else:
                lines.append(f"I have no word on {who}")
        text = f"How the attack on {self.where(a)} went: " + "; ".join(lines) + "." if lines else \
            f"The attack on {self.where(a)} is over."
        if last:
            text += (f" The last report counted {last['defenders']:,} defending troops, of which "
                     f"{last.get('def_dead') or 0:,} fell.")
        self._queue(a, text, now=now)
        a.update(state="done", ended=now)

    # --- the letters' wording --------------------------------------------------------------------------

    def _go_times(self, op, now):
        waves = op["waves"]
        first, last = clock(op["land"], now), clock(waves[-1]["land"] + LAND_AFTER_S, now)
        names = ", ".join(w["bot"] for w in waves)
        armies = f"{len(waves)} armies of the alliance ({names}) land" if len(waves) > 1 else \
            f"one army ({names}) lands"
        return (f"{armies} there at {first} server time"
                + (", a few seconds apart" if len(waves) > 1 else "")
                + f". If you send your own army, make it land at {last} or just after, not before: ours are there "
                  f"to break the defence first.")

    def _go_must(self, a, op, now):
        return [time.strftime("%H:%M:%S", time.localtime(op["land"])),
                time.strftime("%H:%M:%S", time.localtime(op["waves"][-1]["land"] + LAND_AFTER_S)),
                f"({a['x']}|{a['y']})"]

    def _no_text(self, a, kind, now, op=None, reason=""):
        where = self.where(a)
        head = f"About the attack on {where} that you asked for: "
        if kind == "scouts_lost":
            return head + ("my scouts did not come back, so the village is well guarded and I cannot tell with "
                           "what. I will not send the alliance's armies in blind. No attack from us this time.")
        if kind == "no_report":
            return head + "my scouts sent no report in time, so I could not judge it. No attack from us this time."
        if kind == "no_scouts":
            return head + ("I had no scouts at home to look at the village first, and I will not send the armies "
                           "in blind. Ask me again another day.")
        if kind == "refused":
            return head + ("the game does not let my troops march there (the player may be under protection). "
                           "No attack from us.")
        if kind == "cooldown":
            when = ago(now - (op or {}).get("ended", now))
            return head + (f"the alliance dealt with that village {when} "
                           f"({(op or {}).get('why') or 'an attack landed'}); we do not go again so soon.")
        if kind == "called_off":
            why = (op or {}).get("why") or "the armies were not enough"
            return head + f"the alliance looked at it and does not attack ({why})."
        if kind == "declined":
            return head + (f"the numbers would allow it, but I decided against it this time. "
                           f"{reason.strip() or 'I do not like the odds.'}")
        calc = a.get("calc") or {}
        saw = troops_text((a.get("saw") or {}).get("troops"))
        if not calc.get("pledges"):
            return head + (f"my scouts saw {saw} there, and none of the alliance's armies is free and in reach "
                           f"right now. No attack from us this time.")
        worth = opsmod.value({int(u): n for u, n in ((a.get("saw") or {}).get("troops") or {}).items()})
        share = int(100 * calc.get("their_loss", 0) / worth) if worth else 0
        if calc.get("won"):   # the armies would win, at a price the alliance does not pay
            return head + (f"my scouts saw {saw} there. {calc['pledges']} of our armies could march and would win, "
                           f"but at a price that is not worth it: troops worth about {calc.get('our_loss', 0):,} "
                           f"resources for {calc.get('their_loss', 0):,} of theirs. So we do not attack.")
        return head + (f"it is too well defended for us right now. My scouts saw {saw}. {calc['pledges']} of our "
                       f"armies could march; together they would kill about {share}% of the defenders and all be "
                       f"lost (troops worth about {calc.get('our_loss', 0):,} resources). So we do not attack. If "
                       f"you go on your own, expect that defence.")

    # --- after the round: the model's verdict, then the letters ----------------------------------------

    def after_round(self, write=None, busy=False, now=None):
        """`write(task)`: the letter as the model words it, or None. `busy`: a timed wave is due soon, so the
        model is not asked (its answer can take minutes); what cannot wait goes out in plain words."""
        now = now or time.time()
        plan = self.bot.last_plan
        if plan is None or self.bot.dry_run:
            return
        for a in [a for a in self.data["asks"] if a["state"] == "verdict"]:
            say = None if busy else self._judge(a, now)
            if say is None:
                if now - a.get("verdict_since", now) < VERDICT_WAIT_S:
                    continue
                say = {"go": True, "reason": ""}
            if say["go"]:
                op = self.ops.decide(a["op"], plan["counter"]["margin"], now, approved=True)
                if op and op["state"] == "go":
                    self._went(a, op, now)
                else:
                    a["state"] = "gather"   # the numbers changed meanwhile: step() counts again
            else:
                self.ops.call_off(a["op"], f"{self.me} decided against it", now)
                self._off(a, "declined", now, reason=say["reason"])
        self._post(write, busy, now)
        self.save(now)

    def _judge(self, a, now):
        """The ruler's own call on an attack the calculator passed: {"go", "reason"}, or None (no answer)."""
        if not self.ollama or not self.models:
            return None
        calc = a.get("calc") or {}
        saw = a.get("saw") or {}
        hit = [v["name"] for v in self.bot.last_seen if v["state"]["incoming"]["attacks"]]
        today = sum(1 for o in self.data["asks"] if o["member"] == a["member"] and now - o["created"] < 86400)
        # the comparisons are made here and given in words: the model misreads bare numbers (2026-12-16, it
        # called 2,000,000 lost for 1,420,000 "a favorable exchange")
        our, their = calc.get("our_loss", 0), calc.get("their_loss", 0)
        if their <= 0 or our <= 0.02 * their:
            price = "FOR: you would lose next to nothing."
        elif our <= 0.6 * their:
            price = (f"FOR: a good price. You would lose far less than the enemy: troops worth about {our:,} "
                     f"resources against {their:,} of theirs.")
        elif our <= 0.95 * their:
            price = (f"FOR: a fair price. You would lose less than the enemy: troops worth about {our:,} resources "
                     f"against {their:,} of theirs.")
        elif our <= 1.1 * their:
            price = (f"NEITHER FOR NOR AGAINST: an even trade. Both sides would lose about the same: troops worth "
                     f"about {our:,} resources on your side, {their:,} on theirs.")
        else:
            price = (f"AGAINST: a bad price. You would lose MORE than the enemy, about {our / their:.1f} times as "
                     f"much: troops worth about {our:,} resources against {their:,} of theirs.")
        age = max(0, int((now - saw.get("time", now)) // 60))
        if age <= 90:
            report = f"FOR: your scouts' report is fresh ({age} minutes old)."
        elif age <= 180:
            report = f"NEITHER FOR NOR AGAINST: your scouts' report is {age // 60} hours old."
        else:
            report = (f"AGAINST: your scouts' report is {age // 60} hours old; the defenders may have changed "
                      f"since.")
        facts = [
            f"{a['member']}, a member of your alliance, asked you to attack {self.where(a)}"
            + (", an Etruscan village." if a["etruscan"] else f". FOR: {a['owner']} attacked your alliance lately."),
            f"Defenders to expect: {troops_text(saw.get('troops'))}. Your war council counted it through: "
            f"{len(calc.get('bots') or [])} of the alliance's armies ({', '.join(calc.get('bots') or [])}) would "
            f"attack in waves seconds apart and wipe out the defenders.",
            price,
            report,
            # a village under attack pledges nothing (Army._pledge), so the plan's armies are not its defence
            (f"A SMALL THING AGAINST: {', '.join(hit)} of your own villages {'is' if len(hit) == 1 else 'are'} "
             f"under attack right now. The armies in this plan come from your other villages."
             if hit else "FOR: none of your own villages is under attack right now."),
        ]
        if today > 2:
            facts.append(f"AGAINST: it is {a['member']}'s request number {today} today.")
        facts.append(f"{a['member']}'s own army is not counted in this; it would land after yours.")
        system = (f"You are {self.me}, a ruler in a Roman-era strategy game. A member of your alliance asked for an "
                  f"attack and your war council says it can win. You decide whether the alliance's armies march. "
                  f"You back your allies, but you do not throw armies away. The facts are marked FOR or AGAINST. "
                  f"With nothing against it, say go. A small thing against it does not stop a good attack. One "
                  f"real thing against it: weigh it against what speaks for the attack; a ruler who owes his ally "
                  f"an answer to an enemy often goes all the same. Two or more real things against it: say no. "
                  f"reason: one plain sentence in the first person that names what decided it, resting ONLY on "
                  f"the facts given, with no numbers that are not in them.")
        for model in self.models:
            try:
                content = llm.chat(self.ollama, model,
                                   [{"role": "system", "content": system},
                                    {"role": "user", "content": "\n".join(facts)}],
                                   VERDICT_SCHEMA, timeout=300, keep_alive="10m", temperature=0.6, num_ctx=2048,
                                   num_predict=200)
                out = json.loads(content)
                if isinstance(out.get("go"), bool):
                    say = {"go": out["go"], "reason": str(out.get("reason") or "").strip()[:300]}
                    log.info("ask: %s on the attack on %s: %s (%s)", self.me, self.where(a),
                             "go" if say["go"] else "no", say["reason"])
                    return say
            except (http.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
                log.warning("verdict by %s failed: %s", model, e)
        return None

    def _post(self, write, busy, now):
        """Send the letters that are owed, oldest first, in the model's words when it keeps the facts."""
        for a in self.data["asks"]:
            while a["outbox"]:
                letter = a["outbox"][0]
                text = None
                if write and not busy:
                    text = write(TASK.format(member=a["member"], where=self.where(a), text=letter["text"]))
                    if text and not all(m in text for m in letter["must"]):
                        log.info("ask: the model's letter lost a time or a place, the plain one goes instead")
                        text = letter["text"] + f"\n\n{self.me}"
                if text is None:
                    if not letter["urgent"] and now - letter["time"] < LETTER_WAIT_S:
                        break   # the model may be back next round
                    text = letter["text"] + f"\n\n{self.me}"
                try:
                    self.bot.client.send_message(a["member"], f"Attack on ({a['x']}|{a['y']})", text)
                except (http.RequestException, ValueError) as e:
                    log.warning("could not write to %s: %s", a["member"], e)
                    return
                a["outbox"].pop(0)
                log.info("ask: wrote %s about %s", a["member"], self.where(a))

    def summary(self):
        return [f"{a['member']} asked for an attack on {self.where(a)}: {a['state']}" for a in self.open()][-5:]
