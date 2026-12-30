"""Bot entry point: python -m travbot.main [--once] [--dry-run] [--advise-now]

Environment:
  TRAVBOT_BASE_URL            game URL (default http://192.168.68.205)
  TRAVBOT_STATE_DIR           folder with bot-account.json, plan.json, status.json, bot.log (default ./state);
                              every sibling folder state-* with a bot-account.json is another bot account,
                              run in its own thread (its own plan, logs and status page /b/<name>)
  TRAVBOT_PLAN_MAX_AGE_HOURS  a hand-written plan.json older than this is ignored unless its source says
                              "manual" (default 6); the model's old plan files are never read (travbot/plan.py)
  TRAVBOT_MAX_ACTIONS         build orders per village per tick at most (default 6)
  TRAVBOT_OLLAMA_URL          Ollama for the model's jobs: the alliance's objective, the daily review
                              (travbot/strategist.py) and letters (default http://192.168.68.87:11434; empty disables)
  TRAVBOT_MAIL_AI             1 = bots answer players' letters and thank for resources with the model (travbot/mailer.py)
  TRAVBOT_MAIL_MODELS         models for letters (default: TRAVBOT_ADVISOR_MODELS) - a small fast one is enough
  TRAVBOT_IDLE_URL            idle check (default http://192.168.68.87:8911/idle.json; empty = always-on Ollama server)
  TRAVBOT_OLLAMA_YIELD        1 = skip a review while Ollama has another model loaded (default); 0 = shared server, just ask
  TRAVBOT_ADVISOR_MODELS      comma-separated, tried in order (default gemma4:26b,ornith:9b); "strata" = the Strata
                              server (travbot/llm.py: TRAVBOT_STRATA_URL, key in secrets/strata_key)
  (TRAVBOT_ADVISOR_INTERVAL_MIN and TRAVBOT_ADVISOR_RETRY_MIN are no longer used: the model writes no plans.)
  TRAVBOT_WEB_PORT            status page port inside the container (default 8080; 0 disables)
"""
import argparse
import json
import logging
import logging.handlers
import math
import os
import pathlib
import random
import re
import threading
import time

import requests

from .names import display
from . import plan as planmod
from . import combat, guard, rules, scoreboard, strategist, units, web
from .advisor import Advisor
from .mailer import Mailer
from .client import GameClient, GameError, WorldNotOpen, tile_id, wref_xy
from .diplomacy import Diplomacy, join_list, template_letter
from .humans import HumanAllies
from .expand import Expansion
from .raid import RaidBook, raider_choices, scout_unit, form_slot, dist as raid_dist
from .champion import ChampionKeeper
from .world import WorldClock
from .intel import Hostiles
from .army import Army
from .roles import Roles, overlay
from .wonder import Support, wonder_villages, relic_villages
from .letters import Requests
from .asks import Asks
from .care import Care
from .champions import ChampionPlan

log = logging.getLogger("travbot")

MIN_SLEEP, MAX_SLEEP, IDLE_SLEEP, ERROR_SLEEP = 60, 15 * 60, 10 * 60, 120
PRESTART_SLEEP = 60          # before the world opens: try again every minute, so the bots start right at launch
WORLD_OVER_SLEEP = 30 * 60   # once the world is won: look again every 30 min (a reset brings a new world)
ATTACK_SLEEP = 120  # check more often while an attack is incoming
SETTLER_WAIT_MAX_S = 6 * 3600   # look again at least this often while a village saves for settlers
SETTLER_MIN_SHIPMENT = 300      # smallest shipment worth sending to a village that waits for settlers
SETTLE_CP_SHARE = 0.75  # a later village starts its Residence at this share of the next village's culture points
REINFORCE_COOLDOWN_S = 3600  # one round of help per attacked village per hour
REINFORCE_NOTE_S = 6 * 3600   # the "help is on the way" letter: once per attacked village per 6 hours
RECALL_CHECK_S = 3600          # how often the Rally Points are read for troops to bring home
RECALL_FORGET_S = 7 * 86400    # attack times kept this long in recall.json
ALLY_STATUS_MAX_AGE_S = 2 * 3600  # ignore an allied bot's status.json older than this


FMT = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")


def setup_logging():
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"))
    root.addHandler(console)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def add_bot_log(state_dir, thread_name, also_main=False):
    """bot.log in the bot's own state folder, with only that bot's lines (each bot runs in its own thread)."""
    logfile = logging.handlers.RotatingFileHandler(state_dir / "bot.log", maxBytes=1_000_000,
                                                   backupCount=3, encoding="utf-8")
    logfile.setFormatter(FMT)
    names = {thread_name, "MainThread"} if also_main else {thread_name}
    logfile.addFilter(lambda record: record.threadName in names)
    logging.getLogger().addHandler(logfile)


def discover_state_dirs(primary):
    """The primary state folder plus every sibling state-* folder that holds a bot account."""
    extra = sorted(d for d in primary.parent.glob("state-*") if (d / "bot-account.json").is_file())
    return [primary] + extra


def ally_status(state_dir):
    """status.json of the other bots in the same alliance (their state folders sit next to this one)."""
    def alliance(d):
        try:
            return json.loads((d / "diplomacy_state.json").read_text(encoding="utf-8")).get("alliance")
        except (OSError, ValueError, AttributeError):
            return None
    mine = alliance(state_dir)
    if not mine:
        return []
    out = []
    for d in sorted(state_dir.parent.glob("state*")):
        if d.resolve() == state_dir.resolve() or not (d / "bot-account.json").is_file() or alliance(d) != mine:
            continue
        try:
            st = json.loads((d / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if time.time() - st.get("updated", 0) <= ALLY_STATUS_MAX_AGE_S:
            out.append(st)
    return out


# Push protection (2026-12-24): the game lets an account take only 24 hours of its own production a day from
# other players. The bots kept offering: 895 refused shipments in 16 hours, each one a market page, a village
# page and a send form. account -> (resources it can still take, when to ask the game again); shared by all
# the bots of this process, a refusal one of them gets spares the others.
PUSH_ROOM = {}
PUSH_RETRY_S = 30 * 60


def push_room(account):
    """What `account` can still receive from other players, or None when nothing is known (or it is time to
    try again)."""
    room, until = PUSH_ROOM.get(account, (None, 0))
    return room if time.time() < until else None


def note_push_refusal(account, reason):
    """Remember the room the game named when it refused a shipment to `account`. True if it was that refusal."""
    m = re.search(r"can only receive ([\d,.]+) more", reason or "")
    if not account or not m:
        return False
    PUSH_ROOM[account] = (int(re.sub(r"\D", "", m.group(1)) or 0), time.time() + PUSH_RETRY_S)
    return True


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class Bot:
    def __init__(self, client, tribe, state_dir, max_actions, dry_run, diplomacy=None):
        self.client = client
        self.tribe = tribe
        self.max_actions = max_actions
        self.dry_run = dry_run
        self.diplomacy = diplomacy
        self.expansion = Expansion(state_dir)
        self.state_dir = state_dir
        self.allies = []  # status of the allied bots, refreshed every tick
        self.coords = {}  # village id -> (x, y)
        self.vname = ""   # village being handled, for log lines
        self.capital = None        # capital village id (keeps the bigger gold reserve)
        self.capital_checked = 0.0
        self.archers = False       # server has the Archery Range units (checked hourly)
        self.archers_checked = 0.0
        self.raid = RaidBook(state_dir)
        self.raiders = {}          # village id -> raider unit id the village can train (None: none yet)
        self.champion = ChampionKeeper(client, dry_run)
        self.champion_checked = 0.0
        self.recall_checked = 0.0
        self.recall_state = None   # {"last_attack": {wref: time}}, recall.json
        self.humans = HumanAllies(state_dir)   # human members of the alliance: gifts and defence
        # plan 2026-11-13-smarter-bots: world phase, village roles, army, hostile list, Wonder/relic support
        self.world = WorldClock()
        self.day, self.phase = None, "growth"
        self.hostiles = Hostiles(state_dir)
        self.army = Army(client, tribe, state_dir, self.hostiles, dry_run)
        self.roles = Roles(state_dir)
        self.role_of = {}          # village id -> capital / army / feeder (which buildings a village gets)
        self.mil_role = {}         # the same for army work: the capital is "army" until the army village can train
        self.support = Support(client, tribe, state_dir, dry_run)
        self.champions = ChampionPlan(client, tribe, state_dir, dry_run)   # war / steward / guardian
        self.champ_extra = {}      # units the army village keeps so the next champion can be made
        self.last_seen = []        # last round's villages with their state (for letters / requests)
        self.last_plan = None
        self.asks = None           # attacks members asked for by letter (travbot/asks.py; set with the mailer)
        self.care = None           # letters to the members the bots look after (travbot/care.py; set in run_bot)
        self.bonuses = None        # capital's production bonuses {"left": {kind: s}, "ids": {...}}, re-read each round
        self.npc_last = {}         # village id -> time of its last NPC trade
        self.busy_at = {}          # village id -> length of its build queue when the game last said the workers
                                   # are busy (the limit depends on tribe, Patronage and master-builder orders)
        # kept in busy.json (2026-12-24): after every restart each village paid for one NPC trade (250 gold) the
        # builders then refused, just to learn this again (12 of 80 trades in 16 hours)
        try:
            saved = json.loads((state_dir / "busy.json").read_text(encoding="utf-8"))
            self.busy_at = {None if k == "None" else int(k): int(n) for k, n in saved.items()}
        except (OSError, ValueError, AttributeError):
            pass
        self.stances = {}          # wref -> guard.decide() result for the alliance's attacked bot villages
        self.stepped_aside = {}    # own village id -> arrival of the last wave it stepped aside for

    def _act(self, cand, href, actions, label):
        from .names import display, display_text
        log.info("[%s] %s%s %s (slot %d): %s", self.vname, label, cand["action"], display(cand["name"]),
                 cand["slot"], display_text(cand["reason"]))
        if not self.dry_run:
            self.client.follow(href)
        actions.append({**cand, "name": display(cand["name"]), "reason": display_text(cand["reason"]), "time": int(time.time())})

    def _inspect(self, cand):
        if cand["action"] == "upgrade":
            return self.client.inspect_upgrade(cand["slot"])
        return self.client.inspect_construct(cand["slot"], cand["name"]) or {"href": None, "cost": None}

    def _reservation(self, state, plan, first=None):
        """Pick the item to save up for: the top field or building candidate that is
        affordable within save_up_hours but not yet. Returns dict or None.
        `first` (the settling Residence, rules.settle_candidate) wins whenever the game shows its cost and it is
        not affordable yet or waits for a free builder: the village saves for it however long that takes."""
        if first:
            info = self._inspect(first)
            if not info.get("href") and info.get("cost"):
                eta = rules.seconds_until_affordable(info["cost"], rules.stock(state))
                if eta < float("inf"):
                    return {"name": first["name"], "slot": first["slot"], "cost": info["cost"], "eta": eta}
        horizon = plan["save_up_hours"] * 3600
        best = None
        for pick in (rules.field_candidates, rules.building_candidates):
            cands = pick(state, plan)
            if not cands:
                continue
            info = self._inspect(cands[0])
            if info.get("href") or not info.get("cost"):
                continue  # affordable now, or blocked for another reason
            eta = rules.seconds_until_affordable(info["cost"], rules.stock(state))
            if 0 < eta <= horizon and (best is None or eta < best["eta"]):
                best = {"name": cands[0]["name"], "slot": cands[0]["slot"], "cost": info["cost"], "eta": eta}
        return best

    def _settle(self, state, plan, capital, village_count):
        """The settling Residence candidate (rules.settle_candidate), after the opening.

        The capital builds its Residence first. Every later village builds its own too (2026-12-10): Residence 10
        lets a village found ONE village, so once the capital's settlers had left, every bot sat at two villages
        with more culture points than the third needs and nowhere to train settlers. A later village starts when
        the account has SETTLE_CP_SHARE of the culture points for the next village, so a new village is not held
        back by a Residence it cannot use yet."""
        if self.phase == "opening":
            return None
        if not capital:
            cp = state.get("cp")
            if not cp or cp[0] < SETTLE_CP_SHARE * cp[1]:
                return None
        return rules.settle_candidate(state, plan, village_count)

    def _offers(self, state):
        """What the village's Barracks and Stable can train now: ({unit id: {"cost", "max", "building", "slot",
        "training"}}, {building: {unit id: n in training}})."""
        offers, queued = {}, {}
        for building in ("Barracks", "Stable"):
            slot = rules.find_slot(state, building)
            if slot is None:
                continue
            page = self.client.train_page(slot)
            queued[building] = dict(page["training"])
            for uid, info in page["units"].items():
                if info.get("cost"):
                    offers[uid] = {**info, "building": building, "slot": slot,
                                   "training": page["training"].get(uid, 0)}
        return offers, queued

    def _defend(self, state, plan, reserved, actions):
        """Train the defender pair up to the plan's target each (more aggressively under attack): the best unit
        against infantry and the best against cavalry the village can train (combat.defender_pair). Until
        2026-12-13 it was the tribe's first unit alone."""
        d = plan["defense"]
        if d["unit_target"] <= 0 or rules.find_slot(state, "Barracks") is None:
            return
        under_attack = state["incoming"]["attacks"] > 0
        offers, _ = self._offers(state)
        pair = [u for u in dict.fromkeys(combat.defender_pair(self.tribe, offers)) if u is not None]
        if not pair:
            return
        share = (d["emergency_share"] if under_attack else d["budget_share"]) / len(pair)
        for unit in pair:
            info = offers[unit]
            count = rules.troop_order(info["cost"], state["troops"].get(unit, 0), info["training"],
                                      d["unit_target"], rules.stock(state), share)
            count = min(count, info["max"])
            if count <= 0:
                continue
            spend = {k: c * count for k, c in info["cost"].items()}
            if reserved and not under_attack and rules.delays_reserved(reserved["cost"], rules.stock(state), spend):
                continue
            log.info("[%s] %strain %d %s in the %s (slot %d)%s", self.vname, "[dry-run] " if self.dry_run else "",
                     count, units.name(unit), info["building"], info["slot"],
                     " - ATTACK INCOMING" if under_attack else "")
            if not self.dry_run:
                self.client.train(info["slot"], unit, count)
            actions.append({"action": "train", "name": units.name(unit), "count": count, "slot": info["slot"],
                            "reason": "attack incoming" if under_attack else f"target {d['unit_target']}",
                            "time": int(time.time())})

    # --- never bank (rules.py, 2026-12-13) -------------------------------------------------------------

    def _build_keep(self, state, plan):
        """Cost of the village's next field and next building that are not ordered yet (not affordable, or the
        builders are busy): the building queue comes before troops."""
        keep = {}
        for pick in (rules.field_candidates, rules.building_candidates):
            cands = pick(state, plan)
            cost = self._inspect(cands[0]).get("cost") if cands else None
            if cost and all(cost.get(k, 0) <= state["resources"][k]["cap"] for k in state["resources"]):
                for k in state["resources"]:
                    keep[k] = keep.get(k, 0) + cost.get(k, 0)
        return keep

    def _push_keep(self, vid, state, plan):
        """What this village's merchants will carry to the bot's young villages at the end of the round (share):
        the room those villages had last round. Troops are bought from what is left after it."""
        sp = plan["share"]
        if not sp["enabled"] or rules.find_slot(state, "Marketplace") is None or len(self.last_seen) < 2:
            return {}
        mine = rules.total_production(state)
        richest = max([mine] + [rules.total_production(o["state"]) for o in self.last_seen])
        keep = {}
        for o in self.last_seen:
            res = o["state"]["resources"]
            if o["id"] == vid or rules.total_production(o["state"]) >= mine \
                    or not rules.is_young(o["state"], richest, sp):
                continue
            for k, r in res.items():
                keep[k] = keep.get(k, 0) + max(0, int(sp["fill_to"] * r["cap"] - r["amount"]))
        return keep

    def _spend_surplus(self, vid, state, plan, mil, capital, reserved, actions, crop_floor=0):
        """Never bank: what the village holds above its working float, its next builds and the pushes to young
        villages goes into the troop queues: the defender pair in every village, attack troops too in the
        capital and the army village. Crop decides how many: the new troops never take net crop below
        `crop_floor` (at least CROP_FLOOR). The plan's army and defence targets no longer cap this; they are
        the minimum."""
        if self.phase not in ("growth", "relics", "wonder") or vid in self.expansion.wanted:
            return
        offers, queued = self._offers(state)
        if not offers:
            return
        inf, cav = combat.defender_choices(self.tribe)
        missing = [u for u in dict.fromkeys(inf[:1] + cav[:1]) if u not in offers]
        if mil == "army" or capital:
            # an attack unit for the Barracks and one for the Stable come first. The Roman bots had no attack
            # cavalry researched at all on 2026-12-13 (the plan wanted the Cataphract, which needs Academy 15,
            # and never fell back to the Eques): their level 20 Stables offered scouts only and stood idle.
            attack = combat.offence_units(self.tribe)
            for horse in (True, False):
                kind = [u for u in attack if (u in combat.CAVALRY) == horse]
                if kind and not any(u in offers for u in kind):
                    missing = kind + missing
        if missing:   # one research at a time: the first of these the Academy offers
            self.army._research(state, missing, actions)
        budget = rules.surplus(state, [(reserved or {}).get("cost"), self._build_keep(state, plan),
                                       self._push_keep(vid, state, plan)])
        gold = state.get("gold")
        if gold:
            budget["gold"] = max(0, int(gold["amount"] - self._gold_keep(state, plan, capital)))
        eating = sum(combat.upkeep(q) for q in queued.values())
        crop_room = state["resources"]["crop"]["prod"] - eating - max(crop_floor, rules.CROP_FLOOR)
        room = {b: max(0, rules.QUEUE_CAP[b] - sum(q.values())) for b, q in queued.items()}
        mix = rules.surplus_mix(self.tribe, offers, mil == "army" or capital, plan["army"]["cavalry_share"])
        for uid, n in rules.surplus_orders(mix, offers, budget, crop_room, room).items():
            o = offers[uid]
            log.info("[%s] %strain %d %s in the %s (slot %d): surplus", self.vname,
                     "[dry-run] " if self.dry_run else "", n, units.name(uid), o["building"], o["slot"])
            if not self.dry_run:
                self.client.train(o["slot"], uid, n)
            actions.append({"action": "train", "name": units.name(uid), "count": n, "slot": o["slot"],
                            "reason": "surplus", "time": int(time.time())})

    def _defend_ranged(self, state, plan, reserved, actions):
        """Servers with archers: research the tribe's skirmisher (anti-archer defence) in the Academy
        and keep `defense.ranged_target` of them, trained at the Archery Range."""
        d = plan["defense"]
        if not plan.get("archers") or d["ranged_target"] <= 0:
            return
        slot = rules.find_slot(state, "Archery Range")
        if slot is None:
            return
        unit = units.skirmisher(self.tribe)
        page = self.client.train_page(slot)
        info = page["units"].get(unit)
        if info is None:
            # not researched yet: start it when the Academy offers it (Academy 5 + Archery Range 5)
            academy = rules.find_slot(state, "Academy")
            if academy is None or rules.building_level(state, "Academy") < 5                     or rules.building_level(state, "Archery Range") < 5:
                return
            href = self.client.research_link(academy, unit)
            if not href:
                return
            log.info("[%s] %sresearch %s in the Academy (slot %d)", self.vname,
                     "[dry-run] " if self.dry_run else "", units.name(unit), academy)
            if not self.dry_run:
                self.client.follow(href)
            actions.append({"action": "research", "name": units.name(unit), "slot": academy,
                            "reason": "archer defence", "time": int(time.time())})
            return
        count = rules.troop_order(info["cost"], state["troops"].get(unit, 0), page["training"].get(unit, 0),
                                  d["ranged_target"], rules.stock(state), d["budget_share"])
        count = min(count, info["max"])
        if count <= 0:
            return
        spend = {k: c * count for k, c in info["cost"].items()}
        if reserved and rules.delays_reserved(reserved["cost"], rules.stock(state), spend):
            return
        log.info("[%s] %strain %d %s at the Archery Range (slot %d)", self.vname,
                 "[dry-run] " if self.dry_run else "", count, units.name(unit), slot)
        if not self.dry_run:
            self.client.train(slot, unit, count)
        actions.append({"action": "train", "name": units.name(unit), "count": count, "slot": slot,
                        "reason": f"target {d['ranged_target']}", "time": int(time.time())})

    def _gold_keep(self, state, plan, capital):
        """Gold a village keeps: the plan's reserve, and in the capital also what the bonus renewals need."""
        keep = plan["gold"]["reserve"]
        if capital and self.bonuses:
            keep += rules.bonus_keep(self.bonuses["left"], (state.get("gold") or {}).get("prod", 0))
        return keep

    def _production_bonus(self, state, plan, actions):
        """Capital: keep +25% production running on the weakest resources (Town Center, 1,000 gold for 7 days).
        Returns True if a bonus was bought."""
        if not plan["gold"].get("production_bonus", True) or not state.get("gold"):
            return False
        if self.bonuses is None or state["gold"]["amount"] >= rules.BONUS_PRICE \
                or time.time() - self.bonuses.get("read", 0) > 3600:
            self.bonuses = self.client.bonuses()
            if self.bonuses:
                self.bonuses["read"] = time.time()
        if not self.bonuses:
            return False
        pick = rules.bonus_choice(state, plan, self.bonuses["left"], state["gold"])
        if not pick:
            return False
        kind, why = pick
        verb = "extend" if self.bonuses["left"].get(kind) else "buy"
        log.info("[%s] %s%s +25%% %s production for %d gold: %s (gold %d)", self.vname,
                 "[dry-run] " if self.dry_run else "", verb, kind, rules.BONUS_PRICE, why, state["gold"]["amount"])
        if self.dry_run:
            return False
        before = self.bonuses["left"].get(kind, 0)
        after = self.client.buy_bonus(kind, self.bonuses["ids"])
        if not after or after["left"].get(kind, 0) <= before:
            log.warning("[%s] the game did not start the +25%% %s bonus", self.vname, kind)
            return False
        self.bonuses = {**after, "read": time.time()}
        actions.append({"action": "bonus", "name": f"+25% {kind}", "slot": 0, "reason": why,
                        "time": int(time.time())})
        return True

    def _npc(self, vid, state, plan, actions, capital, first=None):
        """NPC trade when the next field or building waits long on one resource while the village holds enough in
        total (250 gold, Marketplace). Returns True if a trade went through."""
        g = plan["gold"]
        gold = state.get("gold")
        slot = rules.find_slot(state, "Marketplace")
        if not g.get("npc", True) or not gold or slot is None \
                or time.time() - self.npc_last.get(vid, 0) < g.get("npc_cooldown_hours", 3) * 3600:
            return False
        if gold["amount"] - rules.NPC_PRICE < self._gold_keep(state, plan, capital):
            return False
        # the builders are busy: the build page says only "not enough resources" while the stock is short, so
        # the trade went through and the order was then refused (2026-12-18: 13 trades in two days, 250 gold each)
        if len(state.get("queue") or []) >= self._busy_limit(vid):
            return False
        cands = ([first] if first else []) or rules.field_candidates(state, plan) \
            or rules.building_candidates(state, plan)
        if not cands:
            return False
        info = self._inspect(cands[0])
        if info.get("href") or not info.get("cost") or "workers" in (info.get("status") or "").lower():
            return False   # affordable already, the build queue is busy, or blocked by something resources do not fix
        cost = {k: v for k, v in info["cost"].items() if k in ("wood", "clay", "iron", "crop")}
        wait = rules.seconds_until_affordable(cost, state["resources"])
        if wait < g.get("npc_min_wait_minutes", 60) * 60:
            return False
        form = self.client.npc_form(slot)
        if not form:
            return False
        snap = {k: {"amount": n} for k, n in zip(("wood", "clay", "iron", "crop"), form["m1"])}
        caps = {k: state["resources"][k]["cap"] for k in snap}
        target = rules.npc_split(cost, snap, caps)
        if not target:
            return False
        log.info("[%s] %sNPC trade for %s (waited %d min): %s -> %s, %d gold", self.vname,
                 "[dry-run] " if self.dry_run else "", cands[0]["name"], wait // 60,
                 form["m1"], [target[k] for k in snap], rules.NPC_PRICE)
        if self.dry_run:
            return False
        self.client.npc_trade(slot, form["m1"], target)
        self.npc_last[vid] = time.time()
        actions.append({"action": "npc", "name": f"NPC trade for {cands[0]['name']}", "slot": slot,
                        "reason": f"waited {int(wait // 60)} min", "time": int(time.time())})
        # order what the trade was for right away (after it the stock is even, so the ranking could pick another)
        info = self._inspect(cands[0])
        if info.get("href"):
            self._act(cands[0], info["href"], actions, "")
        else:
            log.warning("[%s] after the NPC trade %s is still not affordable: %s", self.vname, cands[0]["name"],
                        info.get("status"))
            self._note_busy(vid, state, info)
        return True

    def _busy_limit(self, vid):
        """The build-queue length at which this village's workers are busy. A village that has not hit it yet
        takes the highest one of the account's other villages (same tribe, same Patronage), not 'unknown'."""
        if vid in self.busy_at:
            return self.busy_at[vid]
        return max(self.busy_at.values(), default=10 ** 6)

    def _set_busy(self, vid, n):
        if self.busy_at.get(vid) == n:
            return
        self.busy_at[vid] = n
        if not self.dry_run:
            try:
                write_json(self.state_dir / "busy.json", {str(k): v for k, v in self.busy_at.items()})
            except OSError as e:
                log.warning("busy.json not written: %s", e)

    def _note_busy(self, vid, state, info):
        """Remember the queue length at which the game said the workers are busy (see _npc)."""
        if vid is not None and "workers" in (info.get("status") or "").lower():
            self._set_busy(vid, len(state.get("queue") or []))

    def _spend_gold(self, vid, state, plan, actions, capital=False):
        """Finish good-value running jobs with spare village gold. Returns True if something was finished."""
        g = plan["gold"]
        reserve = self._gold_keep(state, plan, capital)
        done = False
        for job in rules.finish_choices(state["queue"], state.get("gold"), reserve, g):
            log.info("[%s] %sfinish %s -> level %s now for %s gold (%d min left, gold %d, keeping %d)",
                     self.vname, "[dry-run] " if self.dry_run else "", display(job["name"]), job["to_level"],
                     job["finish_price"], job["seconds_left"] // 60, state["gold"]["amount"], reserve)
            if not self.dry_run:
                self.client.finish_job(job["finish_href"])
            actions.append({"action": "finish", "name": display(job["name"]), "slot": job["slot"],
                            "reason": f"{job['seconds_left'] // 60} min left, {job['finish_price']} gold",
                            "time": int(time.time())})
            done = True
        return done

    def share(self, villages, plan):
        """Ship surplus from the richest villages (with a Marketplace) to young ones. Returns actions."""
        sp = plan["share"]
        if not sp["enabled"]:
            return []
        richest = max(rules.total_production(v["state"]) for v in villages)
        young = [v for v in villages if rules.is_young(v["state"], richest, sp) and v["x"] is not None]
        # playbook: feeders supply the army village(s) once the army is being built (growth phase on)
        if self.phase in ("growth", "relics", "wonder"):
            for v in villages:
                st = v["state"]
                fill = sum(st["resources"][k]["amount"] / max(1, st["resources"][k]["cap"])
                           for k in ("wood", "clay", "iron", "crop")) / 4
                if self.role_of.get(v["id"]) == "army" and v not in young and v["x"] is not None \
                        and not st["incoming"]["attacks"] and fill < sp["fill_to"] * 0.5:
                    young.append(v)
        # a village that waits for settlers gets what they cost from the others (2026-12-13), whatever the plan's
        # shares say and whatever the donor saves for. It comes first, before the young villages.
        settling = {}
        for v in villages:
            upto = self.expansion.settler_stock(v["id"], v["state"])
            if upto and v["x"] is not None and not v["state"]["incoming"]["attacks"]:
                settling[v["id"]] = upto
        # nothing is shipped into a village that is being attacked: it would only be there to loot
        young = [v for v in villages if v["id"] in settling] + \
            [v for v in young if v["id"] not in settling and not v["state"]["incoming"]["attacks"]]
        # donors: the grown villages, then the young ones, which only give to villages that make less than they
        # do (a second village with 300,000 in storage sat next to a third with 100)
        donors = sorted((v for v in villages if v not in young and rules.find_slot(v["state"], "Marketplace")),
                        key=lambda v: -rules.total_production(v["state"]))
        grown = len(donors)
        donors += sorted((v for v in villages if v in young and rules.find_slot(v["state"], "Marketplace")),
                         key=lambda v: -rules.total_production(v["state"]))
        if sp["allies"]:  # young villages of the allied bots (not while they are being attacked)
            for a in self.allies:
                for av in a.get("villages", []):
                    st = {"resources": av["resources"]}
                    if av.get("coords") and not (av.get("incoming") or {}).get("attacks") \
                            and rules.is_young(st, richest, sp):
                        x, y = av["coords"]
                        young.append({"id": tile_id(x, y), "name": _owned(a.get('account'), av['name']),
                                      "x": x, "y": y, "state": st, "ally": True, "owner": a.get("account")})
        actions = []
        for r in young:
            rsp = sp
            upto = None if r.get("ally") else settling.get(r["id"])
            if upto:
                rsp = {**sp, "donor_keep_share": 0, "min_shipment": min(sp["min_shipment"], SETTLER_MIN_SHIPMENT)}
            wref = r["id"]
            r_prod = rules.total_production(r["state"])
            # what the young village will hold once this tick's shipments arrive (the next donor tops up the rest)
            r = {**r, "state": {**r["state"], "resources": {k: dict(v) for k, v in r["state"]["resources"].items()}}}
            for i, d in enumerate(donors):
                if d["id"] == r["id"] or (i >= grown and rules.total_production(d["state"]) <= r_prod):
                    continue
                room = push_room(r.get("owner")) if r.get("ally") else None
                if room is not None and room < rsp["min_shipment"]:
                    break  # the game takes nothing more for this account for now: no donor needs to ask
                self.vname = d["name"]
                slot = rules.find_slot(d["state"], "Marketplace")
                if d["id"] is not None:
                    self.client.select_village(d["id"])
                m = self.client.market(slot)
                if not m or m["merchants"] <= 0 or wref in m["sending_to"]:
                    continue  # no free merchants, or a shipment to this village is already on its way
                state = self.client.village()
                # for settlers the donor does not hold back what it saves for either: a capital saving for its
                # Town Hall for hours shipped nothing, and three settlers are under four hours of its income
                # a donor keeps its working float, not a share of its storage (2026-12-13): the plans' 75-93 %
                # of a 300,000-800,000 storage meant a capital never shipped anything
                ship = rules.shipment(state, r["state"], m["merchants"], m["carry"], rsp,
                                      None if upto else (d.get("reserved") or {}).get("cost"), upto,
                                      None if upto else rules.working_float(state))
                if not ship:
                    continue
                if room is not None and sum(ship.values()) > room:
                    # more than the game would take for that account right now: send what it does take
                    part = room / sum(ship.values())
                    ship = {k: int(n * part) for k, n in ship.items()}
                log.info("[%s] %ssend %s to %s (%s|%s): %s", d["name"],
                         "[dry-run] " if self.dry_run else "",
                         ", ".join(f"{k} {n}" for k, n in ship.items() if n), r["name"], r["x"], r["y"],
                         "young allied village" if r.get("ally") else "for its settlers" if upto else
                         "army village" if self.role_of.get(r["id"]) == "army" else "young village")
                ok = True if self.dry_run else self.client.send_resources(slot, r["x"], r["y"], ship)
                if not ok:
                    log.info("[%s] the game refused the shipment to %s: %s", d["name"], r["name"],
                             getattr(self.client, "send_error", None) or "no reason given")
                    if r.get("ally") and note_push_refusal(r.get("owner"), getattr(self.client, "send_error", None)):
                        log.info("no more shipments to %s for %d min unless they fit in what the game named",
                                 r.get("owner"), PUSH_RETRY_S // 60)
                    continue
                actions.append({"action": "send", "name": f"resources to {r['name']}", "slot": slot,
                                "reason": ", ".join(f"{k} {n}" for k, n in ship.items() if n),
                                "village": d["name"], "time": int(time.time())})
                for k, n in ship.items():
                    r["state"]["resources"][k]["amount"] += n
                if room is not None and not self.dry_run:   # what is left of the room the game named
                    PUSH_ROOM[r["owner"]] = (room - sum(ship.values()), PUSH_ROOM[r["owner"]][1])
        return actions

    def _ally_tiles(self):
        """(x, y) of the allied bots' villages and of the valleys they are settling."""
        out = []
        for a in self.allies:
            out += [tuple(v["coords"]) for v in a.get("villages", []) if v.get("coords")]
            out += [(s["sent"]["x"], s["sent"]["y"]) for s in (a.get("expansion") or {}).values()
                    if isinstance(s, dict) and s.get("sent")]
        return out

    def _posts(self, villages):
        """Every bot village of the alliance for the defence estimate (travbot/guard.py): the own ones from this
        round, the allies' from their status files."""
        out = []
        for v in villages:
            st = v["state"]
            out.append({"wref": v["id"], "name": v["name"], "tribe": self.tribe, "coords": self.coords.get(v["id"]),
                        "troops": dict(st["troops"]), "wall": guard.wall_level(st["buildings"]),
                        "attacked": st["incoming"]["attacks"] > 0, "own": True})
        for a in self.allies:
            for av in a.get("villages", []):
                out.append({"wref": av.get("id"), "name": _owned(a.get("account"), av.get("name")),
                            "tribe": a.get("tribe"), "coords": av.get("coords"),
                            "troops": guard.troops_by_id(a.get("tribe"), av.get("troops")),
                            "wall": guard.wall_level(av.get("buildings")),
                            "attacked": ((av.get("incoming") or {}).get("attacks") or 0) > 0, "own": False})
        return [p for p in out if p["wref"] is not None and p["coords"]]

    def guard(self, villages, plan):
        """Stand or step aside (travbot/guard.py). Works out the stance of every attacked bot village of the
        alliance (self.stances, read by reinforce) and steps aside with the own ones that cannot hold.
        Returns actions."""
        self.stances = {}
        feed = self.humans.ally
        if not feed or not feed.get("incoming"):
            return []
        now = time.time()
        posts = self._posts(villages)
        forces = self.hostiles.forces()
        player_pop = {}
        for mv in self.raid.data.get("villages", {}).values():
            if mv.get("owner"):
                player_pop[mv["owner"]] = player_pop.get(mv["owner"], 0) + (mv.get("pop") or 0)
        radius = plan["defense"]["reinforce_radius"]
        actions = []
        for p in posts:
            a = guard.assault(feed, p["wref"], now)
            if not a:
                continue
            attack, inf_share, known = guard.estimate(a["attackers"], forces, player_pop)
            res = guard.decide(p, posts, attack, inf_share, radius, combat.defence_units)
            res.update(first=a["first"], last=a["last"], known=known, who=join_list(sorted({n or "?" for n in a["attackers"].values()})))
            self.stances[p["wref"]] = res
            if not p["own"] or res["stance"] != "aside":
                continue
            v = next(v for v in villages if v["id"] == p["wref"])
            if self.stepped_aside.get(v["id"], 0) >= a["last"] or a["first"] - now > guard.DODGE_LEAD_S:
                continue
            try:
                actions += self._step_aside(v, a, res, plan, now)
            except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
                log.warning("[%s] stepping aside failed: %s", v["name"], e)
        return actions

    def _step_aside(self, v, a, res, plan, now):
        """The village cannot hold: its stock becomes troops in training, and every soldier leaves on a raid
        that is back after the last wave."""
        st = v["state"]
        self.vname = v["name"]
        label = "[dry-run] " if self.dry_run else ""
        actions = []
        if v["id"] is not None:
            self.client.select_village(v["id"])
        log.warning("[%s] cannot hold %s (attack ~%d%s, defence at best ~%d): stepping aside", v["name"], res["who"],
                    res["attack"], "" if res["known"] else ", a guess", res["defence"])
        # 1. the stock becomes troops: what is in training cannot be carried off
        slot = rules.find_slot(st, "Barracks")
        if slot is not None:
            page = self.client.train_page(slot)
            unit = guard.best_defender(self.tribe, page["units"])
            if unit:
                count = min(page["units"][unit]["max"], max(0, int(st["resources"]["crop"]["prod"]) - guard.CROP_RESERVE))
                if count > 0:
                    log.info("[%s] %strain %d %s in Barracks (slot %d): the stock is safer in training", v["name"], label,
                             count, units.name(unit), slot)
                    if not self.dry_run:
                        self.client.train(slot, unit, count)
                    actions.append({"action": "train", "name": units.name(unit), "count": count, "slot": slot,
                                    "reason": "stock into troops before the raid", "village": v["name"],
                                    "time": int(now)})
        # 2. every soldier leaves on a raid that outlasts the assault
        slots = guard.marching(self.tribe, st["troops"])
        c = self.coords.get(v["id"])
        if not slots or not c or not rules.find_slot(st, "Rally Point"):
            self.stepped_aside[v["id"]] = a["last"]
            return actions
        ally_names = {x.get("account") for x in self.allies if x.get("account")}
        own_alliance = next((mv["alliance"] for mv in self.raid.data.get("villages", {}).values()
                             if mv.get("owner") == self.client.user and mv.get("alliance")), None)
        cands = [t for t in self.raid.plan_raids(tuple(c), {**plan["raid"], "radius": 60}, self.client.user,
                                                 ally_names, own_alliance, now) if t["action"] == "raid"]
        cands.sort(key=lambda t: math.hypot(t["x"] - c[0], t["y"] - c[1]))
        for t in cands[:8]:
            travel = self.client.send_army(t["x"], t["y"], 4, slots, probe=True).get("travel")
            if not guard.trip_ok(travel, now, a["last"]):
                continue
            n = sum(slots.values())
            log.warning("[%s] %s%d troops leave on a raid to %s (%s|%s), back in %d min", v["name"], label, n,
                        t["name"], t["x"], t["y"], 2 * travel // 60)
            ok = True if self.dry_run else self.client.send_army(t["x"], t["y"], 4, slots)["ok"]
            if ok:
                self.stepped_aside[v["id"]] = a["last"]
                actions.append({"action": "send", "name": f"{n} troops out of the way of {res['who']}", "slot": 39,
                                "reason": f"attack ~{res['attack']} against ~{res['defence']}", "village": v["name"],
                                "time": int(now)})
                return actions
        log.warning("[%s] no safe target far enough to step aside to: the troops stay", v["name"])
        return actions

    def reinforce(self, villages, plan):
        """Send defenders to own or allied villages with incoming attacks (reinforcement). Returns actions.
        Not to a bot village that steps aside (self.stances): troops sent into a fight that cannot be won die."""
        d = plan["defense"]
        if not d["reinforce"] or d["reinforce_share"] <= 0:
            return []
        # "moves_in": troops sent to an own village with a Muster Field live there from then on (game rule,
        # 2026-12-26), so there is nothing to send back: Bot.recall sends them home as a new order (moved.json)
        targets = [{"name": v["name"], "coords": self.coords.get(v["id"]), "incoming": v["state"]["incoming"],
                    "moves_in": bool(rules.find_slot(v["state"], "Rally Point"))} for v in villages]
        for a in self.allies:
            targets += [{"name": _owned(a.get('account'), v['name']), "coords": v.get("coords"),
                         "incoming": v.get("incoming") or {}} for v in a.get("villages", [])]
        if d.get("reinforce_humans", True):
            targets += self.humans.targets(self.client.user)
        targets = [t for t in targets if t["coords"] and (t["incoming"].get("attacks") or 0) > 0]
        aside = {tuple(p["coords"]): (p, self.stances[p["wref"]]) for p in self._posts(villages)
                 if self.stances.get(p["wref"], {}).get("stance") == "aside"}
        for t in targets:
            hit = aside.get(tuple(t["coords"]))
            if hit:
                log.info("no reinforcements for %s: it cannot hold %s (attack ~%d, defence at best ~%d) and steps aside",
                         t["name"], hit[1]["who"], hit[1]["attack"], hit[1]["defence"])
        targets = [t for t in targets if tuple(t["coords"]) not in aside]
        if not targets:
            return []
        path = self.state_dir / "reinforce.json"
        try:
            sent = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            sent = {}
        defenders = combat.defence_units(self.tribe)   # every kind of defender goes, not only the first unit
        skirm = units.skirmisher(self.tribe) if plan.get("archers") else None
        now, actions = time.time(), []
        for t in targets:
            tx, ty = t["coords"]
            key = f"{tx}|{ty}"
            if now - sent.get(key, 0) < REINFORCE_COOLDOWN_S:
                continue
            sent_here = {}   # unit name -> count sent to this target this round (one letter for all villages)
            for v in villages:
                c = self.coords.get(v["id"])
                if not c or tuple(c) == (tx, ty) or v["state"]["incoming"]["attacks"]:
                    continue  # unknown position, the target itself, or under attack itself
                if math.hypot(c[0] - tx, c[1] - ty) > d["reinforce_radius"] \
                        or not rules.find_slot(v["state"], "Rally Point"):
                    continue
                going = {}   # unit id -> count
                for u in defenders:
                    n = int((v["state"]["troops"].get(u, 0) - d["reinforce_keep"]) * d["reinforce_share"])
                    if n >= 1:
                        going[u] = n
                # skirmishers go along: half of those above half the village's target
                extra = {}
                if skirm:
                    n = int((v["state"]["troops"].get(skirm, 0) - d["ranged_target"] // 2) * d["reinforce_share"])
                    if n >= 1:
                        extra[units.extra_slot(skirm)] = n
                if not going and not extra:
                    continue
                what = join_list([f"{n} {units.name(u)}" for u, n in going.items()]
                                 + [f"{n} {units.name(skirm)}" for n in extra.values()])
                unit = max(going, key=going.get) if going else None   # the one the form is checked with
                count = going.get(unit, 0)
                for u, n in going.items():
                    if u != unit:
                        extra[form_slot(u)] = n
                self.vname = v["name"]
                log.info("[%s] %sreinforce %s (%s|%s) with %s: attack incoming", v["name"],
                         "[dry-run] " if self.dry_run else "", t["name"], tx, ty, what)
                ok = True
                if not self.dry_run:
                    if v["id"] is not None:
                        self.client.select_village(v["id"])
                    ok = self.client.send_reinforcement(tx, ty, form_slot(unit) if unit else 1, count,
                                                        unit if unit else skirm, extra)
                if not ok:
                    log.info("[%s] the game refused the reinforcement to %s", v["name"], t["name"])
                    continue
                sent[key] = now
                if t.get("moves_in") and not self.dry_run:
                    gone = {str(u): n for u, n in going.items()}
                    if skirm and units.extra_slot(skirm) in extra:
                        gone[str(skirm)] = extra[units.extra_slot(skirm)]
                    self._moved_add({"at": [tx, ty], "home": list(c), "units": gone, "time": now})
                for u, n in going.items():
                    sent_here[units.name(u)] = sent_here.get(units.name(u), 0) + n
                if skirm and units.extra_slot(skirm) in extra:
                    n = extra[units.extra_slot(skirm)]
                    sent_here[units.name(skirm)] = sent_here.get(units.name(skirm), 0) + n
                actions.append({"action": "reinforce", "name": f"{what} to {t['name']}",
                                "slot": 39, "reason": "attack incoming", "village": v["name"], "time": int(now)})
            if sent_here and now - sent.get(f"note:{key}", 0) >= REINFORCE_NOTE_S:
                # one letter per target, after every village has sent (was one letter per sending village),
                # and not again for the next waves of the same attack
                sent[f"note:{key}"] = now
                try:
                    self.humans.note_reinforcement(self.client, t, join_list([f"{n} {u}" for u, n in sent_here.items()]),
                                                   self.client.user, self.dry_run, sum(sent_here.values()))
                except (requests.RequestException, GameError) as e:
                    log.warning("could not write to %s: %s", t.get("human"), e)
        if not self.dry_run:
            write_json(path, {k: ts for k, ts in sent.items() if now - ts < 24 * 3600})
        return actions

    def _moved(self):
        """Troops that moved into an own village to help it: [{"at": [x, y], "home": [x, y], "units", "time"}]."""
        try:
            data = json.loads((self.state_dir / "moved.json").read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _moved_add(self, entry):
        write_json(self.state_dir / "moved.json", self._moved() + [entry])

    def _send_moved_home(self, villages, plan, last, sent, coming, quiet, now):
        """The helpers that moved into an own village go back to the village they came from once it has been
        quiet, the way reinforcements are called home. Returns actions."""
        moved, kept, actions = self._moved(), [], []
        by_xy = {tuple(self.coords[v["id"]]): v for v in villages if self.coords.get(v["id"])}
        for m in moved:
            at, home = tuple(m["at"]), tuple(m["home"])
            tv, hv = by_xy.get(at), by_xy.get(home)
            if not tv or not hv or m.get("tries", 0) >= 3 or now - m.get("time", 0) > RECALL_FORGET_S:
                continue   # one of the two villages is lost, or the game keeps refusing: forget it
            w = str(tile_id(*at))
            seen = max(last.get(w, 0), sent.get(f"{at[0]}|{at[1]}", 0), m.get("time", 0))
            if w in coming or tv["state"]["incoming"]["attacks"] or now - seen < quiet:
                kept.append(m)
                continue
            keep = plan["defense"].get("reinforce_keep", 0)
            going = {}
            for u, n in m["units"].items():
                n = min(int(n), max(0, tv["state"]["troops"].get(int(u), 0) - keep))
                if n >= 1:
                    going[int(u)] = n
            if not going:
                continue   # they fell there
            what = join_list([f"{n} {units.name(u)}" for u, n in going.items()])
            self.vname = tv["name"]
            log.info("[%s] %ssend %s home to %s (%s|%s): they moved in to help, no attack here for %d hours",
                     tv["name"], "[dry-run] " if self.dry_run else "", what, hv["name"], home[0], home[1],
                     int(now - seen) // 3600)
            if self.dry_run:
                kept.append(m)
                continue
            if tv["id"] is not None:
                self.client.select_village(tv["id"])
            slots = {(units.extra_slot(u) if u >= 200 else form_slot(u)): n for u, n in going.items()}
            first = next(iter(going))
            if not self.client.send_troops(home[0], home[1], 2, slots, first):
                log.info("[%s] the game did not send the helpers home to %s", tv["name"], hv["name"])
                kept.append({**m, "tries": m.get("tries", 0) + 1})
                continue
            actions.append({"action": "recall", "name": f"{what} home to {hv['name']}", "slot": 39,
                            "reason": "no attacks here lately", "village": tv["name"], "time": int(now)})
        if not self.dry_run and kept != moved:
            write_json(self.state_dir / "moved.json", kept)
        return actions

    def recall(self, villages, plan):
        """Bring reinforcements home once the village they defend has been quiet: no attack on its way and
        none landed for defense.recall_quiet_hours (Brandon 2026-12-18: helpers stayed for good, eating the
        host's crop). The alliance feed's attacks are noted every tick (recall.json); the Rally Points are read
        hourly. Never from an alliance Wonder or relic village (wonder.py keeps a garrison there), and the
        champion stays where it is. Returns actions."""
        feed = self.humans.ally
        if not feed:
            return []
        now = time.time()
        path = self.state_dir / "recall.json"
        if self.recall_state is None:
            try:
                self.recall_state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.recall_state = {}
        last = self.recall_state.setdefault("last_attack", {})
        coming = set()
        for a in feed.get("incoming", []):
            w = str(a.get("to"))
            coming.add(w)
            last[w] = max(last.get(w, 0), a.get("arrives", 0))
        quiet = plan["defense"].get("recall_quiet_hours", 6) * 3600
        if quiet <= 0 or now - self.recall_checked < RECALL_CHECK_S:
            if not self.dry_run:
                write_json(path, self.recall_state)
            return []
        self.recall_checked = now
        keep = {str(w["wref"]) for w in wonder_villages(feed) + relic_villages(feed)}
        try:   # Bot.reinforce's send times: an attack was on its way then (also for help sent before this rule)
            sent = json.loads((self.state_dir / "reinforce.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            sent = {}
        actions = []
        for v in villages:
            if not rules.find_slot(v["state"], "Rally Point"):
                continue
            if v["id"] is not None:
                self.client.select_village(v["id"])
            for row in self.client.stationed():
                w, n = str(row["at"]), sum(row["units"].values())
                if n <= 0 or w in keep or w in coming:
                    continue
                x, y = wref_xy(row["at"])
                seen = max(last.get(w, 0), sent.get(f"{x}|{y}", 0))
                if now - seen < quiet:
                    continue
                what = join_list([f"{k} {units.name(u)}" for u, k in row["units"].items() if k])
                self.vname = v["name"]
                log.info("[%s] %sbring home %s from (%s|%s): %s", v["name"], "[dry-run] " if self.dry_run else "",
                         what, x, y, f"no attack there for {int(now - seen) // 3600} hours" if seen
                         else "no attack there on record")
                if not self.dry_run and not self.client.send_back(row["id"]):
                    log.info("[%s] the game did not send the troops at (%s|%s) home", v["name"], x, y)
                    continue
                actions.append({"action": "recall", "name": f"{what} home from ({x}|{y})", "slot": 39,
                                "reason": "no attacks there lately", "village": v["name"], "time": int(now)})
        try:
            actions += self._send_moved_home(villages, plan, last, sent, coming, quiet, now)
        except (requests.RequestException, GameError, ValueError, KeyError) as e:
            log.warning("sending the helpers home failed: %s", e)
        self.recall_state["last_attack"] = {w: t for w, t in last.items() if now - t < RECALL_FORGET_S}
        if not self.dry_run:
            write_json(path, self.recall_state)
        return actions

    def champion_tick(self, villages, plan, roles=None, quiet=None, attacked=False):
        """Every plan["champion"]["every_minutes"]: the champion's rules (travbot/champion.py), run from
        the first village with a Champion's Hall."""
        cfg = plan["champion"]
        if not cfg["enabled"] or time.time() - self.champion_checked < cfg["every_minutes"] * 60:
            return []
        self.champion_checked = time.time()
        for v in villages:
            slot = next((int(s) for s, b in v["state"]["buildings"].items() if b and b["name"] == "Hero's Mansion"), None)
            if slot is None:
                continue
            if v["id"] is not None:
                self.client.select_village(v["id"])
            self.vname = v["name"]
            acts = self.champion.step(slot, cfg, roles, quiet, attacked)
            now = int(time.time())
            return [{**a, "village": v["name"], "time": now} for a in acts]
        return []

    def raids(self, villages, plan):
        """Raid safe targets (travbot/raid.py): learn from new reports, refresh the map once a day,
        check oases for animals, then send scouts/raids from villages with raiders at home."""
        r = plan["raid"]
        if not r["enabled"]:
            return []
        # the big human players (scoreboard) may be raided when nobody is home; never a bot of either alliance
        r = {**r, "bots": self.hostiles.bots,
             "big_players": scoreboard.big_humans(self.state_dir.parent, plan["counter"]["min_player_pop"])}
        book, now, actions = self.raid, time.time(), []
        me = self.client.user
        ally_names = {a.get("account") for a in self.allies if a.get("account")}
        own = {v["name"] for v in villages}
        raider_ids = {u for u in self.raiders.values() if u}
        scout = scout_unit(self.tribe)

        # 1. reports of our own raids and scouting missions
        seen = set(book.data["seen_reports"])
        for rep in self.client.reports():
            if rep["id"] in seen:
                continue
            seen.add(rep["id"])
            book.data["seen_reports"].append(rep["id"])
            topic = rep["topic"]
            # our own missions: learn() matches them by target village against what we sent
            # (a single-village account has no village names in the list to match the topic with)
            if not book.data["out"] or (" attacks " not in topic and " scouts " not in topic)                     or any(topic.endswith(" " + n) for n in own):
                continue
            parsed = self.client.report(rep["id"])
            if parsed:
                line = book.learn(parsed, raider_ids, scout, r, now)
                if line:
                    log.info("raid: %s", line)

        # 2. the map around every village, once a day
        coords = [tuple(self.coords[v["id"]]) for v in villages if self.coords.get(v["id"])]
        own_alliance = None
        if coords and book.scan_due(24, now):
            done = set()
            for (x, y) in coords:
                for cx, cy in ((x - 6, y - 6), (x + 6, y - 6), (x - 6, y + 6), (x + 6, y + 6)):
                    if (cx, cy) in done:
                        continue
                    done.add((cx, cy))
                    tiles = self.client.map_block(cx, cy)
                    book.observe(tiles, now)
            log.info("raid: map scanned, %d villages and %d free oases known",
                     len(book.data["villages"]), len(book.data["oases"]))
        for v in book.data["villages"].values():
            if v.get("owner") == me and v.get("alliance"):
                own_alliance = v["alliance"]
                break

        # 3. a few oases' animals (unoccupied oases are only worth it when empty)
        for (x, y) in coords:
            for key in book.oases_to_check((x, y), r["radius"], r["rescout_hours"], 3, now):
                o = book.data["oases"][key]
                book.set_animals(key, self.client.oasis_animals(o["x"], o["y"]), now)

        # 4. send
        for v in villages:
            c = self.coords.get(v["id"])
            st = v["state"]
            if not c or st["incoming"]["attacks"] or not rules.find_slot(st, "Rally Point"):
                continue
            room = r["max_out"] - len(book.out_from(v["id"], now))
            if room <= 0:
                continue
            # the best raider actually at home (defenders stay home), else the one the village trains
            raider, spare = self.raiders.get(v["id"]), 0
            for u in raider_choices(self.tribe):
                keep = plan["defense"]["unit_target"] if u == rules.basic_defender(self.tribe) else 0
                n = st["troops"].get(u, 0) - keep
                if n >= r["min_wave"]:
                    raider, spare = u, n
                    break
            scouts = st["troops"].get(scout, 0) if scout else 0
            for t in book.plan_raids(tuple(c), r, me, ally_names, own_alliance, now):
                if room <= 0:
                    break
                if t["action"] == "scout":
                    if scouts < r["scout_count"]:
                        continue
                    n, unit, mode = r["scout_count"], scout, 3
                else:
                    n = min(book.wave(t["key"], r), spare)
                    if not raider or n < r["min_wave"]:
                        continue
                    unit, mode = raider, 4
                what = f"{t['action']} {t['name']} ({t['x']}|{t['y']}, {t['kind']}"
                what += f", {t['owner']})" if t.get("owner") else ")"
                self.vname = v["name"]
                log.info("[%s] %s%s with %d %s", v["name"], "[dry-run] " if self.dry_run else "", what, n,
                         units.plural(units.name(unit)) if n != 1 else units.name(unit))
                ok = True
                if not self.dry_run:
                    if v["id"] is not None:
                        self.client.select_village(v["id"])
                    ok = self.client.send_troops(t["x"], t["y"], mode, {form_slot(unit): n}, check_unit=unit)
                if not ok:
                    log.info("[%s] the game refused the %s on %s; skipping it for a day", v["name"], t["action"], t["name"])
                    book.data["targets"].setdefault(t["key"], {})["blocked_until"] = now + 86400
                    continue
                if not self.dry_run:
                    book.sent(v["id"], t["key"], t["action"], n, now)
                room -= 1
                if mode == 3:
                    scouts -= n
                else:
                    spare -= n
                actions.append({"action": t["action"], "name": f"{n} {units.name(unit)} to {t['name']}",
                                "slot": 39, "reason": t["kind"], "village": v["name"], "time": int(now)})
        book.forget_old(now)
        if not self.dry_run:
            book.save()
        return actions

    def village_tick(self, vid, state, plan, village_count):
        """Place orders for one village. Returns (state, actions, waits, reserved, note)."""
        actions, waits, note = [], [], None
        label = "[dry-run] " if self.dry_run else ""
        base_plan = plan
        role = self.role_of.get(vid, "feeder")
        plan = overlay(plan, role, self.phase, guardian=(vid is not None and vid == self.roles.data.get("guardian")))
        if self.phase in ("growth", "relics", "wonder"):
            # crop limits the army now (the surplus goes into troops): crop fields first much earlier
            plan = {**plan, "min_net_crop": rules.crop_first_below(state, plan)}

        if state["incoming"]["attacks"]:
            log.warning("[%s] %d attack(s) incoming, first in %ss", self.vname,
                        state["incoming"]["attacks"], state["incoming"]["first_in"])
            self._defend(state, plan, None, actions)
            state = self.client.village()

        capital = (vid is not None and vid == self.capital) or village_count == 1
        if capital and self.diplomacy:
            # Local change 2026-12-23: out of the alliance with no Embassy (destroyed): rebuild it first
            emb = self.diplomacy.embassy_target()
            if emb:
                plan = {**plan, "building_targets": [emb] + plan["building_targets"]}
        elif self.diplomacy and village_count > 1:
            # 2026-12-29: one more village keeps a spare Embassy, so one lost Embassy no longer costs the alliance
            emb = self.diplomacy.spare_embassy_target(vid, state, set(self.coords))
            if emb:
                plan = {**plan, "building_targets": [emb] + plan["building_targets"]}
        if capital:
            try:
                if self._production_bonus(state, plan, actions):
                    state = self.client.village()
            except (requests.RequestException, GameError, ValueError, KeyError) as e:
                log.warning("[%s] production bonus failed: %s", self.vname, e)
        try:
            # a village that waits for settlers keeps its stock for them: no NPC trade for a field
            if vid not in self.expansion.wanted \
                    and self._npc(vid, state, plan, actions, capital, self._settle(state, plan, capital, village_count)) \
                    and not self.dry_run:
                state = self.client.village()
        except (requests.RequestException, GameError, ValueError, KeyError) as e:
            log.warning("[%s] NPC trade failed: %s", self.vname, e)

        first = self._settle(state, plan, capital, village_count)
        reserved = self._reservation(state, plan, first)
        if reserved:
            waits.append(reserved["eta"])

        if vid not in self.coords and plan["expansion"]["enabled"] \
                and rules.building_level(state, "Residence") >= 10:
            self.coords[vid] = self.client.coordinates()
        if not self.dry_run:
            note = self.expansion.step(self.client, vid, self.coords.get(vid), state, plan,
                                       self.tribe, village_count, reserved, self._ally_tiles())
            if note:
                log.info("[%s] %s", self.vname, note)
                state = self.client.village()
            # settlers the village cannot pay for yet go before fields, buildings and troops
            want = self.expansion.wanted.get(vid)
            if want:
                eta = min(rules.seconds_until_affordable(want["cost"], rules.stock(state)), SETTLER_WAIT_MAX_S)
                reserved = {"name": "settlers", "slot": None, "cost": want["cost"], "eta": eta}
                waits.append(eta)

        # spare gold finishes long jobs first, so their build slot can take a new order right away
        if self._spend_gold(vid, state, plan, actions, capital) and not self.dry_run:
            state = self.client.village()

        # storage first: Warehouse and Granary to level 3 before anything else (not in the opening, where the
        # first fields matter more than room the village cannot fill yet)
        while self.phase != "opening" and len(actions) < self.max_actions:
            store = rules.storage_candidate(state)
            info = self._inspect(store) if store else {}
            if not info.get("href"):
                break  # done, not affordable yet, or the builders are busy
            self._act(store, info["href"], actions, label)
            if self.dry_run:
                break
            state = self.client.village()

        # the settling Residence goes before fields and other buildings
        first = self._settle(state, plan, capital, village_count)
        if first and len(actions) < self.max_actions:
            info = self._inspect(first)
            if info.get("href"):
                self._act(first, info["href"], actions, label)
                if not self.dry_run:
                    state = self.client.village()

        for pick in (rules.field_candidates, rules.building_candidates):
            while len(actions) < self.max_actions:
                placed = False
                for cand in pick(state, plan):
                    info = self._inspect(cand)
                    if info.get("href"):
                        if reserved and cand["slot"] != reserved["slot"] and info.get("cost") \
                                and rules.delays_reserved(reserved["cost"], rules.stock(state), info["cost"]):
                            log.debug("skip %s: saving for %s", cand["name"], reserved["name"])
                            continue
                        self._act(cand, info["href"], actions, label)
                        placed = True
                        # an order went in at this length: the limit is higher than remembered
                        if len(state.get("queue") or []) >= self._busy_limit(vid):
                            self._set_busy(vid, len(state.get("queue") or []) + 1)
                        break
                    if info.get("cost"):
                        waits.append(rules.seconds_until_affordable(info["cost"], rules.stock(state)))
                    if "workers" in (info.get("status") or "").lower():
                        self._note_busy(vid, state, info)
                        break  # this queue is full; cheaper candidates won't help
                if not placed or self.dry_run:
                    break
                state = self.client.village()  # resources and queue changed

        if not state["incoming"]["attacks"]:
            self._defend(state, plan, reserved, actions)
            try:
                self._defend_ranged(state, plan, reserved, actions)
            except (requests.RequestException, GameError, ValueError, KeyError) as e:
                log.warning("[%s] archer defence failed: %s", self.vname, e)
            try:
                self._train_raiders(vid, state, plan, reserved, actions)
            except (requests.RequestException, GameError, ValueError, KeyError) as e:
                log.warning("[%s] raider training failed: %s", self.vname, e)
            try:
                mil = self.mil_role.get(vid, role)   # the capital trains the army until the army village can
                elsewhere = {}
                for o in self.last_seen:
                    if o["id"] != vid:
                        for u, n in o["state"]["troops"].items():
                            elsewhere[u] = elsewhere.get(u, 0) + n
                self.army.village_step(vid, state, mil, base_plan, self.phase, reserved, actions, village_count,
                                       max(1, sum(1 for r in self.mil_role.values() if r == "army")),
                                       self.champ_extra if mil == "army" else None, elsewhere)
                if not self.dry_run:
                    state = self.client.village()
                # the troops stop at half the crop-first mark: room for the reinforcements that come home
                self._spend_surplus(vid, state, plan, mil, capital, reserved, actions,
                                    max(base_plan["min_net_crop"], plan["min_net_crop"] // 2))
            except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
                log.warning("[%s] army work failed: %s", self.vname, e)
        return state, actions, waits, reserved, note

    def _train_page_for(self, state, unit):
        """(slot, train page) of the Barracks or Stable that offers `unit`, or (None, None)."""
        for building in ("Barracks", "Stable"):
            slot = rules.find_slot(state, building)
            if slot is None:
                continue
            page = self.client.train_page(slot)
            if unit in page["units"]:
                return slot, page
        return None, None

    def _order(self, state, plan, reserved, actions, unit, target, share, why):
        """Train `unit` up to `target` (counting those at home) within `share` of each resource."""
        slot, page = self._train_page_for(state, unit)
        if slot is None:
            return False
        info = page["units"][unit]
        count = min(rules.troop_order(info["cost"], state["troops"].get(unit, 0), page["training"].get(unit, 0),
                                      target, rules.stock(state), share), info["max"])
        if count <= 0:
            return True
        spend = {k: c * count for k, c in info["cost"].items()}
        if reserved and rules.delays_reserved(reserved["cost"], rules.stock(state), spend):
            return True
        log.info("[%s] %strain %d %s (slot %d) for %s", self.vname, "[dry-run] " if self.dry_run else "",
                 count, units.name(unit), slot, why)
        if not self.dry_run:
            self.client.train(slot, unit, count)
        actions.append({"action": "train", "name": units.name(unit), "count": count, "slot": slot,
                        "reason": why, "time": int(time.time())})
        return True

    def _train_raiders(self, vid, state, plan, reserved, actions):
        """Raiding villages (with a Rally Point) keep `raid.unit_target` raiders on top of their
        defenders, and a few scouts for looking at targets first."""
        r = plan["raid"]
        if not r["enabled"] or r["unit_target"] <= 0 or not rules.find_slot(state, "Rally Point"):
            return
        defender = rules.basic_defender(self.tribe)
        raider = None
        for u in raider_choices(self.tribe):
            slot, _ = self._train_page_for(state, u)
            if slot is not None:
                raider = u
                break
        self.raiders[vid] = raider
        if raider is not None:
            extra = plan["defense"]["unit_target"] if raider == defender else 0
            self._order(state, plan, reserved, actions, raider, r["unit_target"] + extra, r["budget_share"], "raiding")
        scout = scout_unit(self.tribe)
        if scout:
            self._order(state, plan, reserved, actions, scout, 2 * r["scout_count"], r["budget_share"], "scouting")

    def tick(self, plan):
        """One round over all villages. Returns (status_villages, actions, sleep_seconds)."""
        task_actions = []
        try:  # timed sends first, to the second: a wave of a joint strike must not wait for the round
            task_actions += self.army.run_due()
            self.army.save()
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("timed sends failed: %s", e)
        try:  # finished tasks first: the rewards land in the first village and can be spent this round
            for key, paid in self.client.claim_tasks(self.dry_run):
                log.info("task reward %s: %s", key, paid or "claimed")
                task_actions.append({"action": "task", "name": f"task {key}", "village": "",
                                     "reason": paid or "claimed", "time": int(time.time())})
        except (requests.RequestException, ValueError, KeyError) as e:
            log.warning("claiming task rewards failed: %s", e)
        except GameError as e:
            if isinstance(e, WorldNotOpen):
                raise
            log.warning("claiming task rewards failed: %s", e)
        first = self.client.village()
        villages = first["villages"] or [{"id": None, "name": "village", "x": None, "y": None, "current": True}]
        if time.time() - self.capital_checked > 6 * 3600:  # the capital rarely changes
            try:
                self.capital = self.client.capital_id()
            except (requests.RequestException, GameError):
                pass
            self.capital_checked = time.time()
        if time.time() - self.archers_checked > 3600:
            try:
                self.archers = self.client.archers_enabled()
            except (requests.RequestException, GameError):
                pass
            self.archers_checked = time.time()
        plan = {**plan, "archers": self.archers}
        self.last_plan = plan
        self.day = self.world.day(self.client)
        from .world import phase as _phase
        self.phase = _phase(self.day)
        known = self.last_seen
        if not known:   # first round: last run's village states from status.json, else just the village list
            try:
                prev = {v["id"]: v for v in json.loads((self.state_dir / "status.json").read_text(encoding="utf-8"))["villages"]}
            except (OSError, ValueError, KeyError, TypeError):
                prev = {}
            known = [{"id": v["id"], "state": {"resources": (prev.get(v["id"]) or {}).get("resources")
                                                or {k: {"prod": 0} for k in ("wood", "clay", "iron", "crop")}}}
                     for v in villages]
        self.role_of = self.roles.assign(known, self.capital)
        self.mil_role = self.roles.military(self.role_of, self.capital)
        if plan["champion"]["enabled"] and plan["champion"]["strategy"]:
            best_hall = max((rules.building_level(v["state"], "Hero's Mansion") for v in self.last_seen), default=0)
            self.champ_extra = self.champions.wanted_units(best_hall, self.phase)
        log.info("world day %s, phase %s; roles: %s", self.day or "?", self.phase,
                 ", ".join(f"{v['name']} {self.role_of.get(v['id'])}"
                           + (" (trains the army)" if self.mil_role.get(v["id"]) == "army"
                              and self.role_of.get(v["id"]) != "army" else "")
                           for v in villages if self.role_of.get(v["id"]) != "feeder") or "all feeders")
        try:
            self.allies = ally_status(self.state_dir)
        except OSError as e:
            log.warning("could not read the allied bots' status: %s", e)
            self.allies = []
        for v in villages:  # a single village has no coordinates in the village list: ask the map once
            if v["x"] is None and self.coords.get(v["id"]) is None:
                try:
                    self.coords[v["id"]] = self.client.coordinates()
                except (requests.RequestException, GameError, ValueError):
                    pass
        out, all_actions, soon, seen = [], list(task_actions), [], []
        for v in villages:
            self.vname = v["name"]
            if v["id"] is not None:
                self.client.select_village(v["id"])
                if v["x"] is not None:
                    self.coords[v["id"]] = (v["x"], v["y"])
                state = self.client.village()
            else:
                state = first
            state, actions, waits, reserved, note = self.village_tick(v["id"], state, plan, len(villages))
            seen.append({**v, "state": state, "reserved": reserved})
            all_actions += [{**a, "village": v["name"]} for a in actions]
            soon += [job["seconds_left"] + 10 for job in state["queue"]] + [w + 10 for w in waits if w > 0]
            if state["incoming"]["attacks"]:
                soon.append(ATTACK_SLEEP)
            out.append({
                "id": v["id"], "name": v["name"], "coords": self.coords.get(v["id"]), "role": self.role_of.get(v["id"]),
                "resources": state["resources"], "queue": state["queue"], "fields": state["fields"],
                "buildings": {str(k): b for k, b in sorted(state["buildings"].items()) if b},
                "troops": {units.name(u): n for u, n in sorted(state["troops"].items())},
                "incoming": state["incoming"],
                "saving_for": {"name": reserved["name"], "eta_min": int(reserved["eta"] // 60)} if reserved else None,
                "expansion_note": note,
                "gold": state.get("gold"),
                "capital": v["id"] is not None and v["id"] == self.capital,
            })
        try:
            all_actions += self.share(seen, plan)
        except (requests.RequestException, GameError, ValueError, KeyError) as e:
            log.warning("resource sharing failed: %s", e)
        self.last_seen = seen
        if not self.dry_run:
            self.roles.note_ready(seen, self.role_of)
        try:  # the alliance's human members: read once per round for gifts and reinforcement targets
            if self.humans.refresh(self.client):
                for who, victim in self.hostiles.observe(self.humans.ally):
                    log.info("hostile: %s attacks %s", who, victim)
                all_actions += self.humans.gifts(self.client, seen, plan, self.client.user, self.coords, self.dry_run)
                all_actions += self.humans.starter_gifts(self.client, seen, plan, self.client.user, self.coords,
                                                         self.dry_run)
            # the alliance's "help is on the way" letter, once every bot that sends troops has had its round
            self.humans.send_help_letters(self.client, self.client.user, self.dry_run)
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("help for human members failed: %s", e)
        try:  # reports: what attackers sent, what our scouts saw
            # a single village has no name in the village list ("village"): its reports carry the default name
            self.army.learn([v["name"] if v["id"] is not None else f"{self.client.user}'s village" for v in seen])
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("reading reports failed: %s", e)
        try:  # stand or step aside, decided by the numbers; reinforce() reads the stances
            all_actions += self.guard(seen, plan)
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("guard failed: %s", e)
        try:
            all_actions += self.reinforce(seen, plan)
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("reinforcement failed: %s", e)
        try:
            all_actions += self.recall(seen, plan)
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("bringing reinforcements home failed: %s", e)
        try:
            all_actions += self.raids(seen, plan)
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("raiding failed: %s", e)
        try:
            all_actions += self.champion_tick(seen, plan, self.champions.roles(), self.champions.quiet_jobs(),
                                              bool((self.humans.ally or {}).get("incoming")))
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("champion failed: %s", e)
        try:  # timed sends from members' letters, then the counter-strike, then the Wonder / relic support
            all_actions += self.army.run_schedule()
            members = {m["name"] for m in (self.humans.ally or {}).get("members", []) if not m.get("bot")}
            map_pop = {int(k): v.get("pop") for k, v in self.raid.data.get("villages", {}).items()}
            all_actions += self.army.strikes(seen, self.coords, plan, self.client.user, members, map_pop,
                                             war_champ=self.champions.war_champion,
                                             map_villages=self.raid.data.get("villages", {}))
            self.army.joint(seen, self.coords, plan, self.client.user)   # the alliance's joint strikes (ops.py)
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("army failed: %s", e)
        if self.asks is not None:
            try:  # attacks members asked for: scouts first, then the alliance's armies are counted (asks.py)
                all_actions += self.asks.step(seen, self.coords, plan)
            except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
                log.warning("requested attacks failed: %s", e)
        try:
            all_actions += self.support.step(seen, self.coords, plan, self.humans.ally)
            # a member started a Wonder: a letter of congratulations and support (once per bot and Wonder)
            writer = self.diplomacy.writer if self.diplomacy else template_letter
            all_actions += self.support.letters(seen, self.coords, plan, self.humans.ally, writer, self.client.user)
        except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
            log.warning("Wonder/relic support failed: %s", e)
        if plan["champion"]["enabled"] and plan["champion"]["strategy"]:
            try:   # three champions with jobs: train, move home, clear oases (travbot/champions.py)
                self.champions.note_attacks(self.humans.ally, {v["id"] for v in seen})
                guardian = self.champions.guardian_village(seen, self.role_of, self.coords,
                                                           wonder_villages(self.humans.ally))
                if not self.dry_run:
                    self.roles.set_guardian(guardian)
                all_actions += self.champions.step(seen, self.mil_role, self.coords, self.phase, self.capital, guardian)
                for v in seen:
                    if self.mil_role.get(v["id"]) != "army":
                        continue
                    from . import combat as _combat
                    offence = {u: v["state"]["troops"].get(u, 0) for u in _combat.offence_units(self.tribe)}
                    all_actions += self.champions.clear_oasis(v, self.coords, {u: n for u, n in offence.items() if n},
                                                              self.raid, plan,
                                                              rules.building_level(v["state"], "Hero's Mansion"))
            except (requests.RequestException, GameError, ValueError, KeyError, TypeError) as e:
                log.warning("champions failed: %s", e)
        self.army.save()
        nxt = self.army.next_departure()
        if nxt is not None:
            soon.append(max(15, nxt - time.time() - 30))
        try:  # while the alliance gathers for a joint strike: a round at least every five minutes
            if self.hostiles.alliance is not None and self.army.ops.open(self.hostiles.alliance):
                soon.append(300)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if self.diplomacy:
            try:
                msg = self.diplomacy.step(self.client, seen, self.dry_run)
                if msg:
                    log.info("diplomacy: %s", msg)
                    all_actions.append({"action": "diplomacy", "name": msg, "village": "", "reason": "",
                                        "time": int(time.time())})
            except (requests.RequestException, GameError, ValueError, KeyError) as e:
                log.warning("diplomacy failed: %s", e)
        if not self.dry_run:
            try:  # the hourly scoreboard (travbot/scoreboard.py): whichever bot comes by first writes it
                root = self.state_dir.parent
                scoreboard.maybe_refresh(self.client, root,
                                         sorted(d for d in root.glob("state*") if (d / "bot-account.json").is_file()),
                                         self.hostiles.forces(), self.day)
            except Exception:  # the scoreboard must never stop the bot
                log.exception("scoreboard failed")
        sleep = min(soon) if soon else IDLE_SLEEP
        floor = 15 if nxt is not None and nxt - time.time() < MIN_SLEEP else MIN_SLEEP   # a timed send is near
        sleep = max(floor, min(MAX_SLEEP, sleep)) + random.uniform(0, 20 if floor == MIN_SLEEP else 2)
        return out, all_actions, sleep


def _alliance_summary(feed):
    if not feed or not feed.get("alliance"):
        return None
    members = feed.get("members", [])
    return {"name": feed["alliance"].get("name"), "members": len(members),
            "humans": sum(1 for m in members if not m.get("bot")),
            "wonders": len(wonder_villages(feed)), "relics": len(relic_villages(feed))}


def _owned(account, village):
    """ "AIBot's village 3", not "AIBot's AIBot's village 3": default village names already carry the owner."""
    return village if village.startswith(f"{account}'s") else f"{account}'s {village}"


STRATEGIST_CLEAR_S = 15 * 60   # the model is not asked when a timed send is due this soon


def run_bot(state_dir, args, ready):
    """The loop for one account (runs in its own thread, named after the account)."""
    account = json.loads((state_dir / "bot-account.json").read_text(encoding="utf-8"))
    client = GameClient(os.environ.get("TRAVBOT_BASE_URL", "http://192.168.68.205"),
                        account["user"], account["pw"])
    tribe = int(account.get("tribe", 3))
    max_age = float(os.environ.get("TRAVBOT_PLAN_MAX_AGE_HOURS", "6"))
    ollama_url = os.environ.get("TRAVBOT_OLLAMA_URL", "http://192.168.68.87:11434")
    advisor = None
    if ollama_url:
        advisor = Advisor(
            ollama_url,
            os.environ.get("TRAVBOT_IDLE_URL", "http://192.168.68.87:8911/idle.json"),
            [m.strip() for m in os.environ.get("TRAVBOT_ADVISOR_MODELS", "gemma4:26b,ornith:9b").split(",") if m.strip()],
            state_dir,
            interval_s=60 * float(os.environ.get("TRAVBOT_ADVISOR_INTERVAL_MIN", "60")),
            retry_s=60 * float(os.environ.get("TRAVBOT_ADVISOR_RETRY_MIN", "10")),
            yield_to_others=os.environ.get("TRAVBOT_OLLAMA_YIELD", "1") != "0",
            tribe=tribe,
        )

    def writer(kind, ctx):
        letter = None
        if advisor:
            try:
                letter = advisor.letter(kind, ctx)
            except Exception:  # a letter must never stop the bot
                log.exception("AI letter failed")
        return letter or template_letter(kind, ctx)

    bot = Bot(client, tribe, state_dir, int(os.environ.get("TRAVBOT_MAX_ACTIONS", "6")), args.dry_run,
              Diplomacy(state_dir, account["user"], writer))
    # players' letters + thank-yous for resources, written by the local model (travbot/mailer.py)
    mailer = None
    if ollama_url and os.environ.get("TRAVBOT_MAIL_AI", "") == "1" and not args.dry_run:
        all_bots = []
        for d in state_dir.parent.glob("state*"):
            try:
                all_bots.append(json.loads((d / "bot-account.json").read_text(encoding="utf-8"))["user"])
            except (OSError, ValueError, KeyError):
                pass
        mail_models = os.environ.get("TRAVBOT_MAIL_MODELS") or os.environ.get("TRAVBOT_ADVISOR_MODELS", "gemma4:26b,ornith:9b")
        mailer = Mailer(client, account["user"], tribe, state_dir, ollama_url,
                        [m.strip() for m in mail_models.split(",") if m.strip()], all_bots)
        mailer.requests = Requests(bot, ollama_url, [m.strip() for m in mail_models.split(",") if m.strip()])
        mailer.ally_feed = lambda: bot.humans.ally   # where members live, for the replies
        bot.asks = Asks(bot, ollama_url, [m.strip() for m in mail_models.split(",") if m.strip()])
        bot.care = Care(bot, ollama_url, [m.strip() for m in mail_models.split(",") if m.strip()])
    elif not args.dry_run:
        bot.care = Care(bot)   # no model: the check-in is a template anyway, the news goes in plain words
    ready.set()

    history = []
    world_over_logged = False
    prestart_logged = False
    while True:
        # A Wonder at level 100 ends the world: every order would only bounce to winner.php, so sit it out.
        try:
            won = client.world_won()
        except WorldNotOpen:  # before the start: no login form yet; look again every minute
            if not prestart_logged:
                log.info("the world has not opened yet: trying again every %d s", PRESTART_SLEEP)
                prestart_logged = True
            if args.once:
                return
            time.sleep(PRESTART_SLEEP)
            continue
        except Exception:  # a failed check must not stop the bot; the tick below reports real trouble
            won = False
        if prestart_logged:
            log.info("the world is open: starting")
            prestart_logged = False
        if won:
            if not world_over_logged:
                log.info("the world has been won (a Wonder reached level 100): no more orders, checking again every %d min",
                         WORLD_OVER_SLEEP // 60)
                world_over_logged = True
            if args.once:
                return
            time.sleep(WORLD_OVER_SLEEP)
            continue
        world_over_logged = False

        plan, source = planmod.load(state_dir / "plan.json", max_age)
        status = None
        try:
            villages, actions, sleep = bot.tick(plan)
            history = (history + actions)[-50:]
            status = {"updated": int(time.time()), "account": account["user"], "plan_source": source,
                      "tribe": bot.tribe, "villages": villages, "expansion": bot.expansion.summary(),
                      "raid": bot.raid.summary(),
                      "world": {"day": bot.day, "phase": bot.phase, "relics_day": bot.world.info()["relics_day"],
                                "wonder_day": bot.world.info()["wonder_day"]},
                      "hostiles": bot.hostiles.summary(plan["counter"]["hostile_days"]),
                      "army": bot.army.summary(),
                      "champions": bot.champions.summary(),
                      "alliance": _alliance_summary(bot.humans.ally),
                      "diplomacy": bot.diplomacy.summary() if bot.diplomacy else None,
                      "asks": bot.asks.summary() if bot.asks else [],
                      "recent_actions": history, "next_tick_in": int(sleep)}
            if not args.dry_run:
                write_json(state_dir / "status.json", status)
            log.info("tick done: %d order(s) in %d village(s), plan=%s, next tick in %ds",
                     len(actions), len(villages), source, sleep)
        except WorldNotOpen:  # reset while running: wait for the start like above
            sleep = PRESTART_SLEEP
        except Exception as e:  # one account's failure must not stop its thread (or the other bots)
            log.exception("tick failed: %s", e)
            sleep = ERROR_SLEEP

        if mailer and status:
            # the model is not asked when a timed wave is due soon: an answer can take minutes, and a wave of
            # a joint strike has to leave to the second (more so now that a member may be marching with it)
            due = bot.army.next_departure()
            busy = due is not None and due - time.time() <= STRATEGIST_CLEAR_S
            if not busy:
                mailer.tick()
            try:  # attacks members asked for: this ruler's yes or no, and the letters it owes (asks.py)
                bot.asks.after_round(mailer._write, busy)
            except Exception:  # letters must never stop the bot
                log.exception("requested attacks: verdict or letters failed")

        if bot.care and status:
            try:  # the check-in and the weekly news for the members the bots look after (care.py)
                due = bot.army.next_departure()
                bot.care.after_round(due is not None and due - time.time() <= STRATEGIST_CLEAR_S)
            except Exception:  # letters must never stop the bot
                log.exception("letters to the members we look after failed")

        if advisor and status and not args.dry_run:
            # the model's jobs (travbot/strategist.py): the alliance's main enemy and the daily review. Never
            # while a timed wave of a joint strike is near: an answer can take minutes.
            try:
                due = bot.army.next_departure()
                if due is None or due - time.time() > STRATEGIST_CLEAR_S:
                    root = state_dir.parent
                    hostile = bot.hostiles.active(plan["counter"]["hostile_days"])
                    for line in strategist.maybe_run(
                            root, sorted(d for d in root.glob("state*") if (d / "bot-account.json").is_file()),
                            account["user"], plan["counter"]["min_player_pop"],
                            {p["name"]: p.get("attacks", 0) for p in hostile.values()},
                            advisor.ask, advisor.pc_idle, client.player_villages, bot.hostiles.alliance):
                        log.info("%s", line)
            except Exception:  # the model must never stop the bot
                log.exception("strategist crashed")
        if args.once:
            return
        time.sleep(sleep)


def _restart_watcher(flag):
    """Restart without TrueNAS: when the file RESTART appears next to the code (bot/RESTART on the share), delete it
    and exit; Docker's restart policy starts the container again with fresh code. Only exits if the file could be
    deleted, so a stuck file can never cause a restart loop."""
    warned = False
    while True:
        try:
            if flag.exists():
                flag.unlink()
                log.info("RESTART file found - exiting so Docker restarts the bot with fresh code")
                logging.shutdown()
                os._exit(0)
        except OSError as e:
            if not warned:
                log.error("RESTART file found but could not be deleted (%s) - not restarting", e)
                warned = True
        time.sleep(5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="run a single tick and exit")
    ap.add_argument("--dry-run", action="store_true", help="decide but don't place orders")
    ap.add_argument("--advise-now", action="store_true", help="no longer used (the model writes no plans)")
    ap.add_argument("--only", help="run only this account (folder name, e.g. state-roman)")
    args = ap.parse_args()

    primary = pathlib.Path(os.environ.get("TRAVBOT_STATE_DIR", "state")).resolve()
    primary.mkdir(parents=True, exist_ok=True)
    setup_logging()
    if not args.once:
        threading.Thread(target=_restart_watcher, args=(primary.parent / "RESTART",), name="restart-watch", daemon=True).start()
    dirs = discover_state_dirs(primary)
    if args.only:
        dirs = [d for d in dirs if d.name == args.only]

    bots = []
    for i, d in enumerate(dirs):
        name = json.loads((d / "bot-account.json").read_text(encoding="utf-8"))["user"]
        add_bot_log(d, name, also_main=(i == 0))
        bots.append((name, d))

    web_port = int(os.environ.get("TRAVBOT_WEB_PORT", "8080"))
    if web_port and not args.once:
        web.serve(bots, web_port)

    threads = []
    for i, (name, d) in enumerate(bots):
        ready = threading.Event()
        th = threading.Thread(target=run_bot, args=(d, args, ready), name=name, daemon=True)
        th.start()
        ready.wait(60)
        threads.append(th)
        if i + 1 < len(bots):
            time.sleep(20)  # stagger the accounts a little
    log.info("running %d bot(s): %s", len(bots), ", ".join(n for n, _ in bots))

    # The Sentry (AI sitter, travbot/sentry.py): one extra thread, only when its folder holds sentry.json
    sentry_dir = pathlib.Path(os.environ.get("TRAVBOT_SENTRY_DIR", str(primary.parent / "sentry")))
    if (sentry_dir / "sentry.json").is_file() and not args.only:
        from .sentry import Sentry
        sentry = Sentry(sentry_dir, dry_run=args.dry_run)
        th = threading.Thread(target=sentry.run, kwargs={"once": args.once}, name="Sentry", daemon=True)
        th.start()
        threads.append(th)
    for th in threads:
        th.join()


if __name__ == "__main__":
    main()
