# ruff: noqa: E501 -- the embedded Lua reads better on longer lines
"""Run the mod's Lua against a small stand-in world.

The stand-in rejects every member that is not in Factorio's runtime API, so misspelled or removed
calls fail here. It is not the engine: scripts/verify_engine.py covers real game behaviour.
"""

import json
import re
import unittest
from pathlib import Path

try:
    from lupa.lua52 import LuaRuntime
except ImportError:
    LuaRuntime = None

ROOT = Path(__file__).resolve().parents[1]
# An older version's folder may still sit beside the current one, so ask the packager.
MOD = ROOT / re.search(
    r'"(mod/factorio_llm_use_[^"]+)"', (ROOT / "scripts/package_mod.py").read_text()
).group(1)
MEMBERS = json.loads((Path(__file__).parent / "factorio_api_members.json").read_text())["classes"]

WORLD = r"""
local members = ...
local allowed = {}
for class, list in pairs(members) do
  allowed[class] = {valid = true, object_name = true}
  for name in pairs(list) do allowed[class][name] = true end
end
function object_(...) return object(...) end
function object(class, fields)
  local store = fields
  return setmetatable({}, {
    __index = function(_, k)
      if type(k) == "string" and not allowed[class][k] then error(class .. " has no member " .. k, 2) end
      return store[k]
    end,
    __newindex = function(_, k, v)
      assert(allowed[class][k], class .. " has no member " .. tostring(k))
      store[k] = v
    end,
    __len = function() return store.length or 0 end})
end

defines = {entity_status = {working = 1, no_power = 2, no_fuel = 3, full_output = 4},
  flow_precision_index = {one_minute = 1, ten_minutes = 2, one_hour = 3, ten_hours = 4},
  inventory = {chest = 1, item_main = 1, roboport_robot = 5, roboport_material = 6}, build_mode = {normal = 0, forced = 1},
  direction = {north = 0}, shooting = {not_shooting = 0}, rail_direction = {}, rail_connection_direction = {}}
prototypes = {item = {}, entity = {}, fluid = {water = {name = "water"}}}
for _, n in ipairs{"stone-furnace", "steel-furnace", "transport-belt", "steel-chest", "inserter",
                   "iron-plate", "splitter", "assembling-machine-2", "roboport"} do
  prototypes.item[n] = {name = n}
  prototypes.entity[n] = object("LuaEntityPrototype", {name = n, tile_width = 1, tile_height = 1, items_to_place_this = {{name = n, count = 1}},
    fast_replaceable_group = n:find("furnace") and "furnace" or n})
end
prototypes.entity["big-sand-rock"] = object("LuaEntityPrototype",
  {name = "big-sand-rock", count_as_rock_for_filtered_deconstruction = true})
prototypes.entity["tree-01"] = object("LuaEntityPrototype", {name = "tree-01"})
prototypes.entity["character"] = object("LuaEntityPrototype", {name = "character"})

world_entities, spilled, stock, next_unit = {}, {}, {}, 0
player_force = object("LuaForce", {name = "player",
  recipes = {["iron-gear-wheel"] = {enabled = true}, ["locked"] = {enabled = false}},
  is_chunk_charted = function(_, c) return c.x < 10 end,
  is_chunk_visible = function(_, c) return c.x < 5 end})
neutral = object("LuaForce", {name = "neutral"})
enemy = object("LuaForce", {name = "enemy"})
network = object("LuaLogisticNetwork", {network_id = 7, all_construction_robots = 50,
  available_construction_robots = 48,
  get_item_count = function(i) return stock[type(i) == "table" and i.name or i] or 0 end})
local function has(list, v)
  if type(list) ~= "table" then return list == v end
  for _, x in pairs(list) do if x == v then return true end end
  return false
end
local function corners(a) return a.left_top or a[1], a.right_bottom or a[2] end
local known = {area=1, position=1, radius=1, name=1, type=1, force=1, to_be_deconstructed=1, to_be_upgraded=1}
local function find(f)
  local out = {}
  for k in pairs(f) do assert(known[k], "unknown filter " .. tostring(k)) end
  for _, e in ipairs(world_entities) do
    local p, ok = e.position, e.valid
    if f.area then local a, b = corners(f.area)
      ok = ok and p.x >= a.x and p.x <= b.x and p.y >= a.y and p.y <= b.y end
    if f.position then local r = f.radius or 0.49
      ok = ok and math.abs(p.x - f.position.x) <= r and math.abs(p.y - f.position.y) <= r end
    if f.name then ok = ok and has(f.name, e.name) end
    if f.type then ok = ok and has(f.type, e.type) end
    if f.force then ok = ok and (f.force == e.force or f.force == e.force.name) end
    if f.to_be_deconstructed then ok = ok and e.to_be_deconstructed() end
    if f.to_be_upgraded then ok = ok and e.to_be_upgraded() end
    if ok then out[#out + 1] = e end
  end
  return out
end
surface = object("LuaSurface", {name = "nauvis",
  find_entities_filtered = find,
  count_entities_filtered = function(f) return #find(f) end,
  count_tiles_filtered = function() return 0 end,
  find_entity = function(n, p) return find{name = n, position = p}[1] end,
  find_logistic_networks_by_construction_area = function(p, force)
    assert(force == player_force) return p.x < 60 and {network} or {} end,
  spill_item_stack = function(p) spilled[#spilled + 1] = p return {} end})

function add(name, kind, x, y, extra)
  next_unit = next_unit + 1
  local marked, upgrade = false, nil
  extra = extra or {}
  local f = {name = name, type = kind, position = {x = x, y = y}, surface = surface, valid = true,
    unit_number = kind ~= "tree" and kind ~= "simple-entity" and next_unit or nil, direction = 0,
    force = player_force, quality = {name = "normal"}, prototype = prototypes.entity[name], filter_slot_count = 0}
  f.to_be_deconstructed = function() return marked end
  f.order_deconstruction = function(force) assert(force == player_force) marked = true return true end
  f.cancel_deconstruction = function() marked = false end
  f.to_be_upgraded = function() return upgrade ~= nil end
  f.order_upgrade = function(p) assert(p.force == player_force) upgrade = prototypes.entity[p.target.name] return true end
  f.cancel_upgrade = function() upgrade = nil return true end
  f.get_upgrade_target = function() return upgrade, {name = "normal"} end
  f.get_inventory = function() return nil end
  f.get_recipe = function() error("not a crafting machine") end
  for k, v in pairs(extra) do f[k] = v end
  local e = object("LuaEntity", f)
  world_entities[#world_entities + 1] = e
  return e
end
function chest_inventory(slots)
  local bar = slots + 1
  return object("LuaInventory", {length = slots, supports_bar = function() return true end,
    get_bar = function() return bar end, set_bar = function(b) bar = b or slots + 1 end,
    get_contents = function() return {} end})
end
function filtered(kind_slots)
  local filters = {}
  return {filter_slot_count = kind_slots, get_filter = function(i) return filters[i] end,
    set_filter = function(i, v) filters[i] = v end}
end
game = {surfaces = {nauvis = surface}, forces = {player = player_force, neutral = neutral, enemy = enemy}, tick = 1,
  -- As in the game: nil for every prototype without the get-by-unit-number flag.
  get_entity_by_unit_number = function() return nil end}
state = {agent = add("character", "character", 0, 0, {
  health = 100, insert = function() return 1 end,
  can_reach_entity = function(e) return math.abs(e.position.x) < 10 end})}
"""


def plain(value):
    if hasattr(value, "items"):
        keys = list(value.keys())
        if keys and keys == list(range(1, len(keys) + 1)):
            return [plain(value[k]) for k in keys]
        return {k: plain(value[k]) for k in keys}
    return value


@unittest.skipUnless(LuaRuntime, "pip install lupa to run the mod's Lua")
class ModLuaTests(unittest.TestCase):
    def setUp(self):
        self.lua = LuaRuntime(unpack_returned_tuples=True)
        members = self.lua.table_from(
            {c: self.lua.table_from(dict.fromkeys(names, True)) for c, names in MEMBERS.items()}
        )
        self.lua.execute(WORLD, members)
        for name in ("world", "robots", "agent", "blueprints", "stats"):
            source = (MOD / "lib" / f"{name}.lua").read_text(encoding="utf-8")
            loader = self.lua.eval("function(n, s) package.preload[n] = assert(load(s, n)) end")
            loader(f"lib.{name}", source)

    def table(self, value):
        if isinstance(value, dict):
            return self.lua.table_from({k: self.table(v) for k, v in value.items()})
        if isinstance(value, list):
            return self.lua.table_from([self.table(v) for v in value])
        return value

    def call(self, module, operation, **params):
        run = self.lua.eval(
            "function(m, o, p) return require('lib.' .. m).operations[o](state, p) end"
        )
        return plain(run(module, operation, self.table(params)))

    AREA = {"left_top": {"x": -100, "y": -100}, "right_bottom": {"x": 100, "y": 100}}

    def test_chest_limit_works_out_of_reach_and_can_be_cleared(self):
        self.lua.execute(
            "c = add('steel-chest','container',90,0,{get_inventory=(function() "
            "local i=chest_inventory(48) return function(n) return n==1 and i or nil end end)()})"
        )
        for limit, expected in [(2, 2), (0, 0), (48, None), (5, 5), (-1, None)]:
            r = self.call("agent", "configure_entity", position={"x": 90, "y": 0}, slot_limit=limit)
            settings = r.get("settings") or {}
            self.assertEqual(settings.get("slot_limit"), expected)

    def test_inserter_filters_replace_clear_and_reject_unknown_items(self):
        self.lua.execute("i = add('inserter','inserter',50,0,filtered(5))")
        spot = {"position": {"x": 50, "y": 0}}
        r = self.call(
            "agent", "configure_entity", **spot, filters=["iron-plate", {"name": "inserter"}]
        )
        self.assertEqual([f["name"] for f in r["settings"]["filters"]], ["iron-plate", "inserter"])
        self.assertTrue(r["settings"]["use_filters"])
        with self.assertRaisesRegex(Exception, "Unknown filter item"):
            self.call("agent", "configure_entity", **spot, filters=["nope"])
        self.assertEqual(self.lua.eval("i.get_filter(1).name"), "iron-plate")
        r = self.call("agent", "configure_entity", **spot, filters=[])
        self.assertFalse(r["settings"]["use_filters"])
        self.assertIsNone(self.lua.eval("i.get_filter(1)"))

    def test_unit_numbers_work_once_observed(self):
        self.lua.execute("i = add('inserter','inserter',50,0,filtered(5))")
        number = self.lua.eval("i.unit_number")
        with self.assertRaisesRegex(Exception, "observe it first"):
            self.call("agent", "configure_entity", unit_number=number, filters=["iron-plate"])
        with self.assertRaisesRegex(Exception, "observe it first"):
            self.call("robots", "robot_deconstruct", unit_numbers=[number])
        self.call(
            "agent", "configure_entity", unit_number=number, position={"x": 50, "y": 0}, filters=[]
        )
        self.call("agent", "configure_entity", unit_number=number, filters=["iron-plate"])
        self.assertEqual(
            self.call("robots", "robot_deconstruct", unit_numbers=[number])["marked"], 1
        )

    def test_batch_reports_each_failure_and_carries_on(self):
        self.lua.execute("""
script = {on_init = function() end, on_configuration_changed = function() end,
  on_event = function() end, active_mods = {base = "2.1.28"}}
defines.events = {on_tick = 1, on_script_path_request_finished = 2}
commands = {add_command = function() end}
remote = {add_interface = function(_, api) invoke_ = api.invoke end}
storage = {llm = state}
add('inserter','inserter',50,0,filtered(5)) add('inserter','inserter',52,0,filtered(5))""")
        self.lua.execute((MOD / "control.lua").read_text(encoding="utf-8"))

        def step(x, item):
            return {
                "operation": "configure_entity",
                "params": {"position": {"x": x, "y": 0}, "filters": [item]},
            }

        def batch(*steps, **options):
            invoke = self.lua.eval("function(p) return invoke_('batch', p) end")
            return plain(invoke(self.table({"steps": list(steps), **options})))

        order = {"operation": "robot_deconstruct", "params": {"positions": [{"x": 52, "y": 0}]}}
        r = batch(step(50, "iron-plate"), step(50, "nope"), step(99, "iron-plate"), order)
        self.assertEqual((r["steps"], r["succeeded"]), (4, 2))
        self.assertEqual([f["step"] for f in r["failed"]], [2, 3])
        self.assertIn("Unknown filter item", r["failed"][0]["error"])
        self.assertEqual([x["step"] for x in r["results"]], [4])
        self.assertEqual(r["results"][0]["result"]["marked"], 1)
        r = batch(step(50, "nope"), step(50, "iron-plate"), stop_on_error=True)
        self.assertEqual((r["succeeded"], r["not_run"]), (0, 1))
        r = batch(step(50, "iron-plate"), verbose=True)
        self.assertEqual(r["results"][0]["result"]["settings"]["filters"][0]["name"], "iron-plate")
        with self.assertRaisesRegex(Exception, "cannot be batched"):
            batch({"operation": "batch", "params": {}})

    def test_splitter_settings(self):
        self.lua.execute(
            "add('splitter','splitter',50,0,{splitter_input_priority='none',splitter_output_priority='none'})"
        )
        spot = {"position": {"x": 50, "y": 0}}
        r = self.call(
            "agent",
            "configure_entity",
            **spot,
            splitter_filter="iron-plate",
            splitter_output_priority="left",
        )
        self.assertEqual(r["settings"]["splitter_filter"], "iron-plate")
        self.assertEqual(r["settings"]["splitter_output_priority"], "left")
        r = self.call("agent", "configure_entity", **spot, splitter_filter="")
        self.assertNotIn("splitter_filter", r["settings"])

    def test_remote_settings_keep_their_limits(self):
        self.lua.execute(
            "add('steel-chest','container',400,0) add('inserter','inserter',5,5,{force=enemy})"
            " add('transport-belt','transport-belt',7,7)"
        )
        with self.assertRaisesRegex(Exception, "not on the map"):
            self.call("agent", "configure_entity", position={"x": 400, "y": 0}, slot_limit=1)
        with self.assertRaisesRegex(Exception, "another force"):
            self.call(
                "agent", "configure_entity", position={"x": 5, "y": 5}, filters=["iron-plate"]
            )
        with self.assertRaisesRegex(Exception, "no slot limit"):
            self.call("agent", "configure_entity", position={"x": 7, "y": 7}, slot_limit=1)

    def test_recipe_change_keeps_items_pushed_out(self):
        self.lua.execute(
            "add('assembling-machine-2','assembling-machine',50,0,{set_recipe=function() "
            "return {{name='iron-plate',quality='normal',count=8}} end,"
            "get_recipe=function() return {name='iron-gear-wheel'} end})"
        )
        r = self.call(
            "agent", "configure_entity", position={"x": 50, "y": 0}, recipe="iron-gear-wheel"
        )
        self.assertEqual(r["recipe"], "iron-gear-wheel")
        self.assertEqual(self.lua.eval("spilled[1].stack.count"), 8)
        self.assertFalse(self.lua.eval("spilled[1].allow_belts"))
        with self.assertRaisesRegex(Exception, "not researched"):
            self.call("agent", "configure_entity", position={"x": 50, "y": 0}, recipe="locked")

    def scenery(self):
        self.lua.execute(
            "add('big-sand-rock','simple-entity',10,10,{force=neutral})"
            " add('tree-01','tree',11,10,{force=neutral}) add('tree-01','tree',80,10,{force=neutral})"
            " for x=1,4 do add('stone-furnace','furnace',x,20) end add('steel-chest','container',9,9)"
        )

    def test_nature_removal_leaves_buildings_alone(self):
        self.scenery()
        r = self.call("robots", "robot_deconstruct", area=self.AREA, nature=True, dry_run=True)
        self.assertEqual((r["matched"], r["marked"], r["outside_robot_range"]), (3, 0, 1))
        r = self.call("robots", "robot_deconstruct", area=self.AREA, nature=True)
        self.assertEqual(r["marked"], 3)
        self.assertEqual(
            self.lua.eval("surface.count_entities_filtered{to_be_deconstructed=true}"), 3
        )
        self.assertEqual(
            self.call("robots", "robot_deconstruct", area=self.AREA, nature=True)["already_marked"],
            3,
        )
        self.call("robots", "robot_deconstruct", area=self.AREA, nature=True, cancel=True)
        self.assertEqual(
            self.lua.eval("surface.count_entities_filtered{to_be_deconstructed=true}"), 0
        )

    def test_an_area_alone_selects_nothing(self):
        self.scenery()
        with self.assertRaisesRegex(Exception, "nothing is selected by accident"):
            self.call("robots", "robot_deconstruct", area=self.AREA)

    def test_positions_can_be_limited_by_name(self):
        self.scenery()
        r = self.call(
            "robots", "robot_deconstruct", positions=[{"x": 9, "y": 9}], names=["big-sand-rock"]
        )
        self.assertEqual(r["matched"], 0)
        self.assertEqual(
            self.call("robots", "robot_deconstruct", positions=[{"x": 9, "y": 9}])["marked"], 1
        )

    def test_upgrade_marks_only_compatible_entities(self):
        self.scenery()
        self.lua.execute("stock['steel-furnace'] = 3")
        r = self.call(
            "robots",
            "robot_upgrade",
            area=self.AREA,
            names=["stone-furnace"],
            upgrade_to="steel-furnace",
        )
        self.assertEqual((r["marked"], r["item_in_network"]), (4, 3))
        with self.assertRaisesRegex(Exception, "cannot be upgraded in place"):
            self.call(
                "robots",
                "robot_upgrade",
                area=self.AREA,
                names=["steel-chest"],
                upgrade_to="steel-furnace",
            )
        status = self.call("robots", "construction_status", area=self.AREA)
        self.assertEqual(status["to_upgrade"], 4)
        self.assertEqual(status["missing_items"][0]["needed"], 4)
        self.assertEqual(status["missing_items"][0]["in_network"], 3)

    def test_status_explains_ghosts_out_of_range(self):
        self.lua.execute(
            "for _,x in ipairs{1,2,70} do add('entity-ghost','entity-ghost',x,1,"
            "{ghost_name='transport-belt',ghost_prototype=prototypes.entity['transport-belt']}) end"
            " stock['transport-belt']=1"
        )
        self.assertEqual(
            self.call("robots", "construction_status", area=self.AREA, brief=True)["remaining"], 3
        )
        r = self.call("robots", "construction_status", area=self.AREA)
        self.assertEqual((r["ghosts"], r["outside_robot_range"]), (3, 1))
        self.assertEqual(r["missing_items"][0]["needed"], 2)
        self.assertEqual(r["networks"][0]["available_construction_robots"], 48)

    def plan(self, entities):
        """A stored blueprint whose origin differs from where it is built, as in the game."""
        self.lua.globals()["bp"] = self.table(entities)
        self.lua.execute("""
record = setmetatable({valid=true,valid_for_read=true}, {__index = {object_name="LuaItemStack",
  get_blueprint_entities = function() return bp end, get_blueprint_tiles = function() return {} end,
  build_blueprint = function(p)
    build = p
    local out, blocked = {}, 0
    for _, e in pairs(bp) do
      local x, y = e.position.x + p.position.x - 0.5, e.position.y + p.position.y + 1
      local stop = false
      for _, o in pairs(surface.find_entities_filtered{position={x=x,y=y},radius=1}) do
        if o.type == "tree" or o.type == "simple-entity" then
          if p.build_mode == 1 then o.order_deconstruction(player_force) else stop = true end
        elseif o.type ~= "entity-ghost" and o.type ~= "character" and math.abs(o.position.x-x) < 0.5 then stop = true end
      end
      if stop then blocked = blocked + 1 else out[#out+1] = {e.name, x, y} end
    end
    if p.build_mode == 0 and blocked > 0 then return {} end
    local made = {}
    for i, g in ipairs(out) do made[i] = add("entity-ghost","entity-ghost",g[2],g[3],
      {ghost_name=g[1],ghost_prototype=prototypes.entity[g[1]],destroy=function() end}) end
    return made
  end}})
state.blueprints = setmetatable({valid=true}, {__index=function(_, i) return i == 1 and record or nil end, __len=function() return 1 end})
state.plans = {["1"] = {id="1", status="draft", surface="nauvis", force="player", components={{ref="stored/1",
  position={x=10,y=9}, direction=0, bounds={left_top={x=8,y=8},right_bottom={x=14,y=12}}}}}}""")

    BELTS = [{"name": "transport-belt", "position": {"x": x + 0.5, "y": 0}} for x in range(4)]

    def test_blocked_plan_names_the_rock_and_clear_nature_builds_through_it(self):
        self.lua.execute("add('big-sand-rock','simple-entity',12,10,{force=neutral})")
        self.plan(self.BELTS)
        with self.assertRaisesRegex(Exception, r"big-sand-rock \(12.0, 10.0\).*clear_nature=true"):
            self.call("blueprints", "plan_apply", plan_id="1", mode="ghosts")
        r = self.call("blueprints", "plan_apply", plan_id="1", mode="ghosts", clear_nature=True)
        self.assertEqual((r["created_ghosts"], r["not_placed_count"]), (4, 0))
        self.assertNotIn("check_error", r)
        self.assertEqual(
            self.lua.eval("surface.count_entities_filtered{to_be_deconstructed=true}"), 1
        )

    def test_pieces_without_a_ghost_are_listed_with_real_positions(self):
        self.lua.execute(
            "add('steel-chest','container',12,10) add('transport-belt','transport-belt',10,10)"
        )
        self.plan(self.BELTS)
        r = self.call("blueprints", "plan_apply", plan_id="1", mode="ghosts", clear_nature=True)
        self.assertNotIn("check_error", r)
        self.assertEqual((r["created_ghosts"], r["not_placed_count"]), (2, 2))
        found = {(m["position"]["x"], m["reason"], m.get("obstacle")) for m in r["not_placed"]}
        self.assertEqual(found, {(10, "already_built", None), (12, "blocked", "steel-chest")})

    def test_pieces_in_fog_are_reported_as_not_visible(self):
        self.lua.execute("player_force.is_chunk_visible = function() return false end")
        self.lua.execute("add('steel-chest','container',12,10)")
        self.plan(self.BELTS)
        r = self.call("blueprints", "plan_apply", plan_id="1", mode="ghosts", clear_nature=True)
        self.assertEqual(r["not_placed"][0]["reason"], "not_visible_on_map")

    def test_uncertain_positions_are_flagged(self):
        self.plan(self.BELTS)
        # Hide the obstacle's reason: nothing stands where the first and third belt are missing.
        self.lua.execute(
            "local real=record.build_blueprint getmetatable(record).__index.build_blueprint="
            "function(p) local g=real(p) return {g[2], g[4]} end"
        )
        r = self.call("blueprints", "plan_apply", plan_id="1", mode="ghosts", clear_nature=True)
        self.assertEqual(r["not_placed_count"], 2)
        self.assertTrue(r["positions_uncertain"])

    def test_bounds_match_the_position_measured_in_the_game(self):
        # Captured at x 40.5..45.5; the engine built it at x -14.5..-9.5, y -29.5.
        self.plan(
            [{"name": "transport-belt", "position": {"x": 40.5 + x, "y": 40.5}} for x in range(6)]
        )
        plan = self.lua.eval(
            "function(o, p) return require('lib.blueprints').operations.find_sites(state, p) end"
        )
        site = plain(
            plan(
                None,
                self.table(
                    {
                        "ref": "stored/1",
                        "area": {
                            "left_top": {"x": -12, "y": -29.5},
                            "right_bottom": {"x": -12, "y": -29.5},
                        },
                    }
                ),
            )
        )["sites"][0]
        self.assertEqual(
            site["bounds"], {"left_top": {"x": -15, "y": -30}, "right_bottom": {"x": -9, "y": -29}}
        )

    def test_area_summary_groups_and_puts_problems_first(self):
        self.lua.execute("""
local gear = {get_recipe = function() return {name = "iron-gear-wheel"} end}
for x = 1, 5 do add("assembling-machine-2", "assembling-machine", x, 30,
  {status = x == 1 and 4 or 1, get_recipe = gear.get_recipe}) end
for x = 1, 4 do add("stone-furnace", "furnace", x, 40, {status = 3, get_recipe = function() end}) end
for x = 1, 7 do add("transport-belt", "transport-belt", x, 50) end
add("entity-ghost", "entity-ghost", 9, 50, {ghost_name = "inserter", status = 9})""")
        r = self.call("stats", "area_summary", area=self.AREA)
        furnace, assembler = r["machines"]
        self.assertEqual((furnace["name"], furnace["statuses"]), ("stone-furnace", {"no_fuel": 4}))
        self.assertEqual(len(furnace["problems"]["no_fuel"]), 3)
        self.assertEqual(assembler["recipe"], "iron-gear-wheel")
        self.assertEqual(assembler["statuses"], {"working": 4, "full_output": 1})
        self.assertNotIn("problems", assembler)
        self.assertEqual(r["problem_count"], 4)
        self.assertEqual(r["without_status"], {"transport-belt": 7})
        self.assertEqual(r["ghosts"], {"inserter": 1})

    def test_observed_status_is_a_word(self):
        self.lua.execute("add('inserter','inserter',50,0,{status=2})")
        r = self.call("world", "observe", position={"x": 50, "y": 0}, radius=1)
        self.assertEqual(r["entities"][0]["status"], "no_power")

    def statistics(self):
        self.lua.execute("""
function flow(input, output)
  return object_("LuaFlowStatistics", {input_counts = input, output_counts = output,
    get_flow_count = function(p) assert(p.precision_index, "precision")
      return (p.category == "input" and input or output)[p.name] or 0 end})
end
player_force.get_item_production_statistics = function(s) assert(s == surface)
  return flow({["iron-plate"] = 600.04, ["steel-chest"] = 0}, {["iron-plate"] = 900}) end
player_force.get_fluid_production_statistics = function() return flow({water = 50}, {}) end""")

    def test_production_rates(self):
        self.statistics()
        r = self.call("stats", "production_stats")
        self.assertEqual(
            r["items"], [{"name": "iron-plate", "made": 600, "used": 900, "net": -300}]
        )
        self.assertEqual(r["fluids"][0]["made"], 50)
        r = self.call("stats", "production_stats", items=["steel-chest"], minutes=60)
        self.assertEqual(r["items"][0]["made"], 0)
        with self.assertRaisesRegex(Exception, "Unknown item or fluid"):
            self.call("stats", "production_stats", items=["nope"])
        with self.assertRaisesRegex(Exception, "minutes must be"):
            self.call("stats", "production_stats", minutes=5)

    def test_power_joins_poles_of_one_network(self):
        self.statistics()
        self.lua.execute("""
local subs = {}
local net = object_("LuaElectricNetwork", {sub_networks = subs,
  statistics = flow({inserter = 1000}, {["steam-engine"] = 750000}),
  flow_last_tick = {maximum_production = 750000, maximum_consumption = 1000000, total_transfer = 750000,
    consumption_satisfaction = 0.75, accumulator_energy = 5e6, accumulator_capacity = 1e7}})
for id = 1, 2 do subs[id] = object_("LuaElectricSubNetwork", {id = id, parent_network = net}) end
for x = 1, 6 do add("inserter", "electric-pole", x, 60, {electric_network = subs[x % 2 + 1]}) end""")
        r = self.call("stats", "power_stats")
        self.assertEqual(r["network_count"], 1)
        n = r["networks"][0]
        self.assertEqual(
            (n["available_mw"], n["demand_mw"], n["satisfaction_percent"]), (45, 60, 75)
        )
        self.assertEqual(n["producers"], [{"name": "steam-engine", "mw": 45}])
        self.assertEqual(n["accumulator_mj"], 5)

    def test_stock_adds_up_chests_and_roboports(self):
        self.lua.execute("""
local function holds(list, id) return function(i)
  if i == id then return object_("LuaInventory", {get_contents = function() return list end}) end end end
local plate = function(n) return {{name = "iron-plate", quality = "normal", count = n}} end
add("steel-chest", "container", 1, 1, {get_inventory = holds(plate(10), 1)})
add("steel-chest", "logistic-container", 2, 1, {get_inventory = holds(plate(30), 1),
  prototype = object_("LuaEntityPrototype", {logistic_mode = "storage"})})
add("steel-chest", "logistic-container", 3, 1, {get_inventory = holds(plate(5), 1),
  prototype = object_("LuaEntityPrototype", {logistic_mode = "requester"})})
add("roboport", "roboport", 5, 1, {get_inventory = holds({{name = "inserter", quality = "normal", count = 2}}, 5)})
network_ = object_("LuaLogisticNetwork", {network_id = 7, all_construction_robots = 50,
  available_construction_robots = 48, all_logistic_robots = 4, available_logistic_robots = 3})
player_force.logistic_networks = {nauvis = {network_}}""")
        r = self.call("stats", "item_stock", items=["iron-plate", "splitter"])
        plate, splitter = r["items"]
        self.assertEqual((plate["total"], plate["for_robots"], plate["place_count"]), (45, 30, 3))
        self.assertEqual(plate["places"][0], {"position": {"x": 2, "y": 1}, "count": 30})
        self.assertEqual((splitter["name"], splitter["total"]), ("splitter", 0))
        self.assertEqual(r["robots"][0]["construction_idle"], 48)
        r = self.call("stats", "item_stock")
        self.assertEqual(
            {i["name"]: i["total"] for i in r["items"]}, {"iron-plate": 45, "inserter": 2}
        )
        self.assertNotIn("places", r["items"][0])

    def test_site_search_reports_rocks(self):
        self.lua.execute("add('big-sand-rock','simple-entity',12,10,{force=neutral})")
        self.plan(self.BELTS)
        r = self.call(
            "blueprints",
            "find_sites",
            ref="stored/1",
            area={"left_top": {"x": 11, "y": 10}, "right_bottom": {"x": 11, "y": 10}},
        )
        self.assertEqual(r["sites"][0]["rocks"], 1)


if __name__ == "__main__":
    unittest.main()
