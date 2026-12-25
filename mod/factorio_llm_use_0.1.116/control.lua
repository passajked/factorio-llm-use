local agent = require("lib.agent")
local world = require("lib.world")
local blueprints = require("lib.blueprints")
local robots = require("lib.robots")
local stats = require("lib.stats")
local space = require("lib.space")
local resources = require("lib.resources")
local belts = require("lib.belts")
local logistics = require("lib.logistics")
local wires = require("lib.wires")
local research = require("lib.research")
local railkit = require("lib.railkit")
local trains = require("lib.trains")
local markers = require("lib.markers")
local territory = require("lib.territory")

local function state()
  storage.llm = storage.llm or {cache = {}, cache_order = {}}
  return storage.llm
end

local operations = {}
for _, group in ipairs({agent.operations, world.operations, blueprints.operations,
                         robots.operations, stats.operations, space.operations,
                         resources.operations, belts.operations, logistics.operations, wires.operations, research.operations,
                         railkit.operations, trains.operations, markers.operations,
                         territory.operations}) do
  for name, handler in pairs(group) do operations[name] = handler end
end
-- Several quick operations in one request, in order and in one game tick. Each keeps its own
-- checks. A failed step changes nothing itself and does not undo the steps before it.
local BATCHABLE = {configure_entity = true, transfer_items = true, place_entity = true,
                   robot_deconstruct = true, robot_upgrade = true, robot_modules = true}
local MAX_STEPS = 200
operations.batch = function(s, p)
  assert(type(p.steps) == "table" and #p.steps > 0, "steps are required")
  assert(#p.steps <= MAX_STEPS, "At most " .. MAX_STEPS .. " steps in one batch")
  for i, step in ipairs(p.steps) do
    assert(BATCHABLE[step.operation], "Step " .. i .. " cannot be batched: " .. tostring(step.operation))
  end
  local result = {steps = #p.steps, succeeded = 0, failed = {}, results = {}}
  for i, step in ipairs(p.steps) do
    local ok, value = pcall(operations[step.operation], s, step.params or {})
    if ok then
      result.succeeded = result.succeeded + 1
      if step.operation ~= "configure_entity" or p.verbose then
        result.results[#result.results + 1] = {step = i, result = value}
      end
    else
      result.failed[#result.failed + 1] = {step = i, error = tostring(value)}
      if p.stop_on_error then result.not_run = #p.steps - i break end
    end
  end
  return result
end
operations.ping = function(s)
  s.heartbeat = game.tick
  return {version = "0.1.116", factorio_version = script.active_mods.base,
          connected_players = #game.connected_players, capabilities = operations.help(s)}
end
operations.help = function()
  local names = {}
  for name in pairs(operations) do names[#names + 1] = name end
  table.sort(names)
  return names
end

commands.add_command("llm-use", "Factorio LLM Use RCON bridge", function(command)
  if command.player_index then return end
  local request = helpers.json_to_table(command.parameter or "")
  if type(request) ~= "table" or type(request.id) ~= "string" then
    rcon.print(helpers.table_to_json({ok = false, error = "Invalid request"}))
    return
  end
  local s = state()
  s.heartbeat = game.tick
  local cached = s.cache[request.id]
  if cached then rcon.print(cached) return end
  local handler = operations[request.operation]
  local ok, result = pcall(function()
    assert(handler, "Unknown operation: " .. tostring(request.operation))
    space.refind(s)
    return handler(s, request.params or {})
  end)
  local encoded, response = pcall(helpers.table_to_json, {id = request.id, ok = ok, tick = game.tick,
    result = ok and result or nil, error = not ok and tostring(result) or nil})
  if not encoded then
    response = helpers.table_to_json({id = request.id, ok = false, tick = game.tick,
      error = "Result could not be serialized; inspect actual state before retrying: " .. tostring(response)})
  end
  s.cache[request.id] = response
  s.cache_order[#s.cache_order + 1] = request.id
  if #s.cache_order > 512 then
    s.cache[table.remove(s.cache_order, 1)] = nil
  end
  rcon.print(response)
end)

script.on_init(function() agent.initialize(state()) end)
script.on_configuration_changed(function() agent.initialize(state()) end)
script.on_event(defines.events.on_tick, function()
  local s = state()
  if s.trip and game.tick % 60 == 0 then space.refind(s) end
  agent.tick(s)
  logistics.tick(s)
end)
script.on_event(defines.events.on_entity_died, function(event) agent.died(state(), event) end,
  {{filter = "type", type = "character"}})
script.on_event(defines.events.on_script_path_request_finished, function(event)
  agent.path_finished(state(), event)
end)

for _, name in ipairs{"on_cargo_pod_started_ascending", "on_cargo_pod_finished_ascending",
                     "on_cargo_pod_finished_descending"} do
  script.on_event(defines.events[name], function(event) space.pod_event(state(), event) end)
end

script.on_event(defines.events.on_train_changed_state, function(event) trains.changed(state(), event.train) end)

remote.add_interface("factorio_llm_use", {
  get_agent = function() return state().agent end,
  invoke = function(operation, params)
    assert(operations[operation], "Unknown operation")
    return operations[operation](state(), params or {})
  end
})
