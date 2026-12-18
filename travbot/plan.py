"""The strategy plan: what the rules engine aims for.

DEFAULT_PLAN is the plan: fixed rules (strategy reset, 2026-12-13, step 6). Until then the local AI model
wrote a plan file per bot every hour, about 35 numbers and a building list, and its numbers were timid: keep
75-93 % of storage, armies of 300-1,500, four or five villages. The numbers below are the ones the doctrine
asks for. A plan file written by the model ("source": "llm:...") is no longer read. A plan file written by
hand ("source": "manual...") still overrides the numbers for that bot until it is removed.

The model's job now is the alliance's objective and the daily review: travbot/strategist.py.
"""
import json
import logging
import time

log = logging.getLogger(__name__)

# Buildings that stop below level 20 (game data, GameEngine/Data/buidata.php). The advisor model
# asked for Sawmill 20 / Bakery 16 on 2026-11-07; a target above the cap would sit in the candidate
# list forever and crowd out real targets.
MAX_LEVEL = {"Sawmill": 5, "Brickyard": 5, "Iron Foundry": 5, "Grain Mill": 5, "Bakery": 5, "Brewery": 10}

SYSTEM_ACCOUNTS = ("Admin", "Multihunter", "Taskmaster", "Natars", "Nature", "Support", "Sentry")

DEFAULT_PLAN = {
    # relative priority of each resource when choosing which field to upgrade
    "resource_weights": {"wood": 1.0, "clay": 1.0, "iron": 1.1, "crop": 1.0},
    "field_max_level": 20,
    # keep net crop (production after upkeep) at least this much per hour (rules.crop_first_below raises it
    # to a tenth of the other fields' output)
    "min_net_crop": 30,
    # grow warehouse/granary when a resource would fill up within this many hours
    "storage_buffer_hours": 4,
    # save resources for the top-priority item if it is affordable within this many hours
    # (cheaper items may only go ahead if they delay it by at most ~10 minutes)
    "save_up_hours": 4,
    # village buildings, in priority order: reach each level before moving on. The village's role
    # (travbot/roles.py) puts its own in front. The ladder goes to 20: the building queue is the first place
    # the income goes, and higher Barracks and Stables are what let the troop queues take the rest.
    "building_targets": [
        {"name": "Main Building", "level": 3},
        {"name": "Cranny", "level": 3},
        {"name": "Warehouse", "level": 3},
        {"name": "Granary", "level": 3},
        {"name": "Main Building", "level": 5},
        {"name": "Rally Point", "level": 1},
        {"name": "Barracks", "level": 1},
        {"name": "Marketplace", "level": 1},
        {"name": "Palisade", "level": 3},
        {"name": "Warehouse", "level": 7},
        {"name": "Granary", "level": 6},
        {"name": "Main Building", "level": 10},
        {"name": "Residence", "level": 10},
        {"name": "Cranny", "level": 6},
        {"name": "Marketplace", "level": 5},
        {"name": "Warehouse", "level": 10},
        {"name": "Granary", "level": 10},
        {"name": "Barracks", "level": 5},
        {"name": "Academy", "level": 5},
        {"name": "Blacksmith", "level": 3},
        {"name": "Stable", "level": 5},
        {"name": "Town Hall", "level": 5},
        {"name": "Marketplace", "level": 10},
        {"name": "Palisade", "level": 10},
        {"name": "Barracks", "level": 10},
        {"name": "Stable", "level": 10},
        {"name": "Academy", "level": 10},
        {"name": "Armoury", "level": 5},
        {"name": "Town Hall", "level": 10},
        {"name": "Main Building", "level": 15},
        {"name": "Blacksmith", "level": 10},
        {"name": "Armoury", "level": 10},
        {"name": "Barracks", "level": 15},
        {"name": "Stable", "level": 15},
        {"name": "Marketplace", "level": 15},
        {"name": "Town Hall", "level": 15},
        {"name": "Workshop", "level": 5},
        {"name": "Main Building", "level": 20},
        {"name": "Barracks", "level": 20},
        {"name": "Stable", "level": 20},
        {"name": "Academy", "level": 15},
        {"name": "Blacksmith", "level": 20},
        {"name": "Armoury", "level": 20},
        {"name": "Town Hall", "level": 20},
        {"name": "Palisade", "level": 20},
        {"name": "Marketplace", "level": 20},
        {"name": "Warehouse", "level": 20},
        {"name": "Granary", "level": 20},
    ],
    "defense": {
        # defenders of each of the two kinds (combat.defender_pair) every village keeps at least; what is left
        # over after building goes into more of them (Bot._spend_surplus)
        "unit_target": 200,
        # share of current resources the bot may spend on troops per tick
        "budget_share": 0.25,
        # share it may spend while an attack is incoming
        "emergency_share": 0.8,
        # send defenders to own/allied villages with incoming attacks (reinforcement, never attack)
        "reinforce": True,
        # defenders that always stay home in the sending village
        "reinforce_keep": 40,
        # share of the defenders above reinforce_keep that may go, per attacked village
        "reinforce_share": 0.5,
        # only villages within this many tiles of the attacked one send help
        "reinforce_radius": 45,   # new players spawn further out as the world ages (about 2.4 x days at 3x); 15 missed them after day 10
        # also reinforce human alliance members (humans.py), with a note to them
        "reinforce_humans": True,
        # reinforcements go home once the village they defend has had no attack for this many hours
        # (Brandon 2026-12-18: they stayed for good); 0 = never. Not from Wonder / relic villages (wonder.py).
        "recall_quiet_hours": 6,
        # Archery Range skirmishers (anti-archer defence) to keep in each village. Only on
        # servers with archers: then the bot also aims for Barracks 3, Academy 5 and an
        # Archery Range 5, researches the skirmisher and sends them along when reinforcing.
        "ranged_target": 15,
    },
    "expansion": {
        "enabled": True,
        "max_villages": 12,
        # how far (tiles) to look for a free valley around the settling village
        "search_radius": 13,
        # prefer valleys with at least this many croplands (6 = normal 4-4-4-6)
        "min_crop_fields": 6,
        # skip valleys within this many tiles of an allied bot's village or settling target
        "ally_buffer": 3,
    },
    "gold": {
        # spend village gold on "Finish now" (priced by time left: 25 for 1 h, 100 for 8 h, 700 for 7 days)
        "finish_now": True,
        # never pay more than this for one job
        "max_finish_price": 150,
        # only finish a job that saves at least this many minutes per gold (good value: ~4.5-11 h left)
        "min_minutes_per_gold": 4,
        # gold every village keeps (the capital also keeps what its bonus renewals need, worked out from the
        # bonuses running and the gold it mines; capital_reserve is no longer used, 2026-11-24)
        "reserve": 400,
        "capital_reserve": 0,
        "max_per_tick": 3,
        # the capital keeps +25% production running on the weakest resources (1,000 gold for 7 days, Town Center),
        # renewing it in its last bonus_renew_hours
        "production_bonus": True,
        "bonus_renew_hours": 2,
        # NPC trade (250 gold, needs a Marketplace) when the next field/building would wait this long on one
        # resource and the village holds enough in total; at most once per npc_cooldown_hours per village
        "npc": True,
        "npc_min_wait_minutes": 60,
        "npc_cooldown_hours": 3,
    },
    "raid": {
        # farm safe targets for resources (travbot/raid.py): inactive players, empty oases and
        # the admin farm accounts once scouting shows them undefended; never active players
        "enabled": True,
        "radius": 12,                 # tiles from the raiding village
        "unit_target": 30,            # raiders each village keeps (on top of the defenders)
        "budget_share": 0.15,         # share of each resource a training order may use
        "max_out": 3,                 # raids/scouting missions under way per village
        "first_wave": 10,
        "min_wave": 5,
        "max_wave": 60,
        "cooldown_hours": 6,          # before the same target again (longer after a poor haul)
        "inactive_days": 3,           # population unchanged this long = inactive
        "block_days": 3,              # after losses or a defended scouting result
        "active_players": False,
        "farm_accounts": ["Farm", "Farm1", "Farm2", "Farm3", "Farm4", "Farm5"],
        # game/system accounts only: no player gets a no-raid list (Brandon 2026-11-24: on a public server that
        # would be cheating)
        "exclude": list(SYSTEM_ACCOUNTS),
        "scout_count": 2,
        "rescout_hours": 24,          # farms are scouted again, oases' animals re-checked, this often
    },
    "champion": {
        # the champion (travbot/champion.py): stat points, quests, best gear, shop, Auction House
        "enabled": True,
        "role": "economy",            # attack / defence / economy: which stats count most
        "every_minutes": 30,
        "quests": True,
        "quest_min_health": 40,       # no quest below this health
        "quest_health_margin": 10,    # the quest's worst health loss must leave this much
        "expedition_min_health": 80,  # 6-8 h expeditions only from this health
        "shop": True,
        "shop_min_gold": 300,         # village gold kept when buying Common gear
        "sell_spare": True,
        "sell_max_rarity": 3,         # spare Common/Uncommon/Rare go to the merchant; Epic+ are kept
        "auction": True,
        "min_gain": 2.0,              # bid only on a real upgrade (weighted stat points)
        "gold_per_point": 30,         # most gold a weighted stat point is worth (merchant Rare ~150-300); bids are
                                      # always the start price of a lot nobody has bid on (never bid up players)
        "max_capital_share": 0.25,    # a bid never above this share of the capital's gold
        "max_open_bids": 2,
        # three champions with jobs (travbot/champions.py): war / steward / guardian
        "strategy": True,
        "oasis_radius": 6,            # the war champion clears oases with animals this close to the army village
    },
    "share": {
        # rich villages ship surplus resources to young ones through the Marketplace
        "enabled": True,
        # a village producing less than this share of the richest one counts as young
        "young_ratio": 0.4,
        # the donor never goes below this share of its storage in any resource
        "donor_keep_share": 0.3,
        # fill the young village's storage up to this share
        "fill_to": 0.85,
        # don't bother with smaller shipments
        "min_shipment": 1000,
        # also ship to young villages of the allied bots (same alliance)
        "allies": True,
        # gifts to young villages of human alliance members (humans.py): nearest bot only, once a day per member
        "humans": True,
        "human_gift_max": 4000,       # one gift a day to a member in the focus (humans.focus), in all, at most
        "human_min_gift": 300,
        # starter supplies (humans.starter_gifts, Brandon 2026-12-15): a new player who is playing and still under
        # beginner's protection gets this much once a day from the nearest bot of the alliance (its own human
        # members, and players in no alliance who started in its half of the map)
        "starter": True,
        "starter_each": 1000,         # wood, clay and iron, each
        "starter_crop": 500,
        "starter_every_h": 24,
        # for shipments to allies the donor keeps at least this share of its storage
        "ally_keep_share": 0.3,
    },
    # --- plan 2026-11-13-smarter-bots ---------------------------------------------------------------
    "army": {
        # the attack army in the army village (travbot/army.py); size grows with the world's phase
        # (growth x1, relics x2, wonder x3); rams for walls, catapults from the relics phase (Etruscans only)
        "enabled": True,
        "unit_target": 600,
        "budget_share": 0.3,
        "cavalry_share": 0.45,
        "ram_share": 0.06,
        "catapult_share": 0.08,
        "scouts": 10,
    },
    "culture": {
        # Town Hall celebrations for culture points (more villages); the village keeps keep_share of storage
        "celebrations": True,
        "keep_share": 0.3,
    },
    "counter": {
        # the hostile list and the counter-strike (fair play: see travbot/army.py). The advisor cannot change these.
        # 2026-12-11 (Brandon: "a little more aggressive"): hostile 3 -> 5 days, radius 25 -> 30, size_factor
        # 1.5 -> 2, min_share 0.5 -> 0.75, per_target_per_day 1 -> 2. The margin stays: it is what keeps the army alive.
        "enabled": True,
        "hostile_days": 5,
        "radius": 30,
        "margin": 1.5,
        "size_factor": 2.0,
        "min_share": 0.75,
        "per_target_per_day": 2,
        "per_bot_per_day": 3,
        # a player who attacks again (intel.Hostiles.level, 1-3): this many more strikes a day per level (on the
        # player and per bot), the whole army instead of min_share, scouting parties three times as big per
        # level, and every village of theirs the bot knows is a target, not only those they attacked from
        "repeat_strikes_step": 1,
        "repeat_min_share": 1.0,
        "repeat_other_villages": True,
        "min_target_pop": 100,
        # Brandon 2026-12-13: more aggressive towards human players from here on, but a player whose villages
        # together are below this population is left alone (new and small players are who the game needs)
        "min_player_pop": 500,
        "scout_max_age_h": 6,
        "scouts_per_run": 3,
        # scouting by the numbers (2026-12-17, travbot/combat.py scout_party): a party is sized to the scouts
        # the village showed so that at most scout_max_loss of it dies; a village never scouted gets scout_first,
        # one that showed no scouts scout_min; after a party died the next is scout_grow times the biggest lost.
        # The bot with the alliance's biggest army keeps scout_corps scouts for it (the others keep army.scouts).
        # A village whose last good report shows more defence than all the alliance's bots could strike is not
        # scouted again for a day (Avenger's capital: 558 scouts lost in 51 parties, 13-17 Dec).
        "scout_max_loss": 0.2,
        "scout_first": 100,
        "scout_min": 10,
        "scout_grow": 4,
        "scout_corps": 200,
    },
    "requests": {
        # members' letters become actions (travbot/letters.py)
        "enabled": True,
        "per_member_per_day": 3,
        "gift_hours": 1.5,
        "troop_share": 0.4,
        "attack_share": 0.5,
    },
    "wonder": {
        # resources and troops for members' Wonder and relic villages (travbot/wonder.py)
        "enabled": True,
        "keep_share": 0.35,
        "min_shipment": 2000,
        "radius": 40,
        "troop_share": 0.25,
        "relic_share": 0.15,
        "troop_every_hours": 12,
    },
    "roles": {"enabled": True},
}

RESOURCES = ("wood", "clay", "iron", "crop")


MIN_MAX_VILLAGES = 12
FIXED = "fixed rules"   # the plan source shown when no hand-written plan file is in force


def _num(raw, key, lo, hi, cast=float):
    v = raw.get(key) if isinstance(raw, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        return None
    return cast(v)


def validate(raw):
    """Merge a raw plan over the default, keeping only well-formed values."""
    plan = json.loads(json.dumps(DEFAULT_PLAN))  # deep copy
    if not isinstance(raw, dict):
        return plan

    weights = raw.get("resource_weights")
    if isinstance(weights, dict):
        for k in RESOURCES:
            v = _num(weights, k, 0, 10)
            if v is not None:
                plan["resource_weights"][k] = v

    for key, lo, hi, cast in (("field_max_level", 1, 25, int), ("min_net_crop", 0, 1000, int),
                              ("storage_buffer_hours", 0.5, 48, float), ("save_up_hours", 0, 24, float)):
        v = _num(raw, key, lo, hi, cast)
        if v is not None:
            plan[key] = v

    targets = raw.get("building_targets")
    if isinstance(targets, list):
        from .names import canon  # the advisor answers with the game's current names
        clean = [{"name": canon(t["name"]), "level": min(int(t["level"]), MAX_LEVEL.get(canon(t["name"]), 20))}
                 for t in targets
                 if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip()
                 and isinstance(t.get("level"), int) and not isinstance(t.get("level"), bool)
                 and 1 <= t["level"] <= 20]
        if clean:
            plan["building_targets"] = clean[:40]

    defense = raw.get("defense")
    if isinstance(defense, dict):
        for key in ("reinforce", "reinforce_humans"):
            if isinstance(defense.get(key), bool):
                plan["defense"][key] = defense[key]
        for key, lo, hi, cast in (("unit_target", 0, 1000, int), ("budget_share", 0, 0.9, float),
                                  ("emergency_share", 0, 1, float), ("reinforce_keep", 0, 1000, int),
                                  ("reinforce_share", 0, 1, float), ("reinforce_radius", 25, 50, int),
                                  ("ranged_target", 0, 1000, int), ("recall_quiet_hours", 0, 72, float)):
            v = _num(defense, key, lo, hi, cast)
            if v is not None:
                plan["defense"][key] = v

    expansion = raw.get("expansion")
    if isinstance(expansion, dict):
        if isinstance(expansion.get("enabled"), bool):
            plan["expansion"]["enabled"] = expansion["enabled"]
        for key, lo, hi in (("max_villages", 1, 20), ("search_radius", 2, 15), ("min_crop_fields", 1, 15),
                             ("ally_buffer", 0, 10)):
            v = _num(expansion, key, lo, hi, int)
            if v is not None:
                plan["expansion"][key] = v
    # at least MIN_MAX_VILLAGES whatever the advisor says (2026-12-13): seven of ten bots were held to 4-5
    # villages while culture points and income allowed more
    plan["expansion"]["max_villages"] = max(plan["expansion"]["max_villages"], MIN_MAX_VILLAGES)

    gold = raw.get("gold")
    if isinstance(gold, dict):
        for key in ("finish_now", "production_bonus", "npc"):
            if isinstance(gold.get(key), bool):
                plan["gold"][key] = gold[key]
        for key, lo, hi, cast in (("max_finish_price", 10, 1000, int), ("min_minutes_per_gold", 0, 60, float),
                                  ("reserve", 0, 2000, int),
                                  ("capital_reserve", 0, 100000, int), ("max_per_tick", 0, 10, int),
                                  ("bonus_renew_hours", 0.5, 48, float), ("npc_min_wait_minutes", 10, 1440, float),
                                  ("npc_cooldown_hours", 0.5, 48, float)):
            v = _num(gold, key, lo, hi, cast)
            if v is not None:
                plan["gold"][key] = v

    raid = raw.get("raid")
    if isinstance(raid, dict):
        for key in ("enabled", "active_players"):
            if isinstance(raid.get(key), bool):
                plan["raid"][key] = raid[key]
        for key, lo, hi, cast in (("radius", 1, 30, int), ("unit_target", 0, 500, int), ("budget_share", 0, 1, float),
                                  ("max_out", 0, 20, int), ("first_wave", 1, 500, int), ("min_wave", 1, 500, int),
                                  ("max_wave", 1, 1000, int), ("cooldown_hours", 0, 168, float),
                                  ("inactive_days", 1, 30, float), ("block_days", 0, 60, float),
                                  ("scout_count", 1, 20, int), ("rescout_hours", 1, 240, float)):
            v = _num(raid, key, lo, hi, cast)
            if v is not None:
                plan["raid"][key] = v
        if isinstance(raid.get("farm_accounts"), list) and all(isinstance(n, str) for n in raid["farm_accounts"]):
            plan["raid"]["farm_accounts"] = raid["farm_accounts"][:50]
        # "exclude" is not taken from the plan file: only the system accounts are never raided (no player list)

    champ = raw.get("champion")
    if isinstance(champ, dict):
        for key in ("enabled", "quests", "shop", "sell_spare", "auction", "strategy"):
            if isinstance(champ.get(key), bool):
                plan["champion"][key] = champ[key]
        if champ.get("role") in ("attack", "defence", "economy"):
            plan["champion"]["role"] = champ["role"]
        for key, lo, hi, cast in (("every_minutes", 5, 1440, int), ("quest_min_health", 0, 100, float),
                                  ("quest_health_margin", 0, 100, float), ("expedition_min_health", 0, 100, float),
                                  ("shop_min_gold", 0, 100000, int), ("sell_max_rarity", 0, 5, int),
                                  ("min_gain", 0, 100, float), ("gold_per_point", 0, 1000, float),
                                  ("max_capital_share", 0, 1, float), ("max_open_bids", 0, 10, int),
                                  ("oasis_radius", 0, 15, int)):
            v = _num(champ, key, lo, hi, cast)
            if v is not None:
                plan["champion"][key] = v

    share = raw.get("share")
    if isinstance(share, dict):
        for key in ("enabled", "allies", "humans", "starter"):
            if isinstance(share.get(key), bool):
                plan["share"][key] = share[key]
        for key, lo, hi, cast in (("young_ratio", 0, 1, float), ("donor_keep_share", 0, 0.95, float),
                                  ("fill_to", 0.1, 1, float), ("min_shipment", 0, 100000, int),
                                  ("ally_keep_share", 0, 0.95, float), ("human_gift_max", 0, 20000, int),
                                  ("human_min_gift", 0, 100000, int),
                                  ("starter_each", 0, 2000, int), ("starter_crop", 0, 2000, int),
                                  ("starter_every_h", 6, 168, float)):
            v = _num(share, key, lo, hi, cast)
            if v is not None:
                plan["share"][key] = v
    _section(raw, plan, "army", ("enabled",), (("unit_target", 0, 3000, int), ("budget_share", 0, 0.9, float),
                                                ("cavalry_share", 0, 1, float), ("ram_share", 0, 0.3, float),
                                                ("catapult_share", 0, 0.3, float), ("scouts", 0, 100, int)))
    _section(raw, plan, "culture", ("celebrations",), (("keep_share", 0, 0.9, float),))
    _section(raw, plan, "requests", ("enabled",), (("per_member_per_day", 0, 10, int), ("gift_hours", 0, 4, float),
                                                   ("troop_share", 0, 0.8, float), ("attack_share", 0, 0.8, float)))
    _section(raw, plan, "wonder", ("enabled",), (("keep_share", 0.1, 0.9, float), ("min_shipment", 0, 100000, int),
                                                 ("radius", 5, 80, int), ("troop_share", 0, 0.8, float),
                                                 ("relic_share", 0, 0.5, float), ("troop_every_hours", 1, 72, float)))
    _section(raw, plan, "roles", ("enabled",), ())
    # "counter" (the fair-play limits of the counter-strike) is not taken from plan files: only the code sets it
    return plan


def _section(raw, plan, name, bools, nums):
    sec = raw.get(name) if isinstance(raw, dict) else None
    if not isinstance(sec, dict):
        return
    for key in bools:
        if isinstance(sec.get(key), bool):
            plan[name][key] = sec[key]
    for key, lo, hi, cast in nums:
        v = _num(sec, key, lo, hi, cast)
        if v is not None:
            plan[name][key] = v


def load(path, max_age_hours):
    """Return (plan, source): the fixed rules, or a hand-written plan file over them.
    `max_age_hours` applies to a file that is neither the model's nor marked "manual" (a test plan)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return validate({}), FIXED
    except (OSError, ValueError) as e:
        log.warning("plan file unreadable, using the fixed rules: %s", e)
        return validate({}), FIXED + " (plan file unreadable)"

    source = str(raw.get("source", "")) if isinstance(raw, dict) else ""
    if source.startswith("llm"):
        return validate({}), FIXED   # the model no longer sets the numbers (2026-12-13); its old file is ignored
    created = raw.get("created") if isinstance(raw, dict) else None
    if not isinstance(created, (int, float)):
        return validate({}), FIXED + " (plan file has no 'created' time)"
    age_h = (time.time() - created) / 3600
    # a hand-written plan ("source": "manual...") stays in force until it is removed
    if age_h > max_age_hours and not source.startswith("manual"):
        return validate({}), FIXED + f" (plan file is {age_h:.1f}h old)"
    return validate(raw), f"file ({raw.get('source', 'unknown')}, {age_h:.1f}h old)"
