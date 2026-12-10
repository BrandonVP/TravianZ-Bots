"""Pure check of rules.settle_candidate (no game): python devtests/settle_test.py"""
from travbot import rules, plan as planmod

pl = planmod.validate({})
pl["expansion"].update(enabled=True, max_villages=2)

def st(buildings, queue=()):
    return {"buildings": buildings, "queue": list(queue)}

ok = True
def check(what, got, want):
    global ok
    good = (got and {k: got[k] for k in ("action", "slot")}) == want
    ok &= good
    print("OK  " if good else "FAIL", what, got)

base = {19: {"name": "Cranny", "level": 3}, 26: {"name": "Main Building", "level": 10}}
check("no Residence -> construct in first free slot", rules.settle_candidate(st(dict(base)), pl, 1), {"action": "construct", "slot": 20})
check("Residence 3 -> upgrade", rules.settle_candidate(st({**base, 24: {"name": "Residence", "level": 3}}), pl, 1), {"action": "upgrade", "slot": 24})
check("Residence 9 queued to 10 -> done", rules.settle_candidate(st({**base, 24: {"name": "Residence", "level": 9}},
      [{"slot": 24, "to_level": 10, "name": "Residence"}]), pl, 1), None)
check("Residence 10 -> None", rules.settle_candidate(st({**base, 24: {"name": "Residence", "level": 10}}), pl, 1), None)
check("Palace -> None", rules.settle_candidate(st({**base, 24: {"name": "Palace", "level": 2}}), pl, 1), None)
check("has its villages -> None", rules.settle_candidate(st(dict(base)), pl, 2), None)
pl["expansion"]["enabled"] = False
check("expansion off -> None", rules.settle_candidate(st(dict(base)), pl, 1), None)
pl["expansion"].update(enabled=True, max_villages=8)
check("no Residence, Main Building 3 -> Main Building first", rules.settle_candidate(st({19: {"name": "Cranny", "level": 3}, 26: {"name": "Main Building", "level": 3}}), pl, 1), {"action": "upgrade", "slot": 26})
check("no Residence, Main Building 4 queued to 5 -> construct", rules.settle_candidate(st({26: {"name": "Main Building", "level": 4}},
      [{"slot": 26, "to_level": 5, "name": "Main Building"}]), pl, 1), {"action": "construct", "slot": 19})

# Bot._settle: the capital always (after the opening); a later village once the account has 3/4 of the
# culture points for the next village
from types import SimpleNamespace
from travbot import main as mainmod
def settle(phase, capital, cp, buildings=None, count=2):
    s = st(dict(base) if buildings is None else buildings)
    if cp is not None:
        s["cp"] = cp
    return mainmod.Bot._settle(SimpleNamespace(phase=phase), s, pl, capital, count)
check("capital, growth -> construct", settle("growth", True, None), {"action": "construct", "slot": 20})
check("capital, opening -> None", settle("opening", True, (9000, 5200)), None)
check("2nd village, enough culture points -> construct", settle("growth", False, (8813, 5200)), {"action": "construct", "slot": 20})
check("2nd village, 3/4 of the culture points -> construct", settle("growth", False, (3900, 5200)), {"action": "construct", "slot": 20})
check("2nd village, too few culture points -> None", settle("growth", False, (3899, 5200)), None)
check("2nd village, no culture points card -> None", settle("growth", False, None), None)
check("2nd village with Residence 10 -> None", settle("growth", False, (8813, 5200), {**base, 24: {"name": "Residence", "level": 10}}), None)
check("capital with Residence 10 (slot used) -> None", settle("growth", True, (8813, 5200), {**base, 24: {"name": "Residence", "level": 10}}), None)
check("2nd village, opening -> None", settle("opening", False, (8813, 5200)), None)
print("ALL OK" if ok else "SOME FAILED")
