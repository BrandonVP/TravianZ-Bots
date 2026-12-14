"""Expansion: train settlers in a village with Residence 10 and send them to found a new village.

Steps per village (one small step per tick, so the bot never hammers the server):
1. keep 3 settlers home or in training (the game only allows training them at Residence 10+);
2. scan nearby map tiles a few per tick for free valleys, remembering results;
3. when 3 settlers are home, send them to the best valley found (needs Rally Point, 750 of each
   resource and enough culture points; the game decides, the bot just retries later).

Settlers the village cannot pay for yet are noted in `Expansion.wanted` (2026-12-13): the village saves for
them ahead of fields, buildings and troops, and a richer village of the account ships what is missing
(Bot.village_tick, Bot.share). Until then every bot sat at two villages for a week: the second village had
its Residence 10 and enough culture points, but with a small storage and a low income it spent everything
on fields, and the capital kept its stock.
"""
import json
import logging
import math
import time

from . import rules

log = logging.getLogger(__name__)

TILES_PER_TICK = 12
SETTLERS_NEEDED = 3
SEND_RETRY_S = 30 * 60
FOUND_COST = 750          # of each resource, taken when the settlers leave
RESOURCES = ("wood", "clay", "iron", "crop")


def _ring(cx, cy, radius):
    """Tiles at Chebyshev distance `radius` from (cx, cy), nearest (Euclidean) first."""
    tiles = [(cx + dx, cy + dy) for dx in range(-radius, radius + 1) for dy in range(-radius, radius + 1)
             if max(abs(dx), abs(dy)) == radius]
    return sorted(tiles, key=lambda t: math.hypot(t[0] - cx, t[1] - cy))


class Expansion:
    def __init__(self, state_dir):
        self.path = state_dir / "expansion.json"
        # village id -> {"cost": price of one settler, "count": settlers still to pay for}; set by step()
        # when the game offers settlers here and the village cannot afford them all yet
        self.wanted = {}

    def _load(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"villages": {}}

    def _save(self, data):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def step(self, client, vid, coords, state, plan, tribe, village_count, reserved, avoid=()):
        """Do at most one expansion step for the current village. Returns a log message or None.

        `reserved` is the village's save-up reservation; settlers no longer wait for it (in a village with
        Residence 10 it is a field or a building, and the settlers come first).
        `avoid`: (x, y) of allied villages and their settling targets; valleys within
        expansion.ally_buffer tiles of them are left to the allies.
        """
        self.wanted.pop(vid, None)
        exp = plan["expansion"]
        if not exp["enabled"] or village_count >= exp["max_villages"]:
            return None
        if rules.building_level(state, "Residence") < 10 or coords is None:
            return None

        data = self._load()
        vs = data["villages"].setdefault(str(vid), {"radius": 0, "scanned": [], "valleys": [], "bad": []})
        settler = rules.settler_unit(tribe)
        home = state["troops"].get(settler, 0)
        cx, cy = coords
        msg = None

        # 1. scan for valleys (a few tiles per tick, while the settlers are being trained)
        if vs["radius"] < exp["search_radius"]:
            todo = [t for t in _ring(cx, cy, vs["radius"] + 1) if list(t) not in vs["scanned"]]
            for x, y in todo[:TILES_PER_TICK]:
                tile = client.tile(x, y)
                vs["scanned"].append([x, y])
                if tile["free"]:
                    vs["valleys"].append({"x": x, "y": y, "wref": tile["wref"], "fields": tile["fields"]})
            if len(todo) <= TILES_PER_TICK:
                vs["radius"] += 1  # this ring is done
            self._save(data)

        # 2. settlers
        if home < SETTLERS_NEEDED:
            slot = rules.find_slot(state, "Residence")
            page = client.train_page(slot)
            training = page["training"].get(settler, 0)
            unit = page["units"].get(settler)
            need = SETTLERS_NEEDED - home - training
            if need <= 0 or unit is None:
                return msg  # already training, or the game offers no settlers here (no expansion slot)
            count = min(need, max(0, unit["max"]))
            if count < need and unit.get("cost") and self._culture_ok(state):
                self.wanted[vid] = {"cost": unit["cost"], "count": need - count}
            if count < 1:
                return msg  # can't afford one yet
            client.train(slot, settler, count)
            return f"train {count} settler(s) in Residence (slot {slot})"

        # 3. send settlers to the best known valley
        if any(state["resources"][k]["amount"] < FOUND_COST for k in RESOURCES):
            # the founding itself costs resources: keep them (and have them shipped in) like the settlers
            self.wanted[vid] = {"cost": {k: FOUND_COST for k in RESOURCES}, "count": 0}
        if time.time() - vs.get("last_send_attempt", 0) < SEND_RETRY_S:
            return None
        bad = set(vs["bad"])
        buf = exp.get("ally_buffer", 0)
        free = [v for v in vs["valleys"] if v["wref"] not in bad
                and not any(max(abs(v["x"] - ax), abs(v["y"] - ay)) <= buf for ax, ay in avoid)]
        good = [v for v in free if v["fields"][3] >= exp["min_crop_fields"]]
        if not good:
            if vs["radius"] >= exp["search_radius"]:
                good = free  # settle for any valley
            if not good:
                return None
        target = min(good, key=lambda v: math.hypot(v["x"] - cx, v["y"] - cy))
        vs["last_send_attempt"] = time.time()
        # the game refuses the order without enough culture points: wait for them instead
        cp = client.culture_points()
        if cp and cp[0] < cp[1]:
            self._save(data)
            return f"waiting for culture points ({cp[0]}/{cp[1]}) before founding a village at ({target['x']}|{target['y']})"
        sent = client.found_village(target["wref"], settler)
        if not sent:
            # occupied meanwhile, or not enough culture points/resources yet
            tile = client.tile(target["x"], target["y"])
            if not tile["free"]:
                vs["bad"].append(target["wref"])
            self._save(data)
            return f"could not send settlers to ({target['x']}|{target['y']}) yet (culture points or resources?)"
        vs["sent"] = {"wref": target["wref"], "x": target["x"], "y": target["y"], "time": int(time.time())}
        self._save(data)
        return f"sent settlers to found a village at ({target['x']}|{target['y']}) fields {target['fields']}"

    @staticmethod
    def _culture_ok(state):
        """False only when the village page shows too few culture points for the next village."""
        cp = state.get("cp")
        return not cp or cp[0] >= cp[1]

    def settler_stock(self, vid, state):
        """Resources the village should hold to pay for its missing settlers and the founding: {kind: amount},
        each capped at the storage. None when no settlers are wanted here."""
        w = self.wanted.get(vid)
        if not w:
            return None
        return {k: min(state["resources"][k]["cap"], w["cost"].get(k, 0) * w["count"] + FOUND_COST)
                for k in RESOURCES}

    def summary(self):
        data = self._load()
        return {vid: {"radius": v["radius"], "valleys_found": len(v["valleys"]), "sent": v.get("sent")}
                for vid, v in data["villages"].items()}
