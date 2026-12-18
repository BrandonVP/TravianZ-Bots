"""Help for the human members of the bot's alliance (plan 2026-10-29-ai-allies-for-players, sitting 3).

The game's feed ajax.php?f=tzbot&a=ally lists the alliance: members (bot or not), their villages and the attacks
coming in on them. From it:

focus      (Brandon 2026-12-16: "focusing on the lowest active player or a few players if we had more") the
           alliance's bots look after its SMALLEST active human members: one for every three who are playing, at
           most three, and only while a member is smaller than the alliance's bots are on average. The supplies
           below and the letters in travbot/care.py go to them.
gifts      a member in the focus gets resources once a day, across all bots (shared ledger next to the state
           folders): up to `human_gift_max` in all, most of what the village is LOWEST on (the game's feed gives
           a human member's stores as they stand at that moment; while they are full the gift waits, because
           the game sends home what does not fit; until 2026-12-16 the gift was an hour of whatever the donor produced, and a
           member short of clay got iron twice), never filling a resource past GIFT_FILL of the village's
           storage. The nearest bot gives, from the village that holds most
           of what is wanted; a bot that cannot give at least half of it gives nothing, and the next nearest
           takes over an hour later. A short template note goes with the first gift
           and then at most once a week (the letters in care.py say the rest).
starter    (2026-12-15) a new player still under beginner's protection gets a small fixed shipment once a day:
           members of the alliance, and players in no alliance who started in the alliance's half of the map.
           Only players who are playing (a page in the last day, and more than the sign-up visit). The nearest
           bot gives, from its richest village; if it cannot, the next nearest takes over an hour later. The game
           lets these shipments past its push limit (GameEngine/Market.php, exceedsPushLimit). One note, with the
           first shipment.
defence    villages of human members with an attack coming in become reinforcement targets (Bot.reinforce),
           with a template note to the member when troops are sent: ONE note for all the alliance's bots
           (2026-12-18; Kat of the Dead had 13 in 12 hours, one per bot per attack). Each bot that sends troops
           adds them to a shared note (help_letters.json next to the state folders); HELP_LETTER_GATHER_S after
           the first, or sooner when the attack lands first, one of the bots that sent troops writes it.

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
NOTE_EVERY_S = 7 * 24 * 3600    # a gift note at most once a week per member (the same few lines every 3 days read like a machine)
FOCUS_MAX = 3                   # members looked after at a time, at most ...
FOCUS_PER = 3                   # ... one for every this many active human members (rounded up)
GIFT_FILL = 0.8                 # a gift never fills a resource past this share of the receiving village's storage
GIFT_SPLIT = {"wood": 2, "clay": 2, "iron": 2, "crop": 1}   # when the game does not say what the village holds
GIFT_KEEP_S = 14 * 24 * 3600    # how long the ledger remembers single gifts (for the news letter)
SMALL_FORCE = 100               # reinforcement letters say "not many" below this many troops
STARTER_ACTIVE_S = 24 * 3600    # starter supplies only for players seen in the last day ...
NEVER_PLAYED_S = 600            # ... who did more than sign up (same rule as the invitations, diplomacy.py)
STARTER_NEXT_BOT_S = 3600       # each bot further away waits this much longer before it gives instead
STARTER_RETRY_S = 2 * 3600      # a shipment the game refused is tried again after this, not every round
STARTER_MAX_TOTAL = 6000        # the game's ceiling for a shipment past the push limit (Market::TZ_STARTER_GIFT_MAX)
HELP_LETTER_GATHER_S = 12 * 60    # the bots' reinforcements are gathered this long into one letter ...
HELP_LETTER_EARLY_S = 5 * 60      # ... unless the attack lands within this much: then it goes at once
HELP_LETTER_GROUP_S = 3 * 3600    # help for the same village within this time answers one attack: one letter
HELP_LETTER_KEEP_S = 2 * 86400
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
        self.letters_path = state_dir.parent / "help_letters.json"   # the shared "help is on the way" notes
        self.ally = None
        self._looked_after = None   # names last logged (so the log says when the focus changes)
        self._full = set()          # members whose storage was full last round (logged once, not every round)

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

    def note_reinforcement(self, client, target, what, me, dry_run, troops=0, now=None):
        """Add this bot's reinforcement to the alliance's letter to the member (send_help_letters writes it).
        `troops` = how many were sent; a letter for one bot's help below SMALL_FORCE says "not many"."""
        if dry_run or not target.get("human"):
            return
        now = now or time.time()
        key = f"{target['human']}|{target['village']}"
        with _LOCK:
            data = _load(self.letters_path, {"letters": []})
            data["letters"] = [l for l in data["letters"] if now - l["created"] < HELP_LETTER_KEEP_S]
            cur = next((l for l in reversed(data["letters"])
                        if l["key"] == key and now - l["created"] < HELP_LETTER_GROUP_S), None)
            if cur is None:
                cur = {"key": key, "human": target["human"], "village": target["village"], "created": now,
                       "arrives": target.get("arrives") or 0, "parts": {}, "sent": None}
                data["letters"].append(cur)
            # help that comes after the letter went is not written about again
            cur.setdefault("parts" if cur["sent"] is None else "late", {})[me] = {"what": what, "troops": troops}
            _save(self.letters_path, data)
        self.send_help_letters(client, me, dry_run, now)

    def send_help_letters(self, client, me, dry_run=False, now=None):
        """Write the alliance's notes that are due and that this bot has troops in (every round, and right after
        it sends troops). Returns the members written to."""
        if dry_run:
            return []
        now = now or time.time()
        with _LOCK:
            data = _load(self.letters_path, {"letters": []})
            due = [l for l in data["letters"] if l["sent"] is None and me in l["parts"]
                   and (now - l["created"] >= HELP_LETTER_GATHER_S
                        or (l["arrives"] and l["arrives"] - now <= HELP_LETTER_EARLY_S))]
            for l in due:   # claimed before writing, so another bot's thread does not write it too
                l.update(sent=now, sent_by=me)
            if due:
                _save(self.letters_path, data)
        done = []
        for l in due:
            subject, text = template_letter("reinforce", {"me": me, "to": l["human"], "village": l["village"],
                                                          "parts": l["parts"], "small_force": SMALL_FORCE})
            try:
                client.send_message(l["human"], subject, text)
                done.append(l["human"])
            except Exception as e:   # the next round tries again
                log.warning("could not write to %s: %s", l["human"], e)
                with _LOCK:
                    data = _load(self.letters_path, {"letters": []})
                    for x in data["letters"]:
                        if x["key"] == l["key"] and x["created"] == l["created"]:
                            x["sent"] = None
                    _save(self.letters_path, data)
        return done

    # --- gifts ------------------------------------------------------------------

    def focus(self, me, now=None):
        """The members this alliance's bots look after: its smallest active human members (see the module text).
        Smallest first."""
        if not self.ally:
            return []
        now = now or time.time()

        def size(m):
            return sum(v["pop"] for v in m["villages"])
        active = [m for m in self.humans(me) if m["villages"] and now - m.get("last_active", 0) <= ACTIVE_S]
        bots = [size(m) for m in self.ally["members"] if m["bot"] and m["villages"]]
        if not active or not bots:
            return []
        n = max(1, min(FOCUS_MAX, math.ceil(len(active) / FOCUS_PER)))
        small = sorted(active, key=lambda m: (size(m), m["uid"]))[:n]
        return [m for m in small if size(m) < sum(bots) / len(bots)]

    def bot_order(self, x, y):
        """The alliance's bots, nearest to (x|y) first: [(name, distance of its nearest village)]."""
        away = {}
        for bv, owner in self._bot_villages():
            d = math.hypot(bv["x"] - x, bv["y"] - y)
            away[owner] = min(away.get(owner, d), d)
        return sorted(away.items(), key=lambda kv: (kv[1], kv[0]))

    def gifts(self, client, villages, plan, me, coords, dry_run):
        """Resources for the members in the focus, most of what their village is lowest on. `villages`: this
        bot's villages (with state). Returns actions."""
        sp = plan["share"]
        if not self.ally or not sp.get("humans", True) or sp.get("human_gift_max", 0) <= 0:
            return []
        now = time.time()
        donors = [v for v in villages if rules.find_slot(v["state"], "Marketplace")
                  and not v["state"]["incoming"]["attacks"]]
        if not donors:
            return []
        attacked = {a["to"] for a in self.ally["incoming"]}
        actions = []
        focus = self.focus(me, now)
        if [m["name"] for m in focus] != self._looked_after:
            self._looked_after = [m["name"] for m in focus]
            log.info("looking after: %s", join_list(self._looked_after) or "nobody (no small active human member)")
        for m in focus:
            if m.get("protect", 0) > now and sp.get("starter", True):
                continue   # under beginner's protection: the starter supplies below, not this
            calm = [v for v in m["villages"] if v["wref"] not in attacked]
            if not calm:
                continue   # resources sent into an attack feed the attacker
            target = min(calm, key=lambda v: v["pop"])
            order = [name for name, _ in self.bot_order(target["x"], target["y"])]
            if me not in order:
                continue
            with _LOCK:
                ledger = _load(self.ledger_path, {})
                rec = ledger.get(str(m["uid"]), {})
                if "gift_seen" not in rec and not dry_run:
                    rec["gift_seen"] = now
                    ledger[str(m["uid"])] = rec
                    _save(self.ledger_path, ledger)
                # the nearest bot gives when the gift is due, each bot further away an hour later (the nearer
                # ones had their chance: no merchants, under attack, nothing to spare)
                due = max(rec.get("gift_seen", now), rec.get("gift", 0) + GIFT_EVERY_S,
                          rec.get("gift_refused", 0) + STARTER_RETRY_S)
                if now < due + order.index(me) * STARTER_NEXT_BOT_S:
                    continue
                # nothing fits: the game delivers only what the storage holds and the rest rides home (of 896
                # sent to one member in three days, 41 arrived). The gift stays due, and goes in the round after
                # the member has built with what they have - which is when they are at the game to see it come.
                unlimited = {"resources": {k: {"amount": 10 ** 9, "cap": 10 ** 9} for k in RES}}
                if not self._gift(unlimited, sp, sp["human_gift_max"], target):
                    if m["uid"] not in self._full:
                        self._full.add(m["uid"])
                        log.info("no supplies for %s for now: %s is full (the gift goes when there is room)",
                                 m["name"], target["name"])
                    continue
                self._full.discard(m["uid"])
                # the village that can give most of what is wanted first (of two that can, the richer); one
                # that cannot give it is not asked at all
                able = [(v, self._gift(v["state"], sp, sp["human_gift_max"], target)) for v in donors]
                ship = donor = slot = None
                why = [] if any(a[1] for a in able) else ["no village can spare half of what is wanted"]
                for v, _ in sorted((a for a in able if a[1]), key=lambda a: (
                        -sum(a[1].values()), -sum(a[0]["state"]["resources"][k]["amount"] for k in RES))):
                    slot = rules.find_slot(v["state"], "Marketplace")
                    if v["id"] is not None:
                        client.select_village(v["id"])
                    market = client.market(slot)
                    if not market or market["merchants"] <= 0:
                        why.append(f"{v['name']}: no merchants free")
                        continue
                    ship = self._gift(client.village(), sp, market["merchants"] * market["carry"], target)
                    if ship:
                        donor = v
                        break
                    why.append(f"{v['name']}: too few merchants free or too little in stock")
                if not ship:
                    log.info("no supplies for %s this round (%s)", m["name"], "; ".join(why))
                    continue
                what = join_list([f"{n:,} {k}" for k, n in ship.items() if n])
                log.info("[%s] %sgift %s to %s's %s (%s|%s)", donor["name"], "[dry-run] " if dry_run else "",
                         what, m["name"], target["name"], target["x"], target["y"])
                if not dry_run:
                    if not client.send_resources(slot, target["x"], target["y"], ship):
                        log.info("[%s] the game refused the gift to %s: %s", donor["name"], m["name"],
                                 getattr(client, "send_error", None) or "no reason given")
                        rec["gift_refused"] = now
                        ledger[str(m["uid"])] = rec
                        _save(self.ledger_path, ledger)
                        continue
                    rec["gift"] = now
                    rec.pop("gift_refused", None)
                    rec["gifts"] = [g for g in rec.get("gifts", []) if now - g[0] < GIFT_KEEP_S] \
                        + [[now, sum(ship.values())]]
                    if now - rec.get("note", 0) >= NOTE_EVERY_S:
                        most = max(ship, key=ship.get)
                        subject, text = template_letter("gift", {
                            "me": me, "to": m["name"], "village": target["name"], "what": what,
                            "again": bool(rec.get("note")),
                            "most": most if ship[most] > 0.5 * sum(ship.values()) else None})
                        client.send_message(m["name"], subject, text)
                        rec["note"] = now
                    ledger[str(m["uid"])] = rec
                    _save(self.ledger_path, ledger)
                actions.append({"action": "send", "name": f"gift to {m['name']}'s {target['name']}", "slot": slot,
                                "reason": what, "village": donor["name"], "time": int(now)})
        return actions

    @staticmethod
    def _gift(state, sp, space, target=None):
        """What one shipment holds: up to `human_gift_max` in all and what the free merchants carry. When the game says what the receiving village holds (`target` with "res",
        "store", "granary"), the gift goes to what stands LOWEST there: the levels are raised together from the
        bottom, like water poured into the lowest of four glasses, and no resource is filled past GIFT_FILL of
        its storage. Otherwise two parts each of wood, clay and iron to one of crop.
        A donor that cannot give at least half of that gives nothing - it does not send iron in place of the
        clay that is wanted; another village or the next bot may have it.
        The donor holds nothing back, as with the starter supplies (_starter). Until 2026-12-16 it kept 30% of
        its storage, which sounds careful and meant that clay and wood were never given: the bots' warehouses
        hold up to a million and their villages a few thousand of each, because they build with all they have,
        while iron and crop pile up - so a member short of clay was sent iron. A gift is an hour or so of one
        village's production; the building it delays is not worth a rule. None if not worth sending."""
        budget = min(int(sp.get("human_gift_max", 0)), int(space))
        if budget <= 0:
            return None
        have = {k: max(0, int(state["resources"][k]["amount"])) for k in RES}
        res = (target or {}).get("res")
        if res and target.get("store") and target.get("granary"):
            cap = {k: target["granary"] if k == "crop" else target["store"] for k in RES}

            def at(level):   # what goes when every resource is raised to this share of its storage
                return {k: max(0, int(level * cap[k]) - int(res.get(k, 0))) for k in RES}
            lo, hi = 0.0, GIFT_FILL
            if sum(at(hi).values()) > budget:
                for _ in range(40):
                    mid = (lo + hi) / 2
                    if sum(at(mid).values()) > budget:
                        hi = mid
                    else:
                        lo = mid
                wanted = at(lo)
            else:
                wanted = at(hi)
        else:
            parts = sum(GIFT_SPLIT.values())
            wanted = {k: budget * GIFT_SPLIT[k] // parts for k in RES}
        ship = {k: min(have[k], wanted[k]) for k in RES}
        if sum(ship.values()) < max(sp.get("human_min_gift", 300), sum(wanted.values()) / 2):
            return None
        return ship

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
            order = [name for name, _ in self.bot_order(t["x"], t["y"])]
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
                        log.info("[%s] the game refused the starter supplies for %s: %s", donor["name"], p["name"],
                                 getattr(client, "send_error", None) or "no reason given")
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
