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
print("ALL OK" if ok else "SOME FAILED")
