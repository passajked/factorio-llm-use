# ruff: noqa: E501 -- the embedded Lua reads better on longer lines
"""Rail checks for verify_engine.py. They run on its copy of the save, never on the real one."""

from __future__ import annotations

import json
import time

NAME = "llm-use-rails"


def check_rail(mcp, lua, check):
    problems = []
    where = {"surface": NAME}

    def fact(name, value):
        print(f"FACT {name}: {json.dumps(value)[:3000]}", flush=True)

    def wait(read, done, seconds, what):
        deadline = time.monotonic() + seconds
        while True:
            value = read()
            if done(value):
                return value
            if time.monotonic() > deadline:
                raise AssertionError(f"Timed out waiting for {what}: {json.dumps(value)[:1500]}")
            time.sleep(0.5)

    def report(**arguments):
        return mcp.tool("rail_report", **where, **arguments)

    def build(kind, x, y, **options):
        """Build a piece as the game builds blueprints, then turn its ghosts into the real thing."""
        kit = mcp.tool("rail_kit", kind=kind, origin={"x": x, "y": y}, **options)
        part = kit["component"]
        plan = mcp.tool("create_plan", components=[part], **where)
        assert plan["components"][0]["bounds"] == kit["bounds"], (kit["bounds"], plan)
        data = mcp.tool("export_blueprint", ref=part["ref"])["data"]
        wanted = mcp.tool("inspect_blueprint", ref=part["ref"], include_entities=True)
        want = sorted(
            [e["name"], e["position"]["x"], e["position"]["y"]] for e in wanted["entities"]
        )
        spot = part["position"]
        made = lua(f"""local s=game.surfaces['{NAME}'] local inv=game.create_inventory(1) local b=inv[1]
b.set_stack{{name='blueprint'}} b.import_stack('{data}')
local ghosts=b.build_blueprint{{surface=s,force='player',position={{{spot["x"]},{spot["y"]}}},build_mode=defines.build_mode.forced}}
inv.destroy() local out={{}}
for _,g in pairs(ghosts) do out[#out+1]={{g.ghost_name,g.position.x,g.position.y}} end
for pass=1,3 do for _,g in pairs(ghosts) do if g.valid then g.silent_revive() end end end
local left={{}} for _,g in pairs(ghosts) do if g.valid then left[#left+1]=g.ghost_name end end
rcon.print(helpers.table_to_json({{ghosts=out,left=left}}))""")
        got = sorted(made["ghosts"])
        fact(
            f"{kind} counts",
            [
                kit["counts"],
                len(want),
                len(got),
                made["left"][:5] if made["left"] else 0,
                kit["stops"],
            ],
        )
        missing = [w for w in want if w not in got]
        if missing:
            fact("missing", missing[:12])
            fact("extra", [g for g in got if g not in want][:12])
        return kit, missing, made["left"]

    def setup():
        lua(f"""game.speed=8 local f=game.forces.player
local s=game.create_surface('{NAME}',{{width=700,height=700,autoplace_controls={{}}}})
s.request_to_generate_chunks({{0,0}},9) s.force_generate_chunk_requests()
for _,e in pairs(s.find_entities()) do e.destroy() end
local t={{}} for x=-280,279 do for y=-280,279 do t[#t+1]={{name='grass-1',position={{x,y}}}} end end s.set_tiles(t)
for _,n in pairs{{'railway','automated-rail-transportation','fast-inserter'}} do if f.technologies[n] then f.technologies[n].researched=true end end
f.chart(s,{{{{-280,-280}},{{279,279}}}}) rcon.print('{{}}')""")

    def pieces():
        exits = [{"column": 0, "row": 0, "side": "north"}]
        for kind, x, y, options in (
            ("grid", 0, 0, {"exits": exits}),
            (
                "block_station",
                0,
                0,
                {
                    "side": "west",
                    "lanes": 2,
                    "station_names": ["Load A", "Load B"],
                    "equip": "load",
                },
            ),
            (
                "block_station",
                0,
                0,
                {"side": "east", "lanes": 2, "station_name": "Drop", "equip": "unload"},
            ),
            ("line", 0, -18, {"direction": "north", "length": 100}),
            ("terminal", 0, -118, {"direction": "north", "station_name": "Mine", "lanes": 2}),
        ):
            _, missing, left = build(kind, x, y, **options)
            if missing or left:
                problems.append(f"{kind}: {len(missing)} missing, {left}")

    def clean():
        seen = report()
        fact("report", seen)
        assert seen["problem_count"] == 0 and seen["open_end_count"] == 0, seen
        assert len(seen["networks"]) == 1 and len(seen["stations"]) == 6, seen
        check("grid, stations, line and terminal fit together, and every station is reachable")

    def crossings():
        """A 2 x 2 grid has every kind of junction; each block's station must reach all others."""
        parts = [("grid", -240, -100, {"columns": 2, "rows": 2, "roboports": False})]
        for i in range(2):
            for j in range(2):
                for side in ("west", "east"):
                    parts.append(
                        (
                            "block_station",
                            -240 + 96 * i,
                            -100 + 96 * j,
                            {"side": side, "station_name": f"{side} {i}{j}"},
                        )
                    )
        for kind, x, y, options in parts:
            _, missing, left = build(kind, x, y, **options)
            assert not missing and not left, (kind, missing[:5], left)
        seen = report(
            area={"left_top": {"x": -250, "y": -110}, "right_bottom": {"x": -30, "y": 110}}
        )
        fact(
            "2x2", [seen["rails"], seen["problems"], seen["open_end_count"], len(seen["stations"])]
        )
        assert seen["problem_count"] == 0 and seen["open_end_count"] == 0, seen["problems"]
        check("a 2 by 2 grid with every kind of junction is complete")

    def power():
        lua(f"""local s=game.surfaces['{NAME}']
s.create_entity{{name='substation',position={{27,28}},force='player'}}
local e=s.create_entity{{name='electric-energy-interface',position={{27,31}},force='player'}} e.electric_buffer_size=1e9 e.power_production=1e7
for _,c in pairs(s.find_entities_filtered{{name='steel-chest'}}) do
if c.position.x>28 and c.position.x<46 then c.insert{{name='iron-ore',count=2000}} end end
rcon.print('{{}}')""")
        time.sleep(1)
        wired = mcp.tool(
            "wire_poles",
            area={"left_top": {"x": -20, "y": -20}, "right_bottom": {"x": 120, "y": 120}},
            **where,
        )
        assert wired["networks"] == 1, wired

    def robots_build_train():
        lua(f"""local s=game.surfaces['{NAME}'] local p=s.find_entities_filtered{{name='roboport',position={{24,24}},radius=3}}[1]
p.insert{{name='construction-robot',count=20}}
local c=s.create_entity{{name='storage-chest',position={{20.5,30.5}},force='player'}}
c.insert{{name='locomotive',count=3}} c.insert{{name='cargo-wagon',count=12}} c.insert{{name='coal',count=200}} rcon.print('{{}}')""")
        kit = mcp.tool(
            "rail_kit", kind="train", origin={"x": 41, "y": 77}, direction="south", fuel_count=10
        )
        part = kit["component"]
        data = mcp.tool("export_blueprint", ref=part["ref"])["data"]
        spot = part["position"]
        made = lua(f"""local s=game.surfaces['{NAME}'] local inv=game.create_inventory(1) local b=inv[1]
b.set_stack{{name='blueprint'}} b.import_stack('{data}')
local ghosts=b.build_blueprint{{surface=s,force='player',position={{{spot["x"]},{spot["y"]}}},raise_built=true}}
inv.destroy() local out={{}} for _,g in pairs(ghosts) do out[#out+1]={{g.ghost_name,g.position.x,g.position.y,g.orientation}} end
rcon.print(helpers.table_to_json(out))""")
        fact("train ghosts", [kit["component"], made])

        def ready():
            return mcp.tool("trains", surface=NAME)["trains"]

        fact(
            "robot train",
            wait(
                ready,
                lambda t: (
                    len(t) == 1
                    and len(t[0]["carriages"]) == 2
                    and t[0]["carriages"]["cargo-wagon"] == 4
                    and t[0]["fuel_items"] >= 10
                ),
                60,
                "the robots' train",
            ),
        )
        check("robots build and fuel a train from a blueprint")

    def haul():
        train = mcp.tool("trains", surface=NAME)["trains"][0]
        schedule = {
            "current": 1,
            "records": [
                {"station": "Load B", "wait_conditions": [{"type": "full"}]},
                {"station": "Drop", "wait_conditions": [{"type": "empty"}]},
            ],
        }
        refuel = [
            {
                "name": "Refuel",
                "conditions": [
                    {
                        "type": "fuel_item_count_any",
                        "condition": {
                            "first_signal": {"type": "item", "name": "coal"},
                            "comparator": "<",
                            "constant": 2,
                        },
                    }
                ],
                "targets": [
                    {"station": "Mine", "wait_conditions": [{"type": "time", "ticks": 60}]}
                ],
            }
        ]
        now = mcp.tool(
            "trains",
            train_id=train["id"],
            group="Ore",
            schedule=schedule,
            interrupts=refuel,
            manual_mode=False,
        )["trains"][0]
        fact("started", now)
        assert now["group"] == "Ore" and len(now["interrupts"]) == 1, now

        def at(name):
            def read():
                return mcp.tool("trains", surface=NAME)["trains"][0]

            return wait(
                read,
                lambda t: t["state"] == "wait_station" and t["station"] == name,
                90,
                f"arrival at {name}",
            )

        fact("at load", at("Load B"))
        gone = at("Drop")
        fact("at drop", gone)
        assert gone["cargo"].get("iron-ore", 0) > 6000, gone
        at("Load B")
        got = lua(
            f"""local n=0 for _,c in pairs(game.surfaces['{NAME}'].find_entities_filtered{{name='steel-chest',area={{{{50,0}},{{70,100}}}}}}) do n=n+c.get_item_count('iron-ore') end rcon.print(helpers.table_to_json({{ore=n}}))"""
        )
        fact("delivered", got)
        assert got["ore"] == 8000, got
        check("a train loads, hauls, unloads and returns, and keeps its group")

    def traffic():
        """Several trains share the loop for a while. None may get stuck."""
        lua(f"""local s=game.surfaces['{NAME}'] for _,c in pairs(s.find_entities_filtered{{name='steel-chest'}}) do c.clear_items_inside() end
for _,i in pairs(s.find_entities_filtered{{name='fast-inserter'}}) do i.destroy() end
for _,c in pairs(s.find_entities_filtered{{type={{'locomotive','cargo-wagon'}}}}) do c.destroy() end rcon.print('{{}}')""")
        for x, y, direction in (
            (33, 77, "south"),
            (29, -187, "north"),
            (37, -187, "north"),
            (55, 19, "north"),
        ):
            build("train", x, y, direction=direction)
        lua(
            f"""for _,l in pairs(game.surfaces['{NAME}'].find_entities_filtered{{name='locomotive'}}) do l.get_fuel_inventory().insert{{name='coal',count=100}} end rcon.print('{{}}')"""
        )
        found = mcp.tool("trains", surface=NAME)["trains"]
        assert len(found) == 4, found
        rest = [{"type": "time", "ticks": 120}]
        records = [{"station": n, "wait_conditions": rest} for n in ("Mine", "Load A", "Drop")]
        for train in found:
            mcp.tool(
                "trains", train_id=train["id"], schedule={"records": records}, manual_mode=False
            )
        visits = {t["id"]: [] for t in found}
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            for t in mcp.tool("trains", surface=NAME)["trains"]:
                seen = visits[t["id"]]
                if t.get("station") and (not seen or seen[-1] != t["station"]):
                    seen.append(t["station"])
            time.sleep(0.2)
        fact("visits", {k: len(v) for k, v in visits.items()})
        seen = report()
        assert not [p for p in seen["problems"] if "train" in p], seen["problems"]
        assert all(len(v) >= 5 for v in visits.values()), visits
        check("four trains share the loop without getting stuck")

    def broken():
        lua(f"""local s=game.surfaces['{NAME}'] for _,r in pairs(s.find_entities_filtered{{name='straight-rail',area={{{{60,1}},{{64,5}}}}}}) do r.destroy() end
local l=s.find_entities_filtered{{name='locomotive'}} l[1].get_fuel_inventory().clear() l[1].burner.currently_burning=nil
s.create_entity{{name='rail-signal',position={{10.5,40.5}},force='player'}} rcon.print('{{}}')""")

        def read():
            return report()["problems"]

        def complete(found):
            text = json.dumps(found)
            return all(
                w in text
                for w in (
                    "with a gap",
                    "Signal without track",
                    "no track leads there",
                    "has no fuel",
                    "going forward",
                )
            )

        found = wait(read, complete, 40, "all faults in the report")
        gap = found[0]
        assert {gap["from"]["x"], gap["to"]["x"]} == {60, 64}, gap
        check("the report names a gap, a loose signal, and trains without a way or fuel")

    def settings():
        stop = report()["stations"][0]
        for given, limit in (("3", 3), ("nil", None)):
            lua(f"""local t=game.train_manager.get_train_stops{{surface='{NAME}'}}
for _,e in pairs(t) do if e.unit_number=={stop["unit_number"]} then e.trains_limit={given} end end rcon.print('{{}}')""")
            assert report()["stations"][0].get("train_limit") == limit, report()["stations"][0]
        lua(
            f"""for _,e in pairs(game.train_manager.get_train_stops{{surface='{NAME}'}}) do e.trains_limit=1 end rcon.print('{{}}')"""
        )
        check("station train limits are read back")

    for part in (
        setup,
        pieces,
        clean,
        crossings,
        settings,
        power,
        robots_build_train,
        haul,
        traffic,
        broken,
    ):
        try:
            part()
        except Exception as exc:
            problems.append(f"{part.__name__}: {type(exc).__name__}: {exc}")
            print("FAIL " + problems[-1][:3000], flush=True)
    assert not problems, " | ".join(problems)
