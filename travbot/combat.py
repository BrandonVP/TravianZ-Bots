"""Rough battle estimates from the game's unit stats (travbot/unitstats.py), for deciding whether a strike is
worth it. Deliberately conservative: the game's real formula (wall fortification, upgrades, champion, morale)
is not copied; callers ask for a clear margin instead.
"""
from .unitstats import STATS, CAVALRY

SCOUTS = {1: 4, 2: 14, 3: 23}   # unit ids
SIEGE = (7, 8)          # tribe slots: ram, catapult
WALL_FACTOR = 1.025     # defence bonus per wall level (classic values are 1.020-1.030)
BASE_DEFENCE = 10       # an empty village still defends a little

# --- scouting (2026-12-17) --------------------------------------------------------------------------------
# The game's scouting fight (GameEngine/Battle.php): every attacking scout scores 35, every defending scout 20
# (more with Smithy / Armoury upgrades), the defence is multiplied by the wall; only scouts defend. When the
# defence is the bigger, every attacking scout dies; otherwise (defence / attack) ** 1.5 of them die, and
# defending scouts never die. So a big party loses FEWER scouts than a small one, not just a smaller share:
# against 116 scouts behind a level 16 wall, 200 lose 74 and 500 lose 47; 40 lose all 40. Until 17 Dec the
# bots sent 3, 9 or 27 and lost 611 scouts in four days, 558 of them at one village.
SCOUT_UNITS = frozenset([4, 14, 23, 44, 52, 64, 74, 82])   # every tribe's scout (Battle.php's list)
SCOUT_ATTACK = 35         # per attacking scout, no upgrades counted (the bots do not upgrade theirs)
SCOUT_DEFENCE = 20        # per defending scout ...
SCOUT_DEF_UPGRADE = 1.35  # ... with the Armoury upgrades a careful player has (Avenger's level 9: 1.34)
SCOUT_WALL_GUESS = 1.81   # the wall is not in the report: assume a level 20 City Wall (1.03 ** 20)


def scout_defence(def_troops):
    """The scouting defence a village showed (its report's troops, {uid: n}), on the careful side."""
    s = sum(n for u, n in (def_troops or {}).items() if int(u) in SCOUT_UNITS and n > 0)
    return s * SCOUT_DEFENCE * SCOUT_DEF_UPGRADE * SCOUT_WALL_GUESS + BASE_DEFENCE if s else 0


def scout_party(defence, max_loss):
    """Scouts to send against a scouting `defence` so that at most `max_loss` of them die."""
    if defence <= 0:
        return 0
    return int(-(-defence / (max_loss ** (2 / 3)) // SCOUT_ATTACK))   # loss = (d / a) ** 1.5 <= max_loss


def scout_losses(n, defence, per_scout=SCOUT_ATTACK):
    """Scouts that die when `n` scouts meet a scouting `defence` (the game's rule; defending scouts never die).
    A village with no scouts of its own does not even notice them."""
    a = n * per_scout
    if n <= 0 or defence <= 0:
        return 0
    if defence >= a:
        return n
    return int(round(n * (defence / a) ** 1.5))


def unit_id(tribe, slot):
    return (tribe - 1) * 10 + slot


def slot_of(uid):
    return (uid - 1) % 10 + 1


def offence_units(tribe):
    """The tribe's attacking units (not scouts, siege, chiefs or settlers, and not the first unit, which the bots
    keep as their basic defender - for Teutons the Clubman), best attack per resource first."""
    out = []
    for slot in range(2, 7):
        u = unit_id(tribe, slot)
        s = STATS.get(u)
        if not s or s["atk"] <= 0 or u == SCOUTS.get(tribe):
            continue
        if s["atk"] < max(s["di"], s["dc"]):
            continue  # a defensive unit
        cost = s["wood"] + s["clay"] + s["iron"] + s["crop"]
        out.append((s["atk"] / cost, u))
    return [u for _, u in sorted(out, reverse=True)]


def defender_choices(tribe):
    """([units against infantry], [units against cavalry]) of a tribe, the most defence per resource first
    (2026-12-13). The bots trained only the first unit; a Clubman defends 21 / 17 for 260 resources, a Spearman
    36 / 65 for 350, and a Roman village of Hastati alone gives away the infantry side that a Triarius covers
    at half the price. Scouts, siege, chiefs and settlers are left out."""
    inf, cav = [], []
    for slot in range(1, 7):
        u = unit_id(tribe, slot)
        s = STATS.get(u)
        if not s or u == SCOUTS.get(tribe):
            continue
        cost = s["wood"] + s["clay"] + s["iron"] + s["crop"]
        if cost <= 0:
            continue
        inf.append((s["di"] / cost, u))
        cav.append((s["dc"] / cost, u))
    return [u for _, u in sorted(inf, reverse=True)], [u for _, u in sorted(cav, reverse=True)]


def defence_units(tribe):
    """The units a village keeps and sends as defenders: the two best against infantry and the two best against
    cavalry that are not attack units. Romans: Hastatus, Triarius; Teutons: Clubman, Spearman, Paladin; Gauls:
    Phalanx, Mounted Druid, Noble Cavalry."""
    inf, cav = defender_choices(tribe)
    attack = set(offence_units(tribe))
    return sorted(u for u in set(inf[:2] + cav[:2]) if u not in attack)


def defender_pair(tribe, offered):
    """(unit against infantry, unit against cavalry) a village trains: the best of each kind among `offered`
    (the units its Barracks and Stable can train now). Either is None when nothing is offered."""
    inf, cav = defender_choices(tribe)
    return (next((u for u in inf if u in offered), None), next((u for u in cav if u in offered), None))


def attack_power(troops):
    """(infantry attack, cavalry attack) of {uid: n}."""
    inf = cav = 0
    for u, n in troops.items():
        s = STATS.get(int(u))
        if not s or n <= 0:
            continue
        if int(u) in CAVALRY:
            cav += s["atk"] * n
        else:
            inf += s["atk"] * n
    return inf, cav


def defence_power(troops, inf_share=0.5, wall=0):
    """Defence of {uid: n} against an attack that is `inf_share` infantry."""
    d = 0.0
    for u, n in troops.items():
        s = STATS.get(int(u))
        if s and n > 0:
            d += n * (s["di"] * inf_share + s["dc"] * (1 - inf_share))
    return d * (WALL_FACTOR ** max(0, wall or 0)) + BASE_DEFENCE


def expected_defenders(scouted, force):
    """The troops a strike on a player's village must expect: what the scouts saw there, and the army that
    player last sent at us, whichever is more per kind (2026-12-13). Scouts that arrive while the army is out
    raiding see an empty village; the strike then lands after the army is home. Three bots lost 1,550 attack
    troops that way in one evening. Siege, chiefs and settlers of the army are left out.
    Callers pass `force` only for a village the player attacked FROM (army_force()): until 17 Dec it was added
    to every village of theirs, so Phoenixmod's one army made all five of his villages 'too strong', three of
    them empty, and the bots scouted them every day and never struck."""
    out = {int(u): n for u, n in (scouted or {}).items() if n > 0}
    for u, n in (force or {}).items():
        u = int(u)
        if u <= 100 and slot_of(u) >= 7:
            continue
        if n > out.get(u, 0):
            out[u] = n
    return out


def army_force(player, wref):
    """The army a hostile player last sent at us (hostiles.json "force"), if it stands in village `wref`: one the
    player attacked from (their record's "villages"), where it goes home to. None for their other villages."""
    if not player or not player.get("force"):
        return None
    home = player["from"] if "from" in player else player.get("villages")
    return player["force"] if str(wref) in (home or {}) else None


def battle(att, dfn, wall=0, extra=0.0):
    """Estimate of attackers `att` against defenders `dfn` ({uid: n} each), plus `extra` defence points of help
    whose units are not known (travbot/ops.py, help_seen)."""
    inf, cav = attack_power(att)
    a = inf + cav
    if a <= 0:
        return {"attack": 0, "defence": defence_power(dfn, 0.5, wall) + extra, "win": False, "att_loss": 1.0,
                "def_loss": 0.0}
    d = defence_power(dfn, inf / a, wall) + extra
    win = a > d
    return {"attack": a, "defence": d, "win": win,
            "att_loss": min(1.0, (d / a) ** 1.5) if win else 1.0,
            "def_loss": 1.0 if win else min(1.0, (a / d) ** 1.5)}


def size_force(available, needed_attack):
    """The smallest share of `available` ({uid: n}, attack units) whose attack reaches `needed_attack`, keeping the
    mix; returns {uid: n} or None when everything together is not enough."""
    inf, cav = attack_power(available)
    total = inf + cav
    if total <= 0 or total < needed_attack:
        return None
    share = min(1.0, needed_attack / total)
    out = {u: max(1, int(round(n * share + 0.4999))) for u, n in available.items() if n > 0}
    return {u: min(n, available[u]) for u, n in out.items()}


def upkeep(troops):
    return sum(STATS.get(int(u), {}).get("pop", 1) * n for u, n in troops.items())
