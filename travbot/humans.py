"""Help for the human members of the bot's alliance (plan 2026-10-29-ai-allies-for-players, sitting 3).

The game's feed ajax.php?f=tzbot&a=ally lists the alliance: members (bot or not), their villages and the attacks
coming in on them. From it:

gifts      a young village of an active human member gets resources from the NEAREST bot village (only that bot
           gives), at most once per member per day across all bots (shared ledger next to the state folders),
           at most `human_gift_hours` of the donor village's production, never below the donor's reserve.
           A short template note goes with a gift, at most every few days.
starter    (2026-12-15) a new player still under beginner's protection gets a small fixed shipment once a day:
           members of the alliance, and players in no alliance who started in the alliance's half of the map.
           Only players who are playing (a page in the last day, and more than the sign-up visit). The nearest
           bot gives, from its richest village; if it cannot, the next nearest takes over an hour later. The game
           lets these shipments past its push limit (GameEngine/Market.php, exceedsPushLimit). One note, with the
           first shipment.
defence    villages of human members with an attack coming in become reinforcement targets (Bot.reinforce),
           with a template note to the member when troops are sent.

Letters are templates (diplomacy.template_letter); the bot never reads its inbox - real questions are answered by
hand (mail/mailbot.py).
"""
import json
import logging
import math
import threading
import time

from . import rules
from .diplomacy import join_list, template_letter

log = logging.getLogger(__name__)

ACTIVE_S = 3 * 24 * 3600        # members inactive longer get no gifts (abandoned villages feed raiders)
GIFT_EVERY_S = 24 * 3600        # one gift per member per day, whichever bot gives it
NOTE_EVERY_S = 3 * 24 * 3600    # a gift note at most every 3 days per member
SMALL_FORCE = 100               # reinforcement letters say "not many" below this many troops
STARTER_ACTIVE_S = 24 * 3600    # starter supplies only for players seen in the last day ...
NEVER_PLAYED_S = 600            # ... who did more than sign up (same rule as the invitations, diplomacy.py)
STARTER_NEXT_BOT_S = 3600       # each bot further away waits this much longer before it gives instead
STARTER_RETRY_S = 2 * 3600      # a shipment the game refused is tried again after this, not every round
STARTER_MAX_TOTAL = 6000        # the game's ceiling for a shipment past the push limit (Market::TZ_STARTER_GIFT_MAX)
RES = ("wood", "clay", "iron", "crop")
_LOCK = threading.Lock()        # the bots run as threads of one process and share the ledger


def _load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


class HumanAllies:
    def __init__(self, state_dir):
        self.ledger_path = state_dir.parent / "human_gifts.json"
        self.ally = None

    def refresh(self, client):
        """Read the alliance feed once per round (None when not in an alliance or the game has no feed)."""
        try:
            data = json.loads(client.get("ajax.php?f=tzbot&a=ally"))
            self.ally = data if data.get("alliance") else None
        except ValueError:
            self.ally = None
        return self.ally

    def humans(self, me):
        if not self.ally:
            return []
        return [m for m in self.ally["members"] if not m["bot"] and m["name"] != me]

    def _bot_villages(self):
        return [(v, m["name"]) for m in self.ally["members"] if m["bot"] for v in m["villages"]]

    # --- defence ----------------------------------------------------------------

    def targets(self, me):
        """Reinforcement targets: human members' villages with an attack or raid coming in."""
        if not self.ally:
            return []
        owner = {v["wref"]: m for m in self.humans(me) for v in m["villages"]}
        out = {}
        for a in self.ally["incoming"]:
            m = owner.get(a["to"])
            if not m:
                continue
            v = next(v for v in m["villages"] if v["wref"] == a["to"])
            t = out.setdefault(a["to"], {"name": f"{m['name']}'s {v['name']}", "coords": (v["x"], v["y"]),
                                         "incoming": {"attacks": 0}, "human": m["name"], "village": v["name"],
                                         "arrives": a["arrives"]})
            t["incoming"]["attacks"] += 1
            t["arrives"] = min(t["arrives"], a["arrives"])
        return list(out.values())

    def note_reinforcement(self, client, target, what, me, dry_run, troops=0):
        """Tell the member help is coming (once per reinforcement; Bot.reinforce has its own cooldown).
        `troops` = how many were sent; below SMALL_FORCE the letter says "not many"."""
        if dry_run or not target.get("human"):
            return
        subject, text = template_letter("reinforce", {"me": me, "to": target["human"], "village": target["village"],
                                                      "what": what, "small": troops < SMALL_FORCE})
        client.send_message(target["human"], subject, text)

    # --- gifts ------------------------------------------------------------------

    def gifts(self, client, villages, plan, me, coords, dry_run):
        """Resources for young villages of active human members. `villages`: this bot's villages (with state).
        Returns actions."""
        sp = plan["share"]
        if not self.ally or not sp.get("humans", True):
            return []
        now = time.time()
        bot_villages = self._bot_villages()
        mine = {tuple(coords[v["id"]]): v for v in villages if coords.get(v["id"])}
        actions = []
        for m in self.humans(me):
            if now - m["last_active"] > ACTIVE_S:
                continue
            if m.get("protect", 0) > now and sp.get("starter", True):
                continue   # under beginner's protection: the starter supplies below, not this
            attacked = {a["to"] for a in self.ally["incoming"]}
            young = [v for v in m["villages"] if v["pop"] < sp.get("human_young_pop", 500) and v["wref"] not in attacked]
            if not young:
                continue
            target = min(young, key=lambda v: v["pop"])
            near = min(bot_villages, key=lambda bv: math.hypot(bv[0]["x"] - target["x"], bv[0]["y"] - target["y"]), default=None)
            if not near or near[1] != me:
                continue  # the nearest bot village belongs to another bot: that bot gives
            donor = mine.get((near[0]["x"], near[0]["y"]))
            if not donor or donor["state"]["incoming"]["attacks"]:
                continue
            slot = rules.find_slot(donor["state"], "Marketplace")
            if not slot:
                continue
            with _LOCK:
                ledger = _load(self.ledger_path, {})
                rec = ledger.get(str(m["uid"]), {})
                if now - rec.get("gift", 0) < GIFT_EVERY_S:
                    continue
                if donor["id"] is not None:
                    client.select_village(donor["id"])
                market = client.market(slot)
                if not market or market["merchants"] <= 0:
                    continue
                state = client.village()
                ship = self._gift(state, sp, market["merchants"] * market["carry"], (donor.get("reserved") or {}).get("cost"))
                if not ship:
                    continue
                what = join_list([f"{n} {k}" for k, n in ship.items() if n])
                log.info("[%s] %sgift %s to %s's %s (%s|%s)", donor["name"], "[dry-run] " if dry_run else "",
                         what, m["name"], target["name"], target["x"], target["y"])
                if not dry_run:
                    if not client.send_resources(slot, target["x"], target["y"], ship):
                        log.info("[%s] the game refused the gift to %s", donor["name"], m["name"])
                        continue
                    rec["gift"] = now
                    if now - rec.get("note", 0) >= NOTE_EVERY_S:
                        subject, text = template_letter("gift", {"me": me, "to": m["name"], "village": target["name"],
                                                                 "what": what})
                        client.send_message(m["name"], subject, text)
                        rec["note"] = now
                    ledger[str(m["uid"])] = rec
                    _save(self.ledger_path, ledger)
                actions.append({"action": "send", "name": f"gift to {m['name']}'s {target['name']}", "slot": slot,
                                "reason": what, "village": donor["name"], "time": int(now)})
        return actions

    @staticmethod
    def _gift(state, sp, space, reserved_cost=None):
        """At most `human_gift_hours` of each resource's production, never below the donor's reserve, fitting the
        merchants. None if not worth sending."""
        hours = sp.get("human_gift_hours", 1.0)
        keep_share = max(sp["donor_keep_share"], sp.get("ally_keep_share", 0))
        want = {}
        for k in ("wood", "clay", "iron", "crop"):
            r = state["resources"][k]
            keep = max(int(keep_share * r["cap"]), (reserved_cost or {}).get(k, 0))
            want[k] = max(0, min(int(max(r["prod"], 0) * hours), r["amount"] - keep))
        total = sum(want.values())
        if total <= 0 or space <= 0:
            return None
        if total > space:
            f = space / total
            want = {k: int(v * f) for k, v in want.items()}
        if sum(want.values()) < sp.get("human_min_gift", 300):
            return None
        return want

    # --- starter supplies for new players (2026-12-15) ----------------------------

    def _half(self):
        """The alliance's half of the map: where most of its bots have their capital."""
        halves = ["north" if v.get("corner") in (1, 2) else "south"
                  for m in self.ally["members"] if m["bot"] for v in m["villages"] if v.get("capital")]
        return max(set(halves), key=halves.count) if halves else None

    def newcomers(self, client, me, now=None):
        """Players this alliance's bots look after while beginner's protection lasts: its human members, and
        players in no alliance who started in its half. Only those who are playing. Each: {"uid", "name",
        "village": {"name", "x", "y"}, "member"}."""
        if not self.ally:
            return []
        now = now or time.time()
        found = [dict(m, village=next((v for v in m["villages"] if v.get("capital")), None)
                      or min(m["villages"], key=lambda v: v["pop"], default=None), member=True)
                 for m in self.humans(me)]
        half = self._half()
        feed = client.feed("recruits") if half else None
        member_ids = {m["uid"] for m in self.ally["members"]}
        for p in (feed or {}).get("players", []):
            if p.get("half") == half and p["uid"] not in member_ids:
                found.append(dict(p, village=p["capital"], member=False))
        out = []
        for p in found:
            if not p["village"] or p.get("protect", 0) <= now:
                continue   # no village, protection over, or the game does not say (older feed)
            if now - p.get("last_active", 0) > STARTER_ACTIVE_S:
                continue
            if p.get("registered") and p["last_active"] - p["registered"] < NEVER_PLAYED_S:
                continue   # signed up and never came back
            out.append(p)
        return out

    def starter_gifts(self, client, villages, plan, me, coords, dry_run):
        """A small fixed shipment a day for every newcomer (see newcomers()). `villages`: this bot's villages (with
        state). Returns actions."""
        sp = plan["share"]
        if not self.ally or not sp.get("starter", True):
            return []
        want = {k: int(sp.get("starter_crop" if k == "crop" else "starter_each", 0)) for k in RES}
        if sum(want.values()) <= 0:
            return []
        if sum(want.values()) > STARTER_MAX_TOTAL:   # the game would hold it against the push limit
            f = STARTER_MAX_TOTAL / sum(want.values())
            want = {k: int(n * f) for k, n in want.items()}
        every = sp.get("starter_every_h", 24) * 3600
        now = time.time()
        actions = []
        donors = sorted((v for v in villages if rules.find_slot(v["state"], "Marketplace")
                         and not v["state"]["incoming"]["attacks"]),
                        key=lambda v: -sum(v["state"]["resources"][k]["amount"] for k in RES))
        if not donors:
            return []
        for p in self.newcomers(client, me, now):
            t = p["village"]
            # the bots of the alliance, nearest first: this one gives at once when it is the nearest, an hour
            # later for every bot that is nearer (they had their chance: no merchants, under attack ...)
            away = {}
            for bv, owner in self._bot_villages():
                d = math.hypot(bv["x"] - t["x"], bv["y"] - t["y"])
                away[owner] = min(away.get(owner, d), d)
            order = sorted(away, key=lambda n: (away[n], n))
            if me not in order:
                continue
            with _LOCK:
                ledger = _load(self.ledger_path, {})
                rec = ledger.get(str(p["uid"]), {})
                if "starter_seen" not in rec and not dry_run:
                    rec["starter_seen"] = now
                    ledger[str(p["uid"])] = rec
                    _save(self.ledger_path, ledger)
                due = max(rec.get("starter_seen", now), rec.get("starter", 0) + every,
                          rec.get("starter_refused", 0) + STARTER_RETRY_S)
                if now < due + order.index(me) * STARTER_NEXT_BOT_S:
                    continue
                ship = donor = slot = None
                why = []
                for v in donors:
                    slot = rules.find_slot(v["state"], "Marketplace")
                    if v["id"] is not None:
                        client.select_village(v["id"])
                    market = client.market(slot)
                    if not market or market["merchants"] <= 0:
                        why.append(f"{v['name']}: no merchants free")
                        continue
                    ship = self._starter(client.village(), want, market["merchants"] * market["carry"])
                    if ship:
                        donor = v
                        break
                    why.append(f"{v['name']}: too little in stock or too few merchants")
                if not ship:
                    log.info("no starter supplies for %s this round (%s)", p["name"], "; ".join(why))
                    continue
                what = join_list([f"{n} {k}" for k, n in ship.items() if n])
                log.info("[%s] %sstarter supplies %s to %s's %s (%s|%s)%s", donor["name"],
                         "[dry-run] " if dry_run else "", what, p["name"], t["name"], t["x"], t["y"],
                         "" if p["member"] else " - in no alliance yet")
                if not dry_run:
                    if not client.send_resources(slot, t["x"], t["y"], ship):
                        log.info("[%s] the game refused the starter supplies for %s", donor["name"], p["name"])
                        rec["starter_refused"] = now
                        ledger[str(p["uid"])] = rec
                        _save(self.ledger_path, ledger)
                        continue
                    rec["starter"] = now
                    rec["starter_count"] = rec.get("starter_count", 0) + 1
                    rec.pop("starter_refused", None)
                    if not rec.get("starter_note"):
                        subject, text = template_letter("starter", {"me": me, "to": p["name"], "village": t["name"],
                                                                    "what": what, "member": p["member"]})
                        client.send_message(p["name"], subject, text)
                        rec["starter_note"] = now
                    ledger[str(p["uid"])] = rec
                    _save(self.ledger_path, ledger)
                actions.append({"action": "send", "name": f"starter supplies to {p['name']}'s {t['name']}",
                                "slot": slot, "reason": what, "village": donor["name"], "time": int(now)})
        return actions

    @staticmethod
    def _starter(state, want, space):
        """The fixed shipment, as far as the village has it and the free merchants carry it. None when less than
        half of it can go (a poor village does not send a token). What the village is saving for a building is
        NOT held back: a capital is always saving for something, and on the first morning (2026-12-15) that kept
        the nearest bot from sending 3,500 out of 64,000."""
        ship = {k: max(0, min(want[k], int(state["resources"][k]["amount"]))) for k in RES}
        total = sum(ship.values())
        if total > space > 0:
            ship = {k: int(n * space / total) for k, n in ship.items()}
        if space <= 0 or sum(ship.values()) < sum(want.values()) / 2:
            return None
        return ship
