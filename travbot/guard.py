"""Stand or step aside: every defence is decided by the numbers (strategy reset 2026-12-13, step 1).

Until now a village under attack trained a few defenders and waited, the alliance's bots sent theirs in whatever
the odds, and the attack troops stood at home and died as defenders. On 13 Dec Phoenixmod raided AIBot twice
with about four times its defence: AIBot lost some 920 troops and 295,000 resources, and 650 reinforcements
died with them, for 340 of his.

Now, for every bot village with an attack on the way:
- the attack is estimated: the army that player last sent at the alliance (hostiles.json, from the defence
  reports), or, when nothing is known yet, a guess from the player's population;
- the defence is what stands in the village plus what the alliance's bots in range would send;
- with STAND_MARGIN in hand the village STANDS and the reinforcements come (as before);
- otherwise it STEPS ASIDE: nobody reinforces, and shortly before the attack lands the village turns its stock
  into troops (training cannot be looted) and sends every soldier on a raid to a safe target far enough that
  they are back after the last wave.
The estimate is the same for every bot (same alliance feed, same hostile list, the allies' status files), so the
village and its helpers come to the same answer.
"""
import math

from . import combat, units
from .unitstats import STATS

STAND_MARGIN = 1.25           # defence must be this much above the estimated attack to stand
UNKNOWN_ATTACK_PER_POP = 40   # attack assumed per head of population when a player's army has never been seen
DODGE_LEAD_S = 600            # step aside this long before the first wave lands
WAVE_GAP_S = 1800             # waves landing within this of the first are one assault
RETURN_SLACK_S = 90           # be back this long after the last wave
MAX_TRIP_S = 3 * 3600         # one way; no dodge target further than this
HELP_KEEP = 30                # defenders a helping village keeps at home in the estimate
HELP_SHARE = 0.5              # share of the rest it sends
WALLS = ("City Wall", "Earth Wall", "Palisade")
CROP_RESERVE = 500            # net crop per hour a village keeps when it turns its stock into troops

_BY_NAME = {}
for _t, _names in units._NAMES.items():
    for _i, _n in enumerate(_names):
        _BY_NAME[(_t, _n)] = (_t - 1) * 10 + _i + 1
_EXTRA_BY_NAME = {n: u for u, n in units._EXTRA.items()}


def troops_by_id(tribe, named):
    """{unit id: n} from a status file's {unit name: n} (names repeat across tribes: the tribe decides)."""
    out = {}
    for name, n in (named or {}).items():
        u = _BY_NAME.get((tribe, name)) or _EXTRA_BY_NAME.get(name)
        if u and n > 0:
            out[u] = out.get(u, 0) + n
    return out


def wall_level(buildings):
    return max((b.get("level", 0) for b in (buildings or {}).values() if b and b.get("name") in WALLS), default=0)


def assault(feed, wref, now):
    """The attacks on village `wref` in the alliance feed that belong to the next assault:
    {"first": arrival, "last": arrival of its last wave, "attackers": {uid: name}} or None."""
    waves = sorted((a for a in (feed or {}).get("incoming", []) if a.get("to") == wref and a.get("arrives", 0) > now),
                   key=lambda a: a["arrives"])
    if not waves:
        return None
    first = waves[0]["arrives"]
    waves = [a for a in waves if a["arrives"] - first <= WAVE_GAP_S]
    return {"first": first, "last": waves[-1]["arrives"],
            "attackers": {a["from_owner"]: a.get("from_name") for a in waves}}


def estimate(attackers, forces, player_pop):
    """(attack points, infantry share, known) of an assault. `forces`: uid -> {unit: n} last seen from that
    player; `player_pop`: name -> population, for players whose army has never been seen."""
    inf = cav = 0.0
    known = True
    for uid, name in attackers.items():
        force = forces.get(uid)
        if force:
            i, c = combat.attack_power({int(u): n for u, n in force.items()})
            inf, cav = inf + i, cav + c
        else:
            known = False
            guess = UNKNOWN_ATTACK_PER_POP * (player_pop.get(name) or 0)
            inf, cav = inf + guess / 2, cav + guess / 2
    total = inf + cav
    return total, (inf / total if total else 0.5), known


def helpers(posts, target, radius, basic_of):
    """What the alliance's bots in range would send to `target`: {unit id: n}. `posts`: every bot village of
    the alliance ({"wref", "tribe", "coords", "troops", "attacked"}); `basic_of(tribe)`: its defender."""
    out = {}
    tx, ty = target["coords"]
    for p in posts:
        if p["wref"] == target["wref"] or p.get("attacked") or not p.get("coords"):
            continue
        if math.hypot(p["coords"][0] - tx, p["coords"][1] - ty) > radius:
            continue
        us = basic_of(p["tribe"])
        for u in (us if isinstance(us, (list, tuple)) else [us]):   # the tribe's defence units
            n = int(max(0, p["troops"].get(u, 0) - HELP_KEEP) * HELP_SHARE)
            if n > 0:
                out[u] = out.get(u, 0) + n
    return out


def decide(target, posts, attack, inf_share, radius, basic_of):
    """{"stance": "stand" | "aside", "attack", "defence"} for an attacked bot village."""
    wall = target.get("wall", 0)
    defence = combat.defence_power(target["troops"], inf_share, wall) \
        + combat.defence_power(helpers(posts, target, radius, basic_of), inf_share, wall) - combat.BASE_DEFENCE
    stand = attack <= 0 or defence >= STAND_MARGIN * attack
    return {"stance": "stand" if stand else "aside", "attack": int(attack), "defence": int(defence)}


def marching(tribe, troops):
    """Rally Point slots of the own troops that leave when a village steps aside: everything of the own tribe
    except chiefs and settlers ({slot: n})."""
    out = {}
    for u, n in troops.items():
        u = int(u)
        if n > 0 and (u - 1) // 10 == tribe - 1 and combat.slot_of(u) <= 8:
            out[combat.slot_of(u)] = n
    return out


def best_defender(tribe, offered):
    """The unit to turn the stock into: best defence per resource among the tribe's foot units the Barracks
    page offers (`offered`: {uid: {"cost", "max"}}); None when nothing can be trained."""
    best = None
    for u, info in offered.items():
        s = STATS.get(int(u))
        if not s or not info.get("cost") or info.get("max", 0) < 1 or (int(u) - 1) // 10 != tribe - 1:
            continue
        if combat.slot_of(int(u)) > 3 or int(u) == combat.SCOUTS.get(tribe):
            continue
        cost = sum(info["cost"].get(k, 0) for k in ("wood", "clay", "iron", "crop"))
        score = (s["di"] + s["dc"]) / max(cost, 1)
        if best is None or score > best[0]:
            best = (score, int(u))
    return best[1] if best else None


def trip_ok(travel, now, last_wave):
    """True when a raid with this one-way travel time is back after the last wave has landed."""
    return travel is not None and travel <= MAX_TRIP_S and now + 2 * travel >= last_wave + RETURN_SLACK_S
