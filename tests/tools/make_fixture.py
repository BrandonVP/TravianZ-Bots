"""Make a test world (tests/fixtures/*.json) from the game's database dump and the bots' shared files.

    python tests/tools/make_fixture.py DUMP.sql OUT.json [--bots-dir \\\\TRUENAS\\travianz\\bot] [--at UNIX_TIME]

Takes the bots and the players on the hostile list (hostiles.json) with all their villages: tribe, alliance,
coordinates, population, wall level, troops at home and reinforcements, and the Smithy / Armoury level of
their scouts. Nothing else: no passwords, e-mail addresses, resources or messages. `--at` is the time the
dump was taken (default: the newest report in it).
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from dumpread import load   # noqa: E402

TABLES = ["s1_users", "s1_vdata", "s1_wdata", "s1_units", "s1_enforcement", "s1_abdata", "s1_fdata", "s1_alidata",
          "s1_ndata"]


def units_of(row):
    return {int(k[1:]): int(v) for k, v in row.items()
            if k.startswith("u") and k[1:].isdigit() and v.lstrip("-").isdigit() and int(v) > 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dump")
    ap.add_argument("out")
    ap.add_argument("--bots-dir", default=r"\\TRUENAS\travianz\bot")
    ap.add_argument("--at", type=float)
    a = ap.parse_args()
    bots_dir = pathlib.Path(a.bots_dir)
    hostiles = json.loads((bots_dir / "hostiles.json").read_text(encoding="utf-8"))
    objectives = json.loads((bots_dir / "objectives.json").read_text(encoding="utf-8"))
    t = load(a.dump, TABLES)

    users = {r["id"]: r for r in t["s1_users"]}
    keep = {uid for uid, u in users.items() if u["username"].startswith("AI")}
    for uid, p in hostiles["players"].items():
        if uid in users and users[uid]["username"] == p.get("name") and uid not in keep:
            keep.add(uid)
    xy = {r["id"]: (int(r["x"]), int(r["y"])) for r in t["s1_wdata"]}
    walls = {r["vref"]: int(r["f40"] or 0) for r in t["s1_fdata"]}
    units = {r["vref"]: units_of(r) for r in t["s1_units"]}
    upgrades = {r["vref"]: r for r in t["s1_abdata"]}
    reinf = {}
    for r in t["s1_enforcement"]:
        for u, n in units_of({k: v for k, v in r.items() if k not in ("id", "from", "vref", "hero")}).items():
            reinf.setdefault(r["vref"], {})[u] = reinf.get(r["vref"], {}).get(u, 0) + n
    alliances = {r["id"]: r.get("tag") or r.get("name") for r in t["s1_alidata"]}

    players, villages = {}, {}
    for v in t["s1_vdata"]:
        if v["owner"] not in keep:
            continue
        villages[v["wref"]] = {"x": xy[v["wref"]][0], "y": xy[v["wref"]][1], "owner": int(v["owner"]),
                               "name": v["name"], "pop": int(v["pop"]), "capital": v["capital"] == "1",
                               "wall": walls.get(v["wref"], 0), "troops": units.get(v["wref"], {}),
                               "reinforcements": reinf.get(v["wref"], {})}
    for uid in sorted(keep, key=int):
        u = users[uid]
        tribe = int(u["tribe"])
        slot = 3 if tribe == 3 else 4
        first = next((w for w, v in villages.items() if v["owner"] == int(uid)), None)
        ab = upgrades.get(first, {})
        players[uid] = {"name": u["username"], "tribe": tribe, "alliance": int(u["alliance"] or 0),
                        "alliance_name": alliances.get(u["alliance"]), "bot": u["username"].startswith("AI"),
                        "smithy_scout": int(ab.get(f"a{slot}", 0) or 0),
                        "armoury_scout": int(ab.get(f"b{slot}", 0) or 0)}
    at = a.at or max(int(r["time"]) for r in t["s1_ndata"])
    names = {p["name"] for p in players.values()}
    out = {
        "about": "Test world made by tests/tools/make_fixture.py from the game's database dump: the bots and the "
                 "players on their hostile list. Times are the game's (unix seconds).",
        "snapshot": at,
        "speed": 5,   # troop speed: scouts covered 11.7 fields in 525 s in the dump's movements (16 f/h x 5)
        "players": players,
        "villages": villages,
        "hostiles": {uid: p for uid, p in hostiles["players"].items() if uid in players and p.get("name") in names
                     and not players[uid]["bot"]},
        "objectives": objectives,
    }
    pathlib.Path(a.out).write_text(json.dumps(out, indent=1, sort_keys=True), encoding="utf-8")
    print(f"{a.out}: {len(players)} players, {len(villages)} villages, snapshot {at}")


if __name__ == "__main__":
    main()
