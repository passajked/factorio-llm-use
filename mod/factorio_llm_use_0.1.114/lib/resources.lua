-- How much ore and oil is left, and when it runs out. Read only.
local world = require("lib.world")
local M = {operations = {}}

local MAX_TILES = 400000
local JOIN_DISTANCE = 8

local function round(value, digits)
  local scale = 10 ^ (digits or 0)
  return math.floor(value * scale + 0.5) / scale
end

local function hours(amount, per_minute)
  if per_minute <= 0 then return nil end
  return round(amount / per_minute / 60, 1)
end

local function own_force(s, p)
  local name = p.force or (s.agent and s.agent.valid and s.agent.force.name) or "player"
  return assert(game.forces[name], "Unknown force")
end

local function grow(box, by)
  return {left_top = {x = box.left_top.x - by, y = box.left_top.y - by},
          right_bottom = {x = box.right_bottom.x + by, y = box.right_bottom.y + by}}
end

local function overlaps(a, b)
  return a.left_top.x <= b.right_bottom.x and b.left_top.x <= a.right_bottom.x
    and a.left_top.y <= b.right_bottom.y and b.left_top.y <= a.right_bottom.y
end

local function join(box, other)
  if not box then return {left_top = {x = other.left_top.x, y = other.left_top.y},
                          right_bottom = {x = other.right_bottom.x, y = other.right_bottom.y}} end
  box.left_top.x = math.min(box.left_top.x, other.left_top.x)
  box.left_top.y = math.min(box.left_top.y, other.left_top.y)
  box.right_bottom.x = math.max(box.right_bottom.x, other.right_bottom.x)
  box.right_bottom.y = math.max(box.right_bottom.y, other.right_bottom.y)
  return box
end

local function rounded(box)
  return {left_top = {x = math.floor(box.left_top.x), y = math.floor(box.left_top.y)},
          right_bottom = {x = math.ceil(box.right_bottom.x), y = math.ceil(box.right_bottom.y)}}
end

-- What one swing of the drill does to the resource, and how often it swings at full speed.
local function drill_speed(drill, prototype)
  local mineable = prototype.mineable_properties
  local product = mineable.products and mineable.products[1] or {}
  local amount = product.amount or ((product.amount_min or 1) + (product.amount_max or 1)) / 2
  local swings = 60 * drill.prototype.mining_speed * (1 + drill.speed_bonus) / mineable.mining_time
  local drain = (drill.prototype.resource_drain_rate_percent or 100) / 100
  local ok, by_quality = pcall(function() return drill.quality.mining_drill_resource_drain_multiplier end)
  if ok and by_quality then drain = drain * by_quality end
  return {swings = swings, drain = swings * drain,
          items = swings * amount * (product.probability or 1) * (1 + drill.productivity_bonus),
          product = product.name, fluid = product.type == "fluid"}
end

-- Every drill with the resource it mines and its fair share of the ore that several drills reach.
local function read_drills(surface, force)
  local drills, dry, tiles = {}, {}, {}
  for _, drill in pairs(surface.find_entities_filtered{type = "mining-drill", force = force}) do
    local categories, by_name = drill.prototype.resource_categories or {}, {}
    local area = drill.mining_area
    for _, tile in pairs(surface.find_entities_filtered{type = "resource", area = area}) do
      if categories[tile.prototype.resource_category] and tile.amount > 0 then
        by_name[tile.name] = by_name[tile.name] or {}
        table.insert(by_name[tile.name], tile)
      end
    end
    local target, name = drill.mining_target, nil
    if target and target.valid and by_name[target.name] then name = target.name end
    if not name then
      local most = 0
      for candidate, list in pairs(by_name) do
        if #list > most then name, most = candidate, #list end
      end
    end
    local status = world.status(drill)
    if not name then dry[#dry + 1] = {name = drill.name, position = drill.position}
    else
      local entry = {drill = drill, resource = name, area = area, status = status, tiles = {},
                     speed = drill_speed(drill, prototypes.entity[name])}
      for _, tile in ipairs(by_name[name]) do
        local id = string.format("%s|%.1f|%.1f", name, tile.position.x, tile.position.y)
        tiles[id] = tiles[id] or {tile = tile, amount = tile.amount, sharing = 0}
        tiles[id].sharing = tiles[id].sharing + 1
        entry.tiles[#entry.tiles + 1] = tiles[id]
      end
      drills[#drills + 1] = entry
    end
  end
  for _, entry in ipairs(drills) do
    entry.share = 0
    for _, tile in ipairs(entry.tiles) do entry.share = entry.share + tile.amount / tile.sharing end
  end
  return drills, dry
end

-- Drills on the same resource whose reach touches, or nearly, belong to one mine.
local function mines(drills)
  local groups = {}
  for _, entry in ipairs(drills) do
    local reach, into = grow(entry.area, JOIN_DISTANCE), nil
    for i = #groups, 1, -1 do
      local group = groups[i]
      if group.resource == entry.resource and overlaps(reach, group.bounds) then
        local touches = false
        for _, other in ipairs(group.drills) do
          if overlaps(reach, other.area) then touches = true break end
        end
        if touches then
          if not into then into = group
          else
            for _, other in ipairs(group.drills) do into.drills[#into.drills + 1] = other end
            join(into.bounds, group.bounds)
            table.remove(groups, i)
          end
        end
      end
    end
    if not into then
      into = {resource = entry.resource, drills = {}}
      groups[#groups + 1] = into
    end
    into.drills[#into.drills + 1] = entry
    into.bounds = join(into.bounds, entry.area)
  end
  return groups
end

local function recent_output(surface, force, name, fluid)
  local statistics = fluid and force.get_fluid_production_statistics(surface)
    or force.get_item_production_statistics(surface)
  return statistics.get_flow_count{name = name, category = "input",
    precision_index = defines.flow_precision_index.ten_minutes}
end

local function ore_row(group, row)
  local left, seen, drain, first = 0, {}, 0, {}
  for _, entry in ipairs(group.drills) do
    drain = drain + entry.speed.drain
    for _, tile in ipairs(entry.tiles) do
      if not seen[tile] then seen[tile] = true left = left + tile.amount end
    end
    first[#first + 1] = {position = entry.drill.position, ore = round(entry.share),
                         hours = hours(entry.share, entry.speed.drain)}
  end
  table.sort(first, function(a, b) return (a.hours or math.huge) < (b.hours or math.huge) end)
  row.ore_left, row.hours_at_full_speed = round(left), hours(left, drain)
  if row.recent_per_minute then
    local bonus = row.full_speed_per_minute / math.max(drain, 1e-9)
    row.hours_at_recent_rate = hours(left, row.recent_per_minute / bonus)
  end
  row.drills_dry_within_1h, row.drills_dry_within_10h = 0, 0
  for _, drill in ipairs(first) do
    if drill.hours and drill.hours <= 1 then row.drills_dry_within_1h = row.drills_dry_within_1h + 1 end
    if drill.hours and drill.hours <= 10 then row.drills_dry_within_10h = row.drills_dry_within_10h + 1 end
  end
  row.first_dry = {first[1], first[2], first[3]}
end

local function well_row(group, row)
  local prototype = prototypes.entity[group.resource]
  local normal, step = prototype.normal_resource_amount, prototype.infinite_depletion_resource_amount
  local now, lowest, flow, floor_flow, loss, longest = 0, 0, 0, 0, 0, 0
  row.wells = {}
  for _, entry in ipairs(group.drills) do
    local well = entry.tiles[1].tile
    -- Seen in the engine: a well stops at a fifth of its first yield, or at the fixed minimum if
    -- that is higher.
    local floor = math.max(prototype.minimum_resource_amount, math.floor((well.initial_amount or 0) / 5))
    local yield, floor_yield = well.amount / normal, math.min(well.amount, floor) / normal
    local per_minute = entry.speed.drain * step
    now, lowest = now + yield, lowest + floor_yield
    flow, floor_flow = flow + entry.speed.items * yield, floor_flow + entry.speed.items * floor_yield
    if well.amount > floor then
      loss = loss + per_minute * 60 / normal
      longest = math.max(longest, hours(well.amount - floor, per_minute) or 0)
    end
    row.wells[#row.wells + 1] = {position = entry.drill.position, yield_percent = round(yield * 100),
                                 floor_percent = round(floor_yield * 100), status = entry.status}
  end
  for i = #row.wells, 21, -1 do row.wells[i] = nil end
  row.yield_percent, row.floor_yield_percent = round(now * 100), round(lowest * 100)
  row.yield_points_lost_per_hour = round(loss * 100, 1)
  row.full_speed_per_minute, row.floor_per_minute = round(flow), round(floor_flow)
  row.hours_to_floor_at_full_speed = longest
end

M.operations.mine_report = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  assert(not p.resource or (prototypes.entity[p.resource] and prototypes.entity[p.resource].type == "resource"),
    "Unknown resource: " .. tostring(p.resource))
  local drills, dry = read_drills(surface, force)
  local working = {}
  for _, entry in ipairs(drills) do
    if entry.status == "working" then
      working[entry.resource] = (working[entry.resource] or 0) + entry.speed.items
    end
  end
  local result = {surface = surface.name, mines = {}, totals = {}, dry_drill_count = #dry, dry_drills = {}}
  for i = 1, math.min(#dry, 30) do result.dry_drills[i] = dry[i] end
  local totals = {}
  for _, group in ipairs(mines(drills)) do
    if (not p.resource or p.resource == group.resource) and (not p.area or overlaps(p.area, group.bounds)) then
      local row = {resource = group.resource, bounds = rounded(group.bounds), drills = #group.drills, statuses = {}}
      local full, active, speed = 0, 0, group.drills[1].speed
      for _, entry in ipairs(group.drills) do
        local status = entry.status or "unknown"
        row.statuses[status] = (row.statuses[status] or 0) + 1
        full = full + entry.speed.items
        if status == "working" then active = active + entry.speed.items end
      end
      row.full_speed_per_minute = round(full, 1)
      -- The game counts output for the whole surface. Share it out by the drills working now.
      if speed.product then
        local made = recent_output(surface, force, speed.product, speed.fluid)
        local all = working[group.resource]
        if all and all > 0 then row.recent_per_minute = round(made * active / all, 1) end
        totals[group.resource] = totals[group.resource] or {resource = group.resource,
          recent_per_minute = round(made, 1), mines = 0, drills = 0}
        totals[group.resource].mines = totals[group.resource].mines + 1
        totals[group.resource].drills = totals[group.resource].drills + #group.drills
      end
      if prototypes.entity[group.resource].infinite_resource then well_row(group, row) else ore_row(group, row) end
      result.mines[#result.mines + 1] = row
    end
  end
  for _, total in pairs(totals) do
    for _, row in ipairs(result.mines) do
      if row.resource == total.resource and row.ore_left then total.ore_left = (total.ore_left or 0) + row.ore_left end
    end
    result.totals[#result.totals + 1] = total
  end
  table.sort(result.totals, function(a, b) return a.resource < b.resource end)
  table.sort(result.mines, function(a, b)
    local x, y = a.hours_at_full_speed or math.huge, b.hours_at_full_speed or math.huge
    if x ~= y then return x < y end
    return a.resource < b.resource
  end)
  return result
end

-- All patches of one resource on the charted map, mined or not.
M.operations.find_patches = function(s, p)
  local surface, force = world.surface(s, p), own_force(s, p)
  local prototype = prototypes.entity[p.resource or ""]
  assert(prototype and prototype.type == "resource", "Unknown resource: " .. tostring(p.resource))
  local filter = {name = p.resource, area = p.area}
  local count = surface.count_entities_filtered(filter)
  assert(count <= MAX_TILES, count .. " tiles; give a smaller area")
  local near = p.near or {x = 0, y = 0}
  local size = prototype.infinite_resource and 32 or 6
  local cells, charted, hidden = {}, {}, 0
  for _, tile in pairs(surface.find_entities_filtered(filter)) do
    local pos = tile.position
    local cx, cy = math.floor(pos.x / 32), math.floor(pos.y / 32)
    local chunk = cx .. "|" .. cy
    if charted[chunk] == nil then charted[chunk] = force.is_chunk_charted(surface, {x = cx, y = cy}) end
    if charted[chunk] then
      local x, y = math.floor(pos.x / size), math.floor(pos.y / size)
      local id = x .. "|" .. y
      local cell = cells[id]
      if not cell then
        cell = {x = x, y = y, amount = 0, tiles = 0, bounds = nil}
        cells[id] = cell
      end
      cell.amount, cell.tiles = cell.amount + tile.amount, cell.tiles + 1
      cell.bounds = join(cell.bounds, {left_top = {x = pos.x - 0.5, y = pos.y - 0.5},
                                       right_bottom = {x = pos.x + 0.5, y = pos.y + 0.5}})
    else hidden = hidden + 1 end
  end
  local patches = {}
  for _, start in pairs(cells) do
    if not start.done then
      start.done = true
      local patch, queue = {amount = 0, tiles = 0}, {start}
      while #queue > 0 do
        local cell = table.remove(queue)
        patch.amount, patch.tiles = patch.amount + cell.amount, patch.tiles + cell.tiles
        patch.bounds = join(patch.bounds, cell.bounds)
        for dx = -1, 1 do for dy = -1, 1 do
          local other = cells[(cell.x + dx) .. "|" .. (cell.y + dy)]
          if other and not other.done then other.done = true queue[#queue + 1] = other end
        end end
      end
      patches[#patches + 1] = patch
    end
  end
  local result = {surface = surface.name, resource = p.resource, patches = {}}
  for _, patch in ipairs(patches) do
    if patch.amount >= (p.min_amount or 0) then
      local box = patch.bounds
      local center = {x = round((box.left_top.x + box.right_bottom.x) / 2), y = round((box.left_top.y + box.right_bottom.y) / 2)}
      local row = {center = center, bounds = rounded(box), tiles = patch.tiles,
        distance = round(math.sqrt((center.x - near.x) ^ 2 + (center.y - near.y) ^ 2)),
        own_drills = surface.count_entities_filtered{type = "mining-drill", force = force, area = box}}
      if prototype.infinite_resource then
        row.wells, row.tiles = patch.tiles, nil
        row.yield_percent = round(patch.amount / prototype.normal_resource_amount * 100)
      else row.ore = patch.amount end
      result.patches[#result.patches + 1] = row
    end
  end
  table.sort(result.patches, function(a, b) return a.distance < b.distance end)
  result.patch_count = #result.patches
  for i = #result.patches, math.min(p.limit or 15, 100) + 1, -1 do result.patches[i] = nil end
  -- Nests matter for choosing a site; only look around the patches that are returned.
  for _, row in ipairs(result.patches) do
    row.nests_within_100 = surface.count_entities_filtered{type = "unit-spawner", area = grow(row.bounds, 100)}
  end
  result.note = hidden > 0 and "Some ore lies in parts of the map that are not charted and is left out" or nil
  return result
end

return M
