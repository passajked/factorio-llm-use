-- What lies on a belt, lane by lane, where it came from and who takes it. Read only.
local world = require("lib.world")
local M = {operations = {}}

local MAX_LINES = 6000
local BELTS = {"transport-belt", "underground-belt", "splitter", "lane-splitter", "loader", "loader-1x1", "linked-belt"}
local IS_BELT = {}
for _, kind in ipairs(BELTS) do IS_BELT[kind] = true end
-- These take only fuel by inserter. Everything not named here or below takes any item.
local FUEL_ONLY = {boiler = true, reactor = true, ["burner-generator"] = true, locomotive = true,
                   ["mining-drill"] = true, inserter = true}
local SIDES = {[0] = {"west", "east"}, [4] = {"north", "south"}, [8] = {"east", "west"}, [12] = {"south", "north"}}
local STEP = {[0] = {0, -1}, [4] = {1, 0}, [8] = {0, 1}, [12] = {-1, 0}}
local HEADING = {[0] = "north", [4] = "east", [8] = "south", [12] = "west"}

-- Odd lines are always a left lane and even ones a right lane.
local function lane(index) return index % 2 == 1 and "left" or "right" end

local function tile_key(position) return math.floor(position.x) .. "|" .. math.floor(position.y) end

local function is_loader(e) return e.type == "loader" or e.type == "loader-1x1" end

local function sorted_items(counts)
  local list = {}
  for name, count in pairs(counts) do list[#list + 1] = {item = name, count = count} end
  table.sort(list, function(a, b)
    if a.count ~= b.count then return a.count > b.count end
    return a.item < b.item
  end)
  return list
end

local function contents(line)
  local counts = {}
  for _, item in pairs(line.get_contents()) do counts[item.name] = (counts[item.name] or 0) + item.count end
  return counts
end

local function capacity(line) return math.max(1, math.floor(line.line_length * 4 + 0.01)) end

-- The tile of a splitter's left or right half.
local function half_tile(splitter, left)
  local step, side = STEP[splitter.direction], left and 0.5 or -0.5
  return {x = splitter.position.x + step[2] * side, y = splitter.position.y - step[1] * side}
end

-- Which line of the belt in front takes the items of this lane, or nil if none does.
local function onto(target, tile, direction, side)
  local same = side == "left" and 1 or 2
  if target.type == "splitter" then
    if target.direction ~= direction then return nil end
    return tile_key(half_tile(target, true)) == tile_key(tile) and same or same + 2
  end
  if target.direction == direction or target.type == "transport-belt" and target.belt_shape ~= "straight" then
    return same
  end
  if (target.direction + 8) % 16 == direction or is_loader(target) then return nil end
  -- Side-loading: everything lands on the near lane.
  local from_left = (target.direction + 4) % 16 == direction
  if target.type == "underground-belt" then
    -- The hood covers half the tile and stops the lane that runs into it.
    local rear = from_left and "right" or "left"
    if (side == rear) ~= (target.belt_to_ground_type == "input") then return nil end
  end
  return from_left and 1 or 2
end

-- Where the items of one line go next. This follows the game's belt rules from the layout,
-- because the engine's own output_lines and input_lines leave out links on idle belts.
local function onward(owner, index)
  local kind, side, from = owner.type, lane(index), owner.position
  if kind == "linked-belt" or kind == "lane-splitter" then
    local list = {}
    for _, other in pairs(owner.get_transport_line(index).output_lines) do
      list[#list + 1] = {owner = other.owner, index = other.index}
    end
    return list
  elseif kind == "splitter" then
    if index <= 4 then
      local exit = side == "left" and 5 or 6
      return {{owner = owner, index = exit}, {owner = owner, index = exit + 2}}
    end
    from = half_tile(owner, index <= 6)
  elseif kind == "underground-belt" and owner.belt_to_ground_type == "input" then
    if index <= 2 then return {{owner = owner, index = index + 2}} end
    local far = owner.underground_belt_neighbour
    return far and {{owner = far, index = index - 2}} or {}
  elseif kind == "underground-belt" and index > 2 then return {} -- An exit never uses these lines.
  elseif is_loader(owner) and owner.loader_type == "input" then return {} end
  local step = STEP[owner.direction]
  local ahead = {x = from.x + step[1], y = from.y + step[2]}
  for _, target in pairs(owner.belt_neighbours.outputs) do
    local box = target.bounding_box
    if box.left_top.x < ahead.x and box.right_bottom.x > ahead.x and box.left_top.y < ahead.y and box.right_bottom.y > ahead.y then
      local into = onto(target, ahead, owner.direction, side)
      return into and {{owner = target, index = into}} or {}
    end
  end
  return {}
end

local function line_id(owner, index) return owner.unit_number .. "|" .. index end

-- Lines that this line hands its items to, or gets them from. cache holds the way onward.
local function linked(owner, index, forward, cache)
  local function ahead(e, i)
    local id = line_id(e, i)
    if not cache[id] then cache[id] = onward(e, i) end
    return cache[id]
  end
  if forward then return ahead(owner, index) end
  local list, mine, before = {}, line_id(owner, index), {owner}
  for _, other in pairs(owner.belt_neighbours.inputs) do before[#before + 1] = other end
  if owner.type == "underground-belt" then before[#before + 1] = owner.underground_belt_neighbour end
  if owner.type == "linked-belt" then before[#before + 1] = owner.linked_belt_neighbour end
  for _, other in ipairs(before) do
    for i = 1, other.get_max_transport_line_index() do
      for _, next_line in ipairs(ahead(other, i)) do
        if line_id(next_line.owner, next_line.index) == mine then list[#list + 1] = {owner = other, index = i} end
      end
    end
  end
  return list
end

-- Follow lines forward or back, nearest first. Each lane of each belt is one node.
local function walk(starts, forward, cache)
  local set = {list = {}, by_id = {}}
  local function add(owner, index)
    local id = line_id(owner, index)
    local node = set.by_id[id]
    if not node then
      if #set.list >= MAX_LINES then set.truncated = true return nil end
      local line = owner.get_transport_line(index)
      node = {id = id, owner = owner, index = index, line = line, links = {}, items = contents(line)}
      set.by_id[id] = node
      set.list[#set.list + 1] = node
    end
    return node
  end
  for _, start in ipairs(starts) do add(start.owner, start.index) end
  local at = 1
  while at <= #set.list do
    local node = set.list[at]
    for _, other in ipairs(linked(node.owner, node.index, forward, cache)) do
      local reached = add(other.owner, other.index)
      if reached then node.links[#node.links + 1] = reached else node.cut = true end
    end
    at = at + 1
  end
  return set
end

local function fuel_for(burner, accepts)
  for name, item in pairs(prototypes.item) do
    for _, category in pairs(item.fuel_categories or {}) do
      if burner.fuel_categories[category] then accepts[name] = true end
    end
  end
end

local function recipe_items(list)
  local names = {}
  for _, entry in pairs(list or {}) do if entry.type ~= "fluid" then names[#names + 1] = entry.name end end
  return names
end

-- Which items a machine accepts: a set of names, or nil when it takes anything.
local function accepted(target, cache)
  if not target or not target.valid then return nil, {} end
  local kind, accepts, shown = target.type, {}, {}
  if kind == "assembling-machine" then
    local recipe = target.get_recipe()
    if recipe then shown = recipe_items(recipe.ingredients) end
  elseif kind == "furnace" then
    if not cache[target.name] then
      cache[target.name] = {}
      for _, recipe in pairs(prototypes.recipe) do
        for _, category in pairs(recipe.categories) do
          if target.prototype.crafting_categories[category] then
            for _, name in ipairs(recipe_items(recipe.ingredients)) do cache[target.name][name] = true end
          end
        end
      end
    end
    for name in pairs(cache[target.name]) do accepts[name] = true end
    local recipe = target.get_recipe()
    shown = recipe and recipe_items(recipe.ingredients) or {}
    if not recipe and target.previous_recipe then
      local name = target.previous_recipe.name
      name = type(name) == "string" and name or name.name
      shown = recipe_items(prototypes.recipe[name].ingredients)
    end
  elseif kind == "lab" then
    for _, name in pairs(target.prototype.lab_inputs) do accepts[name] = true end
    shown = {"science packs"}
  elseif kind == "ammo-turret" or kind == "artillery-turret" then
    for name, item in pairs(prototypes.item) do if item.type == "ammo" then accepts[name] = true end end
    shown = {"ammo"}
  elseif not FUEL_ONLY[kind] then return nil, {} end
  if kind == "assembling-machine" then
    for _, name in ipairs(shown) do accepts[name] = true end
  end
  if target.burner then
    fuel_for(target.burner, accepts)
    shown[#shown + 1] = "fuel"
  end
  return accepts, shown
end

local function filter_names(e)
  if not e.use_filters then return nil end
  local names, any = {}, false
  for i = 1, e.filter_slot_count do
    local filter = e.get_filter(i)
    if filter then
      local name = type(filter) == "string" and filter or filter.name
      if name then
        names[type(name) == "string" and name or name.name] = true
        any = true
      end
    end
  end
  return any and names or nil, e.inserter_filter_mode == "blacklist"
end

local function keys(set)
  local list = {}
  for name in pairs(set) do list[#list + 1] = name end
  table.sort(list)
  return list
end

-- One inserter or loader that takes items off the belt, and what it would take.
local function taker(mover, target, cache)
  local accepts, shown = accepted(target, cache)
  local filters, blacklist
  if mover.type == "inserter" then filters, blacklist = filter_names(mover) end
  local own = {}
  if mover.type == "inserter" and mover.burner then fuel_for(mover.burner, own) end
  local entry = {mover = mover, target = target}
  entry.takes = function(name)
    if own[name] then return true end
    if filters and ((filters[name] or false) == blacklist) then return false end
    return not accepts or accepts[name] == true
  end
  if filters and not blacklist then
    entry.shown = {}
    for _, name in ipairs(keys(filters)) do
      if not accepts or accepts[name] then entry.shown[#entry.shown + 1] = name end
    end
  else entry.shown = accepts and shown or {"anything"} end
  if filters and blacklist then entry.never = keys(filters) end
  return entry
end

local function box_of(set)
  local a, b
  for _, node in ipairs(set.list) do
    local p = node.owner.position
    a = a or {x = p.x, y = p.y}
    b = b or {x = p.x, y = p.y}
    a.x, a.y = math.min(a.x, p.x), math.min(a.y, p.y)
    b.x, b.y = math.max(b.x, p.x), math.max(b.y, p.y)
  end
  -- Long inserters and big drills reach a few tiles.
  return {left_top = {x = a.x - 6, y = a.y - 6}, right_bottom = {x = b.x + 6, y = b.y + 6}}
end

-- Belts of the walk by tile. A splitter covers two.
local function owners_by_tile(set)
  local tiles = {}
  for _, node in ipairs(set.list) do
    local box = node.owner.bounding_box
    for x = math.floor(box.left_top.x + 0.05), math.floor(box.right_bottom.x - 0.05) do
      for y = math.floor(box.left_top.y + 0.05), math.floor(box.right_bottom.y - 0.05) do
        tiles[x .. "|" .. y] = node.owner
      end
    end
  end
  return tiles
end

local function find_takers(surface, force, set, cache)
  local tiles, by_owner = owners_by_tile(set), {}
  local function put(owner, entry)
    local id = owner.unit_number
    by_owner[id] = by_owner[id] or {}
    table.insert(by_owner[id], entry)
  end
  for _, inserter in pairs(surface.find_entities_filtered{type = "inserter", force = force, area = box_of(set)}) do
    local owner = tiles[tile_key(inserter.pickup_position)]
    if owner then put(owner, taker(inserter, inserter.drop_target, cache)) end
  end
  local seen = {}
  for _, node in ipairs(set.list) do
    local owner = node.owner
    if is_loader(owner) and owner.loader_type == "input" and not seen[owner.unit_number] then
      seen[owner.unit_number] = true
      if owner.loader_container then put(owner, taker(owner, owner.loader_container, cache)) end
    end
  end
  for _, node in ipairs(set.list) do
    -- Nothing can reach the part of an underground belt that is below ground.
    local hidden = node.owner.type == "underground-belt" and node.index > 2
    node.takers = not hidden and by_owner[node.owner.unit_number] or {}
  end
end

-- What a machine, chest, drill or other belt puts on the line.
local function gives(source, filters)
  if not source or not source.valid then return {} end
  local names = {}
  if IS_BELT[source.type] then
    for i = 1, source.get_max_transport_line_index() do
      for name in pairs(contents(source.get_transport_line(i))) do names[name] = true end
    end
  elseif source.type == "assembling-machine" or source.type == "furnace" then
    local recipe = source.get_recipe()
    for _, name in ipairs(recipe and recipe_items(recipe.products) or {}) do names[name] = true end
  end
  local inventory = source.get_output_inventory()
  if inventory then
    for _, item in pairs(inventory.get_contents()) do names[item.name] = true end
  end
  if filters then
    for name in pairs(names) do if not filters[name] then names[name] = nil end end
  end
  return names
end

local function find_feeders(surface, force, set)
  local tiles, list = owners_by_tile(set), {}
  local function put(owner, position, mover, source, names)
    local index = position and owner.get_item_insert_specification(position)
    local node = index and set.by_id[owner.unit_number .. "|" .. index]
    if node then list[#list + 1] = {node = node, mover = mover, source = source, names = names} end
  end
  for _, e in pairs(surface.find_entities_filtered{type = {"inserter", "mining-drill"}, force = force, area = box_of(set)}) do
    local owner = tiles[tile_key(e.drop_position)]
    if owner and e.type == "inserter" then
      local filters, blacklist = filter_names(e)
      put(owner, e.drop_position, e, e.pickup_target, gives(e.pickup_target, not blacklist and filters or nil))
    elseif owner then
      local target, names = e.mining_target, {}
      if target and target.valid then
        for _, product in pairs(target.prototype.mineable_properties.products or {}) do
          if product.type ~= "fluid" then names[product.name] = true end
        end
      end
      put(owner, e.drop_position, e, e, names)
    end
  end
  for _, node in ipairs(set.list) do
    local owner = node.owner
    if is_loader(owner) and owner.loader_type == "output" and owner.loader_container then
      list[#list + 1] = {node = node, mover = owner, source = owner.loader_container,
                         names = gives(owner.loader_container)}
    end
  end
  return list
end

local function group_feeders(feeders, limit)
  local groups, order = {}, {}
  for _, feeder in ipairs(feeders) do
    local names = keys(feeder.names)
    local from = feeder.source and feeder.source.name or "nothing"
    local id = from .. "|" .. table.concat(names, ",") .. "|" .. lane(feeder.node.index)
    if not groups[id] then
      for i = #names, 9, -1 do names[i] = nil end
      groups[id] = {from = from, gives = names, onto_lane = lane(feeder.node.index), count = 0, at = {}}
      order[#order + 1] = groups[id]
    end
    local group = groups[id]
    group.count = group.count + 1
    if #group.at < 3 then group.at[#group.at + 1] = (feeder.source or feeder.mover).position end
  end
  local more = #order - limit
  for i = #order, limit + 1, -1 do order[i] = nil end
  return order, more > 0 and more or nil
end

local function group_takers(set, limit)
  local groups, order, seen = {}, {}, {}
  for _, node in ipairs(set.list) do
    for _, entry in ipairs(node.takers) do
      if not seen[entry.mover.unit_number] then
        seen[entry.mover.unit_number] = true
        local name = entry.target and entry.target.valid and entry.target.name or "ground"
        local id = name .. "|" .. table.concat(entry.shown, ",") .. "|" .. table.concat(entry.never or {}, ",")
        if not groups[id] then
          groups[id] = {machine = name, takes = entry.shown, never = entry.never, count = 0, at = {}}
          if #entry.shown == 0 then groups[id].note = "no recipe, or its filter fits nothing here" end
          order[#order + 1] = groups[id]
        end
        local group = groups[id]
        group.count = group.count + 1
        if #group.at < 3 then
          group.at[#group.at + 1] = (entry.target and entry.target.valid and entry.target or entry.mover).position
        end
      end
    end
  end
  local more = #order - limit
  for i = #order, limit + 1, -1 do order[i] = nil end
  return order, more > 0 and more or nil
end

-- Belts that flow into this way from the side or through a splitter, with what they carry now.
local function side_belts(set, back, cache, limit)
  local list, seen = {}, {}
  local function look(owner, index, onto_lane)
    for _, before in ipairs(linked(owner, index, false, cache)) do
      local id = line_id(before.owner, before.index)
      if not seen[id] and not set.by_id[id] and not back.by_id[id] then
        seen[id] = true
        if before.owner.unit_number == owner.unit_number then look(before.owner, before.index, onto_lane)
        else
          local key = before.owner.unit_number .. onto_lane
          if not seen[key] then
            seen[key] = {position = before.owner.position, onto_lane = onto_lane, counts = {}}
            list[#list + 1] = seen[key]
          end
          for name, count in pairs(contents(before.owner.get_transport_line(before.index))) do
            seen[key].counts[name] = (seen[key].counts[name] or 0) + count
          end
        end
      end
    end
  end
  for _, node in ipairs(set.list) do look(node.owner, node.index, lane(node.index)) end
  for i = #list, limit + 1, -1 do list[i] = nil end
  for _, row in ipairs(list) do row.items, row.counts = sorted_items(row.counts), nil end
  return list
end

-- The item closest to leaving the line.
local function front_item(node)
  local step = STEP[node.owner.direction]
  if not step then return nil end
  local best, name
  for _, item in pairs(node.line.get_detailed_contents()) do
    local p = node.line.get_line_item_position(item.position)
    local along = p.x * step[1] + p.y * step[2]
    if not best or along > best then best, name = along, item.stack.name end
  end
  return name
end

local function totals(set)
  local counts, stacks, room, tiles, seen = {}, 0, 0, 0, {}
  for _, node in ipairs(set.list) do
    for name, count in pairs(node.items) do counts[name] = (counts[name] or 0) + count end
    stacks, room = stacks + #node.line, room + capacity(node.line)
    if not seen[node.owner.unit_number] then
      seen[node.owner.unit_number] = true
      tiles = tiles + 1
    end
  end
  return sorted_items(counts), math.floor(100 * stacks / math.max(room, 1) + 0.5), tiles
end

-- Corner points of the way, following the first exit of each splitter.
local function path(set)
  local points, node, seen, last = {}, set.list[1], {}, nil
  while node and not seen[node.id] and #points < 25 do
    seen[node.id] = true
    local owner = node.owner
    local id = owner.direction .. lane(node.index) .. (owner.type == "splitter" and owner.unit_number or "")
    if id ~= last then
      last = id
      points[#points + 1] = {x = owner.position.x, y = owner.position.y, heading = HEADING[owner.direction],
                             lane = lane(node.index), splitter = owner.type == "splitter" or nil}
    end
    node = node.links[1]
  end
  return points
end

local function route(set)
  local row = {path = path(set), ends = {}, splitters = {}}
  row.items, row.percent_full, row.belts = totals(set)
  row.takers, row.more_taker_groups = group_takers(set, 12)
  local seen = {}
  for _, node in ipairs(set.list) do
    local owner = node.owner
    local into = is_loader(owner) and owner.loader_type == "input"
    if #node.links == 0 and not node.cut and not into and #row.ends < 12 then
      row.ends[#row.ends + 1] = {position = owner.position, lane = lane(node.index),
        full = #node.line >= capacity(node.line), front_item = front_item(node)}
    end
    if owner.type == "splitter" and not seen[owner.unit_number] and #row.splitters < 10 then
      seen[owner.unit_number] = true
      local filter = owner.splitter_filter
      local name = filter and (type(filter) == "string" and filter or filter.name)
      row.splitters[#row.splitters + 1] = {position = owner.position,
        filter = name and (type(name) == "string" and name or name.name) or nil,
        input_priority = owner.splitter_input_priority, output_priority = owner.splitter_output_priority}
    end
  end
  if #row.splitters == 0 then row.splitters = nil end
  return row
end

-- Mark every line from which an item can still reach a taker that passes the test.
local function reachable(set, back, test)
  local marked, queue = {}, {}
  for _, node in ipairs(set.list) do
    for _, entry in ipairs(node.takers) do
      if test(entry) then marked[node.id] = true queue[#queue + 1] = node break end
    end
  end
  while #queue > 0 do
    local node = table.remove(queue)
    for _, before in ipairs(back[node.id] or {}) do
      if not marked[before.id] then marked[before.id] = true queue[#queue + 1] = before end
    end
  end
  return marked
end

-- Items in front of machines that will never take them. Items lying past the last machine are
-- harmless and left out.
local function find_problems(surface, force, set, links)
  local back, names = {}, {}
  for _, node in ipairs(set.list) do
    for name in pairs(node.items) do names[name] = true end
    for _, other in ipairs(node.links) do
      back[other.id] = back[other.id] or {}
      table.insert(back[other.id], node)
    end
  end
  local used, problems = reachable(set, back, function() return true end), {}
  for _, name in ipairs(keys(names)) do
    local wanted = reachable(set, back, function(entry) return entry.takes(name) end)
    local count, lanes, stuck, full = 0, {}, {}, false
    for _, node in ipairs(set.list) do
      if node.items[name] and used[node.id] and not wanted[node.id] then
        count, lanes[lane(node.index)] = count + node.items[name], true
        stuck[#stuck + 1] = node
        full = full or #node.line >= capacity(node.line)
      end
    end
    if count > 0 then
      local problem = {item = name, count = count, lanes = keys(lanes), nearest = stuck[1].owner.position,
        farthest = stuck[#stuck].owner.position, lane_full_there = full,
        why = "No machine further along takes this item"}
      if #problems < 6 then
        local sources = {}
        for _, feeder in ipairs(find_feeders(surface, force, walk(stuck, false, links))) do
          if feeder.names[name] then feeder.names = {[name] = true} sources[#sources + 1] = feeder end
        end
        problem.put_on_by = group_feeders(sources, 4)
      end
      problems[#problems + 1] = problem
    end
  end
  table.sort(problems, function(a, b) return a.count > b.count end)
  return problems
end

M.operations.read_belt = function(s, p)
  local surface = world.surface(s, p)
  assert(p.position and p.position.x and p.position.y, "position is required")
  local belt = surface.find_entities_filtered{position = p.position, type = BELTS}[1]
  assert(belt, string.format("No belt, underground belt, splitter or loader at %s, %s", p.position.x, p.position.y))
  local force, cache, links = belt.force, {}, {}
  local sides = SIDES[belt.direction] or {}
  local result = {belt = belt.name, position = belt.position, heading = HEADING[belt.direction], lanes = {}}
  local starts = {left = {}, right = {}}
  local exit = belt.type == "underground-belt" and belt.belt_to_ground_type == "output"
  for i = 1, exit and 2 or belt.get_max_transport_line_index() do
    table.insert(starts[lane(i)], {owner = belt, index = i, line = belt.get_transport_line(i)})
  end
  local all, truncated = {}, false
  for side, name in ipairs{"left", "right"} do
    local here, stacks, room = {}, 0, 0
    for _, start in ipairs(starts[name]) do
      all[#all + 1] = start
      for item, count in pairs(contents(start.line)) do here[item] = (here[item] or 0) + count end
      stacks, room = stacks + #start.line, room + capacity(start.line)
    end
    local following, back = walk(starts[name], true, links), walk(starts[name], false, links)
    truncated = truncated or following.truncated or back.truncated
    find_takers(surface, force, following, cache)
    local row = {side = sides[side], here = sorted_items(here), full_here = stacks >= room, goes_to = route(following)}
    local fed_by, joined = find_feeders(surface, force, back), {}
    for _, feeder in ipairs(find_feeders(surface, force, following)) do
      if not back.by_id[feeder.node.id] then joined[#joined + 1] = feeder end
    end
    row.goes_to.joined_by, row.goes_to.more_joining_groups = group_feeders(joined, 8)
    row.goes_to.side_belts = side_belts(following, back, links, 8)
    local origin = {}
    origin.items, origin.percent_full, origin.belts = totals(back)
    origin.put_on_by, origin.more_groups = group_feeders(fed_by, 12)
    row.comes_from = origin
    result.lanes[name] = row
  end
  if truncated then
    result.note = "Longer than " .. MAX_LINES .. " belt pieces. Read on from an end; problems were not checked"
  else
    local both = walk(all, true, links)
    find_takers(surface, force, both, cache)
    result.problems = find_problems(surface, force, both, links)
  end
  return result
end

return M
