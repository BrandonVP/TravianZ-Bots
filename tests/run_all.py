"""Every offline test of the bots, in one go: run it before any change to travbot/ goes to the NAS.

    python tests/run_all.py            # all of them (about a minute)
    python tests/run_all.py --quick    # without the four-day simulations

1. tests/test_*.py (unittest): scouting, strikes, the four-day simulation on the 17 Dec world (tests/sim).
2. devtests/*_test.py that need no game: the older checks, one script each, written as each rule was made.
   A script counts as passed when it exits with 0 and prints no "FAIL" line, "SOME FAILED" or traceback.
   Scripts that talk to the dev game (GameClient, 192.168...) are left out; run those by hand.
Exit code 0 when everything passed.
"""
import os
import pathlib
import re
import subprocess
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
ONLINE = re.compile(r"GameClient|192\.168\.|requests\.(get|post|Session)")


def offline_scripts():
    for p in sorted((ROOT / "devtests").glob("*_test.py")):
        if not ONLINE.search(p.read_text(encoding="utf-8", errors="replace")):
            yield p


def run_script(p):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"}
    try:
        r = subprocess.run([sys.executable, str(p)], cwd=ROOT, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
    except subprocess.TimeoutExpired:
        return False, "timed out"
    out = r.stdout + r.stderr
    bad = r.returncode != 0 or "SOME FAILED" in out or "Traceback" in out or \
        any(line.startswith("FAIL") for line in out.splitlines())
    lines = [l for l in out.splitlines() if l.strip()]
    return not bad, "\n".join(lines[-12:]) if bad else (lines[-1] if lines else "")


def main():
    quick = "--quick" in sys.argv
    sys.path.insert(0, str(ROOT))
    t0 = time.time()
    loader = unittest.defaultTestLoader
    suite = loader.discover(str(ROOT / "tests"), pattern="test_*.py", top_level_dir=str(ROOT))
    if quick:
        def keep(s):
            out = unittest.TestSuite()
            for t in s:
                if isinstance(t, unittest.TestSuite):
                    out.addTests(keep(t))
                elif not t.id().startswith("tests.test_sim."):
                    out.addTest(t)
            return out
        suite = keep(suite)
    print("== tests/ (unittest)", flush=True)
    res = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
    failed = [] if res.wasSuccessful() else [f"tests/: {len(res.failures)} failed, {len(res.errors)} errors"]
    print("\n== devtests/ (offline scripts)")
    for p in offline_scripts():
        ok, tail = run_script(p)
        print(f"{'ok  ' if ok else 'FAIL'} {p.name}" + ("" if ok else "\n    " + tail.replace("\n", "\n    ")))
        if not ok:
            failed.append(p.name)
    print(f"\n{'ALL PASSED' if not failed else 'FAILED: ' + ', '.join(failed)} ({time.time() - t0:.0f} s)")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
