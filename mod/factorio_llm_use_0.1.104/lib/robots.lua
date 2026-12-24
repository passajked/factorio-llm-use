-- Orders for construction robots. Nothing here builds, removes or creates items by itself:
-- robots do the work with normal supplies, exactly as with the in-game planners.
local world = require("lib.world")
local M = {operations = {}}

local MAX_TARGETS = 2000

function M.in_robot_range(surface, position, force)
  -- A platform builds and removes everything itself, from its hub.
  if surface.platform then return true end
  return #surface.find_logistic_networks_by_construction_area(position, force) > 0
end

local function own_force(s, p)
  local name = p.force or (s.agent and s.agent.valid and s.agent.force.name) or "player"
  return assert(game.forces[name], "Unknown force")
end

function M.is_rock(entity)
  return entity.type == "simple-entity"
    and entity.prototype.count_as_rock_for_filtered_deconstruction == true
end

function M.is_nature(entity)
  return entity.type == "tree" or M.is_rock(entity)
end

local function some(list) return type(list) == "table" and next(list) ~= nil end

local function collect(s, p, surface, force)
  local found, seen = {}, {}
  local function add(entity)
    if not entity.valid or entity.type == "character" or entity.type == "resource" then return end
    if entity.force ~= force and entity.force.name ~= "neutral" then return end
    for _, other in ipairs(seen[entity.name] or {}) do if other == entity then return end end
    seen[entity.name] = seen[entity.name] or {}
    if not entity.unit_number then table.insert(seen[entity.name], entity)
    elseif seen[entity.unit_number] then return
    else seen[entity.unit_number] = true end
    found[#found + 1] = entity
    assert(#found <= MAX_TARGETS, "More than " .. MAX_TARGETS .. " targets; use a smaller area")
  end
  for _, unit_number in ipairs(p.unit_numbers or {}) do add(world.target(s, {unit_number = unit_number})) end
  for _, position in ipairs(p.positions or {}) do
    for _, entity in pairs(surface.find_entities_filtered{position = position}) do
      local wanted = not some(p.names) and entity.type ~= "entity-ghost"
      for _, name in ipairs(p.names or {}) do wanted = wanted or name == entity.name end
      if wanted then add(entity) end
    end
  end
  if p.area then
    assert(some(p.names) or some(p.types) or p.nature,
      "With an area, also give names, types or nature=true, so nothing is selected by accident")
    if some(p.names) or some(p.types) then
      local filter = {area = p.area}
      if some(p.names) then filter.name = p.names end
      if some(p.types) then filter.type = p.types end
      for _, entity in pairs(surface.find_entities_filtered(filter)) do add(entity) end
    end
    if p.nature then
      for _, entity in pairs(surface.find_entities_filtered{area = p.area, type = {"tree", "simple-entity"}}) do
        if M.is_nature(entity) then add(entity) end
      end
    end
  end
  return found
end

local function report()
  return {matched = 0, marked = 0, already_marked = 0, refused = 0, outside_robot_range = 0,
          outside_examples = {}, by_name = {}}
end

local function count_target(result, entity, force)
  result.matched = result.matched + 1
  result.by_name[entity.name] = (result.by_name[entity.name] or 0) + 1
  if not M.in_robot_range(entity.surface, entity.position, force) then
    result.outside_robot_range = result.outside_robot_range + 1
    if #result.outside_examples < 10 then
      result.outside_examples[#result.outside_examples + 1] = {name = entity.name, position = entity.position}
    end
  end
end

M.operations.robot_deconstruct = function(s, p)
  assert(some(p.unit_numbers) or some(p.positions) or p.area, "Give unit_numbers, positions or an area")
  local surface, force = world.surface(s, p), own_force(s, p)
  local result = report()
  result.dry_run, result.cancel = p.dry_run or false, p.cancel or false
  for _, entity in ipairs(collect(s, p, surface, force)) do
    count_target(result, entity, force)
    local marked = entity.to_be_deconstructed()
    if p.cancel then
      if marked and not p.dry_run then entity.cancel_deconstruction(force) end
      if marked then result.marked = result.marked + 1 end
    elseif marked then result.already_marked = result.already_marked + 1
    elseif not p.dry_run then
      if entity.order_deconstruction(force) then result.marked = result.marked + 1
      else result.refused = result.refused + 1 end
    end
  end
  return result
end

M.operations.robot_upgrade = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  local target
  if not p.cancel then
    target = assert(prototypes.entity[p.upgrade_to or ""], "Unknown upgrade_to entity")
    local item = target.items_to_place_this and target.items_to_place_this[1]
    assert(item, "No item places " .. target.name)
  end
  assert(some(p.unit_numbers) or (p.area and some(p.names)), "Give unit_numbers, or an area with names")
  local result = report()
  result.dry_run, result.cancel, result.upgrade_to = p.dry_run or false, p.cancel or false, p.upgrade_to
  local network
  for _, entity in ipairs(collect(s, {unit_numbers = p.unit_numbers, area = p.area, names = p.names},
                                  surface, force)) do
    if target and entity.name ~= target.name then
      local from = entity.prototype.fast_replaceable_group
      assert(from and from == target.fast_replaceable_group,
        entity.name .. " cannot be upgraded in place to " .. target.name)
    end
    if not target or entity.name ~= target.name then
      count_target(result, entity, force)
      network = network or surface.find_logistic_networks_by_construction_area(entity.position, force)[1]
      local marked = entity.to_be_upgraded()
      if p.cancel then
        if marked and not p.dry_run then entity.cancel_upgrade(force) end
        if marked then result.marked = result.marked + 1 end
      elseif marked then result.already_marked = result.already_marked + 1
      elseif not p.dry_run then
        if entity.order_upgrade{target = {name = target.name, quality = entity.quality.name}, force = force} then
          result.marked = result.marked + 1
        else result.refused = result.refused + 1 end
      end
    end
  end
  if target and network then
    local item = target.items_to_place_this[1]
    result.item = item.name
    result.item_in_network = network.get_item_count(item.name)
  end
  return result
end

local function item_for(prototype)
  local list = prototype and prototype.items_to_place_this
  return list and list[1]
end

-- Cheap counts for polling; brief=false adds why work may be stuck.
M.operations.construction_status = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  local function filter(extra)
    extra.area = p.area
    return extra
  end
  local result = {
    ghosts = surface.count_entities_filtered(filter{type = "entity-ghost", force = force}),
    tile_ghosts = surface.count_entities_filtered(filter{type = "tile-ghost", force = force}),
    to_deconstruct = surface.count_entities_filtered(filter{to_be_deconstructed = true}),
    to_upgrade = surface.count_entities_filtered(filter{to_be_upgraded = true, force = force}),
  }
  result.remaining = result.ghosts + result.tile_ghosts + result.to_deconstruct + result.to_upgrade
  if p.brief then return result end

  local networks, order = {}, {}
  result.outside_robot_range, result.outside_examples, result.ghosts_by_name = 0, {}, {}
  local hub = surface.platform and surface.platform.hub
  local function need(entity, prototype, quality)
    if hub then
      local item = item_for(prototype)
      local entry = networks.hub
      if not entry then
        entry = {hub = true, needs = {}, network = {network_id = "platform hub",
          get_item_count = function(id) return hub.get_item_count(id) end}}
        networks.hub = entry
        order[#order + 1] = entry
      end
      if item then
        local id = item.name .. "|" .. quality
        local wanted = entry.needs[id] or {name = item.name, quality = quality, needed = 0}
        wanted.needed = wanted.needed + (item.count or 1)
        entry.needs[id] = wanted
      end
      return
    end
    local covering = surface.find_logistic_networks_by_construction_area(entity.position, force)
    if #covering == 0 then
      result.outside_robot_range = result.outside_robot_range + 1
      if #result.outside_examples < 10 then
        result.outside_examples[#result.outside_examples + 1] = {
          name = prototype and prototype.name or entity.name, position = entity.position}
      end
      return
    end
    local item = item_for(prototype)
    local chosen = covering[1]
    if item then
      for _, network in ipairs(covering) do
        if network.get_item_count{name = item.name, quality = quality} > 0 then chosen = network break end
      end
    end
    local entry = networks[chosen.network_id]
    if not entry then
      entry = {network = chosen, needs = {}}
      networks[chosen.network_id] = entry
      order[#order + 1] = entry
    end
    if item then
      local key = item.name .. "|" .. quality
      local wanted = entry.needs[key] or {name = item.name, quality = quality, needed = 0}
      wanted.needed = wanted.needed + (item.count or 1)
      entry.needs[key] = wanted
    end
  end
  for _, ghost in pairs(surface.find_entities_filtered(filter{type = "entity-ghost", force = force})) do
    result.ghosts_by_name[ghost.ghost_name] = (result.ghosts_by_name[ghost.ghost_name] or 0) + 1
    need(ghost, ghost.ghost_prototype, ghost.quality.name)
  end
  for _, entity in pairs(surface.find_entities_filtered(filter{to_be_upgraded = true, force = force})) do
    local prototype, quality = entity.get_upgrade_target()
    need(entity, prototype, quality and quality.name or "normal")
  end
  for _, entity in pairs(surface.find_entities_filtered(filter{to_be_deconstructed = true})) do
    need(entity, nil, "normal")
  end
  result.networks, result.missing_items = {}, {}
  for _, entry in ipairs(order) do
    local network = entry.network
    result.networks[#result.networks + 1] = {id = network.network_id,
      construction_robots = network.all_construction_robots,
      available_construction_robots = network.available_construction_robots}
    for _, wanted in pairs(entry.needs) do
      local stock = network.get_item_count{name = wanted.name, quality = wanted.quality}
      if stock < wanted.needed then
        result.missing_items[#result.missing_items + 1] = {name = wanted.name, quality = wanted.quality,
          needed = wanted.needed, in_network = stock, network = network.network_id}
      end
    end
  end
  table.sort(result.missing_items, function(a, b) return a.name < b.name end)
  return result
end

M.operations.item_count = function(s, p)
  local entity = world.locate(s, p)
  assert(prototypes.item[p.item or ""], "Unknown item")
  return {name = entity.name, position = entity.position, item = p.item,
          count = entity.get_item_count(p.item)}
end

return M
