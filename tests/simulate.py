"""Play the bots' army code against a test world for some days of game time and print what happened.

    python tests/simulate.py                       # NORTH, 4 days, the 17 Dec world
    python tests/simulate.py --days 7 --notes      # and the bots' own log lines
    python tests/simulate.py --code ..\\old-bot     # the same with another copy of the code, to compare

Nothing touches the game: see tests/sim/runner.py.
"""
import argparse
import pathlib
import sys

ap = argparse.ArgumentParser()
ap.add_argument("--days", type=float, default=4)
ap.add_argument("--alliance", default="NORTH")
ap.add_argument("--fixture", default="world-2026-12-17.json")
ap.add_argument("--code", help="folder holding another travbot/ to run instead of this one")
ap.add_argument("--notes", action="store_true", help="print the bots' log lines too")
a = ap.parse_args()
here = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(here))
if a.code:
    sys.path.insert(0, str(pathlib.Path(a.code).resolve()))
import travbot   # noqa: E402
from tests.sim.runner import run   # noqa: E402

print(f"code: {pathlib.Path(travbot.__file__).parent}")
r = run(days=a.days, alliance=a.alliance, fixture=a.fixture)
if a.notes:
    print("\n".join(r.notes()))
print(r.summary())
