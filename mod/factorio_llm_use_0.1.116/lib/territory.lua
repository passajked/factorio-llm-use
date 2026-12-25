-- Demolishers and the land they guard. Like the map in the game, this shows explored land only.
local M = {operations = {}}

local CHUNK, MAX_LOOK, MAX_CHUNKS = 32, 16, 4096

-- In one place, so that the engine test can stand in for a player who explored the land.
function M.explored(force, surface, chunk)
  return force.is_chunk_charted(surface, chunk)
end

local function chunk_of(at)
  return {x = math.floor(at.x / CHUNK), y = math.floor(at.y / CHUNK)}
end

local function guards(territory)
  local units = {}
  for _, unit in pairs(territory.get_segmented_units()) do
    if unit.valid then units[#units + 1] = unit end
  end
  return units
end

-- From a point to the nearest edge of a chunk; 0 inside it.
local function distance(at, chunk)
  local dx = math.max(chunk.x * CHUNK - at.x, 0, at.x - (chunk.x + 1) * CHUNK)
  local dy = math.max(chunk.y * CHUNK - at.y, 0, at.y - (chunk.y + 1) * CHUNK)
  return math.sqrt(dx * dx + dy * dy)
end

local function each_chunk(box, visit)
  local from, to = chunk_of(box.left_top), chunk_of(box.right_bottom)
  -- A box that ends exactly on a chunk border does not reach into the next chunk.
  if box.right_bottom.x % CHUNK == 0 and to.x > from.x then to.x = to.x - 1 end
  if box.right_bottom.y % CHUNK == 0 and to.y > from.y then to.y = to.y - 1 end
  assert((to.x - from.x + 1) * (to.y - from.y + 1) <= MAX_CHUNKS, "The area is too large")
  for x = from.x, to.x do for y = from.y, to.y do visit{x = x, y = y} end end
end

local function look(force, surface, box)
  local names, found, guarded, unexplored, total = {}, {}, 0, 0, 0
  each_chunk(box, function(chunk)
    total = total + 1
    if not M.explored(force, surface, chunk) then unexplored = unexplored + 1 return end
    local territory = surface.get_territory_for_chunk(chunk)
    local units = territory and guards(territory) or {}
    if #units > 0 then guarded = guarded + 1 end
    for _, unit in ipairs(units) do
      if not found[unit.unit_number] then
        found[unit.unit_number] = true
        names[#names + 1] = unit.prototype.name
      end
    end
  end)
  return {names = names, guarded = guarded, unexplored = unexplored, total = total}
end

-- Stops a build or a landing on guarded land, unless the caller asks for it.
function M.refuse(force, surface, box, allowed)
  if allowed or #surface.get_territories() == 0 then return end
  local seen = look(force, surface, box)
  if seen.guarded > 0 then
    error("This is the territory of a demolisher (" .. table.concat(seen.names, ", ")
      .. "), which destroys what is built there. See demolisher_report. Use "
      .. "allow_demolisher_territory=true only if the player decided to build here", 0)
  end
end

function M.refuse_at(force, surface, at, allowed)
  M.refuse(force, surface, {left_top = at, right_bottom = {x = at.x + 0.01, y = at.y + 0.01}}, allowed)
end

M.operations.demolisher_report = function(s, p)
  local agent = s.agent and s.agent.valid and s.agent
  local force = assert(game.forces[p.force or (agent and agent.force.name) or "player"], "Unknown force")
  local surface = assert(game.surfaces[p.surface or (agent and agent.surface.name) or "nauvis"], "Unknown surface")
  local at = p.position or {x = 0, y = 0}
  assert(tonumber(at.x) and tonumber(at.y), "A position with x and y is required")

  local rows, nearest = {}, nil
  for _, territory in pairs(surface.get_territories()) do
    local units, known, box, near = guards(territory), 0, nil, nil
    if #units > 0 then
      for _, area in pairs(territory.get_chunks()) do
        local chunk = {x = area.x, y = area.y}
        if M.explored(force, surface, chunk) then
          known = known + 1
          local d = distance(at, chunk)
          if not near or d < near then near = d end
          local x, y = chunk.x * CHUNK, chunk.y * CHUNK
          box = box or {left_top = {x = x, y = y}, right_bottom = {x = x + CHUNK, y = y + CHUNK}}
          box.left_top.x, box.left_top.y = math.min(box.left_top.x, x), math.min(box.left_top.y, y)
          box.right_bottom.x = math.max(box.right_bottom.x, x + CHUNK)
          box.right_bottom.y = math.max(box.right_bottom.y, y + CHUNK)
        end
      end
    end
    if known > 0 then
      local row = {distance = math.floor(near), explored_chunks = known, explored_bounds = box, demolishers = {}}
      for i, unit in ipairs(units) do
        local head = unit.get_body_nodes()[1]
        local visible = head and M.explored(force, surface, chunk_of(head))
        row.demolishers[i] = {name = unit.prototype.name, health = math.floor(unit.health),
          max_health = math.floor(unit.max_health),
          head = visible and {x = math.floor(head.x), y = math.floor(head.y)} or nil}
      end
      rows[#rows + 1] = row
      if not nearest or near < nearest then nearest = near end
    end
  end
  table.sort(rows, function(a, b) return a.distance < b.distance end)

  local center, dark = chunk_of(at), nil
  for x = center.x - MAX_LOOK, center.x + MAX_LOOK do
    for y = center.y - MAX_LOOK, center.y + MAX_LOOK do
      local chunk = {x = x, y = y}
      local d = distance(at, chunk)
      if (not dark or d < dark) and not M.explored(force, surface, chunk) then dark = d end
    end
  end
  local safe = math.min(nearest or math.huge, dark or MAX_LOOK * CHUNK)
  local result = {surface = surface.name, from = {x = at.x, y = at.y}, territories = rows,
    nearest_territory = nearest and math.floor(nearest) or nil,
    nearest_unexplored = dark and math.floor(dark) or nil, safe_radius = math.floor(safe)}
  if p.area then
    local box = p.area
    assert(box.left_top and box.right_bottom, "area needs left_top and right_bottom")
    local seen = look(force, surface, box)
    result.area = {guarded_chunks = seen.guarded, unexplored_chunks = seen.unexplored, chunks = seen.total,
      demolishers = seen.names,
      verdict = seen.guarded > 0 and "guarded" or seen.unexplored > 0 and "partly_unexplored" or "free"}
  end
  return result
end

return M
