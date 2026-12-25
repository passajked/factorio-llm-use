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
  if store.valid == nil then store.valid = true end
  if store.object_name == nil then store.object_name = class end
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
  inventory = {fuel = 1, chest = 1, item_main = 1, roboport_robot = 5, roboport_material = 6, rocket_silo_rocket = 7,
    hub_main = 8, cargo_landing_pad_main = 9, cargo_unit = 10},
  rocket_silo_status = {building_rocket = 0, rocket_ready = 7},
  space_platform_state = {waiting_for_starter_pack = 0, starter_pack_on_the_way = 2, waiting_at_station = 7},
  cargo_destination = {station = 2, surface = 3, space_platform = 4}, build_mode = {normal = 0, forced = 1},
  direction = {north = 0}, shooting = {not_shooting = 0}, rail_direction = {front = 0, back = 1},
  rail_connection_direction = {left = 0, straight = 1, right = 2, none = 3},
  train_state = {on_the_path = 0, no_schedule = 1, no_path = 2, wait_signal = 4, wait_station = 7, destination_full = 9}}
prototypes = {item = {}, entity = {}, fluid = {water = {name = "water"}}}
for _, n in ipairs{"stone-furnace", "steel-furnace", "transport-belt", "steel-chest", "inserter",
                   "iron-plate", "splitter", "assembling-machine-2", "roboport"} do
  prototypes.item[n] = object("LuaItemPrototype", {name = n})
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
local known = {area=1, position=1, radius=1, name=1, type=1, force=1, to_be_deconstructed=1, to_be_upgraded=1, ghost_type=1}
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
    if f.ghost_type then ok = ok and e.type == "entity-ghost" and e.ghost_type == f.ghost_type end
    if f.force then ok = ok and (f.force == e.force or f.force == e.force.name) end
    if f.to_be_deconstructed then ok = ok and e.to_be_deconstructed() end
    if f.to_be_upgraded then ok = ok and e.to_be_upgraded() end
    if ok then out[#out + 1] = e end
  end
  return out
end
surface = object("LuaSurface", {name = "nauvis", get_territories = function() return {} end,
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
        for name in (
            "world",
            "robots",
            "agent",
            "blueprints",
            "stats",
            "space",
            "resources",
            "belts",
            "logistics",
            "wires",
            "research",
            "railkit",
            "trains",
            "markers",
            "territory",
        ):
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

    SPACE = """
prototypes.space_location = {nauvis = {name = "nauvis"}, vulcanus = {name = "vulcanus"}, gleba = {name = "gleba"}}
prototypes.item["space-platform-starter-pack"] = {name = "space-platform-starter-pack"}
function store(limit)
  local held = {}
  local function name(i) return type(i) == "table" and i.name or i end
  local inv = {max_weight = limit, get_contents = function() local out = {}
      for n, c in pairs(held) do if c > 0 then out[#out + 1] = {name = n, count = c, quality = "normal"} end end return out end,
    get_item_count = function(i) return held[name(i)] or 0 end,
    insert = function(i) held[i.name] = (held[i.name] or 0) + i.count return i.count end,
    remove = function(i) held[i.name] = held[i.name] - i.count return i.count end,
    is_empty = function() for _, c in pairs(held) do if c > 0 then return false end end return true end}
  local proxy = object_("LuaInventory", setmetatable({}, {__index = function(_, k)
    if k == "weight" then local w = 0 for _, c in pairs(held) do w = w + c end return w end return inv[k] end}))
  return proxy
end
local function by(id, inv) return function(i) return i == id and inv or nil end end
nauvis = object_("LuaPlanet", {name = "nauvis"}) vulcanus = object_("LuaPlanet", {name = "vulcanus"})
nauvis_surface = surface
landing = object_("LuaSurface", {name = "vulcanus", planet = vulcanus, get_territories = function() return {} end})
created_surface = false
vulcanus_fields = vulcanus
game.planets = {nauvis = nauvis, vulcanus = object_("LuaPlanet", {name = "vulcanus",
  create_surface = function() created_surface = true return landing end})}
rocket, hold, hub_store = store(100), store(), store()
bag = store()
silo_surface = object_("LuaSurface", {name = "base", planet = nauvis})
launches = {}
silo = add("rocket-silo", "rocket-silo", 5, 5, {surface = silo_surface, rocket_silo_status = 7, rocket_parts = 0,
  use_transitional_requests = false, get_inventory = by(7, rocket),
  prototype = object_("LuaEntityPrototype", {rocket_parts_required = 50}),
  launch_rocket = function(to, who) launches[#launches + 1] = {to = to, who = who} return true end})
person = {health = 100, surface = silo_surface, name_tag = "LLM engineer", can_reach_entity = function() return true end,
  get_main_inventory = function() return bag end}
state.agent = add("character", "character", 4, 4, person)
deck = object_("LuaSurface", {name = "platform-1", find_entities_filtered = function() return {} end})
section_filters = {}
local function sections_of() local list = {}
  local all = object_("LuaLogisticSections", {sections = list, add_section = function()
    local s = object_("LuaLogisticSection", {filters = {}, is_manual = true, group = "", index = 1, active = true})
    list[1] = s return s end})
  return function() return all end end
pods = {}
hatch = object_("LuaCargoHatch", {is_output_compatible = true, busy = false, reserved = false, create_cargo_pod = function()
  local rider
  local pod = add("cargo-pod", "cargo-pod", 0, 0, {surface = deck, get_inventory = by(10, hold),
    set_passenger = function(e) rider = e end, get_passenger = function() return rider end, destroy = function() pods.destroyed = true end})
  pods[#pods + 1] = pod return pod end})
hub = add("space-platform-hub", "space-platform-hub", 0, 0, {surface = deck, get_inventory = by(8, hub_store), health = 1,
  cargo_hatches = {hatch}, get_logistic_sections = sections_of(), request_missing_construction_materials = false,
  get_requester_point = function() return nil end})
ship = object_("LuaSpacePlatform", {index = 1, name = "Ship", state = 7, paused = false, hub = hub, surface = deck,
  space_location = prototypes.space_location.nauvis, weight = 1500000, damaged_tiles = {}})
waiting = object_("LuaSpacePlatform", {index = 2, name = "New", state = 0, paused = false,
  space_location = prototypes.space_location.nauvis, starter_pack = {name = "space-platform-starter-pack"}})
player_force.platforms = {[1] = ship, [2] = waiting}
player_force.is_space_platforms_unlocked = function() return true end
player_force.is_space_location_unlocked = function(n) return n ~= "gleba" end
player_force.create_space_platform = function(p) created = p return waiting end"""

    def space(self, operation, **params):
        return self.call("space", operation, **params)

    def silo(self, **params):
        return self.space("launch_rocket", unit_number=self.lua.eval("silo.unit_number"), **params)

    def set_up_space(self):
        self.lua.execute(self.SPACE)
        self.lua.execute("state.entity_refs = {[silo.unit_number] = silo, [hub.unit_number] = hub}")

    def test_launch_goes_to_the_platform_hub(self):
        self.set_up_space()
        with self.assertRaisesRegex(Exception, "rocket is empty"):
            self.silo(platform="Ship")
        self.lua.execute("rocket.insert{name='iron-plate', count=50}")
        r = self.silo(platform="Ship")
        self.assertEqual((r["passenger"], r["cargo"][0]["count"]), (False, 50))
        self.assertTrue(self.lua.eval("launches[1].to.station == hub and launches[1].who == nil"))

    def test_launch_refusals(self):
        self.set_up_space()
        self.lua.execute("rocket.insert{name='iron-plate', count=101}")
        with self.assertRaisesRegex(Exception, "overloaded"):
            self.silo(platform="Ship")
        with self.assertRaisesRegex(Exception, "Unknown platform"):
            self.silo(platform="Nope")
        self.lua.execute("ship.space_location = prototypes.space_location.vulcanus")
        with self.assertRaisesRegex(Exception, "not in orbit here; it is at vulcanus"):
            self.silo(platform="Ship")
        self.lua.execute("silo.rocket_silo_status = 0")
        with self.assertRaisesRegex(Exception, "No rocket is ready: building_rocket"):
            self.silo(platform="Ship")
        self.assertEqual(self.lua.eval("#launches"), 0)

    def test_new_platform_needs_its_starter_pack(self):
        self.set_up_space()
        self.lua.execute("rocket.insert{name='iron-plate', count=1}")
        with self.assertRaisesRegex(Exception, "starter pack"):
            self.silo(platform="New")
        self.lua.execute("rocket.insert{name='space-platform-starter-pack', count=1}")
        with self.assertRaisesRegex(Exception, "no hub yet"):
            self.silo(platform="New", board=True)
        self.silo(platform="New")
        self.assertTrue(self.lua.eval("launches[1].to.space_platform == waiting"))

    def test_boarding_needs_empty_pockets_and_follows_the_character(self):
        self.set_up_space()
        self.lua.execute("bag.insert{name='iron-plate', count=1}")
        with self.assertRaisesRegex(Exception, "inventory must be empty"):
            self.silo(platform="Ship", board=True)
        self.lua.execute("bag.remove{name='iron-plate', count=1}")
        self.assertTrue(self.silo(platform="Ship", board=True)["passenger"])
        self.assertTrue(self.lua.eval("launches[1].who == state.agent"))
        # The engine may hand over a new character object on arrival.
        self.lua.execute("""
old = state.agent
new = add("character", "character", 1, 1, {name_tag = "LLM engineer", surface = deck, health = 100, hub = hub})
pod = add("cargo-pod", "cargo-pod", 0, 0, {surface = deck, get_passenger = function() return new end})""")
        self.lua.execute("require('lib.space').pod_event(state, {cargo_pod = pod})")
        self.assertTrue(self.lua.eval("state.agent == new"))
        where = self.space("space_status", brief=True)["agent"]
        self.assertEqual((where["inside"], where["alive"]), ("platform_hub", True))
        with self.assertRaisesRegex(Exception, "inside a hub"):
            self.call("agent", "move_to", x=1, y=1)

    def test_drop_moves_items_from_hub_to_pod_and_gives_them_back_on_failure(self):
        self.set_up_space()
        self.lua.execute("hub_store.insert{name='iron-plate', count=30}")
        with self.assertRaisesRegex(Exception, "holds only 30"):
            self.space(
                "drop_from_platform", platform=1, items=[{"name": "iron-plate", "count": 31}]
            )
        self.lua.execute("ship.space_location = prototypes.space_location.vulcanus")
        r = self.space(
            "drop_from_platform",
            platform=1,
            items=[{"name": "iron-plate", "count": 20}],
            position={"x": 1, "y": 2},
        )
        self.assertEqual((r["planet"], r["dropped"][0]["count"]), ("vulcanus", 20))
        self.assertTrue(
            self.lua.eval("created_surface and pods[1].cargo_pod_destination.surface == landing")
        )
        self.assertEqual(self.lua.eval("hub_store.get_item_count('iron-plate')"), 10)
        with self.assertRaisesRegex(Exception, "not on this platform"):
            self.space("drop_from_platform", platform=1, agent=True)
        # Landing refused by the engine: the pod is removed and the items return to the hub.
        self.lua.execute(
            "local make = hatch.create_cargo_pod hub_hatches = hub.cargo_hatches "
            "hub_hatches[1] = object_('LuaCargoHatch', {is_output_compatible=true, busy=false, reserved=false, "
            "create_cargo_pod = function() local p = make() local m = getmetatable(p) "
            "m.__newindex = function() error('no landing') end return p end})"
        )
        with self.assertRaisesRegex(Exception, "no landing"):
            self.space(
                "drop_from_platform", platform=1, items=[{"name": "iron-plate", "count": 10}]
            )
        self.assertEqual(self.lua.eval("hub_store.get_item_count('iron-plate')"), 10)
        self.assertTrue(self.lua.eval("pods.destroyed"))

    def test_character_leaves_the_hub_before_entering_a_pod(self):
        self.set_up_space()
        self.lua.execute("""
ship.space_location = prototypes.space_location.vulcanus
local seat, rider = hub, nil
state.agent = add("character", "character", 0, 0, setmetatable({name_tag = "LLM engineer", surface = deck, health = 100,
  set_driving = function(on) if not on then seat = nil end return false end},
  {__index = function(_, k) if k == "hub" then return seat end end}))
hub.cargo_hatches[1] = object_("LuaCargoHatch", {is_output_compatible = true, busy = false, reserved = false,
  create_cargo_pod = function()
    pod = add("cargo-pod", "cargo-pod", 0, 0, {surface = deck, get_inventory = function() return hold end,
      set_passenger = function(e) if not seat then rider = e end end, get_passenger = function() return rider end})
    return pod end})""")
        r = self.space("drop_from_platform", platform=1, agent=True, position={"x": 0, "y": 0})
        self.assertEqual((r["passenger"], r["boarded"]), (True, "after leaving the hub"))
        self.assertTrue(self.lua.eval("pod.cargo_pod_destination.surface == landing"))

    def test_starter_pack_launched_by_the_game_counts_as_launched(self):
        self.set_up_space()
        self.lua.execute("waiting.state = 2 silo.rocket_silo_status = 0")
        self.assertTrue(self.silo(platform="New")["automatic"])

    def test_route_is_checked_and_converted(self):
        self.set_up_space()
        r = self.space(
            "set_platform_route",
            platform="Ship",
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
                    "wait": [
                        {"type": "item_count", "name": "iron-plate", "comparator": ">=", "count": 5}
                    ],
                },
            ],
        )
        stops = r["schedule"]["stops"]
        self.assertTrue(r["paused"])
        self.assertEqual(stops[0]["wait"][1], {"type": "time", "compare_type": "or", "ticks": 1800})
        self.assertEqual(stops[1]["wait"][0]["condition"]["comparator"], "≥")
        r = self.space("set_platform_route", platform="Ship", go_to_stop=2, paused=False)
        self.assertEqual((r["schedule"]["current"], r["paused"]), (2, False))
        for stops, message in [
            ([{"location": "gleba"}], "not unlocked"),
            ([{"location": "mars"}], "Unknown planet"),
            ([{"location": "nauvis", "wait": [{"type": "magic"}]}], "Unknown wait type"),
            ([{"location": "nauvis", "wait": [{"type": "time"}]}], "needs seconds"),
        ]:
            with self.assertRaisesRegex(Exception, message):
                self.space("set_platform_route", platform="Ship", stops=stops)

    def test_cargo_requests_replace_and_clear(self):
        self.set_up_space()
        r = self.space(
            "set_cargo_requests",
            platform="Ship",
            request_construction_materials=True,
            requests=[{"item": "iron-plate", "min": 100, "max": 200, "import_from": "nauvis"}],
        )
        self.assertEqual((r["requests"][0]["item"], r["requests"][0]["min"]), ("iron-plate", 100))
        self.assertTrue(r["request_construction_materials"])
        r = self.space("set_cargo_requests", platform="Ship", requests=[])
        self.assertEqual(r["requests"], {})
        for request, message in [
            ({"item": "nope", "min": 1}, "Unknown item"),
            ({"item": "iron-plate"}, "whole min"),
            ({"item": "iron-plate", "min": 5, "max": 1}, "below min"),
            ({"item": "iron-plate", "min": 5, "import_from": "gleba"}, "not unlocked"),
        ]:
            with self.assertRaisesRegex(Exception, message):
                self.space("set_cargo_requests", platform="Ship", requests=[request])
        with self.assertRaisesRegex(Exception, "rocket silo setting"):
            self.space("set_cargo_requests", platform="Ship", automatic_requests=True)

    def test_platforms_are_created_by_name(self):
        self.set_up_space()
        with self.assertRaisesRegex(Exception, "exists already"):
            self.space(
                "create_platform",
                name="Ship",
                planet="nauvis",
                starter_pack="space-platform-starter-pack",
            )
        self.space(
            "create_platform",
            name="Second",
            planet="nauvis",
            starter_pack="space-platform-starter-pack",
        )
        self.assertEqual(self.lua.eval("created.name"), "Second")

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

    MODULES = """
for _, n in ipairs{"productivity-module", "speed-module"} do prototypes.item[n] = {name = n, type = "module"} end
function machine(kind, name, x, held, refuses)
  local slots = {length = #held, index = 4}
  for i, module in ipairs(held) do
    slots[i] = {valid_for_read = module ~= "", name = module, quality = {name = "normal"},
      can_set_stack = function(stack) return stack.name ~= refuses end}
  end
  local e
  e = add(name, kind, x, 30, {get_module_inventory = function() return slots.length > 0 and setmetatable(slots,
    {__len = function() return slots.length end}) or nil end})
  return e
end
made = {}
rawset_create = function(p)
  made[#made + 1] = p
  local proxy = add("item-request-proxy", "item-request-proxy", p.position.x, p.position.y,
    {insert_plan = p.modules, removal_plan = p.removal_plan, item_requests = {{name = "speed-module", quality = "normal", count = 2}}})
  proxy_of = proxy
  return proxy
end
surface.create_entity = rawset_create"""

    def modules(self, modules=None, **params):
        return self.call("robots", "robot_modules", modules=modules, area=self.AREA, **params)

    def test_modules_are_swapped_only_where_they_differ(self):
        self.lua.execute(self.MODULES)
        self.lua.execute(
            "machine('lab','lab',1,{'speed-module','productivity-module'}) machine('lab','lab',5,"
            "{'productivity-module','productivity-module'}) machine('lab','lab',9,{'',''}) stock['productivity-module']=2"
        )
        r = self.modules(["productivity-module"], types=["lab"], dry_run=True)
        self.assertEqual((r["matched"], r["already_right"], r["marked"]), (3, 1, 0))
        self.assertEqual((r["to_insert"][0]["count"], r["to_insert"][0]["in_network"]), (3, 2))
        self.assertEqual(
            (r["to_remove"][0]["name"], r["to_remove"][0]["count"]), ("speed-module", 1)
        )
        self.assertEqual(self.lua.eval("#made"), 0)
        self.assertEqual(self.modules(["productivity-module"], types=["lab"])["marked"], 2)
        first = plain(self.lua.eval("made[1]"))
        self.assertEqual(
            first["modules"][0]["items"]["in_inventory"], [{"inventory": 4, "stack": 0, "count": 1}]
        )
        self.assertEqual(first["removal_plan"][0]["id"]["name"], "speed-module")

    def test_module_layouts_filling_gaps_and_clearing(self):
        self.lua.execute(self.MODULES)
        self.lua.execute(
            "machine('assembling-machine','assembling-machine-2',1,{'speed-module','','',''})"
        )
        mixed = [{"name": "productivity-module", "count": 1}, "speed-module"]
        r = self.modules(mixed, names=["assembling-machine-2"], dry_run=True)
        self.assertEqual(
            {e["name"]: e["count"] for e in r["to_insert"]},
            {"productivity-module": 1, "speed-module": 3},
        )
        r = self.modules(
            ["productivity-module"], names=["assembling-machine-2"], replace=False, dry_run=True
        )
        self.assertEqual((r["to_insert"][0]["count"], r["to_remove"]), (3, {}))
        r = self.modules([], names=["assembling-machine-2"], dry_run=True)
        self.assertEqual((r["to_insert"], r["to_remove"][0]["count"]), ({}, 1))

    def test_module_refusals(self):
        self.lua.execute(self.MODULES)
        self.lua.execute(
            "machine('lab','lab',1,{''},'productivity-module') machine('lab','lab',5,{})"
        )
        r = self.modules(["productivity-module"], types=["lab"])
        self.assertEqual((r["refused"], r["marked"], r["without_module_slots"]), (1, 0, 1))
        self.assertIn("not allowed", r["refused_examples"][0]["reason"])
        with self.assertRaisesRegex(Exception, "Not a module: iron-plate"):
            self.modules(["iron-plate"], types=["lab"])
        with self.assertRaisesRegex(Exception, "area with names or types"):
            self.modules(["speed-module"])

    def test_module_requests_keep_other_deliveries_and_can_be_cancelled(self):
        self.lua.execute(self.MODULES)
        self.lua.execute("""
fuel = {id = {name = "iron-plate"}, items = {in_inventory = {{inventory = 1, stack = 0, count = 5}}}}
old = {id = {name = "speed-module"}, items = {in_inventory = {{inventory = 4, stack = 0, count = 1}}}}
lab = machine('lab','lab',1,{''})
lab.item_request_proxy = add("item-request-proxy", "item-request-proxy", 1, 30, {insert_plan = {fuel, old},
  removal_plan = {}, destroy = function() gone = true end})""")
        self.assertEqual(self.modules(cancel=True, types=["lab"])["marked"], 1)
        kept = plain(self.lua.eval("made[1].modules"))
        self.assertEqual([k["id"]["name"] for k in kept], ["iron-plate"])
        self.assertTrue(self.lua.eval("gone"))

    def test_status_counts_item_deliveries(self):
        self.lua.execute(self.MODULES)
        self.lua.execute("machine('lab','lab',1,{'',''})")
        self.modules(["speed-module"], types=["lab"])
        r = self.call("robots", "construction_status", area=self.AREA)
        self.assertEqual((r["item_requests"], r["remaining"]), (1, 1))
        self.assertEqual(
            (r["missing_items"][0]["name"], r["missing_items"][0]["needed"]), ("speed-module", 2)
        )

    DELIVERY = """
prototypes.quality = {normal = {name = "normal"}}
player_force.character_logistic_requests = true
network.all_logistic_robots, network.available_logistic_robots = 5, 5
surface.find_logistic_network_by_position = function(p) return math.abs(p.x) < 25 and network or nil end
sections, held = {{is_manual = true}}, {}
-- Counts its sections live, as the game does.
point = setmetatable({targeted_items_deliver = {}, get_section = function(i) return sections[i] end,
  remove_section = function(i) table.remove(sections, i) return true end,
  add_section = function() local s = {is_manual = true, slots = {}}
    s.set_slot = function(i, v) s.slots[i] = v end sections[#sections + 1] = s return s end},
  {__index = function(_, k) if k == "sections_count" then return #sections end error("unexpected " .. k) end})
state.agent.get_requester_point = function() return point end
state.agent.get_item_count = function(i) return held[i.name] or 0 end
state.agent.get_main_inventory = function() return object_("LuaInventory", {count_empty_stacks = function() return 9 end}) end
add("roboport", "roboport", 0, 0, {logistic_cell = object_("LuaLogisticCell", {logistic_radius = 25})})"""

    def test_requested_items_are_asked_for_once_and_always_cleared(self):
        self.lua.execute(self.DELIVERY)
        self.lua.execute("stock['iron-plate'] = 40 held['iron-plate'] = 3")
        r = self.call("logistics", "request_items", items=[{"name": "iron-plate", "count": 10}])
        self.assertEqual(
            r["items"],
            [{"name": "iron-plate", "wanted": 10, "have": 3, "coming": 0, "in_network": 40}],
        )
        self.assertEqual(self.lua.eval("#sections"), 1)
        self.assertEqual(self.lua.eval("sections[1].slots[1].min"), 10)
        self.call("logistics", "cancel_requests")
        self.assertEqual(self.lua.eval("#sections"), 0)
        # A controller that vanished must not leave a standing request behind.
        self.call("logistics", "request_items", items=[{"name": "iron-plate", "count": 10}])
        self.lua.execute("game.tick = 1e6 require('lib.logistics').tick(state)")
        self.assertEqual(self.lua.eval("#sections"), 0)

    def test_requests_explain_why_nothing_can_be_delivered(self):
        self.lua.execute(self.DELIVERY)
        item = {"items": [{"name": "iron-plate", "count": 1}]}
        self.lua.execute("state.agent.position = {x = 40, y = 0}")
        with self.assertRaisesRegex(Exception, r"within 25 tiles of the roboport at 0.0, 0.0"):
            self.call("logistics", "request_items", **item)
        self.lua.execute("state.agent.position = {x = 0, y = 0} network.all_logistic_robots = 0")
        with self.assertRaisesRegex(Exception, "no logistic robots"):
            self.call("logistics", "request_items", **item)
        self.lua.execute("player_force.character_logistic_requests = false")
        with self.assertRaisesRegex(Exception, "logistic-robotics"):
            self.call("logistics", "request_items", **item)

    LIFE = """
agent_module = require("lib.agent")
state.spawned, room, game.tick = true, true, 100
defines.inventory.character_corpse = 1
player_force.get_spawn_position = function() return {x = 1, y = 1} end
surface.find_non_colliding_position = function(_, p) return room and p or nil end
surface.create_entity = function(p) return add(p.name, p.name, p.position.x, p.position.y, {
  health = 250, get_main_inventory = function() return object_("LuaInventory", {get_contents = function() return {} end}) end}) end
function die() local e = state.agent
  agent_module.died(state, {entity = e, cause = {valid = true, name = "locomotive"}})
  add("character-corpse", "character-corpse", e.position.x, e.position.y, {get_inventory = function()
    return object_("LuaInventory", {get_contents = function() return {{name = "coal", count = 7}} end}) end}) e.valid = false end
function run(ticks) for _ = 1, ticks do game.tick = game.tick + 1 agent_module.tick(state) end end"""

    def test_a_dead_character_returns_and_knows_where_its_body_is(self):
        self.lua.execute(self.LIFE)
        self.lua.execute("state.agent.position = {x = 30, y = 40} old = state.agent.unit_number")
        self.lua.execute("die() run(60)")
        with self.assertRaisesRegex(Exception, r"died at 30.0, 40.0 on nauvis \(locomotive\)"):
            self.call("agent", "agent_status")
        # Reports look at the character's surface, but must work without a character.
        self.assertEqual(self.lua.eval("require('lib.world').surface(state, {}).name"), "nauvis")
        self.lua.execute("room = false run(600)")
        self.assertIsNone(self.lua.eval("state.agent"))
        self.lua.execute("room = true run(600)")
        r = self.call("agent", "agent_status")
        self.assertNotEqual(r["unit_number"], self.lua.eval("old"))
        self.assertEqual(r["inventory"], {})
        self.assertEqual(r["last_death"]["cause"], "locomotive")
        self.assertEqual(r["last_death"]["body"]["position"], {"x": 30, "y": 40})
        self.assertEqual(r["last_death"]["items_in_body"][0]["count"], 7)

    def test_only_the_ai_character_counts_and_a_traveller_gets_time(self):
        self.lua.execute(self.LIFE)
        self.lua.execute(
            "local other = add('character', 'character', 5, 5) agent_module.died(state, {entity = other}) run(5)"
        )
        self.assertIsNone(self.lua.eval("state.last_death"))
        self.lua.execute("state.trip = {to = 'x', tick = 1} state.agent.valid = false run(5000)")
        self.assertIsNone(self.lua.eval("state.last_death"))
        self.lua.execute("state.trip = nil run(700)")
        self.assertTrue(self.lua.eval("state.agent.valid"))

    POLES = """
defines.wire_connector_id = {pole_copper = 5, power_switch_left_copper = 5, power_switch_right_copper = 6}
prototypes.entity.pole = object_("LuaEntityPrototype", {name = "pole", get_max_wire_distance = function() return 9 end})
wires_made = {}
local function connector(e, id, network)
  local c, links = nil, {}
  c = object_("LuaWireConnector", {owner = e, wire_connector_id = id, network_id = network or 0,
    is_ghost = e.type == "entity-ghost", connections = links,
    can_wire_reach = function() return true end,
    connect_to = function(o) links[#links + 1] = {target = o} o.connections[#o.connections + 1] = {target = c}
      wires_made[#wires_made + 1] = e.position.x .. ">" .. o.owner.position.x return true end})
  return c
end
function pole(x, network)
  local own = {}
  local e = add("pole", network and "electric-pole" or "entity-ghost", x, 0,
    {electric_network = network and {parent_network = {flow_last_tick = {maximum_production = network < 9 and 5 or 0}}},
    ghost_type = not network and "electric-pole" or nil, ghost_prototype = prototypes.entity.pole})
  own[5] = connector(e, 5, network) e.get_wire_connector = function(id) return own[id] end
  return e
end
function switch(x, left, right)
  local e, own = add("power-switch", "power-switch", x, 0), {}
  own[5], own[6] = connector(e, 5, left), connector(e, 6, right)
  e.get_wire_connector = function(id) return own[id] end
end"""

    def test_new_poles_join_the_base_with_the_fewest_wires(self):
        self.lua.execute(self.POLES)
        self.lua.execute("pole(0, 1) pole(3, 1) pole(9) pole(12) pole(20) pole(40)")
        r = self.call("wires", "wire_poles", area=self.AREA, dry_run=True)
        self.assertEqual((r["wires_added"], self.lua.eval("#wires_made")), (3, 0))
        r = self.call("wires", "wire_poles", area=self.AREA)
        self.assertEqual(sorted(self.lua.eval("wires_made").values()), ["12>20", "3>9", "9>12"])
        self.assertEqual((r["networks"], r["separate"][1]["poles"]), (2, 1))
        self.assertEqual([g["powered"] for g in r["separate"]], [True, False])
        self.assertFalse(r["all_powered"])
        self.assertEqual(self.call("wires", "wire_poles", area=self.AREA)["wires_added"], 0)

    def test_poles_never_bridge_a_power_switch(self):
        self.lua.execute(self.POLES)
        self.lua.execute("pole(0, 1) pole(6, 2) switch(3, 1, 2) pole(3)")
        r = self.call("wires", "wire_poles", area=self.AREA)
        self.assertEqual((r["wires_added"], r["networks"]), (1, 2))

    KIT = """
for _, n in ipairs{"straight-rail", "curved-rail-a", "curved-rail-b", "train-stop", "locomotive", "cargo-wagon"} do
  prototypes.entity[n] = object("LuaEntityPrototype", {name = n, tile_width = 2, tile_height = 2}) end
kept = nil
game.create_inventory = function() return setmetatable({}, {__len = function() return 1 end, __index = function(_, k)
  if k == "valid" then return true end if k ~= 1 then return nil end
  return object_("LuaItemStack", {valid_for_read = false, set_stack = function() end,
    set_blueprint_entities = function(list) kept = list end, get_blueprint_entities = function() return kept end,
    get_blueprint_tiles = function() return nil end}) end}) end"""

    def kit(self, kind, x=0, y=0, **params):
        self.lua.execute(self.KIT)
        done = self.call("railkit", "rail_kit", kind=kind, origin={"x": x, "y": y}, **params)
        rows = plain(self.lua.eval("kept"))
        return done, {(e["name"], e["position"]["x"], e["position"]["y"]): e for e in rows}

    def test_rail_pieces_join_where_their_origins_meet(self):
        _, corner = self.kit("junction", arms=["north", "east"])
        _, line = self.kit("line", 0, -18, direction="north", length=60)
        rails = {k[1:] for k in corner if k[0] == "straight-rail"}
        self.assertIn((3, -17), rails)
        self.assertIn(("straight-rail", 3, -19), line)
        self.assertIn(("straight-rail", -3, -77), line)
        _, full = self.kit("junction")
        # Extending a corner later must not move anything that stands there already.
        self.assertFalse(set(corner) - set(full))
        signals = [e for e in full.values() if "signal" in e["name"]]
        self.assertEqual(len(signals), 8)

    def test_station_lanes_hold_the_train_they_are_for(self):
        done, parts = self.kit("block_station", 96, 0, lanes=2, station_name="Ore", equip="load")
        self.assertEqual(
            [s["train_at"] for s in done["stops"]], [{"x": 129, "y": 77}, {"x": 137, "y": 77}]
        )
        self.assertEqual(done["counts"]["fast-inserter"], 2 * (4 * 12 + 1))
        stop = parts[("train-stop", 127, 77)]
        self.assertEqual((stop["station"], stop["manual_trains_limit"]), ("Ore", 1))
        for words, params in (
            ("too short", {"kind": "block_station", "wagons": 9}),
            ("1 or 2 station lanes", {"kind": "block_station", "lanes": 3}),
            ("even whole number", {"kind": "junction", "x": 1}),
            ("at most 9 blocks", {"kind": "grid", "columns": 4, "rows": 3}),
        ):
            with self.assertRaisesRegex(Exception, words):
                self.kit(**params)

    TRAINS = """
stop = add("train-stop", "train-stop", 2, 2, {backer_name = "Ore", trains_limit = 1, trains_count = 1, train_stop_priority = 50,
  connected_rail_direction = 0})
wagon_schedule = {}
engine = add("locomotive", "locomotive", 5, 5, {get_fuel_inventory = function() return object_("LuaInventory", {
  get_item_count = function() return fuel_left end}) end, burner = {currently_burning = nil}})
fuel_left = 0
schedule = object_("LuaSchedule", {interrupt_count = 0, set_records = function(r) wagon_schedule = r end,
  set_interrupts = function(i) schedule_interrupts = i end})
train = object_("LuaTrain", {id = 4, state = 2, manual_mode = false, speed = 0, group = "", front_stock = engine,
  carriages = {engine}, locomotives = {front_movers = {engine}, back_movers = {}}, get_contents = function() return {} end,
  get_fluid_contents = function() return {} end, get_schedule = function() return schedule end,
  schedule = {current = 1, records = {{station = "Ore"}, {station = "Gone"}}}})
game.train_manager = object_("LuaTrainManager", {get_trains = function(f) return (not f.train_id or f.train_id == 4) and {train} or {} end,
  get_train_stops = function() return {stop} end,
  request_train_path = function(q) return {amount_accessible = 0, accessible = {}} end})"""

    def test_train_changes_keep_the_group(self):
        self.lua.execute(self.TRAINS)
        records = [{"station": "Ore"}]
        done = self.call(
            "trains",
            "trains",
            train_id=4,
            group="Copper",
            schedule={"records": records},
            manual_mode=False,
        )
        self.assertEqual(
            (done["trains"][0]["group"], done["trains"][0]["state"]), ("Copper", "no_path")
        )
        self.assertEqual(plain(self.lua.eval("wagon_schedule")), records)
        with self.assertRaisesRegex(Exception, "No train has that ID"):
            self.call("trains", "trains", train_id=5, manual_mode=True)
        with self.assertRaisesRegex(Exception, "explicit train_id"):
            self.call("trains", "trains", manual_mode=True)

    def test_rail_report_explains_faults(self):
        self.lua.execute(self.TRAINS)
        found = self.call("trains", "rail_report", surface="nauvis")["problems"]
        self.assertEqual(
            [p["problem"] for p in found], ["Station without track", "Train is not running"]
        )
        self.assertIn("no fuel", found[1]["why"])
        self.lua.execute("fuel_left = 5")
        found = self.call("trains", "rail_report", surface="nauvis")["problems"]
        self.assertEqual(
            found[1]["stations"],
            {"Ore": "no track leads there", "Gone": "no station has this name"},
        )

    def test_station_settings(self):
        self.lua.execute(self.TRAINS)
        done = self.call(
            "agent",
            "configure_entity",
            name="train-stop",
            position={"x": 2, "y": 2},
            train_limit=2,
            station_priority=90,
        )
        self.assertEqual(
            (done["settings"]["train_limit"], done["settings"]["station_priority"]), (2, 90)
        )
        with self.assertRaisesRegex(Exception, "0 to 255"):
            self.call(
                "agent",
                "configure_entity",
                name="train-stop",
                position={"x": 2, "y": 2},
                station_priority=300,
            )

    def test_markers_replace_and_remove_only_their_own(self):
        self.lua.execute("""tags = {} prototypes.virtual_signal = {["signal-1"] = {}}
player_force.is_chunk_charted = function(_, c) return c.x < 10 end
player_force.add_chart_tag = function(surface, spec)
  if spec.position.x >= 320 then return nil end
  local tag tag = object_("LuaCustomChartTag", {text = spec.text, icon = spec.icon, position = spec.position,
    surface = surface, destroy = function() tags[tag].valid = false end})
  tags[tag] = {valid = true} getmetatable(tag).__index = (function(get) return function(t, k)
    if k == "valid" then return tags[t].valid end return get(t, k) end end)(getmetatable(tag).__index)
  return tag end""")
        at = {"x": 40, "y": -8}
        place = [
            {"name": "a", "position": at, "text": "first", "icon": "signal-1"},
            {"name": "far", "position": {"x": 900, "y": 0}, "text": "x"},
            {"name": "odd", "position": at, "icon": "nothing-like-this"},
            {"name": "empty", "position": at},
        ]
        r = self.call("markers", "map_markers", place=place)
        self.assertEqual(
            (r["placed"], [f["name"] for f in r["failed"]]), (1, ["far", "odd", "empty"])
        )
        self.assertIn("not explored", r["failed"][0]["error"])
        self.assertEqual(r["markers"][0]["icon"], "signal-1")
        r = self.call(
            "markers", "map_markers", place=[{"name": "a", "position": at, "text": "new"}]
        )
        self.assertEqual([m["text"] for m in r["markers"]], ["new"])
        r = self.call("markers", "map_markers", remove=["a", "b"])
        self.assertEqual((r["removed"], r["failed"][0]["name"]), (["a"], "b"))
        self.assertFalse(r["markers"])

    GUARDED = """
units = {object_("LuaSegmentedUnit", {valid = true, unit_number = 5, health = 900, max_health = 1000,
  prototype = {name = "small-demolisher"}, get_body_nodes = function() return {{x = 200, y = 10}} end})}
land = object_("LuaTerritory", {get_segmented_units = function() return units end,
  get_chunks = function() return {{x = 5, y = 0}, {x = 6, y = 0}, {x = 12, y = 0}} end})
rawset(surface, "get_territories", function() return {land} end)
rawset(surface, "get_territory_for_chunk", function(c) if c.y == 0 and c.x >= 5 then return land end end)"""

    def test_demolisher_report_knows_explored_land_only(self):
        self.lua.execute(self.GUARDED)
        box = {"left_top": {"x": 150, "y": 0}, "right_bottom": {"x": 170, "y": 20}}
        r = self.call("territory", "demolisher_report", surface="nauvis", area=box)
        row = r["territories"][0]
        self.assertEqual((row["distance"], row["explored_chunks"]), (160, 2))
        self.assertEqual(row["explored_bounds"]["right_bottom"]["x"], 224)
        self.assertEqual(row["demolishers"][0]["head"], {"x": 200, "y": 10})
        self.assertEqual((r["safe_radius"], r["nearest_unexplored"]), (160, 320))
        self.assertEqual((r["area"]["verdict"], r["area"]["guarded_chunks"]), ("guarded", 1))
        box = {"left_top": {"x": 0, "y": 0}, "right_bottom": {"x": 160, "y": 32}}
        r = self.call("territory", "demolisher_report", surface="nauvis", area=box)
        self.assertEqual((r["area"]["verdict"], r["area"]["chunks"]), ("free", 5))
        box = {"left_top": {"x": 300, "y": 40}, "right_bottom": {"x": 340, "y": 50}}
        r = self.call("territory", "demolisher_report", surface="nauvis", area=box)
        self.assertEqual(r["area"]["verdict"], "partly_unexplored")

    def test_guarded_land_is_refused_until_allowed_or_cleared(self):
        self.lua.execute(self.GUARDED)
        refuse = self.lua.eval(
            "function(x, yes) require('lib.territory').refuse_at(player_force, surface, {x = x, y = 4}, yes) end"
        )
        refuse(159, None)
        with self.assertRaisesRegex(Exception, "small-demolisher.*allow_demolisher_territory"):
            refuse(161, None)
        refuse(161, True)
        self.lua.execute("units = {}")
        refuse(161, None)

    RESEARCH = """
defines.inventory.lab_input = 1 helpers = {table_to_json = function() return "do it" end}
local techs, queue = {}, {}
function tech(name, packs, needs, extra)
  local f = {name = name, enabled = true, researched = false, prerequisites = {}, saved_progress = 0,
    research_unit_count = 100, research_unit_energy = 1800, research_unit_ingredients = {},
    prototype = object_("LuaTechnologyPrototype", {research_trigger = extra})}
  for _, pack in ipairs(packs) do table.insert(f.research_unit_ingredients, {name = pack, amount = 1}) end
  for _, other in ipairs(needs or {}) do f.prerequisites[other] = techs[other] end
  techs[name] = object_("LuaTechnology", f)
end
player_force.technologies = techs player_force.research_progress = 0
-- As in the game: what is not allowed is dropped without a word.
player_force.add_research = function(name) queue[#queue + 1] = techs[name] return true end
local meta = getmetatable(player_force) local get, set = meta.__index, meta.__newindex
meta.__index = function(t, k) if k == "research_queue" then return queue end
  if k == "current_research" then return queue[1] end return get(t, k) end
meta.__newindex = function(t, k, v) if k ~= "research_queue" then return set(t, k, v) end
  queue = {} for _, name in ipairs(v or {}) do queue[#queue + 1] = techs[name] end end
tech("a", {"red"}) tech("b", {"red"}, {"a"}) tech("c", {"red", "space"}) tech("done", {"red"})
techs.done.researched = true tech("dig", {}, nil, {type = "mine-entity", entity = "calcite"})
for i = 1, 6 do tech("x" .. i, {"red"}) end
add("lab", "lab", 0, 0, {get_inventory = function() return object_("LuaInventory", {
  get_contents = function() return {{name = "red", count = 5}} end}) end})"""

    def queued(self, **params):
        return [t["name"] for t in self.call("research", "research", **params)["queue"]]

    def test_research_queue_can_be_reordered_and_shortened(self):
        self.lua.execute(self.RESEARCH)
        self.queued(start="x1")
        self.queued(start="a")
        self.queued(start="b")
        # Its queued prerequisite moves along, and a removal takes dependent ones out.
        self.assertEqual(self.queued(start="b", first=True), ["a", "b", "x1"])
        self.assertEqual(self.queued(start="c", first=True), ["c", "a", "b", "x1"])
        r = self.call("research", "research", remove="a")
        self.assertEqual((r["removed"], r["queue_free"]), (["a", "b"], 5))
        self.assertEqual(r["queue"][0]["packs_not_in_labs"], ["space"])
        r = self.call("research", "research")
        self.assertEqual(r["available"][0]["packs"], ["red"])
        self.assertNotIn("x1", r["available"][0]["technologies"])
        self.assertEqual(r["unlocked_by_doing"][0]["trigger"]["entity"], "calcite")

    def test_refused_research_says_why(self):
        self.lua.execute(self.RESEARCH)
        for name, words in (
            ("b", "needs these first: a"),
            ("done", "already researched"),
            ("dig", "not researched in labs"),
            ("nope", "Unknown technology"),
        ):
            with self.assertRaisesRegex(Exception, words):
                self.queued(start=name)
        for name in ("x1", "x2", "x3", "x4", "x5", "x6", "a"):
            self.queued(start=name)
        with self.assertRaisesRegex(Exception, "queue is full"):
            self.queued(start="c")
        with self.assertRaisesRegex(Exception, "already in the queue, at place 7"):
            self.queued(start="a")

    BELT_LINES = """
prototypes.recipe = {smelt = object_("LuaRecipePrototype", {categories = {"smelting"},
  ingredients = {{type = "item", name = "iron-ore"}}, products = {{type = "item", name = "iron-plate"}}})}
prototypes.item.coal = object_("LuaItemPrototype", {name = "coal", type = "item", fuel_categories = {"chemical"}})
prototypes.entity.lab = object_("LuaEntityPrototype", {name = "lab", lab_inputs = {"red-science"}})
local all = {}
local function line_(owner, index)
  local l = {owner = owner, index = index, line_length = 1, output_lines = {}, input_lines = {}, length = 0, items = {}}
  l.get_contents = function() local out = {}
    for name, count in pairs(l.items) do out[#out + 1] = {name = name, count = count} end return out end
  l.get_detailed_contents = function() local out = {}
    for name in pairs(l.items) do out[#out + 1] = {stack = {name = name}, position = 0} end return out end
  l.get_line_item_position = function() return owner.position end
  return l, object_("LuaTransportLine", l)
end
function belt(x, y, direction, kind)
  local lines, raw, e = {}, {}, nil
  e = add(kind or "transport-belt", kind or "transport-belt", x, y, {direction = direction or 4,
    bounding_box = {left_top = {x = x - 0.4, y = y - 0.4}, right_bottom = {x = x + 0.4, y = y + 0.4}},
    get_max_transport_line_index = function() return 2 end,
    get_transport_line = function(i) return lines[i] end,
    get_item_insert_specification = function(p) return p.y > y and 2 or 1, 0 end})
  for i = 1, 2 do raw[i], lines[i] = line_(e, i) end
  all[e] = {raw = raw, lines = lines}
  return e
end
-- Neighbours as the game gives them: a belt's output is the belt in front of it.
function wire()
  local step = {[0] = {0, -1}, [4] = {1, 0}, [8] = {0, 1}, [12] = {-1, 0}}
  for e in pairs(all) do e.belt_neighbours, e.belt_shape = {inputs = {}, outputs = {}}, "straight" end
  for e in pairs(all) do
    local s = step[e.direction]
    for o in pairs(all) do
      if o.position.x == e.position.x + s[1] and o.position.y == e.position.y + s[2] and (o.direction + 8) % 16 ~= e.direction then
        table.insert(e.belt_neighbours.outputs, o) table.insert(o.belt_neighbours.inputs, e)
      end
    end
  end
end
function put(e, i, name, count) all[e].raw[i].items[name] = count all[e].raw[i].length = all[e].raw[i].length + count end
function row_(x, y, n) local first, last
  for k = 0, n - 1 do last = belt(x + k, y) first = first or last end
  return first, last end
function move(from, to, extra)
  local e = {pickup_position = from.position, drop_position = to.position, pickup_target = from, drop_target = to,
    use_filters = false, inserter_filter_mode = "whitelist"}
  for k, v in pairs(extra or {}) do e[k] = v end
  return add("inserter", "inserter", from.position.x, from.position.y - 1, e)
end
function chest(x, y, item) return add("steel-chest", "container", x, y, {get_output_inventory = function()
  return {get_contents = function() return {{name = item, count = 5}} end} end}) end"""

    def test_read_belt_finds_coal_in_front_of_labs_and_its_source(self):
        self.lua.execute(self.BELT_LINES)
        self.lua.execute("""first, last = row_(0.5, 0.5, 6) wire()
lab = add('lab', 'lab', 4.5, -3) c = chest(1.5, -2, 'coal')
local b = surface.find_entities_filtered{position = {x=4.5,y=0.5}, type = 'transport-belt'}[1]
local at = surface.find_entities_filtered{position = {x=1.5,y=0.5}, type = 'transport-belt'}[1]
move(b, lab) move(c, at, {drop_position = {x = 1.5, y = 0.3}})
put(b, 1, 'coal', 4) put(last, 1, 'coal', 4) put(first, 2, 'red-science', 2)""")
        r = self.call("belts", "read_belt", position={"x": 0.5, "y": 0.5})
        self.assertEqual(r["lanes"]["left"]["side"], "north")
        self.assertEqual(r["lanes"]["right"]["here"], [{"item": "red-science", "count": 2}])
        self.assertEqual(r["lanes"]["left"]["goes_to"]["takers"][0]["takes"], ["science packs"])
        self.assertEqual(r["lanes"]["left"]["goes_to"]["ends"][0]["position"]["x"], 5.5)
        self.assertEqual(len(r["problems"]), 1)
        problem = r["problems"][0]
        # The four at the very end are past the lab and block nothing by themselves.
        self.assertEqual(
            (problem["item"], problem["count"], problem["lanes"]), ("coal", 4, ["left"])
        )
        self.assertTrue(problem["lane_full_there"])
        self.assertEqual(problem["put_on_by"][0]["at"], [{"x": 1.5, "y": -2}])

    def test_read_belt_accepts_fuel_and_filters_and_side_loading(self):
        self.lua.execute(self.BELT_LINES)
        self.lua.execute("""first, last = row_(0.5, 0.5, 3)
for y = -0.5, 3.5 do belt(3.5, y, 8) end wire()
furnace = add('stone-furnace', 'furnace', 6, 1.5, {get_recipe = function() return nil end,
  prototype = object_('LuaEntityPrototype', {crafting_categories = {smelting = true}}),
  burner = object_('LuaBurner', {fuel_categories = {chemical = true}})})
local at = surface.find_entities_filtered{position = {x=3.5,y=1.5}, type = 'transport-belt'}[1]
i = move(at, furnace) put(first, 1, 'coal', 2)""")
        spot = {"position": {"x": 0.5, "y": 0.5}}
        r = self.call("belts", "read_belt", **spot)
        self.assertFalse(r["problems"])
        self.assertEqual([e["lane"] for e in r["lanes"]["left"]["goes_to"]["ends"]], ["right"])
        r2 = self.call("belts", "read_belt", position={"x": 3.5, "y": 2.5})
        self.assertEqual(r2["lanes"]["right"]["comes_from"]["belts"], 7)
        self.assertEqual(r2["lanes"]["left"]["comes_from"]["belts"], 4)
        top = self.call("belts", "read_belt", position={"x": 3.5, "y": -0.5})["lanes"]
        self.assertFalse(top["left"]["goes_to"]["side_belts"])
        side = top["right"]["goes_to"]["side_belts"]
        self.assertEqual([(s["position"]["x"], s["items"]) for s in side], [(2.5, {})])
        self.lua.execute("""i.use_filters = true i.filter_slot_count = 1
i.get_filter = function() return {name = 'iron-ore'} end""")
        r = self.call("belts", "read_belt", **spot)
        self.assertEqual(r["problems"][0]["item"], "coal")
        with self.assertRaisesRegex(Exception, "No belt"):
            self.call("belts", "read_belt", position={"x": 50, "y": 50})

    MINES = """
defines.entity_status.no_minable_resources = 5
local function resource(name, category, extra)
  local fields = {name = name, type = "resource", resource_category = category,
    mineable_properties = {mining_time = 1, products = {{type = extra and "fluid" or "item", name = name, amount = extra and 10 or 1}}}}
  if extra then fields.infinite_resource, fields.normal_resource_amount = true, 300000
    fields.minimum_resource_amount, fields.infinite_depletion_resource_amount = 60000, 10 end
  prototypes.entity[name] = object_("LuaEntityPrototype", fields)
end
resource("iron-ore", "basic-solid") resource("coal", "basic-solid") resource("crude-oil", "basic-fluid", true)
prototypes.entity.drill = object_("LuaEntityPrototype", {name = "drill", mining_speed = 0.5,
  resource_categories = {["basic-solid"] = true}, resource_drain_rate_percent = 100})
prototypes.entity.pumpjack = object_("LuaEntityPrototype", {name = "pumpjack", mining_speed = 1,
  resource_categories = {["basic-fluid"] = true}, resource_drain_rate_percent = 100})
function ore(name, x, y, amount) return add(name, "resource", x, y, {amount = amount, force = neutral}) end
function drill(x, y, status, name, extra)
  local e = {status = status or 1, speed_bonus = 0, productivity_bonus = 0.5,
    mining_area = {left_top = {x = x - 2.5, y = y - 2.5}, right_bottom = {x = x + 2.5, y = y + 2.5}}}
  for k, v in pairs(extra or {}) do e[k] = v end
  return add(name or "drill", "mining-drill", x, y, e)
end
made = {["iron-ore"] = 45, ["crude-oil"] = 900}
local function flows() return object_("LuaFlowStatistics", {get_flow_count = function(p) return made[p.name] or 0 end}) end
player_force.get_item_production_statistics = flows player_force.get_fluid_production_statistics = flows"""

    def test_mine_report_shares_overlapping_ore_and_dates_the_end(self):
        self.lua.execute(self.MINES)
        # Two drills share the middle tile. Each swings 30 times a minute.
        self.lua.execute(
            "ore('iron-ore',0,0,1800) ore('iron-ore',2,0,3600) ore('iron-ore',4,0,5400) drill(0,0) drill(4,0) drill(50,0,5)"
        )
        r = self.call("resources", "mine_report")
        mine = r["mines"][0]
        self.assertEqual((mine["drills"], mine["ore_left"]), (2, 10800))
        self.assertEqual((mine["full_speed_per_minute"], mine["hours_at_full_speed"]), (90, 3))
        # 45 items a minute with 50% productivity is 30 ore a minute.
        self.assertEqual((mine["recent_per_minute"], mine["hours_at_recent_rate"]), (45, 6))
        self.assertEqual(
            mine["first_dry"][0], {"position": {"x": 0, "y": 0}, "ore": 3600, "hours": 2}
        )
        self.assertEqual((r["dry_drill_count"], r["dry_drills"][0]["position"]["x"]), (1, 50))
        self.assertEqual(r["totals"][0]["ore_left"], 10800)

    def test_separate_mines_and_other_ore_stay_separate(self):
        self.lua.execute(self.MINES)
        self.lua.execute(
            "ore('iron-ore',0,0,100) ore('iron-ore',40,0,900) ore('coal',10,0,50) drill(0,0) drill(40,0,4) drill(10,0)"
        )
        r = self.call("resources", "mine_report")
        self.assertEqual(
            [(m["resource"], m["ore_left"]) for m in r["mines"]],
            [("coal", 50), ("iron-ore", 100), ("iron-ore", 900)],
        )
        # Only the first iron drill works, so all recent iron is counted there.
        self.assertEqual([m.get("recent_per_minute") for m in r["mines"][1:]], [45, 0])
        self.assertNotIn("hours_at_recent_rate", r["mines"][2])
        self.assertEqual(len(self.call("resources", "mine_report", resource="coal")["mines"]), 1)

    def test_oil_falls_to_a_floor(self):
        self.lua.execute(self.MINES)
        self.lua.execute(
            "ore('crude-oil',0,0,660000) ore('crude-oil',9,0,60000) drill(0,0,1,'pumpjack',{productivity_bonus=0})"
            " drill(9,0,1,'pumpjack',{productivity_bonus=0})"
        )
        mine = self.call("resources", "mine_report")["mines"][0]
        self.assertEqual((mine["yield_percent"], mine["floor_yield_percent"]), (240, 40))
        self.assertEqual((mine["full_speed_per_minute"], mine["floor_per_minute"]), (1440, 240))
        # 10 of 300000 every second is 12 points an hour, for the one well above its floor.
        self.assertEqual(mine["yield_points_lost_per_hour"], 12)
        self.assertAlmostEqual(mine["hours_to_floor_at_full_speed"], 16.7)

    def test_a_rich_well_stops_at_a_fifth_of_its_first_yield(self):
        self.lua.execute(self.MINES)
        self.lua.execute(
            "ore('crude-oil',0,0,660000).initial_amount = 1500000 drill(0,0,1,'pumpjack')"
        )
        mine = self.call("resources", "mine_report")["mines"][0]
        self.assertEqual((mine["yield_percent"], mine["floor_yield_percent"]), (220, 100))

    def test_patches_are_joined_sorted_and_only_from_the_charted_map(self):
        self.lua.execute(self.MINES)
        self.lua.execute(
            "for x = 0, 19 do ore('iron-ore', 100.5 + x, 0.5, 10) end ore('iron-ore', 30.5, 0.5, 7)"
            " ore('iron-ore', 900.5, 0.5, 5) drill(101, 0)"
        )
        r = self.call("resources", "find_patches", resource="iron-ore")
        self.assertEqual(
            [(p["ore"], p["tiles"], p["own_drills"]) for p in r["patches"]],
            [(7, 1, 0), (200, 20, 1)],
        )
        self.assertIn("not charted", r["note"])
        r = self.call(
            "resources",
            "find_patches",
            resource="iron-ore",
            near={"x": 120, "y": 0},
            min_amount=100,
        )
        self.assertEqual((r["patch_count"], r["patches"][0]["distance"]), (1, 10))
        with self.assertRaisesRegex(Exception, "Unknown resource"):
            self.call("resources", "find_patches", resource="iron-plate")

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
