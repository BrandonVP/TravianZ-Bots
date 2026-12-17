# Offline tests of the bots

Run `python tests/run_all.py` from the repo folder before copying a change to the NAS. It runs:

- `tests/test_*.py` (unittest): `test_scouting.py` (the game's scouting fight, party sizes, where a hostile
  player's army is expected, the scout corps, fortresses), `test_sim.py` (four days of the NORTH bots against
  the 17 Dec world; each check is a lesson from the live game);
- every `devtests/*_test.py` that needs no game (the older one-script checks).

## The simulated game (`tests/sim/`)

- `game.py`: `World` (players, villages, troops at home and reinforcements, walls, Smithy/Armoury scout levels,
  movements, reports) and `FakeClient` (what `travbot.client.GameClient` offers the army code). Scouting is the
  game's own rule from `GameEngine/Battle.php`; a normal attack follows the game's main rule without upgrades,
  champions, morale or artefacts. Resources, loot, building, training and raiding are not simulated
  (scouts are trained at a fixed rate towards what the army wants).
- `runner.py`: `run(days, alliance, setup=...)` plays an alliance's bots, a round every 15 minutes of game
  time: reports, timed sends, counter-strikes, joint strikes. `setup(world)` changes the world first
  (`world.away(wref, seconds)`: a village's army is out raiding). The result has `summary()`, `totals()`,
  `by_village()`, `notes()` (the bots' log lines) and `world.events` (every send, scouting fight and battle).

## A new world

    python tests/tools/make_fixture.py <dump.sql> tests/fixtures/world-<date>.json

The dump is the game's nightly database backup; the bots' `hostiles.json` and `objectives.json` are read
from `\\TRUENAS\travianz\bot`. The file holds the bots and the players on their hostile list: names, tribes,
alliances, villages (coordinates, population, wall, troops, reinforcements) and scout upgrade levels. No
passwords, e-mail addresses, resources or messages.
