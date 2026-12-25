"""Space checks for verify_engine.py. They run on its copy of the save, never on the real one.

Every part runs even when an earlier one fails, and FACT lines print what the engine did, because
several of these steps depend on how the game treats a character that has no player.
"""

from __future__ import annotations

import json
import time

SHIP = "Verification ship"


def check_space(mcp, lua, check):
    problems = []
    silo = {}

    def fact(name, value):
        print(f"FACT {name}: {json.dumps(value)[:600]}", flush=True)

    def wait(read, done, seconds, what):
        deadline = time.monotonic() + seconds
        while True:
            value = read()
            if done(value):
                return value
            if time.monotonic() > deadline:
                raise AssertionError(f"Timed out waiting for {what}: {json.dumps(value)[:500]}")
            time.sleep(0.25)

    def status(**arguments):
        return mcp.tool("space_status", **arguments)

    def ship():
        return next(p for p in status()["platforms"] if p["name"] == SHIP)

    def ready(silo=silo, where=None, surface="nauvis"):
        """Skip making the parts; the engine still builds and raises the rocket itself."""
        where = where or nauvis_silo

        def read():
            lua(f"""local at={{{silo["x"]},{silo["y"]}}}
local s=game.surfaces.{surface}.find_entity('rocket-silo',at)
if s.rocket_silo_status==defines.rocket_silo_status.building_rocket then
s.rocket_parts=s.prototype.rocket_parts_required end rcon.print('{{}}')""")
            found = status()["silos"]
            return next(x for x in found if x["unit_number"] == silo["unit_number"])

        wait(read, lambda s: s["ready"], 90, "a rocket")
        done = mcp.tool("wait_for", condition="rocket_ready", timeout_seconds=5, **where)
        assert done["reason"] == "done", done

    where = nauvis_silo = {}

    def setup():
        made = lua("""local a=remote.call('factorio_llm_use','get_agent') local f=a.force
f.unlock_space_platforms() f.unlock_space_location('nauvis') f.unlock_space_location('vulcanus')
local s=game.surfaces.nauvis game.speed=8
local p=assert(s.find_non_colliding_position('rocket-silo',{0,0},400,1),'no room for a silo')
local function make(n,x,y) return assert(s.create_entity{name=n,position={x,y},force=f},n) end
local silo=make('rocket-silo',p.x,p.y)
local function near(n,dx,dy) local q=s.find_non_colliding_position(n,{p.x+dx,p.y+dy},8,0.5)
return make(n,assert(q,n).x,q.y) end
near('electric-energy-interface',6,-3) near('substation',6,0)
local q=assert(s.find_non_colliding_position('character',{p.x,p.y+6},10,0.5))
a.teleport(q) a.get_main_inventory().clear()
rcon.print(helpers.table_to_json({unit_number=silo.unit_number,x=silo.position.x,y=silo.position.y}))""")
        silo.update(made)
        where.update({"name": "rocket-silo", "position": {"x": made["x"], "y": made["y"]}})
        where["surface"] = "nauvis"
        check("space test silo stands next to the character")

    def load(item, count):
        lua(f"""remote.call('factorio_llm_use','get_agent').insert{{name='{item}',count={count}}}
rcon.print('{{}}')""")
        moved = mcp.tool(
            "transfer_items",
            item=item,
            count=count,
            direction="to_entity",
            inventory="rocket_silo_rocket",
            **where,
        )
        assert moved["transferred"] == count, moved

    def first_platform():
        made = mcp.tool("create_platform", name=SHIP, planet="nauvis")
        fact("new platform", made)
        ready()
        load("space-platform-starter-pack", 1)
        sent = mcp.tool("launch_rocket", platform=SHIP, **where)
        fact("starter pack launch", sent)
        assert sent["launched"], sent
        built = wait(ship, lambda p: p["built"], 60, "the starter pack to arrive")
        fact("platform after starter pack", built)
        check("platform created and built by a real rocket")

    def cargo_rocket():
        ready()
        load("iron-plate", 200)
        load("transport-belt", 50)
        mcp.tool("launch_rocket", platform=SHIP, **where)
        got = wait(
            ship,
            lambda p: any(c["name"] == "iron-plate" for c in p.get("cargo", [])),
            60,
            "cargo in the hub",
        )
        amounts = {c["name"]: c["count"] for c in got["cargo"]}
        assert amounts.get("iron-plate") == 200 and amounts.get("transport-belt") == 50, amounts
        check("cargo rocket delivers to the platform hub")

    def platform_tools():
        surface = ship()["surface"]
        stock = mcp.tool("item_stock", surface=surface, items=["iron-plate"])
        assert stock["items"][0]["total"] >= 200, stock
        check("item stock sees the platform hub")
        fact("platform power", mcp.tool("power_stats", surface=surface)["networks"])
        lua("""local s=game.create_surface('llm-use-space-plan',{width=64,height=64})
s.request_to_generate_chunks({0,0},1) s.force_generate_chunk_requests()
for _,e in pairs(s.find_entities()) do e.destroy() end
local t={} for x=-8,8 do for y=-8,8 do t[#t+1]={name='grass-1',position={x,y}} end end
s.set_tiles(t)
local f=remote.call('factorio_llm_use','get_agent').force f.chart(s,{{-8,-8},{8,8}})
for x=0,1 do s.create_entity{name='transport-belt',position={x+0.5,0.5},force=f} end
rcon.print('{}')""")
        box = {"left_top": {"x": 0, "y": 0}, "right_bottom": {"x": 2, "y": 1}}
        belts = mcp.tool("capture_blueprint", area=box, surface="llm-use-space-plan", label="Two")
        # A free spot on the foundation, away from the hub.
        spot = lua(f"""local s=game.surfaces['{surface}']
for x=-12,12 do for y=-12,12 do
if s.can_place_entity{{name='transport-belt',position={{x+0.5,y+0.5}}}}
and s.can_place_entity{{name='transport-belt',position={{x+1.5,y+0.5}}}} then
rcon.print(helpers.table_to_json({{x=x+1,y=y+0.5}})) return end end end rcon.print('null')""")
        fact("free spot on the platform", spot)
        assert spot, "No free foundation"
        part = {"ref": belts["ref"], "position": spot, "direction": 0}
        plan = mcp.tool("create_plan", components=[part], surface=surface)
        applied = mcp.tool("apply_plan", plan_id=plan["id"], mode="ghosts")
        fact("plan on platform", applied)
        area = {
            "left_top": {"x": spot["x"] - 2, "y": spot["y"] - 1},
            "right_bottom": {"x": spot["x"] + 2, "y": spot["y"] + 1},
        }
        fact("status", mcp.tool("construction_status", surface=surface, area=area))
        done = mcp.tool(
            "wait_for", condition="construction", surface=surface, area=area, timeout_seconds=20
        )
        assert done["reason"] == "done", done
        check("the platform builds a plan from its hub")

    def orders():
        found = mcp.tool(
            "set_cargo_requests",
            platform=SHIP,
            requests=[{"item": "steel-plate", "min": 100, "max": 200, "import_from": "nauvis"}],
        )
        fact("requests", found)
        mine = [r for r in found["requests"] if r["item"] == "steel-plate"]
        assert mine and mine[0]["min"] == 100 and mine[0]["import_from"] == "nauvis", found
        check("cargo requests on a platform hub")
        cleared = mcp.tool("set_cargo_requests", platform=SHIP, requests=[])
        assert not any(r["item"] == "steel-plate" for r in cleared["requests"]), cleared
        check("cargo requests can be cleared")
        routed = mcp.tool(
            "set_platform_route",
            platform=SHIP,
            paused=True,
            stops=[
                {
                    "location": "nauvis",
                    "wait": [
                        {"type": "all_requests_satisfied"},
                        {"type": "time", "seconds": 30, "compare": "or"},
                    ],
                },
                {
                    "location": "vulcanus",
                    "wait": [{"type": "item_count", "name": "iron-plate", "count": 5}],
                },
            ],
        )
        fact("route", routed.get("schedule"))
        stops = routed["schedule"]["stops"]
        assert [s["location"] for s in stops] == ["nauvis", "vulcanus"] and routed["paused"], routed
        assert stops[0]["wait"][1]["ticks"] == 1800, stops
        check("platform route with wait conditions")

    def ride_up():
        before = mcp.tool("get_agent_status")
        fact("traveller before", {k: before[k] for k in ("unit_number", "surface")})
        lua("""remote.call('factorio_llm_use','get_agent').insert{name='iron-plate',count=1}
rcon.print('{}')""")
        ready()
        try:
            mcp.tool("launch_rocket", platform=SHIP, board=True, **where)
            raise AssertionError("A traveller with items was accepted")
        except RuntimeError as exc:
            assert "inventory must be empty" in str(exc), str(exc)
        check("a traveller with items is refused")
        lua("""remote.call('factorio_llm_use','get_agent').get_main_inventory().clear()
rcon.print('{}')""")
        sent = mcp.tool("launch_rocket", platform=SHIP, board=True, **where)
        assert sent["passenger"], sent
        seen = []
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            agent = status(brief=True)["agent"]
            short = {k: agent.get(k) for k in ("alive", "surface", "inside", "platform")}
            if not seen or seen[-1] != short:
                seen.append(short)
            if agent["alive"] and (
                agent.get("inside") == "platform_hub" or agent["surface"] == ship()["surface"]
            ):
                if agent.get("inside") != "cargo_pod":
                    break
            time.sleep(0.25)
        fact("traveller on the way up", seen)
        last = seen[-1]
        assert last["alive"] and last["inside"] != "cargo_pod", last
        assert last["surface"] == ship()["surface"], last
        check("the AI character travels to the platform")

    def at_vulcanus():
        lua(f"""for _,p in pairs(remote.call('factorio_llm_use','get_agent').force.platforms) do
if p.name=='{SHIP}' then p.paused=true p.space_location='vulcanus' end end rcon.print('{{}}')""")
        arrived = mcp.tool(
            "wait_for",
            condition="platform_at",
            platform=SHIP,
            location="vulcanus",
            timeout_seconds=10,
        )
        assert arrived["reason"] == "done", arrived
        dropped = mcp.tool(
            "drop_from_platform",
            platform=SHIP,
            items=[{"name": "iron-plate", "count": 50}],
            position={"x": 5, "y": 5},
        )
        fact("cargo drop", dropped)
        landed = wait(
            lambda: lua("""local s=game.surfaces.vulcanus local r={}
if s then for _,e in pairs(s.find_entities_filtered{position={5,5},radius=60}) do
local n=0 pcall(function() n=e.get_item_count('iron-plate') end)
if n>0 then r[#r+1]={name=e.name,type=e.type,count=n,position=e.position} end end end
rcon.print(helpers.table_to_json({list=r}))""")["list"],
            lambda r: bool(r),
            60,
            "the cargo to land",
        )
        fact("landed cargo", landed)
        check("cargo drops to the planet below")

    def probe():
        """The tool could not board a pod: try the other ways and show what each one does."""
        ways = {
            "nothing": "",
            "set_driving": "say(a.set_driving(false,true))",
            "driving=false": "a.driving=false",
            "passenger": "pod.set_passenger(a)",
            "leave, then passenger": "a.set_driving(false,true) pod.set_passenger(a)",
            "destination, then passenger": """pod.cargo_pod_destination={
type=defines.cargo_destination.surface,surface=game.planets.vulcanus.surface,position={0,0}}
pod.set_passenger(a)""",
            "back into hub": "ship.hub.set_passenger(a)",
        }
        for name, code in ways.items():
            fact(
                "probe " + name,
                lua(f"""local a=remote.call('factorio_llm_use','get_agent') local notes={{}}
local function say(v) notes[#notes+1]=tostring(v) end
if not (a and a.valid) then rcon.print('{{"lost":true}}') return end
local ship for _,p in pairs(a.force.platforms) do if p.name=='{SHIP}' then ship=p end end
local pod local ok,err=pcall(function()
for _,h in pairs(ship.hub.cargo_hatches) do if h.is_output_compatible and not h.busy
and not h.reserved then pod=h.create_cargo_pod() break end end
say(pod and pod.cargo_pod_state) {code} end)
local function get(f) local good,v=pcall(f) return good and v~=nil and tostring(v) or nil end
local r={{ok=ok,error=not ok and tostring(err) or nil,notes=notes,valid=a.valid}}
if a.valid then r.hub=get(function() return a.hub end) r.pod=get(function() return a.cargo_pod end)
r.driving=get(function() return a.driving end) r.vehicle=get(function() return a.vehicle end)
r.surface=a.surface.name r.position=a.position end
if pod and pod.valid then r.rider=get(function() return pod.get_passenger() end)
r.state=pod.cargo_pod_state if not r.rider and not r.pod then pod.destroy() end end
rcon.print(helpers.table_to_json(r))"""),
            )
            time.sleep(0.5)

    def ride_down():
        try:
            fact(
                "boarding a pod",
                mcp.tool(
                    "drop_from_platform", platform=SHIP, agent=True, position={"x": 0, "y": 0}
                ),
            )
        except RuntimeError:
            probe()
            raise
        seen = []
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            agent = status(brief=True)["agent"]
            short = {k: agent.get(k) for k in ("alive", "surface", "inside")}
            if not seen or seen[-1] != short:
                seen.append(short)
            if agent["alive"] and agent["surface"] == "vulcanus" and not agent.get("inside"):
                break
            time.sleep(0.25)
        fact("traveller on the way down", seen)
        assert seen[-1] == {"alive": True, "surface": "vulcanus", "inside": None}, seen[-1]
        check("the AI character lands on another planet")
        after = mcp.tool("get_agent_status")
        fact(
            "traveller after",
            {k: after[k] for k in ("unit_number", "surface", "position", "health")},
        )
        spot = after["position"]
        walked = mcp.tool(
            "move_to", x=spot["x"] + 2, y=spot["y"], within=1.5, timeout=20, wait_seconds=15
        )
        fact("walk on vulcanus", walked)
        assert walked["status"]["status"] == "succeeded", walked
        check("the AI character can walk there")
        seen_there = mcp.tool("observe", surface="vulcanus", position=spot, radius=20)
        fact("entities seen there", len(seen_there["entities"]))

    def territories():
        """Look around on the new planet, then compare the report with the engine's own data."""
        lua("""local s=game.surfaces.vulcanus
s.request_to_generate_chunks({0,0},14) s.force_generate_chunk_requests() rcon.print('{}')""")
        # A server without players explores nothing, so the mod is told what a player would see.
        seen = lua("""__factorio_llm_use__ local found=0
for name,module in pairs(package.loaded) do
if type(module)=='table' and type(module.explored)=='function' then found=found+1
module.explored=function(_,_,c) return c.x>=-14 and c.x<14 and c.y>=-14 and c.y<14 end end end
rcon.print(helpers.table_to_json({found=found}))""")
        assert seen["found"] >= 1, seen
        report = mcp.tool("demolisher_report", surface="vulcanus")
        fact(
            "demolishers",
            {
                "safe_radius": report["safe_radius"],
                "nearest": report.get("nearest_territory"),
                "unexplored": report.get("nearest_unexplored"),
                "list": [
                    [t["distance"], t["explored_chunks"], [d["name"] for d in t["demolishers"]]]
                    for t in report["territories"]
                ],
            },
        )
        assert report["territories"], report
        truth = lua("""local s=game.surfaces.vulcanus
local best,at,count=1e9,nil,0
for x=-14,13 do for y=-14,13 do local t=s.get_territory_for_chunk({x,y})
if t and #t.get_segmented_units()>0 then count=count+1
local dx=math.max(x*32,0,-(x+1)*32) local dy=math.max(y*32,0,-(y+1)*32)
local d=math.sqrt(dx*dx+dy*dy) if d<best then best,at=d,{x=x,y=y} end end end end
rcon.print(helpers.table_to_json({distance=math.floor(best),chunk=at,count=count}))""")
        fact("engine's own view", truth)
        assert truth["distance"] == report["nearest_territory"], (truth, report)
        check("demolisher report matches the engine")
        x, y = truth["chunk"]["x"] * 32 + 16, truth["chunk"]["y"] * 32 + 16
        box = {"left_top": {"x": x - 3, "y": y - 3}, "right_bottom": {"x": x + 3, "y": y + 3}}
        there = mcp.tool("demolisher_report", surface="vulcanus", area=box)["area"]
        assert there["verdict"] == "guarded", there
        box = {"left_top": {"x": -20, "y": -20}, "right_bottom": {"x": 20, "y": 20}}
        near = mcp.tool("demolisher_report", surface="vulcanus", area=box)["area"]
        fact("start area", near)
        assert near["verdict"] == "free", near
        found = mcp.tool(
            "capture_blueprint",
            area={"left_top": {"x": 0, "y": 0}, "right_bottom": {"x": 2, "y": 1}},
            surface="llm-use-space-plan",
            label="Two",
        )
        part = {"ref": found["ref"], "position": {"x": x, "y": y}, "direction": 0}
        plan = mcp.tool("create_plan", components=[part], surface="vulcanus")
        for name, arguments in (
            ("apply_plan", {"plan_id": plan["id"], "mode": "ghosts"}),
            (
                "drop_from_platform",
                {
                    "platform": SHIP,
                    "items": [{"name": "iron-plate", "count": 5}],
                    "position": {"x": x, "y": y},
                },
            ),
        ):
            try:
                mcp.tool(name, **arguments)
                raise AssertionError(name + " was accepted on guarded land")
            except RuntimeError as exc:
                assert "territory of a demolisher" in str(exc), str(exc)
        check("building and landing on guarded land are refused")

    def exact_drop():
        spot = lua("""local s=game.surfaces.vulcanus
local q=s.find_non_colliding_position('steel-chest',{24,-24},40,1)
rcon.print(helpers.table_to_json({x=math.floor(q.x)+0.5,y=math.floor(q.y)+0.5}))""")
        mcp.tool(
            "drop_from_platform",
            platform=SHIP,
            items=[{"name": "iron-plate", "count": 37}],
            position=spot,
            exact=True,
        )
        landed = wait(
            lambda: lua("""local r={} for _,e in pairs(game.surfaces.vulcanus.find_entities()) do
local n=0 pcall(function() n=e.get_item_count('iron-plate') end)
if n==37 and e.type~='cargo-pod' then r[#r+1]={name=e.name,position=e.position} end end
rcon.print(helpers.table_to_json({list=r}))""")["list"],
            bool,
            60,
            "the exact drop",
        )
        fact("exact drop", {"asked": spot, "landed": landed})
        got = landed[0]["position"]
        assert abs(got["x"] - spot["x"]) <= 2 and abs(got["y"] - spot["y"]) <= 2, landed
        check("an exact drop lands where it was sent")

    def follow(goal, seconds=60):
        seen, deadline = [], time.monotonic() + seconds
        while time.monotonic() < deadline:
            agent = status(brief=True)["agent"]
            short = {k: agent.get(k) for k in ("alive", "surface", "inside")}
            if not seen or seen[-1] != short:
                seen.append(short)
            if goal(short):
                return seen
            time.sleep(0.25)
        raise AssertionError(f"The character did not arrive: {json.dumps(seen)[:500]}")

    def way_home():
        """From a silo on Vulcanus to the platform, and from there down to Nauvis."""
        made = lua("""local a=remote.call('factorio_llm_use','get_agent') local s=a.surface
local p=assert(s.find_non_colliding_position('rocket-silo',a.position,200,1),'no room')
local function make(n,x,y) return assert(s.create_entity{name=n,position={x,y},force=a.force},n) end
local silo=make('rocket-silo',p.x,p.y)
local function near(n,dx,dy) local q=s.find_non_colliding_position(n,{p.x+dx,p.y+dy},12,0.5)
return make(n,assert(q,n).x,q.y) end
near('electric-energy-interface',7,-3) near('substation',6,0)
a.teleport(assert(s.find_non_colliding_position('character',{p.x,p.y+6},10,0.5)))
a.get_main_inventory().clear()
rcon.print(helpers.table_to_json({unit_number=silo.unit_number,x=p.x,y=p.y,surface=s.name}))""")
        fact("silo on vulcanus", made)
        assert made["surface"] == "vulcanus", made
        there = {
            "name": "rocket-silo",
            "position": {"x": made["x"], "y": made["y"]},
            "surface": "vulcanus",
        }
        ready(made, there, "vulcanus")
        sent = mcp.tool("launch_rocket", platform=SHIP, board=True, **there)
        assert sent["passenger"], sent
        deck = ship()["surface"]
        fact(
            "from vulcanus to the platform",
            follow(lambda a: a["alive"] and a["surface"] == deck and a["inside"] != "cargo_pod"),
        )
        check("the AI character gets from Vulcanus back to its platform")
        lua(f"""for _,p in pairs(game.forces.player.platforms) do
if p.name=='{SHIP}' then p.paused=true p.space_location='nauvis' end end rcon.print('{{}}')""")
        mcp.tool("drop_from_platform", platform=SHIP, agent=True, position={"x": 0, "y": 0})
        fact(
            "from the platform to nauvis",
            follow(lambda a: a["alive"] and a["surface"] == "nauvis" and not a["inside"]),
        )
        spot = mcp.tool("get_agent_status")["position"]
        walked = mcp.tool(
            "move_to", x=spot["x"] + 2, y=spot["y"], within=1.5, timeout=20, wait_seconds=15
        )
        assert walked["status"]["status"] == "succeeded", walked
        check("the AI character comes home to Nauvis and walks there")

    def death_far_away():
        before = lua("""local a=remote.call('factorio_llm_use','get_agent')
local s=game.surfaces.vulcanus
assert(a.teleport(s.find_non_colliding_position('character',{0,0},60,0.5),s))
a.insert{name='iron-plate',count=7}
local r={unit_number=a.unit_number,surface=a.surface.name} a.die()
rcon.print(helpers.table_to_json(r))""")
        fact("dies on", before)
        back = follow(lambda a: a["alive"] and a["surface"] == "nauvis")
        after = mcp.tool("get_agent_status")
        fact("back after death", {"seen": back, "last_death": after.get("last_death")})
        assert after["unit_number"] != before["unit_number"], after
        assert after["last_death"]["surface"] == "vulcanus", after
        assert after["last_death"]["items_in_body"][0]["count"] == 7, after
        check("after dying on Vulcanus the AI character returns to Nauvis, its items stay there")

    try:
        for part in (
            setup,
            first_platform,
            cargo_rocket,
            platform_tools,
            orders,
            ride_up,
            at_vulcanus,
            ride_down,
            territories,
            exact_drop,
            way_home,
            death_far_away,
        ):
            try:
                part()
            except Exception as exc:
                problems.append(f"{part.__name__}: {type(exc).__name__}: {exc}")
                print("FAIL " + problems[-1], flush=True)
                try:
                    fact("state after failure", status())
                except Exception as error:
                    print(f"FACT no status: {error}", flush=True)
    finally:
        lua("""game.speed=1 rcon.print('{}')""")
    assert not problems, " | ".join(problems)
