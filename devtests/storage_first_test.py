"""Pure check of rules.storage_candidate (no game): python devtests/storage_first_test.py"""
from travbot import rules

ok = True
def check(what, got, want):
    global ok
    short = got and (got["action"], got["slot"], got["name"])
    good = short == want
    ok &= good
    print("OK  " if good else "FAIL", what, got)

def st(buildings, queue=()):
    return {"buildings": buildings, "queue": list(queue)}

base = {19: {"name": "Residence", "level": 10}, 26: {"name": "Main Building", "level": 9}, 39: {"name": "Rally Point", "level": 3}}
check("no storage at all -> Granary on the first free slot (lower one first, G before W)",
      rules.storage_candidate(st(dict(base))), ("construct", 20, "Granary"))
check("Granary 1, no Warehouse -> Warehouse", rules.storage_candidate(st({**base, 20: {"name": "Granary", "level": 1}})),
      ("construct", 21, "Warehouse"))
check("Granary being built -> Warehouse next", rules.storage_candidate(st(dict(base), [{"slot": 20, "to_level": 1, "name": "Granary"}])),
      ("construct", 21, "Warehouse"))
check("Warehouse 1, Granary 3 -> Warehouse", rules.storage_candidate(st({**base, 20: {"name": "Granary", "level": 3}, 21: {"name": "Warehouse", "level": 1}})),
      ("upgrade", 21, "Warehouse"))
check("Warehouse 2 queued to 3, Granary 3 -> done", rules.storage_candidate(st({**base, 20: {"name": "Granary", "level": 3}, 21: {"name": "Warehouse", "level": 2}},
      [{"slot": 21, "to_level": 3, "name": "Warehouse"}])), None)
check("both 3 -> done", rules.storage_candidate(st({**base, 20: {"name": "Granary", "level": 3}, 21: {"name": "Warehouse", "level": 3}})), None)
check("big storage (capital) -> done", rules.storage_candidate(st({**base, 20: {"name": "Granary", "level": 14}, 21: {"name": "Warehouse", "level": 18}})), None)
full = {s: {"name": "Cranny", "level": 1} for s in rules.INNER_SLOTS}
check("no free building site -> None", rules.storage_candidate(st(full)), None)
print("ALL OK" if ok else "SOME FAILED")
