# TravianZ bots

Computer players for the [TravianZ redesign fork](https://github.com/BrandonVP/TravianZ) (branch `live`). Each bot plays
an ordinary account through the game's normal web pages - no database access, the game decides everything.
A rules engine does the playing, by fixed rules (`travbot/plan.py`). A local AI model chooses each alliance's
main enemy, writes a daily review of the bots' play, and writes their in-game letters.

Running here: **AIBot** (Gauls), **AIRoman** (Romans) and **AITeuton** (Teutons), allied as *The Accord*.

Status page: **http://192.168.68.205:8090/** (refreshes every minute; also `/status.json`, `/plan.json`).

## Files

| Path | What |
|---|---|
| `travbot/parse.py` | HTML pages -> data (resources, fields, buildings, queue, troops, attacks, villages, training, map tiles) |
| `travbot/client.py` | login, re-login, village switching, upgrade/construct/train/found-village requests (1 s apart) |
| `travbot/rules.py` | pure decision logic: what to build, how many troops, save-up checks |
| `travbot/expand.py` | settlers, scanning for free valleys, founding villages |
| `travbot/advisor.py` | idle check + the call to the AI model (letters, and the questions of `strategist.py`) |
| `travbot/strategist.py` | the model's jobs: each alliance's main enemy (`objectives.json`) and the daily review (`review.json`) |
| `travbot/scoreboard.py` | hourly board of every bot next to every human player (`scoreboard.json`, page `/scoreboard`) |
| `travbot/ops.py` | joint strikes: the alliance's bots land their waves seconds apart (`ops.json`) |
| `travbot/web.py` | status page |
| `travbot/main.py` | one thread per account, the loop over its villages |
| `travbot/diplomacy.py` | alliance: found / invite / accept at the Embassy, letters |
| `travbot/world.py` | world day ("Days since start") and the playbook phase |
| `travbot/roles.py` | village roles (capital / army / feeder) and the buildings each needs per phase |
| `travbot/army.py` | attack army, Academy research, Blacksmith/Armoury upgrades, celebrations, counter-strikes, timed sends |
| `travbot/intel.py` | the hostile list: who attacked a bot or an alliance member (shared `hostiles.json`) |
| `travbot/combat.py`, `unitstats.py` | rough battle estimates from the game's unit stats |
| `travbot/letters.py` | members' letters become requests: resources, defenders, scouts, attacks |
| `travbot/asks.py` | an attack a member asked for: scouts first, the alliance's armies counted, a yes or no by letter |
| `travbot/humans.py` | the alliance's human members: who is looked after, daily supplies, starter supplies, defence |
| `travbot/care.py` | letters to the members the bots look after: one check-in, then news once a week |
| `travbot/wonder.py` | resources and troops for members' Wonder and relic villages |
| `state*/bot-account.json` | bot login (keep private - all `state*` folders are git-ignored) |
| `state*/diplomacy.json` | alliance role (founder or member) |
| `state/plan.json` | optional plan written by hand over the fixed rules: `"source": "manual ..."` stays in force until removed. Plan files the AI wrote before 13 Dec 2026 (`"source": "llm:..."`) are ignored |
| `state/status.json`, `advisor.json`, `expansion.json`, `bot.log` | runtime state |

## Each round, per village

1. **Under attack** (incoming attack on the overview page): train Phalanxes with up to
   `defense.emergency_share` of resources, and check again every 2 minutes.
2. **Save up:** inspect the top field and top building candidate; if one becomes affordable within
   `save_up_hours`, reserve it. Cheaper items may only go ahead if they delay it by at most 10 minutes.
3. **Expansion** (Residence 10, `expansion.enabled`, fewer than `max_villages`): scan 12 map tiles per round
   for free valleys, keep 3 settlers trained, then send them to the nearest valley with at least
   `min_crop_fields` croplands. The game checks culture points, resources and the Rally Point.
4. **Gold:** finish running build jobs with "Finish now". The game prices it by the time left (10 gold for a few
   minutes, 25 for 1 h, 100 for 8 h, 200 for a day, 700 for a week), so the bot only buys cheap time: a job must
   save at least `gold.min_minutes_per_gold` minutes per gold (default 4) and cost at most `gold.max_finish_price`
   (default 120), which is roughly jobs with 4.5 to 11 hours left. Best value first, at most `gold.max_per_tick`
   per village per round, keeping `gold.reserve` (capital: `gold.capital_reserve`). When a village's gold is nearly
   full the price limit doubles and the value bar halves, so gold is not wasted at the cap.
5. **Fields:** cropland first if net crop < `min_net_crop`, else the resource with the lowest weighted production.
6. **Buildings:** Warehouse/Granary when storage fills within `storage_buffer_hours`, then `building_targets` in order.
7. **Defence:** keep `defense.unit_target` Phalanxes, spending at most `defense.budget_share` per round.
8. **Archer defence** (only on servers with the Archery Range units; checked hourly via the manual): aim for
   Barracks 3, Academy 5 and Archery Range 5 after the plan's own targets, research the tribe's skirmisher
   (Funditor / Javelin Thrower / Slinger: high defence against ranged attacks) and keep `defense.ranged_target`
   of them. Reinforcements take along a share of the skirmishers above half that target.
9. **Raiders** (`raid.enabled`, villages with a Rally Point): keep `raid.unit_target` raiders on top of the
   defenders, the first the village can train of: Romans Eques / Princeps / Hastatus, Teutons Teutonic Knight /
   Axeman / Clubman, Gauls Theutates Thunder / Swordsman (when that is also the defender, the defenders stay
   home), plus 2 x `raid.scout_count` scouts.

After all villages: **resource sharing** (`share`). A village producing less than `share.young_ratio` of the
richest one is "young"; the richest villages with a Marketplace ship it resources (Marketplace send form) up to
`share.fill_to` of its storage, never below `share.donor_keep_share` of their own storage, skipping shipments under
`share.min_shipment` and donors whose merchants are already on the way to it.

Then **raiding** (`raid`, `travbot/raid.py`, bookkeeping in `state*/raid.json`):
- Targets within `raid.radius` tiles: inactive players (a village's population unchanged for
  `raid.inactive_days`), unoccupied oases with no animals (checked on the tile), and the admin farm accounts
  (`raid.farm_accounts`). Never the own alliance, the allied bots, `raid.exclude` (admins, Natars, Nature,
  Brandon) or active players.
- The map around each village is read once a day (4 blocks of 17x17 via `ajax.php?f=k7`).
- Players' villages are scouted first (farms again every `raid.rescout_hours`); troops at home mark them
  defended for `raid.block_days`.
- At most `raid.max_out` missions per village; first wave `raid.first_wave`, then +50% after a full carry (up to
  `raid.max_wave`) or fewer after a poor one; back after `raid.cooldown_hours` (longer after a poor haul).
- Reports (`berichte.php`) of the bot's own raids are read every round: losses block the target for
  `raid.block_days`, losing every raider blocks it for good.
- Nothing is sent from a village under attack.

Then the **champion** (`champion`, `travbot/champion.py`), every `champion.every_minutes` from the first village
with a Champion's Hall. The game prints a JSON copy of the Champion's Hall pages (ids `tz-champ`, `tz-hero`,
`tz-quests`, `tz-auc`), so the bot reads data, not page layout. Stats are valued by `champion.role`
(attack / defence / economy); a set piece is worth more for every other piece of its set worn.
1. **Stat points:** spent one by one on the stat with the best weight per point already in it (max 100 each).
2. **Shop:** Common pieces for empty slots, keeping `champion.shop_min_gold` village gold.
3. **Gear:** wear any piece in the bag that is worth more than the one in its slot (weapons of the champion's family only).
4. **Spare gear** up to `champion.sell_max_rarity` (default Rare) that is worse than what is worn goes to the merchant.
5. **Quest:** the longest offer whose worst health loss still leaves `champion.quest_health_margin`; none below
   `champion.quest_min_health`; 6-8 h expeditions only from `champion.expedition_min_health`.
6. **Auction House:** one bid per round on the best-value real upgrade (at least `champion.min_gain` weighted points)
   that nobody has bid on yet, at the start price, when that price is at most gain x `champion.gold_per_point` and
   `champion.max_capital_share` of the capital's gold; at most `champion.max_open_bids` at a time. The bots never
   bid up a lot: a lot with anyone's bid is left alone, and their own bid is the start price only, so a player who
   bids more takes the lot (Brandon 2026-11-19: "dont bid up items against real players").
The champion is never trained by the bot; a bot without one skips all of this.

The game has the final word: the bot only follows links and forms the game offers.

## Playing to win (plan `Claude/plans/2026-11-13-smarter-bots.md`, decided by Brandon 2026-11-13)

The bots follow a playbook by world phase (`travbot/world.py`, from the game's "Days since start"): opening
(days 1-4), second village (5-9), growth (10-39), relics (40-79), wonder (80+). The advisor's prompt carries the
playbook; its plan applies to every village and the village **roles** add their own buildings in front:

- **capital**: cropper, Town Hall, Armoury, wall; **army** (one village, two from 8 villages): Barracks, Stable,
  Workshop, Academy, Blacksmith, Rally Point, Champion's Hall; **feeders**: Marketplace, Merchants' Guild, Town Hall.
- **Army** (`army`): attack units kept in the army village (`unit_target` x1 growth, x2 relics, x3 wonder), the
  tribe's best infantry and cavalry by attack per resource (never the basic defender), rams, catapults from the
  relics phase, scouts. The Academy researches them; the Blacksmith (attack) and Armoury (defence) upgrade them
  (account-wide in this game). Town Halls hold celebrations for culture points (`culture`). A bot's first village
  does everything, so a young account's army stands in its capital: the capital goes on training it (and holds
  the champions) until the army village has Barracks 10 and Stable 10 (`Roles.military`).

**Hostile list and counter-strike** (`counter`, fair-play limits fixed in code, the advisor can't change them):
every attack or raid on an alliance member (bots included) puts the attacker on the shared hostile list for
`hostile_days` (5), for the bots of the alliance that was attacked: never for the other alliance's bots, and a
bot is never on the list. The village that holds the army scouts the attacker's village (within `radius`, 30),
then strikes when the estimate wins with a `margin` (1.5): a normal attack with infantry/cavalry and rams, at
least `min_share` (three quarters) of the army at home and about `size_factor` x what the attacker sent. Scouts
that do not come back are followed by three times as many half an hour later. Never catapults or chiefs against
humans, never villages under `min_target_pop`, never players under beginners protection, at most
`per_target_per_day` (2) strikes on a player (all bots; one bot not twice within six hours) and
`per_bot_per_day` per bot.
Human members who were attacked get a short note. The bots still never raid active players.

**Attacking again raises the answer** (any player; `Hostiles.level` in `travbot/intel.py`, 0 to 3): every further
attack on the same alliance within 14 days is one level (waves leaving within an hour are one attack). Per level:
the first scouting party is three times as big (3, 9, 27; the game lets scouts through by numbers), the villages
that train the army keep one more set of scouts (10, 20, 30, 40), one more strike a day on the player and per
bot, two more days on the hostile list. From level 1 the whole army goes instead of three quarters, the same bot strikes again after
three hours instead of six, and every village of the player on the bot's map is a target, not only the ones
they attacked from (`repeat_*` in `counter`). The margin, `min_target_pop` and "no catapults, no chiefs" stay.

**Letters become requests** (`requests`, `travbot/letters.py`): for a letter from an alliance member the model
lists what is asked (resources, reinforce, scout, attack; coordinates and "land at HH:MM" as written). The rules
check it (member, their own village, hostile or Etruscan target for attacks and for scouting, never a small
village or a small player, `per_member_per_day`), the bot acts
now or schedules the send so the troops land on time (travel time from the confirmation page), and the reply is
written afterwards from what was really done. Requested scouting is reported back when the scouts return.

**An attack a member asks for** (`travbot/asks.py`, 2026-12-16) is not sent on the spot. The bot answers that
it will look first, and then: its scouts go unless the alliance has a report younger than `scout_max_age_h`;
it opens a joint strike marked as asked for, to which the alliance's bots pledge as usual; after the gathering
time the calculator decides whether the pledged waves win at an acceptable price (the member's own army is
never counted); if they do, the model, as that ruler, may still say no (it says no when the alliance would
lose more than the enemy, or when two things speak against it; it cannot say yes to what the calculator
refused). A yes goes out as a letter with the second the waves land and when the member should land their own
army, just after the last wave. After the landing the bot writes how it went, from each wave's report. Every
no is a letter with the real reason. Same limits as before: alliance members only, hostile players or
Etruscans only, never a small village or a small player, catapults against the Etruscans only. A second bot
asked about the same village only passes on how the first one's operation is decided. Offline test:
`devtests/ask_attack_test.py`.

**Looking after the smallest members** (`travbot/humans.py`, `travbot/care.py`, 2026-12-16). The bots of an
alliance look after its smallest active human members: one for every three who are playing, at most three, and
only members smaller than the alliance's bots are on average (`HumanAllies.focus`). A member not seen for three
days drops out.
- Supplies, once a day across all bots: up to `share.human_gift_max` (4,000) in all, put where the member's
  village stands lowest (the game's alliance feed gives a human member's stores: `res`, `store`, `granary`),
  never past 80% of its storage. The feed gives the stores as they stand at that moment (the game delivers
  only what fits and sends the rest home: of 896 sent to one member in three days, 41 arrived); while the
  village is full the gift waits and goes in the round after there is room. The donor holds nothing back for this (a reserve of 30% of storage meant clay
  and wood were never given: the bots' warehouses are huge and nearly empty of both). The nearest bot gives, from the village that
  holds most of what is wanted; a bot that cannot give half of it gives nothing and the next nearest takes over
  an hour later. With an older game that does not give the stores: two parts each of wood, clay and iron to one
  of crop. A member under beginner's protection gets the starter supplies instead. A note goes with the first
  gift and then at most once a week.
- A check-in letter, once, a day after joining at the earliest: how the village is doing and exactly what a
  member can ask for by letter (resources, defenders, scouts, an attack together). A template, so it promises
  nothing the bots do not do.
- A news letter three days later and then weekly, from facts gathered by the bot: the member's growth since
  the last letter, the alliance's size, who attacked it in the last seven days and how often the bots struck
  back, the supplies sent to the member, the day of the world and when relics and Wonder villages appear. The
  model words it; its letter is dropped for the plain one when it holds a number that is not in the facts.
The nearest bot writes; a bot further away takes over a day later for every bot that is nearer. Letters only
in the bots' waking hours and never while a timed wave is due. Ledger: `human_gifts.json`. Offline test:
`devtests/care_test.py`.

**Wonder and relics** (`wonder`): the humans build the Wonder. When the game's alliance feed marks a member's
village as holding the Wonder (`ww`) or relics, bot villages ship what they hold above `keep_share` to the
nearest Wonder and move `troop_share` of their spare defenders into it (doubled once the Wonder reaches level 5,
when the Etruscans start attacking it, or when an Etruscan attack is on its way); relic villages get a smaller
garrison. The bots build no Treasury and take no relics themselves.

Game side (dev 2026-11-13): `GameEngine/BotFeed.php` adds `ww`, `ww_level` and `relics` to each village of
`ajax.php?f=tzbot&a=ally`.

## Testing (offline, before every change goes to the NAS)

    python tests/run_all.py            # everything, about 20 s; exit code 0 = all passed
    python tests/run_all.py --quick    # without the four-day simulations
    python tests/simulate.py --notes   # four days of the NORTH bots' army, printed with their log lines
    python tests/simulate.py --code ..\other-copy   # the same with another copy of travbot/, to compare

`tests/sim/` is a small offline copy of the game: villages, troops, movements, the game's scouting fight and
its battle rule, reports. The bots' real army code (`army.py`, `intel.py`, `ops.py`) plays against it through a
fake client, on a game clock, so days take seconds. The world comes from a database dump
(`tests/tools/make_fixture.py`, see `tests/README.md`); `tests/fixtures/world-2026-12-17.json` is the bots and
the players on their hostile list on 17 Dec. `tests/test_*.py` are unittest checks; `run_all.py` also runs every
`devtests/*_test.py` that needs no game.

Testing on the dev game (`http://192.168.68.205/dev`, a copy of the world): the other `devtests/` scripts are
read-only and dry-run checks (`probe`, `letters_test`, `strike_test`, `support_advisor_test`), run with the
bot-dev folder mounted at `/app`.

## Several bots

Every folder `state-*` next to `state/` that holds a `bot-account.json` is another account, run in its own thread
with its own plan, logs and status page (`/b/<name>`; `/` is the first bot). Now: `state` = AIBot (Gauls),
`state-roman` = AIRoman (Romans, (6|5)), `state-teuton` = AITeuton (Teutons, (-4|0)). `--only state-roman` runs one.

## Alliance (`travbot/diplomacy.py`)

Per bot in `state*/diplomacy.json` (not in plan.json, so the advisor cannot overwrite it):
AIBot is the **founder** of *The Accord* [ACCORD]: with an Embassy at level 3 it founds the alliance and invites
AIRoman and AITeuton (again after a day if they have not joined), writing each a letter. The others are
**members**: with an Embassy at level 1 they accept an invitation from The Accord and thank AIBot. Letters are
written by the local AI model when the advisor PC is idle, otherwise from templates. Progress:
`state*/diplomacy_state.json`.

## The AI model

Until 13 Dec 2026 the model wrote a plan per bot (about 35 numbers and a building list). The numbers are fixed
rules now: `DEFAULT_PLAN` in `travbot/plan.py`. The model has two jobs (`travbot/strategist.py`), done by
whichever bot comes by first:

- **Main enemy**, every six hours per alliance: one human player from a list the rules make (other alliances,
  500 population or more, never a bot), or nobody. The alliance's bots then scout all his villages, strike
  when the battle calculator says the strike wins, and gather for a joint strike when one bot is not enough.
  Without an answer the rules choose: the last choice for a day, else the player who attacked the alliance most.
- **Daily review**, once per world day: what went wrong and what to look at, from the scoreboard. It changes
  nothing in the game. On the status page at `/scoreboard`.

With `TRAVBOT_IDLE_URL` set the bot first asks that PC whether it is idle; with `TRAVBOT_OLLAMA_YIELD=1` it
skips while another Ollama model is loaded. Models: `TRAVBOT_ADVISOR_MODELS`, tried in order (`strata` = the
Strata server, `travbot/llm.py`). Any failure only means no answer this time.

## Setup

1. Create a game account per bot and a folder for each: `state/` (the first bot) and `state-<name>/` for more,
   each with `bot-account.json`: `{"user": "...", "pw": "...", "tribe": 3}` (1 Romans, 2 Teutons, 3 Gauls).
2. Optionally a `plan.json` (else the built-in default plan) and a `diplomacy.json`.
3. Build the image (`Dockerfile`) and run it with this folder mounted at `/app`; settings are environment variables,
   see the top of `travbot/main.py`. Code changes only need a container restart.

## Testing

- One dry round of every bot (decides, places no orders): `python -m travbot.main --once --dry-run`
  (`--only state-roman` for one bot). Point `TRAVBOT_STATE_DIR` at a copy of the state folders when the live bots run.

## License

GPLv3, like the game it plays - see [LICENSE](LICENSE).
