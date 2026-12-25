"""Real MCP/engine checks on an isolated copy. Never point the engine at the source save."""

from __future__ import annotations

import argparse
import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import zlib
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from verify_rail import check_rail
from verify_space import check_space

from factorio_llm_use.bridge import Bridge

PROJECT = Path(__file__).resolve().parents[1]


class McpClient:
    def __init__(self, password: str | None, port: int, root: Path, program=None, extra_env=None):
        env = dict(os.environ, FACTORIO_RCON_PORT=str(port))
        env.pop("FACTORIO_RCON_PASSWORD", None)
        if password:
            env["FACTORIO_RCON_PASSWORD"] = password
        env.update(extra_env or {})
        self.error_file = (root / "mcp.log").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            program or [sys.executable, "-m", "factorio_llm_use.server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.error_file,
            text=True,
            encoding="utf-8",
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.messages: queue.Queue = queue.Queue()
        self.serial = 0
        threading.Thread(target=self._read, daemon=True).start()
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "factorio-llm-use-engine-check", "version": "0.1.116"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _read(self):
        assert self.process.stdout
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except ValueError:
                pass

    def _send(self, value):
        assert self.process.stdin
        self.process.stdin.write(json.dumps(value) + "\n")
        self.process.stdin.flush()

    def request(self, method, params):
        self.serial += 1
        self._send({"jsonrpc": "2.0", "id": self.serial, "method": method, "params": params})
        deadline = time.monotonic() + 25
        while True:
            response = self.messages.get(timeout=max(0.1, deadline - time.monotonic()))
            if response.get("id") == self.serial:
                if "error" in response:
                    raise RuntimeError(response["error"])
                return response["result"]

    def tool(self, tool_name, **arguments):
        result = self.request("tools/call", {"name": tool_name, "arguments": arguments})
        text = "".join(part.get("text", "") for part in result.get("content", []))
        if result.get("isError"):
            raise RuntimeError(text)
        value = json.loads(text)
        if not value.get("ok", True):
            raise RuntimeError(value)
        return value.get("result", value)

    def close(self):
        assert self.process.stdin
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)
        self.error_file.close()


def check_robots(mcp, lua, check, mapped=True):
    """Remote settings, robot orders and waiting, on a second surface far from the character."""
    name = "llm-use-robots"
    # The last entities stand well outside character reach; the character stays where it is.
    ids = lua(f"""local a=remote.call('factorio_llm_use','get_agent')
local s=game.create_surface('{name}',{{width=192,height=192,autoplace_controls={{}}}})
s.request_to_generate_chunks({{0,0}},2) s.force_generate_chunk_requests()
for _,e in pairs(s.find_entities()) do e.destroy() end
local tiles={{}} for x=-64,63 do for y=-64,63 do tiles[#tiles+1]={{name='grass-1',position={{x,y}}}} end end
s.set_tiles(tiles) a.force.chart(s,{{{{-64,-64}},{{63,63}}}})
local function make(n,x,y,f) return assert(s.create_entity{{name=n,position={{x,y}},force=f or a.force}},n) end
make('electric-energy-interface',-6,0) make('substation',-3,0) make('radar',-6.5,5.5)
local port=make('roboport',0,0) port.energy=port.electric_buffer_size
port.insert{{name='construction-robot',count=20}}
local store=make('storage-chest',4.5,0.5)
for n,c in pairs{{['steel-furnace']=5,['transport-belt']=50,['steel-chest']=5}} do store.insert{{name=n,count=c}} end
local out={{}}
out.chest=make('steel-chest',20.5,20.5).unit_number
out.inserter=make('inserter',22.5,20.5).unit_number
out.splitter=make('splitter',25,20.5).unit_number
out.assembler=make('assembling-machine-2',30.5,20.5).unit_number
make('stone-furnace',10,-10) make('stone-furnace',13,-10)
make('big-rock',10,10,'neutral') make('big-rock',-10,-10,'neutral')
for x=0,5 do make('transport-belt',40.5+x,40.5) end
rcon.print(helpers.table_to_json(out))""")

    def area(x1, y1, x2, y2):
        return {"left_top": {"x": x1, "y": y1}, "right_bottom": {"x": x2, "y": y2}}

    where = {"surface": name}
    # Observing first is also what makes unit numbers usable: the game cannot look most up.
    seen = mcp.tool("observe", position={"x": 25, "y": 20}, radius=10, **where)
    known = {e["unit_number"] for e in seen["entities"] if e.get("unit_number")}
    check("entities out of reach can be observed", set(ids.values()) <= known)

    def settings(key, **values):
        return mcp.tool("configure_entity", unit_number=ids[key], **values).get("settings") or {}

    def slot_limit():
        check("remote chest slot limit", settings("chest", slot_limit=3).get("slot_limit") == 3)
        check("slot limit can be removed", "slot_limit" not in settings("chest", slot_limit=-1))

    def inserter_filters():
        got = settings("inserter", filters=["iron-plate", "copper-plate"], filter_mode="blacklist")
        check(
            "remote inserter filters",
            [f["name"] for f in got["filters"]] == ["iron-plate", "copper-plate"]
            and got["use_filters"]
            and got["filter_mode"] == "blacklist",
        )
        check(
            "inserter filters can be cleared", not settings("inserter", filters=[])["use_filters"]
        )

    def splitter():
        got = settings("splitter", splitter_filter="iron-plate", splitter_output_priority="left")
        check(
            "remote splitter filter and priority",
            got["splitter_filter"] == "iron-plate" and got["splitter_output_priority"] == "left",
        )
        got = settings("splitter", splitter_filter="")
        check("splitter filter can be cleared", "splitter_filter" not in got)

    def recipe():
        mcp.tool("configure_entity", unit_number=ids["assembler"], recipe="iron-gear-wheel")
        lua(f"""local e=game.surfaces['{name}'].find_entity('assembling-machine-2',{{30.5,20.5}})
    e.insert{{name='iron-plate',count=4}} rcon.print('{{}}')""")
        mcp.tool("configure_entity", unit_number=ids["assembler"], recipe="copper-cable")
        kept = lua(f"""local n=0 for _,e in pairs(game.surfaces['{name}'].find_entities_filtered{{
    type='item-entity'}}) do if e.stack.name=='iron-plate' then n=n+e.stack.count end end
    rcon.print(helpers.table_to_json({{count=n}}))""")
        check("remote recipe change keeps the ingredients", kept["count"] == 4)

    def removal():
        mcp.tool("robot_deconstruct", area=area(-14, -14, -6, -6), nature=True, **where)
        waited = mcp.tool(
            "wait_for",
            condition="construction",
            area=area(-14, -14, -6, -6),
            timeout_seconds=20,
            stall_seconds=20,
            **where,
        )
        check("robots remove a rock on request", waited["reason"] == "done")

    def upgrade():
        marked = mcp.tool(
            "robot_upgrade",
            area=area(5, -15, 18, -5),
            names=["stone-furnace"],
            upgrade_to="steel-furnace",
            **where,
        )
        check("upgrade order sees the network's stock", marked["item_in_network"] >= 2)
        waited = mcp.tool(
            "wait_for",
            condition="construction",
            area=area(5, -15, 18, -5),
            timeout_seconds=20,
            stall_seconds=20,
            **where,
        )
        count = lua(f"""rcon.print(helpers.table_to_json({{n=game.surfaces['{name}'].
    count_entities_filtered{{name='steel-furnace'}}}}))""")
        check("robots upgrade furnaces", waited["reason"] == "done" and count["n"] == 2)

    def modules():
        lua(f"""local s=game.surfaces['{name}'] local f=remote.call('factorio_llm_use','get_agent').force
s.create_entity{{name='lab',position={{-15.5,-20.5}},force=f}}
local gears=s.create_entity{{name='assembling-machine-2',position={{-20.5,-20.5}},force=f}}
gears.set_recipe('iron-gear-wheel')
local chests=s.create_entity{{name='assembling-machine-2',position={{-25.5,-20.5}},force=f}}
chests.set_recipe('iron-chest')
local store=s.find_entity('storage-chest',{{4.5,0.5}})
store.insert{{name='productivity-module',count=8}} store.insert{{name='speed-module',count=8}}
rcon.print('{{}}')""")
        spot = area(-28, -23, -13, -18)

        def held():
            return lua(f"""local r={{}} for _,e in pairs(game.surfaces['{name}'].find_entities_filtered{{
area={{{{-28,-23}},{{-13,-18}}}},type={{'lab','assembling-machine'}}}}) do local n={{}}
for _,m in pairs(e.get_module_inventory().get_contents()) do n[m.name]=m.count end
r[tostring(e.position.x)]=n end rcon.print(helpers.table_to_json(r))""")

        def order(layout, **options):
            done = mcp.tool("robot_modules", modules=layout, area=spot, **options, **where)
            left = mcp.tool(
                "wait_for",
                condition="construction",
                area=spot,
                timeout_seconds=20,
                stall_seconds=20,
                **where,
            )
            assert left["reason"] == "done", (done, left)
            return done, held()

        machines = ["lab", "assembling-machine-2"]
        done, now = order(["productivity-module"], names=machines)
        # Iron chests are not an intermediate product, so the game forbids productivity there.
        assert done["marked"] == 2 and done["refused"] == 1, done
        assert now["-15.5"] == {"productivity-module": 2}, now
        assert now["-20.5"] == {"productivity-module": 2} and not now["-25.5"], now
        check("robots deliver modules, and forbidden ones are refused")
        mixed = [{"name": "speed-module", "count": 1}, "productivity-module"]
        done, now = order(mixed, types=["lab"])
        assert now["-15.5"] == {"speed-module": 1, "productivity-module": 1}, (done, now)
        assert (
            mcp.tool("robot_modules", modules=mixed, area=spot, types=["lab"], **where)[
                "already_right"
            ]
            == 1
        )
        check("robots swap single modules and leave right ones alone")
        done, now = order([], names=machines)
        assert not any(now.values()), (done, now)
        # The machine is done before the robots have flown the old modules back to storage.
        deadline = time.monotonic() + 15
        while True:
            stock = mcp.tool("item_stock", items=["productivity-module", "speed-module"], **where)
            totals = {i["name"]: i["total"] for i in stock["items"]}
            if totals == {"productivity-module": 8, "speed-module": 8}:
                break
            assert time.monotonic() < deadline, stock
            time.sleep(0.5)
        check("robots take modules out and none are lost")

    def mines():
        """Compare the report with what drills and a pumpjack really take out of the ground."""
        lua(f"""local s=game.surfaces['{name}'] local f=remote.call('factorio_llm_use','get_agent').force
local function make(n,x,y,o) local p={{name=n,position={{x,y}},force=f}}
for k,v in pairs(o or {{}}) do p[k]=v end return assert(s.create_entity(p),n) end
for x=0,7 do for y=0,4 do make('iron-ore',-49.5+x,40.5+y,{{amount=500,force='neutral'}}) end end
make('electric-energy-interface',-40,36) make('substation',-40,40)
for _,x in pairs{{-47.5,-44.5}} do local d=make('electric-mining-drill',x,42.5)
make('steel-chest',d.drop_position.x,d.drop_position.y) end
local oil=make('crude-oil',-35.5,45.5,{{amount=1500000,force='neutral'}}) oil.amount=310000
make('pumpjack',-35.5,45.5) rcon.print('{{}}')""")
        time.sleep(1)

        def ground():
            return lua(f"""local s=game.surfaces['{name}'] local n=0
for _,e in pairs(s.find_entities_filtered{{name='iron-ore'}}) do n=n+e.amount end
local o=s.find_entities_filtered{{name='crude-oil'}}[1]
rcon.print(helpers.table_to_json({{tick=game.tick,ore=n,oil=o.amount,initial=o.initial_amount,
least=o.prototype.minimum_resource_amount}}))""")

        before = ground()
        report = mcp.tool("mine_report", **where)
        rows = {r["resource"]: r for r in report["mines"]}
        iron, oil = rows["iron-ore"], rows["crude-oil"]
        print("INFO mines:", json.dumps(iron), json.dumps(oil), flush=True)
        assert iron["drills"] == 2 and iron["ore_left"] == before["ore"], (iron, before)

        def run(ticks):
            """Let the game run fast for this many ticks and return the ground before and after."""
            first = ground()
            lua("game.speed=20 rcon.print('{}')")
            try:
                deadline = time.monotonic() + 20
                last = ground()
                while last["tick"] - first["tick"] < ticks and time.monotonic() < deadline:
                    time.sleep(0.1)
                    last = ground()
            finally:
                lua("game.speed=1 rcon.print('{}')")
            print("INFO ground:", json.dumps([first, last]), flush=True)
            return first, last, (last["tick"] - first["tick"]) / 3600

        first, last, minutes = run(1800)
        taken = (first["ore"] - last["ore"]) / minutes
        predicted = iron["ore_left"] / iron["hours_at_full_speed"] / 60
        assert abs(taken - predicted) / predicted < 0.1, (taken, predicted)
        check("ore runs out as fast as the report says")
        lost = (first["oil"] - last["oil"]) / minutes
        predicted = oil["yield_points_lost_per_hour"] / 100 * 300000 / 60
        assert abs(lost - predicted) / predicted < 0.1, (lost, predicted)
        check("oil loses yield as fast as the report says")
        # Now just above the reported floor: the engine has to stop exactly there.
        floor = oil["floor_yield_percent"] / 100 * 300000
        lua(f"""local s=game.surfaces['{name}']
s.find_entities_filtered{{name='crude-oil'}}[1].amount={floor + 50:.0f} rcon.print('{{}}')""")
        first, last, minutes = run(1200)
        assert last["oil"] == floor, (last, floor)
        check("oil stops falling at the reported floor")

    def belts():
        """Trace real belts and compare with where items really end up."""
        lua(f"""local s=game.surfaces['{name}'] local f=remote.call('factorio_llm_use','get_agent').force
local east,south=defines.direction.east,defines.direction.south
local function make(n,x,y,o) local p={{name=n,position={{x,y}},force=f}}
for k,v in pairs(o or {{}}) do p[k]=v end return assert(s.create_entity(p),n) end
for x=-19.5,-10.5 do make('transport-belt',x,55.5,{{direction=east}}) end
make('transport-belt',-15.5,53.5,{{direction=south}}) make('transport-belt',-15.5,54.5,{{direction=south}})
make('underground-belt',-9.5,55.5,{{direction=east,type='input'}})
make('underground-belt',-5.5,55.5,{{direction=east,type='output'}})
make('splitter',-4.5,56,{{direction=east}})
for x=-3.5,1.5 do make('transport-belt',x,55.5,{{direction=east}}) end
for x=-3.5,-1.5 do make('transport-belt',x,56.5,{{direction=east}}) end
make('transport-belt',-0.5,56.5,{{direction=south}})
for y=57.5,61.5 do make('transport-belt',-0.5,y,{{direction=south}}) end
for x=8.5,10.5 do make('transport-belt',x,55.5,{{direction=east}}) end
make('splitter',11.5,56,{{direction=east}}) make('splitter',12.5,55,{{direction=east}})
for x=13.5,16.5 do for y=54.5,55.5 do make('transport-belt',x,y,{{direction=east}}) end end
for y=58.5,56.5,-1 do make('transport-belt',12.5,y,{{direction=defines.direction.north}}) end
-- Two belts that side-load an underground entrance and an exit: each lets one lane in.
for i,y in pairs{{47.5,49.5}} do for x=8.5,10.5 do make('transport-belt',x,y,{{direction=east}}) end end
make('underground-belt',11.5,47.5,{{direction=south,type='input'}})
make('underground-belt',11.5,49.5,{{direction=south,type='output'}})
for y=50.5,52.5 do make('transport-belt',11.5,y,{{direction=south}}) end
make('electric-energy-interface',-10,48) make('substation',-12,51) make('substation',3,51)
-- An inserter's direction points at what it picks up from.
make('inserter',-1.5,54.5,{{direction=south}}) make('lab',-1.5,52.5)
make('inserter',0.5,59.5,{{direction=defines.direction.west}}) make('stone-furnace',2,59)
make('steel-chest',-19.5,53.5) make('inserter',-19.5,54.5,{{direction=defines.direction.north}})
make('steel-chest',-15.5,51.5) make('inserter',-15.5,52.5,{{direction=defines.direction.north}})
rcon.print('{{}}')""")

        def raw():
            return lua(f"""local s,out=game.surfaces['{name}'],{{}}
for _,e in pairs(s.find_entities_filtered{{type={{'transport-belt','underground-belt','splitter'}},
area={{{{-20,47}},{{18,63}}}}}}) do for i=1,e.get_max_transport_line_index() do
local l,to=e.get_transport_line(i),{{}}
for _,o in pairs(l.output_lines) do to[#to+1]=o.owner.position.x..','..o.owner.position.y..'#'..o.index end
local have={{}} for _,c in pairs(l.get_contents()) do have[c.name]=c.count end
out[#out+1]={{at=e.position.x..','..e.position.y..'#'..i,x=e.position.x,y=e.position.y,i=i,
len=l.line_length,to=to,have=have}} end end rcon.print(helpers.table_to_json(out))""")

        def run(seconds):
            lua("game.speed=10 rcon.print('{}')")
            time.sleep(seconds)
            lua("game.speed=1 rcon.print('{}')")
            time.sleep(0.2)

        def empty():
            lua(f"""for _,e in pairs(game.surfaces['{name}'].find_entities_filtered{{
type={{'transport-belt','underground-belt','splitter'}},area={{{{-20,47}},{{18,63}}}}}}) do
for i=1,e.get_max_transport_line_index() do e.get_transport_line(i).clear() end end rcon.print('{{}}')""")

        # Marker items that no machine takes show where each lane really ends.
        def trace(x, y=55.5):
            start = {"position": {"x": x, "y": y}, "surface": where["surface"]}
            for lane, item in ((1, "iron-gear-wheel"), (2, "copper-cable")):
                empty()
                lua(f"""local b=game.surfaces['{name}'].find_entity('transport-belt',{{{x},{y}}})
local l=b.get_transport_line({lane}) for i=0,3 do l.insert_at(i*0.25,{{name='{item}'}}) end
rcon.print('{{}}')""")
                side = "left" if lane == 1 else "right"
                before = mcp.tool("read_belt", **start)["lanes"]
                assert [i["item"] for i in before[side]["here"]] == [item], before[side]
                assert not before["right" if lane == 1 else "left"]["here"], before
                run(3)
                report = mcp.tool("read_belt", **start)
                real = {
                    (r["x"], r["y"], "left" if r["i"] % 2 else "right")
                    for r in raw()
                    if item in r["have"]
                }
                for moment in (before, report["lanes"]):
                    told = {
                        (e["position"]["x"], e["position"]["y"], e["lane"])
                        for e in moment[side]["goes_to"]["ends"]
                    }
                    assert real == told, (x, y, side, sorted(real), sorted(told))
                assert not report["problems"], report["problems"]

        trace(-18.5)
        check("items end up on the belts and lanes that the trace names")
        trace(8.5)
        check("the trace holds for chained splitters and side-loading exits")
        trace(8.5, 47.5)
        trace(8.5, 49.5)
        check("the trace knows which lane an underground belt lets in from the side")
        start = {"position": {"x": -18.5, "y": 55.5}, "surface": where["surface"]}
        empty()
        # Coal side-loaded onto a science line, as happened in a real factory.
        lua(f"""local s=game.surfaces['{name}']
s.find_entity('steel-chest',{{-19.5,53.5}}).insert{{name='automation-science-pack',count=1000}}
s.find_entity('steel-chest',{{-15.5,51.5}}).insert{{name='coal',count=1000}} rcon.print('{{}}')""")
        run(12)
        report = mcp.tool("read_belt", **start)
        print("INFO blocked belt:", json.dumps(report), flush=True)
        lanes = report["lanes"]
        assert [i["item"] for i in lanes["right"]["here"]] == ["automation-science-pack"], lanes
        science = lanes["right"]["comes_from"]["put_on_by"][0]
        assert science["gives"] == ["automation-science-pack"], science
        takers = {t["machine"]: t["takes"] for t in lanes["left"]["goes_to"]["takers"]}
        assert set(takers) == {"lab", "stone-furnace"}, takers
        joined = lanes["left"]["goes_to"]["side_belts"]
        assert [(j["position"], j["onto_lane"]) for j in joined] == [
            ({"x": -15.5, "y": 54.5}, "left")
        ], joined
        assert not lanes["right"]["goes_to"]["side_belts"], lanes["right"]
        coal = [p for p in report["problems"] if p["item"] == "coal"]
        assert coal and coal[0]["lanes"] == ["left"] and coal[0]["lane_full_there"], report[
            "problems"
        ]
        assert coal[0]["put_on_by"][0]["at"] == [{"x": -15.5, "y": 51.5}], coal
        assert coal[0]["farthest"]["y"] == 55.5, coal
        check("coal blocking a science line is found, with the chest it comes from")

    def deliveries():
        """Logistic robots bring items to the character, and every request ends."""
        lua(f"""local s=game.surfaces['{name}'] local a=remote.call('factorio_llm_use','get_agent')
a.force.technologies['logistic-robotics'].researched=true
s.find_entity('storage-chest',{{4.5,0.5}}).insert{{name='iron-gear-wheel',count=60}}
rcon.print('{{}}')""")
        home = lua("""local a=remote.call('factorio_llm_use','get_agent')
rcon.print(helpers.table_to_json({surface=a.surface.name,x=a.position.x,y=a.position.y}))""")

        def put(surface, x, y):
            lua(f"""local a=remote.call('factorio_llm_use','get_agent')
assert(a.teleport({{{x},{y}}},game.surfaces['{surface}'])) rcon.print('{{}}')""")

        def sections():
            return lua("""local a=remote.call('factorio_llm_use','get_agent')
rcon.print(helpers.table_to_json({n=a.get_requester_point().sections_count,
gears=a.get_item_count('iron-gear-wheel')}))""")

        def refused(words):
            try:
                mcp.tool("request_items", items=[{"name": "iron-gear-wheel", "count": 30}])
            except RuntimeError as exc:
                assert words in str(exc), exc
                return
            raise AssertionError(f"expected: {words}")

        try:
            put(name, 8, -6)
            refused("no logistic robots")
            lua(f"""game.surfaces['{name}'].find_entities_filtered{{type='roboport'}}[1].insert{{
name='logistic-robot',count=10}} rcon.print('{{}}')""")
            put(name, 40, -20)
            refused("Out of delivery range")
            check("requests that cannot work are refused with the reason")
            put(name, 8, -6)
            start = sections()["gears"]
            lua("game.speed=4 rcon.print('{}')")
            first = mcp.tool(
                "request_items", items=[{"name": "iron-gear-wheel", "count": start + 30}]
            )
            print("INFO delivery:", json.dumps(first), flush=True)
            assert first["reason"] == "done", first
            now = sections()
            assert now["gears"] >= start + 30 and now["n"] == 0, now
            check("logistic robots bring items to the character")
            more = mcp.tool(
                "request_items", items=[{"name": "iron-gear-wheel", "count": start + 500}]
            )
            print("INFO delivery:", json.dumps(more), flush=True)
            assert more["reason"] == "short" and more["missing"], more
            now = sections()
            assert now["n"] == 0 and now["gears"] >= start + 60, now
            time.sleep(1)
            assert sections()["gears"] == now["gears"]
            check("a request for too much brings what there is and then ends")
        finally:
            lua("game.speed=1 rcon.print('{}')")
            put(home["surface"], home["x"], home["y"])

    def respawn():
        """Kill the character: it must return by itself and get its things back from the body."""
        before = lua("""local a=remote.call('factorio_llm_use','get_agent')
a.get_main_inventory().clear() a.insert{name='iron-gear-wheel',count=70} a.insert{name='pipe',count=9}
local out={unit=a.unit_number,x=a.position.x,y=a.position.y}
a.die() rcon.print(helpers.table_to_json(out))""")
        try:
            mcp.tool("get_agent_status")
            raise AssertionError("a dead character answered")
        except RuntimeError as exc:
            print("INFO death:", str(exc)[-160:], flush=True)
            assert "It returns in" in str(exc), exc
        assert "machines" in json.dumps(mcp.tool("area_summary")), "no report without a character"
        check("a death is explained, and reports still work without a character")
        deadline = time.monotonic() + 25
        status = None
        while status is None and time.monotonic() < deadline:
            time.sleep(1)
            try:
                status = mcp.tool("get_agent_status")
            except RuntimeError:
                pass
        assert status and status["unit_number"] != before["unit"], status
        print("INFO respawn:", json.dumps(status), flush=True)
        death = status["last_death"]
        assert not status["inventory"] and death["body"], status
        assert abs(death["position"]["x"] - before["x"]) < 0.1, (death, before)
        check("the character returns by itself, with an empty inventory")
        body = death["body"]
        spot = {"x": body["position"]["x"], "y": body["position"]["y"]}
        assert len(death["items_in_body"]) == 2, death
        # The test character lives on a surface of its own; the new one starts on Nauvis.
        lua(f"""local a=remote.call('factorio_llm_use','get_agent')
assert(a.teleport({{{spot["x"] + 8},{spot["y"]}}},game.surfaces['{death["surface"]}']))
rcon.print('{{}}')""")
        mcp.tool("move_to", **spot, within=2, wait_seconds=30)
        got = mcp.tool("mine_entity", name=body["name"], position=spot, wait_seconds=20)
        status = mcp.tool("get_agent_status")
        print("INFO body:", json.dumps([got, status]), flush=True)
        held = {i["name"]: i["count"] for i in status["inventory"]}
        assert held == {"iron-gear-wheel": 70, "pipe": 9}, held
        assert "body" not in status["last_death"], status
        check("it gets everything back from its body")

    def tight_spots():
        """The character got wedged beside a machine once, and every walk said "No path"."""
        lua("""local a=remote.call('factorio_llm_use','get_agent')
home={position=a.position,surface=a.surface}
local s=game.create_surface('llm-use-gap',{width=96,height=96})
s.request_to_generate_chunks({0,0},1) s.force_generate_chunk_requests()
for _,e in pairs(s.find_entities()) do e.destroy() end
local t={} for x=-32,31 do for y=-32,31 do t[#t+1]={name='grass-1',position={x,y}} end end
s.set_tiles(t)
local function make(n,x,y,d) return assert(s.create_entity{name=n,position={x,y},direction=d,force=a.force},n) end
make('assembling-machine-2',-1.5,1.5) make('medium-electric-pole',0.5,0.5)
make('inserter',0.5,1.5,4) make('passive-provider-chest',1.5,1.5)
make('requester-chest',-4.5,1.5) make('inserter',-3.5,1.5,4)
for x=-1,1 do for y=-1,1 do if x~=0 or y~=0 then
make('assembling-machine-2',-18.5+3*x,-18.5+3*y) end end end
for x=16,20 do for y=16,20 do if x==16 or x==20 or y==16 or y==20 then
make('stone-wall',x+0.5,y+0.5) end end end
rcon.print('{}')""")

        def stand(x, y):
            return lua(f"""local a=remote.call('factorio_llm_use','get_agent')
assert(a.teleport({{{x},{y}}},game.surfaces['llm-use-gap'])) rcon.print(helpers.table_to_json(a.position))""")

        def walk(x, y):
            done = mcp.tool("move_to", x=x, y=y, timeout=30, wait_seconds=30)
            return done["status"], mcp.tool("get_agent_status")["position"]

        try:
            stand(-0.04, 0.36)
            status, at = walk(9, -7)
            check("it walks out from between a machine and a pole", status["status"] == "succeeded")
            # Machines all round leave gaps of 0.6 tiles: enough for a character, but the engine's
            # own search refuses them.
            for start in ((-18.5, -18.5), (-17.4, -17.6), (-19.7, -18.0), (-20.0, -21.5)):
                stand(*start)
                status, at = walk(9, -7)
                print("INFO between machines:", start, status, at, flush=True)
                assert status["status"] == "succeeded", (start, status, at)
            check("it squeezes out from between machines")
            # A machine with a pipe beside it leaves half a tile.
            lua("""local a=remote.call('factorio_llm_use','get_agent')
local s=game.surfaces['llm-use-gap'] for y=-20,-16 do
s.create_entity{name='pipe',position={-23.5,y+0.5},force=a.force}
end
rcon.print('{}')""")
            stand(-23.0, -18.5)
            status, at = walk(9, -7)
            print("INFO beside a pipe:", status, at, flush=True)
            check("it walks out from between a machine and a pipe", status["status"] == "succeeded")
            lua("""local a=remote.call('factorio_llm_use','get_agent')
local s=game.surfaces['llm-use-gap']
for _,e in pairs(s.find_entities_filtered{name='pipe'}) do e.destroy() end for x=-24,-13 do for y=-24,-13 do
if x==-24 or x==-13 or y==-24 or y==-13 then
s.create_entity{name='stone-wall',position={x+0.5,y+0.5},force=a.force} end end end
rcon.print('{}')""")
            stand(-18.5, -18.5)
            status, at = walk(9, -7)
            print("INFO walled in:", status, at, flush=True)
            check(
                "a character that is walled in says so and stays",
                "No path" in status["detail"] and abs(at["x"] + 18.5) < 0.1,
            )
            stand(0.5, -5.5)
            status, at = walk(18.5, 18.5)
            print("INFO closed in:", status, at, flush=True)
            check(
                "a walled-in goal still fails at once",
                status["status"] == "failed" and "No path" in status["detail"],
            )
            check(
                "and the character stays where it is",
                abs(at["x"] - 0.5) < 0.1 and abs(at["y"] + 5.5) < 0.1,
            )
        finally:
            lua("""local a=remote.call('factorio_llm_use','get_agent')
a.teleport(home.position,home.surface) rcon.print('{}')""")

    def pole_row():
        """Three poles as blueprint text without wires, as a model writes it."""
        entities = [
            {
                "entity_number": n + 1,
                "name": "medium-electric-pole",
                "position": {"x": 0.5, "y": 7 * n + 0.5},
            }
            for n in range(3)
        ]
        version = 2 * 2**48 + 1 * 2**32
        data = {"blueprint": {"item": "blueprint", "version": version, "entities": entities}}
        return "0" + base64.b64encode(zlib.compress(json.dumps(data).encode())).decode()

    def pole_wires():
        """Poles from such text come up without wires; the tool must connect them."""
        spot = area(-5, 6, -2, 45)

        def place(y):
            made = lua(f"""local s=game.surfaces['{name}'] local f=remote.call('factorio_llm_use','get_agent').force
local inv=game.create_inventory(1) local b=inv[1] b.set_stack{{name='blueprint'}} b.import_stack('{pole_row()}')
local g=b.build_blueprint{{surface=s,force=f,position={{-3.5,{y}}},skip_fog_of_war=false,raise_built=true}}
inv.destroy() rcon.print(helpers.table_to_json({{n=#g}}))""")
            assert made["n"] == 3, made

        def built():
            waited = mcp.tool(
                "wait_for",
                condition="construction",
                area=spot,
                timeout_seconds=20,
                stall_seconds=20,
                **where,
            )
            assert waited["reason"] == "done", waited
            return lua(f"""local s,out=game.surfaces['{name}'],{{}} local id=defines.wire_connector_id.pole_copper
local main=s.find_entity('substation',{{-3,0}}).get_wire_connector(id,true).network_id
for _,e in pairs(s.find_entities_filtered{{name='medium-electric-pole',area={{{{-5,6}},{{-2,45}}}}}}) do
local c=e.get_wire_connector(id,true) out[#out+1]={{x=e.position.x,y=e.position.y,
wires=c.real_connection_count,main=c.network_id==main}} end rcon.print(helpers.table_to_json(out))""")

        lua(f"""game.surfaces['{name}'].find_entity('storage-chest',{{4.5,0.5}}).insert{{
name='medium-electric-pole',count=20}} rcon.print('{{}}')""")
        place(15.5)
        bare = built()
        print("INFO poles as robots build them:", json.dumps(bare), flush=True)
        assert len(bare) == 3 and not all(p["main"] for p in bare), bare
        dry = mcp.tool("wire_poles", area=spot, dry_run=True, **where)
        assert built() == bare, "dry_run changed the wires"
        done = mcp.tool("wire_poles", area=spot, **where)
        print("INFO wires:", json.dumps([dry, done]), flush=True)
        assert not done["separate"] and done["all_powered"], done
        assert dry["wires_added"] == done["wires_added"] > 0, (dry, done)
        assert all(p["main"] for p in built()), built()
        check("standing poles without wires are connected to the base")
        place(36.5)
        done = mcp.tool("wire_poles", area=spot, **where)
        assert done["wires_added"] == 2, done
        after = built()
        print("INFO ghosts wired before building:", json.dumps([done, after]), flush=True)
        assert len(after) == 6 and all(p["main"] and p["wires"] for p in after), after
        check("wires given to ghosts are there when robots have built the poles")
        lua(f"""local s=game.surfaces['{name}'] local f=remote.call('factorio_llm_use','get_agent').force
local id=defines.wire_connector_id
local a=s.create_entity{{name='medium-electric-pole',position={{28.5,-30.5}},force=f}}
local b=s.create_entity{{name='medium-electric-pole',position={{34.5,-30.5}},force=f}}
for _,e in pairs{{a,b}} do e.get_wire_connector(id.pole_copper,true).disconnect_all() end
local w=s.create_entity{{name='power-switch',position={{31.5,-33}},force=f}}
a.get_wire_connector(id.pole_copper,true).connect_to(w.get_wire_connector(id.power_switch_left_copper,true))
b.get_wire_connector(id.pole_copper,true).connect_to(w.get_wire_connector(id.power_switch_right_copper,true))
rcon.print('{{}}')""")
        kept = mcp.tool("wire_poles", area=area(27, -36, 36, -28), **where)
        print("INFO switch:", json.dumps(kept), flush=True)
        assert kept["wires_added"] == 0 and kept["networks"] == 2, kept
        assert not kept["all_powered"], kept
        check("the two sides of a power switch stay apart")

    def research_queue():
        """Reorder and shorten the real queue. This runs on a copy, so the old queue may go."""
        setup = lua("""local f=game.forces.player f.research_queue={}
for _,n in pairs{'logistic-science-pack','steel-processing','electronics'} do
local t=f.technologies[n] if t and not t.researched then t.research_recursive() end end
local blocked for name,t in pairs(f.technologies) do if t.enabled and not t.researched then
for _,p in pairs(t.prerequisites) do if not p.researched then blocked=blocked or name end end end end
rcon.print(helpers.table_to_json({blocked=blocked}))""")
        seen = mcp.tool("research")
        names = [n for group in seen["available"] for n in group["technologies"]]
        print("INFO research:", len(names), json.dumps(seen["available"])[:600], flush=True)
        print("INFO triggers:", json.dumps(seen["unlocked_by_doing"])[:300], flush=True)
        one, two, three = names[:3]
        mcp.tool("research", start=one)
        mcp.tool("research", start=two)
        lua("game.forces.player.research_progress=0.25 rcon.print('{}')")
        moved = mcp.tool("research", start=three, first=True)
        assert [t["name"] for t in moved["queue"]] == [three, one, two], moved
        assert moved["current"] == three, moved
        assert abs(moved["queue"][1]["progress"] - 0.25) < 0.01, moved
        check("a technology can be put first, and the one before keeps its progress")
        back = mcp.tool("research", remove=three)
        assert [t["name"] for t in back["queue"]] == [one, two], back
        assert abs(back["progress"] - 0.25) < 0.01, back
        check("a technology can be taken out of the queue")

        def refused(words, **arguments):
            try:
                mcp.tool("research", **arguments)
            except RuntimeError as exc:
                assert words in str(exc), exc
                return
            raise AssertionError(f"expected: {words}")

        refused("needs these first", start=setup["blocked"])
        refused("already in the queue", start=one)
        for name in names[2:7]:
            mcp.tool("research", start=name)
        refused("queue is full", start=names[7])
        check("refused research comes with the reason")

    def map_markers():
        """Place, replace and remove markers beside one that belongs to a player."""
        lua("""local f,s=game.forces.player,game.surfaces.nauvis
assert(f.add_chart_tag(s,{position={5,5},text='mine'})) rcon.print('{}')""")
        count = """rcon.print(helpers.table_to_json({
n=#game.forces.player.find_chart_tags(game.surfaces.nauvis)}))"""
        before = lua(count)["n"]
        place = [
            {"name": "nest-1", "position": {"x": 9, "y": 9}, "text": "Nest 1", "icon": "signal-1"},
            {"name": "nest-2", "position": {"x": 20, "y": 9}, "icon": "biter-spawner"},
            {"name": "stop", "position": {"x": 30, "y": 9}, "text": "Stop", "icon": "tank"},
            {"name": "far", "position": {"x": 90000, "y": 0}, "text": "Too far"},
        ]
        made = mcp.tool("map_markers", place=place, surface="nauvis")
        print("INFO markers:", json.dumps(made), flush=True)
        icons = {m["name"]: m.get("icon") for m in made["markers"]}
        assert icons["nest-1"] == "signal-1" and icons["nest-2"] == "biter-spawner", made
        assert icons["stop"] == "tank" and made["placed"] == len(icons), made
        assert lua(count)["n"] == before + len(icons), made
        check("markers stand on the map")
        # Without a player nothing counts as explored, and then the game accepts any place.
        if mapped:
            assert [f["name"] for f in made["failed"]] == ["far"], made
            check("unexplored land is refused with the reason")
        mcp.tool("map_markers", remove=["far"])
        again = {"name": "nest-1", "position": {"x": 12, "y": 9}, "text": "Cleared"}
        made = mcp.tool("map_markers", place=[again], remove=["nest-2"], surface="nauvis")
        assert made["removed"] == ["nest-2"] and len(made["markers"]) == 2, made
        assert made["markers"][0]["text"] == "Cleared" and lua(count)["n"] == before + 2, made
        made = mcp.tool("map_markers", remove_all=True)
        assert len(made["removed"]) == 2 and lua(count)["n"] == before, made
        check("markers are replaced and removed, and the player's own one stays")

    def patches():
        found = mcp.tool("find_patches", resource="iron-ore", near={"x": -45, "y": 42}, **where)
        assert found["patches"][0]["tiles"] == 40, found
        assert found["patches"][0]["own_drills"] == 2, found
        check("patch search finds the mined patch")

    def radar():
        # Ghosts are only placed where the map is visible right now; give the radar time to start.
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            seen = lua(f"""local f=remote.call('factorio_llm_use','get_agent').force
    local s=game.surfaces['{name}'] rcon.print(helpers.table_to_json({{
    all=f.is_chunk_visible(s,{{0,0}}) and f.is_chunk_visible(s,{{-1,0}})}}))""")
            if seen["all"]:
                break
            time.sleep(0.2)
        check("radar shows the test area", seen["all"])

    def footprint():
        belts = mcp.tool("capture_blueprint", area=area(40, 40, 46, 41), label="Belt row", **where)
        part = {"ref": belts["ref"], "position": {"x": -12, "y": -29.5}, "direction": 0}
        made = mcp.tool("create_plan", components=[part], **where)
        mcp.tool("apply_plan", plan_id=made["id"], mode="ghosts")
        # Robots may already have built some, so count both ghosts and belts.
        real = lua(f"""local x1,y1,x2,y2=1e9,1e9,-1e9,-1e9
for _,e in pairs(game.surfaces['{name}'].find_entities_filtered{{area={{{{-31,-40}},{{8,-20}}}}}}) do
local n=e.type=='entity-ghost' and e.ghost_name or e.name
if n=='transport-belt' then local p=e.position
x1=math.min(x1,p.x) y1=math.min(y1,p.y) x2=math.max(x2,p.x) y2=math.max(y2,p.y) end end
rcon.print(helpers.table_to_json({{x1=x1,y1=y1,x2=x2,y2=y2}}))""")
        box = made["components"][0]["bounds"]
        lt, rb = box["left_top"], box["right_bottom"]
        fits = (
            abs(lt["x"] + 0.5 - real["x1"]) <= 1
            and abs(lt["y"] + 0.5 - real["y1"]) <= 1
            and abs(rb["x"] - 0.5 - real["x2"]) <= 1
            and abs(rb["y"] - 0.5 - real["y2"]) <= 1
        )
        assert fits, f"plan bounds {box} but built at {real}"
        check("plan bounds match where the game builds")

    def sites_count_rocks():
        belts = mcp.tool("capture_blueprint", area=area(40, 40, 46, 41), label="Belt row", **where)
        sites = mcp.tool("find_sites", ref=belts["ref"], area=area(10, 10, 10, 10), **where)
        rocks = sites["sites"][0]["rocks"]
        assert rocks >= 1, f"no rock found: {sites['sites'][0]}"
        check("site search counts the rock")

    def plans():
        belts = mcp.tool("capture_blueprint", area=area(40, 40, 46, 41), label="Belt row", **where)

        def plan(x, y):
            part = {"ref": belts["ref"], "position": {"x": x, "y": y}, "direction": 0}
            return mcp.tool("create_plan", components=[part], **where)["id"]

        blocked = plan(10, 10)
        try:
            mcp.tool("apply_plan", plan_id=blocked, mode="ghosts")
            raise AssertionError("A plan across a rock was accepted without clear_nature")
        except RuntimeError as exc:
            assert "clear_nature=true" in str(exc), str(exc)
        check("blocked plan suggests clearing nature")
        applied = mcp.tool("apply_plan", plan_id=blocked, mode="ghosts", clear_nature=True)
        waited = mcp.tool(
            "wait_for",
            condition="construction",
            area=area(5, 7, 16, 14),
            timeout_seconds=20,
            stall_seconds=20,
            **where,
        )
        check(
            "robots clear the rock and build through it",
            applied["not_placed_count"] == 0 and waited["reason"] == "done",
        )
        lua(f"""game.surfaces['{name}'].create_entity{{name='steel-chest',position={{-9.5,20.5}},
    force='player'}} rcon.print('{{}}')""")
        applied = mcp.tool("apply_plan", plan_id=plan(-10, 20.5), mode="ghosts", clear_nature=True)
        missing = applied["not_placed"]
        check(
            "a piece blocked by a building is reported at its real position",
            applied["not_placed_count"] == 1
            and missing[0]["position"] == {"x": -9.5, "y": 20.5}
            and missing[0].get("obstacle") == "steel-chest",
        )

        poles = mcp.tool("import_blueprint", data=pole_row())
        part = {"ref": poles["ref"], "position": {"x": 3.5, "y": 15.5}, "direction": 0}
        made = mcp.tool("create_plan", components=[part], **where)["id"]
        applied = mcp.tool("apply_plan", plan_id=made, mode="ghosts")
        print("INFO plan with poles:", json.dumps(applied), flush=True)
        power = applied["power"]
        check(
            "a plan wires its poles to the base",
            power["poles"] == 3 and power["all_powered"] and not power["separate"],
        )

    def words_for_status():
        seen = mcp.tool("observe", position={"x": 30.5, "y": 20.5}, radius=0.4, **where)
        status = [e.get("status") for e in seen["entities"] if e["name"] == "assembling-machine-2"]
        assert status and isinstance(status[0], str) and not status[0].isdigit(), status
        check("status is a word: " + status[0])
        summary = mcp.tool("area_summary", **where)
        machine = [m for m in summary["machines"] if m["name"] == "assembling-machine-2"]
        assert machine and machine[0]["count"] == 1 and machine[0]["problem_count"] == 1, summary
        check("area summary reports the unpowered machine")

    def rates():
        lua(f"""local f=remote.call('factorio_llm_use','get_agent').force
local s=f.get_item_production_statistics(game.surfaces['{name}'])
s.on_flow('copper-plate',600) s.on_flow('copper-plate',-200) rcon.print('{{}}')""")
        time.sleep(1.5)
        stats = mcp.tool("production_stats", items=["copper-plate"], minutes=1, **where)
        row = stats["items"][0]
        assert abs(row["made"] - 600) < 60 and abs(row["used"] - 200) < 20, row
        check("production rates are per minute, with made and used the right way round")

    def power():
        stats = mcp.tool("power_stats", **where)
        network = stats["networks"][0]
        users = {row["name"] for row in network["consumers"]}
        assert network["satisfaction_percent"] == 100 and network["demand_mw"] > 0, stats
        assert "radar" in users and "radar" not in {r["name"] for r in network["producers"]}, stats
        # One radar has a fixed 300 kW draw, which proves the unit.
        radar_mw = next(r["mw"] for r in network["consumers"] if r["name"] == "radar")
        assert 0 < radar_mw <= 0.31, network["consumers"]
        check("power figures and units")

    def stock():
        found = mcp.tool("item_stock", items=["steel-chest"], **where)
        real = lua(f"""local n=0 for _,e in pairs(game.surfaces['{name}'].find_entities_filtered{{
type={{'container','logistic-container'}}}}) do n=n+e.get_item_count('steel-chest') end
rcon.print(helpers.table_to_json({{count=n}}))""")
        assert found["items"][0]["total"] == real["count"] > 0, (found, real)
        assert found["robots"][0]["construction"] == 20, found["robots"]
        check("stock totals and robot counts")

    def real_base():
        """Run the reports on the copied factory and print figures to compare with the game."""
        summary = mcp.tool("area_summary", surface="nauvis")
        size = len(json.dumps(summary))
        mcp.tool("production_stats", surface="nauvis")
        mcp.tool("item_stock", surface="nauvis")
        found = mcp.tool("power_stats", surface="nauvis")["networks"] or []
        for n in found[:1]:
            print(
                f"INFO main power network: {n['available_mw']} MW available,"
                f" {n['demand_mw']} MW demand, {n['satisfaction_percent']}% satisfied"
            )
        print(f"INFO {summary['entities']} entities summarised in {size} characters", flush=True)
        check("reports run on the whole factory")

    def batching():
        steps = [
            {
                "tool": "configure_entity",
                "args": {"slot_limit": 5},
                "each": [{"unit_number": ids["chest"]}, {"unit_number": ids["inserter"]}],
            },
            {
                "tool": "configure_entity",
                "args": {"unit_number": ids["inserter"], "filters": ["coal"]},
            },
        ]
        done = mcp.tool("batch", steps=steps, verbose=True)
        # An inserter has no slot limit: that step alone must fail.
        assert done["succeeded"] == 2 and [f["step"] for f in done["failed"]] == [2], done
        read = lua(f"""local s=game.surfaces['{name}']
local c=s.find_entity('steel-chest',{{20.5,20.5}}).get_inventory(defines.inventory.chest)
local i=s.find_entity('inserter',{{22.5,20.5}})
rcon.print(helpers.table_to_json({{bar=c.get_bar(),filter=i.get_filter(1).name}}))""")
        assert read == {"bar": 6, "filter": "coal"}, read
        check("batch applies good steps and reports the bad one")

    # Run every part, so one engine run shows all problems instead of only the first.
    problems = []
    needs_map = (
        patches,
        slot_limit,
        inserter_filters,
        splitter,
        recipe,
        radar,
        footprint,
        sites_count_rocks,
        plans,
        batching,
    )
    parts = (
        slot_limit,
        inserter_filters,
        splitter,
        recipe,
        removal,
        upgrade,
        modules,
        radar,
        footprint,
        sites_count_rocks,
        pole_wires,
        plans,
        words_for_status,
        rates,
        power,
        stock,
        batching,
        mines,
        belts,
        deliveries,
        tight_spots,
        respawn,
        research_queue,
        map_markers,
        patches,
        real_base,
    )
    for part in parts:
        if part in needs_map and not mapped:
            continue
        try:
            part()
        except Exception as exc:
            problems.append(f"{part.__name__}: {type(exc).__name__}: {exc}")
            print("FAIL " + problems[-1], flush=True)
    assert not problems, " | ".join(problems)


def run(args):
    root = PROJECT / ".runtime" / ("verify-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    (root / "data/saves").mkdir(parents=True)
    (root / "mods").mkdir()
    for source in Path(args.mods).iterdir():
        if source.is_file():
            shutil.copy2(source, root / "mods" / source.name)
    shutil.copytree(
        PROJECT / "mod/factorio_llm_use_0.1.116", root / "mods/factorio_llm_use_0.1.116"
    )
    mods = json.loads((root / "mods/mod-list.json").read_text(encoding="utf-8-sig"))
    mods["mods"] = [m for m in mods["mods"] if m["name"] != "factorio_llm_use"]
    mods["mods"].append({"name": "factorio_llm_use", "enabled": True})
    (root / "mods/mod-list.json").write_text(json.dumps(mods), encoding="utf-8")
    copied_save = root / "source-copy.zip"
    shutil.copy2(args.save, copied_save)
    executable = Path(args.factorio).resolve()
    read_data = executable.parents[2] / "data"
    config = root / "config.ini"
    config.write_text(
        f"[path]\nread-data={read_data.as_posix()}\nwrite-data={(root / 'data').as_posix()}\n",
        encoding="utf-8",
    )
    settings = root / "server-settings.json"
    settings.write_text(
        json.dumps(
            {
                "name": "Isolated Factorio LLM Use verification",
                "description": "Disposable engine verification copy",
                "visibility": {"public": False, "lan": False},
                "require_user_verification": False,
                "auto_pause": False,
                "autosave_interval": 0,
            }
        ),
        encoding="utf-8",
    )
    password = uuid4().hex
    bridge = Bridge(password, port=args.rcon_port)
    server_log = (root / "server.log").open("w", encoding="utf-8")
    process = None
    mcp = None
    report = {"checks": [], "source_save": str(args.save), "artifacts": str(root)}

    def start(save):
        command = [
            str(executable),
            "--config",
            str(config),
            "--mod-directory",
            str(root / "mods"),
            "--start-server",
            str(save),
            "--server-settings",
            str(settings),
            "--bind",
            "127.0.0.1",
            "--port",
            str(args.game_port),
            "--rcon-bind",
            f"127.0.0.1:{args.rcon_port}",
            "--rcon-password",
            password,
        ]
        proc = subprocess.Popen(
            command,
            stdout=server_log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("Engine exited; inspect the isolated server log")
            try:
                bridge.call("ping")
                return proc
            except (OSError, RuntimeError):
                time.sleep(0.2)
        proc.terminate()
        proc.wait(timeout=10)
        raise TimeoutError("Engine startup")

    def check(name, condition=True):
        assert condition, name
        report["checks"].append(name)
        print("PASS " + name, flush=True)

    def lua(code):
        raw = bridge.lua(code)
        try:
            return json.loads(raw) if raw.strip() else None
        except ValueError as exc:
            raise RuntimeError("Engine query failed: " + raw) from exc

    def wait_action(action_id):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            status = mcp.tool("get_action_status", action_id=action_id)
            if status["status"] != "running":
                assert status["status"] == "succeeded", status
                return status
            time.sleep(0.1)
        raise TimeoutError("AI action")

    def reload():
        """Save, stop and start the engine. The character may be a later one than at the start."""
        nonlocal process
        before = mcp.tool("get_agent_status")
        bridge.command("/server-save llm-use-verified")
        saved = root / "data/saves/llm-use-verified.zip"
        deadline = time.monotonic() + 60
        while not saved.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        time.sleep(0.3)
        process.terminate()
        process.wait(timeout=10)
        process = start(saved)
        after = mcp.tool("get_agent_status")
        same = all(after[key] == before[key] for key in ("unit_number", "surface", "inventory"))
        if not same:
            print("INFO reload:", json.dumps([before, after]), flush=True)
        check("AI identity and inventory survive engine save/load", same)

    try:
        process = start(copied_save)
        mcp = McpClient(password, args.rcon_port, root)
        report["tool_count"] = len(mcp.request("tools/list", {})["tools"])
        check("MCP initialization and tool discovery", report["tool_count"] >= 25)
        # The first administrative Lua request can be rejected by Factorio's native
        # confirmation. Prime that boundary with an idempotent read, never a mutation.
        for _ in range(2):
            lua("rcon.print(helpers.table_to_json({tick=game.tick}))")
        # A save in use has a character that carries items or was busy. This is a copy, so empty it.
        lua("""local a=remote.call('factorio_llm_use','get_agent')
remote.call('factorio_llm_use','invoke','cancel_action')
while a.crafting_queue and #a.crafting_queue>0 do
  a.cancel_crafting{index=1,count=a.crafting_queue[1].count} end
if a.driving then a.driving=false end
if a.cursor_stack then a.cursor_stack.clear() end
for _,name in ipairs{'character_armor','character_guns','character_ammo','character_trash'} do
  local inventory=defines.inventory[name] and a.get_inventory(defines.inventory[name])
  if inventory then inventory.clear() end end
a.get_main_inventory().clear()
rcon.print(helpers.table_to_json({ready=true}))""")
        if args.only_rail:
            check_rail(mcp, lua, check)
            report["passed"] = True
            return
        if args.only_space:
            check_space(mcp, lua, check)
            report["passed"] = True
            return
        status = mcp.tool("get_agent_status")
        check("independent AI character with a readable inventory", not status["inventory"])
        world = mcp.tool("get_world")
        check("world and sandbox enumeration", len(world["surfaces"]) >= 1)
        mcp.tool("observe", position=status["position"], detailed=True)
        check("generic observation with Factorio 2.1 fluid interface")
        catalog = mcp.tool("blueprint_catalog", query="RAILS")
        report["rail_book_matches"] = catalog["total"]
        check("player blueprint library read")
        if catalog["total"]:
            exact_book = next(
                (
                    entry
                    for entry in catalog["blueprints"]
                    if entry.get("label") == "RAILS" and entry["kind"] == "book"
                ),
                None,
            )
            if exact_book:
                book = mcp.tool("blueprint_catalog", ref=exact_book["ref"])
                check("nested rail book enumeration", book["total"] > 1)
        lua("""local a=remote.call('factorio_llm_use','get_agent')
local surface=game.create_surface('llm-use-verification',{width=128,height=128,autoplace_controls={}})
surface.request_to_generate_chunks({0,0},1) surface.force_generate_chunk_requests()
for _,e in pairs(surface.find_entities_filtered{area={{-32,-32},{32,32}}}) do e.destroy() end
local tiles={} for x=-32,31 do for y=-32,31 do tiles[#tiles+1]={name='grass-1',position={x,y}} end end
surface.set_tiles(tiles) a.teleport({0,0},surface)
a.force.chart(surface,{{-64,-64},{64,64}})
for _,stack in ipairs({{name='steel-chest',count=3},{name='oil-refinery',count=1},{name='assembling-machine-2',count=1},{name='iron-plate',count=100}}) do a.insert(stack) end
rcon.print(helpers.table_to_json({ready=true}))""")
        # Walk on the clean test surface, so a factory around the character cannot block the check.
        status = mcp.tool("get_agent_status")
        result = mcp.tool(
            "move_to",
            x=status["position"]["x"] + 3,
            y=status["position"]["y"],
            surface=status["surface"],
        )
        wait_action(result["action_id"])
        moved = mcp.tool("get_agent_status")
        check(
            "real pathfinding movement without connected humans",
            abs(moved["position"]["x"] - status["position"]["x"]) > 1,
        )
        lua("""remote.call('factorio_llm_use','get_agent').teleport({0,0})
rcon.print(helpers.table_to_json({ready=true}))""")
        # The engine only reveals the map once some player has ever joined. A new headless map has
        # none, so the checks that need a revealed map cannot run there.
        mapped = lua("rcon.print(helpers.table_to_json({n=#game.players}))")["n"] > 0
        if mapped:
            lua("""local a=remote.call('factorio_llm_use','get_agent')
a.force.chart(a.surface,{{-32,-32},{31,31}}) rcon.print('{}')""")
            deadline = time.monotonic() + 15
            on_map = False
            while not on_map and time.monotonic() < deadline:
                time.sleep(0.1)
                on_map = lua("""local a=remote.call('factorio_llm_use','get_agent')
rcon.print(helpers.table_to_json({yes=a.force.is_chunk_charted(a.surface,{0,0})
and a.force.is_chunk_charted(a.surface,{-1,-1})}))""")["yes"]
            check("test area is on the map", on_map)
        chest = mcp.tool("place_entity", item="steel-chest", position={"x": -2.5, "y": 0.5})
        refinery = mcp.tool("place_entity", item="oil-refinery", position={"x": 4.5, "y": 0.5})
        assembler = mcp.tool(
            "place_entity", item="assembling-machine-2", position={"x": 0.5, "y": 4.5}
        )
        actual = lua(
            """local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({refineries=a.surface.count_entities_filtered{name='oil-refinery'},assemblers=a.surface.count_entities_filtered{name='assembling-machine-2'},remaining_refineries=a.get_item_count('oil-refinery')}))"""
        )
        check(
            "unrestricted refinery and assembler-2 placement consumes real items",
            actual["refineries"] == actual["assemblers"] == 1
            and actual["remaining_refineries"] == 0
            and refinery["unit_number"] > 0,
        )
        before = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({count=a.surface.count_entities_filtered{name='oil-refinery'}}))"
        )
        try:
            mcp.tool("place_entity", item="oil-refinery", position={"x": 4.5, "y": 0.5})
            raise AssertionError("Missing construction items were accepted")
        except RuntimeError as exc:
            assert "missing from the AI inventory" in str(exc), str(exc)
        after = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({count=a.surface.count_entities_filtered{name='oil-refinery'}}))"
        )
        check("failed placement preserves real world state", before == after)
        mcp.tool(
            "transfer_items",
            item="iron-plate",
            count=12,
            direction="to_entity",
            unit_number=chest["unit_number"],
            inventory="chest",
        )
        actual = lua(
            "local e=game.surfaces['llm-use-verification'].find_entity('steel-chest',{-2.5,0.5}) rcon.print(helpers.table_to_json({count=e.get_inventory(defines.inventory.chest).get_item_count('iron-plate')}))"
        )
        check("generic inventory transfer persists twelve real items", actual["count"] == 12)
        if not mapped:
            check_robots(mcp, lua, check, mapped=False)
            reload()
            report["skipped"] = "remote settings, plans and sites: no player ever joined this map"
            print("SKIP " + report["skipped"], flush=True)
            report["passed"] = True
            return
        mcp.tool("configure_entity", unit_number=assembler["unit_number"], recipe="iron-gear-wheel")
        actual = lua(
            "local e=game.surfaces['llm-use-verification'].find_entity('assembling-machine-2',{0.5,4.5}) rcon.print(helpers.table_to_json({recipe=e.get_recipe().name}))"
        )
        check("assembler-2 recipe configuration", actual["recipe"] == "iron-gear-wheel")
        result = mcp.tool("craft", recipe="iron-gear-wheel", count=1)
        wait_action(result["action_id"])
        actual = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({gears=a.get_item_count('iron-gear-wheel')}))"
        )
        check("timed crafting creates the actual product", actual["gears"] >= 1)
        bp = mcp.tool(
            "capture_blueprint",
            surface="llm-use-verification",
            area={"left_top": {"x": -5, "y": -3}, "right_bottom": {"x": 8, "y": 8}},
            label="Engine fixture",
        )
        check("native layout capture", bp["entity_count"] == 3)
        inspected = mcp.tool("inspect_blueprint", ref=bp["ref"], include_entities=True)
        check(
            "captured blueprint retains the machine recipe",
            any(e.get("recipe") == "iron-gear-wheel" for e in inspected["entities"]),
        )
        plan = mcp.tool(
            "create_plan",
            surface="llm-use-verification",
            components=[{"ref": bp["ref"], "position": {"x": 16, "y": 16}, "direction": 0}],
            label="Verification plan",
        )
        mcp.tool("preview_plan", plan_id=plan["id"], seconds=2)
        actual = lua(
            "rcon.print(helpers.table_to_json({ghosts=game.surfaces['llm-use-verification'].count_entities_filtered{type='entity-ghost'}}))"
        )
        check("preview creates zero construction ghosts", actual["ghosts"] == 0)
        mcp.tool("apply_plan", plan_id=plan["id"], mode="ghosts")
        actual = lua(
            "local out={} for _,e in pairs(game.surfaces['llm-use-verification'].find_entities_filtered{type='entity-ghost'}) do out[#out+1]={name=e.ghost_name,recipe=e.ghost_name=='assembling-machine-2' and e.get_recipe() and e.get_recipe().name or nil} end rcon.print(helpers.table_to_json({ghosts=out}))"
        )
        check("native plan application creates three real ghosts", len(actual["ghosts"]) == 3)
        check(
            "native ghost preserves the assembler recipe",
            any(e.get("recipe") == "iron-gear-wheel" for e in actual["ghosts"]),
        )
        again = mcp.tool("apply_plan", plan_id=plan["id"], mode="ghosts")
        check(
            "reapplying a plan does not duplicate construction",
            again["status"] == "already_applied",
        )
        sites = mcp.tool(
            "find_sites",
            ref=bp["ref"],
            surface="llm-use-verification",
            area={"left_top": {"x": -24, "y": -24}, "right_bottom": {"x": 24, "y": 24}},
            step=16,
        )
        check("site screening returns candidate footprints", len(sites["sites"]) > 0)
        mcp.tool("trains")
        check("native train inspection")
        mcp.tool("research")
        mcp.tool("list_recipes", query="iron-gear")
        check("native research and recipe inspection")
        # Exercise the remaining advertised action and retry seams against persisted state.
        stock_before = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({chests=a.get_item_count('steel-chest')}))"
        )
        params = {"item": "steel-chest", "position": {"x": -4.5, "y": -2.5}}
        first = bridge.call("place_entity", params, request_id="engine-idempotence-check")
        second = bridge.call("place_entity", params, request_id="engine-idempotence-check")
        stock_after = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({chests=a.get_item_count('steel-chest')}))"
        )
        check(
            "native request retry spends exactly one construction item",
            first == second and stock_after["chests"] == stock_before["chests"] - 1,
        )
        ore_before = lua(
            "local a=remote.call('factorio_llm_use','get_agent') a.surface.create_entity{name='iron-ore',position={-1.5,-1.5},amount=50} rcon.print(helpers.table_to_json({ore=a.get_item_count('iron-ore')}))"
        )
        result = mcp.tool(
            "mine_entity",
            name="iron-ore",
            position={"x": -1.5, "y": -1.5},
            surface="llm-use-verification",
            count=1,
        )
        wait_action(result["action_id"])
        ore_after = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({ore=a.get_item_count('iron-ore')}))"
        )
        check("real timed resource mining adds actual ore", ore_after["ore"] > ore_before["ore"])
        result = mcp.tool("mine_entity", unit_number=chest["unit_number"], count=1)
        wait_action(result["action_id"])
        actual = lua(
            "local a=remote.call('factorio_llm_use','get_agent') rcon.print(helpers.table_to_json({exists=a.surface.find_entity('steel-chest',{-2.5,0.5})~=nil,iron=a.get_item_count('iron-plate')}))"
        )
        check(
            "real structure recovery removes the entity and returns contents",
            not actual["exists"] and actual["iron"] >= 98,
        )
        mcp.tool("move_to", x=-25, y=25, surface="llm-use-verification")
        mcp.tool("cancel_action")
        cancelled = mcp.tool("get_agent_status")
        time.sleep(0.15)
        stationary = mcp.tool("get_agent_status")
        check(
            "cancelled movement stops at a stable actual position",
            cancelled["last_action"]["status"] == "cancelled"
            and cancelled["position"] == stationary["position"],
        )
        fixture_train = lua("""local s=game.surfaces['llm-use-verification']
for y=-24,-4,2 do s.create_entity{name='straight-rail',position={-20,y},direction=0,force='player'} end
local l=s.create_entity{name='locomotive',position={-20,-14},direction=0,force='player'}
assert(l and l.train,'Train fixture did not form')
rcon.print(helpers.table_to_json({id=l.train.id,unit_number=l.unit_number}))""")
        mcp.tool(
            "trains",
            train_id=fixture_train["id"],
            manual_mode=True,
            schedule={
                "current": 1,
                "records": [
                    {
                        "station": "Verification station",
                        "wait_conditions": [{"type": "time", "compare_type": "and", "ticks": 60}],
                    }
                ],
            },
        )
        actual = lua(
            "local l=game.surfaces['llm-use-verification'].find_entities_filtered{name='locomotive'}[1] rcon.print(helpers.table_to_json({manual=l.train.manual_mode,station=l.train.schedule.records[1].station}))"
        )
        check(
            "selected train schedule is persisted by the native engine",
            actual["manual"] and actual["station"] == "Verification station",
        )
        rails = mcp.tool(
            "observe",
            surface="llm-use-verification",
            names=["straight-rail"],
            position={"x": -20, "y": -14},
            radius=16,
            detailed=True,
        )
        check(
            "native connected-rail topology is inspectable",
            any(e.get("rail_connections") for e in rails["entities"]),
        )
        rail_bp = mcp.tool(
            "capture_blueprint",
            surface="llm-use-verification",
            area={"left_top": {"x": -22, "y": -26}, "right_bottom": {"x": -18, "y": -2}},
            label="Rail fixture",
        )
        rail_plan = mcp.tool(
            "create_plan",
            surface="llm-use-verification",
            components=[{"ref": rail_bp["ref"], "position": {"x": -20, "y": 16}, "direction": 0}],
        )
        mcp.tool("apply_plan", plan_id=rail_plan["id"], mode="ghosts")
        actual = lua(
            "local n=0 for _,e in pairs(game.surfaces['llm-use-verification'].find_entities_filtered{type='entity-ghost'}) do if e.ghost_name=='straight-rail' then n=n+1 end end rcon.print(helpers.table_to_json({rails=n}))"
        )
        check("native blueprint rail placement creates actual rail ghosts", actual["rails"] >= 10)
        check_robots(mcp, lua, check)
        reload()
        check(
            "plan state survives engine save/load",
            mcp.tool("inspect_plan", plan_id=plan["id"])["status"] == "applied",
        )
        report["passed"] = True
    except Exception as exc:
        report["passed"], report["error"] = False, str(exc).replace(password, "<REDACTED>")
        raise
    finally:
        if mcp:
            mcp.close()
        if process and process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        server_log.close()
        (root / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(
            json.dumps(
                {
                    "passed": report.get("passed", False),
                    "checks": len(report["checks"]),
                    "artifacts": str(root),
                    "skipped": report.get("skipped"),
                    "error": report.get("error"),
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--factorio", required=True)
    parser.add_argument("--save", required=True)
    parser.add_argument("--mods", required=True)
    parser.add_argument(
        "--only-space", action="store_true", help="run only the rocket and platform checks"
    )
    parser.add_argument("--only-rail", action="store_true", help="run only the train checks")
    parser.add_argument("--game-port", type=int, default=34200)
    parser.add_argument("--rcon-port", type=int, default=27077)
    run(parser.parse_args())
