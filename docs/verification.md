# Verification

## Local results, 2026-11-04

- Core Python: 10 tests passed on Python 3.12.13 and Python 3.14.6.
- Real engine: 30 checks passed on Factorio 2.1.24, Windows, Space Age enabled,
  with an isolated copy of an existing world and its local mod collection.
- The engine suite drives the actual stdio MCP server and reads action outcomes
  independently through RCON. It does not assert only that an action method was called.
- Separate launcher checks loaded the packaged ZIP without its source directory,
  authenticated the exact registered Codex MCP command using its password file,
  enumerated 29 tools, saved/stopped the session, and resumed the latest native save
  with the same AI identity. The bootstrap session was then saved and stopped.
- Setup guide: the expanded suite has 18 tests. On Windows/Python 3.14.6,
  17 passed and the Unix-only process test was skipped. Preparation tests inspect
  the copied files and generated configuration, preserved source hashes,
  overwrite protection, latest-save selection, mod-snapshot reuse, occupied-port
  handling and macOS data-directory discovery.
- An additional real Windows engine smoke check consumed the Python launcher's
  generated configuration and packaged mod, authenticated RCON, completed and
  verified a native save, then resumed it with the same AI identity. Source save
  and mod-file hashes remained unchanged. The test server was stopped afterward.
- The 0.1.1 artwork release passed archive integrity and image checks. Its gameplay
  Lua matches 0.1.0 except for the reported version string. A real Windows engine
  check loaded a copy of a 0.1.0 session with the new packaged mod, confirmed one
  AI character, saved it, and resumed with the same AI identity. No gameplay
  assignment was performed; the isolated test server was stopped afterward.

The 30 engine checks cover:

1. MCP initialization and tool discovery.
2. Independent AI creation with empty inventory.
3. World and sandbox surface enumeration.
4. Generic observation with the Factorio 2.1 fluid interface.
5. Player blueprint library access.
6. Nested RAILS book enumeration.
7. Actual pathfinding movement with no connected human.
8. Refinery and assembler-2 placement with real item consumption.
9. Rejected placement preserving world state when an item is missing.
10. Real inventory transfer into a steel chest.
11. Assembler-2 recipe configuration.
12. Timed hand crafting and its actual product.
13. Native blueprint capture.
14. Recipe preservation in the captured blueprint.
15. Overlay preview creating zero construction ghosts.
16. Native plan application creating three ghosts.
17. Recipe preservation on the actual assembler ghost.
18. Reapplying a plan without duplicate construction.
19. Candidate site screening.
20. Train inspection.
21. Research and recipe inspection.
22. A repeated request spending exactly one item.
23. Timed resource mining adding actual ore.
24. Structure recovery returning the structure and contents.
25. Cancelled movement reaching a stable stopped position.
26. A selected train's schedule persisted in the engine.
27. Connected-rail topology inspection.
28. Native blueprint placement of actual rail ghosts.
29. AI identity and inventory surviving save/load.
30. Plan state surviving save/load.

Python tests exercise real socket framing, fragmented Unicode packets, authentication
rejection, malformed packets, response/request matching, retry identity after a lost
response, actionable game errors and MCP schema/transport contracts. They are not a
substitute for the engine suite.

Version 0.1.100 adds engine checks for remote settings, robot removal and upgrades,
`clear_nature`, missing-piece reports and `wait_for`. Version 0.1.101 adds checks for status
names, rates, power, stock and area reports, and 0.1.102 for batches. They were written
without access to the game.

The space checks (`--only-space`) passed on 2026-12-24 with 0.1.104 on Factorio 2.1.28 and a
copy of a factory save: platform creation, cargo by rocket, building on a platform, requests,
routes, and the AI character travelling to a platform and down to Vulcanus. Not covered yet by the space checks:
flying with thrusters, the trip back, deliveries to a landing pad, automatic silo loading and
platform power figures.

`tests/test_mod_lua.py` runs the mod's Lua against a
stand-in that rejects names missing from the runtime API; it needs `lupa` and is skipped
without it.

Module delivery by robots (0.1.105) passed in the headless engine on GitHub: filling, swapping,
clearing, and refusing a module that a recipe forbids. Rocket silos, beacons and platforms
were not tried.

The mine report (0.1.106) was compared with the ground in the headless engine: ore and well
yield fell within 10% of the predicted rate, and a well stopped at the reported floor. Uranium,
modules in drills and quality drills were not tried.

The belt trace (0.1.107) was compared with marker items in the headless engine: they came to rest
on exactly the belts and lanes that it named, through a side-load, a curve, an underground belt,
chained splitters and side-loaded underground ends. It also found coal blocking a science line and
the chest it came from. Loaders, linked belts and stacked items on belts were not tried.

Deliveries to the character (0.1.108) ran in the headless engine: robots brought 30 items, a request
for more than the network held ended as short, and no request was left behind. Requests without
robots or out of delivery range were refused with the reason. A full inventory, other qualities and
walking away during a delivery were not tried.

Death and return (0.1.109) ran in the headless engine: a killed character came back after ten
seconds, reports kept working meanwhile, and mining the body returned every item. A death while
travelling was only tried against the stand-in.

Vulcanus (0.1.116) in the headless engine: an exact drop landed on its spot, the AI character rode
a rocket from a silo there back to the platform and landed on Nauvis, and after dying on Vulcanus
it returned to Nauvis while its items stayed in the body. The platform was moved between the planets
by the test, not flown. The demolisher report matched the engine's own territories. That server has
no player, so the test stood in for explored land; the real map check runs only in a normal game.

Pole wiring (0.1.110) ran in the headless engine. Poles from blueprint text without wires came up
unconnected, which reproduces the fault. They were connected afterwards, wires given to ghosts were
there once robots had built them, and a power switch was not bridged. Wiring inside apply_plan needs
a map that a player has seen, so the engine check for it runs only with a real save.

The research queue (0.1.111) was changed in the headless engine: a technology was put first while the
one before it kept its progress, one was taken out, and refusals named the real reason.

Since 0.1.112 the save and reload check also runs on GitHub. It had compared the character with one
that an earlier check had killed, which only showed on a real save.

Rails (0.1.113) have their own GitHub job, `--only-rail`. In the headless engine every kind of piece was
built at its planned coordinates, a 2 by 2 block grid was complete, robots built and fuelled a train,
the train hauled ore between two stations, four trains shared a loop without getting stuck, and the
report named a gap, a loose signal, a train without a way and one without fuel. These checks build
blueprints directly, because `apply_plan` needs a map that a player has joined.

## On GitHub

`.github/workflows/check.yml` runs the Python and Lua tests on Linux and Windows.
`.github/workflows/engine.yml` downloads the free headless Factorio server, creates a new
Space Age map, and runs the engine and space checks on it. The engine never reveals the map
until a player has joined, so on a new map it skips remote settings, plans and sites. Adding
an empty starter save as `tests/fixtures/ci-map.zip` runs those too. It never sees a real save, so run
the checks on a copy of your own save too before installing a new version.

## Reproduce

```powershell
uv sync --frozen
uv run ruff check .
uv run ruff format --check .
uv run python -m unittest discover -s tests -p 'test_*.py'
uv run python scripts/verify_engine.py --factorio 'D:\path\Factorio.exe' --save 'D:\saves\world.zip' --mods 'D:\path\mods'
```

The engine runner copies both save and mods into a new ignored `.runtime/verify-*`
directory, binds the temporary server only to loopback, and stops its own subprocess
at the end. It creates a separate verification surface, supplies fixture items there,
and uses administrative Lua only to prepare fixtures and independently inspect results.
Those preparations are test setup, not ordinary gameplay tool behavior. The source
save is never used as the engine's write target. Reports and logs remain local.

## Boundaries

These results do not establish reliable autonomous combat, a complete factory
assignment, visual client-side multiplayer join behavior, or universal compatibility
with every mod and mechanic. The rail tools expose actual topology and native
blueprint placement; they do not by themselves certify throughput, signaling design
or deadlock freedom of an arbitrary proposed network.

The source-mod engine suite is distinct from launcher/ZIP checks. Hosted CI runs
Python checks and packaging on Windows, Linux and macOS; it does not run the
proprietary game binary. The Unix process test launches a small fixture executable
that consumes the generated configuration, not Factorio. Linux/macOS gameplay and
native game shutdown on those platforms have not been verified. A passed local
engine suite must not be reported as a hosted engine run.
