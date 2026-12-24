-- Read-only figures: rates, power, stock and compact area reports. Nothing here changes the game.
local world = require("lib.world")
local M = {operations = {}}

local PRECISION = {[1] = "one_minute", [10] = "ten_minutes", [60] = "one_hour", [600] = "ten_hours"}
local MAX_ENTITIES = 50000

local function own_force(s, p)
  local name = p.force or (s.agent and s.agent.valid and s.agent.force.name) or "player"
  return assert(game.forces[name], "Unknown force")
end

local function round(value, digits)
  local scale = 10 ^ (digits or 1)
  return math.floor(value * scale + 0.5) / scale
end

local function flows(statistics, p, precision, known)
  local names, rows = {}, {}
  if p.items then for _, name in ipairs(p.items) do if known[name] then names[name] = true end end
  else
    for name in pairs(statistics.input_counts) do names[name] = true end
    for name in pairs(statistics.output_counts) do names[name] = true end
  end
  for name in pairs(names) do
    local made = statistics.get_flow_count{name = name, category = "input", precision_index = precision}
    local used = statistics.get_flow_count{name = name, category = "output", precision_index = precision}
    if p.items or made > 0 or used > 0 then
      rows[#rows + 1] = {name = name, made = round(made), used = round(used), net = round(made - used)}
    end
  end
  table.sort(rows, function(a, b)
    if a.made + a.used ~= b.made + b.used then return a.made + a.used > b.made + b.used end
    return a.name < b.name
  end)
  local total, limit = #rows, p.items and #rows or math.min(p.limit or 40, 500)
  for i = total, limit + 1, -1 do rows[i] = nil end
  return rows, total
end

M.operations.production_stats = function(s, p)
  local surface, force, minutes = world.surface(s, p), own_force(s, p), p.minutes or 10
  local precision = defines.flow_precision_index[assert(PRECISION[minutes], "minutes must be 1, 10, 60 or 600")]
  for _, name in ipairs(p.items or {}) do
    assert(prototypes.item[name] or prototypes.fluid[name], "Unknown item or fluid: " .. tostring(name))
  end
  local result = {surface = surface.name, minutes = minutes, unit = "per minute"}
  result.items, result.item_kinds =
    flows(force.get_item_production_statistics(surface), p, precision, prototypes.item)
  result.fluids, result.fluid_kinds =
    flows(force.get_fluid_production_statistics(surface), p, precision, prototypes.fluid)
  return result
end

-- Per-tick joules to megawatts.
local function megawatts(joules) return round(joules * 60 / 1e6, 3) end

local function top(statistics, counts, category)
  local rows = {}
  for name in pairs(counts) do
    local flow = statistics.get_flow_count{name = name, category = category,
      precision_index = defines.flow_precision_index.one_minute}
    if flow > 0 then rows[#rows + 1] = {name = name, mw = megawatts(flow)} end
  end
  table.sort(rows, function(a, b)
    if a.mw ~= b.mw then return a.mw > b.mw end
    return a.name < b.name
  end)
  for i = #rows, 11, -1 do rows[i] = nil end
  return rows
end

M.operations.power_stats = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  local seen, networks, idle = {}, {}, 0
  local sources = surface.find_entities_filtered{type = "electric-pole", force = force}
  -- Platforms have one network for the whole surface and no poles.
  if surface.has_global_electric_network then
    table.insert(sources, 1, {electric_network = surface.global_electric_network})
  end
  for _, pole in pairs(sources) do
    local sub = pole.electric_network
    if sub and not seen[sub.id] then
      local network = sub.parent_network
      for _, other in pairs(network.sub_networks) do seen[other.id] = true end
      seen[sub.id] = true
      local flow = network.flow_last_tick
      if flow.maximum_production > 0 or flow.maximum_consumption > 0 then
        local statistics = network.statistics
        networks[#networks + 1] = {
          id = sub.id, example_pole = pole.position,
          available_mw = megawatts(flow.maximum_production), demand_mw = megawatts(flow.maximum_consumption),
          delivered_mw = megawatts(flow.total_transfer),
          satisfaction_percent = flow.maximum_consumption > 0
            and round(flow.consumption_satisfaction * 100) or 100,
          accumulator_mj = round(flow.accumulator_energy / 1e6),
          accumulator_capacity_mj = round(flow.accumulator_capacity / 1e6),
          producers = top(statistics, statistics.output_counts, "output"),
          consumers = top(statistics, statistics.input_counts, "input")}
      else idle = idle + 1 end
    end
  end
  table.sort(networks, function(a, b) return a.demand_mw > b.demand_mw end)
  local total = #networks
  for i = total, 11, -1 do networks[i] = nil end
  return {surface = surface.name, networks = networks, network_count = total, networks_without_power_or_users = idle}
end

M.operations.item_stock = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  local wanted
  if p.items then
    wanted = {}
    for _, name in ipairs(p.items) do
      assert(prototypes.item[name], "Unknown item: " .. tostring(name))
      wanted[name] = true
    end
  end
  local stock = {}
  local function add(list, entity, supplies)
    for _, stack in pairs(list) do
      if not wanted or wanted[stack.name] then
        local key = stack.name .. "|" .. stack.quality
        local entry = stock[key]
        if not entry then
          entry = {name = stack.name, quality = stack.quality ~= "normal" and stack.quality or nil,
                   total = 0, for_robots = 0, places = {}}
          stock[key] = entry
        end
        entry.total = entry.total + stack.count
        if supplies then entry.for_robots = entry.for_robots + stack.count end
        entry.places[#entry.places + 1] = {position = entity.position, count = stack.count}
      end
    end
  end
  local filter = {area = p.area, type = {"container", "logistic-container"}, force = force}
  local containers = surface.find_entities_filtered(filter)
  for _, entity in pairs(containers) do
    local inventory = entity.get_inventory(defines.inventory.chest)
    local mode = entity.type == "logistic-container" and entity.prototype.logistic_mode or nil
    if inventory then add(inventory.get_contents(), entity, mode and mode ~= "requester" and mode ~= "none") end
  end
  for kind, id in pairs{["space-platform-hub"] = defines.inventory.hub_main,
                        ["cargo-landing-pad"] = defines.inventory.cargo_landing_pad_main} do
    for _, entity in pairs(surface.find_entities_filtered{area = p.area, type = kind, force = force}) do
      local inventory = entity.get_inventory(id)
      if inventory then add(inventory.get_contents(), entity, true) end
    end
  end
  for _, port in pairs(surface.find_entities_filtered{area = p.area, type = "roboport", force = force}) do
    for _, id in ipairs{defines.inventory.roboport_robot, defines.inventory.roboport_material} do
      local inventory = port.get_inventory(id)
      if inventory then add(inventory.get_contents(), port, true) end
    end
  end
  for name in pairs(wanted or {}) do
    if not stock[name .. "|normal"] then stock[name .. "|normal"] = {name = name, total = 0, for_robots = 0, places = {}} end
  end
  local items = {}
  for _, entry in pairs(stock) do
    table.sort(entry.places, function(a, b) return a.count > b.count end)
    entry.place_count = #entry.places
    -- Positions only when asked for certain items; for everything they would swamp the answer.
    if wanted then for i = #entry.places, 4, -1 do entry.places[i] = nil end
    else entry.places = nil end
    items[#items + 1] = entry
  end
  table.sort(items, function(a, b)
    if a.total ~= b.total then return a.total > b.total end
    return a.name < b.name
  end)
  local kinds, limit = #items, wanted and #items or math.min(p.limit or 60, 1000)
  for i = kinds, limit + 1, -1 do items[i] = nil end
  local result = {surface = surface.name, containers = #containers, item_kinds = kinds, items = items, robots = {}}
  for _, network in pairs(force.logistic_networks[surface.name] or {}) do
    result.robots[#result.robots + 1] = {network = network.network_id,
      construction = network.all_construction_robots, construction_idle = network.available_construction_robots,
      logistic = network.all_logistic_robots, logistic_idle = network.available_logistic_robots}
  end
  return result
end

-- Statuses that need no attention. Everything else is listed as a problem.
local FINE = {}
for _, name in ipairs{"working", "normal", "networks_connected", "networks_disconnected", "charging",
    "discharging", "fully_charged", "waiting_for_source_items", "waiting_for_more_items",
    "waiting_for_space_in_destination", "full_output", "preparing_rocket_for_launch", "waiting_to_launch_rocket",
    "launching_rocket", "on_the_way", "waiting_in_orbit", "waiting_at_stop", "waiting_for_train", "ghost",
    "marked_for_deconstruction", "waiting_for_upgrade", "opened_by_circuit_network", "closed_by_circuit_network"} do
  FINE[name] = true
end

M.operations.area_summary = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  local filter = {area = p.area, name = p.names, type = p.types, force = force}
  local total = surface.count_entities_filtered(filter)
  assert(total <= MAX_ENTITIES, total .. " entities; use a smaller area, names or types")
  local groups, list, other, ghosts, problems = {}, {}, {}, {}, 0
  for _, e in pairs(surface.find_entities_filtered(filter)) do
    local kind = e.type
    if kind == "entity-ghost" then ghosts[e.ghost_name] = (ghosts[e.ghost_name] or 0) + 1
    elseif kind ~= "character" then
      local status = world.status(e)
      if not status then other[e.name] = (other[e.name] or 0) + 1
      else
        local recipe
        if kind == "assembling-machine" or kind == "furnace" or kind == "rocket-silo" then
          local current = e.get_recipe()
          recipe = current and current.name or nil
        end
        local key = e.name .. "|" .. (recipe or "")
        local group = groups[key]
        if not group then
          group = {name = e.name, recipe = recipe, count = 0, statuses = {}, problem_count = 0}
          groups[key] = group
          list[#list + 1] = group
        end
        group.count = group.count + 1
        group.statuses[status] = (group.statuses[status] or 0) + 1
        if not FINE[status] then
          problems = problems + 1
          group.problem_count = group.problem_count + 1
          group.problems = group.problems or {}
          local examples = group.problems[status] or {}
          group.problems[status] = examples
          if #examples < 3 then examples[#examples + 1] = e.position end
        end
      end
    end
  end
  table.sort(list, function(a, b)
    if a.problem_count ~= b.problem_count then return a.problem_count > b.problem_count end
    if a.count ~= b.count then return a.count > b.count end
    return a.name .. (a.recipe or "") < b.name .. (b.recipe or "")
  end)
  local kinds = #list
  for i = kinds, 61, -1 do list[i] = nil end
  return {surface = surface.name, entities = total, problem_count = problems, machines = list,
          machine_kinds = kinds, without_status = next(other) and other or nil, ghosts = next(ghosts) and ghosts or nil}
end

return M
