"""The local AI model's job since 2026-12-13 (strategy reset, step 6): objectives and a daily review.

Until then the model wrote a plan per bot every hour: about 35 numbers and a building list. It made no
decisions, and its numbers were timid (keep 75-93 % of storage, armies of 300-1,500, four or five villages).
The numbers are fixed rules now (plan.DEFAULT_PLAN). The model gets two jobs a language model is good at:

Objectives (objectives.json, every OBJ_EVERY_S per alliance)
    The alliance's main enemy: one human player from a short list the rules make, or nobody. On the list: the
    human players of other alliances whose villages together have at least `counter.min_player_pop`
    population (Brandon 2026-12-13: the small ones are left alone). Never a bot, never a member of the own
    alliance. The answer is checked against the list; anything else counts as no answer.
    What it changes: the alliance's bots treat the main enemy as a player who has attacked more than once
    (travbot/army.py): they scout all his villages, strike when the battle calculator says the strike wins,
    and gather for a joint strike when one bot is not enough (travbot/ops.py). The rules still decide every
    single fight.
    Without the model (PC busy, server down, a bad answer): the last choice stays for a day if that player is
    still on the list; otherwise the player on the list who attacked the alliance most, or nobody.

Daily review (review.json and reviews.jsonl, once per world day)
    The model reads the scoreboard, its gaps, the change since the day before, the objectives, the joint
    strikes and the bots' army logs, and writes for Brandon what went wrong and what to look at. It changes
    nothing in the game. On the status page at /scoreboard.

Whichever bot comes by first does the work; the others skip (module lock). Every failure only means "not this
time": nothing in the bots depends on the model answering.
"""
import json
import logging
import threading
import time

from . import scoreboard
from .ops import Ops

log = logging.getLogger(__name__)

OBJ_EVERY_S = 6 * 3600        # a new choice of main enemy this often
OBJ_KEEP_S = 24 * 3600        # an objective older than this is no longer followed
RETRY_S = 30 * 60             # after the model did not answer
MAX_CANDIDATES = 6
ENEMY_NONE = "none"

_lock = threading.Lock()
_tried = {}                   # what -> time of the last attempt (in memory: a restart may try again at once)


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(path)


def wref_xy(wref, world_max=200):
    """(x, y) of a map tile id: the reverse of client.tile_id."""
    row, col = divmod(int(wref) - 1, world_max * 2 + 1)
    return col - world_max, world_max - row


# --- objectives ----------------------------------------------------------------------------------------------

def alliance_of(board, bot):
    """The alliance (as the rankings name it) of a bot on the board, or None."""
    for r in board.get("rows", []):
        if r.get("bot") and r["name"] == bot:
            return r.get("alliance") or None
    return None


def candidates(board, alliance, floor, attacks=None):
    """The players this alliance may name its main enemy, the most dangerous first. `attacks`: {name: number
    of attacks on this alliance lately} (intel.Hostiles.active)."""
    attacks = attacks or {}
    out = []
    for r in board.get("rows", []):
        if r.get("bot") or (r.get("pop") or 0) < floor or r.get("alliance") == alliance:
            continue
        out.append({"name": r["name"], "uid": r["uid"], "alliance": r.get("alliance") or "",
                    "villages": r.get("villages") or 0, "pop": r.get("pop") or 0,
                    "attack_points": r.get("attack_points") or 0, "defence_points": r.get("defence_points") or 0,
                    "army_seen": (r.get("seen") or {}).get("troops"),
                    "attack_seen": (r.get("seen") or {}).get("attack"),
                    "attacks_on_us": attacks.get(r["name"], 0)})
    out.sort(key=lambda c: (-c["attacks_on_us"], -(c["attack_seen"] or 0), -c["pop"], c["name"]))
    return out[:MAX_CANDIDATES]


def fallback(cands, old, now):
    """The choice without the model: the last one while it is fresh and still on the list, else the player on
    the list who attacked the alliance most, else nobody. Returns (name or None, reason)."""
    names = {c["name"] for c in cands}
    if old and old.get("main_enemy") in names and now - old.get("chosen", old.get("time", 0)) < OBJ_KEEP_S:
        return old["main_enemy"], old.get("reason") or "kept from the last choice"
    worst = max(cands, key=lambda c: c["attacks_on_us"], default=None)
    if worst and worst["attacks_on_us"]:
        return worst["name"], f"attacked the alliance {worst['attacks_on_us']} times lately (chosen by rule)"
    return None, "nobody on the list has attacked the alliance (chosen by rule)"


def _alliance_bots(board, alliance):
    return [r for r in board.get("rows", []) if r.get("bot") and r.get("alliance") == alliance]


def objective_prompt(alliance, board, cands, ops_lines):
    """(messages, schema) for the main enemy question."""
    names = [c["name"] for c in cands] + [ENEMY_NONE]
    schema = {"type": "object",
              "properties": {"main_enemy": {"type": "string", "enum": names}, "reason": {"type": "string"}},
              "required": ["main_enemy", "reason"]}
    mine = _alliance_bots(board, alliance)
    system = (
        "You choose the main enemy for an alliance of computer-played accounts in Empires of Rome, a Roman-era "
        "browser strategy game. The alliance that finishes a Wonder at level 100 wins the world; the relics "
        f"appear on day 30 and the Wonder plans on day 50. Today is day {board.get('day') or '?'}.\n"
        "You only choose. Fixed rules do the fighting: they scout every village of the main enemy, strike when "
        "the battle calculator says the strike wins, and gather all the alliance's armies for one joint strike "
        "when a single army is not enough. Nothing is sent into a fight it would lose.\n"
        f"Choose one name from the list, or \"{ENEMY_NONE}\". Choose the player whose defeat helps this alliance "
        "most and whom its armies can hurt: a player who attacks the alliance comes first; after that the "
        "strongest player of a rival alliance. A player far ahead of every army the alliance has is a bad "
        f"choice for now. Choose \"{ENEMY_NONE}\" only when no player on the list is worth fighting.\n"
        "Reading the numbers: \"attack\" and \"defence\" of the alliance's accounts are the strength of their "
        "troops. \"Army seen\" is the army a player last sent at the alliance; it also defends his villages. "
        "\"Attack points\" and \"defence points\" are ranking points for troops killed so far: they show how "
        "much a player has fought, not how strong he is.\n"
        "Give the reason in one or two plain sentences, using only the numbers given.")
    lines = [f"Alliance: {alliance}. Its computer-played accounts:"]
    lines += [f"- {r['name']}: {r['villages']} villages, population {r['pop']}, {r.get('troops', 0)} troops, "
              f"attack {r.get('attack', 0)}, defence {r.get('defence', 0)}" for r in mine]
    lines.append("Players who may be chosen:")
    for c in cands:
        seen = (f"army seen: {c['army_seen']} troops with {c['attack_seen']} attack" if c["army_seen"]
                else "army never seen")
        lines.append(f"- {c['name']} (alliance {c['alliance'] or 'none'}): {c['villages']} villages, population "
                     f"{c['pop']}, attack points {c['attack_points']}, defence points {c['defence_points']}, "
                     f"{seen}, attacks on this alliance lately: {c['attacks_on_us']}")
    if ops_lines:
        lines.append("Joint strikes: " + "; ".join(ops_lines))
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(lines)}], schema


def choose(cands, answer, old, now):
    """The objective from the model's answer (None = no answer). The name must be on the list."""
    names = {c["name"]: c for c in cands}
    by = "rule"
    if isinstance(answer, dict) and (answer.get("main_enemy") in names or answer.get("main_enemy") == ENEMY_NONE):
        name = None if answer["main_enemy"] == ENEMY_NONE else answer["main_enemy"]
        reason, by = str(answer.get("reason") or "").strip()[:400], "model"
    else:
        name, reason = fallback(cands, old, now)
    c = names.get(name)
    chosen = old.get("chosen", now) if old and old.get("main_enemy") == name else now
    return {"main_enemy": name, "uid": c["uid"] if c else None, "reason": reason, "by": by,
            "time": int(now), "chosen": int(chosen), "candidates": [x["name"] for x in cands]}


def main_enemy(root, bot, now=None):
    """The main enemy of this bot's alliance: {"name", "uid", "villages": {wref: [x, y]}}, or None."""
    now = now or time.time()
    for obj in _read(root / "objectives.json", {}).get("alliances", {}).values():
        if bot in obj.get("bots", []) and obj.get("main_enemy") and obj.get("uid") \
                and now - obj.get("time", 0) < OBJ_KEEP_S:
            return {"name": obj["main_enemy"], "uid": int(obj["uid"]), "villages": obj.get("villages") or {}}
    return None


def objectives_summary(root, now=None):
    """[(alliance, text)] for the status page and the review."""
    now = now or time.time()
    out = []
    for name, obj in sorted(_read(root / "objectives.json", {}).get("alliances", {}).items()):
        if now - obj.get("time", 0) >= OBJ_KEEP_S:
            continue
        who = obj.get("main_enemy") or "nobody"
        out.append((name, f"main enemy: {who} ({'the model' if obj.get('by') == 'model' else 'by rule'}): "
                          f"{obj.get('reason') or ''}"))
    return out


def maybe_objectives(root, bot, floor, attacks, ask, villages_of=None, alliance_key=None, now=None):
    """Choose this bot's alliance's main enemy when the last choice is OBJ_EVERY_S old. `attacks`: {name: n}.
    `ask(messages, schema)` -> dict or None. `villages_of(uid)` -> {wref: [x, y]} (one page read).
    Returns a log line when a choice was made."""
    now = now or time.time()
    board = _read(root / "scoreboard.json", None)
    if not board or now - board.get("time", 0) > 2 * scoreboard.EVERY_S:
        return None
    alliance = alliance_of(board, bot)
    if not alliance:
        return None
    data = _read(root / "objectives.json", {})
    old = data.get("alliances", {}).get(alliance)
    if old and now - old.get("time", 0) < OBJ_EVERY_S:
        return None
    if now - _tried.get(("objective", alliance), 0) < RETRY_S:
        return None
    _tried[("objective", alliance)] = now
    cands = candidates(board, alliance, floor, attacks)
    answer = None
    if cands:
        messages, schema = objective_prompt(alliance, board, cands,
                                            Ops(root).summary(alliance_key, now) if alliance_key else [])
        try:
            answer = ask(messages, schema)
        except Exception as e:  # the model must never stop the bot
            log.warning("objective: the model failed: %s", e)
    obj = choose(cands, answer, old, now)
    if cands and obj["by"] != "model" and not (old and old.get("main_enemy") == obj["main_enemy"]):
        obj["time"] = int(now - OBJ_EVERY_S + RETRY_S)   # by rule for now: ask the model again in half an hour
    obj["bots"] = [r["name"] for r in _alliance_bots(board, alliance)]
    obj["villages"] = {}
    if obj["uid"] and villages_of:
        try:
            obj["villages"] = villages_of(obj["uid"]) or {}
        except Exception as e:
            log.warning("objective: could not read %s's villages: %s", obj["main_enemy"], e)
        if not obj["villages"] and old and old.get("main_enemy") == obj["main_enemy"]:
            obj["villages"] = old.get("villages") or {}
    data = _read(root / "objectives.json", {})
    data.setdefault("alliances", {})[alliance] = obj
    _write(root / "objectives.json", data)
    return (f"objective for {alliance}: main enemy {obj['main_enemy'] or 'nobody'} "
            f"({'the model' if obj['by'] == 'model' else 'by rule'}; {len(obj['villages'])} villages known): "
            f"{obj['reason']}")


# --- the daily review ------------------------------------------------------------------------------------------

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {"headline": {"type": "string"},
                   "went_wrong": {"type": "array", "items": {"type": "string"}},
                   "do_next": {"type": "array", "items": {"type": "string"}}},
    "required": ["headline", "went_wrong", "do_next"],
}

REVIEW_SYSTEM = (
    "You review one day of play for the owner of ten computer-played accounts in Empires of Rome, a Roman-era "
    "browser strategy game. The accounts play in two alliances, next to human players. The alliance that "
    "finishes a Wonder at level 100 wins; the relics appear on day 30 and the Wonder plans on day 50.\n"
    "What the accounts are supposed to do: never hold more than a few hours of income in storage (build, "
    "settle and train instead), found a village at every chance (five by day 30, eight to ten by day 50), "
    "keep defenders of two kinds in every village and one attack army, fight only what the battle calculator "
    "says they win, strike together when one army is not enough, and leave human players under 500 "
    "population alone.\n"
    "Accounts and human players of the same alliance are allies and never fight each other, and the "
    "computer-played accounts of the two alliances do not attack each other: never suggest either.\n"
    "Reading the numbers: \"attack\" and \"defence\" of an account are the strength of its troops. \"Army "
    "seen\" is the army a human player last sent at an alliance. \"Attack points\" and \"defence points\" are "
    "ranking points for troops killed so far: they show how much a player has fought, not how strong he is.\n"
    "Write for the owner in plain words: a headline of one sentence, then what went wrong since the day "
    "before (at most five points, worst first, each naming the account or player and the number that shows "
    "it), then what to look at or change next (at most five points). Use only the numbers you are given. If "
    "something went well, the headline may say so. Do not repeat the same point for every account: group them.")


def _delta(now_v, old_v):
    if now_v is None or old_v is None or now_v == old_v:
        return ""
    return f" ({now_v - old_v:+,})"


def review_facts(board, before, statuses, objectives, ops_lines):
    """The text the model reads. `before`: yesterday's history line (scoreboard.previous) or None; `statuses`:
    {bot: status.json}; `objectives`: [(alliance, text)]; `ops_lines`: [text]."""
    was, was_bot = (before or {}).get("players", {}), (before or {}).get("bots", {})
    t = board["totals"]
    lines = [f"World day {board.get('day') or '?'}."
             + (f" Changes in brackets are since day {before['day']}." if before else " No earlier day to compare."),
             f"All bots together: {t['bots']['villages']} villages, population {t['bots']['pop']:,}, "
             f"{t['bots']['troops']:,} troops. All {t['humans']['count']} human players together: "
             f"{t['humans']['villages']} villages, population {t['humans']['pop']:,}.",
             "Computer-played accounts:"]
    for r in board["rows"]:
        if not r.get("bot"):
            continue
        old, ob = was.get(r["name"]) or [None] * 4, was_bot.get(r["name"]) or {}
        banked = r.get("banked_hours")
        lines.append(
            f"- {r['name']} ({r.get('alliance') or 'no alliance'}): {r['villages']} villages{_delta(r['villages'], old[0])}, "
            f"population {r['pop']:,}{_delta(r['pop'], old[1])}, {r.get('troops', 0):,} troops"
            f"{_delta(r.get('troops'), ob.get('troops'))}, attack {r.get('attack', 0):,}, defence "
            f"{r.get('defence', 0):,}, income {r.get('income', 0):,} an hour, "
            f"{'?' if banked is None else f'{banked:.0f}'} hours of income in storage")
    lines.append("Human players, biggest first:")
    for r in [r for r in board["rows"] if not r.get("bot")][:8]:
        old = was.get(r["name"]) or [None] * 4
        seen = r.get("seen") or {}
        lines.append(
            f"- {r['name']} ({r.get('alliance') or 'no alliance'}): {r['villages']} villages{_delta(r['villages'], old[0])}, "
            f"population {r['pop']:,}{_delta(r['pop'], old[1])}, attack points {r['attack_points']:,}"
            f"{_delta(r['attack_points'], old[2])}, defence points {r['defence_points']:,}"
            f"{_delta(r['defence_points'], old[3])}"
            + (f", army seen: {seen['troops']:,} troops with {seen['attack']:,} attack" if seen else ""))
    lines.append("Gaps the rules found, worst first: "
                 + ("; ".join(f"{g['bot']}: {g['text']}" for g in board.get("gaps", [])[:14]) or "none"))
    lines.append("Objectives: " + ("; ".join(f"{a}: {text}" for a, text in objectives) or "none chosen yet"))
    lines.append("Joint strikes: " + ("; ".join(ops_lines) or "none"))
    events = []
    for name, st in sorted(statuses.items()):
        for ev in ((st.get("army") or {}).get("log") or [])[-3:]:
            ago = board["time"] - ev.get("time", 0)
            if ago < 86400:
                events.append(f"{name}, {max(0, int(ago // 3600))} h ago: {ev['text']}")
    lines.append("Army events of the last day: " + ("; ".join(events[-24:]) or "none"))
    return "\n".join(lines)


def clean_review(answer):
    """The review from the model's answer, or None when it is not usable."""
    if not isinstance(answer, dict) or not str(answer.get("headline") or "").strip():
        return None

    def points(key):
        v = answer.get(key)
        return [str(p).strip()[:400] for p in v if str(p).strip()][:5] if isinstance(v, list) else []
    return {"headline": str(answer["headline"]).strip()[:300], "went_wrong": points("went_wrong"),
            "do_next": points("do_next")}


def maybe_review(root, state_dirs, ask, now=None):
    """Write the day's review when the board has a day that has none yet. Returns a log line when written."""
    now = now or time.time()
    board = _read(root / "scoreboard.json", None)
    if not board or board.get("day") is None or now - board.get("time", 0) > 2 * scoreboard.EVERY_S:
        return None
    last = _read(root / "review.json", {})
    if last.get("day") == board["day"]:
        return None
    if now - _tried.get("review", 0) < RETRY_S:
        return None
    _tried["review"] = now
    statuses = {}
    for d in state_dirs:
        st = _read(d / "status.json", None)
        if st and st.get("account"):
            statuses[st["account"]] = st
    ops_lines = []
    for op in Ops(root).all():
        where = f"{op.get('name')}'s village ({op.get('x')}|{op.get('y')})"
        ops_lines.append(f"{where}: {op.get('state')}, {len(op.get('pledges') or {})} bots pledged")
    facts = review_facts(board, scoreboard.previous(root, board["day"]), statuses,
                         objectives_summary(root, now), ops_lines[-6:])
    try:
        answer = ask([{"role": "system", "content": REVIEW_SYSTEM}, {"role": "user", "content": facts}],
                     REVIEW_SCHEMA)
    except Exception as e:  # the model must never stop the bot
        log.warning("review: the model failed: %s", e)
        return None
    review = clean_review(answer)
    if review is None:
        return None
    review.update(day=board["day"], time=int(now))
    _write(root / "review.json", review)
    with (root / "reviews.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(review) + "\n")
    return f"review of day {board['day']}: {review['headline']}"


def maybe_run(root, state_dirs, bot, floor, attacks, ask, idle, villages_of=None, alliance_key=None, now=None):
    """Both jobs, for the bot that comes by. `idle()` -> (bool, why): asked only when there is work to do.
    Returns log lines."""
    if not _lock.acquire(blocking=False):
        return []
    try:
        ready = []

        def ask_when_idle(messages, schema):
            if not ready:
                ok, why = idle()
                ready.append(ok)
                if not ok:
                    log.info("strategist waits: %s", why)
            return ask(messages, schema) if ready[0] else None
        out = [maybe_objectives(root, bot, floor, attacks, ask_when_idle, villages_of, alliance_key, now),
               maybe_review(root, state_dirs, ask_when_idle, now)]
        return [line for line in out if line]
    finally:
        _lock.release()
