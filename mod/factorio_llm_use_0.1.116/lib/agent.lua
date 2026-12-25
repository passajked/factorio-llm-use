local world = require("lib.world")
local territory = require("lib.territory")
local M = {operations = {}}

local RESPAWN_TICKS = 600
-- While travelling the character can be out of sight for a while without being dead.
local LOST_TICKS = 36000

local alive = world.character

local function stop(s, status, detail)
  if s.agent and s.agent.valid then
    s.agent.walking_state = {walking = false, direction = defines.direction.north}
    s.agent.mining_state = {mining = false}
    s.agent.shooting_state = {state = defines.shooting.not_shooting, position = s.agent.position}
  end
  if s.action then
    s.action.status, s.action.detail = status, detail
    s.action.finished_tick = game.tick
    s.last_action = s.action
    s.action = nil
  end
end

-- Returns nil when there is no room: this also runs every tick, where an error stops the game.
local function spawn(s)
  local surface = game.surfaces.nauvis or game.surfaces[1]
  local force = game.forces.player
  local pos = surface.find_non_colliding_position("character", force.get_spawn_position(surface), 200, 0.5)
  local character = pos and surface.create_entity{name = "character", position = pos, force = force}
  if not character then return nil end
  character.name_tag = "LLM engineer"
  s.agent, s.spawned, s.respawn_tick, s.missing_since = character, true, nil, nil
  return character
end

function M.initialize(s)
  if s.spawned then return end
  assert(spawn(s), "No free space for the AI character near spawn")
end

local function lost(s, death)
  stop(s, "failed", "Character died")
  death.tick = game.tick
  s.last_death, s.respawn_tick = death, game.tick + RESPAWN_TICKS
  s.agent, s.trip, s.requests, s.missing_since = nil, nil, nil, nil
end

-- The body keeps everything the character carried.
function M.died(s, event)
  local e = event.entity
  if not (s.agent and s.agent.valid and e.unit_number == s.agent.unit_number) then return end
  local cause = event.cause
  lost(s, {surface = e.surface.name, position = {x = e.position.x, y = e.position.y},
           cause = cause and cause.valid and cause.name or nil})
end

-- Bring the character back a few seconds after it died, like a player.
local function revive(s)
  if s.respawn_tick then
    if game.tick >= s.respawn_tick and not spawn(s) then s.respawn_tick = game.tick + RESPAWN_TICKS end
    return
  end
  s.missing_since = s.missing_since or game.tick
  if not s.trip or game.tick - s.missing_since > LOST_TICKS then lost(s, {note = "It vanished without a body"}) end
end

local function last_death(s)
  local death = s.last_death
  if not death then return nil end
  local surface = death.surface and game.surfaces[death.surface]
  local body = surface and surface.find_entities_filtered{type = "character-corpse",
    position = death.position, radius = 2}[1]
  local held = body and body.get_inventory(defines.inventory.character_corpse)
  return {seconds_ago = math.floor((game.tick - death.tick) / 60), surface = death.surface,
          position = death.position, cause = death.cause, note = death.note,
          body = body and {name = body.name, position = body.position} or nil,
          items_in_body = held and held.get_contents() or nil}
end

local function distance(a, b)
  return math.sqrt((a.x - b.x)^2 + (a.y - b.y)^2)
end

local function target(s, p)
  local character = alive(s)
  local entity
  if p.unit_number then entity = world.target(s, p) end
  if not entity and p.position then
    local surface = game.surfaces[p.surface or character.surface.name]
    assert(surface, "Unknown surface")
    if p.name then entity = surface.find_entity(p.name, p.position)
    else
      for _, candidate in pairs(surface.find_entities_filtered{position = p.position}) do
        if candidate ~= character and candidate.type ~= "resource" then entity = candidate break end
        if candidate ~= character then entity = candidate end
      end
    end
  end
  assert(entity and entity.valid, "Target no longer exists")
  assert(entity.surface == character.surface, "Target is on another surface")
  assert(character.can_reach_entity(entity), "Target is outside interaction reach")
  return entity, character
end

-- In a cargo pod or a platform hub the character can only wait.
local function not_inside(s)
  for _, holder in ipairs{"cargo_pod", "hub"} do
    local ok, value = pcall(function() return s.agent[holder] end)
    assert(not (ok and value), "The AI character is inside a " .. holder .. "; see space_status")
  end
end

local function begin(s, kind, p)
  not_inside(s)
  assert(not s.action, "Another action is running; inspect or cancel it first")
  s.next_action = (s.next_action or 0) + 1
  local action = {id = tostring(s.next_action), type = kind, status = "running",
                  started_tick = game.tick, deadline = game.tick + 60 * (p.timeout or 120)}
  s.action = action
  return action
end

M.operations.agent_status = function(s)
  local a = alive(s)
  return {unit_number = a.unit_number, surface = a.surface.name, position = a.position,
          health = a.health, inventory = a.get_main_inventory().get_contents(),
          crafting_queue = a.crafting_queue,
          action = s.action and {id = s.action.id, type = s.action.type, status = s.action.status} or nil,
          last_action = s.last_action and {id = s.last_action.id, type = s.last_action.type,
                          status = s.last_action.status, detail = s.last_action.detail} or nil,
          last_death = last_death(s)}
end

local function search(s, action, start)
  local a = s.agent
  action.path_request = a.surface.request_path{
    bounding_box = a.prototype.collision_box, collision_mask = a.prototype.collision_mask,
    start = start or a.position, goal = action.goal, force = a.force, radius = action.within,
    entity_to_ignore = a, pathfind_flags = {prefer_straight_paths = true}
  }
end

-- The engine's search refuses gaps narrower than a tile, at every resolution, although a character
-- fits between two machines. So a character that stands between buildings gets no path at all.
-- This finds its way over a fine grid to open ground nearby, where the engine's search works.
local STEP, REACH = 20, 6 -- cells in a tile, tiles in every direction
local function ways_out(a)
  local size, blocked = REACH * STEP, {}
  local wide = 2 * size + 1
  local ox, oy = math.floor(a.position.x * STEP + 0.5), math.floor(a.position.y * STEP + 0.5)
  -- A little room to spare: a line of walls or pipes leaves a hair more than the character needs.
  local half = a.prototype.collision_box.right_bottom.x + 0.02
  local area = {{a.position.x - REACH - 1, a.position.y - REACH - 1},
                {a.position.x + REACH + 1, a.position.y + REACH + 1}}
  local function key(x, y) return (x + size) * wide + y + size end
  local function block(x1, y1, x2, y2)
    for x = math.max(-size, math.ceil((x1 - half) * STEP) - ox), math.min(size, math.floor((x2 + half) * STEP) - ox) do
      for y = math.max(-size, math.ceil((y1 - half) * STEP) - oy), math.min(size, math.floor((y2 + half) * STEP) - oy) do
        blocked[key(x, y)] = true
      end
    end
  end
  for _, e in pairs(a.surface.find_entities_filtered{area = area, collision_mask = "player"}) do
    if e ~= a then
      local box = e.bounding_box
      block(box.left_top.x, box.left_top.y, box.right_bottom.x, box.right_bottom.y)
    end
  end
  for _, tile in pairs(a.surface.find_tiles_filtered{area = area, collision_mask = "player"}) do
    block(tile.position.x, tile.position.y, tile.position.x + 1, tile.position.y + 1)
  end

  -- Pressed against a building it stands inside that margin: let it step away.
  for x = -3, 3 do for y = -3, 3 do blocked[key(x, y)] = nil end end

  -- Open ground: a tile's centre with half a tile free around the character, and no belt under it.
  local function open(x, y)
    local around = {{x - half - 0.5, y - half - 0.5}, {x + half + 0.5, y + half + 0.5}}
    return a.surface.count_entities_filtered{area = around, collision_mask = "player", limit = 1} == 0
      and a.surface.count_tiles_filtered{area = around, collision_mask = "player", limit = 1} == 0
      and a.surface.count_entities_filtered{area = around, limit = 1,
        type = {"transport-belt", "underground-belt", "splitter"}} == 0
  end
  local start = key(0, 0)
  local from, queue, head, ways, centre = {[start] = start}, {start}, 1, {}, STEP / 2
  while queue[head] and #ways < 6 do
    local id = queue[head]
    head = head + 1
    local x, y = math.floor(id / wide) - size, id % wide - size
    if (ox + x) % STEP == centre and (oy + y) % STEP == centre then
      local spot, far = {x = (ox + x) / STEP, y = (oy + y) / STEP}, true
      for _, way in pairs(ways) do far = far and distance(way.spot, spot) >= 3 end
      if far and open(spot.x, spot.y) then
        local points, at, last = {}, id, nil
        while at ~= start do -- keep only the corners
          local step = from[at] - at
          if step ~= last then
            table.insert(points, 1, {fine = true, position = {x = (ox + math.floor(at / wide) - size) / STEP,
                                                              y = (oy + at % wide - size) / STEP}})
          end
          at, last = from[at], step
        end
        ways[#ways + 1] = {spot = spot, points = points}
      end
    end
    for _, d in ipairs{{1, 0}, {-1, 0}, {0, 1}, {0, -1}} do
      local nx, ny = x + d[1], y + d[2]
      local to = key(nx, ny)
      if math.abs(nx) <= size and math.abs(ny) <= size and not blocked[to] and not from[to] then
        from[to] = id
        queue[#queue + 1] = to
      end
    end
  end
  return ways
end

M.operations.move_to = function(s, p)
  local a = alive(s)
  assert(not p.surface or p.surface == a.surface.name, "Movement cannot teleport between surfaces")
  assert(type(p.x) == "number" and type(p.y) == "number", "A numeric x/y position is required")
  local action = begin(s, "move", p)
  action.goal, action.within = {x = p.x, y = p.y}, p.within or 0.5
  assert(action.within > 0, "within must be positive")
  search(s, action)
  return {action_id = action.id, status = action.status}
end

function M.path_finished(s, e)
  local action = s.action
  if not action or action.type ~= "move" or e.id ~= action.path_request then return end
  if e.path and #e.path > 0 then
    local path, way = {}, action.ways and action.ways[action.way]
    for _, point in ipairs(way and way.points or {}) do path[#path + 1] = point end
    for _, point in ipairs(e.path) do path[#path + 1] = {position = point.position} end
    action.path, action.path_index = path, 1
    action.anchor, action.anchor_tick = s.agent.position, game.tick
    return
  end
  if e.try_again_later then stop(s, "failed", "Pathfinder is busy") return end
  if not action.ways then action.ways, action.way = ways_out(s.agent), 0 end
  action.way = action.way + 1
  local way = action.ways[action.way]
  if way then search(s, action, way.spot) else stop(s, "failed", "No path") end
end

-- Walking that gets nowhere: search again twice, then say so instead of pushing until time is up.
local function stalled(s, action, a)
  -- A walk that was saved by an older version has no anchor yet.
  if not action.anchor or distance(a.position, action.anchor) > 0.4 then
    action.anchor, action.anchor_tick = a.position, game.tick
    return false
  end
  if game.tick - action.anchor_tick < 120 then return false end
  action.stalls = (action.stalls or 0) + 1
  if action.stalls > 2 then
    stop(s, "failed", string.format("Stuck at %.1f, %.1f", a.position.x, a.position.y))
  else
    a.walking_state = {walking = false, direction = defines.direction.north}
    action.path, action.ways = nil, nil
    search(s, action)
  end
  return true
end

M.operations.mine_entity = function(s, p)
  local e, a = target(s, p)
  assert(e.force == a.force or e.force.name == "neutral", "Cannot mine another force's entity")
  local action = begin(s, "mine", p)
  action.target, action.count = e, p.count or 1
  action.start_count = a.get_main_inventory().get_item_count()
  return {action_id = action.id, status = "running"}
end

M.operations.craft = function(s, p)
  local a = alive(s)
  assert(not s.action, "Another action is running")
  assert(a.force.recipes[p.recipe] and a.force.recipes[p.recipe].enabled, "Recipe is unavailable")
  local count = p.count or 1
  assert(count > 0 and count % 1 == 0, "count must be a positive integer")
  local queued = a.begin_crafting{recipe = p.recipe, count = count, quality = p.quality}
  assert(queued > 0, "Missing crafting ingredients")
  local action = begin(s, "craft", p)
  action.recipe, action.count = p.recipe, queued
  return {action_id = action.id, queued = queued}
end

M.operations.action_status = function(s, p)
  for _, action in ipairs({s.action or false, s.last_action or false}) do
    if action and (not p.action_id or action.id == p.action_id) then
      return {action_id = action.id, type = action.type, status = action.status,
              detail = action.detail, started_tick = action.started_tick,
              finished_tick = action.finished_tick}
    end
  end
  return {status = "unknown"}
end

M.operations.cancel_action = function(s)
  local a = alive(s)
  if s.action and s.action.type == "craft" then
    while a.crafting_queue and #a.crafting_queue > 0 do
      a.cancel_crafting{index = 1, count = a.crafting_queue[1].count}
    end
  end
  stop(s, "cancelled", "Cancelled by caller")
  return {status = "cancelled"}
end

M.operations.place_entity = function(s, p)
  local a = alive(s)
  assert(not s.action, "Another action is running")
  local item = assert(prototypes.item[p.item], "Unknown item prototype")
  local prototype = assert(item.place_result, "Item does not place an entity; use native blueprints for tiles")
  local pos = assert(p.position, "position is required")
  assert(distance(a.position, pos) <= a.build_distance, "Position is outside building reach")
  territory.refuse_at(a.force, a.surface, pos, p.allow_demolisher_territory)
  local quality = p.quality or "normal"
  local stack = {name = p.item, count = 1, quality = quality}
  assert(a.get_item_count(stack) > 0, "Item is missing from the AI inventory")
  local args = {name = prototype.name, position = pos, force = a.force,
                direction = p.direction or 0, quality = quality}
  if p.underground_type then args.type = p.underground_type end
  assert(a.surface.can_place_entity(args), "Placement is blocked")
  assert(a.remove_item(stack) == 1, "Could not reserve the construction item")
  args.raise_built = true
  local ok, entity = pcall(a.surface.create_entity, args)
  if not ok or not entity then
    a.insert(stack)
    error(ok and "Placement failed; item returned" or tostring(entity))
  end
  world.remember(s, entity)
  return {unit_number = entity.unit_number, name = entity.name, position = entity.position,
          quality = entity.quality.name}
end

local function inventory(entity, index)
  if not index then return assert(entity.get_main_inventory(), "No main inventory") end
  local id = type(index) == "number" and index or defines.inventory[index]
  assert(id, "Unknown inventory index")
  return assert(entity.get_inventory(id), "This entity has no such inventory")
end

M.operations.entity_inventory = function(s, p)
  local e = target(s, p)
  local inv = inventory(e, p.inventory)
  return {contents = inv.get_contents(), slots = #inv, empty_slots = inv.count_empty_stacks()}
end

M.operations.transfer_items = function(s, p)
  assert(not s.action, "Another action is running")
  local e, a = target(s, p)
  local entity_inv, agent_inv = inventory(e, p.inventory), a.get_main_inventory()
  local source, destination = agent_inv, entity_inv
  if p.direction == "from_entity" then source, destination = entity_inv, agent_inv
  else assert(p.direction == "to_entity", "direction must be to_entity or from_entity") end
  assert(type(p.count) == "number" and p.count > 0 and p.count % 1 == 0, "Invalid count")
  local stack = {name = p.item, quality = p.quality or "normal", count = p.count}
  local removed = source.remove(stack)
  stack.count = removed
  local inserted = removed > 0 and destination.insert(stack) or 0
  if inserted < removed then stack.count = removed - inserted source.insert(stack) end
  return {transferred = inserted, source_count = source.get_item_count(stack),
          destination_count = destination.get_item_count(stack)}
end

local PRIORITIES = {left = true, right = true, none = true}

local function item_filter(value)
  local filter = type(value) == "string" and {name = value} or value
  assert(type(filter) == "table" and prototypes.item[filter.name or ""],
    "Unknown filter item: " .. tostring(type(filter) == "table" and filter.name or value))
  return filter
end

-- Items a recipe change pushes out go back to the character, or onto the ground for robots.
local function keep(s, e, items)
  for _, stack in pairs(items or {}) do
    local left = stack.count
    if s.agent and s.agent.valid and s.agent.surface == e.surface and s.agent.can_reach_entity(e) then
      left = left - s.agent.insert(stack)
    end
    if left > 0 then
      e.surface.spill_item_stack{position = e.position, force = e.force, allow_belts = false,
        stack = {name = stack.name, quality = stack.quality, count = left}}
    end
  end
end

-- Works at any distance on a charted part of the map, like changing settings in remote view.
M.operations.configure_entity = function(s, p)
  local a = alive(s)
  local e = world.locate(s, p)
  assert(e.force == a.force, "Cannot configure another force's entity")
  local chunk = {x = math.floor(e.position.x / 32), y = math.floor(e.position.y / 32)}
  assert(e.surface.platform or a.force.is_chunk_charted(e.surface, chunk), "Target is not on the map yet")

  -- Validate everything first, so a bad argument changes nothing.
  local chest, filters
  if p.slot_limit then
    assert(type(p.slot_limit) == "number" and p.slot_limit % 1 == 0 and p.slot_limit >= -1,
      "slot_limit must be a whole number of slots, or -1 for no limit")
    chest = e.get_inventory(defines.inventory.chest)
    assert(chest and chest.supports_bar(), "This entity has no slot limit")
  end
  if p.filters then
    filters = {}
    for i, value in ipairs(p.filters) do filters[i] = item_filter(value) end
    assert(e.filter_slot_count > 0, "This entity has no item filters")
    assert(#filters <= e.filter_slot_count, "Only " .. e.filter_slot_count .. " filters fit")
  end
  if p.filter_mode then
    assert(e.type == "inserter", "Only inserters have a filter mode")
    assert(p.filter_mode == "whitelist" or p.filter_mode == "blacklist", "Unknown filter_mode")
  end
  local splitter = p.splitter_filter or p.splitter_input_priority or p.splitter_output_priority
  if splitter then
    assert(e.type == "splitter" or e.type == "lane-splitter", "Target is not a splitter")
    if p.splitter_filter and p.splitter_filter ~= "" then item_filter(p.splitter_filter) end
    assert(PRIORITIES[p.splitter_input_priority or "none"], "Unknown splitter_input_priority")
    assert(PRIORITIES[p.splitter_output_priority or "none"], "Unknown splitter_output_priority")
  end
  if p.station_name or p.train_limit or p.station_priority then
    assert(e.type == "train-stop", "Target is not a station")
    assert(not p.train_limit or (p.train_limit % 1 == 0 and p.train_limit >= -1), "train_limit must be a whole number, or -1 for no limit")
    assert(not p.station_priority or (p.station_priority % 1 == 0 and p.station_priority >= 0 and p.station_priority <= 255),
      "station_priority must be 0 to 255")
  end

  if p.recipe then
    local recipe = assert(a.force.recipes[p.recipe], "Unknown recipe")
    assert(recipe.enabled, "Recipe is not researched yet")
    keep(s, e, e.set_recipe(p.recipe, p.quality))
  end
  if p.rotate then e.rotate{reverse = p.reverse or false} end
  if p.direction then e.direction = p.direction end
  if p.station_name then e.backer_name = p.station_name end
  if p.train_limit then
    if p.train_limit < 0 then e.trains_limit = nil else e.trains_limit = p.train_limit end
  end
  if p.station_priority then e.train_stop_priority = p.station_priority end
  if p.control_parameters then
    local control = assert(e.get_or_create_control_behavior(), "Entity has no control behavior")
    control.parameters = p.control_parameters
  end
  if chest then
    if p.slot_limit < 0 or p.slot_limit >= #chest then chest.set_bar()
    else chest.set_bar(p.slot_limit + 1) end
  end
  if filters then
    for i = 1, e.filter_slot_count do e.set_filter(i, filters[i]) end
    if e.type == "inserter" then e.use_filters = #filters > 0 end
  end
  if p.filter_mode then e.inserter_filter_mode = p.filter_mode end
  if p.splitter_filter then
    if p.splitter_filter == "" then e.splitter_filter = nil
    else e.splitter_filter = item_filter(p.splitter_filter) end
  end
  if p.splitter_input_priority then e.splitter_input_priority = p.splitter_input_priority end
  if p.splitter_output_priority then e.splitter_output_priority = p.splitter_output_priority end

  local result = {name = e.name, unit_number = e.unit_number, position = e.position,
                  direction = e.direction, settings = world.settings(e)}
  local ok, recipe = pcall(function() return e.get_recipe() end)
  if ok and recipe then result.recipe = recipe.name end
  return result
end

M.operations.shoot_at = function(s, p)
  local action = begin(s, "shoot", p)
  action.goal = assert(p.position, "position is required")
  action.deadline = game.tick + 60 * math.min(p.seconds or 2, 30)
  return {action_id = action.id, status = "running"}
end

function M.tick(s)
  if not s.spawned then M.initialize(s) end
  if not (s.agent and s.agent.valid) then revive(s) return end
  s.missing_since = nil
  local action = s.action
  if not action then return end
  local a = s.agent
  if game.tick - (s.heartbeat or action.started_tick) > 600 then
    if action.type == "craft" then M.operations.cancel_action(s) end
    stop(s, "cancelled", "Controller heartbeat expired") return
  end
  if game.tick > action.deadline then
    stop(s, action.type == "shoot" and "succeeded" or "failed", "Action time elapsed") return
  end
  if action.type == "move" then
    if distance(a.position, action.goal) <= action.within then stop(s, "succeeded") return end
    if not action.path or stalled(s, action, a) then return end
    local waypoint = action.path[action.path_index]
    if waypoint and distance(a.position, waypoint.position) < (waypoint.fine and 0.15 or 0.4) then
      action.path_index = action.path_index + 1
      waypoint = action.path[action.path_index]
    end
    local pos = waypoint and waypoint.position or action.goal
    local angle = math.atan2(pos.x - a.position.x, a.position.y - pos.y)
    local direction = (math.floor(angle / (math.pi / 4) + 0.5) * 2) % 16
    a.walking_state = {walking = true, direction = direction}
  elseif action.type == "mine" then
    if not action.target.valid or a.get_main_inventory().get_item_count() >= action.start_count + action.count then
      stop(s, "succeeded") return
    end
    if not a.can_reach_entity(action.target) then stop(s, "failed", "Target moved out of reach") return end
    a.selected = action.target
    a.mining_state = {mining = true, position = action.target.position}
  elseif action.type == "craft" then
    if not a.crafting_queue or #a.crafting_queue == 0 then stop(s, "succeeded") end
  elseif action.type == "shoot" then
    a.shooting_state = {state = defines.shooting.shooting_enemies, position = action.goal}
  end
end

return M
