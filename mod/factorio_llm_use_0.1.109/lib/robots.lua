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

-- The wanted module for each slot, from entries like "speed-module" or {name, quality, count}.
-- An entry without a count takes all remaining slots.
local function module_layout(wanted, slots)
  local layout = {}
  for _, entry in ipairs(wanted) do
    for _ = 1, math.min(entry.count or slots, slots - #layout) do layout[#layout + 1] = entry end
  end
  return layout
end

local function add_plan(plans, name, quality, inventory, slot)
  local id = name .. "|" .. quality
  if not plans[id] then
    plans[id] = {id = {name = name, quality = quality}, items = {in_inventory = {}}}
    plans[#plans + 1] = plans[id]
  end
  table.insert(plans[id].items.in_inventory, {inventory = inventory, stack = slot - 1, count = 1})
end

-- What an existing request asks for outside the module slots, such as fuel, stays as it is.
local function other_requests(plan, inventory)
  local kept = {}
  for _, entry in pairs(plan or {}) do
    local places = {}
    for _, place in pairs(entry.items.in_inventory or {}) do
      if place.inventory ~= inventory then places[#places + 1] = place end
    end
    if #places > 0 or entry.items.grid_count then
      kept[#kept + 1] = {id = entry.id, items = {in_inventory = places, grid_count = entry.items.grid_count}}
    end
  end
  return kept
end

-- Same as choosing modules in a machine's window from the map: robots bring the new ones and
-- take the old ones to storage.
M.operations.robot_modules = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  assert(some(p.unit_numbers) or some(p.positions) or (p.area and (some(p.names) or some(p.types))),
    "Give unit_numbers, positions, or an area with names or types")
  assert(p.cancel or type(p.modules) == "table", "modules is required; [] removes all modules")
  local wanted = {}
  for i, entry in ipairs(p.modules or {}) do
    local module = type(entry) == "string" and {name = entry} or entry
    local item = prototypes.item[module.name or ""]
    assert(item and item.type == "module", "Not a module: " .. tostring(module.name))
    assert(not module.count or (module.count > 0 and module.count % 1 == 0), "count must be a whole number")
    wanted[i] = {name = module.name, quality = module.quality or "normal", count = module.count}
  end
  local replace = p.replace ~= false
  local result = report()
  result.dry_run, result.cancel = p.dry_run or false, p.cancel or false
  result.already_right, result.without_module_slots, result.refused_examples = 0, 0, {}
  local insert_counts, remove_counts, network = {}, {}, nil
  for _, entity in ipairs(collect(s, {unit_numbers = p.unit_numbers, positions = p.positions, area = p.area,
                                      names = p.names, types = p.types}, surface, force)) do
    local slots = entity.force == force and entity.get_module_inventory() or nil
    if not slots or #slots == 0 then result.without_module_slots = result.without_module_slots + 1
    else
      count_target(result, entity, force)
      network = network or surface.find_logistic_networks_by_construction_area(entity.position, force)[1]
      local inventory = slots.index
      local insert, remove, problem = {}, {}, nil
      if not p.cancel then
        local layout = module_layout(wanted, #slots)
        for slot = 1, #slots do
          local now, want = slots[slot], layout[slot]
          local has = now.valid_for_read
          local same = has and want and now.name == want.name and now.quality.name == want.quality
          if not same and (replace or not has) then
            if want then
              if not now.can_set_stack{name = want.name, quality = want.quality, count = 1} then
                problem = want.name .. " is not allowed here"
              end
              add_plan(insert, want.name, want.quality, inventory, slot)
            end
            if has and (want or replace) then
              add_plan(remove, now.name, now.quality.name, inventory, slot)
            end
          end
        end
      end
      local proxy = entity.item_request_proxy
      local had_request = false
      if proxy then
        for _, plan in ipairs{proxy.insert_plan, proxy.removal_plan} do
          for _, entry in pairs(plan) do
            for _, place in pairs(entry.items.in_inventory or {}) do
              had_request = had_request or place.inventory == inventory
            end
          end
        end
      end
      if problem then
        result.refused = result.refused + 1
        if #result.refused_examples < 5 then
          result.refused_examples[#result.refused_examples + 1] =
            {name = entity.name, position = entity.position, reason = problem}
        end
      elseif #insert == 0 and #remove == 0 and not had_request then
        result.already_right = result.already_right + 1
      else
        for counts, plans in pairs{[insert_counts] = insert, [remove_counts] = remove} do
          for _, plan in ipairs(plans) do
            local id = plan.id.name .. "|" .. plan.id.quality
            counts[id] = counts[id] or {name = plan.id.name, quality = plan.id.quality, count = 0}
            counts[id].count = counts[id].count + #plan.items.in_inventory
          end
        end
        if not p.dry_run then
          local inserts = proxy and other_requests(proxy.insert_plan, inventory) or {}
          local removals = proxy and other_requests(proxy.removal_plan, inventory) or {}
          for _, plan in ipairs(insert) do inserts[#inserts + 1] = {id = plan.id, items = plan.items} end
          for _, plan in ipairs(remove) do removals[#removals + 1] = {id = plan.id, items = plan.items} end
          if proxy then proxy.destroy() end
          if #inserts > 0 or #removals > 0 then
            assert(surface.create_entity{name = "item-request-proxy", position = entity.position,
              force = force, target = entity, modules = inserts, removal_plan = removals},
              "The game refused a module request")
          end
          result.marked = result.marked + 1
        end
      end
    end
  end
  result.to_insert, result.to_remove = {}, {}
  for _, entry in pairs(insert_counts) do
    entry.in_network = network and network.get_item_count{name = entry.name, quality = entry.quality} or nil
    result.to_insert[#result.to_insert + 1] = entry
  end
  for _, entry in pairs(remove_counts) do result.to_remove[#result.to_remove + 1] = entry end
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
  -- Deliveries of modules, fuel and other items into finished machines.
  result.item_requests = surface.count_entities_filtered(filter{type = "item-request-proxy", force = force})
  result.remaining = result.ghosts + result.tile_ghosts + result.to_deconstruct + result.to_upgrade
    + result.item_requests
  if p.brief then return result end

  local networks, order = {}, {}
  result.outside_robot_range, result.outside_examples, result.ghosts_by_name = 0, {}, {}
  local hub = surface.platform and surface.platform.hub
  local function need(entity, prototype, quality, delivery)
    local item = delivery or item_for(prototype)
    if hub then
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
  for _, proxy in pairs(surface.find_entities_filtered(filter{type = "item-request-proxy", force = force})) do
    for _, request in pairs(proxy.item_requests) do
      need(proxy, nil, request.quality, {name = request.name, count = request.count})
    end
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
