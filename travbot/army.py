"""The army (plan 2026-11-13-smarter-bots): an attack army in the army village, research and upgrades, Town Hall
celebrations, and the counter-strike against players who attack the alliance.

Fair play (Brandon 2026-11-13: no heavy raiding of active players; "you want an ally that has your back"):
- the bots attack a human only when that player is on the hostile list (attacked a bot or a member of the
  bot's OWN alliance within `counter.hostile_days`), at most `per_target_per_day` strikes on one player (all
  bots together) and `per_bot_per_day` per bot;
- never a village below `min_target_pop`, never a player under beginners protection (the game refuses anyway);
- normal attacks with infantry/cavalry and rams only: no catapults and no chiefs against humans;
- the force is sized to win with a margin and to roughly what the attacker sent (`size_factor`), not more, but
  never less than `min_share` of the army at home: an empty village and an unknown attacker used to mean a
  "strike" of one soldier of each kind;
- a scouting run comes first, so the bots don't throw troops at an army they can't beat. Since 2026-12-17 a
  party is sized to the village (combat.scout_party, scout_need below): to the scouts its last good report
  showed, so that at most counter.scout_max_loss of the party dies; scout_first (100) for a village never seen;
  after a lost party at least scout_grow (4) times the biggest one lost. A bot without that many scouts in one
  village sends none (it says so once a day): the game kills every attacking scout while the defence is the
  bigger, so small parties all died (13-17 Dec: 611 scouts lost, 558 at Avenger's capital in parties of 3-40,
  where 100 get through for about 28). The bot with the alliance's biggest army keeps counter.scout_corps
  scouts for this (Hostiles.scout_bot); the others keep army.scouts. Lost parties are followed after half an
  hour, an hour, two hours; after four the village is left alone for a day (2026-12-14).
- a village whose last good report (since its owner last attacked) shows more than all the alliance's bots
  could strike together is not scouted for a day: a report would change nothing (2026-12-17).
- a player's army (the "force" a defence report showed) is expected in the villages they attacked from only,
  not in all of them (2026-12-17: Phoenixmod's one army made his three empty villages "too strong" for four
  days; nothing was struck and they were scouted again and again). A won strike's report counts as a scouting
  report (every defender fell), and the alliance's next strike on that village waits 3-6 hours, a joint
  strike included. While the day's strikes on a player are used up, a village with a report is scouted again
  after a day, not after six hours. tests/test_sim.py plays four days of this offline.
- scouting is shared within the alliance (hostiles.json, travbot/intel.py): one bot's report, or its dead
  scouts, counts for all of them, and no bot sends a party while another's is on its way (2026-12-14: five
  North bots each scouted each of the main enemy's five villages every six hours).
  A village found too strong to strike is scouted again after a day, not after six hours, unless its owner
  attacks in between: every party is an alarm on the player's phone, and one that loses nobody leaves the
  player no report to explain it (2026-12-14, Phoenixmod: 59 parties in 36 hours).
Catapults are trained from the relics phase for Etruscan (Natar) targets only (relics, Wonder support).

A strike leaves from whichever village holds attack troops, strongest first, not only from the village with the
army role (2026-12-11): the army stands where it was trained, which is the capital for a young account.
Brandon 2026-12-11 "a little more aggressive": hostile for 5 days (was 3), two strikes a day on one player
(was one), at least three quarters of the army (was half), within 30 squares (was 25).

Attacking again raises the answer (Brandon 2026-12-11, for anyone; levels in travbot/intel.py). From the second
attack on: the villages that strike keep twice (three, four times) as many scouts, the whole army
goes instead of three quarters, one more strike a day per level, the same bot again after 3 hours instead of 6,
and every village of the player that the bot's map knows is a target, not only the ones they attacked from.
The margin, the minimum population and "no catapults, no chiefs" do not change.

Timed sends ("land at 20:00", from letters) are kept in army.json and fired when due; the game has no scheduled
departure, so the bot reads the travel time from the confirmation page and waits.
"""
import json
import logging
import math
import time

from . import combat, ops, rules, strategist, units
from .ops import Ops
from .unitstats import STATS

log = logging.getLogger("travbot")

PHASE_ARMY = {"opening": 0, "second village": 0, "growth": 1.0, "relics": 2.0, "wonder": 3.0}
PER_VILLAGE_CAP = 250        # attack units per village the bot owns, whatever the plan says (economy first)
SCOUT_WAIT_S = 3 * 3600      # a scouting run without a report after this long counts as lost
SCOUT_RETRY_S = 30 * 60      # scouts that died are followed by a bigger party after this, twice as long each time
SCOUT_TRIES = 3              # bigger parties sent after the first one died (30 min, 1 h, 2 h apart) ...
SCOUT_REST_S = 24 * 3600     # ... then the village is left alone this long before one more party goes
SCOUT_STRONG_S = 24 * 3600   # a village found too strong to strike is looked at again only after this
OLD_PARTY_MAX = 40           # the biggest scouting party the code before 17 Dec sent (10 scouts kept, x4 threat)
FORTRESS_MEMORY_S = 3 * 86400   # a good report this old still shows a village too strong for the whole alliance
STRIKE_RETRY_S = 6 * 3600    # a target that was too strong / refused is looked at again after this
EXACT_LEAD_S = 4             # a wave of a joint strike is sent this many seconds before its departure time ...
EXACT_LATE_S = 30            # ... and not at all once it is this late (it would land alone)
HOLD_S = 10 * 60             # a timed send due within this long is waited for instead of starting a round
WAVE_MIN_SHARE = 0.7         # a wave leaves only with at least this share of the attack it pledged
JOINT_MIN_ATTACK = 2000      # smaller armies are not pledged to a joint strike


def scout_retry_s(fails):
    """How long after a lost scouting party the next one leaves. Until 2026-12-14 it was always half an hour:
    four North bots lost a party each at one well-guarded village every 45 minutes, for a day."""
    return SCOUT_REST_S if fails > SCOUT_TRIES else SCOUT_RETRY_S * 2 ** max(0, fails - 1)


def _load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


class Army:
    def __init__(self, client, tribe, state_dir, hostiles, dry_run):
        self.c = client
        self.tribe = tribe
        self.dry_run = dry_run
        self.hostiles = hostiles
        self.path = state_dir / "army.json"
        self.data = _load(self.path, {})
        for k, v in (("scouted", {}), ("scouting", {}), ("skip", {}), ("schedule", []), ("seen_reports", []),
                     ("log", []), ("scout_fail", {}), ("ops", []), ("waves", []), ("scout_short", {})):
            self.data.setdefault(k, v)
        self.ops = Ops(state_dir.parent)   # joint strikes of the alliance's bots (travbot/ops.py)
        self.upgrades_checked = 0.0
        self.threat = 0   # highest level among the alliance's hostile players (set by strikes(), 0 = none repeat)
        self.scout_corps = False   # this bot keeps the alliance's scout corps (set by strikes(), see targets())

    def save(self):
        if self.dry_run:
            return
        self.data["seen_reports"] = self.data["seen_reports"][-400:]
        self.data["log"] = self.data["log"][-50:]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def _note(self, text):
        log.info("army: %s", text)
        self.data["log"].append({"time": int(time.time()), "text": text})

    # --- per village: training, research, upgrades, celebrations ---------------------------------------

    def targets(self, plan, phase, villages=1, armies=1):
        """{unit id: number to keep} in one army village for this phase (`villages`: the bot's village count,
        `armies`: its number of army villages)."""
        a = plan["army"]
        if not a["enabled"]:
            return {}
        size = min(int(a["unit_target"] * PHASE_ARMY.get(phase, 1.0)), PER_VILLAGE_CAP * villages) // max(1, armies)
        if size <= 0:
            return {}
        offence = combat.offence_units(self.tribe)
        inf = [u for u in offence if u not in combat.CAVALRY]
        cav = [u for u in offence if u in combat.CAVALRY]
        out = {}
        if inf:
            out[inf[0]] = int(size * (1 - a["cavalry_share"]))
        if cav:
            out[cav[0]] = int(size * a["cavalry_share"])
        out[combat.unit_id(self.tribe, 7)] = int(size * a["ram_share"])           # rams: walls
        if phase in ("relics", "wonder"):
            out[combat.unit_id(self.tribe, 8)] = int(size * a["catapult_share"])  # catapults: Etruscan targets only
        scout = combat.SCOUTS.get(self.tribe)
        if scout:
            # the bot with the alliance's biggest army keeps its scout corps (2026-12-17); the others a few
            corps = plan.get("counter", {}).get("scout_corps", 0) if self.scout_corps else 0
            out[scout] = max(a["scouts"] * (1 + self.threat), corps // max(1, armies))
        return {u: n for u, n in out.items() if n > 0}

    def village_step(self, vid, state, role, plan, phase, reserved, actions, villages=1, armies=1, extra=None,
                     elsewhere=None):
        """Army work for one village (called from Bot.village_tick). `extra`: {unit: n} also wanted at home
        (the units the next champion is made from). `elsewhere`: {unit: n} standing in the bot's other villages:
        attack troops there count towards the target (the army a capital trained stays there when the army
        village takes over), scouts do not (every village that strikes needs its own)."""
        if role == "army":
            want = self.targets(plan, phase, villages, armies)
            for u in want:
                if u != combat.SCOUTS.get(self.tribe):
                    want[u] = max(0, want[u] - (elsewhere or {}).get(u, 0))
            for u, n in (extra or {}).items():
                want[u] = max(want.get(u, 0), n)
            self._research(state, want, actions)
            for u, n in want.items():
                self._train(state, plan, reserved, actions, u, n)
            self._upgrade(state, "Blacksmith", [u for u in want if u != combat.SCOUTS.get(self.tribe)], actions, reserved)
        if role in ("capital", "army"):
            self._upgrade(state, "Armoury", combat.defence_units(self.tribe), actions, reserved)
        self._celebrate(vid, state, plan, phase, actions, reserved)

    def _train_slot(self, state, uid):
        building = {7: "Workshop", 8: "Workshop"}.get(combat.slot_of(uid)) or \
            ("Stable" if uid in combat.CAVALRY else "Barracks")
        return rules.find_slot(state, building)

    def _train(self, state, plan, reserved, actions, uid, target):
        slot = self._train_slot(state, uid)
        if slot is None:
            return
        page = self.c.train_page(slot)
        info = page["units"].get(uid)
        if info is None or not info.get("cost"):
            return
        count = rules.troop_order(info["cost"], state["troops"].get(uid, 0), page["training"].get(uid, 0),
                                  target, rules.stock(state), plan["army"]["budget_share"])
        count = min(count, info["max"])
        if count <= 0:
            return
        spend = {k: c * count for k, c in info["cost"].items() if k in rules.stock(state)}
        if reserved and rules.delays_reserved(reserved["cost"], rules.stock(state), spend):
            return
        log.info("army: %strain %d %s (slot %d), keeping %d", "[dry-run] " if self.dry_run else "", count,
                 units.name(uid), slot, target)
        if not self.dry_run:
            self.c.train(slot, uid, count)
        actions.append({"action": "train", "name": units.name(uid), "count": count, "slot": slot,
                        "reason": f"army {target}", "time": int(time.time())})

    def _research(self, state, want, actions):
        """Academy: research the first wanted unit the village can't train yet (one research at a time)."""
        academy = rules.find_slot(state, "Academy")
        if academy is None:
            return
        for uid in want:
            if combat.slot_of(uid) == 1:
                continue  # the first unit needs no research
            slot = self._train_slot(state, uid)
            if slot is not None and uid in self.c.train_page(slot)["units"]:
                continue
            href = self.c.research_link(academy, uid)
            if not href:
                continue
            log.info("army: %sresearch %s in the Academy", "[dry-run] " if self.dry_run else "", units.name(uid))
            if not self.dry_run:
                self.c.follow(href)
            actions.append({"action": "research", "name": units.name(uid), "slot": academy, "reason": "army",
                            "time": int(time.time())})
            return

    def _upgrade(self, state, building, uids, actions, reserved):
        """Blacksmith (attack) / Armoury (defence): upgrade the lowest of `uids`. Upgrades count for every village."""
        slot = rules.find_slot(state, building)
        if slot is None or not uids:
            return
        page = self.c.upgrades(slot)
        rows = sorted((page[u]["level"], u) for u in uids if u in page and page[u]["href"])
        if not rows:
            return
        level, uid = rows[0]
        if reserved and reserved.get("slot") not in (None, slot):
            return  # saving up for something else in this village
        log.info("army: %supgrade %s in the %s to level %d", "[dry-run] " if self.dry_run else "",
                 units.name(uid), building, level + 1)
        if not self.dry_run:
            self.c.follow(page[uid]["href"])
        actions.append({"action": "upgrade", "name": f"{units.name(uid)} ({building})", "slot": slot,
                        "reason": f"level {level + 1}", "time": int(time.time())})

    def _celebrate(self, vid, state, plan, phase, actions, reserved=None):
        """A celebration whenever the Town Hall is free and the village can pay for it above its working float
        (rules.working_float) without pushing back what it saves for. Until 2026-12-13 the test was the plan's
        `culture.keep_share` of the storage left over afterwards: 50-75 % of 300,000-800,000, so capitals with
        full storage held none, and culture points are what the next village waits for."""
        cu = plan["culture"]
        th = rules.find_slot(state, "Town Hall")
        if not cu["celebrations"] or th is None:
            return
        great = rules.building_level(state, "Town Hall") >= 10 and phase in ("growth", "relics", "wonder")
        cost = {"wood": 29700, "clay": 33250, "iron": 32000, "crop": 6700} if great else \
            {"wood": 6400, "clay": 6650, "iron": 5940, "crop": 1340}
        res = state["resources"]
        keep = rules.working_float(state)

        def short(c):
            return any(res[k]["amount"] - c[k] < keep[k] for k in c) or \
                bool(reserved and rules.delays_reserved(reserved["cost"], rules.stock(state), c))
        if short(cost):
            if not great:
                return
            great, cost = False, {"wood": 6400, "clay": 6650, "iron": 5940, "crop": 1340}
            if short(cost):
                return
        if self.c.celebration_running(th):
            return
        kind = 2 if great else 1
        log.info("army: %shold a %s celebration (culture points)", "[dry-run] " if self.dry_run else "",
                 "great" if great else "small")
        if not self.dry_run:
            self.c.celebrate(th, kind)
        actions.append({"action": "celebrate", "name": "great celebration" if great else "small celebration",
                        "slot": th, "reason": "culture points", "time": int(time.time())})

    # --- reports: what attackers sent, what our scouts saw --------------------------------------------

    def learn(self, own_names):
        """Read new reports: defence reports teach the attacker's force; scouting reports what a target holds."""
        seen = set(self.data["seen_reports"])
        for rep in self.c.reports():
            rid, topic = rep["id"], rep["topic"]
            if rid in seen:
                continue
            seen.add(rid)
            self.data["seen_reports"].append(rid)
            attacked = any(topic.endswith(" " + n) for n in own_names) and " attacks " in topic
            scouted = " scouts " in topic and any(topic.startswith(n + " ") for n in own_names)
            # this bot's own wave of a joint strike has landed: its report goes into the operation's record
            landed = [w for w in self.data["waves"] if w["land"] <= time.time()]
            mine = bool(landed) and " attacks " in topic and any(topic.startswith(n + " ") for n in own_names)
            # this bot's own strike on a village it scouts: a won attack's report shows the village as well as
            # a scouting party would (2026-12-17: every strike was followed by another party, another alarm)
            struck = not mine and " attacks " in topic and any(topic.startswith(n + " ") for n in own_names)
            if not attacked and not scouted and not mine and not struck:
                continue
            d = self.c.report_detail(rid)
            if not d:
                continue
            if struck:
                key = str(d.get("target"))
                if key in self.data["skip"] and d.get("def_troops") is not None and sum((d.get("sent") or {}).values()) \
                        > sum((d.get("dead") or {}).values()):
                    # the attackers won, so every defender fell: the village is empty as of now
                    prev = self.data["scouted"].get(key) or {}
                    self.data["scouted"][key] = {"time": int(time.time()), "def_troops": {}, "info": "after our strike",
                                                 **({"good": prev["good"]} if prev.get("good") else {})}
                    self.data["scout_fail"].pop(key, None)
                    if self.hostiles and not self.dry_run:   # for the alliance's other bots too
                        self.hostiles.note_scouted(key, {}, "after our strike", self.c.user)
                continue
            if mine:
                w = next((w for w in landed if w["wref"] == d.get("target")), None)
                if w is not None:
                    self.data["waves"].remove(w)
                    if not self.dry_run:
                        self.ops.note_wave(w["op"], self.c.user, result={
                            "sent": sum(d["sent"].values()), "dead": sum(d["dead"].values()),
                            "defenders": d.get("defenders"), "def_dead": d.get("def_dead"),
                            # by unit, reinforcements included: what really stood there (ops.help_in)
                            "def_troops": d.get("def_troops")})
                continue
            if attacked and d.get("attacker_uid"):
                self.hostiles.note_force(d["attacker_uid"], d["sent"])
            if scouted and d.get("target"):
                key = str(d["target"])
                party = sum((d.get("sent") or {}).values())
                prev = self.data["scouted"].get(key) or {}
                rec = {"time": int(time.time()), "def_troops": d["def_troops"], "info": d.get("info", "")[:200]}
                if d["def_troops"] is None:   # a lost party keeps what the last good report saw
                    good = prev.get("good") or ({"time": prev["time"], "def_troops": prev["def_troops"]}
                                                if prev.get("def_troops") is not None else None)
                    if good:
                        rec["good"] = good
                    rec["lost_party"] = max(prev.get("lost_party", 0), party)
                else:
                    rec["good"] = {"time": rec["time"], "def_troops": d["def_troops"]}
                self.data["scouted"][key] = rec
                self.data["scouting"].pop(key, None)
                if d["def_troops"] is None:   # no scout came back: the next party is bigger
                    self.data["scout_fail"][key] = self.data["scout_fail"].get(key, 0) + 1
                else:
                    self.data["scout_fail"].pop(key, None)
                if self.hostiles and not self.dry_run:   # the alliance's other bots need not scout it again
                    fails = max(self.hostiles.note_scouted(key, d["def_troops"], d.get("info", "")[:200], self.c.user,
                                                           party=party),
                                self.data["scout_fail"].get(key, 0))
                    if fails == SCOUT_TRIES + 1:
                        self._note(f"{fails} scouting parties in a row did not come back ({topic}): "
                                   f"the alliance sends the next one in {SCOUT_REST_S // 3600} hours")
                asker = self.data.get("scout_requests", {}).pop(key, None)
                if asker and not self.dry_run:
                    self._report_scouting(asker, topic, d)

    def _report_scouting(self, asker, topic, d):
        """A member asked for this scouting run: tell them what the scouts saw."""
        if d["def_troops"] is None:
            seen = "my scouts did not come back, so the village must be well guarded"
        elif not d["def_troops"]:
            seen = "no troops at home"
        else:
            seen = "troops at home: " + ", ".join(f"{n} {units.name(u)}" for u, n in d["def_troops"].items())
        text = f"My scouts are back ({topic}): {seen}."
        if d.get("info"):
            text += f" They also saw: {d['info']}."
        try:
            self.c.send_message(asker, "Scouting report", text + f"\n\n{self.c.user}")
            self._note(f"told {asker} what the scouts saw ({topic})")
        except Exception as e:  # a letter must never stop the bot
            log.warning("could not write to %s: %s", asker, e)

    # --- counter-strikes ------------------------------------------------------------------------------

    def _scout_state(self, key, shared):
        """(newest scouting result or None, parties lost in a row, when the last party left) for a village: this
        bot's own records and the alliance's shared ones (Hostiles.scouting), whichever is newer."""
        own, sh = self.data["scouted"].get(key), shared.get(key) or {}
        fails = self.data["scout_fail"].get(key, 0)
        seen = own
        if sh.get("time") and (not own or sh["time"] > own["time"]):
            seen, fails = sh, sh.get("fails", 0)   # another bot's report is the newer one
        else:
            fails = max(fails, sh.get("fails", 0))
        return seen, fails, max(self.data["scouting"].get(key, 0), sh.get("sent", 0))

    def scout_need(self, key, shared, cfg, fails):
        """(scouts the next party needs, the last good report or None) for a village (2026-12-17). Sized to the
        scouts the last good report showed so that at most `scout_max_loss` die; `scout_first` for a village
        never seen; after lost parties at least `scout_grow` times the biggest one lost. Until 17 Dec: 3, 9, 27
        whatever the village held, and 611 scouts died in four days."""
        own, sh = self.data["scouted"].get(key) or {}, shared.get(key) or {}
        goods = [g for g in (own.get("good"), sh.get("good")) if g]
        for r in (own, sh):   # records from before 17 Dec have no "good": a report that saw troops is one
            if r.get("time") and r.get("def_troops") is not None:
                goods.append({"time": r["time"], "def_troops": r["def_troops"]})
        good = max(goods, key=lambda g: g["time"]) if goods else None
        if good:
            n = max(cfg["scout_min"], combat.scout_party(combat.scout_defence(good["def_troops"]),
                                                         cfg["scout_max_loss"]))
        else:
            n = cfg["scout_first"]
        if fails:
            # records from before 17 Dec do not say how big the lost parties were: at most 40 then
            lost = max(own.get("lost_party", 0), sh.get("lost_party", 0)) or OLD_PARTY_MAX
            n = max(n, cfg["scout_grow"] * lost)
        return n, good

    def strikes(self, villages, coords, plan, me, member_names, map_pop, war_champ=None, map_villages=None):
        """Answer attacks on the alliance from every village with attack troops at home, the strongest first.
        `map_pop`: wref -> population; `map_villages`: wref -> {"x", "y", "owner"} (both from the raid book's
        map), for the other villages of a player who attacked more than once. Returns actions."""
        cfg = plan["counter"]
        self.threat = 0
        if not cfg["enabled"]:
            return []
        now = time.time()
        scout = combat.SCOUTS.get(self.tribe)

        def home(v):
            troops = v["state"]["troops"]
            return {u: troops[u] for u in combat.offence_units(self.tribe) if troops.get(u, 0) > 0}
        # the alliance's bots tell each other their armies: who keeps the scout corps, what they could strike
        if not self.dry_run:
            self.hostiles.note_army(me, sum(sum(combat.attack_power(home(v))) for v in villages),
                                    sum(v["state"]["troops"].get(scout, 0) for v in villages) if scout else 0, now)
        self.scout_corps = self.hostiles.scout_bot(now) == me
        hostile = self.hostiles.active(cfg["hostile_days"], now)
        level = {uid: self.hostiles.level(p, now) for uid, p in hostile.items()}
        self.threat = max(level.values(), default=0)
        # the alliance's main enemy (travbot/strategist.py) is answered like a player who attacked more than
        # once, whether or not he attacked lately: all his villages, the whole army, bigger scouting parties
        enemy = strategist.main_enemy(self.path.parent.parent, me, now) if cfg.get("objectives", True) else None
        attacked = dict(level)   # how often each really attacked (the main enemy's level is raised below)
        if enemy and enemy["name"] not in self.hostiles.bots and enemy["name"] not in self.hostiles.members:
            uid = enemy["uid"]
            p = hostile.get(uid) or {"name": enemy["name"], "villages": {}, "victims": {},
                                     "force": self.hostiles.forces().get(uid)}
            # "from": the villages they attacked from, where their army goes home to (combat.army_force)
            hostile[uid] = {**p, "villages": {**enemy["villages"], **p["villages"]}, "from": dict(p["villages"])}
            level[uid] = max(level.get(uid, 0), 1)
        if not hostile:
            return []
        step = cfg["repeat_strikes_step"]
        per_bot = cfg["per_bot_per_day"] + step * self.threat
        # the day's limits hold back this bot's own strikes only: it goes on scouting, and a village too
        # strong for it is still put to the alliance as a joint strike
        bot_capped = len(self.hostiles.strikes_since(now - 86400, bot=me)) >= per_bot
        actions = []
        shared = self.hostiles.scouting()   # what the alliance's other bots have scouted, or have on the way
        player_pop = {}   # owner name -> population of their villages on the bot's map
        for w, mv in (map_villages or {}).items():
            if mv.get("owner"):
                player_pop[mv["owner"]] = player_pop.get(mv["owner"], 0) + (map_pop.get(int(w)) or 0)
        held = self.ops.held(self.hostiles.alliance, me, now) if cfg.get("joint", True) else {}
        most_scouts = max((v["state"]["troops"].get(scout, 0) for v in villages), default=0) if scout else 0
        allied = max(self.hostiles.alliance_attack(now), sum(sum(combat.attack_power(home(v))) for v in villages))
        for v in sorted(villages, key=lambda v: -sum(combat.attack_power(home(v)))):
            c = coords.get(v["id"])
            st = v["state"]
            offence = home(v)
            scouts_home = st["troops"].get(scout, 0) if scout else 0
            if (not offence and not scouts_home) or not c or st["incoming"]["attacks"] \
                    or not rules.find_slot(st, "Rally Point"):
                continue
            if v["id"] in held:
                offence = {}   # pledged to a joint strike: the army stays home for it; scouting goes on
            rams = st["troops"].get(combat.unit_id(self.tribe, 7), 0)
            targets = []
            for uid, p in hostile.items():
                known = {int(w): xy for w, xy in p["villages"].items()}   # the villages they attacked from
                if level[uid] and cfg["repeat_other_villages"]:           # attacked again: all their villages
                    for w, mv in (map_villages or {}).items():
                        if mv.get("owner") == p["name"]:
                            known.setdefault(int(w), [mv.get("x"), mv.get("y")])
                for wref, xy in known.items():
                    if not xy or xy[0] is None:
                        continue
                    d = math.hypot(xy[0] - c[0], xy[1] - c[1])
                    if d <= cfg["radius"]:
                        targets.append((d, uid, p, wref, xy))
            for d, uid, p, wref, (x, y) in sorted(targets, key=lambda t: (t[0], t[3])):
                key = str(wref)
                lvl = level[uid]
                if now < self.data["skip"].get(key, 0):
                    continue
                capped = bot_capped or len(self.hostiles.strikes_since(now - 86400, uid=uid)) \
                    >= cfg["per_target_per_day"] + step * lvl
                pop = map_pop.get(wref)
                if pop is not None and pop < cfg["min_target_pop"]:
                    continue
                if 0 < player_pop.get(p["name"], 0) < cfg["min_player_pop"]:
                    continue   # a small player is left alone, whatever they did
                # one report serves the whole alliance: a village is scouted again only when the newest report,
                # whichever bot's, is too old, and not while any bot's party is on its way
                seen, fails, on_way = self._scout_state(key, shared)
                lost = bool(seen) and seen["def_troops"] is None   # the last scouts did not come back
                # found too strong since the player's last attack: nothing to learn every six hours, and every
                # party is an alarm on the player's phone with no report to explain it (Phoenixmod 2026-12-14)
                strong = bool(seen) and seen.get("strong", 0) > (p.get("last") or 0)
                # the day's strikes on this player are used up: a village with a report is looked at again
                # after a day, not every six hours (2026-12-17: each party is an alarm, and no strike follows)
                if not seen or now - seen["time"] > (scout_retry_s(fails) if lost
                                                     else SCOUT_STRONG_S if strong or capped
                                                     else cfg["scout_max_age_h"] * 3600):
                    if now - on_way < SCOUT_WAIT_S:
                        continue  # scouts on the way
                    n, good = self.scout_need(key, shared, cfg, fails)
                    # a fortress: its last good report (since the player last attacked) shows more than all the
                    # alliance's bots could strike together: a report would change nothing, and every party is an
                    # alarm on the player's phone or a loss
                    if good and now - good["time"] < FORTRESS_MEMORY_S and good["time"] > (p.get("last") or 0):
                        d_good = combat.defence_power(combat.expected_defenders(
                            good["def_troops"], combat.army_force(p, wref)), 0.5)
                        if d_good * cfg["margin"] > allied:
                            self._note(f"{p['name']}'s village ({x}|{y}) is too strong for all our bots together "
                                       f"(defence ~{int(d_good)}, the alliance's attack {int(allied)}): "
                                       f"not scouted for {SCOUT_STRONG_S // 3600} hours")
                            self.data["skip"][key] = now + SCOUT_STRONG_S
                            continue
                    if scouts_home < n:
                        # one big party, not a small one that dies: wait for the scout corps (another bot's,
                        # or this one's while it is trained); say so once a day, from the bot's best village
                        if scouts_home == most_scouts and now - self.data["scout_short"].get(key, 0) > 86400:
                            self.data["scout_short"][key] = now
                            self._note(f"scouting {p['name']}'s village ({x}|{y}) needs {n} scouts "
                                       f"(this bot has {scouts_home} in one village): not sent")
                        continue
                    if n:
                        sent = self._send(v, x, y, 3, {combat.slot_of(scout): n},
                                          f"scout {p['name']}'s village ({x}|{y})", spy=1)
                        actions += sent
                        if sent:
                            scouts_home -= n
                        if not self.dry_run:
                            self.data["scouting"][key] = int(now)
                            self.hostiles.note_scouts_sent(key, me, now)
                            shared.setdefault(key, {})["sent"] = now
                    continue
                if lost:
                    continue   # nothing known yet; the next scouting party goes after scout_retry_s()
                if not offence:
                    continue   # the army has left this round; the other villages are still scouted
                # another bot of the alliance struck this village lately: the next strike is hours away, not the
                # same quarter of an hour, and no joint strike is planned on the report from before it
                # (2026-12-17: four bots struck one empty village within 15 minutes)
                gap = STRIKE_RETRY_S // 2 if lvl else STRIKE_RETRY_S
                if any(str(s.get("target")) == key for s in self.hostiles.strikes_since(now - gap, uid=uid)):
                    continue
                inf, cav = combat.attack_power(offence)
                # the army that hit us stands in the village it came from, even when the scouts found it out
                # raiding; not in the player's other villages (2026-12-17)
                expect = combat.expected_defenders(seen["def_troops"], combat.army_force(p, wref))
                # and part of the help this player's alliance sent when we struck lately (ops.help_seen;
                # 2026-12-18: help that came within 20 minutes killed a whole wave at Phoenixmod's capital)
                helped = ops.help_expected(self.ops.help_for(self.hostiles.alliance, uid, now), ops.HELP_FULL_S)
                need = cfg["margin"] * (combat.defence_power(expect, inf / max(inf + cav, 1)) + helped)
                theirs = 0
                if p.get("force"):
                    theirs = sum(combat.attack_power({int(u): n for u, n in p["force"].items()}))
                # a strike is a real part of the army, whatever the defence; all of it against a repeat attacker
                floor = (cfg["repeat_min_share"] if lvl else cfg["min_share"]) * (inf + cav)
                force = combat.size_force(offence, max(need, floor, min(cfg["size_factor"] * theirs, inf + cav)))
                if force is None:
                    self._note(f"{p['name']}'s village ({x}|{y}) is too strong to strike now "
                               f"(defence ~{int(need / cfg['margin'])}"
                               + (f", {int(helped)} of it help they got lately" if helped else "")
                               + f", our attack {inf + cav})")
                    self.data["skip"][key] = now + STRIKE_RETRY_S
                    if not self.dry_run and not seen.get("strong"):
                        if key in self.data["scouted"]:
                            self.data["scouted"][key]["strong"] = now
                        self.hostiles.note_too_strong(key, now)
                    # too strong for one bot: the alliance's bots gather for a joint strike (travbot/ops.py)
                    if cfg.get("joint", True) and (expect or helped) and not self.dry_run \
                            and self.ops.propose(self.hostiles.alliance, uid, p["name"], wref, x, y, expect, me, now):
                        self._note(f"proposed a joint strike on {p['name']}'s village ({x}|{y})")
                    continue
                if capped:
                    continue   # enough strikes on this player (or by this bot) for one day
                slots = {combat.slot_of(u): n for u, n in force.items()}
                if rams:
                    slots[7] = min(rams, max(1, sum(force.values()) // 15))
                champ = war_champ(v["id"]) if war_champ else None   # the war champion marches along when home
                acts = self._send(v, x, y, 3, slots, f"strike back at {p['name']}'s village ({x}|{y})"
                                  + (" with the war champion" if champ else "")
                                  + (f" - attacked us {attacked[uid] + 1} times" if attacked.get(uid)
                                     else " - the alliance's main enemy" if lvl else ""), champ_id=champ)
                if acts:
                    actions += acts
                    if not self.dry_run:
                        self.hostiles.note_strike(uid, me, wref, force, now)
                        # the day's next strike on this village is another bot's, or later
                        self.data["skip"][key] = now + (STRIKE_RETRY_S // 2 if lvl else STRIKE_RETRY_S)
                    for u, n in force.items():
                        offence[u] -= n
                    offence = {u: n for u, n in offence.items() if n > 0}
                    self._tell_victims(uid, p, me, member_names)
                else:
                    self.data["skip"][key] = now + 86400
                bot_capped = len(self.hostiles.strikes_since(now - 86400, bot=me)) >= per_bot
        return actions

    def _send(self, v, x, y, c, slots, what, spy=None, ctar1=None, champion=False, champ_id=None):
        log.info("[%s] army: %s%s with %s", v["name"], "[dry-run] " if self.dry_run else "", what,
                 ", ".join(f"{n} {units.name(combat.unit_id(self.tribe, s))}" for s, n in slots.items()))
        if self.dry_run:
            return [{"action": "attack" if c == 3 else "send", "name": what, "slot": 39, "village": v["name"],
                     "reason": "army", "time": int(time.time())}]
        if v["id"] is not None:
            self.c.select_village(v["id"])
        r = self.c.send_army(x, y, c, slots, champion=champion, ctar1=ctar1, spy=spy, champ_id=champ_id)
        if not r["ok"]:
            self._note(f"the game refused: {what} ({r['error']})")
            return []
        self._note(what)
        return [{"action": "attack" if c == 3 else "send", "name": what, "slot": 39, "village": v["name"],
                 "reason": "army", "time": int(time.time())}]

    def _tell_victims(self, uid, p, me, member_names):
        """A short note to the human members this player attacked: the alliance answered. Once per victim until
        the player attacks again, however many strikes follow."""
        for victim in p.get("victims", {}):
            if victim in member_names and victim != me and not self.dry_run:
                if not self.hostiles.tell_once(uid, victim):
                    continue
                try:
                    self.c.send_message(victim, f"We answered {p['name']}"[:35],
                                        f"{p['name']} attacked you. My army is on its way to them now - "
                                        f"they will think twice next time.\n\n{me}")
                except Exception as e:  # a note must never stop the bot
                    log.warning("could not write to %s: %s", victim, e)

    # --- timed sends (requests from letters) -----------------------------------------------------------

    def schedule(self, entry):
        """entry: {"depart", "vid", "vname", "x", "y", "c", "slots", "what", "for"} (slots: {form slot: n}).
        "exact": True (a wave of a joint strike): sent within seconds of "depart", with what is at home then."""
        self.data["schedule"].append(entry)

    def next_departure(self):
        return min((e["depart"] for e in self.data["schedule"]), default=None)

    def _wave(self, e, left, why=None):
        """Tell the operation whether this bot's wave left (the bot a member asked writes them how it went)."""
        if e.get("op") is None or self.dry_run:
            return
        self.ops.note_wave(e["op"], self.c.user, left=left, **({"why": why} if why else {}))
        if left:
            self.data["waves"] = [w for w in self.data["waves"] if time.time() - w["land"] < 6 * 3600]
            self.data["waves"].append({"op": e["op"], "wref": e.get("wref"), "land": e.get("land") or time.time()})

    def run_schedule(self):
        now, actions, keep = time.time(), [], []
        for e in self.data["schedule"]:
            if e["depart"] > now + (EXACT_LEAD_S if e.get("exact") else 20):
                keep.append(e)
                continue
            if now - e["depart"] > (EXACT_LATE_S if e.get("exact") else 600):
                self._note(f"missed the departure for {e['what']} (bot was busy)")
                self._wave(e, False, "the departure was missed")
                continue
            v = {"id": e["vid"], "name": e["vname"]}
            slots = {int(k): n for k, n in e["slots"].items()}
            if e.get("exact"):
                slots = self._at_home(v, slots)
                if slots is None:
                    self._note(f"{e['what']}: too few of the pledged troops are at home, the wave stays")
                    self._wave(e, False, "too few of the pledged troops were at home")
                    continue
            sent = self._send(v, e["x"], e["y"], e["c"], slots, e["what"],
                              champion=e.get("champion", False), ctar1=e.get("ctar1"))
            actions += sent
            self._wave(e, bool(sent), None if sent else "the game refused the attack")
            if sent and e.get("uid") and not self.dry_run:
                self.hostiles.note_strike(e["uid"], e.get("bot"), e.get("wref"),
                                          {combat.unit_id(self.tribe, s): n for s, n in slots.items()}, now)
        self.data["schedule"] = keep
        return actions

    def run_due(self, hold_s=None):
        """The timed sends that are due. When one is due within `hold_s`, wait for it here instead of starting
        a round: a round takes minutes and would run past the second a joint strike has to leave at."""
        hold_s = HOLD_S if hold_s is None else hold_s
        actions, until = [], time.time() + 2 * hold_s
        while True:
            actions += self.run_schedule()
            nxt = self.next_departure()
            now = time.time()
            if nxt is None or nxt - now > hold_s or now > until:
                return actions
            time.sleep(max(0.5, min(nxt - now - EXACT_LEAD_S, 20)))

    def _at_home(self, v, slots):
        """`slots` cut down to what stands in the village now (a raid may have taken some since the pledge);
        None when less than WAVE_MIN_SHARE of the pledged attack is left."""
        if self.dry_run:
            return slots
        if v["id"] is not None:
            self.c.select_village(v["id"])
        troops = self.c.village()["troops"]
        cut = {s: min(n, troops.get(combat.unit_id(self.tribe, s), 0)) for s, n in slots.items()}
        cut = {s: n for s, n in cut.items() if n > 0}

        def attack(sl):
            return sum(combat.attack_power({combat.unit_id(self.tribe, s): n for s, n in sl.items()}))
        return cut if cut and attack(cut) >= WAVE_MIN_SHARE * attack(slots) else None

    # --- joint strikes (travbot/ops.py) ----------------------------------------------------------------

    def joint(self, villages, coords, plan, me):
        """This bot's part in the alliance's joint strikes: pledge the strongest army in range to every
        operation that is gathering, let the calculator decide, and schedule this bot's wave of one that goes."""
        cfg = plan["counter"]
        if not cfg["enabled"] or not cfg.get("joint", True) or self.hostiles.alliance is None or self.dry_run:
            return
        now = time.time()
        for op in self.ops.open(self.hostiles.alliance, now):
            if op["state"] == "gathering":
                self.ops.pledge(op["id"], me, self._pledge(op, villages, coords, cfg, now), now)
                op = self.ops.decide(op["id"], cfg["margin"], now) or op
                if op["state"] == "go":
                    r = op["result"]
                    self._note(f"joint strike on {op['name']}'s village ({op['x']}|{op['y']}) goes: "
                               f"{len(op['waves'])} waves from {', '.join(w['bot'] for w in op['waves'])}, landing "
                               f"{time.strftime('%H:%M:%S', time.localtime(op['land']))}; expected loss "
                               f"{r['our_loss']:,} against {r['their_loss']:,}"
                               + (" - a gamble: it wins only if no help comes" if op.get("risk")
                                  else f" (counting {op['last_try']['help']:,} defence of help)"
                                  if op.get("last_try", {}).get("help") else ""))
            if op["state"] == "go" and op["id"] not in self.data["ops"]:
                self.data["ops"].append(op["id"])
                self.data["ops"] = self.data["ops"][-50:]
                for w in op["waves"]:
                    if w["bot"] != me:
                        continue
                    self.schedule({"depart": w["depart"], "vid": w["vid"], "vname": w["vname"], "x": op["x"],
                                   "y": op["y"], "c": 3, "slots": w["slots"], "exact": True, "for": "joint",
                                   "uid": op["uid"], "wref": op["wref"], "bot": me, "op": op["id"],
                                   "land": w["land"], "ctar1": w.get("ctar1"),
                                   "what": f"joint strike on {op['name']}'s village ({op['x']}|{op['y']})"})
                    self._note(f"my wave for the joint strike on {op['name']}'s village leaves "
                               f"{time.strftime('%H:%M:%S', time.localtime(w['depart']))}")

    def _pledge(self, op, villages, coords, cfg, now):
        """The attack troops of this bot's strongest village in range of the operation, with rams, and the
        travel time the game gives for them; None when it has nothing to send."""
        def home(v):
            troops = v["state"]["troops"]
            return {u: troops[u] for u in combat.offence_units(self.tribe) if troops.get(u, 0) > 0}
        best = None
        held = self.ops.held(self.hostiles.alliance, self.c.user, now)
        for v in villages:
            c, st = coords.get(v["id"]), v["state"]
            force = home(v)
            if not force or not c or st["incoming"]["attacks"] or not rules.find_slot(st, "Rally Point"):
                continue
            if held.get(v["id"], op["id"]) != op["id"]:
                continue   # this army is promised to another operation
            if math.hypot(op["x"] - c[0], op["y"] - c[1]) > cfg["radius"]:
                continue
            a = sum(combat.attack_power(force))
            if best is None or a > best[0]:
                best = (a, v, force)
        if best is None or best[0] < JOINT_MIN_ATTACK:
            return None
        _, v, force = best
        slots = {combat.slot_of(u): n for u, n in force.items()}
        rams = v["state"]["troops"].get(combat.unit_id(self.tribe, 7), 0)
        if rams:
            slots[7] = min(rams, max(1, sum(force.values()) // 15))
        ctar1 = None
        if op.get("etruscan"):   # catapults go against the Etruscans only (never against a player)
            cats = v["state"]["troops"].get(combat.unit_id(self.tribe, 8), 0)
            if cats:
                slots[8] = cats
                if rules.building_level(v["state"], "Rally Point") >= 10 and op.get("village") != "Ancient Ruins":
                    ctar1 = 27   # the Treasury: a relic can only be taken once it is gone
        if v["id"] is not None:
            self.c.select_village(v["id"])
        r = self.c.send_army(op["x"], op["y"], 3, slots, probe=True)
        if not r.get("ok") or not r.get("travel"):
            return None
        return {"vid": v["id"], "vname": v["name"], "force": force, "slots": slots, "travel": r["travel"],
                **({"ctar1": ctar1} if ctar1 else {})}

    def summary(self):
        joint = self.ops.summary(self.hostiles.alliance) if self.hostiles and self.hostiles.alliance is not None else []
        return {"scouted": len(self.data["scouted"]), "scheduled": len(self.data["schedule"]),
                "log": self.data["log"][-8:], "joint": joint}
