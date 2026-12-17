"""Who attacks the alliance: the hostile list (plan 2026-11-13-smarter-bots, section 2; Brandon: "you want an ally
that has your back").

Sources:
- the game's alliance feed (ajax.php?f=tzbot&a=ally, read every round by humans.py): every attack and raid on
  a member's village, the bots' own included, with the attacker's uid, name, village and coordinates;
- the bots' own defence reports: what the attacker sent (so a counter-strike can be sized to it).

A player stays hostile for `counter.hostile_days` after their last attack. Never hostile: the Etruscans (uid 3,
handled as Natar targets), Nature, the Village of the Elders (uid 0), members of the own alliance and the bots
(of either alliance: the bots do not fight each other).
The list is shared by all bot threads (hostiles.json next to the state folders), so an attack on one bot or
member is answered by whichever bot OF THAT ALLIANCE is best placed. Every record keeps which alliance was
attacked and when (2026-12-11): with two bot alliances the one list made the South bots scout a South bot for
raiding a North member, and would have sent them against their own human members the same way.

Attacking again raises the answer (Brandon 2026-12-11, for anyone who attacks): Hostiles.level() is 0 for a first
attack and goes up by one for every further attack on the same alliance within REPEAT_WINDOW_DAYS, to MAX_LEVEL.
Waves that leave within INCIDENT_GAP_S of the first count as one attack. From level 1 the bots send bigger
scouting parties, the whole army, more strikes a day, also at the attacker's other villages (travbot/army.py),
and the player stays hostile EXTRA_DAYS_PER_LEVEL longer per level.
"""
import json
import threading
import time

_LOCK = threading.Lock()
NEVER = {0, 1, 2, 3, 4, 5}   # Village of the Elders, admin accounts, Nature, Etruscans, Taskmaster, Multihunter
INCIDENT_GAP_S = 3600        # movements first seen within an hour of an attack's first one are its waves
REPEAT_WINDOW_DAYS = 14      # attacks this far back count towards "attacked again"
MAX_LEVEL = 3
EXTRA_DAYS_PER_LEVEL = 2     # a repeat attacker stays hostile this much longer per level
ARMY_MAX_AGE_S = 6 * 3600    # a bot's army record (note_army) older than this no longer counts


def _load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"players": {}, "moves": {}, "strikes": []}


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def bot_names(state_dir):
    """Account names of every bot (the state folders next to this one), whichever alliance they are in."""
    out = set()
    for d in state_dir.parent.glob("state*"):
        try:
            out.add(json.loads((d / "bot-account.json").read_text(encoding="utf-8"))["user"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return out


def _alliance_key(feed):
    a = feed.get("alliance")
    return str((a.get("id") or a.get("name") or "?") if isinstance(a, dict) else a)


class Hostiles:
    def __init__(self, state_dir, bots=None):
        self.path = state_dir.parent / "hostiles.json"
        self.bots = set(bot_names(state_dir) if bots is None else bots)
        self.alliance = None    # this bot's alliance (id from the feed), set by observe()
        self.members = set()    # names of its members: never struck, even if they attacked before they joined

    def observe(self, feed, now=None):
        """Record the attacks in an alliance feed. Returns [(attacker name, target owner name)] seen for the first time."""
        if not feed or not feed.get("alliance"):
            return []
        now = now or time.time()
        members = {m["uid"]: m for m in feed.get("members", [])}
        self.alliance = _alliance_key(feed)
        self.members = {m.get("name") for m in members.values()}
        new = []
        with _LOCK:
            data = _load(self.path)
            for inc in feed.get("incoming", []):
                uid = inc.get("from_owner")
                if not uid or uid in NEVER or uid in members or inc.get("from_name") in self.bots:
                    continue
                key = str(inc.get("moveid"))
                if key in data["moves"]:
                    continue
                data["moves"][key] = inc.get("arrives") or now
                p = data["players"].setdefault(str(uid), {"name": inc.get("from_name") or f"player {uid}",
                                                          "villages": {}, "attacks": 0, "first": now,
                                                          "victims": {}, "force": None})
                p["name"] = inc.get("from_name") or p["name"]
                p["villages"][str(inc.get("from"))] = [inc.get("from_x"), inc.get("from_y")]
                p["attacks"] += 1
                p["last"] = now
                p.setdefault("alliances", {})[self.alliance] = now   # which alliance they attacked, and when
                hits = p.setdefault("hits", {}).setdefault(self.alliance, [])   # one time per attack (not per wave)
                if not hits or now - hits[-1] > INCIDENT_GAP_S:
                    hits.append(now)
                p["hits"][self.alliance] = [t for t in hits if now - t <= REPEAT_WINDOW_DAYS * 86400]
                p["last_kind"] = inc.get("kind")
                victim = members.get(inc.get("to_owner"), {}).get("name", "?")
                p["victims"][victim] = p["victims"].get(victim, 0) + 1
                new.append((p["name"], victim))
            # forget movements that have landed long ago
            data["moves"] = {k: t for k, t in data["moves"].items() if now - (t or now) < 7 * 86400}
            _save(self.path, data)
        return new

    def note_force(self, uid, troops, now=None):
        """What an attacker sent (from a defence report), so strikes can be sized to it."""
        if not uid or uid in NEVER or not troops:
            return
        with _LOCK:
            data = _load(self.path)
            p = data["players"].get(str(uid))
            if p is not None:
                p["force"] = {str(u): n for u, n in troops.items()}
                p["force_at"] = now or time.time()
                _save(self.path, data)

    def forces(self):
        """{uid: {unit: n}} of every player whose army a defence report has shown (for the defence estimate)."""
        data = _load(self.path)
        return {int(u): p["force"] for u, p in data["players"].items() if p.get("force")}

    def player(self, uid):
        """The hostile list's record of one player (None if not on it)."""
        return _load(self.path)["players"].get(str(uid))

    def active(self, days, now=None):
        """{uid: record} of players who attacked THIS bot's alliance within `days` (nobody before the first
        alliance feed has been read). Never a bot, never a member of the alliance."""
        now = now or time.time()
        if self.alliance is None:
            return {}
        data = _load(self.path)
        return {int(u): p for u, p in data["players"].items()
                if now - (p.get("alliances") or {}).get(self.alliance, 0)
                <= (days + EXTRA_DAYS_PER_LEVEL * self.level(p, now)) * 86400
                and p.get("name") not in self.bots and p.get("name") not in self.members}

    def level(self, p, now=None):
        """How far the answer to this player is raised: 0 after one attack on this bot's alliance, +1 for every
        further attack within REPEAT_WINDOW_DAYS, at most MAX_LEVEL."""
        now = now or time.time()
        hits = [t for t in (p.get("hits") or {}).get(self.alliance, []) if now - t <= REPEAT_WINDOW_DAYS * 86400]
        return max(0, min(MAX_LEVEL, len(hits) - 1))

    def recent(self, since, now=None):
        """Who attacked THIS bot's alliance since `since`: [(name, attacks)], most attacks first (for the news
        letter, travbot/care.py). Never a bot, never a member."""
        now = now or time.time()
        if self.alliance is None:
            return []
        data = _load(self.path)
        out = []
        for p in data["players"].values():
            n = sum(1 for t in (p.get("hits") or {}).get(self.alliance, []) if since <= t <= now)
            if n and p.get("name") not in self.bots and p.get("name") not in self.members:
                out.append((p["name"], n))
        return sorted(out, key=lambda t: (-t[1], t[0]))

    def strikes_since(self, since, uid=None, bot=None):
        data = _load(self.path)
        return [s for s in data["strikes"] if s["time"] >= since and (uid is None or s["uid"] == uid)
                and (bot is None or s["bot"] == bot)]

    def note_strike(self, uid, bot, target, troops, now=None):
        with _LOCK:
            data = _load(self.path)
            now = now or time.time()
            data["strikes"].append({"uid": uid, "bot": bot, "target": target, "time": now,
                                    "troops": {str(u): n for u, n in troops.items()}})
            data["strikes"] = [s for s in data["strikes"] if now - s["time"] < 14 * 86400]
            _save(self.path, data)

    # --- what the alliance's scouts saw: shared, so five bots do not each scout the same village (2026-12-14) ---

    def scouting(self):
        """{wref (str): record} for THIS bot's alliance. A record: "time" and "def_troops" of the newest report
        (None: no scout came back), "info", "bot", "fails" (parties lost in a row, whichever bot sent them) and
        "sent" (a party is on its way since then)."""
        if self.alliance is None:
            return {}
        return (_load(self.path).get("scouting") or {}).get(self.alliance, {})

    def note_scouts_sent(self, wref, bot, now=None):
        if self.alliance is None:
            return
        with _LOCK:
            data = _load(self.path)
            rec = data.setdefault("scouting", {}).setdefault(self.alliance, {}).setdefault(str(wref), {})
            rec["sent"], rec["sent_by"] = now or time.time(), bot
            _save(self.path, data)

    def note_scouted(self, wref, def_troops, info, bot, now=None, party=0):
        """A scouting report came in (`def_troops` None: the party died; `party`: how many scouts went). Returns
        the parties lost in a row. A lost party does not erase what the last good report saw ("good"), and the
        biggest party lost since then ("lost_party") sets the size of the next one (2026-12-17)."""
        if self.alliance is None:
            return 0
        with _LOCK:
            data = _load(self.path)
            now = now or time.time()
            mine = data.setdefault("scouting", {}).setdefault(self.alliance, {})
            rec = mine.setdefault(str(wref), {})
            rec.update({"time": now, "def_troops": def_troops, "info": info, "bot": bot,
                        "fails": rec.get("fails", 0) + 1 if def_troops is None else 0})
            if def_troops is None:
                rec["lost_party"] = max(rec.get("lost_party", 0), int(party or 0))
            else:
                rec["good"] = {"time": now, "def_troops": def_troops}
                rec.pop("lost_party", None)
            rec.pop("sent", None), rec.pop("sent_by", None), rec.pop("strong", None)
            for w in [w for w, r in mine.items() if now - max(r.get("time", 0), r.get("sent", 0)) > 14 * 86400]:
                del mine[w]
            _save(self.path, data)
            return rec["fails"]

    def note_too_strong(self, wref, now=None):
        """A bot found the village too strong to strike with the newest report: the alliance looks at it again
        after a day (army.SCOUT_STRONG_S), not every six hours. A new report, or a new attack by its owner, ends
        that."""
        if self.alliance is None:
            return
        with _LOCK:
            data = _load(self.path)
            rec = (data.get("scouting") or {}).get(self.alliance, {}).get(str(wref))
            if rec and rec.get("time") and not rec.get("strong"):
                rec["strong"] = now or time.time()
                _save(self.path, data)

    # --- the alliance's armies: who keeps the scouts, and what the bots could strike together (2026-12-17) ---

    def note_army(self, bot, attack, scouts, now=None):
        """This bot's attack power and scouts at home, for the alliance's other bots (one record per bot)."""
        if self.alliance is None:
            return
        with _LOCK:
            data = _load(self.path)
            data.setdefault("armies", {}).setdefault(self.alliance, {})[bot] = {
                "attack": int(attack), "scouts": int(scouts), "time": now or time.time()}
            _save(self.path, data)

    def armies(self, now=None, max_age=ARMY_MAX_AGE_S):
        """{bot: {"attack", "scouts", "time"}} of THIS alliance's bots that reported lately."""
        if self.alliance is None:
            return {}
        now = now or time.time()
        mine = (_load(self.path).get("armies") or {}).get(self.alliance, {})
        return {b: r for b, r in mine.items() if now - r.get("time", 0) <= max_age}

    def scout_bot(self, now=None):
        """The bot that keeps the alliance's scout corps: the one with the biggest army (it strikes most, and
        its corps stands in its army village). Small parties from five bots all died; one big one gets through."""
        arm = self.armies(now)
        return max(arm, key=lambda b: (arm[b]["attack"], b)) if arm else None

    def alliance_attack(self, now=None):
        """The alliance's bots' attack power together (what a joint strike could bring at most)."""
        return sum(r["attack"] for r in self.armies(now).values())

    def tell_once(self, uid, victim, now=None):
        """True the first time a victim is to be told that this player was answered; True again only after the
        player has attacked once more. The strikes go on for `hostile_days`, one letter per strike was too many."""
        with _LOCK:
            data = _load(self.path)
            p = data["players"].get(str(uid))
            if p is None:
                return False
            told = p.setdefault("told", {})
            if told.get(victim, 0) >= p.get("last", 0):
                return False
            told[victim] = now or time.time()
            _save(self.path, data)
            return True

    def summary(self, days, now=None):
        """Short lines for the advisor and the letters: who attacked whom recently."""
        out = []
        for uid, p in sorted(self.active(days, now).items(), key=lambda kv: -kv[1].get("last", 0)):
            victims = ", ".join(f"{v} x{n}" for v, n in p["victims"].items())
            lvl = self.level(p, now)
            out.append(f"{p['name']} (uid {uid}): {p['attacks']} attack(s) on {victims}"
                       + (f"; attacked {lvl + 1} times, answer raised to level {lvl}" if lvl else ""))
        return out[:10]
